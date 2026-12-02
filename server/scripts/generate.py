"""Runs the source change generator all day, and the nightly reset and warehouse load at 00:00.

  python scripts/generate.py --save-baseline   once, on the published data, before the first run
  python scripts/generate.py                   the service: events all day, the nightly job at 00:00
  python scripts/generate.py --nightly-now     the nightly job once, then exit (generator stopped)
  python scripts/generate.py --dry-run 50      50 events in a transaction that is rolled back

Settings (environment):
  OSB_GENERATOR_DSN     banksrc with write access (the owner; never an agent role)
  OSB_VIEW_URI          MongoDB holding Tapstate's view and the warehouse (write access to bank_warehouse)
  OSB_VIEW_DB, OSB_VIEW_COLLECTION   Tapstate's view, default views.bank_customer
  OSB_WAREHOUSE_DB      default bank_warehouse
  OSB_ORACLE_DSN        the live checker's role, for the answers as of each load
  OSB_WAREHOUSE_ANSWERS where those answers go (the server reads the same file)
  OSB_FRESHNESS_FILE    the page header's readout, rewritten every few seconds
  OSB_SITE_TZ           the site's clock, default Asia/Singapore; the reset runs at its 00:00
  OSB_GENERATOR_SEED    default 7
  OSB_GENERATOR_RATES   JSON overrides of events per hour, e.g. {"txn": 720}
  OSB_DOMAIN            bank (default) or retail. For retail the generator writes retailsrc
                        (osbench.domains.retail), and the nightly job regenerates the baseline for the
                        new business date instead of restoring a saved copy; the view is the retail_*
                        collections of OSB_VIEW_DB and the warehouse default is retail_warehouse.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench import generator as g          # noqa: E402
from osbench import domains                  # noqa: E402
from osbench.config import load_domain       # noqa: E402
from osbench.live import Oracle, site_tz, write_load_answers   # noqa: E402

log = logging.getLogger("osbench.generate")
PROBE_EVERY_S = 30         # how often a transaction's arrival in Tapstate's view is timed
FLUSH_S = 3
DOMAIN = os.environ.get("OSB_DOMAIN", "bank")
# Industries added after bank keep their generator, baseline and view in osbench.domains.<name>.
DM = None if DOMAIN == "bank" else domains.module(DOMAIN)


def connect():
    import psycopg
    return psycopg.connect(os.environ["OSB_GENERATOR_DSN"], autocommit=True)


def mongo():
    from pymongo import MongoClient
    c = MongoClient(os.environ.get("OSB_VIEW_URI", "mongodb://127.0.0.1:27017/?directConnection=true"))
    if DM is not None:       # several collections: the view is the database, the module names them
        return c[os.environ.get("OSB_VIEW_DB", "views")], c[os.environ.get("OSB_WAREHOUSE_DB", f"{DOMAIN}_warehouse")]
    view = c[os.environ.get("OSB_VIEW_DB", "views")][os.environ.get("OSB_VIEW_COLLECTION", "bank_customer")]
    return view, c[os.environ.get("OSB_WAREHOUSE_DB", "bank_warehouse")]


def protected(key: str = "protected_customers") -> set[str]:
    live = Path(__file__).resolve().parents[1] / "data" / DOMAIN / "live.json"
    return set(json.loads(live.read_text()).get(key, [])) if live.is_file() else set()


def protected_customers() -> set[str]:
    return protected()


def make_generator(conn, seed, day, rates=None):
    if DM is not None:
        return DM.Generator(conn, seed, day, protected_customers(), rates, protected("protected_transfers"))
    return g.Generator(conn, seed, day, protected_customers(), rates)


def wait_caught_up_domain(conn, view_db, timeout_s: float = 600, poll_s: float = 2.0) -> dict:
    """g.wait_caught_up for a domain module: its own source and view signatures."""
    want = DM.source_signature(conn)
    end = time.time() + timeout_s
    got = None
    while time.time() < end:
        got = DM.view_signature(view_db)
        if want == got:
            return want
        time.sleep(poll_s)
    raise TimeoutError(f"Tapstate's view did not catch up within {timeout_s:g} s: sources {want}, view {got}")


def nightly(conn, stats: g.Stats) -> dict:
    """Reset, wait for Tapstate, copy the view into the warehouse, record the answers as of the load."""
    view, wh = mongo()
    t0 = time.time()
    if DM is not None:       # a new business date: the baseline regenerated for it
        counts = DM.baseline(conn, datetime.now(site_tz()).date())
        changed = {k: {"restored": v} for k, v in counts.items()}
        sig = wait_caught_up_domain(conn, view)
        loaded_at = datetime.now(site_tz())
        n = DM.load_warehouse(view, wh, loaded_at)
    else:
        changed = g.reset(conn)
        sig = g.wait_caught_up(conn, view)
        loaded_at = datetime.now(site_tz())
        n = g.load_warehouse(view, wh, loaded_at)
    stats.warehouse_loaded_at = loaded_at.isoformat(timespec="seconds")
    oracle = Oracle.from_env()
    if oracle and os.environ.get("OSB_WAREHOUSE_ANSWERS"):
        dom = load_domain(DOMAIN)
        write_load_answers(oracle, dom.questions.values(), Path(os.environ["OSB_WAREHOUSE_ANSWERS"]), loaded_at)
    out = {"loaded_at": stats.warehouse_loaded_at, "customers": n, "signature": sig, "seconds": round(time.time() - t0, 1),
           "changed": {k: v for k, v in changed.items() if v.get("deleted") or v.get("restored")}}
    log.info("nightly: %s", json.dumps(out))
    return out


def probe(view, ref: str, timeout_s: float = 30) -> float | None:
    """Seconds until a just-posted transaction (bank) or till receipt (retail) is readable in Tapstate's view."""
    t0 = time.time()
    coll, q = (view[DM.PROBE[1]], {DM.PROBE[2]: ref}) if DM is not None else (view, {"accounts.transactions.reference_id": ref})
    while time.time() - t0 < timeout_s:
        if coll.find_one(q, {"_id": 1}):
            return time.time() - t0
        time.sleep(0.1)
    return None


