"""Checks the live answer queries against the real banksrc, before the generator first runs.

On the published data (the baseline), each live query must give the question's fixed answer in
questions.json; this is what makes the live answers trustworthy. It also prints the freshness
questions' values, and checks that the generator's vocabulary is in the data.

  OSB_ORACLE_DSN=postgresql://osb_oracle:...@127.0.0.1:55432/banksrc python scripts/check_live.py

Read-only: it runs SELECTs and the generator's start-up reads, and writes nothing.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import checker, generator as g     # noqa: E402
from osbench.config import load_domain           # noqa: E402
from osbench.live import Oracle                  # noqa: E402


def main():
    oracle = Oracle(os.environ["OSB_ORACLE_DSN"])
    dom = load_domain(os.environ.get("OSB_DOMAIN", "bank"))
    bad = 0
    for q in dom.questions.values():
        if not q.live:
            continue
        got = oracle.compute(q.live)
        if q.answer is None:
            print(f"{q.id:10s} now     {checker.describe(got)}")
            continue
        ok = got == q.answer or checker.holds(q.answer, checker.describe(got)) and checker.holds(got, checker.describe(q.answer))
        bad += not ok
        print(f"{q.id:10s} {'ok  ' if ok else 'DIFF'}    live {checker.describe(got)}   fixed {checker.describe(q.answer)}")
    conn = oracle._connect()
    try:
        gen = g.Generator.__new__(g.Generator)
        gen.conn, gen.seed, gen.protected = conn, 7, set()
        gen.load()
        print(f"generator: {len(gen.accounts)} accounts, channels {gen.channels}, loan status {gen.loan_status!r}, "
              f"policy status {gen.policy_status!r}, closed requests {gen.request_closed!r}")
        print("signature:", g.source_signature(conn))
    finally:
        conn.close()
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
