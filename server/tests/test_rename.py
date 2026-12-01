"""scripts/rename_customers.py: the featured customers get their new names everywhere a name is kept,
in the live tables and the baseline, keys and answers stay as they were, and replays are rewritten.
The database part needs OSB_TEST_PG_DSN and the small synthetic banksrc (banksrc_fixture.py)."""
import importlib.util
import json
import re
import uuid
from pathlib import Path

import pytest

import banksrc_fixture as fx

DSN = fx.test_dsn()
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rename_customers.py"


def load():
    spec = importlib.util.spec_from_file_location("rename_customers", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_questions_and_page_use_only_the_new_names():
    mod = load()
    texts = [(ROOT / "data" / "bank" / f).read_text() for f in ("questions.json", "catalog.yaml")]
    texts += [(ROOT.parent / "web" / "src" / "locales" / f).read_text() for f in ("ja.json", "zh.json")]
    for t in texts:
        for old in mod.RENAMES:
            assert old not in t
    qs = json.loads(texts[0])["questions"]
    named = {m.group(1) for q in qs for m in [re.search(r"[Cc]ustomer (.+?) \(the only customer", q["text"])] if m}
    assert named == set(mod.RENAMES.values())
    for q in qs:                       # the plain-English title names the same customer as the agents' text
        m = re.search(r"[Cc]ustomer (.+?) \(the only customer", q["text"])
        if m:
            assert m.group(1) in q["title"]


def test_replays_are_rewritten(tmp_path):
    mod = load()
    rec = {"question_id": "bank-q5", "events": [{"sql": "SELECT * FROM cbs.customers WHERE name = 'Tan Jia Hui'"},
                                                 {"text": "Kelvin Tay Wei Ming's balance; not Tan Jia Huis"}]}
    (tmp_path / "a.json").write_text(json.dumps(rec))
    (tmp_path / "b.json").write_text(json.dumps({"question_id": "bank-q2", "events": []}))
    assert mod.rewrite_replays(tmp_path, dry_run=True) == {"a.json": 2}
    assert "Tan Jia Hui" in (tmp_path / "a.json").read_text()
    mod.rewrite_replays(tmp_path, dry_run=False)
    out = json.loads((tmp_path / "a.json").read_text())
    assert out["events"][0]["sql"].endswith("name = 'Karen Chan'")
    assert out["events"][1]["text"] == "Kenneth Wong's balance; not Tan Jia Huis"


@pytest.mark.skipif(not DSN, reason="OSB_TEST_PG_DSN not set")
def test_rename_end_to_end():
    import psycopg
    from psycopg.rows import dict_row
    from osbench import generator as g
    mod = load()

    name = f"osb_test_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE DATABASE {name}")
    dsn = DSN.rsplit("/", 1)[0] + "/" + name
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            ids = fx.build(conn)
            featured = dict(zip(mod.RENAMES, ids[:4]))
            for old, cid in featured.items():
                conn.execute("UPDATE cbs.customers SET name = %s WHERE customer_id = %s", (old, cid))
                conn.execute("UPDATE cbs.account_holders SET holder_name = %s WHERE account_id IN "
                             "(SELECT account_id FROM cbs.accounts WHERE customer_id = %s)", (old, cid))
                conn.execute("UPDATE crm.crm_customers SET email = 'tan.jia42@mail.com.sg' WHERE _id = %s",
                             (cid.replace("_", "-", 1),))
            conn.execute("UPDATE cbs.accounts SET nominee_name = 'Tan Jia Hui' WHERE customer_id = %s", (ids[5],))
            conn.execute("UPDATE crm.service_requests SET description = 'Call from Tan Jia Hui about a card'")
            g.save_baseline(conn)
            before = conn.execute("SELECT customer_id FROM cbs.customers ORDER BY 1").fetchall()
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            # the fixture's ids are not the protected customers of live.json, so check() refuses them
            with pytest.raises(SystemExit, match="not in live.json protected_customers"):
                mod.check(conn)
            with conn.transaction():
                changed = mod.apply(conn, featured)
        assert changed["osb_baseline.cbs__customers.name"] == 4
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT customer_id FROM cbs.customers ORDER BY 1").fetchall() == before
            for old, new in mod.RENAMES.items():
                assert conn.execute("SELECT customer_id FROM cbs.customers WHERE name = %s", (new,)).fetchall() == [(featured[old],)]
                assert conn.execute("SELECT count(*) FROM osb_baseline.cbs__customers WHERE name = %s", (old,)).fetchone()[0] == 0
            for t in ("cbs.account_holders", "osb_baseline.cbs__account_holders"):
                assert conn.execute(f"SELECT count(*) FROM {t} WHERE holder_name IN ('Tan Jia Hui', 'Foo Jia Hui')").fetchone()[0] == 0
            assert conn.execute("SELECT DISTINCT nominee_name FROM cbs.accounts WHERE customer_id = %s", (ids[5],)).fetchall() == [("Karen Chan",)]
            assert conn.execute("SELECT DISTINCT description FROM crm.service_requests").fetchall() == [("Call from Karen Chan about a card",)]
            email = conn.execute("SELECT email FROM crm.crm_customers WHERE _id = %s", (featured["Tan Jia Hui"].replace("_", "-", 1),)).fetchone()[0]
            assert email.startswith("karen.chan") and email.endswith("@mail.com.sg")
        # the nightly reset now restores the new names
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("UPDATE cbs.customers SET name = 'x' WHERE customer_id = %s", (featured["Tan Jia Hui"],))
            g.reset(conn)
            assert conn.execute("SELECT name FROM cbs.customers WHERE customer_id = %s", (featured["Tan Jia Hui"],)).fetchone()[0] == "Karen Chan"
    finally:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()
