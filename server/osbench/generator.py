"""The source change generator: business events written into banksrc all day, so the demo shows
whether each agent's data is current, and the nightly reset and warehouse load.

Every event is one Postgres transaction against banksrc, the database Tapstate captures changes
from and the direct sources agent reads (through its per-system roles). Events follow the
sources' own rules, so the six systems stay consistent with each other:

  core banking  debits and credits, each with its balance update; a debit never takes the
                available balance (less any hold) below zero
  cards         freezes and unfreezes; a card stays linked to its account
  payments      mandates paused, resumed and executed (an execution is a debit on its account,
                and moves the next debit date on)
  lending       loan instalments (EMIs in the Indian data): a debit on the borrower's savings
                account, outstanding lowered by the principal part, one month of tenure gone,
                next due date a month on
  insurance     premium payments: a debit, next premium date on by the policy's frequency
  CRM           service requests opened and closed, segment changes

Values (statuses, channels, descriptions, amounts, currency) are drawn from the data itself, so new
rows look like the published ones, in either the Indian or the Singapore edition of the bank: the
channel for a mandate or instalment is the first of the edition's names found in the data
(PayNow or UPI for instant mandates, GIRO or NACH for the rest), and a loan payment is described
the way the data describes it ("Instalment <loan>" or "EMI <loan>").

Customers named in single-customer questions are never touched, so those questions keep their
fixed answers (live.json "protected_customers").

The generator is seeded: the same seed and day give the same sequence of events from the same
starting state. Accounts get a fixed activity weight, so a few are busy and most are quiet, as in
the dataset, where 300 to 600 of 1,306 accounts move on a given day.

Nightly, at 00:00 site time: writes pause, banksrc is restored to its baseline (osb_baseline, a
copy saved once with --save-baseline), the generator waits until Tapstate's view matches the
sources, copies the view into the warehouse, records each live question's answer as of the load,
and starts writing again.
"""
from __future__ import annotations

import calendar
import json
import logging
import math
import random
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("osbench.generator")

SCHEMAS = ("cbs", "cards", "lending", "payments", "crm", "insurance")
BASELINE = "osb_baseline"
# Parents before children: restored in this order, deleted from in the reverse one.
CBS_ORDER = ("customers", "accounts", "account_holders", "transactions", "cheques", "deposits")

# Events per hour of the site's day (proposed rates in docs/PLAN.md, core banking slowed from
# 1 per second so a day's transactions stay near the dataset's own volume; a setting).
RATES = {"txn": 360, "card": 60, "mandate": 60, "emi": 6, "premium": 6, "request": 6, "segment": 2}

# The sources' vocabulary, as in the published data (checked against it on start).
CARD_FROZEN, CARD_ACTIVE = "frozen", "active"
MANDATE_ACTIVE, MANDATE_PAUSED = "active", "paused"
REQUEST_OPEN = "OPEN"
# Debit channels, in order of preference, for mandates and loan and premium payments. The Singapore
# edition's names come first; the Indian ones are for the data as published.
INSTANT_MANDATES = ("PAYNOW", "UPI")          # mandate_type prefixes paid over the instant rail
INSTANT_CHANNELS = ("paynow", "upi")
BATCH_CHANNELS = ("giro", "nach", "neft")
SEGMENTS = ("MASS", "AFFLUENT", "HNI")
MONTHS = {"monthly": 1, "quarterly": 3, "half_yearly": 6, "half-yearly": 6, "yearly": 12, "annual": 12, "annually": 12}


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def next_date(text: str | None, frequency: str | None, today: date) -> str | None:
    """A due date moved on by one period of its frequency (weekly, monthly, quarterly, yearly)."""
    try:
        d = date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        d = today
    f = (frequency or "monthly").lower()
    d = d + timedelta(days=7) if f == "weekly" else add_months(d, MONTHS.get(f, 1))
    return d.isoformat()


def money(x) -> float:
    return round(float(x), 2)


