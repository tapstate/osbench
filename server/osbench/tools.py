"""The four agent tools, the same for every arm: query a database, list its tables, run Python,
return the answer.

Results are handled the way the bank benchmark's harness handles them, so token counts stay
comparable with the recorded runs: every successful result is stored under a key (var_call_<n>),
a result longer than PREVIEW_CHARS is shown to the model only as a preview, and Python code sees
every stored result as a variable of that name.

Every database connection is read-only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

from .sandbox import Sandbox

PREVIEW_CHARS = 10_000
MAX_ROWS = 100_000

TOOL_SPECS = [
    {"name": "query_db",
     "description": ("Execute a query (SQL or MongoDB query) on a specific database and return the result as a list "
                     "of records. For MongoDB, `query` is a JSON string with a `collection` field and optional "
                     "`filter`, `projection` and `limit` fields; or `collection` plus `pipeline` (a list of "
                     "aggregation stages) to run an aggregation instead."),
     "params": {"db_name": "The database to query.", "query": "The SQL query, or the MongoDB query as JSON."}},
    {"name": "list_db",
     "description": "List the tables or collections of a database.",
     "params": {"db_name": "The database to list."}},
    {"name": "execute_python",
     "description": ("Run Python code in a Python 3.12 environment with pandas. Every stored result is available as "
                     "a variable named by its storage key (a list of records). Print what you need to see."),
     "params": {"code": "The Python code to run."}},
    {"name": "return_answer",
     "description": "Finish and return the final answer (plain text).",
     "params": {"answer": "The final answer."}},
]


def _json(value) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


@dataclass
class ToolResult:
    text: str                 # what the model sees
    event: dict               # what the page sees
    answer: str | None = None


class Databases:
    """Opens each configured database on first use, read-only."""

    def __init__(self, config: dict[str, dict]):
        self.config = config
        self._open: dict[str, Any] = {}

    def names(self) -> list[str]:
        return list(self.config)

    def _conn(self, name: str):
        if name not in self.config:
            raise KeyError(f"unknown database {name!r}; databases: {', '.join(self.config)}")
        if name not in self._open:
            c = self.config[name]
            t = c["type"]
            if t == "sqlite":
                conn = sqlite3.connect(f"file:{c['path']}?mode=ro", uri=True, check_same_thread=False)
                conn.set_authorizer(_sqlite_authorizer)     # no ATTACH: it could create files elsewhere
                self._open[name] = conn
            elif t == "duckdb":
                import duckdb
                conn = duckdb.connect(c["path"], read_only=True)
                # No reading or writing other files, no extensions, and the agent cannot turn this back on.
                conn.execute("SET enable_external_access = false")
                conn.execute("SET lock_configuration = true")
                self._open[name] = conn
            elif t == "postgres":
                import psycopg
                import psycopg.sql
                auth = {k: c[k] for k in ("user", "password") if c.get(k)}
                conn = psycopg.connect(c["dsn"], autocommit=True, **auth)
                if conn.execute("SELECT current_setting('is_superuser')").fetchone()[0] == "on" and \
                        os.environ.get("OSB_ALLOW_PG_SUPERUSER") != "1":
                    conn.close()
                    # A superuser can run shell commands (COPY ... TO PROGRAM) even in a read-only session.
                    raise PermissionError("refusing to run agent queries as a Postgres superuser; connect as the "
                                          "read-only role (deploy/postgres-readonly.sql), or set "
                                          "OSB_ALLOW_PG_SUPERUSER=1 on a private test machine")
                conn.execute("SET default_transaction_read_only = on")
                conn.execute("SET statement_timeout = '20s'")
                if c.get("schema"):
                    # One source system per schema of banksrc. The role itself only reaches its own
                    # schema (deploy/banksrc-roles.sql); this makes its tables the unqualified names.
                    conn.execute(psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(c["schema"])))
                self._open[name] = conn
            elif t == "mongo":
                from pymongo import MongoClient
                self._open[name] = MongoClient(c["uri"], serverSelectionTimeoutMS=5000)[c["db"]]
            else:
                raise ValueError(f"unknown database type {t!r}")
        return self._open[name]

    def query(self, name: str, query: str) -> list[dict]:
        c, conn = self.config.get(name, {}), self._conn(name)
        t = c["type"]
        if t == "mongo":
            q = json.loads(query)
            _check_mongo(q)
            alias = c.get("collection_alias")
            if alias and q["collection"] not in alias:
                raise KeyError(f"unknown collection {q['collection']!r}; collections: {', '.join(alias)}")
            coll = conn[(alias or {}).get(q["collection"], q["collection"])]
            if "pipeline" in q:
                cur = coll.aggregate(q["pipeline"])
            else:
                cur = coll.find(q.get("filter", {}), q.get("projection"))
                if q.get("limit"):
                    cur = cur.limit(int(q["limit"]))
            return [_plain(d) for d, _ in zip(cur, range(MAX_ROWS))]
        if t == "postgres":
            with conn.cursor() as cur:
                cur.execute(query)
                cols = [d.name for d in cur.description or []]
                return [dict(zip(cols, r)) for r in cur.fetchmany(MAX_ROWS)]
        cur = conn.execute(query)
        cols = [d[0] for d in cur.description or []]
        return [dict(zip(cols, r)) for r in cur.fetchmany(MAX_ROWS)]

    def list(self, name: str) -> list[str]:
        c, conn = self.config.get(name, {}), self._conn(name)
        t = c["type"]
        if t == "mongo":
            alias = {v: k for k, v in c.get("collection_alias", {}).items()}
            names = conn.list_collection_names()
            return sorted(alias.get(n, n) for n in names if not alias or n in alias)
        if t == "sqlite":
            return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        if t == "duckdb":
            return [r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()]
        with conn.cursor() as cur:
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() ORDER BY 1")
            return [r[0] for r in cur.fetchall()]

    def close(self):
        for name, conn in self._open.items():
            # A pymongo Database turns any attribute into a Collection (which refuses bool()), so a
            # Mongo entry is closed through its client, never through getattr(db, "close").
            target = conn.client if self.config[name]["type"] == "mongo" else conn
            try:
                target.close()
            except Exception:
                pass
        self._open.clear()


SAMPLE_ROWS = 5
SAMPLE_VALUE_CHARS = 60
PREVIEW_SHOW = 600


def _sample(result) -> dict:
    """What the page shows of a result: the first rows as a small table, or the start of the text."""
    if isinstance(result, list) and result and all(isinstance(r, dict) for r in result[:SAMPLE_ROWS]):
        rows = json.loads(_json(result[:SAMPLE_ROWS]))
        cut = lambda v: v if not isinstance(v, str) or len(v) <= SAMPLE_VALUE_CHARS else v[:SAMPLE_VALUE_CHARS] + "…"
        cols = list(dict.fromkeys(k for r in rows for k in r))[:8]
        return {"sample": {"columns": cols, "rows": [[_short(cut(r.get(c))) for c in cols] for r in rows]}}
    text = result if isinstance(result, str) else _json(result)
    return {"preview": text[:PREVIEW_SHOW] + ("…" if len(text) > PREVIEW_SHOW else "")}


def _short(v):
    """Nested values (Mongo documents) are shown as short JSON."""
    if isinstance(v, (dict, list)):
        s = json.dumps(v, default=str)
        return s if len(s) <= SAMPLE_VALUE_CHARS else s[:SAMPLE_VALUE_CHARS] + "…"
    return v


MONGO_FORBIDDEN = {"$out", "$merge", "$function", "$accumulator", "$where"}


def _check_mongo(q):
    """Rejects operators that write (or run JavaScript), wherever they appear in the query."""
    if isinstance(q, dict):
        for k, v in q.items():
            if k in MONGO_FORBIDDEN:
                raise PermissionError(f"{k} is not allowed; queries are read-only")
            _check_mongo(v)
    elif isinstance(q, list):
        for v in q:
            _check_mongo(v)


def _sqlite_authorizer(action, *_):
    return sqlite3.SQLITE_DENY if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH) else sqlite3.SQLITE_OK


def _plain(doc):
    """A MongoDB document as plain JSON values."""
    return json.loads(_json(doc))


@dataclass
class ToolRuntime:
    """One agent run's tools and stored results."""
    databases: Databases
    sandbox: Sandbox
    storage: dict[str, Any] = field(default_factory=dict)
    n: int = 0

    def call(self, name: str, args: dict) -> ToolResult:
        self.n += 1
        key = f"var_call_{self.n}"
        start = time.time()
        event = {"tool": name, "system": args.get("db_name") or ("python" if name == "execute_python" else None),
                 "input": args.get("query") or args.get("code") or args.get("answer") or args.get("db_name")}
        answer = None
        try:
            if name == "query_db":
                result = self.databases.query(args["db_name"], args["query"])
                event["rows"] = len(result)
            elif name == "list_db":
                result = self.databases.list(args["db_name"])
                event["rows"] = len(result)
            elif name == "execute_python":
                result = self.sandbox.run(args["code"], self.storage)
            elif name == "return_answer":
                answer = str(args.get("answer") or "")
                result = "Answer recorded."
            else:
                raise KeyError(f"unknown tool {name!r}")
            ok = True
        except Exception as e:  # the model sees the error and can recover, as in the harness
            result, ok = f"{type(e).__name__}: {e}", False
        serialized = _json(result)
        if ok:
            self.storage[key] = result
            if len(serialized) > PREVIEW_CHARS:
                text = (f"{name} succeeded. The result is stored as `{key}` and is too long to show in full; "
                        f"the first {PREVIEW_CHARS} characters are:\n{serialized[:PREVIEW_CHARS]}")
                shown = PREVIEW_CHARS
            else:
                text = f"{name} succeeded. The result is stored as `{key}`:\n{serialized}"
                shown = len(serialized)
        else:
            shown = min(len(serialized), PREVIEW_CHARS)
            text = f"{name} failed:\n{serialized[:PREVIEW_CHARS]}"
        event.update(ok=ok, key=key if ok else None, result_chars=len(serialized), context_chars=shown,
                     duration_s=round(time.time() - start, 3))
        if not ok:
            event["error"] = serialized[:300]
        elif name != "return_answer":
            event.update(_sample(result))
        return ToolResult(text=text, event=event, answer=answer)

    def close(self):
        self.databases.close()
