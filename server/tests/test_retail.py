"""The retail dataset (docs/retail/DESIGN.md): the model, its questions' answers checked two ways, the
retailsrc baseline and roles, the change generator's rules, and the documents Tapstate's view must hold.
Tests that need Postgres use OSB_TEST_PG_DSN, as test_live.py does, and are skipped without it."""
import json
import shutil
import subprocess
import sys
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import banksrc_fixture as fx
from osbench.config import load_domain
from osbench.domains import retail as r
from osbench.live import Oracle
from osbench.tools import Databases

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER / "scripts"))
import build_retail_questions as bq      # noqa: E402

DSN = fx.test_dsn()
needs_pg = pytest.mark.skipif(not DSN, reason="OSB_TEST_PG_DSN not set")
RETAIL = SERVER / "data" / "retail"
DEPLOY = SERVER.parent / "deploy"
SGT = ZoneInfo("Asia/Singapore")
LIVE = json.loads((RETAIL / "live.json").read_text())
PUBLISHED = date.fromisoformat(LIVE["published_date"])


# ------------------------------------------------------------------ no database needed
def test_model_is_seeded_and_dates_only_shift():
    a, b = r.model(PUBLISHED), r.model(PUBLISHED + timedelta(days=9))
    assert [o.order_no for o in a["orders"]] == [o.order_no for o in b["orders"]]
    assert [l.status for o in a["orders"] for l in o.lines] == [l.status for o in b["orders"] for l in o.lines]
    assert (a["orders"][7].placed_at + timedelta(days=9)) == b["orders"][7].placed_at
    assert r.subjects(a) == r.subjects(b) == LIVE["subjects"]


def test_question_files_are_current():
    qs, live = bq.build(PUBLISHED, write=False)
    assert qs == json.loads((RETAIL / "questions.json").read_text())
    assert live == LIVE


def test_domain_loads_with_three_agents():
    dom = load_domain("retail")
    assert list(dom.arms) == ["direct", "tapstate", "warehouse"]
    assert list(dom.arms["direct"].databases) == list(r.SCHEMAS)
    assert len(dom.questions) == 12 and all(q.live for q in dom.questions.values())
    assert Counter(q.group for q in dom.questions.values()) == {"one_system": 2, "one_customer": 4, "many_customers": 6}
    # every question that depends on the clock tells the agent the time
    for q in dom.questions.values():
        if "%(now)s" in json.dumps(q.live) or "%(today)s" in json.dumps(q.live):
            assert "{now}" in q.text, q.id


def test_sources_write_keys_their_own_way():
    m = r.model(PUBLISHED)
    rows = r.rows(m)
    cid = LIVE["subjects"]["q4"]
    assert any(x[0] == cid for x in rows["oms", "customers"])
    assert any(x[2] == cid[4:].lower() for x in rows["loyalty", "members"])
    assert not any(cid in map(str, x) for x in rows["pos", "receipts"])           # tills know a card only
    assert not any(cid in map(str, x) for x in rows["returns", "returns"])        # returns know no customer
    assert all(x[0].startswith("TR-") and len(x[0]) == 9 for x in rows["inventory", "transfers"])
    assert {x[0] for x in rows["inventory", "locations"]} == {f"{n:04d}" for n in range(1, 13)} | {"9001"}
    assert all(len(x[0]) == 13 for x in rows["inventory", "items"])


# ------------------------------------------------------------------ on Postgres
@pytest.fixture
def retailsrc():
    import psycopg
    name = f"osb_retail_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE DATABASE {name}")
    dsn = DSN.rsplit("/", 1)[0] + "/" + name
    conn = psycopg.connect(dsn, autocommit=True)
    try:
        yield dsn, conn
    finally:
        conn.close()
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        admin.close()


def live_answers(conn, at: datetime) -> dict:
    o = Oracle("unused")
    return {k: o.compute(v, at, conn) for k, v in LIVE["answers"].items()}


@needs_pg
def test_sql_and_python_answers_agree_on_two_dates(retailsrc):
    _, conn = retailsrc
    for day in (PUBLISHED, PUBLISHED + timedelta(days=17)):
        r.baseline(conn, day)
        qs, _ = bq.build(day, write=False)
        want = {q["id"]: q["answer"] for q in qs["questions"]}
        assert live_answers(conn, datetime.combine(day, datetime.min.time(), SGT)) == want
    fixed = {q["id"]: q["answer"] for q in json.loads((RETAIL / "questions.json").read_text())["questions"]}
    r.baseline(conn, PUBLISHED)
    assert live_answers(conn, datetime.combine(PUBLISHED, datetime.min.time(), SGT)) == fixed