@dataclass
class Stats:
    started_at: float = field(default_factory=time.time)
    events_today: int = 0
    by_kind: dict = field(default_factory=dict)
    last_write: str | None = None
    lags: list = field(default_factory=list)
    warehouse_loaded_at: str | None = None
    paused: bool = False

    def count(self, kind: str):
        self.events_today += 1
        self.by_kind[kind] = self.by_kind.get(kind, 0) + 1
        self.last_write = datetime.now().astimezone().isoformat(timespec="seconds")

    def lag_s(self):
        if not self.lags:
            return None
        s = sorted(self.lags)
        return round(s[len(s) // 2], 2)

    def as_dict(self) -> dict:
        return {"updated_at": time.time(), "last_write": self.last_write, "events_today": self.events_today,
                "by_kind": self.by_kind, "lag_s": self.lag_s(), "warehouse_loaded_at": self.warehouse_loaded_at,
                "paused": self.paused}


class Generator:
    """Writes one event at a time into banksrc. `conn` is a psycopg connection with write access."""

    def __init__(self, conn, seed: int = 7, today: date | None = None, protected: set[str] | None = None,
                 rates: dict | None = None):
        self.conn = conn
        self.seed = seed
        self.today = today or date.today()
        self.rng = random.Random(f"{seed}:{self.today.isoformat()}")
        self.protected = set(protected or ())
        self.rates = {**RATES, **(rates or {})}
        self.stats = Stats()
        self._n = 0
        self.load()

    # --- what the generator knows about the sources ------------------------------------------
    def q(self, sql, args=None):
        return self.conn.execute(sql, args).fetchall()

    def load(self):
        """Reads the ids and vocabulary the events draw from. Balances are always re-read in the
        event's own transaction, never cached."""
        prot = list(self.protected)
        self.accounts = self.q("SELECT account_id, customer_id, account_type FROM cbs.accounts "
                               "WHERE customer_id <> ALL(%s) ORDER BY account_id", (prot,))
        if not self.accounts:
            raise RuntimeError("banksrc has no accounts to write to")
        wr = random.Random(f"{self.seed}:weights")
        # Lognormal activity: a few accounts take most of the day's transactions.
        self.weights = [wr.lognormvariate(0, 1.4) for _ in self.accounts]
        self.savings = {}
        for acc, cust, typ in self.accounts:
            if typ == "SAVINGS":
                self.savings.setdefault(cust, []).append(acc)
        # Transactions as published, by (direction, channel): their amounts and descriptions.
        rows = self.q("SELECT direction, channel, amount, description FROM cbs.transactions")
        self.txn_kinds: dict[tuple, list] = {}
        for d, c, a, desc in rows:
            self.txn_kinds.setdefault((d, c), []).append((float(a), desc))
        if not self.txn_kinds:
            raise RuntimeError("banksrc has no transactions to learn amounts and channels from")
        self.channels = {d: [c for (dd, c) in self.txn_kinds if dd == d] for d in ("debit", "credit")}
        if not self.channels["debit"] or not self.channels["credit"]:
            raise RuntimeError("expected both debit and credit transactions in cbs.transactions")
        st = {r[0] for r in self.q("SELECT DISTINCT status FROM cards.cards")}
        missing = {CARD_FROZEN, CARD_ACTIVE} - st
        if missing:
            raise RuntimeError(f"card statuses {missing} not in the data (found {sorted(st)})")
        st = {r[0] for r in self.q("SELECT DISTINCT status FROM payments.mandates")}
        missing = {MANDATE_ACTIVE, MANDATE_PAUSED} - st
        if missing:
            raise RuntimeError(f"mandate statuses {missing} not in the data (found {sorted(st)})")
        closed = self.q("SELECT status, count(*) FROM crm.service_requests WHERE status <> %s "
                        "GROUP BY 1 ORDER BY 2 DESC LIMIT 1", (REQUEST_OPEN,))
        self.request_closed = closed[0][0] if closed else "CLOSED"
        self.loan_status = self._top("SELECT status FROM lending.loans")
        self.policy_status = self._top("SELECT status FROM insurance.policies")
        # How the data names a loan payment: "Instalment" in the Singapore edition, "EMI" in the Indian one.
        word = self._top("SELECT split_part(description, ' ', 1) FROM cbs.transactions "
                         "WHERE description ~* '^(instalment|installment|emi) '")
        sgd = self.q("SELECT 1 FROM cbs.accounts WHERE currency = 'SGD' LIMIT 1")
        self.instalment = word or ("Instalment" if sgd else "EMI")

    def _top(self, sql):
        rows = self.q(f"SELECT s, count(*) FROM ({sql}) x(s) GROUP BY 1 ORDER BY 2 DESC LIMIT 1")
        return rows[0][0] if rows else None

    def cust_of_account(self, account_id):
        r = self.q("SELECT customer_id FROM cbs.accounts WHERE account_id = %s", (account_id,))
        return r[0][0] if r else None

    def ref(self) -> str:
        self._n += 1
        return f"GEN{self.today:%y%m%d}{self.rng.randrange(10**8):08d}{self._n % 100:02d}"

    # --- core banking -----------------------------------------------------------------------
    def post(self, account_id: str, direction: str, amount: float, channel: str, description: str) -> str | None:
        """One transaction and its balance update, in the caller's database transaction. A debit
        that the available balance (less holds) cannot cover is not posted."""
        row = self.q("SELECT available_balance, hold_amount FROM cbs.accounts WHERE account_id = %s FOR UPDATE",
                     (account_id,))
        if not row:
            return None
        bal, hold = float(row[0][0] or 0), float(row[0][1] or 0)
        amount = money(amount)
        if amount <= 0 or (direction == "debit" and bal - hold < amount):
            return None
        new = money(bal - amount if direction == "debit" else bal + amount)
        ref = self.ref()
        self.conn.execute("INSERT INTO cbs.transactions (reference_id, account_id, txn_date, description, amount, "
                          "direction, channel, balance_after) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                          (ref, account_id, self.today.isoformat(), description, amount, direction, channel, new))
        self.conn.execute("UPDATE cbs.accounts SET available_balance = %s WHERE account_id = %s", (new, account_id))
        return ref

    def ev_txn(self):
        acc = self.rng.choices(self.accounts, self.weights)[0][0]
        direction = "debit" if self.rng.random() < 0.6 else "credit"
        channel = self.rng.choice(self.channels[direction])
        amount, desc = self.rng.choice(self.txn_kinds[(direction, channel)])
        return self.post(acc, direction, amount, channel, desc)

    def _channel(self, *prefer: str) -> str:
        """The first of `prefer` that the data has as a debit channel, else its first debit channel."""
        have = {c.lower(): c for c in self.channels["debit"]}
        for p in prefer:
            if p in have:
                return have[p]
        return self.channels["debit"][0]

    # --- the other systems ------------------------------------------------------------------
    def _pick(self, sql, args=()):
        rows = self.q(sql, args)
        return self.rng.choice(rows) if rows else None

    def _unprotected_accounts_sql(self, col: str) -> str:
        return f"{col} NOT IN (SELECT account_id FROM cbs.accounts WHERE customer_id = ANY(%s))"

    def ev_card(self):
        """Freezes an active card or unfreezes a frozen one, about one unfreeze for two freezes."""
        to = CARD_FROZEN if self.rng.random() < 0.6 else CARD_ACTIVE
        frm = CARD_ACTIVE if to == CARD_FROZEN else CARD_FROZEN
        prot = [int(a[2:]) for a, c, _ in self.q("SELECT account_id, customer_id, '' FROM cbs.accounts "
                                                   "WHERE customer_id = ANY(%s)", (list(self.protected),))]
        card = self._pick("SELECT card_id, account_no FROM cards.cards WHERE status = %s AND account_no <> ALL(%s) "
                          "ORDER BY card_id, account_no", (frm, prot))
        if not card:
            return None
        self.conn.execute("UPDATE cards.cards SET status = %s WHERE card_id = %s AND account_no = %s", (to, *card))
        return card[0]

    def ev_mandate(self):
        """Pauses, resumes or executes a mandate; executions are the most common."""
        prot = [f"%/{a}" for a, in self.q("SELECT account_id FROM cbs.accounts WHERE customer_id = ANY(%s)",
                                          (list(self.protected),))]
        r = self.rng.random()
        if r < 0.2:
            m = self._pick("SELECT mandate_id FROM payments.mandates WHERE status = %s AND NOT debit_account LIKE ANY(%s) "
                           "ORDER BY 1", (MANDATE_ACTIVE, prot))
            if m:
                self.conn.execute("UPDATE payments.mandates SET status = %s WHERE mandate_id = %s", (MANDATE_PAUSED, m[0]))
            return m and m[0]
        if r < 0.4:
            m = self._pick("SELECT mandate_id FROM payments.mandates WHERE status = %s AND NOT debit_account LIKE ANY(%s) "
                           "ORDER BY 1", (MANDATE_PAUSED, prot))
            if m:
                self.conn.execute("UPDATE payments.mandates SET status = %s WHERE mandate_id = %s", (MANDATE_ACTIVE, m[0]))
            return m and m[0]
        m = self._pick("SELECT mandate_id, debit_account, payee, amount, frequency, next_debit_date, mandate_type "
                       "FROM payments.mandates WHERE status = %s AND NOT debit_account LIKE ANY(%s) ORDER BY 1",
                       (MANDATE_ACTIVE, prot))
        if not m:
            return None
        mid, debit_account, payee, amount, freq, nxt, mtype = m
        instant = str(mtype).upper().startswith(INSTANT_MANDATES)
        channel = self._channel(*(INSTANT_CHANNELS if instant else BATCH_CHANNELS))
        if not self.post(debit_account.split("/", 1)[1], "debit", float(amount), channel, f"{mtype} {payee} {mid}"):
            return None
        self.conn.execute("UPDATE payments.mandates SET next_debit_date = %s WHERE mandate_id = %s",
                          (next_date(nxt, freq, self.today), mid))
        return mid

    def ev_emi(self):
        """One loan instalment from the borrower's savings account: outstanding down by the principal part."""
        prot = [c.split("_", 1)[1].lower() for c in self.protected]
        loan = self._pick("SELECT loan_id, borrower_ref, outstanding, rate, emi, remaining_tenure_months, next_due_date "
                          "FROM lending.loans WHERE status = %s AND outstanding > 0 AND borrower_ref <> ALL(%s) "
                          "ORDER BY 1, 2", (self.loan_status, prot))
        if not loan:
            return None
        lid, bref, out, rate, emi, tenure, due = loan
        accs = self.savings.get("CUST_" + bref.upper())
        if not accs:
            return None
        out, emi = float(out), float(emi)
        principal = min(out, max(0.0, emi - out * float(rate or 0) / 1200))
        if not self.post(accs[0], "debit", emi, self._channel(*BATCH_CHANNELS), f"{self.instalment} {lid}"):
            return None
        self.conn.execute("UPDATE lending.loans SET outstanding = %s, remaining_tenure_months = GREATEST(0, "
                          "remaining_tenure_months - 1), next_due_date = %s WHERE loan_id = %s AND borrower_ref = %s",
                          (money(out - principal), next_date(due, "monthly", self.today), lid, bref))
        return lid

    def ev_premium(self):
        prot = ["OURB:" + c.split("_", 1)[1] for c in self.protected]
        pol = self._pick("SELECT policy_id, policyholder_ref, premium, frequency, next_premium_date, insurer "
                         "FROM insurance.policies WHERE status = %s AND policyholder_ref <> ALL(%s) ORDER BY 1",
                         (self.policy_status, prot))
        if not pol:
            return None
        pid, ref, premium, freq, nxt, insurer = pol
        accs = self.savings.get("CUST_" + ref.split(":", 1)[1])
        if not accs or not self.post(accs[0], "debit", float(premium), self._channel(*BATCH_CHANNELS), f"Premium {insurer} {pid}"):
            return None
        self.conn.execute("UPDATE insurance.policies SET next_premium_date = %s WHERE policy_id = %s",
                          (next_date(nxt, freq, self.today), pid))
        return pid

    def ev_request(self):
        """Opens a service request like an existing one, or closes an open one."""
        prot = [a for a, in self.q("SELECT account_id FROM cbs.accounts WHERE customer_id = ANY(%s)",
                                   (list(self.protected),))]
        if self.rng.random() < 0.5:
            r = self._pick("SELECT _id FROM crm.service_requests WHERE status = %s AND account_id <> ALL(%s) ORDER BY 1",
                           (REQUEST_OPEN, prot))
            if r:
                self.conn.execute("UPDATE crm.service_requests SET status = %s WHERE _id = %s", (self.request_closed, r[0]))
            return r and r[0]
        t = self._pick("SELECT category, description, priority FROM crm.service_requests ORDER BY _id")
        acc = self.rng.choices(self.accounts, self.weights)[0][0]
        if not t:
            return None
        rid = f"SRG{self.today:%y%m%d}{self.rng.randrange(10**6):06d}"
        now = datetime.now().astimezone()
        self.conn.execute("INSERT INTO crm.service_requests (_id, request_id, category, description, "
                          "related_transaction_id, account_id, status, priority, created_at, eta) "
                          "VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                          (rid, rid, t[0], t[1], acc, REQUEST_OPEN, t[2], now.isoformat(timespec="seconds"),
                           (self.today + timedelta(days=3)).isoformat()))
        return rid

    def ev_segment(self):
        """Moves a customer one segment up or down."""
        prot = [c.replace("_", "-", 1) for c in self.protected]
        c = self._pick("SELECT _id, segment FROM crm.crm_customers WHERE segment = ANY(%s) AND _id <> ALL(%s) "
                       "ORDER BY 1", (list(SEGMENTS), prot))
        if not c:
            return None
        i = SEGMENTS.index(c[1])
        j = i + 1 if i == 0 else i - 1 if i == len(SEGMENTS) - 1 else i + self.rng.choice((-1, 1))
        self.conn.execute("UPDATE crm.crm_customers SET segment = %s WHERE _id = %s", (SEGMENTS[j], c[0]))
        return c[0]

    def event(self, kind: str):
        """One event in its own transaction. Returns what it changed, or None if nothing fit."""
        fn = getattr(self, f"ev_{kind}")
        with self.conn.transaction():
            out = fn()
        if out:
            self.stats.count(kind)
        return out

    def next_kind(self) -> tuple[float, str]:
        """Seconds to the next event and its kind: a Poisson process at the summed rate."""
        total = sum(self.rates.values())
        wait = self.rng.expovariate(total / 3600.0)
        kind = self.rng.choices(list(self.rates), list(self.rates.values()))[0]
        return wait, kind


# --- the nightly reset and the warehouse --------------------------------------------------------
def tables(conn, schema: str) -> list[str]:
    rows = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s "
                        "AND table_type = 'BASE TABLE'", (schema,)).fetchall()
    names = [r[0] for r in rows]
    if schema == "cbs":
        names = [t for t in CBS_ORDER if t in names] + sorted(set(names) - set(CBS_ORDER))
    return sorted(names) if schema != "cbs" else names


def primary_key(conn, schema: str, table: str) -> list[str]:
    rows = conn.execute("""SELECT a.attname FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY array_position(i.indkey, a.attnum)""",
                        (f"{schema}.{table}",)).fetchall()
    if not rows:
        raise RuntimeError(f"{schema}.{table} has no primary key")
    return [r[0] for r in rows]


def columns(conn, schema: str, table: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s "
                                       "AND table_name = %s ORDER BY ordinal_position", (schema, table)).fetchall()]


