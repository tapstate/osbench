"""Writes data/retail/questions.json and data/retail/live.json from the retail model.

  python scripts/build_retail_questions.py [--date 2026-12-01]

The questions name customers, a transfer and stores picked from the model (osbench.domains.retail
.subjects); the fixed answers are the model's as of 00:00 on --date (the published baseline), and
each question's live SQL computes the same answer from retailsrc at any moment. tests/test_retail.py
checks that the SQL and the Python answers agree.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osbench.domains import retail as r   # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "data" / "retail"
OPEN = "('picking', 'in_transit', 'awaiting_stock', 'ready_for_pickup')"
IN_PROGRESS = "('label_issued', 'in_transit', 'received', 'refund_pending')"


def lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def customer_returns(cid: str, select: str, status: str = IN_PROGRESS) -> str:
    """Returns of one customer: web ones through the OMS order, store ones through the receipt's card."""
    return (f"SELECT {select} FROM returns.returns WHERE status IN {status} AND ("
            f"(origin = 'web' AND origin_ref IN (SELECT order_no FROM oms.orders WHERE customer_id = {lit(cid)})) OR "
            f"(origin = 'store' AND origin_ref IN (SELECT p.receipt_id FROM pos.receipts p JOIN loyalty.members m "
            f"ON m.card_number = p.loyalty_card WHERE m.ecom_ref = {lit(r.loyalty_ref(cid))})))")


def eta_sql(order_no: str, sku: str) -> str:
    return ("SELECT t.eta FROM oms.order_lines l JOIN inventory.transfers t ON t.transfer_ref = 'TR-' || "
            f"lpad(l.awaiting_transfer::text, 6, '0') WHERE l.order_no = {lit(order_no)} AND l.sku = {lit(sku)} "
            "AND l.line_status = 'awaiting_stock'")


