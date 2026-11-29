"""The change generator, the nightly reset and warehouse load, the per-system roles, and live
expected answers, on a small synthetic banksrc (banksrc_fixture.py). Needs OSB_TEST_PG_DSN."""
import asyncio
import json
import shutil
import subprocess
import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import banksrc_fixture as fx
from osbench import generator as g
from osbench.backends.fake import FakeBackend
from osbench.config import load_domain
from osbench.live import Expected, Oracle, fill, render
from osbench.runs import RunManager
from osbench.tools import Databases
from osbench.verdict import verdict

DSN = fx.test_dsn()
pytestmark = pytest.mark.skipif(not DSN, reason="OSB_TEST_PG_DSN not set")
BANK = Path(__file__).resolve().parents[1] / "data" / "bank"
DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
TODAY = date(2026, 11, 29)


@pytest.fixture
def banksrc():
    import psycopg
    name = f"osb_test_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE DATABASE {name}")
    dsn = DSN.rsplit("/", 1)[0] + "/" + name
    conn = psycopg.connect(dsn, autocommit=True)
    fx.build(conn)
    try:
        yield dsn, conn
    finally:
        conn.close()
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        admin.close()


def snapshot(conn):
    return {f"{s}.{t}": sorted(map(repr, conn.execute(f"SELECT * FROM {s}.{t}").fetchall()))
            for s in g.SCHEMAS for t in g.tables(conn, s)}


def protected_rows(conn):
    p = fx.PROTECTED
    return [conn.execute(sql, (p,)).fetchall() for sql in (
        "SELECT * FROM cbs.accounts WHERE customer_id = %s",
        "SELECT t.* FROM cbs.transactions t JOIN cbs.accounts a USING (account_id) WHERE a.customer_id = %s ORDER BY 1",
        "SELECT k.* FROM cards.cards k JOIN cbs.accounts a ON substr(a.account_id, 3)::bigint = k.account_no WHERE a.customer_id = %s",
        "SELECT m.* FROM payments.mandates m JOIN cbs.accounts a ON a.account_id = split_part(m.debit_account, '/', 2) WHERE a.customer_id = %s",
        "SELECT * FROM lending.loans WHERE 'CUST_' || upper(borrower_ref) = %s",
        "SELECT * FROM crm.crm_customers WHERE _id = replace(%s, '_', '-')")]


def test_generator_keeps_the_sources_valid(banksrc):
    _, conn = banksrc
    before = protected_rows(conn)
    gen = g.Generator(conn, seed=3, today=TODAY, protected={fx.PROTECTED},
                      rates={"txn": 100, "card": 30, "mandate": 30, "emi": 20, "premium": 20, "request": 20, "segment": 20})
    for _ in range(400):
        gen.event(gen.next_kind()[1])
    assert {"txn", "card", "mandate", "emi", "premium", "request", "segment"} <= set(gen.stats.by_kind)
    # Each account that moved ends at its newest generated transaction's balance_after, never below zero.
    gen_bad = conn.execute("""SELECT a.account_id FROM cbs.accounts a WHERE EXISTS (SELECT 1 FROM cbs.transactions t
        WHERE t.account_id = a.account_id AND t.reference_id LIKE 'GEN%%') AND a.available_balance <> (
        SELECT t.balance_after FROM cbs.transactions t WHERE t.account_id = a.account_id AND t.reference_id LIKE 'GEN%%'
        ORDER BY t.ctid DESC LIMIT 1)""").fetchall()
    assert not gen_bad
    assert not conn.execute("SELECT 1 FROM cbs.accounts WHERE available_balance < 0").fetchall()
    # Every step of each generated chain adds up.
    rows = conn.execute("SELECT account_id, amount, direction, balance_after FROM cbs.transactions "
                        "WHERE reference_id LIKE 'GEN%%' ORDER BY account_id, ctid").fetchall()
    last = {}
    for acc, amt, d, after in rows:
        if acc in last:
            assert after == last[acc] + (amt if d == "credit" else -amt)
        last[acc] = after
    assert all(r[0] == TODAY.isoformat() for r in conn.execute(
        "SELECT DISTINCT txn_date FROM cbs.transactions WHERE reference_id LIKE 'GEN%%'").fetchall())
    assert protected_rows(conn) == before


def test_same_seed_same_events(banksrc):
    _, conn = banksrc
    g.save_baseline(conn)
    runs = []
    for _ in range(2):
        gen = g.Generator(conn, seed=11, today=TODAY, protected={fx.PROTECTED})
        runs.append([gen.event(k) for k in [gen.next_kind()[1] for _ in range(60)]])
        g.reset(conn)
    assert runs[0] == runs[1]


