"""The data catalog behind the "The data" page: every source system's tables, their columns and types,
row counts and a few sample rows, plus one consolidated Tapstate document.

It reads the same databases as the agents, with the same read-only connections (tools.Databases), so
the page shows exactly what the agents can reach. What to feature comes from data/<domain>/catalog.yaml
(labels, key columns, the customer whose rows are picked first, and the key-format table); without that
file every system of the source arm is listed with its first rows.

Values are shortened for display, and fields named in hide_fields (e-mail, phone) are replaced with
"(hidden)" wherever they appear, nested documents included.
"""
from __future__ import annotations

import datetime as dt
import decimal
import json
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from .config import Domain, expand
from .tools import Databases

SAMPLE = 3                 # rows shown per table
FEATURED_MAX = 2           # of which at most this many belong to the featured customer
VALUE_CHARS = 40
MONGO_SCAN = 50            # documents read to list a collection's fields
TTL_S = 600
HIDDEN = "(hidden)"


def load_config(domain: Domain, data_dir: Path) -> dict:
    path = data_dir / domain.name / "catalog.yaml"
    return expand(yaml.safe_load(path.read_text())) if path.is_file() else {}


def _value(v):
    if isinstance(v, str):
        return v if len(v) <= VALUE_CHARS else v[:VALUE_CHARS] + "…"
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return str(v)          # ObjectId and other driver types