def save_baseline(conn):
    """Copies every source table into osb_baseline (as <schema>__<table>), the state the nightly
    reset restores. Run once, on the published data, with the generator stopped."""
    with conn.transaction():
        conn.execute(f"DROP SCHEMA IF EXISTS {BASELINE} CASCADE")
        conn.execute(f"CREATE SCHEMA {BASELINE}")
        conn.execute(f"REVOKE ALL ON SCHEMA {BASELINE} FROM PUBLIC")
        for s in SCHEMAS:
            for t in tables(conn, s):
                conn.execute(f'CREATE TABLE {BASELINE}."{s}__{t}" AS TABLE {s}."{t}"')


def reset(conn) -> dict:
    """Restores banksrc to its baseline in one transaction, changing only rows that differ, so
    change capture sees as few changes as possible. Returns rows deleted, updated or inserted."""
    out = {}
    with conn.transaction():
        plan = [(s, t) for s in SCHEMAS for t in tables(conn, s)]
        for s, t in reversed(plan):          # children first: rows not in the baseline
            pk = ", ".join(f'"{c}"' for c in primary_key(conn, s, t))
            cur = conn.execute(f'DELETE FROM {s}."{t}" WHERE ({pk}) NOT IN (SELECT {pk} FROM {BASELINE}."{s}__{t}")')
            out[f"{s}.{t}"] = {"deleted": cur.rowcount}
        for s, t in plan:                    # parents first: rows changed or removed since
            keys = primary_key(conn, s, t)
            cols = columns(conn, s, t)
            pk = ", ".join(f'"{c}"' for c in keys)
            quoted = ", ".join(f'"{c}"' for c in cols)
            sets = ", ".join(f'"{c}" = EXCLUDED."{c}"' for c in cols if c not in keys) or None
            conflict = f"DO UPDATE SET {sets}" if sets else "DO NOTHING"
            cur = conn.execute(f'INSERT INTO {s}."{t}" ({quoted}) SELECT {quoted} FROM {BASELINE}."{s}__{t}" '
                               f'EXCEPT SELECT {quoted} FROM {s}."{t}" ON CONFLICT ({pk}) {conflict}')
            out.setdefault(f"{s}.{t}", {})["restored"] = cur.rowcount
    return out


