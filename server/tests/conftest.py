import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MODELS = """default: model-a
models:
  - {id: model-a, label: Model A, provider: X, public: true, tool_use: good}
  - {id: model-hidden, label: Hidden, provider: X, public: false, tool_use: good}
  - {id: model-notools, label: No tools, provider: X, public: true, tool_use: none}
"""


@pytest.fixture
def data_dir(tmp_path):
    """A tiny domain: the direct arm reads two SQLite systems, the 'tapstate' arm one joined table."""
    dom = tmp_path / "toy"
    (dom / "descriptions").mkdir(parents=True)
    cards = sqlite3.connect(dom / "cards.db")
    cards.execute("CREATE TABLE cards (card_id TEXT, owner TEXT, status TEXT)")
    cards.executemany("INSERT INTO cards VALUES (?,?,?)",
                      [("C1", "cust-1", "FROZEN"), ("C2", "cust-2", "ACTIVE"), ("C3", "cust-2", "FROZEN")])
    cards.commit()
    crm = sqlite3.connect(dom / "crm.db")
    crm.execute("CREATE TABLE customers (customer_id TEXT, segment TEXT)")
    crm.executemany("INSERT INTO customers VALUES (?,?)", [("CUST_1", "HNI"), ("CUST_2", "MASS")])
    crm.execute("CREATE TABLE big (x TEXT)")
    crm.executemany("INSERT INTO big VALUES (?)", [("y" * 50,)] * 400)
    crm.commit()
    state = sqlite3.connect(dom / "state.db")
    state.execute("CREATE TABLE customer (customer_id TEXT, segment TEXT, frozen_cards INTEGER)")
    state.executemany("INSERT INTO customer VALUES (?,?,?)", [("CUST_1", "HNI", 1), ("CUST_2", "MASS", 1)])
    state.commit()
    (dom / "descriptions" / "direct.txt").write_text("Two systems: cards and crm.")
    (dom / "descriptions" / "tapstate.txt").write_text("One system: state.")
    (dom / "arms.yaml").write_text(f"""domain: toy
arms:
  direct:
    label: Direct sources
    description_file: descriptions/direct.txt
    databases:
      cards: {{type: sqlite, path: "{dom}/cards.db"}}
      crm: {{type: sqlite, path: "{dom}/crm.db"}}
  tapstate:
    label: Tapstate
    description_file: descriptions/tapstate.txt
    databases:
      state: {{type: sqlite, path: "{dom}/state.db"}}
""")
    (dom / "questions.json").write_text(json.dumps({"questions": [
        {"id": "toy-1", "group": "many_customers", "systems": ["cards", "crm"],
         "text": "How many frozen cards do HNI customers hold?", "answer": ["count", 1], "why": "join",
         "recorded": {"model": "model-a", "runs": 5, "direct_median_tokens": 50000, "tapstate_median_tokens": 10000}}]}))
    (tmp_path / "models.yaml").write_text(MODELS)
    return tmp_path


DIRECT_SCRIPT = [
    ("list_db", {"db_name": "cards"}),
    ("query_db", {"db_name": "cards", "query": "SELECT card_id, owner FROM cards WHERE status = 'FROZEN'"}),
    ("query_db", {"db_name": "crm", "query": "SELECT customer_id FROM customers WHERE segment = 'HNI'"}),
    ("execute_python", {"code": "print(sum(1 for c in var_call_2 if c['owner'].replace('-', '_').upper() "
                                "in {r['customer_id'] for r in var_call_3}))"}),
    ("return_answer", {"answer": "HNI customers hold 1 frozen card."}),
]
STATE_SCRIPT = [
    ("query_db", {"db_name": "state", "query": "SELECT SUM(frozen_cards) AS n FROM customer WHERE segment = 'HNI'"}),
    ("return_answer", {"answer": "1"}),
]
