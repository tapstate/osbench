"""Prototype of the retail dataset generator (design stage, not the build).

Generates one seeded, fully synthetic omnichannel retailer, writes it out as six source systems with
their own key formats (six SQLite files here; the build writes them as six schemas of retailsrc in Postgres),
and checks each draft question twice: once over the canonical model in Python and once with SQL over
the split sources only, the way the direct agent would have to. Both must agree.

    python3 docs/retail/prototype_generator.py [--out DIR] [--seed N]

Everything here is invented by this script. No real customers, products or stores. Amounts are in SGD.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

CLOCK = datetime(2026, 11, 27, 14, 0)          # site clock of the baseline (Asia/Singapore); the build uses the business date
TODAY = CLOCK.date()
N_CUSTOMERS = 1500
STORES = [f"S{n:03d}" for n in range(1, 13)]   # canonical location codes
DC = "DC1"
CITIES = ["Orchard", "Tampines", "Jurong East", "Woodlands", "Bishan", "Bedok", "Punggol", "Clementi", "Serangoon",
          "Toa Payoh", "Ang Mo Kio", "HarbourFront"]   # the 12 stores' neighbourhoods; customers live near one
FIRST = ["Wei Ling", "Jun Hao", "Siti", "Arjun", "Mei Xin", "Hafiz", "Priya", "Ryan", "Nur Aisyah", "Kai Wen", "Daniel", "Hui Min",
         "Rajesh", "Farah", "Marcus", "Shu Fen", "Ethan", "Kavitha", "Zhi Hao", "Sarah"]
LAST = ["Tan", "Lim", "Lee", "Ng", "Wong", "Goh", "Chua", "Teo", "Koh", "Rahman", "Ismail", "Kumar", "Pillai", "Nair",
        "Fernandez", "Ong"]
CATS = {"apparel": ["Crew Tee", "Wool Sweater", "Rain Shell", "Chino", "Flannel Shirt", "Fleece Vest",
                    "Down Parka", "Knit Beanie"],
        "home": ["Linen Duvet", "Stoneware Mug Set", "Wool Throw", "Cast Iron Skillet", "Table Lamp",
                 "Bath Towel Set"]}
COLOURS = ["BLK", "NVY", "OLV", "RST", "OAT", "SLT"]
SIZES = ["XS", "S", "M", "L", "XL"]


@dataclass
class Sku:
    sku: str            # OMS format  LM-102938-NVY-M
    ean: str            # POS / inventory format, 13 digits
    style: int
    name: str
    colour: str
    size: str
    price: float


@dataclass
class Line:
    line_no: int
    sku: Sku
    qty: int
    status: str          # delivered | in_transit | picking | awaiting_stock | ready_for_pickup | cancelled
    fulfil_from: str     # DC1 or a store code
    transfer_id: int | None = None
    carrier: str | None = None
    tracking: str | None = None
    status_since: datetime | None = None


@dataclass(eq=False)
class Order:
    order_no: str
    customer: str
    placed_at: datetime
    method: str          # ship | pickup
    pickup_store: str | None
    lines: list[Line] = field(default_factory=list)


def gen(seed: int):
    r = random.Random(seed)
    # Catalogue
    skus: list[Sku] = []
    style = 102900
    for cat, names in CATS.items():
        for name in names:
            for _ in range(6):
                style += r.randint(3, 17)
                cols = r.sample(COLOURS, r.randint(2, 3))
                sizes = SIZES if cat == "apparel" else ["OS"]
                price = round(r.choice([24, 29, 39, 49, 59, 79, 98, 128, 168, 228]) - 0.01, 2)
                for c in cols:
                    for s in sizes:
                        body = f"0{style}{len(skus):05d}"[:12]
                        check = (10 - sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body)) % 10) % 10
                        skus.append(Sku(f"LM-{style}-{c}-{s}", body + str(check), style, name, c, s, price))
    # Stock and transfers
    locs = STORES + [DC]
    stock = {(l, s.ean): (r.choice([0, 0, 1, 2, 3, 4, 6, 9, 14]) if l != DC else r.randint(0, 120)) for l in locs for s in skus}
    transfers = {}
    tid = 55000
    for _ in range(140):
        tid += r.randint(1, 9)
        s = r.choice(skus)
        to = r.choice(STORES)
        frm = DC if r.random() < 0.8 else r.choice([x for x in STORES if x != to])
        status = r.choices(["scheduled", "in_transit", "delayed"], [3, 5, 2])[0]
        eta = TODAY + timedelta(days=r.randint(1, 6) if status != "delayed" else r.randint(4, 12))
        transfers[tid] = dict(transfer_id=tid, from_loc=frm, to_loc=to, ean=s.ean, sku=s, qty=r.randint(4, 30),
                              status=status, eta=eta, shipped_at=None if status == "scheduled" else CLOCK - timedelta(days=r.randint(1, 4)))
    # Customers
    customers = []
    for i in range(N_CUSTOMERS):
        cid = f"{r.getrandbits(32):08X}"
        fn, ln = r.choice(FIRST), r.choice(LAST)
        customers.append(dict(customer_id=f"CUS-{cid}", hex=cid, name=f"{fn} {ln}",
                              email=f"{fn.lower().replace(' ', '')}.{ln.lower()}{r.randint(1, 99)}@example.com",
                              city=r.choice(CITIES), home_store=r.choice(STORES),
                              member=r.random() < 0.82))
    # Loyalty
    members, ledger = {}, []
    mno = 48000
    for c in customers:
        if not c["member"]:
            continue
        mno += r.randint(1, 7)
        members[c["customer_id"]] = dict(member_no=f"LM{mno:08d}", card=int(f"6200{mno:08d}"), customer=c["customer_id"],
                                         joined=TODAY - timedelta(days=r.randint(30, 1800)))
    # Orders
    orders: list[Order] = []
    ono = 1004000
    for c in customers:
        for _ in range(r.choice([0, 1, 1, 2, 2, 3, 4, 5])):
            ono += r.randint(1, 4)
            placed = CLOCK - timedelta(days=r.random() ** 2 * 90, minutes=r.randint(0, 600))
            pickup = r.random() < 0.3
            o = Order(f"W{ono}", c["customer_id"], placed, "pickup" if pickup else "ship",
                      (c["home_store"] if r.random() < 0.8 else r.choice(STORES)) if pickup else None)
            age = (CLOCK - placed).days
            for ln in range(1, r.choice([1, 1, 2, 2, 3, 4]) + 1):
                s = r.choice(skus)
                if age > 12:
                    st = r.choices(["delivered", "cancelled"], [19, 1])[0]
                elif age > 4:
                    st = r.choices(["delivered", "in_transit", "awaiting_stock", "cancelled", "ready_for_pickup"], [10, 4, 3, 1, 2])[0]
                else:
                    st = r.choices(["picking", "in_transit", "awaiting_stock", "ready_for_pickup", "delivered"], [5, 4, 4, 2, 1])[0]
                if st == "ready_for_pickup" and not pickup:
                    st = "in_transit"
                if st == "in_transit" and pickup:
                    st = "ready_for_pickup"
                frm = o.pickup_store if pickup else DC
                line = Line(ln, s, r.choice([1, 1, 1, 2]), st, frm)
                line.status_since = min(CLOCK, placed + timedelta(days=r.uniform(0.2, max(0.3, age * 0.8))))
                if st == "awaiting_stock":
                    cands = [t for t in transfers.values() if t["sku"] is s or (pickup and t["to_loc"] == o.pickup_store)]
                    t = r.choice(cands) if cands and r.random() < 0.5 else r.choice(list(transfers.values()))
                    line.sku, line.transfer_id = t["sku"], t["transfer_id"]
                    if pickup:
                        o.pickup_store = t["to_loc"]
                    line.fulfil_from = t["to_loc"] if pickup else DC
                if st == "in_transit":
                    line.carrier = r.choice(["Ninja Van", "SingPost", "J&T Express"])
                    line.tracking = f"SG{r.getrandbits(40):010X}"
                o.lines.append(line)
            if pickup:
                for line in o.lines:
                    line.fulfil_from = o.pickup_store
            orders.append(o)
    # Store receipts (loyalty-identified ones link to a customer, the rest are anonymous)
    receipts = []
    seq = defaultdict(int)
    for c in customers:
        m = members.get(c["customer_id"])
        for _ in range(r.choice([0, 1, 2, 3, 4, 6])):
            when = CLOCK - timedelta(days=r.random() * 90, hours=r.randint(0, 6))
            store = c["home_store"] if r.random() < 0.7 else r.choice(STORES)
            seq[(store, when.date())] += 1
            rid = f"{store[1:]}-{when:%Y%m%d}-{seq[(store, when.date())]:04d}"
            lines = [(r.choice(skus), r.choice([1, 1, 2])) for _ in range(r.choice([1, 2, 3]))]
            receipts.append(dict(receipt_id=rid, store=store, at=when, card=m["card"] if m and r.random() < 0.9 else None,
                                 customer=c["customer_id"] if m else None, lines=lines))
    # Points ledger
    by_cust_receipts = defaultdict(list)
    for rc in receipts:
        if rc["card"]:
            by_cust_receipts[rc["customer"]].append(rc)
    for cid, m in members.items():
        bal = r.randint(0, 400)
        ledger.append(dict(member_no=m["member_no"], at=datetime.combine(m["joined"], datetime.min.time()), kind="opening", points=bal, ref=None, expires=None))
        for o in [o for o in orders if o.customer == cid]:
            pts = int(sum(l.sku.price * l.qty for l in o.lines if l.status != "cancelled"))
            ledger.append(dict(member_no=m["member_no"], at=o.placed_at, kind="earn", points=pts, ref=o.order_no, expires=(o.placed_at + timedelta(days=365)).date()))
            bal += pts
        for rc in by_cust_receipts[cid]:
            pts = int(sum(s.price * q for s, q in rc["lines"]))
            ledger.append(dict(member_no=m["member_no"], at=rc["at"], kind="earn", points=pts, ref=rc["receipt_id"], expires=(rc["at"] + timedelta(days=365)).date()))
            bal += pts
        if bal > 500 and r.random() < 0.3:
            red = r.choice([250, 500])
            ledger.append(dict(member_no=m["member_no"], at=CLOCK - timedelta(days=r.randint(1, 60)), kind="redeem", points=-red, ref=None, expires=None))
            bal -= red
        if r.random() < 0.12:
            ledger.append(dict(member_no=m["member_no"], at=CLOCK - timedelta(days=200), kind="bonus", points=r.choice([100, 200, 300]), ref="FALL-BONUS",
                               expires=TODAY + timedelta(days=r.choice([3, 3, 10, 34]))))
    # Returns
    returns = []
    rma = 77000
    for o in orders:
        for l in o.lines:
            if l.status == "delivered" and r.random() < 0.09:
                rma += r.randint(1, 5)
                st = r.choices(["label_issued", "in_transit", "received", "refund_pending", "refunded", "rejected"], [2, 3, 2, 3, 8, 1])[0]
                opened = l.status_since + timedelta(days=r.uniform(1, 10))
                if opened > CLOCK:
                    opened = CLOCK - timedelta(hours=r.randint(2, 30))
                recv = opened + timedelta(days=r.uniform(2, 6)) if st in ("received", "refund_pending", "refunded", "rejected") else None
                if recv and recv > CLOCK:
                    recv = CLOCK - timedelta(hours=r.randint(1, 20))
                returns.append(dict(rma=f"RMA-{rma}", origin="web", origin_ref=o.order_no, sku=l.sku, qty=l.qty, opened_at=opened,
                                    received_at=recv, status=st, amount=round(l.sku.price * l.qty, 2), customer=o.customer,
                                    refunded_at=recv + timedelta(days=r.uniform(1, 9)) if st == "refunded" else None))
    for rc in receipts:
        if rc["card"] and r.random() < 0.06:   # a return can only be traced to a customer if the card was scanned
            rma += r.randint(1, 5)
            s, q = rc["lines"][0]
            st = r.choices(["refund_pending", "refunded"], [1, 4])[0]
            recv = min(CLOCK - timedelta(hours=1), rc["at"] + timedelta(days=r.uniform(1, 20)))
            returns.append(dict(rma=f"RMA-{rma}", origin="store", origin_ref=rc["receipt_id"], sku=s, qty=q, opened_at=recv, received_at=recv,
                                status=st, amount=round(s.price * q, 2), customer=rc["customer"],
                                refunded_at=recv + timedelta(days=1) if st == "refunded" else None))
    # Service cases
    cases = []
    cno = 310000
    by_order = {o.order_no: o for o in orders}
    for o in orders:
        sts = {l.status for l in o.lines}
        p = 0.25 if "awaiting_stock" in sts else 0.12 if ("ready_for_pickup" in sts or "in_transit" in sts) else 0.02
        if r.random() < p:
            cno += r.randint(1, 9)
            cat = "where_is_my_order" if "awaiting_stock" in sts or "in_transit" in sts else "pickup" if "ready_for_pickup" in sts else "damaged_item"
            st = r.choices(["open", "pending_customer", "closed"], [5, 2, 3])[0]
            cases.append(dict(case_no=cno, customer=o.customer, ref=o.order_no, category=cat, status=st,
                              priority=r.choice(["normal", "normal", "high"]), opened_at=max(o.placed_at, CLOCK - timedelta(days=r.uniform(0.1, 6)))))
    for rt in returns:
        if rt["status"] in ("refund_pending", "received") and r.random() < 0.35:
            cno += r.randint(1, 9)
            cases.append(dict(case_no=cno, customer=rt["customer"], ref=rt["rma"], category="return_refund",
                              status=r.choice(["open", "open", "pending_customer"]), priority=r.choice(["normal", "high"]),
                              opened_at=max(rt["opened_at"], CLOCK - timedelta(days=r.uniform(0.1, 5)))))
    return dict(skus=skus, stock=stock, transfers=transfers, customers=customers, members=members, ledger=ledger,
                orders=orders, receipts=receipts, returns=returns, cases=cases)


# ---------------------------------------------------------------- split into six source systems

def write_sources(d, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    def db(name):
        p = out / f"{name}.db"
        p.unlink(missing_ok=True)
        return sqlite3.connect(p)
    iso = lambda t: t.isoformat(sep=" ", timespec="minutes") if t else None

    # 1. E-commerce OMS (build: Postgres). Canonical customer and order keys; SKU strings; locations S014/DC1;
    #    transfer number as a bare integer.
    c = db("oms")
    c.executescript("""create table customers(customer_id text primary key, name text, email text, city text, home_store text);
      create table orders(order_no text primary key, customer_id text, placed_at text, fulfilment text, pickup_store text);
      create table order_lines(order_no text, line_no int, sku text, qty int, unit_price real, line_status text,
        fulfil_from text, awaiting_transfer int, carrier text, tracking_no text, status_since text);""")
    c.executemany("insert into customers values(?,?,?,?,?)", [(x["customer_id"], x["name"], x["email"], x["city"], x["home_store"]) for x in d["customers"]])
    for o in d["orders"]:
        c.execute("insert into orders values(?,?,?,?,?)", (o.order_no, o.customer, iso(o.placed_at), o.method, o.pickup_store))
        c.executemany("insert into order_lines values(?,?,?,?,?,?,?,?,?,?,?)",
                      [(o.order_no, l.line_no, l.sku.sku, l.qty, l.sku.price, l.status, l.fulfil_from, l.transfer_id, l.carrier, l.tracking, iso(l.status_since)) for l in o.lines])
    c.commit()

    # 2. Store POS (build: SQLite). No customer key, only the loyalty card barcode (integer); EAN-13 per line;
    #    store as a 3-digit number inside the receipt id and a store_no integer.
    c = db("pos")
    c.executescript("""create table receipts(receipt_id text primary key, store_no int, sold_at text, loyalty_card int, total real);
      create table receipt_lines(receipt_id text, line_no int, ean text, qty int, unit_price real);""")
    for rc in d["receipts"]:
        c.execute("insert into receipts values(?,?,?,?,?)", (rc["receipt_id"], int(rc["store"][1:]), iso(rc["at"]), rc["card"], round(sum(s.price * q for s, q in rc["lines"]), 2)))
        c.executemany("insert into receipt_lines values(?,?,?,?,?)", [(rc["receipt_id"], i + 1, s.ean, q, s.price) for i, (s, q) in enumerate(rc["lines"])])
    c.commit()

    # 3. Inventory / WMS (build: DuckDB). Item master keyed by EAN with style/colour/size; locations as 4-digit
    #    numeric strings ('0014', DC is '9001'); transfers as 'TR-055012'.
    loc = lambda l: "9001" if l == DC else f"{int(l[1:]):04d}"
    c = db("inventory")
    c.executescript("""create table items(ean text primary key, style_no int, description text, colour text, size text, list_price real);
      create table stock(location text, ean text, on_hand int);
      create table transfers(transfer_ref text primary key, from_location text, to_location text, ean text, qty int, status text, shipped_at text, eta text);""")
    c.executemany("insert into items values(?,?,?,?,?,?)", [(s.ean, s.style, s.name, s.colour, s.size, s.price) for s in d["skus"]])
    c.executemany("insert into stock values(?,?,?)", [(loc(l), e, q) for (l, e), q in d["stock"].items()])
    c.executemany("insert into transfers values(?,?,?,?,?,?,?,?)", [(f"TR-{t['transfer_id']:06d}", loc(t["from_loc"]), loc(t["to_loc"]), t["ean"], t["qty"], t["status"], iso(t["shipped_at"]), t["eta"].isoformat()) for t in d["transfers"].values()])
    c.commit()

    # 4. Loyalty (build: SQLite). member_no LM00048213, customer reference as lower-case hex without prefix;
    #    points ledger as its own table.
    tier = tiers(d)
    c = db("loyalty")
    c.executescript("""create table members(member_no text primary key, card_number int, ecom_ref text, tier text, joined text);
      create table points_ledger(member_no text, posted_at text, kind text, points int, source_ref text, expires_on text);""")
    c.executemany("insert into members values(?,?,?,?,?)", [(m["member_no"], m["card"], cid[4:].lower(), tier[cid], m["joined"].isoformat()) for cid, m in d["members"].items()])
    c.executemany("insert into points_ledger values(?,?,?,?,?,?)", [(e["member_no"], iso(e["at"]), e["kind"], e["points"], e["ref"], e["expires"].isoformat() if e["expires"] else None) for e in d["ledger"]])
    c.commit()

    # 5. Returns (build: DuckDB). No customer key at all: only the origin (web order number or store receipt id).
    c = db("returns")
    c.executescript("create table returns(rma_id text primary key, origin text, origin_ref text, ean text, qty int, opened_at text, received_at text, status text, refund_amount real, refunded_at text);")
    c.executemany("insert into returns values(?,?,?,?,?,?,?,?,?,?)", [(x["rma"], x["origin"], x["origin_ref"], x["sku"].ean, x["qty"], iso(x["opened_at"]), iso(x["received_at"]), x["status"], x["amount"], iso(x["refunded_at"])) for x in d["returns"]])
    c.commit()

    # 6. Customer service (build: MongoDB). customer as 'cus_7f3a21c9'; case refers to an order as '#W1004821'
    #    or to a return by its RMA id.
    c = db("service")
    c.executescript("create table cases(case_no int primary key, customer text, subject_ref text, category text, status text, priority text, opened_at text);")
    c.executemany("insert into cases values(?,?,?,?,?,?,?)", [(x["case_no"], "cus_" + x["customer"][4:].lower(), ("#" + x["ref"]) if x["ref"].startswith("W") else x["ref"], x["category"], x["status"], x["priority"], iso(x["opened_at"])) for x in d["cases"]])
    c.commit()


# ---------------------------------------------------------------- tier: derived the way the loyalty system does it

def tiers(d):
    """Tier from points earned in the last 365 days: Gold 1500+, Silver 600+, else Member."""
    earned = defaultdict(int)
    cutoff = CLOCK - timedelta(days=365)
    for e in d["ledger"]:
        if e["kind"] == "earn" and e["at"] >= cutoff:
            earned[e["member_no"]] += e["points"]
    return {cid: ("Gold" if earned[m["member_no"]] >= 1500 else "Silver" if earned[m["member_no"]] >= 600 else "Member") for cid, m in d["members"].items()}


# ---------------------------------------------------------------- draft questions, each checked two ways

OPEN = {"picking", "in_transit", "awaiting_stock", "ready_for_pickup"}
IN_PROGRESS = {"label_issued", "in_transit", "received", "refund_pending"}


def balance(d, cid):
    m = d["members"].get(cid)
    return sum(e["points"] for e in d["ledger"] if m and e["member_no"] == m["member_no"])


def questions(d, out: Path):
    con = sqlite3.connect(":memory:")
    for n in ["oms", "pos", "inventory", "loyalty", "returns", "service"]:
        con.execute(f"attach '{out / (n + '.db')}' as {n}")
    q = lambda sql, *a: con.execute(sql, a).fetchall()
    tier = tiers(d)
    tr = d["transfers"]
    orders_by = defaultdict(list)
    for o in d["orders"]:
        orders_by[o.customer].append(o)
    ret_by = defaultdict(list)
    for x in d["returns"]:
        ret_by[x["customer"]].append(x)
    open_cases = [c for c in d["cases"] if c["status"] != "closed"]
    res = []

    def add(qid, group, systems, text, py, sql, spec):
        assert py == sql, (qid, py, sql)
        res.append(dict(id=qid, group=group, systems=systems, text=text, answer=spec(py), value=py))

    # R1 one system: orders with a line awaiting stock
    py = sum(1 for o in d["orders"] if any(l.status == "awaiting_stock" for l in o.lines))
    sql = q("select count(distinct order_no) from oms.order_lines where line_status='awaiting_stock'")[0][0]
    add("retail-q1", "one_system", ["oms"], "How many web orders have at least one line that is awaiting stock right now?", py, sql, lambda v: ["count", v])

    # R2 one system: delayed transfers into stores and their units
    dl = [t for t in tr.values() if t["status"] == "delayed"]
    py = (len(dl), sum(t["qty"] for t in dl))
    sql = q("select count(*), sum(qty) from inventory.transfers where status='delayed'")[0]
    add("retail-q2", "one_system", ["inventory"], "How many stock transfers are delayed right now, and how many units do they carry in total?", py, tuple(sql),
        lambda v: ["all", [["labeled", [["transfers", ["count", v[0]]]]], ["labeled", [["units", ["count", v[1]]]]]]])

    # R3 one customer: open orders and ETA of awaiting lines (customer with >=2 open orders incl. an awaiting line)
    def r3(cid):
        rows = []
        for o in orders_by[cid]:
            for l in o.lines:
                if l.status == "awaiting_stock":
                    rows.append((o.order_no, l.sku.sku, tr[l.transfer_id]["eta"].isoformat()))
        return sorted(rows)
    cand = [c["customer_id"] for c in d["customers"] if sum(1 for o in orders_by[c["customer_id"]] if any(l.status in OPEN for l in o.lines)) >= 2 and len(r3(c["customer_id"])) >= 2]
    cid = cand[0]
    py = (sorted(o.order_no for o in orders_by[cid] if any(l.status in OPEN for l in o.lines)), r3(cid))
    sql_open = [r[0] for r in q("select distinct o.order_no from oms.orders o join oms.order_lines l using(order_no) where o.customer_id=? and l.line_status in ('picking','in_transit','awaiting_stock','ready_for_pickup') order by 1", cid)]
    sql_eta = [tuple(r) for r in q("""select l.order_no, l.sku, t.eta from oms.orders o join oms.order_lines l using(order_no)
        join inventory.transfers t on t.transfer_ref = printf('TR-%06d', l.awaiting_transfer) where o.customer_id=? and l.line_status='awaiting_stock' order by 1,2""", cid)]
    add("retail-q3", "one_customer", ["oms", "inventory"],
        f"Customer {cid} is asking where their things are. List their web orders that are not yet complete, and for every line that is waiting for stock give the SKU and the date the stock is expected.",
        py, (sql_open, sql_eta), lambda v: ["all", [["ids", v[0]]] + [["labeled", [[s, ["text", e]]]] for _, s, e in v[1]]])

    # R4 one customer: returns in progress (web and store) and pending refund total
    cand = [c for c in ret_by if any(x["origin"] == "store" and x["status"] in IN_PROGRESS for x in ret_by[c]) and any(x["origin"] == "web" and x["status"] in IN_PROGRESS for x in ret_by[c])]
    cand = cand or [c for c in ret_by if sum(x["status"] in IN_PROGRESS for x in ret_by[c]) >= 2]
    cid = sorted(cand)[0]
    pend = [x for x in ret_by[cid] if x["status"] in IN_PROGRESS]
    py = (sorted(x["rma"] for x in pend), round(sum(x["amount"] for x in pend), 2))
    rows = q("""select rma_id, refund_amount from returns.returns r where status in ('label_issued','in_transit','received','refund_pending') and (
          (origin='web' and origin_ref in (select order_no from oms.orders where customer_id=?)) or
          (origin='store' and origin_ref in (select receipt_id from pos.receipts p join loyalty.members m on m.card_number=p.loyalty_card where m.ecom_ref=lower(substr(?,5)))))
        order by 1""", cid, cid)
    add("retail-q4", "one_customer", ["returns", "oms", "pos", "loyalty"],
        f"Customer {cid} wants to know about their refunds. List the ids of their returns that have not been refunded or rejected yet, from web orders and store purchases, and the total amount still to be refunded.",
        py, ([r[0] for r in rows], round(sum(r[1] for r in rows), 2)), lambda v: ["all", [["ids", v[0]], ["money", v[1], 0.5]]])

    # R5 one customer: service desk snapshot
    cand = [c["customer_id"] for c in d["customers"] if c["member"] and sum(any(l.status in OPEN for l in o.lines) for o in orders_by[c["customer_id"]]) >= 1 and any(x["status"] in IN_PROGRESS for x in ret_by[c["customer_id"]])]
    cid = sorted(cand)[1]
    py = (sum(any(l.status in OPEN for l in o.lines) for o in orders_by[cid]), sum(x["status"] in IN_PROGRESS for x in ret_by[cid]), balance(d, cid), tier[cid])
    s_open = q("select count(distinct order_no) from oms.orders join oms.order_lines using(order_no) where customer_id=? and line_status in ('picking','in_transit','awaiting_stock','ready_for_pickup')", cid)[0][0]
    s_ret = q("""select count(*) from returns.returns where status in ('label_issued','in_transit','received','refund_pending') and (
          (origin='web' and origin_ref in (select order_no from oms.orders where customer_id=?)) or
          (origin='store' and origin_ref in (select receipt_id from pos.receipts p join loyalty.members m on m.card_number=p.loyalty_card where m.ecom_ref=lower(substr(?,5)))))""", cid, cid)[0][0]
    s_bal, s_tier = q("select sum(points), m.tier from loyalty.points_ledger l join loyalty.members m using(member_no) where m.ecom_ref=lower(substr(?,5))", cid)[0]
    add("retail-q5", "one_customer", ["oms", "returns", "pos", "loyalty"],
        f"Give the service desk a snapshot of customer {cid}: how many web orders are still open, how many returns are in progress, and their loyalty tier and current points balance.",
        py, (s_open, s_ret, s_bal, s_tier),
        lambda v: ["all", [["labeled", [["open orders", ["count", v[0]]]]], ["labeled", [["returns", ["count", v[1]]]]], ["labeled", [["points", ["count", v[2]]]]], ["text", v[3]]]])

    # R6 one customer: open where-is-my-order case -> tracking numbers and awaiting ETAs for that order
    def r6(o):
        return (sorted(l.tracking for l in o.lines if l.status == "in_transit"), sorted(tr[l.transfer_id]["eta"].isoformat() for l in o.lines if l.status == "awaiting_stock"))
    by_no = {o.order_no: o for o in d["orders"]}
    cs = [c for c in open_cases if c["category"] == "where_is_my_order" and all(r6(by_no[c["ref"]]))]
    case = sorted(cs, key=lambda c: c["case_no"])[0]
    cid = case["customer"]
    py = (case["ref"], *r6(by_no[case["ref"]]))
    ref = q("select subject_ref from service.cases where customer='cus_'||lower(substr(?,5)) and category='where_is_my_order' and status!='closed'", cid)
    assert len(ref) == 1
    ono = ref[0][0].lstrip("#")
    trk = sorted(r[0] for r in q("select tracking_no from oms.order_lines where order_no=? and line_status='in_transit'", ono))
    eta = sorted(r[0] for r in q("select t.eta from oms.order_lines l join inventory.transfers t on t.transfer_ref=printf('TR-%06d', l.awaiting_transfer) where l.order_no=? and l.line_status='awaiting_stock'", ono))
    add("retail-q6", "one_customer", ["service", "oms", "inventory"],
        f"Customer {cid} has an open where-is-my-order case. For the order the case is about, give the tracking numbers of the parts already shipped and the expected date of any part still waiting for stock.",
        py, (ono, trk, eta), lambda v: ["all", [["text", v[0]], ["ids", v[1]]] + [["text", e] for e in v[2]]])

    # R7 many: Gold members with a line awaiting stock
    py = sorted({o.customer for o in d["orders"] if tier.get(o.customer) == "Gold" and any(l.status == "awaiting_stock" for l in o.lines)})
    sql = [r[0] for r in q("""select distinct o.customer_id from oms.orders o join oms.order_lines l using(order_no) join loyalty.members m on m.ecom_ref=lower(substr(o.customer_id,5))
        where l.line_status='awaiting_stock' and m.tier='Gold' order by 1""")]
    add("retail-q7", "many_customers", ["loyalty", "oms"], "How many Gold-tier loyalty members have a web order line waiting for stock right now?", len(py), len(sql), lambda v: ["count", v])

    # R8 many: customers waiting on the delayed transfer with most waiters, and how many are Gold
    waiting = defaultdict(set)
    for o in d["orders"]:
        for l in o.lines:
            if l.status == "awaiting_stock":
                waiting[l.transfer_id].add(o.customer)
    t = max((t for t in dl), key=lambda t: (len(waiting[t["transfer_id"]]), t["transfer_id"]))
    tref = f"TR-{t['transfer_id']:06d}"
    py = (sorted(waiting[t["transfer_id"]]), sum(tier.get(c) == "Gold" for c in waiting[t["transfer_id"]]))
    rows = q("""select distinct o.customer_id, m.tier from oms.order_lines l join oms.orders o using(order_no) left join loyalty.members m on m.ecom_ref=lower(substr(o.customer_id,5))
        where l.line_status='awaiting_stock' and printf('TR-%06d', l.awaiting_transfer)=? order by 1""", tref)
    add("retail-q8", "many_customers", ["inventory", "oms", "loyalty"],
        f"Transfer {tref} is delayed. Which customers have an order line waiting on it, and how many of them are Gold-tier members?",
        py, ([r[0] for r in rows], sum(r[1] == "Gold" for r in rows)), lambda v: ["all", [["ids", v[0]], ["labeled", [["gold", ["count", v[1]]]]]]])

    # R9 many: pickup orders ready > 3 days at the busiest store whose customer has an open case
    cut = CLOCK - timedelta(days=3)
    ready = defaultdict(set)
    for o in d["orders"]:
        if o.method == "pickup" and any(l.status == "ready_for_pickup" and l.status_since <= cut for l in o.lines):
            ready[o.pickup_store].add(o)
    cust_open = {c["customer"] for c in open_cases}
    store = max(STORES, key=lambda s: (sum(o.customer in cust_open for o in ready[s]), s))
    py = sorted(o.order_no for o in ready[store] if o.customer in cust_open)
    sql = [r[0] for r in q("""select distinct o.order_no from oms.orders o join oms.order_lines l using(order_no)
        where o.fulfilment='pickup' and o.pickup_store=? and l.line_status='ready_for_pickup' and l.status_since <= ?
          and 'cus_'||lower(substr(o.customer_id,5)) in (select customer from service.cases where status!='closed') order by 1""", store, cut.isoformat(sep=" ", timespec="minutes"))]
    add("retail-q9", "many_customers", ["oms", "service"],
        f"Store {store} wants to call customers whose pickup orders have been ready for more than 3 days and who also have an open service case. List those order numbers.", py, sql, lambda v: ["ids", v])

    # R10 many: refunds pending > 5 days after receipt: customers affected and how many are Gold
    cut5 = CLOCK - timedelta(days=5)
    late = [x for x in d["returns"] if x["status"] == "refund_pending" and x["received_at"] <= cut5]
    custs = {x["customer"] for x in late}
    py = (len(custs), sum(tier.get(c) == "Gold" for c in custs), round(sum(x["amount"] for x in late), 2))
    rows = q("""with late as (select * from returns.returns where status='refund_pending' and received_at <= ?),
        owner as (select l.refund_amount amt, lower(substr(o.customer_id,5)) ref from late l join oms.orders o on l.origin='web' and o.order_no=l.origin_ref
                  union all select l.refund_amount, m.ecom_ref from late l join pos.receipts p on l.origin='store' and p.receipt_id=l.origin_ref join loyalty.members m on m.card_number=p.loyalty_card)
        select count(distinct ref), count(distinct case when m.tier='Gold' then ref end), round(sum(amt),2) from owner left join loyalty.members m on m.ecom_ref=owner.ref""", cut5.isoformat(sep=" ", timespec="minutes"))[0]
    add("retail-q10", "many_customers", ["returns", "oms", "pos", "loyalty"],
        "Refunds still pending more than 5 days after we received the return: how many customers are affected, how many of them are Gold-tier, and what is the total amount owed?",
        py, tuple(rows), lambda v: ["all", [["labeled", [["customers", ["count", v[0]]]]], ["labeled", [["gold", ["count", v[1]]]]], ["money", v[2], 0.5]]])

    # R11 many: bonus points expiring in the next 3 days for members with an order still on its way
    exp = defaultdict(int)
    for e in d["ledger"]:
        if e["kind"] == "bonus" and e["expires"] and TODAY <= e["expires"] <= TODAY + timedelta(days=3):
            exp[e["member_no"]] += e["points"]
    mem2c = {m["member_no"]: cid for cid, m in d["members"].items()}
    hit = {m: p for m, p in exp.items() if any(l.status in ("in_transit", "awaiting_stock") for o in orders_by[mem2c[m]] for l in o.lines)}
    py = (len(hit), sum(hit.values()))
    sql = q("""select count(*), sum(p) from (select l.member_no, sum(points) p from loyalty.points_ledger l join loyalty.members m using(member_no)
        where kind='bonus' and expires_on between ? and ?
          and 'CUS-'||upper(m.ecom_ref) in (select customer_id from oms.orders join oms.order_lines using(order_no) where line_status in ('in_transit','awaiting_stock'))
        group by 1)""", TODAY.isoformat(), (TODAY + timedelta(days=3)).isoformat())[0]
    add("retail-q11", "many_customers", ["loyalty", "oms"],
        "Customer care wants to extend bonus points that expire in the next 3 days (by {today} plus 3) for members who still have a web order on its way or waiting for stock. How many members is that, and how many points in total?",
        py, tuple(sql), lambda v: ["all", [["labeled", [["members", ["count", v[0]]]]], ["labeled", [["points", ["count", v[1]]]]]]])

    # R12 many: lines being picked at a store that has none of that item on hand
    short = defaultdict(set)
    for o in d["orders"]:
        for l in o.lines:
            if l.status == "picking" and l.fulfil_from != DC and d["stock"][(l.fulfil_from, l.sku.ean)] == 0:
                short[l.fulfil_from].add(o.order_no)
    store = max(STORES, key=lambda s: (len(short[s]), s))
    py = sorted(short[store])
    sql = [r[0] for r in q("""select distinct l.order_no from oms.order_lines l join inventory.items i
          on l.sku = printf('LM-%d-%s-%s', i.style_no, i.colour, i.size)
        join inventory.stock s on s.ean=i.ean and s.location=printf('%04d', cast(substr(l.fulfil_from,2) as int))
        where l.line_status='picking' and l.fulfil_from=? and s.on_hand=0 order by 1""", store)]
    add("retail-q12", "many_customers", ["oms", "inventory"],
        f"Which web orders have a line being picked at store {store} that the store has none of on hand right now? List the order numbers so they can be reallocated.", py, sql, lambda v: ["ids", v])
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/retail-proto")
    ap.add_argument("--seed", type=int, default=20261127)
    a = ap.parse_args()
    d = gen(a.seed)
    out = Path(a.out)
    write_sources(d, out)
    print(json.dumps({k: len(v) for k, v in d.items()}))
    res = questions(d, out)
    for x in res:
        v = x["value"]
        s = json.dumps(v, default=str)
        print(f"{x['id']:11} {x['group']:15} {len(x['systems'])}  {s[:220]}")
    (out / "questions.json").write_text(json.dumps({"domain": "retail", "questions": [{k: x[k] for k in ("id", "group", "systems", "text", "answer")} for x in res]}, indent=1, default=str))