def test_generator_speaks_each_editions_vocabulary(banksrc):
    """On the Singapore edition (PayNow, GIRO, SGD), mandates and loan and premium payments go over
    its rails and loan payments say "Instalment"; on the Indian data they use UPI and NEFT, and "EMI"."""
    _, conn = banksrc

    def run(n=300):
        gen = g.Generator(conn, 3, TODAY, {fx.PROTECTED}, {"txn": 0, "card": 0, "request": 0, "segment": 0,
                                                         "mandate": 60, "emi": 60, "premium": 60})
        with conn.transaction():
            for _ in range(n):
                gen.event(gen.next_kind()[1])
        rows = conn.execute("SELECT channel, description FROM cbs.transactions WHERE reference_id LIKE 'GEN%%'").fetchall()
        conn.execute("DELETE FROM cbs.transactions WHERE reference_id LIKE 'GEN%%'")
        return {c for c, _ in rows}, {d.split(" ", 1)[0] for _, d in rows}

    channels, words = run()
    assert channels <= {"upi", "neft"} and "EMI" in words and "Instalment" not in words

    conn.execute("UPDATE cbs.transactions SET channel = CASE channel WHEN 'upi' THEN 'paynow' WHEN 'neft' THEN 'giro' "
                 "ELSE channel END")
    conn.execute("UPDATE cbs.accounts SET currency = 'SGD'")
    conn.execute("UPDATE payments.mandates SET mandate_type = CASE mandate_type WHEN 'UPI_AUTOPAY' THEN 'PAYNOW_AUTOPAY' "
                 "ELSE 'GIRO' END")
    channels, words = run()
    assert channels <= {"paynow", "giro"} and {"paynow", "giro"} <= channels
    assert "Instalment" in words and "EMI" not in words


def test_question_time_names_the_zone():
    assert render("Current time: {now}.", datetime(2026, 11, 30, 0, 5, tzinfo=ZoneInfo("Asia/Singapore"))) == \
        "Current time: 2026-11-30 00:05 SGT."


def test_reset_restores_the_baseline_exactly(banksrc):
    _, conn = banksrc
    base = snapshot(conn)
    g.save_baseline(conn)
    gen = g.Generator(conn, seed=5, today=TODAY, protected={fx.PROTECTED},
                      rates={"txn": 50, "card": 50, "mandate": 50, "emi": 50, "premium": 50, "request": 50, "segment": 50})
    for _ in range(300):
        gen.event(gen.next_kind()[1])
    assert snapshot(conn) != base
    changed = g.reset(conn)
    assert snapshot(conn) == base
    assert changed["cbs.transactions"]["deleted"] > 0
    assert sum(v.get("restored", 0) for v in changed.values()) > 0
    assert g.reset(conn) == {k: {"deleted": 0, "restored": 0} for k in changed}       # nothing left to do


