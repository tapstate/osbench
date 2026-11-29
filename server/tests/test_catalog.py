"""The data page's catalog: tables, columns, counts, featured rows first, private fields hidden."""
import asyncio
import sqlite3

import httpx

from osbench.api import create_app
from osbench.catalog import Catalog, _clean
from osbench.config import load_domain
from test_webapp import fake, guards


def test_catalog_without_config_lists_every_source_system(data_dir):
    cat = Catalog(load_domain("toy", data_dir), data_dir).get()
    systems = {s["id"]: s for s in cat["systems"]}
    assert set(systems) == {"cards", "crm"}
    cards = systems["cards"]["tables"][0]
    assert cards["name"] == "cards" and cards["rows"] == 3 and len(cards["sample"]) == 3
    assert [c["name"] for c in cards["columns"]] == ["card_id", "owner", "status"]
    assert cards["columns"][0]["type"] == "TEXT" and systems["cards"]["engine"] == "SQLite"
    big = next(t for t in systems["crm"]["tables"] if t["name"] == "big")
    assert big["rows"] == 400 and len(big["sample"][0]["x"]) == 41       # 40 characters and an ellipsis


def test_catalog_features_a_customer_and_hides_fields(data_dir):
    db = data_dir / "toy" / "crm.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE contacts (customer_id TEXT, email TEXT)")
    con.executemany("INSERT INTO contacts VALUES (?,?)", [("CUST_1", "a@x"), ("CUST_2", "b@x"), ("CUST_3", None)])
    con.commit()
    (data_dir / "toy" / "catalog.yaml").write_text("""
hide_fields: [email]
featured: {customer_id: CUST_2}
systems:
  crm:
    label: CRM
    first: contacts
    keys: [customer_id]
    featured: {contacts: "customer_id = 'CUST_2'", customers: "no_such_column = 1"}
  cards: {label: Cards}
key_formats: [{system: CRM, where: contacts.customer_id, how: Upper case, example: CUST_2}]
state: {arm: tapstate, collection: customer, where: "customer_id = 'CUST_2'"}
""")
    cat = Catalog(load_domain("toy", data_dir), data_dir).get()
    assert [s["id"] for s in cat["systems"]] == ["crm", "cards"]
    crm = cat["systems"][0]
    contacts = crm["tables"][0]
    assert contacts["name"] == "contacts" and contacts["featured_rows"] == 1 and contacts["featured_total"] == 1
    assert contacts["sample"][0]["customer_id"] == "CUST_2"
    assert contacts["sample"][0]["email"] == "(hidden)" and contacts["sample"][-1]["email"] is None
    customers = next(t for t in crm["tables"] if t["name"] == "customers")
    assert customers["featured_rows"] is None and len(customers["sample"]) == 2     # bad condition: plain rows
    assert cat["state"]["document"]["customer_id"] == "CUST_2" and cat["state"]["rows"] == 2
    assert cat["keys"][0]["example"] == "CUST_2"


def test_clean_cuts_lists_and_hides_nested_fields():
    doc = {"profile": {"email": "a@x", "name": "N"}, "cards": [{"id": 1}, {"id": 2}, {"id": 3}], "tags": []}
    out = _clean(doc, {"email"}, cut_lists=True)
    assert out["profile"] == {"email": "(hidden)", "name": "N"}
    assert out["cards"] == [{"id": 1}, "… 2 more"] and out["tags"] == []


def test_data_endpoint(data_dir):
    app = create_app(backend=fake(), domain="toy", sandbox_mode="local", data_dir=data_dir, guards=guards())

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/api/data")
            assert r.status_code == 200 and {s["id"] for s in r.json()["systems"]} == {"cards", "crm"}
    asyncio.run(go())