@needs_pg
def test_baseline_replaces_rows_and_is_repeatable(retailsrc):
    _, conn = retailsrc
    a = r.baseline(conn, PUBLISHED)
    conn.execute("INSERT INTO service.cases VALUES (1, 'cus_x', '#W1', 'pickup', 'open', 'normal', NULL, NULL)")
    b = r.baseline(conn, PUBLISHED)
    assert a == b and conn.execute("SELECT count(*) FROM service.cases WHERE case_no = 1").fetchone()[0] == 0


def run_day(conn, hours: float, start: datetime):
    gen = r.Generator(conn, today=start.date(), protected=set(LIVE["protected_customers"]),
                      protected_transfers=set(LIVE["protected_transfers"]))
    now, kinds = start, Counter()
    while now < start + timedelta(hours=hours):
        wait, kind = gen.next_kind()
        now += timedelta(seconds=wait)
        if gen.event(kind, now):
            kinds[kind] += 1
    return now, kinds


@needs_pg
def test_events_follow_the_rules_and_spare_protected_subjects(retailsrc):
    _, conn = retailsrc
    r.baseline(conn, PUBLISHED)
    at0 = datetime.combine(PUBLISHED, datetime.min.time(), SGT)
    before = live_answers(conn, at0)
    now, kinds = run_day(conn, 6, datetime.combine(PUBLISHED, datetime.min.time()))
    assert set(kinds) == set(r.RATES), kinds
    one = lambda sql: conn.execute(sql).fetchone()[0]
    assert one("SELECT count(*) FROM inventory.stock WHERE on_hand < 0") == 0
    # every line waiting for stock names a transfer that has not arrived yet
    assert one("""SELECT count(*) FROM oms.order_lines l LEFT JOIN inventory.transfers t
                  ON t.transfer_ref = 'TR-' || lpad(l.awaiting_transfer::text, 6, '0')
                  WHERE l.line_status = 'awaiting_stock' AND (t.transfer_ref IS NULL OR t.status = 'received')""") == 0
    # a shipped line has a carrier and tracking number; a pickup order's lines are never shipped
    assert one("SELECT count(*) FROM oms.order_lines WHERE line_status = 'in_transit' AND tracking_no IS NULL") == 0
    assert one("""SELECT count(*) FROM oms.order_lines l JOIN oms.orders o USING (order_no)
                  WHERE o.fulfilment = 'pickup' AND l.line_status = 'in_transit'""") == 0
    # every till receipt's total is its lines' sum
    assert one("""SELECT count(*) FROM pos.receipts r WHERE total <> (SELECT sum(qty * unit_price) FROM pos.receipt_lines l
                  WHERE l.receipt_id = r.receipt_id)""") == 0
    assert one("SELECT count(*) FROM pos.receipts WHERE sold_at >= %s" % repr(r.ts(datetime.combine(PUBLISHED, datetime.min.time())))) > 0
    # returns: a refunded one has its time; no return lacks a known origin
    assert one("SELECT count(*) FROM returns.returns WHERE status = 'refunded' AND refunded_at IS NULL") == 0
    assert one("""SELECT count(*) FROM returns.returns x WHERE NOT EXISTS (SELECT 1 FROM oms.orders o WHERE o.order_no = x.origin_ref)
                  AND NOT EXISTS (SELECT 1 FROM pos.receipts p WHERE p.receipt_id = x.origin_ref)""") == 0
    after = live_answers(conn, at0)
    for q in ("retail-q3", "retail-q4", "retail-q5", "retail-q6"):
        assert after[q] == before[q], q
    tid = int(LIVE["protected_transfers"][0][3:])
    assert one(f"SELECT status FROM inventory.transfers WHERE transfer_ref = 'TR-{tid:06d}'") == "delayed"
    # the day moved the many-customer answers
    assert sum(after[q] != before[q] for q in after) >= 4


