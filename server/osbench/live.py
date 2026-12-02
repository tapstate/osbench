"""Expected answers computed from the live sources, at the moment a run starts.

The change generator keeps writing into banksrc while visitors watch, so a fixed expected answer
would go wrong within minutes. A question with a `live` block (data/<domain>/live.json) has its
expected answer computed from banksrc instead:

  {"answer": ["count", "$n"], "sql": {"n": "SELECT count(*) FROM cards.cards WHERE ..."}}

Each query returns one value, put in place of its "$name". Queries may use %(today)s, the site's
date (ISO text, as banksrc stores dates), and %(now)s, the site's time as 'YYYY-MM-DD HH:MM' text
(as retailsrc stores timestamps), and must write a literal % as %%. A query that returns a list
(array_agg) fills an "ids" answer; aggregate it with coalesce(..., '{}') so no rows give [].

A run's answer counts as correct if it matches the expected answer at any moment of the run: the
checker computes it at the start, every POLL_S seconds while the agents work, and at the end, and
keeps each distinct value. If more than one was seen, the verdict says the data moved.

The nightly load records each question's expected answer as of the load (warehouse_answers.json),
so the verdict can tell a stale answer (right as of 00:00, wrong now) from a plain wrong one.

Settings: OSB_ORACLE_DSN (the osb_oracle role, deploy/banksrc-roles.sql; unset means fixed answers),
OSB_SITE_TZ (default Asia/Singapore), OSB_ORACLE_POLL_S (default 2), OSB_WAREHOUSE_ANSWERS.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

POLL_S = float(os.environ.get("OSB_ORACLE_POLL_S", "2"))


def site_tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("OSB_SITE_TZ", "Asia/Singapore"))


# What a question's "{now}" calls the zone. Python names some zones only by offset ("+08").
TZ_LABELS = {"Asia/Singapore": "SGT", "Asia/Kolkata": "IST"}


def tz_label(at: datetime) -> str:
    return TZ_LABELS.get(str(getattr(at.tzinfo, "key", "")), at.tzname() or "")


def render(text: str, at: datetime) -> str:
    """Fills {now} and {today} in a question's text with the site's clock."""
    return text.replace("{now}", at.strftime("%Y-%m-%d %H:%M ") + tz_label(at)).replace(
        "{today}", at.date().isoformat())


def fill(spec, values: dict):
    """Puts each query's value in place of its "$name" in an answer spec."""
    if isinstance(spec, str) and spec.startswith("$"):
        v = values[spec[1:]]
        if isinstance(v, Decimal):
            v = float(v)
        if isinstance(v, float):
            v = round(v, 2)
        return 0 if v is None else v
    if isinstance(spec, list):
        return [fill(s, values) for s in spec]
    return spec


@dataclass
class Expected:
    """Every distinct expected answer seen during one run, the first one at its start."""
    specs: list = field(default_factory=list)
    at_load: list | None = None       # as of the nightly copy, if recorded
    error: str | None = None

    def add(self, spec):
        if spec not in self.specs:
            self.specs.append(spec)

    @property
    def moved(self) -> bool:
        return len(self.specs) > 1


class Oracle:
    def __init__(self, dsn: str, answers_file: str | None = None, poll_s: float = POLL_S):
        self.dsn = dsn
        self.answers_file = answers_file
        self.poll_s = poll_s
        self.tz = site_tz()

    @classmethod
    def from_env(cls) -> "Oracle | None":
        dsn = os.environ.get("OSB_ORACLE_DSN")
        return cls(dsn, os.environ.get("OSB_WAREHOUSE_ANSWERS")) if dsn else None

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def _connect(self):
        import psycopg
        conn = psycopg.connect(self.dsn, autocommit=True)
        conn.execute("SET default_transaction_read_only = on")
        return conn

    def compute(self, live: dict, at: datetime | None = None, conn=None) -> list:
        """The expected answer spec, from one consistent snapshot of the sources."""
        at = at or self.now()
        own = conn is None
        conn = conn or self._connect()
        try:
            # One REPEATABLE READ transaction, so all of a question's queries see the same moment.
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                values = {}
                for name, sql in live["sql"].items():
                    row = conn.execute(sql, {"today": at.date().isoformat(), "now": at.strftime("%Y-%m-%d %H:%M")}).fetchone()
                    values[name] = row[0] if row else None
            return fill(live["answer"], values)
        finally:
            if own:
                conn.close()

    def at_load(self, question_id: str) -> list | None:
        if not self.answers_file or not Path(self.answers_file).is_file():
            return None
        try:
            return json.loads(Path(self.answers_file).read_text())["answers"].get(question_id)
        except (OSError, ValueError, KeyError):
            return None

    async def watch(self, live: dict, at: datetime, expected: Expected, stop: asyncio.Event):
        """Polls the expected answer until `stop` is set, then takes one last reading."""
        conn = await asyncio.to_thread(self._connect)
        try:
            while True:
                try:
                    await asyncio.wait_for(stop.wait(), self.poll_s)
                    final = True
                except asyncio.TimeoutError:
                    final = False
                try:
                    expected.add(await asyncio.to_thread(self.compute, live, at, conn))
                except Exception as e:      # a failed poll must not end the run
                    expected.error = f"{type(e).__name__}: {e}"
                if final:
                    return
        finally:
            await asyncio.to_thread(conn.close)


def write_load_answers(oracle: Oracle, questions, path: Path, loaded_at: datetime):
    """Records every live question's expected answer as of the nightly load."""
    out = {"loaded_at": loaded_at.isoformat(timespec="seconds"), "written_at": time.time(), "answers": {}}
    conn = oracle._connect()
    try:
        for q in questions:
            if q.live:
                out["answers"][q.id] = oracle.compute(q.live, loaded_at, conn)
    finally:
        conn.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1))
    tmp.replace(path)
    return out