def test_roles_reach_only_their_own_schema(banksrc):
    dsn, conn = banksrc
    if not shutil.which("psql"):
        pytest.skip("psql not installed")
    out = subprocess.run(["psql", dsn, "-v", "ON_ERROR_STOP=1", "-v", "ro_password='ro-secret'",
                          "-v", "oracle_password='or-secret'", "-f", str(DEPLOY / "banksrc-roles.sql")],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    host = dsn.split("@", 1)[1].rsplit("/", 1)[0]
    url = f"postgresql://{host}/{dsn.rsplit('/', 1)[1]}"
    cfg = {s: {"type": "postgres", "dsn": url, "user": f"osb_{s}", "password": "ro-secret", "schema": s}
           for s in ("cbs", "cards", "crm")}
    dbs = Databases(cfg)
    try:
        assert dbs.list("cards") == ["card_controls", "cards"]
        assert dbs.list("crm") == ["crm_customers", "offers", "service_requests"]
        assert dbs.query("cards", "SELECT count(*) AS n FROM cards")[0]["n"] > 0
        with pytest.raises(Exception, match="permission denied"):
            dbs.query("cards", "SELECT * FROM cbs.accounts")
        with pytest.raises(Exception, match="permission denied|does not exist"):
            dbs.query("crm", "SET search_path TO cbs; SELECT * FROM accounts")
        with pytest.raises(Exception, match="read-only"):
            dbs.query("cbs", "UPDATE accounts SET available_balance = 0")
    finally:
        dbs.close()


def test_live_answers_run_on_banksrc(banksrc):
    dsn, conn = banksrc
    oracle = Oracle(dsn)
    dom = load_domain("bank", BANK.parent)
    at = datetime(2026, 11, 29, 14, 5, tzinfo=ZoneInfo("Asia/Kolkata"))
    got = {q.id: oracle.compute(q.live, at) for q in dom.questions.values() if q.live}
    assert set(got) >= {"bank-q2", "bank-q7", "bank-q21", "bank-f1", "bank-f2"}
    assert got["bank-f1"] == ["count", 0]               # nothing posted today yet
    # A debit today on an account of a customer with a frozen card moves the fraud sweep.
    cust, acc = conn.execute("""SELECT a.customer_id, a.account_id FROM cbs.accounts a JOIN cards.cards k
        ON substr(a.account_id, 3)::bigint = k.account_no WHERE k.status = 'frozen' AND a.available_balance > 100
        ORDER BY 1 LIMIT 1""").fetchone()
    gen = g.Generator(conn, today=at.date())
    with conn.transaction():
        assert gen.post(acc, "debit", 50, "upi", "test")
    assert oracle.compute(dom.questions["bank-f1"].live, at) == ["count", 1]
    q21 = got["bank-q21"]
    assert q21[0] == "labeled" and all(isinstance(s[1][1], float) for s in q21[1])
    assert "Current time: 2026-11-29 14:05 IST." in render(dom.questions["bank-f1"].text, at)


def test_fill():
    assert fill(["all", [["count", "$n"], ["money", "$x", 1.0]]], {"n": 3, "x": 2.345}) == \
        ["all", [["count", 3], ["money", 2.35, 1.0]]]
    assert fill(["count", "$n"], {"n": None}) == ["count", 0]


def test_verdict_accepts_any_value_seen_and_marks_stale(data_dir):
    q = load_domain("toy", data_dir).questions["toy-1"]

    def arm(answer):
        return {"answer": answer, "submitted": True, "tokens": {"total": 1000}, "elapsed_s": 5}
    exp = Expected(at_load=["count", 0])
    exp.add(["count", 68])
    exp.add(["count", 69])
    v = verdict(q, {"warehouse": arm("None found: 0 customers as of the last load."), "tapstate": arm("69 customers")},
                "m", True, expected=exp)
    assert v["winner"] == "tapstate" and v["live"]["moved"]
    assert "right as of the nightly load" in v["why"] and "changed during the run" in v["why"]
    assert v["pair"] == ["warehouse", "tapstate"] and v["expected"] == "68 or 69"


def test_live_run_end_to_end(banksrc, data_dir):
    """A run on a live question: the expected answer comes from banksrc at the start."""
    dsn, conn = banksrc
    dom = load_domain("toy", data_dir)
    q = dom.questions["toy-1"]
    q.text = "Current time: {now}. How many credit cards are frozen?"
    q.live = {"answer": ["count", "$n"], "sql": {"n": "SELECT count(*) FROM cards.cards WHERE card_type = 'CREDIT' "
                                                      "AND status = 'frozen'"}}
    n = conn.execute("SELECT count(*) FROM cards.cards WHERE card_type = 'CREDIT' AND status = 'frozen'").fetchone()[0]
    say = lambda x: [("return_answer", {"answer": f"{x} cards"})]
    backend = FakeBackend({"cards": say(n), "state": say(n + 100)})

    async def go():
        mgr = RunManager(dom, backend, sandbox_mode="local", oracle=Oracle(dsn, poll_s=0.05))
        run = mgr.start("toy-1", "model-a")
        evs = [ev async for ev in run.stream()]
        return run, evs
    run, evs = asyncio.run(go())
    started = next(e for e in evs if e["type"] == "started")
    assert "Current time: " in started["question"]["text"] and "{now}" not in started["question"]["text"]
    v = run.result["verdict"]
    assert run.result["arms"]["direct"]["correct"] and not run.result["arms"]["tapstate"]["correct"]
    assert v["winner"] == "direct" and v["expected"] == str(n)


def test_live_question_without_checker_is_refused(data_dir):
    dom = load_domain("toy", data_dir)
    q = dom.questions["toy-1"]
    q.answer, q.live = None, {"answer": ["count", "$n"], "sql": {"n": "SELECT 1"}}
    mgr = RunManager(dom, FakeBackend({}), sandbox_mode="local")
    assert not mgr.runnable(q)


def test_warehouse_load_swaps_the_copy_in_whole():
    mongomock = pytest.importorskip("mongomock")
    client = mongomock.MongoClient()
    view = client["views"]["bank_customer"]
    view.insert_many([{"_id": f"C{i}", "customer_id": f"C{i}", "accounts": []} for i in range(5)])
    wh = client["bank_warehouse"]
    wh["customer"].insert_one({"_id": "old"})
    at = datetime(2026, 11, 29, 0, 0, 4, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert g.load_warehouse(view, wh, at) == 5
    assert sorted(d["_id"] for d in wh["customer"].find()) == [f"C{i}" for i in range(5)]
    assert wh["_meta"].find_one({"_id": "load"})["loaded_at"] == "2026-11-29T00:00:04+05:30"
    assert "customer_loading" not in wh.list_collection_names()


def test_view_signature_matches_source_signature_shape():
    mongomock = pytest.importorskip("mongomock")
    coll = mongomock.MongoClient()["v"]["c"]
    coll.insert_one({"_id": "C1", "profile": {"segment": "HNI"},
                     "accounts": [{"available_balance": 10.5, "transactions": [{}, {}]}],
                     "cards": [{"status": "frozen"}], "mandates": [{"status": "active"}],
                     "loans": [{"outstanding": 3.0}], "requests": [{"status": "OPEN"}]})
    sig = g.view_signature(coll)
    assert set(sig) == set(g.SOURCE_SIGNATURE)
    assert sig == {"transactions": 2, "balance": 10.5, "frozen_cards": 1, "active_mandates": 1, "outstanding": 3.0,
                   "open_requests": 1, "hni": 1}


def test_next_date():
    assert g.next_date("2026-01-31", "monthly", TODAY) == "2026-02-28"
    assert g.next_date("2026-07-10", "quarterly", TODAY) == "2026-10-10"
    assert g.next_date("2026-07-10", "weekly", TODAY) == "2026-07-17"
    assert g.next_date(None, "yearly", TODAY) == "2027-11-29"


def test_three_agent_verdict(data_dir):
    q = load_domain("toy", data_dir).questions["toy-1"]

    def arm(answer, tokens):
        return {"answer": answer, "submitted": True, "tokens": {"total": tokens}, "elapsed_s": 5}
    exp = Expected(at_load=["count", 0])
    exp.add(["count", 68])
    v = verdict(q, {"direct": arm("68", 90000), "warehouse": arm("0 as of last night", 15000), "tapstate": arm("68", 20000)},
                "m", True, expected=exp)
    assert v["winner"] == "tapstate" and v["pair"] == ["direct", "warehouse", "tapstate"]
    assert "Direct sources and Tapstate correct, nightly warehouse not" in v["why"] and "4.5x fewer" in v["why"]
    assert "right as of the nightly load" in v["why"]
    assert v["ratios"]["direct"]["tokens"] == 4.5 and v["ratios"]["tapstate"]["tokens"] == 1.0
    v = verdict(q, {"direct": arm("68", 21000), "warehouse": arm("0", 15000), "tapstate": arm("68", 20000)}, "m", True,
                expected=exp)
    assert v["winner"] == "tie" and v["tied"] == ["tapstate", "direct"]
    v = verdict(q, {"direct": arm("1", 1), "warehouse": arm("2", 1), "tapstate": arm(None, 1)}, "m", True, expected=exp)
    assert v["winner"] is None and v["why"] == "No agent answered correctly."


def test_freshness_question_runs_three_agents(data_dir):
    import yaml
    dom_dir = data_dir / "toy"
    raw = yaml.safe_load((dom_dir / "arms.yaml").read_text())
    raw["arms"]["warehouse"] = {**raw["arms"]["tapstate"], "label": "Nightly warehouse"}
    raw["freshness_arms"] = ["direct", "warehouse", "tapstate"]
    (dom_dir / "arms.yaml").write_text(yaml.safe_dump(raw))
    dom = load_domain("toy", data_dir)
    q = dom.questions["toy-1"]
    mgr = RunManager(dom, FakeBackend({"*": [("return_answer", {"answer": "1"})]}), sandbox_mode="local")
    assert mgr.pair(None, q) == ("direct", "tapstate")
    q.freshness = True
    assert mgr.pair(None, q) == ("direct", "warehouse", "tapstate")
    assert mgr.pair(["warehouse", "tapstate"], q) == ("warehouse", "tapstate")
    with pytest.raises(ValueError):
        mgr.pair(["direct", "direct"], q)

    async def go():
        run = mgr.start("toy-1", "model-a")
        return run, [ev async for ev in run.stream()]
    run, evs = asyncio.run(go())
    assert {e["arm"] for e in evs if e["type"] == "done"} == {"direct", "warehouse", "tapstate"}
    assert list(run.result["arms"]) == ["direct", "warehouse", "tapstate"]
    assert run.result["verdict"]["winner"] == "tie"


def test_three_agent_runs_reserve_more():
    from osbench.guards import Guards, Ledger, Price
    import tempfile
    g3 = Guards(Ledger(tempfile.mktemp(suffix=".db")), {"m": Price(1.0, 1.0)}, reserve_tokens=400_000)
    assert g3.estimate("m", 3) == pytest.approx(g3.estimate("m") * 1.5)