def answers_from_view(v: dict, s: dict, now: datetime) -> dict:
    """Some answers the way the Tapstate agent can get them: from the view's documents alone."""
    cust = {d["customer_id"]: d for d in v["customer"]}
    lines = [(d, o, l) for d in v["customer"] for o in d["orders"] for l in o["lines"]]
    gold = lambda d: d["loyalty"] is not None and d["loyalty"]["tier"] == "Gold"
    out = {"retail-q1": len({o["order_no"] for _, o, l in lines if l["status"] == "awaiting_stock"})}
    d = cust[s["q4"]]
    pend = [x for x in d["returns"] if x["status"] in r.RETURN_IN_PROGRESS]
    out["retail-q4"] = (sorted(x["rma_id"] for x in pend), round(sum(x["refund_amount"] for x in pend), 2))
    out["retail-q7"] = len({d["customer_id"] for d, _, l in lines if l["status"] == "awaiting_stock" and gold(d)})
    t = next(t for t in v["transfers"] if t["transfer_id"] == s["q8"])
    w = sorted({x["customer_id"] for x in t["waiting"]})
    out["retail-q8"] = (w, sum(gold(cust[c]) for c in w))
    cut = r.ts(now - timedelta(days=5))
    late = [(d, x) for d in v["customer"] for x in d["returns"] if x["status"] == "refund_pending" and x["received_at"] <= cut]
    out["retail-q10"] = (len({d["customer_id"] for d, _ in late}), len({d["customer_id"] for d, _ in late if gold(d)}),
                         round(sum(x["refund_amount"] for _, x in late), 2))
    stock = {x["stock_id"]: x["on_hand"] for x in v["stock"]}
    out["retail-q12"] = sorted({o["order_no"] for _, o, l in lines if l["status"] == "picking" and l["fulfil_from"] == s["q12"]
                                and stock[f"{s['q12']}/{l['sku']}"] == 0})
    return out


@needs_pg
def test_reference_view_answers_match_the_sources(retailsrc):
    _, conn = retailsrc
    r.baseline(conn, PUBLISHED)
    now, _ = run_day(conn, 4, datetime.combine(PUBLISHED, datetime.min.time()))
    at = now.replace(tzinfo=SGT)
    sql = live_answers(conn, at)
    v = r.reference_view(conn)
    got = answers_from_view(v, LIVE["subjects"], now)
    flat = lambda spec: json.dumps(spec)
    assert flat(sql["retail-q1"]) == flat(["count", got["retail-q1"]])
    assert sql["retail-q4"] == ["all", [["ids", got["retail-q4"][0]], ["money", got["retail-q4"][1], 0.5]]]
    assert sql["retail-q7"] == ["count", got["retail-q7"]]
    assert sql["retail-q8"][1][0] == ["ids", got["retail-q8"][0]]
    assert sql["retail-q8"][1][1] == ["labeled", [["gold", ["count", got["retail-q8"][1]]]]]
    c, g, amt = got["retail-q10"]
    assert sql["retail-q10"] == ["all", [["labeled", [["customers", ["count", c]]]], ["labeled", [["gold", ["count", g]]]],
                                         ["money", amt, 0.5]]]
    assert sql["retail-q12"] == ["ids", got["retail-q12"]]
    # the view's own figures agree with the sources'
    assert len(v["customer"]) == r.N_CUSTOMERS
    sig = r.source_signature(conn)
    assert sum(1 for d in v["customer"] for o in d["orders"] for l in o["lines"] if l["status"] in r.OPEN_LINE) == sig["lines_open"]
    assert sum(e["points"] for e in v["points_ledger"]) == sig["points"]
    assert sum(x["on_hand"] for x in v["stock"]) == sig["on_hand"]
    assert sum(d["loyalty"]["points_balance"] for d in v["customer"] if d["loyalty"]) == sig["points"]


@needs_pg
def test_roles_reach_only_their_own_schema(retailsrc):
    dsn, conn = retailsrc
    if not shutil.which("psql"):
        pytest.skip("psql not installed")
    r.baseline(conn, PUBLISHED)
    out = subprocess.run(["psql", dsn, "-v", "ON_ERROR_STOP=1", "-v", "ro_password='ro-secret'",
                          "-v", "oracle_password='or-secret'", "-f", str(DEPLOY / "retailsrc-roles.sql")],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    host = dsn.split("@", 1)[1].rsplit("/", 1)[0]
    url = f"postgresql://{host}/{dsn.rsplit('/', 1)[1]}"
    cfg = {s: {"type": "postgres", "dsn": url, "user": f"osb_{s}", "password": "ro-secret", "schema": s} for s in r.SCHEMAS}
    dbs = Databases(cfg)
    try:
        assert dbs.list("returns") == ["returns"]
        assert dbs.list("pos") == ["receipt_lines", "receipts"]
        assert dbs.query("loyalty", "SELECT count(*) AS n FROM members")[0]["n"] > 1000
        with pytest.raises(Exception, match="permission denied"):
            dbs.query("returns", "SELECT * FROM oms.orders")
        with pytest.raises(Exception, match="read-only"):
            dbs.query("oms", "UPDATE orders SET pickup_store = NULL")
    finally:
        dbs.close()
    oracle = Oracle(f"postgresql://osb_oracle:or-secret@{host}/{dsn.rsplit('/', 1)[1]}")
    got = oracle.compute(LIVE["answers"]["retail-q10"], datetime.combine(PUBLISHED, datetime.min.time(), SGT))
    assert got[0] == "all"