def build(day: date, write: bool = True):
    m = r.model(day)
    s = r.subjects(m)
    a = r.answers(m, s)
    q = []

    def add(qid, group, systems, text, title, why, answer, live):
        q.append({"id": qid, "group": group, "systems": systems, "text": text, "title": title, "answer": answer,
                  "why": why, "live": live})

    one_sys = "Everything is in one system, so neither agent has keys to match. Expect a tie."
    one_cust = "The systems write the customer, product and location keys differently, so the direct agent must map them, but only for one customer."
    many = "The direct agent must pull rows for many customers from several systems and join them itself."

    v = a["retail-q1"]
    add("retail-q1", "one_system", ["oms"],
        "How many web orders have at least one line that is awaiting stock right now?",
        "How many web orders are waiting for stock right now?", one_sys, ["count", v],
        {"answer": ["count", "$n"], "sql": {"n": "SELECT count(DISTINCT order_no) FROM oms.order_lines WHERE line_status = 'awaiting_stock'"}})

    v = a["retail-q2"]
    add("retail-q2", "one_system", ["inventory"],
        "How many stock transfers are delayed right now, and how many units do they carry in total? "
        "Reply in the form 'transfers: N; units: N'.",
        "How many stock transfers are delayed, and how many units do they carry?", one_sys,
        ["all", [["labeled", [["transfers", ["count", v[0]]]]], ["labeled", [["units", ["count", v[1]]]]]]],
        {"answer": ["all", [["labeled", [["transfers", ["count", "$t"]]]], ["labeled", [["units", ["count", "$u"]]]]]],
         "sql": {"t": "SELECT count(*) FROM inventory.transfers WHERE status = 'delayed'",
                 "u": "SELECT coalesce(sum(qty), 0)::bigint FROM inventory.transfers WHERE status = 'delayed'"}})

    cid = s["q3"]
    opn, lines = a["retail-q3"]
    sql = {"open": f"SELECT coalesce(array_agg(DISTINCT o.order_no ORDER BY o.order_no), '{{}}') FROM oms.orders o JOIN oms.order_lines l "
                   f"USING (order_no) WHERE o.customer_id = {lit(cid)} AND l.line_status IN {OPEN}"}
    spec, live_spec = [["ids", opn]], [["ids", "$open"]]
    for i, (ono, sku, eta) in enumerate(lines):
        sql[f"e{i}"] = eta_sql(ono, sku)
        spec.append(["labeled", [[sku, ["text", eta]]]])
        live_spec.append(["labeled", [[sku, ["text", f"$e{i}"]]]])
    add("retail-q3", "one_customer", ["oms", "inventory"],
        f"Customer {cid} is asking where their things are. List their web orders that are not yet complete, and for "
        "every line that is waiting for stock give the SKU and the date the stock is expected (YYYY-MM-DD).",
        "Where are this customer's orders, and when is the missing stock due?", one_cust,
        ["all", spec], {"answer": ["all", live_spec], "sql": sql})

    cid = s["q4"]
    ids, amt = a["retail-q4"]
    add("retail-q4", "one_customer", ["returns", "oms", "pos", "loyalty"],
        f"Customer {cid} wants to know about their refunds. List the ids of their returns that have not been refunded "
        "or rejected yet, from web orders and store purchases, and the total amount still to be refunded in SGD.",
        "Which of this customer's returns are still open, and how much are they owed?", one_cust,
        ["all", [["ids", ids], ["money", amt, 0.5]]],
        {"answer": ["all", [["ids", "$ids"], ["money", "$amt", 0.5]]],
         "sql": {"ids": customer_returns(cid, "coalesce(array_agg(rma_id ORDER BY rma_id), '{}')"),
                 "amt": customer_returns(cid, "coalesce(sum(refund_amount), 0)")}})

    cid = s["q5"]
    o, rt, pts, tier = a["retail-q5"]
    ref = lit(r.loyalty_ref(cid))
    add("retail-q5", "one_customer", ["oms", "returns", "pos", "loyalty"],
        f"Give the service desk a snapshot of customer {cid}: how many web orders are still open, how many returns are "
        "in progress, their loyalty tier and their current points balance. Reply in the form "
        "'open orders: N; returns in progress: N; tier: T; points: N'.",
        "A service-desk snapshot of one customer: open orders, returns, tier and points", one_cust,
        ["all", [["labeled", [["open orders", ["count", o]]]], ["labeled", [["returns in progress", ["count", rt]]]],
                 ["labeled", [["tier", ["text", tier]]]], ["labeled", [["points", ["count", pts]]]]]],
        {"answer": ["all", [["labeled", [["open orders", ["count", "$o"]]]], ["labeled", [["returns in progress", ["count", "$r"]]]],
                            ["labeled", [["tier", ["text", "$t"]]]], ["labeled", [["points", ["count", "$p"]]]]]],
         "sql": {"o": f"SELECT count(DISTINCT o.order_no) FROM oms.orders o JOIN oms.order_lines l USING (order_no) "
                      f"WHERE o.customer_id = {lit(cid)} AND l.line_status IN {OPEN}",
                 "r": customer_returns(cid, "count(*)"),
                 "t": f"SELECT tier FROM loyalty.members WHERE ecom_ref = {ref}",
                 "p": f"SELECT coalesce(sum(l.points), 0)::bigint FROM loyalty.points_ledger l JOIN loyalty.members m USING (member_no) "
                      f"WHERE m.ecom_ref = {ref}"}})

    cid = s["q6"]
    ono, trk, etas = a["retail-q6"]
    m6 = {o_.order_no: o_ for o_ in m["orders"]}[ono]
    waiting = sorted((l.sku.sku, m["transfers"][l.transfer_id]["eta"].isoformat()) for l in m6.lines if l.status == "awaiting_stock")
    assert sorted(e for _, e in waiting) == etas
    sql = {"order": f"SELECT substr(subject_ref, 2) FROM service.cases WHERE customer = {lit(r.service_ref(cid))} "
                    "AND category = 'where_is_my_order' AND status <> 'closed'",
           "trk": f"SELECT coalesce(array_agg(tracking_no ORDER BY tracking_no), '{{}}') FROM oms.order_lines "
                  f"WHERE order_no = {lit(ono)} AND line_status = 'in_transit'"}
    spec, live_spec = [["text", ono], ["ids", trk]], [["text", "$order"], ["ids", "$trk"]]
    for i, (sku, eta) in enumerate(waiting):
        sql[f"e{i}"] = eta_sql(ono, sku)
        spec.append(["text", eta])
        live_spec.append(["text", f"$e{i}"])
    add("retail-q6", "one_customer", ["service", "oms", "inventory"],
        f"Customer {cid} has an open where-is-my-order case. For the order the case is about, give the order number, "
        "the tracking numbers of the parts already shipped, and the expected date (YYYY-MM-DD) of any part still "
        "waiting for stock.",
        "This customer's where-is-my-order case: what has shipped, and when is the rest due?", one_cust,
        ["all", spec], {"answer": ["all", live_spec], "sql": sql})

    gold_join = "JOIN loyalty.members m ON m.ecom_ref = lower(substr(o.customer_id, 5))"
    add("retail-q7", "many_customers", ["loyalty", "oms"],
        "How many Gold-tier loyalty members have a web order line waiting for stock right now?",
        "How many Gold members are waiting for stock on a web order?", many, ["count", a["retail-q7"]],
        {"answer": ["count", "$n"],
         "sql": {"n": f"SELECT count(DISTINCT o.customer_id) FROM oms.orders o JOIN oms.order_lines l USING (order_no) {gold_join} "
                      "WHERE l.line_status = 'awaiting_stock' AND m.tier = 'Gold'"}})

    tref = s["q8"]
    ids, gold = a["retail-q8"]
    base8 = (f"FROM oms.orders o JOIN oms.order_lines l USING (order_no) LEFT {gold_join} "
             f"WHERE l.line_status = 'awaiting_stock' AND l.awaiting_transfer = {int(tref[3:])}")
    add("retail-q8", "many_customers", ["inventory", "oms", "loyalty"],
        f"Transfer {tref} is delayed. Which customers have an order line waiting on it, and how many of them are "
        "Gold-tier members? List the customer ids, then 'gold: N'.",
        "Which customers wait on a delayed transfer, and how many are Gold?", many,
        ["all", [["ids", ids], ["labeled", [["gold", ["count", gold]]]]]],
        {"answer": ["all", [["ids", "$ids"], ["labeled", [["gold", ["count", "$g"]]]]]],
         "sql": {"ids": f"SELECT coalesce(array_agg(DISTINCT o.customer_id ORDER BY o.customer_id), '{{}}') {base8}",
                 "g": f"SELECT count(DISTINCT o.customer_id) FILTER (WHERE m.tier = 'Gold') {base8}"}})

    st = s["q9"]
    add("retail-q9", "many_customers", ["oms", "service"],
        f"Current time: {{now}}. Store {st} ({r.LOCATION_NAMES[st]}) wants to call customers whose pickup orders have been "
        "ready for collection for more than 3 days and who also have an open service case. List those order numbers.",
        f"Which pickup orders at {r.LOCATION_NAMES[st]} have waited over 3 days, for customers with an open case?", many,
        ["ids", a["retail-q9"]],
        {"answer": ["ids", "$ids"],
         "sql": {"ids": "SELECT coalesce(array_agg(DISTINCT o.order_no ORDER BY o.order_no), '{}') FROM oms.orders o "
                        "JOIN oms.order_lines l USING (order_no) WHERE o.fulfilment = 'pickup' "
                        f"AND o.pickup_store = {lit(st)} AND l.line_status = 'ready_for_pickup' "
                        "AND l.status_since <= to_char(%(now)s::timestamp - interval '3 days', 'YYYY-MM-DD HH24:MI') "
                        "AND 'cus_' || lower(substr(o.customer_id, 5)) IN (SELECT customer FROM service.cases WHERE status <> 'closed')"}})

    c, g, amt = a["retail-q10"]
    late = ("WITH late AS (SELECT * FROM returns.returns WHERE status = 'refund_pending' AND received_at <= "
            "to_char(%(now)s::timestamp - interval '5 days', 'YYYY-MM-DD HH24:MI')), "
            "owner AS (SELECT l.refund_amount AS amt, lower(substr(o.customer_id, 5)) AS ref FROM late l JOIN oms.orders o "
            "ON l.origin = 'web' AND o.order_no = l.origin_ref "
            "UNION ALL SELECT l.refund_amount, m.ecom_ref FROM late l JOIN pos.receipts p ON l.origin = 'store' "
            "AND p.receipt_id = l.origin_ref JOIN loyalty.members m ON m.card_number = p.loyalty_card) ")
    add("retail-q10", "many_customers", ["returns", "oms", "pos", "loyalty"],
        "Current time: {now}. Refunds still pending more than 5 days after we received the return: how many customers "
        "are affected, how many of them are Gold-tier, and what is the total amount owed in SGD? Reply in the form "
        "'customers: N; gold: N; owed: S$X'.",
        "Refunds overdue by more than 5 days: how many customers, how many Gold, and how much?", many,
        ["all", [["labeled", [["customers", ["count", c]]]], ["labeled", [["gold", ["count", g]]]], ["money", amt, 0.5]]],
        {"answer": ["all", [["labeled", [["customers", ["count", "$c"]]]], ["labeled", [["gold", ["count", "$g"]]]],
                            ["money", "$amt", 0.5]]],
         "sql": {"c": late + "SELECT count(DISTINCT ref) FROM owner",
                 "g": late + "SELECT count(DISTINCT owner.ref) FROM owner JOIN loyalty.members m ON m.ecom_ref = owner.ref WHERE m.tier = 'Gold'",
                 "amt": late + "SELECT coalesce(sum(amt), 0) FROM owner"}})

    n, p = a["retail-q11"]
    q11 = ("SELECT {sel} FROM (SELECT l.member_no, sum(l.points) AS p FROM loyalty.points_ledger l JOIN loyalty.members m "
           "USING (member_no) WHERE l.kind = 'bonus' AND l.expires_on BETWEEN %(today)s AND (%(today)s::date + 3)::text "
           "AND 'CUS-' || upper(m.ecom_ref) IN (SELECT o.customer_id FROM oms.orders o JOIN oms.order_lines ol USING (order_no) "
           "WHERE ol.line_status IN ('in_transit', 'awaiting_stock')) GROUP BY l.member_no) x")
    add("retail-q11", "many_customers", ["loyalty", "oms"],
        "Current time: {now}. Customer care wants to extend bonus points that expire within the next 3 days (today "
        "included) for members who still have a web order on its way or waiting for stock. How many members is that, "
        "and how many bonus points in total? Reply in the form 'members: N; points: N'.",
        "Members whose bonus points expire this week while an order is still on its way", many,
        ["all", [["labeled", [["members", ["count", n]]]], ["labeled", [["points", ["count", p]]]]]],
        {"answer": ["all", [["labeled", [["members", ["count", "$n"]]]], ["labeled", [["points", ["count", "$p"]]]]]],
         "sql": {"n": q11.format(sel="count(*)"), "p": q11.format(sel="coalesce(sum(p), 0)::bigint")}})

    st = s["q12"]
    add("retail-q12", "many_customers", ["oms", "inventory"],
        f"Which web orders have a line being picked at store {st} ({r.LOCATION_NAMES[st]}) when the store has none of that "
        "item on hand right now? List the order numbers so they can be reallocated.",
        f"Which orders being picked at {r.LOCATION_NAMES[st]} can't be filled from the shelf?", many,
        ["ids", a["retail-q12"]],
        {"answer": ["ids", "$ids"],
         "sql": {"ids": "SELECT coalesce(array_agg(DISTINCT l.order_no ORDER BY l.order_no), '{}') FROM oms.order_lines l "
                        "JOIN inventory.items i ON l.sku = 'LM-' || i.style_no || '-' || i.colour || '-' || i.size "
                        "JOIN inventory.stock s ON s.ean = i.ean AND s.location = lpad(substr(l.fulfil_from, 2), 4, '0') "
                        f"WHERE l.line_status = 'picking' AND l.fulfil_from = {lit(st)} AND s.on_hand = 0"}})

    protected = sorted({s["q3"], s["q4"], s["q5"], s["q6"]})
    live = {"_comment": [
        "Live expected answers (osbench/live.py) for the retail questions, against retailsrc. Generated by ",
        "scripts/build_retail_questions.py with the fixed answers in questions.json (00:00 on the published date); ",
        "tests/test_retail.py checks that the two agree on a retailsrc built from the same model.",
        "protected_customers and protected_transfers: what the single-customer questions and question 8 are about; ",
        "the change generator never touches them."],
        "published_date": day.isoformat(), "subjects": s,
        "protected_customers": protected, "protected_transfers": [s["q8"]],
        "answers": {x["id"]: x.pop("live") for x in q}}
    questions = {"domain": "retail", "source": f"osbench.domains.retail model, seed {r.SEED}, baseline {day.isoformat()} 00:00 SGT",
                 "questions": q}
    if not write:
        return questions, live
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "questions.json").write_text(json.dumps(questions, indent=1) + "\n")
    (OUT / "live.json").write_text(json.dumps(live, indent=1) + "\n")
    return questions, live


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="2026-12-01")
    qs, lv = build(date.fromisoformat(ap.parse_args().date))
    for x in qs["questions"]:
        print(x["id"], json.dumps(x["answer"])[:160])
