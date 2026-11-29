"""The Singapore localisation (osbench/locale_sg.py, scripts/localize.py). The pure functions always run;
the end-to-end run needs OSB_TEST_PG_DSN and uses the small synthetic banksrc (banksrc_fixture.py)."""
import importlib.util
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

import banksrc_fixture as fx
from osbench import locale_sg as L

DSN = fx.test_dsn()
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "localize.py"


def test_name_map_is_one_to_one_and_stable():
    olds = {f"Person {i} Patel": ("male" if i % 2 else "female") for i in range(700)}
    olds.update({"Dr. Anjali Vikram Deshmukh": "female", "—": "female"})
    a, b = L.name_map(olds), L.name_map(dict(reversed(list(olds.items()))))
    assert a == b
    assert len(set(a.values())) == len(a)
    assert a["—"] == "—" and a["Dr. Anjali Vikram Deshmukh"].startswith("Dr. ")
    malay_women = [n for o, n in a.items() if " binte " in n]
    assert all(olds[o] == "female" for o, n in a.items() if n in malay_women)


def test_money_scaling_keeps_types_and_rounds():
    assert L.scale(74550, "everyday", 10) == 5590
    assert isinstance(L.scale(74550, "everyday", 10), int)
    assert L.scale(Decimal("-1800.00"), "everyday", "0.01") == Decimal("-135.00")
    assert L.scale(2000000.0, "everyday", "0.01") == 150000.0
    assert L.scale(Decimal("312500"), "loan", "0.01") == Decimal("31250.00")
    assert L.scale(None, "loan", 1) is None


def test_text_converts_rupees_terms_and_places():
    places = {"Kolkata": "Tampines", "West Bengal": "Singapore"}
    assert L.text("Credit Limit Upgrade to ₹1.2 Lakhs", places) == "Credit Limit Upgrade to S$9,000"
    assert L.text("Pre-approved top-up loan of ₹5,00,000 at 8.5", places) == "Pre-approved top-up loan of S$38,000 at 8.5"
    assert L.text("UPI Payment – Rent to Landlord", places) == "PayNow Payment – Rent to Landlord"
    assert L.text("Government of West Bengal", places) == "Singapore Public Service"
    assert L.text("Kolkata Medical College Hospital", places) == "Tampines Medical College Hospital"
    assert L.text("Rupay Select Credit Card", places) == "NETS Select Credit Card"
    assert L.text("EMI Home loan", places) == "instalment Home loan"


def test_contacts_and_addresses():
    assert L.phone("+91 98765 43210").startswith("+65 ")
    assert L.email("priya.m@mail.co.in", "Tan Hui Min").endswith("@mail.com.sg")
    assert L.email("x@gmail.com", "Nur Aisyah binte Rahman").startswith("nur.aisyah")
    l1, l2, postal = L.address("CUST_1", ("Tampines", "52", "East"), 0.5)
    assert l1.startswith("Blk ") and l2 == f"Singapore {postal}" and postal.startswith("52") and len(postal) == 6


@pytest.mark.skipif(not DSN, reason="OSB_TEST_PG_DSN not set")
def test_localize_end_to_end():
    import psycopg
    from psycopg.rows import dict_row
    spec = importlib.util.spec_from_file_location("localize", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    name = f"osb_test_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE DATABASE {name}")
    dsn = DSN.rsplit("/", 1)[0] + "/" + name
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            ids = fx.build(conn)
            conn.execute("UPDATE cbs.customers SET name = 'Madhavi Nareshbhai Patel', gender = 'female', comm_city = 'Kolkata', "
                         "perm_city = 'Kolkata', monthly_income = 74550 WHERE customer_id = %s", (ids[1],))
            conn.execute("UPDATE cbs.customers SET comm_city = 'New Delhi', perm_city = 'New Delhi', gender = 'male' "
                         "WHERE customer_id <> %s", (ids[1],))
            conn.execute("UPDATE cbs.accounts SET ifsc = 'OURB0105821', home_branch = 'Kolkata Main Branch', "
                         "nominee_name = 'Madhavi Nareshbhai Patel'")
            conn.execute("UPDATE payments.mandates SET debit_account = replace(debit_account, 'IFSC0001', 'OURB0105821')")
            conn.execute("UPDATE crm.offers SET title = title")
            before = conn.execute("SELECT customer_id FROM cbs.customers ORDER BY 1").fetchall()
            bal = conn.execute("SELECT sum(available_balance) FROM cbs.accounts").fetchone()[0]

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.transaction():
                job = mod.Job(conn)
                job.run()
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT customer_id FROM cbs.customers ORDER BY 1").fetchall() == before
            row = conn.execute("SELECT name, comm_city, comm_state, comm_line2, monthly_income FROM cbs.customers "
                               "WHERE customer_id = %s", (ids[1],)).fetchone()
            assert row[0] != "Madhavi Nareshbhai Patel" and row[1] == "Tampines" or row[1] in {t[0] for t in L.TOWNS}
            assert row[3].startswith("Singapore ") and row[4] == 5590
            # the nominee is the same person as the customer, so the same new name
            assert conn.execute("SELECT count(*) FROM cbs.accounts WHERE nominee_name = %s", (row[0],)).fetchone()[0] > 0
            assert conn.execute("SELECT DISTINCT currency FROM cbs.accounts").fetchall() == [("SGD",)]
            assert conn.execute("SELECT DISTINCT ifsc FROM cbs.accounts").fetchall() == [("7391-001",)]
            assert conn.execute("SELECT count(*) FROM payments.mandates WHERE debit_account NOT LIKE '7391-001/%'").fetchone()[0] == 0
            assert {r[0] for r in conn.execute("SELECT DISTINCT channel FROM cbs.transactions")} <= {"paynow", "giro", "atm"}
            assert {r[0] for r in conn.execute("SELECT DISTINCT mandate_type FROM payments.mandates")} == {"PAYNOW_AUTOPAY", "NACH"}
            new_bal = conn.execute("SELECT sum(available_balance) FROM cbs.accounts").fetchone()[0]
            assert abs(new_bal - bal * Decimal("0.075")) < 1
            # keys untouched: the cards still join to the accounts, loans to customers
            assert conn.execute("SELECT count(*) FROM cards.cards c LEFT JOIN cbs.accounts a ON c.account_no = "
                                "substr(a.account_id, 3)::bigint WHERE a.account_id IS NULL").fetchone()[0] == 0
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with pytest.raises(SystemExit, match="already localised"):
                mod.Job(conn).run()
    finally:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()
