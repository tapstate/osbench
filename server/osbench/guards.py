"""Cost and abuse controls for live runs.

  - A daily budget in US dollars (default $30). Each live run reserves its worst-case cost before it
    starts, and the reservation is replaced by the real cost when it ends, so concurrent runs can
    never overshoot the cap. Days are UTC.
  - A per-visitor allowance of live runs per day (default 5; OSB_RUNS_PER_VERIFIED, default 20, once the
    visitor has verified an e-mail address, see gate.py), and one live run at a time per visitor.
  - A bounded queue: when every slot is busy and the queue is full, new live runs are refused.
  - An optional bot check (Cloudflare Turnstile) on every live run.
  - A switch that turns live runs off altogether.

When a live run is refused, the page offers the recorded replay of the same question instead, if there is one.
Spending is kept in a small SQLite file so a restart does not reset the day's budget.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@dataclass
class Price:
    """US dollars per million tokens. Cache reads and writes are charged at the input price, which
    overstates Bedrock's cache discount and so errs on the safe side."""
    input: float
    output: float

    def cost(self, tokens: dict) -> float:
        inp = tokens.get("input", 0) + tokens.get("cache_read", 0) + tokens.get("cache_write", 0)
        return (inp * self.input + tokens.get("output", 0) * self.output) / 1e6


class Refused(Exception):
    """A live run that may not start. code is shown to the page; replay says whether to offer one."""
    def __init__(self, code: str, message: str, status: int = 429):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class Ledger:
    """Spend and visitor counts per UTC day, in SQLite."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS spend (run_id TEXT PRIMARY KEY, day TEXT, usd REAL, final INTEGER,
                                              model TEXT, visitor TEXT, at REAL);
            CREATE INDEX IF NOT EXISTS spend_day ON spend(day);""")

    def spent(self, day: str | None = None) -> float:
        with self.lock:
            (v,) = self.db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE day = ?", (day or today(),)).fetchone()
        return float(v)

    def visitor_runs(self, visitor: str, day: str | None = None) -> int:
        with self.lock:
            (n,) = self.db.execute("SELECT COUNT(*) FROM spend WHERE day = ? AND visitor = ?",
                                   (day or today(), visitor)).fetchone()
        return int(n)

    def reserve(self, run_id: str, usd: float, model: str, visitor: str, cap: float, per_visitor: int) -> None:
        """Atomically checks the budget and the visitor's allowance, then books the reservation."""
        day = today()
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                (spent,) = self.db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE day = ?", (day,)).fetchone()
                (mine,) = self.db.execute("SELECT COUNT(*) FROM spend WHERE day = ? AND visitor = ?",
                                          (day, visitor)).fetchone()
                if spent + usd > cap:
                    raise Refused("budget", "Today's budget for live runs is used up. Live runs come back "
                                            "at 00:00 UTC.")
                if mine >= per_visitor:
                    raise Refused("visitor_limit", f"You have used today's {per_visitor} live runs. Your live runs "
                                                   "reset at 00:00 UTC.")
                self.db.execute("INSERT INTO spend VALUES (?, ?, ?, 0, ?, ?, ?)",
                                (run_id, day, usd, model, visitor, time.time()))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def settle(self, run_id: str, usd: float) -> None:
        with self.lock:
            self.db.execute("UPDATE spend SET usd = ?, final = 1 WHERE run_id = ?", (usd, run_id))


