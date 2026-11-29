"""A small synthetic banksrc for tests: the six source schemas with banksrc's own tables, columns
and key formats (agent-state-bench dab/load_bank_to_postgres.py), and a few customers.

Needs a Postgres the tests may create databases on: OSB_TEST_PG_DSN, e.g.
postgresql://postgres@127.0.0.1:55432/postgres. Tests that use it are skipped without it.
"""
from __future__ import annotations

import os
import random

DDL = {
    "cbs": {
        "customers": "customer_id TEXT PRIMARY KEY, name TEXT, age INTEGER, gender TEXT, senior_citizen BOOLEAN, "
                     "kyc_status TEXT, monthly_income BIGINT, comm_line1 TEXT, comm_line2 TEXT, comm_city TEXT, "
                     "comm_state TEXT, comm_pincode TEXT, perm_line1 TEXT, perm_line2 TEXT, perm_city TEXT, "
                     "perm_state TEXT, perm_pincode TEXT",
        "accounts": "account_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES cbs.customers, account_type TEXT, "
                    "status TEXT, ifsc TEXT, home_branch TEXT, nominee_name TEXT, nominee_relationship TEXT, "
                    "open_date TEXT, available_balance NUMERIC(16,2), hold_amount NUMERIC(16,2), currency TEXT",
        "account_holders": "account_id TEXT REFERENCES cbs.accounts, holder_seq INTEGER, holder_name TEXT, "
                           "PRIMARY KEY (account_id, holder_seq)",
        "transactions": "reference_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES cbs.accounts, txn_date TEXT, "
                        "description TEXT, amount NUMERIC(16,2), direction TEXT, channel TEXT, balance_after NUMERIC(16,2)",
        "cheques": "account_id TEXT REFERENCES cbs.accounts, cheque_number TEXT, status TEXT, "
                   "PRIMARY KEY (account_id, cheque_number)",
        "deposits": "deposit_id TEXT, payout_account TEXT REFERENCES cbs.accounts, kind TEXT, principal NUMERIC(16,2), "
                    "rate NUMERIC(6,3), tenure_months INTEGER, start_date TEXT, maturity_date TEXT, "
                    "maturity_amount NUMERIC(16,2), payout_type TEXT, maturity_instruction TEXT, status TEXT, "
                    "nominee_name TEXT, nominee_relationship TEXT, monthly_installment NUMERIC(16,2), "
                    "installments_paid INTEGER, total_deposited NUMERIC(16,2), source_account TEXT, "
                    "PRIMARY KEY (deposit_id, payout_account)",
    },
    "cards": {
        "cards": "card_id TEXT, account_no BIGINT, card_type TEXT, network TEXT, status TEXT, "
                 "credit_limit DOUBLE PRECISION, available_limit DOUBLE PRECISION, PRIMARY KEY (card_id, account_no)",
        "card_controls": "card_id TEXT, account_no BIGINT, channel TEXT, region TEXT, enabled INTEGER, daily_limit BIGINT, "
                         "PRIMARY KEY (card_id, account_no, channel, region)",
    },
    "lending": {
        "loans": "loan_id TEXT, borrower_ref TEXT, loan_type TEXT, outstanding NUMERIC(16,2), rate NUMERIC(6,3), "
                 "emi NUMERIC(16,2), remaining_tenure_months INTEGER, next_due_date TEXT, status TEXT, "
                 "PRIMARY KEY (loan_id, borrower_ref)",
    },
    "payments": {
        "mandates": "mandate_id TEXT PRIMARY KEY, debit_account TEXT, payee TEXT, amount BIGINT, frequency TEXT, "
                    "next_debit_date TEXT, status TEXT, mandate_type TEXT",
    },
    "insurance": {
        "policies": "policy_id TEXT PRIMARY KEY, policyholder_ref TEXT, policy_name TEXT, insurer TEXT, "
                    "sum_assured NUMERIC(16,2), premium NUMERIC(16,2), frequency TEXT, status TEXT, "
                    "next_premium_date TEXT, nominee_name TEXT, nominee_relationship TEXT",
    },
    "crm": {
        "crm_customers": "_id TEXT PRIMARY KEY, segment TEXT, profession TEXT, sector TEXT, employer TEXT, "
                         "marital_status TEXT, email TEXT, phone TEXT",
        "service_requests": "_id TEXT PRIMARY KEY, request_id TEXT, category TEXT, description TEXT, "
                            "related_transaction_id TEXT, account_id TEXT, status TEXT, priority TEXT, created_at TEXT, eta TEXT",
        "offers": "_id BIGINT PRIMARY KEY, customer TEXT, offer_id TEXT, type TEXT, title TEXT, detail TEXT, indicative BOOLEAN",
    },
}

