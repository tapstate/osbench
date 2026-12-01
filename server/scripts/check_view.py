"""Checks Tapstate's view of a domain against the documents it must hold, computed from the sources.

  python scripts/check_view.py --domain retail

Run it with the change generator paused (or at a quiet moment), after applying the domain's Tapstate
pipelines (data/<domain>/tapstate). Prints, per collection, how many documents were expected and found,
and the first differences, field by field. Exits 1 if anything differs.

Settings: OSB_ORACLE_DSN (read access to every schema of the source database), OSB_VIEW_URI, OSB_VIEW_DB
(default views).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import domains    # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--domain", required=True)
    a = ap.parse_args()
    import psycopg
    from pymongo import MongoClient
    dm = domains.module(a.domain)
    conn = psycopg.connect(os.environ["OSB_ORACLE_DSN"], autocommit=True)
    db = MongoClient(os.environ.get("OSB_VIEW_URI", "mongodb://127.0.0.1:27017/?directConnection=true"))[
        os.environ.get("OSB_VIEW_DB", "views")]
    out = dm.compare_view(conn, db)
    print(json.dumps(out, indent=1, default=str))
    sys.exit(1 if any(v["differ"] for v in out.values()) else 0)


if __name__ == "__main__":
    main()