def run(args):
    conn = connect()
    tz = site_tz()
    rates = json.loads(os.environ.get("OSB_GENERATOR_RATES", "{}"))
    seed = int(os.environ.get("OSB_GENERATOR_SEED", "7"))
    fresh = os.environ.get("OSB_FRESHNESS_FILE")
    view = None
    try:
        view, _ = mongo()
    except Exception as e:      # the lag readout is optional
        log.warning("no view for the lag probe: %s", e)
    stats = g.Stats()
    day = datetime.now(tz).date()
    # The warehouse holds today's 00:00 state. If it has no load from today (first start, or the
    # service was down at midnight), the day starts over from the baseline now.
    try:
        _, wh = mongo()
        meta = wh["_meta"].find_one({"_id": "load"}) or {}
        stats.warehouse_loaded_at = meta.get("loaded_at")
        if not str(meta.get("loaded_at", "")).startswith(day.isoformat()):
            log.info("no warehouse load from today (%s); running the nightly job now", meta.get("loaded_at"))
            nightly(conn, stats)
    except Exception:
        log.exception("could not check or run today's warehouse load")
    gen = make_generator(conn, seed, day, rates)
    gen.stats = stats
    last_probe = last_flush = 0.0
    while True:
        now = datetime.now(tz)
        if now.date() != day:            # 00:00: pause, reset, reload the warehouse, start the new day
            stats.paused = True
            g.write_freshness(fresh, stats)
            try:
                nightly(conn, stats)
            except Exception:
                log.exception("nightly job failed; writing goes on, the warehouse keeps its last load")
            day = now.date()
            stats.events_today, stats.by_kind, stats.paused = 0, {}, False
            gen = make_generator(conn, seed, day, rates)
            gen.stats = stats
        wait, kind = gen.next_kind()
        midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), tz)
        time.sleep(max(0.0, min(wait, (midnight - datetime.now(tz)).total_seconds() + 0.01)))
        if datetime.now(tz).date() != day:
            continue
        try:
            out = gen.event(kind)
        except Exception:
            log.exception("event %s failed", kind)
            out = None
        if out and kind == (DM.PROBE[0] if DM is not None else "txn") and view is not None and time.time() - last_probe > PROBE_EVERY_S:
            last_probe = time.time()
            lag = probe(view, out)
            if lag is not None:
                stats.lags = (stats.lags + [lag])[-21:]
        if time.time() - last_flush > FLUSH_S:
            last_flush = time.time()
            g.write_freshness(fresh, stats)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--nightly-now", action="store_true")
    ap.add_argument("--dry-run", type=int, metavar="N")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if args.save_baseline and DM is not None:
        print("baseline written:", DM.baseline(connect(), datetime.now(site_tz()).date()))
    elif args.save_baseline:
        conn = connect()
        g.save_baseline(conn)
        print("baseline saved:", {s: g.tables(conn, s) for s in g.SCHEMAS})
    elif args.nightly_now:
        print(json.dumps(nightly(connect(), g.Stats()), indent=1))
    elif args.dry_run:
        conn = connect()
        gen = make_generator(conn, int(os.environ.get("OSB_GENERATOR_SEED", "7")), datetime.now(site_tz()).date())
        try:
            with conn.transaction():
                for _ in range(args.dry_run):
                    _, kind = gen.next_kind()
                    print(kind, gen.event(kind))
                raise KeyboardInterrupt      # roll back
        except KeyboardInterrupt:
            print("rolled back:", gen.stats.by_kind)
    else:
        run(args)


if __name__ == "__main__":
    main()
