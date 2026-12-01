"""Renames the customers that single-customer questions are about, in banksrc and its baseline, and in
the saved replays, so the names on the page, in the data and in recorded runs all agree.

  python scripts/rename_customers.py --dsn postgresql://...@127.0.0.1:55432/banksrc --dry-run
  python scripts/rename_customers.py --dsn ... --replays data/bank/replays     # applies it

The names were picked to read as local in both Singapore and Hong Kong: an English given name and a
surname common to both. No other name in the data uses those English given names, so each new name
belongs to exactly one person, which the questions say ("the only customer with that name").

Only names change, never ids, keys, money or dates, so every fixed answer in questions.json and every
live answer in live.json stays the same. The customers are protected (live.json), so the generator
never writes to their rows. Both the live tables and osb_baseline are updated, so the nightly reset
keeps the new names. Tapstate's view follows by change capture; the nightly warehouse picks the new
names up at its next load (or reload it by hand).

Order on the box: stop the generator, run this, let Tapstate catch up, reload the warehouse, run
check_live.py, start the generator.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import locale_sg as L   # noqa: E402

BASELINE = "osb_baseline"

# old name -> new name. The customer ids are in live.json "protected_customers".
RENAMES = {
    "Tan Jia Hui": "Karen Chan",
    "Kelvin Tay Wei Ming": "Kenneth Wong",
    "Valerie Yap Mei Xuan": "Wendy Ng",
    "Foo Jia Hui": "Stephanie Lee",
}

# Columns that hold a whole person name, and free text that may mention one.
NAME_COLUMNS = [("cbs", "customers", "name"), ("cbs", "account_holders", "holder_name"),
                ("cbs", "accounts", "nominee_name"), ("cbs", "deposits", "nominee_name"),
                ("insurance", "policies", "nominee_name")]
TEXT_COLUMNS = [("cbs", "transactions", "description"), ("crm", "service_requests", "description"),
                ("crm", "offers", "title"), ("crm", "offers", "detail"), ("payments", "mandates", "payee")]

_NAME_RE = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(RENAMES, key=len, reverse=True)) + r")\b")


def rename_text(s):
    return _NAME_RE.sub(lambda m: RENAMES[m.group(1)], s) if isinstance(s, str) else s


def has_table(conn, schema, table) -> bool:
    return conn.execute("SELECT to_regclass(%s) AS r", (f'{schema}."{table}"',)).fetchone()["r"] is not None


def has_column(conn, schema, table, col) -> bool:
    return conn.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
                        "AND column_name = %s", (schema, table, col)).fetchone() is not None


def targets(conn, schema, table):
    """(schema, table) as live, then as baseline copy if there is one."""
    out = [(schema, table)]
    if has_table(conn, BASELINE, f"{schema}__{table}"):
        out.append((BASELINE, f"{schema}__{table}"))
    return out


def check(conn) -> dict[str, str]:
    """{old name: customer id}. Refuses if an old name is not exactly one customer, if that customer is
    not protected, or if a new name is already used anywhere."""
    protected = set(json.loads((Path(__file__).resolve().parents[1] / "data" / "bank" / "live.json")
                               .read_text())["protected_customers"])
    ids = {}
    for old, new in RENAMES.items():
        rows = [r["customer_id"] for r in conn.execute("SELECT customer_id FROM cbs.customers WHERE name = %s", (old,))]
        done = [r["customer_id"] for r in conn.execute("SELECT customer_id FROM cbs.customers WHERE name = %s", (new,))]
        if not rows and len(done) == 1 and done[0] in protected:
            ids[old] = done[0]          # already renamed; the run is idempotent
            continue
        if len(rows) != 1:
            raise SystemExit(f"{old!r}: {len(rows)} customers have this name, expected 1; nothing done")
        if rows[0] not in protected:
            raise SystemExit(f"{old!r} is {rows[0]}, which is not in live.json protected_customers; nothing done")
        for s, t, c in NAME_COLUMNS:
            if has_column(conn, s, t, c):
                n = conn.execute(f'SELECT count(*) AS n FROM {s}."{t}" WHERE "{c}" ILIKE %s', (f"%{new}%",)).fetchone()["n"]
                if n:
                    raise SystemExit(f"{new!r} already appears in {s}.{t}.{c} ({n} rows); pick another name")
        ids[old] = rows[0]
    return ids


def apply(conn, ids: dict[str, str]) -> dict:
    changed = {}
    for s, t, c in NAME_COLUMNS:
        for ts, tt in targets(conn, s, t):
            if not has_column(conn, ts, tt, c):
                continue
            n = 0
            for old, new in RENAMES.items():
                n += conn.execute(f'UPDATE {ts}."{tt}" SET "{c}" = %s WHERE "{c}" = %s', (new, old)).rowcount
            changed[f"{ts}.{tt}.{c}"] = n
    for s, t, c in TEXT_COLUMNS:
        for ts, tt in targets(conn, s, t):
            if not has_column(conn, ts, tt, c):
                continue
            n = 0
            for old, new in RENAMES.items():
                n += conn.execute(f'UPDATE {ts}."{tt}" SET "{c}" = regexp_replace("{c}", %s, %s, %s) WHERE "{c}" ~ %s',
                                  (rf"\m{re.escape(old)}\M", new, "g", rf"\m{re.escape(old)}\M")).rowcount
            changed[f"{ts}.{tt}.{c}"] = n
    # The CRM e-mail address follows the name, as localize.py made it.
    for old, cid in ids.items():
        crm_id = cid.replace("_", "-", 1)
        for ts, tt in targets(conn, "crm", "crm_customers"):
            row = conn.execute(f'SELECT email FROM {ts}."{tt}" WHERE "_id" = %s', (crm_id,)).fetchone()
            if row and row["email"]:
                new_email = L.email(row["email"], RENAMES[old])
                if new_email != row["email"]:
                    conn.execute(f'UPDATE {ts}."{tt}" SET email = %s WHERE "_id" = %s', (new_email, crm_id))
                    changed[f"{ts}.{tt}.email"] = changed.get(f"{ts}.{tt}.email", 0) + 1
    return changed


def rewrite_replays(directory: Path, dry_run: bool) -> dict:
    """Puts the new names into recorded runs (the question text, the agents' queries and answers).
    Token counts stay as recorded; a name of a few characters changes them by a handful of tokens."""
    out = {}
    for p in sorted(directory.glob("*.json")):
        raw = p.read_text()
        new = rename_text(raw)
        if new != raw:
            json.loads(new)       # still valid JSON
            out[p.name] = len(_NAME_RE.findall(raw))
            if not dry_run:
                p.write_text(new)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dsn", default=os.environ.get("OSB_BANKSRC_DSN"), help="banksrc, as a role that may update it")
    ap.add_argument("--replays", type=Path, help="the replay directory to rewrite too, e.g. data/bank/replays")
    ap.add_argument("--dry-run", action="store_true", help="do everything, report, then roll back")
    a = ap.parse_args()
    report = {"dry_run": a.dry_run, "renames": RENAMES}
    if a.dsn:
        with psycopg.connect(a.dsn, row_factory=dict_row) as conn:
            with conn.transaction() as tx:
                report["customers"] = check(conn)
                report["changed_rows"] = apply(conn, report["customers"])
                report["left_over"] = {f"{s}.{t}.{c}": conn.execute(
                    f'SELECT count(*) AS n FROM {s}."{t}" WHERE "{c}" ~ %s',
                    (r"\m(" + "|".join(re.escape(o) for o in RENAMES) + r")\M",)).fetchone()["n"]
                    for s, t, c in NAME_COLUMNS + TEXT_COLUMNS if has_column(conn, s, t, c)}
                if a.dry_run:
                    raise psycopg.Rollback(tx)
    if a.replays:
        report["replays"] = rewrite_replays(a.replays, a.dry_run)
    if not a.dsn and not a.replays:
        ap.error("give --dsn (or OSB_BANKSRC_DSN), --replays, or both")
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