SOURCE_SIGNATURE = {
    "transactions": "SELECT count(*) FROM cbs.transactions",
    "balance": "SELECT round(coalesce(sum(available_balance), 0)::numeric, 2) FROM cbs.accounts",
    "frozen_cards": f"SELECT count(*) FROM cards.cards WHERE status = '{CARD_FROZEN}'",
    "active_mandates": f"SELECT count(*) FROM payments.mandates WHERE status = '{MANDATE_ACTIVE}'",
    "outstanding": "SELECT round(coalesce(sum(outstanding), 0)::numeric, 2) FROM lending.loans",
    "open_requests": f"SELECT count(*) FROM crm.service_requests WHERE status = '{REQUEST_OPEN}'",
    "hni": "SELECT count(*) FROM crm.crm_customers WHERE segment = 'HNI'",
}


def source_signature(conn) -> dict:
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return {k: float(conn.execute(sql).fetchone()[0]) for k, sql in SOURCE_SIGNATURE.items()}


def view_signature(coll) -> dict:
    """The same figures from Tapstate's view (one document per customer)."""
    def one(pipeline):
        r = list(coll.aggregate(pipeline))
        return float(r[0]["n"]) if r else 0.0
    acc = [{"$unwind": "$accounts"}]
    return {
        "transactions": one(acc + [{"$group": {"_id": None, "n": {"$sum": {"$size": {"$ifNull": ["$accounts.transactions", []]}}}}}]),
        "balance": round(one(acc + [{"$group": {"_id": None, "n": {"$sum": "$accounts.available_balance"}}}]), 2),
        "frozen_cards": one([{"$unwind": "$cards"}, {"$match": {"cards.status": CARD_FROZEN}}, {"$count": "n"}]),
        "active_mandates": one([{"$unwind": "$mandates"}, {"$match": {"mandates.status": MANDATE_ACTIVE}}, {"$count": "n"}]),
        "outstanding": round(one([{"$unwind": "$loans"}, {"$group": {"_id": None, "n": {"$sum": "$loans.outstanding"}}}]), 2),
        "open_requests": one([{"$unwind": "$requests"}, {"$match": {"requests.status": REQUEST_OPEN}}, {"$count": "n"}]),
        "hni": one([{"$match": {"profile.segment": "HNI"}}, {"$count": "n"}]),
    }


