"""Localises the published bank data (banksrc) for Singapore, once: names, places, phones, e-mail,
money scaled to Singapore price levels, and the payment and product terms. The rules are in
osbench/locale_sg.py.

  python scripts/localize.py --dsn postgresql://...@127.0.0.1:55432/banksrc --dry-run
  python scripts/localize.py --dsn ...                      # applies it, in one transaction

It changes values only: every id and key format stays as it is, so Tapstate's pipelines and the
generator keep joining. It refuses to run on data that is already localised (any SGD account).

On the box, the order is: stop the generator, reset to the baseline, run this, save the baseline
again (generate.py --save-baseline), let Tapstate catch up, reload the warehouse, run check_live.py,
start the generator.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg
from psycopg.rows import dict_row, tuple_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import locale_sg as L   # noqa: E402

NAME_COLUMNS = [("cbs", "customers", "name"), ("cbs", "account_holders", "holder_name"),
                ("cbs", "accounts", "nominee_name"), ("cbs", "deposits", "nominee_name"),
                ("insurance", "policies", "nominee_name")]


def cols(conn, schema, table) -> set[str]:
    return {r["column_name"] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
        (schema, table))}


def pk(conn, schema, table) -> list[str]:
    return [r["attname"] for r in conn.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
        "WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY array_position(i.indkey, a.attnum)",
        (f"{schema}.{table}",))]


class Job:
    def __init__(self, conn):
        self.conn = conn
        self.changed: Counter = Counter()
        self.samples: dict[str, list] = {}

    def rows(self, schema, table):
        return self.conn.execute(f'SELECT * FROM {schema}."{table}"').fetchall()

    def update(self, schema, table, rows: list[dict], new: list[dict]):
        """Writes the columns of `new` that differ from `rows`, by primary key."""
        keys = pk(self.conn, schema, table)
        n = 0
        with self.conn.cursor() as cur:
            for old, nw in zip(rows, new):
                diff = {c: v for c, v in nw.items() if c not in keys and old.get(c) != v}
                if not diff:
                    continue
                sets = ", ".join(f'"{c}" = %s' for c in diff)
                where = " AND ".join(f'"{c}" = %s' for c in keys)
                cur.execute(f'UPDATE {schema}."{table}" SET {sets} WHERE {where}',
                            list(diff.values()) + [old[c] for c in keys])
                n += 1
                s = self.samples.setdefault(f"{schema}.{table}", [])
                if len(s) < 2:
                    s.append({c: [str(old.get(c)), str(v)] for c, v in diff.items()})
        self.changed[f"{schema}.{table}"] += n

    # --- the steps ---------------------------------------------------------------------------

    def run(self):
        c = self.conn
        if c.execute("SELECT 1 FROM cbs.accounts WHERE currency = 'SGD' LIMIT 1").fetchone():
            raise SystemExit("banksrc is already localised (some accounts are in SGD); nothing done")

        cust = self.rows("cbs", "customers")
        gender_of = {}
        for r in cust:
            if r.get("name"):
                gender_of.setdefault(r["name"], (r.get("gender") or "").lower() or None)
        names: dict[str, str] = {}
        for s, t, col in NAME_COLUMNS:
            if col in cols(c, s, t):
                for r in c.execute(f'SELECT DISTINCT "{col}" AS v FROM {s}."{t}" WHERE "{col}" IS NOT NULL'):
                    names[r["v"]] = gender_of.get(r["v"]) or L.guess_gender(r["v"])
        self.names = L.name_map(names)
        long_names = sorted((n for n in self.names if len(n.split()) >= 2 and self.names[n] != n), key=len, reverse=True)
        self.name_re = re.compile(r"\b(" + "|".join(re.escape(n) for n in long_names) + r")\b") if long_names else None

        city_counts = Counter()
        for r in cust:
            for k in ("comm_city", "perm_city"):
                if r.get(k):
                    city_counts[r[k]] += 1
        accounts = self.rows("cbs", "accounts")
        for r in accounts:
            hb = r.get("home_branch") or ""
            if hb.endswith(" Main Branch"):
                city_counts[hb[: -len(" Main Branch")]] += 0
        self.towns = L.town_map(city_counts)
        states = {r[k] for r in cust for k in ("comm_state", "perm_state") if r.get(k)}
        places = {city: town[0] for city, town in sorted(self.towns.items(), key=lambda x: -len(x[0]))}
        places.update({s: "Singapore" for s in sorted(states, key=len, reverse=True)})
        places.update({"India": "Singapore", "Indian Railways": "SMRT"})
        self.places = places

        self.customers(cust)
        self.accounts(accounts)
        self.simple("cbs", "account_holders", names=["holder_name"])
        self.simple("cbs", "transactions", money=True, text_cols=["description"],
                    maps={"channel": L.CHANNELS})
        self.simple("cbs", "deposits", money=True, names=["nominee_name"])
        self.simple("cards", "cards", money=True, maps={"network": L.NETWORKS})
        self.simple("cards", "card_controls", money=True, maps={"channel": L.CHANNELS})
        self.simple("lending", "loans", money=True, maps={"loan_type": L.LOAN_TYPES})
        self.mandates()
        self.simple("insurance", "policies", money=True, names=["nominee_name"], text_cols=["policy_name", "insurer"])
        self.crm(cust)
        self.simple("crm", "service_requests", text_cols=["description"])
        self.simple("crm", "offers", text_cols=["title", "detail", "type"])

    def txt(self, v):
        if not isinstance(v, str):
            return v
        if self.name_re:
            v = self.name_re.sub(lambda m: self.names[m.group(1)], v)
        return L.text(v, self.places)

    def simple(self, schema, table, money=False, names=(), text_cols=(), maps=None):
        have = cols(self.conn, schema, table)
        rows = self.rows(schema, table)
        spec = L.MONEY.get((schema, table), {}) if money else {}
        new = []
        for r in rows:
            nw = {}
            for col, (kind, step) in spec.items():
                if col in have:
                    nw[col] = L.scale(r[col], kind, step)
            for col in names:
                if col in have and r[col] is not None:
                    nw[col] = self.names.get(r[col], r[col])
            for col in text_cols:
                if col in have:
                    nw[col] = self.txt(r[col])
            for col, m in (maps or {}).items():
                if col in have and r[col] in m:
                    nw[col] = m[r[col]]
            new.append(nw)
        self.update(schema, table, rows, new)

    def customers(self, cust):
        incomes = sorted(r.get("monthly_income") or 0 for r in cust)
        def rank(v):
            v = v or 0
            lo = sum(1 for x in incomes if x < v)
            return lo / max(1, len(incomes) - 1)
        new = []
        for r in cust:
            town = self.towns.get(r.get("comm_city") or r.get("perm_city"))
            nw = {"name": self.names.get(r["name"], r["name"]) if r.get("name") else r.get("name")}
            if "monthly_income" in r:
                nw["monthly_income"] = L.scale(r["monthly_income"], *L.MONEY[("cbs", "customers")]["monthly_income"])
            if town:
                l1, l2, postal = L.address(r["customer_id"], town, rank(r.get("monthly_income")))
                for p in ("comm", "perm"):
                    for k, v in (("line1", l1), ("line2", l2), ("city", town[0]), ("state", town[2]), ("pincode", postal)):
                        if f"{p}_{k}" in r:
                            nw[f"{p}_{k}"] = v
            new.append(nw)
        self.update("cbs", "customers", cust, new)

    def accounts(self, accounts):
        counts = Counter(r["ifsc"] for r in accounts if r.get("ifsc"))
        self.codes = {old: L.branch_code(old, i) for i, old in enumerate(sorted(counts, key=lambda x: (-counts[x], x)))}
        new = []
        for r in accounts:
            nw = {}
            for col, (kind, step) in L.MONEY[("cbs", "accounts")].items():
                if col in r:
                    nw[col] = L.scale(r[col], kind, step)
            if r.get("ifsc"):
                nw["ifsc"] = self.codes[r["ifsc"]]
            hb = r.get("home_branch") or ""
            if hb.endswith(" Main Branch") and hb[: -len(" Main Branch")] in self.towns:
                nw["home_branch"] = self.towns[hb[: -len(" Main Branch")]][0] + " Branch"
            if r.get("nominee_name"):
                nw["nominee_name"] = self.names.get(r["nominee_name"], r["nominee_name"])
            if r.get("currency") == "INR":
                nw["currency"] = "SGD"
            new.append(nw)
        self.update("cbs", "accounts", accounts, new)

    def mandates(self):
        rows = self.rows("payments", "mandates")
        new = []
        for r in rows:
            nw = {"amount": L.scale(r["amount"], *L.MONEY[("payments", "mandates")]["amount"])}
            code, sep, acc = (r.get("debit_account") or "").partition("/")
            if sep and code in self.codes:
                nw["debit_account"] = f"{self.codes[code]}/{acc}"
            if r.get("mandate_type") in L.MANDATE_TYPES:
                nw["mandate_type"] = L.MANDATE_TYPES[r["mandate_type"]]
            if r.get("payee"):
                nw["payee"] = L.PAYEES.get(r["payee"]) or self.txt(r["payee"])
            new.append(nw)
        self.update("payments", "mandates", rows, new)

    def crm(self, cust):
        name_by_id = {r["customer_id"].replace("_", "-", 1): r.get("name") for r in cust}
        rows = self.rows("crm", "crm_customers")
        new = []
        for r in rows:
            nw = {}
            if r.get("profession"):
                nw["profession"] = L.PROFESSIONS.get(r["profession"], r["profession"])
            if r.get("sector"):
                nw["sector"] = L.SECTORS.get(r["sector"], r["sector"])
            if "employer" in r:
                nw["employer"] = self.txt(r["employer"])
            if r.get("phone"):
                nw["phone"] = L.phone(r["phone"])
            old_name = name_by_id.get(r["_id"])
            if r.get("email") and old_name:
                nw["email"] = L.email(r["email"], self.names.get(old_name, old_name))
            new.append(nw)
        self.update("crm", "crm_customers", rows, new)


BANK = Path(__file__).resolve().parents[1] / "data" / "bank"
FEATURED = re.compile(r"[Cc]ustomer (.+?) \(the only customer with that name\)")

# The single-customer answers that are money, which the conversion changes. Each query takes the
# customer's id; the rest of those answers (ids, counts) do not change.
FEATURED_MONEY = {
    "bank-q8": {"mandates_total": "SELECT sum(m.amount) FROM payments.mandates m JOIN cbs.accounts a ON a.account_id = "
                                  "split_part(m.debit_account, '/', 2) WHERE a.customer_id = %(c)s AND a.account_type = "
                                  "'SAVINGS' AND m.status = 'active'"},
    "bank-q14": {"balance": "SELECT sum(available_balance) FROM cbs.accounts WHERE customer_id = %(c)s",
                 "outstanding": "SELECT sum(outstanding) FROM lending.loans WHERE borrower_ref = lower(split_part(%(c)s, '_', 2))"},
}


def answers_after(conn, names: dict[str, str]) -> dict:
    """What the questions' fixed answers and names become, computed on the converted data (inside the
    same transaction, so a dry run shows them before anything is kept)."""
    live = json.loads((BANK / "live.json").read_text())
    questions = json.loads((BANK / "questions.json").read_text())
    qs = questions if isinstance(questions, list) else questions.get("questions", [])
    today = conn.execute("SELECT to_char(now() AT TIME ZONE 'Asia/Singapore', 'YYYY-MM-DD') AS d").fetchone()["d"]
    out = {"live": {}, "featured": {}}
    for qid, spec in live["answers"].items():
        out["live"][qid] = {k: conn.execute(sql, {"today": today}).fetchone() for k, sql in spec["sql"].items()}
        out["live"][qid] = {k: (list(v.values())[0] if v else None) for k, v in out["live"][qid].items()}
    for q in qs:
        m = FEATURED.search(q["text"])
        if not m:
            continue
        old = m.group(1)
        new = names.get(old)
        ids = [r["customer_id"] for r in conn.execute("SELECT customer_id FROM cbs.customers WHERE name = %s", (new,))]
        entry = {"old": old, "new": new, "customers": ids}
        if len(ids) == 1:
            entry.update({k: conn.execute(sql, {"c": ids[0]}).fetchone()["sum"]
                          for k, sql in FEATURED_MONEY.get(q["id"], {}).items()})
        out["featured"][q["id"]] = entry
    return out


TEXT_COLUMNS = [("cbs", "transactions", "description"), ("crm", "crm_customers", "employer"),
                ("crm", "crm_customers", "profession"), ("crm", "crm_customers", "sector"),
                ("crm", "offers", "title"), ("crm", "offers", "detail"), ("crm", "service_requests", "description"),
                ("insurance", "policies", "policy_name"), ("insurance", "policies", "insurer"), ("payments", "mandates", "payee"),
                ("cbs", "customers", "comm_line1"), ("cbs", "customers", "comm_line2"), ("cbs", "accounts", "home_branch")]


def leftovers(conn, job) -> dict:
    """Text that still looks Indian after the conversion: per column, how many rows and a few examples."""
    words = [re.escape(w) for w in list(job.towns) + [p for p, v in job.places.items() if v == "Singapore"]]
    pat = re.compile(r"₹|\bRs\.?\s?\d|\bLakhs?\b|\bCrores?\b|\bUPI\b|RuPay|Rupay|\bNEFT\b|\bIMPS\b|\bRTGS\b|\bIFSC\b|"
                     r"\bKCC\b|\bEMI\b|Pvt|\b(?:KSEB|BESCOM|MSEDCL|TNEB|BSES|Jio|Airtel|BSNL|Paytm|PhonePe|Swiggy|Zomato|"
                     r"Flipkart|IRCTC|LIC|Ola|Rs|INR|crore|Bharat|Nigam|Mandal|Sahakari)\b|\bNagar\b|\bPuram\b|\bLayout\b|\bIndian?\b|" + "|".join(words))
    out = {}
    for s, t, col in TEXT_COLUMNS:
        hits = [r["v"] for r in conn.execute(f'SELECT "{col}" AS v FROM {s}."{t}" WHERE "{col}" IS NOT NULL') if pat.search(r["v"])]
        if hits:
            c = Counter(hits)
            out[f"{s}.{t}.{col}"] = {"rows": len(hits), "examples": [v for v, _ in c.most_common(15)]}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dsn", default=os.environ.get("OSB_BANKSRC_DSN"), help="banksrc, as a role that may update it")
    ap.add_argument("--dry-run", action="store_true", help="do everything, report, then roll back")
    ap.add_argument("--reset-first", action="store_true",
                    help="first restore the baseline (as the nightly reset does), in the same transaction; with --dry-run "
                         "this shows the answers the converted baseline will have")
    ap.add_argument("--names-out", help="write the old-to-new name map here (JSON), for the question texts")
    a = ap.parse_args()
    if not a.dsn:
        ap.error("--dsn or OSB_BANKSRC_DSN is needed")
    with psycopg.connect(a.dsn, row_factory=dict_row) as conn:
        job = Job(conn)
        with conn.transaction() as tx:
            if a.reset_first:
                from osbench import generator as g
                conn.row_factory = tuple_row
                g.reset(conn)
                conn.row_factory = dict_row
            job.run()
            report = {"version": L.VERSION, "dry_run": a.dry_run, "changed_rows": dict(job.changed),
                      "names": len(job.names), "towns": {k: v[0] for k, v in job.towns.items()}, "codes": job.codes,
                      "samples": job.samples, "answers": answers_after(conn, job.names),
                      "leftovers": leftovers(conn, job)}
            if a.dry_run:
                raise psycopg.Rollback(tx)
    print(json.dumps(report, indent=1, ensure_ascii=False, default=str))
    if a.names_out:
        Path(a.names_out).write_text(json.dumps(job.names, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
