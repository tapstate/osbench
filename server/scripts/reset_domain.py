"""Writes a domain's published baseline for a business date into its source database, replacing what
is there. Shared by the industries added after bank (osbench.domains); the generator service runs the
same step at 00:00 site time, then waits for Tapstate and loads the warehouse.

  python scripts/reset_domain.py --domain retail                 today's date, site time
  python scripts/reset_domain.py --domain retail --date 2026-12-01
  python scripts/reset_domain.py --domain retail --view          also write the reference view to MongoDB

Settings: OSB_GENERATOR_DSN (the source database, with write access), OSB_SITE_TZ, and for --view
OSB_VIEW_URI and OSB_VIEW_DB (default views). --view is for development without Tapstate: it writes
the documents Tapstate's view must hold, computed from the sources.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import domains                 # noqa: E402
from osbench.live import site_tz            # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--domain", required=True)
    ap.add_argument("--date", help="business date, YYYY-MM-DD (default: today, site time)")
    ap.add_argument("--view", action="store_true", help="also write the reference view to MongoDB")
    a = ap.parse_args()
    import psycopg
    dm = domains.module(a.domain)
    day = date.fromisoformat(a.date) if a.date else datetime.now(site_tz()).date()
    conn = psycopg.connect(os.environ["OSB_GENERATOR_DSN"], autocommit=True)
    print(json.dumps({"domain": a.domain, "date": day.isoformat(), "rows": dm.baseline(conn, day)}, indent=1))
    if a.view:
        from pymongo import MongoClient
        db = MongoClient(os.environ.get("OSB_VIEW_URI", "mongodb://127.0.0.1:27017/?directConnection=true"))[
            os.environ.get("OSB_VIEW_DB", "views")]
        docs = dm.reference_view(conn)
        dm.write_view(db, docs)
        print("view written:", {k: len(v) for k, v in docs.items()})


if __name__ == "__main__":
    main()