PROTECTED = "CUST_00000000"


def build(conn, n_customers: int = 40, seed: int = 1):
    """Creates the six schemas and fills them. `conn`: autocommit psycopg connection to an empty database."""
    rng = random.Random(seed)
    for s, tables in DDL.items():
        conn.execute(f"CREATE SCHEMA {s}")
        for t, ddl in tables.items():
            conn.execute(f"CREATE TABLE {s}.{t} ({ddl})")
    ids = [PROTECTED] + [f"CUST_{rng.randrange(16**8):08X}" for _ in range(n_customers - 1)]
    n_acc = 0
    for i, cid in enumerate(ids):
        suffix = cid.split("_")[1]
        conn.execute("INSERT INTO cbs.customers (customer_id, name, age, senior_citizen, comm_state) VALUES (%s,%s,%s,%s,%s)",
                     (cid, f"Customer {i}", 30 + i % 40, i % 5 == 0, ["Kerala", "Maharashtra"][i % 2]))
        conn.execute("INSERT INTO crm.crm_customers (_id, segment, sector) VALUES (%s,%s,%s)",
                     (cid.replace("_", "-"), ["MASS", "AFFLUENT", "HNI"][i % 3],
                      "Information Technology" if i % 4 == 0 else "Retail"))
        accs = []
        for typ in (["SAVINGS"] + (["CURRENT"] if i % 3 == 0 else [])):
            n_acc += 1
            acc = ("SB" if typ == "SAVINGS" else "CA") + f"{1000000000 + n_acc * 7919}"
            accs.append(acc)
            bal = 0.0
            conn.execute("INSERT INTO cbs.accounts VALUES (%s,%s,%s,'active','IFSC0001','Branch',NULL,NULL,'2024-01-01',0,%s,'INR')",
                         (acc, cid, typ, 500.0 if i % 7 == 0 else 0.0))
            for d in range(6):
                amt = round(rng.uniform(500, 90000), 2)
                direction = "credit" if d < 2 or rng.random() < 0.4 else "debit"
                if direction == "debit" and amt > bal:
                    direction = "credit"
                bal = round(bal + amt if direction == "credit" else bal - amt, 2)
                conn.execute("INSERT INTO cbs.transactions VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                             (f"REF{acc}{d}", acc, f"2026-06-{15 + d:02d}", f"{direction} {d}", amt, direction,
                              rng.choice(["atm", "upi", "neft"]) if direction == "debit" else rng.choice(["upi", "neft"]), bal))
            conn.execute("UPDATE cbs.accounts SET available_balance = %s WHERE account_id = %s", (bal, acc))
            for k in range(2):
                conn.execute("INSERT INTO cards.cards VALUES (%s,%s,%s,'VISA',%s,100000,50000)",
                             (f"CARD{n_acc}{k}", int(acc[2:]), "CREDIT" if k else "DEBIT",
                              "frozen" if rng.random() < 0.3 else "active"))
        if i % 2 == 0:
            conn.execute("INSERT INTO cbs.deposits (deposit_id, payout_account, kind, status) VALUES (%s,%s,'FD','active')",
                         (f"FD{i}", accs[0]))
        if i % 3 != 2:
            conn.execute("INSERT INTO lending.loans VALUES (%s,%s,%s,%s,9.5,%s,60,'2026-07-05','active')",
                         (f"LN{i}", suffix.lower(), ["home_loan", "personal_loan"][i % 2], 500000 + i * 1000, 12000))
        if i % 2 == 1:
            conn.execute("INSERT INTO insurance.policies (policy_id, policyholder_ref, insurer, premium, frequency, status, "
                         "next_premium_date) VALUES (%s,%s,'Insurer',%s,'yearly','active','2026-08-01')",
                         (f"POL{i}", f"OURB:{suffix}", 15000))
        conn.execute("INSERT INTO payments.mandates VALUES (%s,%s,%s,%s,'monthly','2026-07-10',%s,%s)",
                     (f"MND{i}", f"IFSC0001/{accs[0]}", ["Electricity Autopay", "Gym"][i % 2], 1500 + i,
                      "paused" if i % 5 == 0 else "active", "UPI_AUTOPAY" if i % 2 else "NACH"))
        conn.execute("INSERT INTO crm.service_requests VALUES (%s,%s,'card','Card issue',NULL,%s,%s,'high','2026-06-20T10:00:00','2026-06-25')",
                     (f"SR{i}", f"SR{i}", accs[0], "OPEN" if i % 2 else "RESOLVED"))
    return ids


def test_dsn() -> str | None:
    return os.environ.get("OSB_TEST_PG_DSN")