def same(a: dict, b: dict) -> bool:
    return all(math.isclose(a[k], b.get(k, math.nan), abs_tol=0.01) for k in a)


def wait_caught_up(conn, view, timeout_s: float = 600, poll_s: float = 2.0) -> dict:
    """Waits until Tapstate's view shows the sources as they stand (the generator is paused)."""
    want = source_signature(conn)
    end = time.time() + timeout_s
    got = None
    while time.time() < end:
        got = view_signature(view)
        if same(want, got):
            return want
        time.sleep(poll_s)
    raise TimeoutError(f"Tapstate's view did not catch up within {timeout_s:g} s: sources {want}, view {got}")


def load_warehouse(view, warehouse_db, loaded_at: datetime) -> int:
    """Copies the view into the warehouse's `customer` collection, swapped in whole, and records
    the load time in `_meta`."""
    docs = list(view.find({}))
    tmp = warehouse_db["customer_loading"]
    tmp.drop()
    if docs:
        tmp.insert_many(docs)
    tmp.rename("customer", dropTarget=True)
    warehouse_db["_meta"].replace_one({"_id": "load"}, {"_id": "load", "loaded_at": loaded_at.isoformat(timespec="seconds"),
                                                      "customers": len(docs)}, upsert=True)
    return len(docs)


def write_freshness(path: str | Path | None, stats: Stats):
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(stats.as_dict()))
    tmp.replace(p)