def _clean(v, hide: set[str], cut_lists: bool = False):
    """Shortens values and hides private fields, recursively. cut_lists keeps a list's first item."""
    if isinstance(v, dict):
        return {k: (HIDDEN if k in hide and x is not None else _clean(x, hide, cut_lists)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        items = [_clean(x, hide, cut_lists) for x in v]
        if cut_lists and len(items) > 1:
            return items[:1] + [f"… {len(items) - 1} more"]
        return items
    return _value(v)


def _mongo_type(v) -> str:
    return {"str": "string", "int": "int", "float": "double", "bool": "bool", "dict": "object", "list": "array",
            "datetime": "date", "ObjectId": "objectId", "Decimal128": "decimal", "NoneType": "null"}.get(
        type(v).__name__, type(v).__name__)


def _quote(name: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in name.split("."))


class Catalog:
    def __init__(self, domain: Domain, data_dir: Path):
        self.domain = domain
        self.cfg = load_config(domain, data_dir)
        self.lock = threading.Lock()
        self.cached: dict | None = None
        self.built = 0.0

    def get(self) -> dict:
        with self.lock:
            if self.cached is None or time.time() - self.built > TTL_S:
                self.cached = self.build()
                self.built = time.time()
            return self.cached

    # --- building -------------------------------------------------------------------------------

    def build(self) -> dict:
        cfg = self.cfg
        hide = set(cfg.get("hide_fields", []))
        src = self.domain.arms[cfg.get("source_arm", "direct")]
        systems = []
        dbs = Databases(src.databases)
        try:
            order = list(cfg.get("systems", {})) or dbs.names()
            for name in [n for n in order if n in src.databases]:
                systems.append(self._system(dbs, name, cfg.get("systems", {}).get(name, {}), hide))
        finally:
            dbs.close()
        out = {"domain": self.domain.name, "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "featured": cfg.get("featured"), "systems": systems, "keys": cfg.get("key_formats", [])}
        st = cfg.get("state")
        if st and st.get("arm") in self.domain.arms:
            out["state"] = self._state(st, hide)
        return out

    def _system(self, dbs: Databases, name: str, sc: dict, hide: set[str]) -> dict:
        kind = dbs.config[name]["type"]
        out = {"id": name, "label": sc.get("label", name), "engine": ENGINES.get(kind, kind), "about": sc.get("about", ""),
               "keys": sc.get("keys", []), "tables": []}
        try:
            names = dbs.list(name)
        except Exception as e:     # one unreachable system must not take the whole page down
            out["error"] = f"{type(e).__name__}: {e}"[:300]
            return out
        first = sc.get("first")
        names.sort(key=lambda n: (n != first, n))
        for t in names:
            try:
                out["tables"].append(self._table(dbs, name, kind, t, sc.get("featured", {}).get(t), hide))
            except Exception as e:
                out["tables"].append({"name": t, "error": f"{type(e).__name__}: {e}"[:300]})
        return out

    def _table(self, dbs: Databases, db: str, kind: str, table: str, featured, hide: set[str]) -> dict:
        conn = dbs._conn(db)
        if kind == "mongo":
            alias = dbs.config[db].get("collection_alias", {})
            coll = conn[alias.get(table, table)]
            fields: dict[str, str] = {}
            for d in coll.find({}, limit=MONGO_SCAN):
                for k, v in d.items():
                    if fields.get(k) in (None, "null"):
                        fields[k] = _mongo_type(v)
            mine = list(coll.find(featured, limit=FEATURED_MAX)) if featured else []
            n_mine = coll.count_documents(featured) if featured else None
            others = list(coll.find({"_id": {"$nin": [d["_id"] for d in mine]}}, limit=SAMPLE - len(mine)))
            rows, count = mine + others, coll.estimated_document_count()
            mine_n = len(mine) if featured else None
        else:
            fields = self._columns(conn, kind, table)
            q = _quote(table)
            count = dbs.query(db, f"SELECT COUNT(*) AS n FROM {q}")[0]
            count = int(list(count.values())[0])
            mine, n_mine = [], None
            if featured:
                try:
                    mine = dbs.query(db, f"SELECT * FROM {q} WHERE {featured} LIMIT {FEATURED_MAX}")
                    n_mine = int(list(dbs.query(db, f"SELECT COUNT(*) AS n FROM {q} WHERE {featured}")[0].values())[0])
                except Exception:      # a condition that no longer fits the table: show plain rows instead
                    featured, mine, n_mine = None, [], None
            others = dbs.query(db, f"SELECT * FROM {q}" + (f" WHERE NOT ({featured})" if featured else "")
                               + f" LIMIT {SAMPLE - len(mine)}")
            rows, mine_n = mine + others, (len(mine) if featured else None)
        cols = list(fields)
        sample = [{c: _clean(r.get(c), hide) if c not in hide or r.get(c) is None else HIDDEN for c in cols} for r in rows]
        return {"name": table, "rows": count, "columns": [{"name": c, "type": fields[c]} for c in cols],
                "sample": sample, "featured_rows": mine_n, "featured_total": n_mine}

    @staticmethod
    def _columns(conn, kind: str, table: str) -> dict[str, str]:
        if kind == "sqlite":
            return {r[1]: r[2] or "" for r in conn.execute(f"PRAGMA table_info({_quote(table)})")}
        schema, _, name = table.rpartition(".")
        if kind == "duckdb":
            sql = "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ?"
            args = [name]
            if schema:
                sql, args = sql + " AND table_schema = ?", args + [schema]
            return {r[0]: r[1] for r in conn.execute(sql + " ORDER BY ordinal_position", args).fetchall()}
        with conn.cursor() as cur:       # postgres: the tables the role can see, in its search path
            if schema:
                cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s "
                            "AND table_schema = %s ORDER BY ordinal_position", (name, schema))
            else:
                cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s "
                            "AND table_schema = ANY (current_schemas(false)) ORDER BY ordinal_position", (name,))
            return {r[0]: r[1] for r in cur.fetchall()}

    def _state(self, st: dict, hide: set[str]) -> dict:
        arm = self.domain.arms[st["arm"]]
        db = st.get("database") or next(iter(arm.databases))
        dbs = Databases(arm.databases)
        try:
            kind = dbs.config[db]["type"]
            out = {"label": st.get("label", "Tapstate view"), "engine": ENGINES.get(kind, kind),
                   "collection": st.get("collection"), "about": st.get("about", "")}
            if kind == "mongo":
                conn = dbs._conn(db)
                coll = conn[dbs.config[db].get("collection_alias", {}).get(st["collection"], st["collection"])]
                doc = coll.find_one(st.get("filter", {}))
                out["rows"] = coll.estimated_document_count()
            else:
                q = _quote(st["collection"])
                found = dbs.query(db, f"SELECT * FROM {q}" + (f" WHERE {st['where']}" if st.get("where") else "") + " LIMIT 1")
                doc = found[0] if found else None
                out["rows"] = int(list(dbs.query(db, f"SELECT COUNT(*) AS n FROM {q}")[0].values())[0])
            out["document"] = _clean(doc, hide, cut_lists=True) if doc else None
            return out
        except Exception as e:
            return {"label": st.get("label", "Tapstate view"), "error": f"{type(e).__name__}: {e}"[:300]}
        finally:
            dbs.close()


ENGINES = {"postgres": "PostgreSQL", "sqlite": "SQLite", "duckdb": "DuckDB", "mongo": "MongoDB"}


def dumps(data: Any) -> str:
    return json.dumps(data, default=str)