class Guards:
    def __init__(self, ledger: Ledger, prices: dict[str, Price], daily_usd: float = 30.0, per_visitor: int = 5,
                 max_queue: int = 8, reserve_tokens: int = 400_000, live: bool = True, per_verified: int | None = None,
                 turnstile_site_key: str | None = None, turnstile_secret: str | None = None, salt: str | None = None):
        self.ledger = ledger
        self.prices = prices
        self.daily_usd = daily_usd
        self.per_visitor = per_visitor
        self.per_verified = per_verified if per_verified is not None else per_visitor
        self.max_queue = max_queue
        self.reserve_tokens = reserve_tokens      # worst case per run, both agents together
        self.live = live
        self.turnstile_site_key = turnstile_site_key
        self.turnstile_secret = turnstile_secret
        self.salt = salt or os.urandom(16).hex()
        self.active: dict[str, str] = {}           # visitor -> live run id in progress

    @classmethod
    def from_env(cls, prices: dict[str, Price], data_dir: Path) -> "Guards":
        env = os.environ.get
        return cls(Ledger(env("OSB_LEDGER", str(data_dir.parent / "var" / "ledger.db"))), prices,
                   daily_usd=float(env("OSB_DAILY_BUDGET_USD", "30")), per_visitor=int(env("OSB_RUNS_PER_VISITOR", "5")),
                   max_queue=int(env("OSB_MAX_QUEUE", "8")), reserve_tokens=int(env("OSB_RESERVE_TOKENS", "400000")),
                   per_verified=int(env("OSB_RUNS_PER_VERIFIED", "20")),
                   live=env("OSB_LIVE", "on").lower() not in ("off", "0", "false", "no"),
                   turnstile_site_key=env("OSB_TURNSTILE_SITE_KEY") or None,
                   turnstile_secret=env("OSB_TURNSTILE_SECRET") or None, salt=env("OSB_VISITOR_SALT") or None)

    def visitor(self, ip: str) -> str:
        """A visitor is a salted hash of their address for the day; the address itself is not kept."""
        return hashlib.sha256(f"{self.salt}|{today()}|{ip}".encode()).hexdigest()[:16]

    def estimate(self, model: str, agents: int = 2) -> float:
        """The worst case of one run: reserve_tokens covers two agents; a three-agent run books more."""
        p = self.prices.get(model)
        if p is None:
            return 0.0
        return p.cost({"input": self.reserve_tokens * agents / 2})

    def cost(self, model: str, arms: dict) -> float:
        p = self.prices.get(model)
        if p is None:
            return 0.0
        return round(sum(p.cost(a.get("tokens", {})) for a in arms.values()), 6)

    def allowance(self, verified: bool = False) -> int:
        return max(self.per_visitor, self.per_verified) if verified else self.per_visitor

    def admit(self, run_id: str, model: str, visitor: str, queue_len: int, agents: int = 2, verified: bool = False) -> float:
        """Raises Refused, or books the run's reservation and returns it."""
        if not self.live:
            raise Refused("live_off", "Live runs are switched off right now.", 503)
        if model not in self.prices:
            raise Refused("unpriced", "This model has no price set, so live runs with it are off.", 503)
        if visitor in self.active:
            raise Refused("one_at_a_time", "You already have a live run in progress. Wait for its verdict first.")
        if queue_len >= self.max_queue:
            raise Refused("busy", "Every live slot is busy and the queue is full. Try again in a minute.")
        usd = self.estimate(model, agents)
        self.ledger.reserve(run_id, usd, model, visitor, self.daily_usd, self.allowance(verified))
        self.active[visitor] = run_id
        return usd

    def finish(self, run_id: str, visitor: str, usd: float) -> None:
        self.ledger.settle(run_id, usd)
        if self.active.get(visitor) == run_id:
            del self.active[visitor]

    async def check_bot(self, token: str | None, ip: str) -> None:
        if not self.turnstile_secret:
            return
        if not token:
            raise Refused("bot_check", "Please complete the check before starting a live run.", 403)
        import httpx
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                             data={"secret": self.turnstile_secret, "response": token, "remoteip": ip})
        if not r.json().get("success"):
            raise Refused("bot_check", "The check did not pass. Please try again.", 403)

    def status(self, visitor: str, model: str | None = None, verified: bool = False) -> dict:
        per_day = self.allowance(verified)
        spent = self.ledger.spent()
        left = max(0.0, self.daily_usd - spent)
        mine = self.ledger.visitor_runs(visitor)
        est = self.estimate(model) if model else 0.0
        reason = None
        if not self.live:
            reason = "live_off"
        elif left < est or left <= 0:
            reason = "budget"
        elif mine >= per_day:
            reason = "visitor_limit"
        return {"live": reason is None, "reason": reason,
                "budget": {"daily_usd": self.daily_usd, "spent_usd": round(spent, 2), "left_usd": round(left, 2)},
                "visitor": {"runs_left": max(0, per_day - mine), "per_day": per_day,
                            "running": visitor in self.active},
                "turnstile_site_key": self.turnstile_site_key}
