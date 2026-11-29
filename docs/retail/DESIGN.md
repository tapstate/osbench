# Retail dataset: design for review

Status: proposed, 2026-11-29; revised the same day for the Singapore edition and the `retailsrc` layout now on main. Nothing is built yet beyond a prototype generator that checks the draft answers ([`prototype_generator.py`](prototype_generator.py)).

## Summary

The second industry is an omnichannel retailer in Singapore: a fictional home and apparel chain, "Larkmoor", with 12 stores across the island (Orchard, Tampines, Jurong East and others), a distribution centre and a web shop, on a busy sale day. Amounts are in SGD. Its data sits in six source systems, each writing customer, product and location keys its own way, the same shape as the bank dataset. The data is fully synthetic, made by a seeded generator in this repo under Apache 2.0, and the page labels it "synthetic data". The prototype's baseline is 2026-11-27 14:00 SGT; the build regenerates the baseline for each business date, so the site's clock is the domain clock.

The questions are the ones a customer service desk or a store team asks during a busy trading day: where is this customer's order, what refunds are they still owed, which customers wait on a delayed transfer. Every answer depends on state that moves through the day (line statuses, stock, transfers, refunds, open cases, points), so none of them can be served by a warehouse refreshed overnight.

## Why synthetic data

| Candidate | License | Why not |
| --- | --- | --- |
| Olist Brazilian e-commerce | CC BY-NC-SA 4.0 | Non-commercial, so it cannot sit on a tapstate.com site |
| UCI Online Retail II | CC BY 4.0 | One system of invoice lines; no stock, returns, loyalty or cases to split |
| Instacart orders | Kaggle terms | Not cleared for redistribution |

A generator also gives what the demo needs anyway: realistic cross-system links, a change stream for the live page, and a seeded replay.

## Source systems

In the demo all six live in `retailsrc`, one Postgres database with one schema and one read-only role per system, the layout bank now uses (`banksrc`, `deploy/banksrc-roles.sql`). The engine column is what a real retailer would typically run each on, and each schema keeps that system's own table shapes and key formats.

| System (schema) | Typical engine | Tables | Keys, as that system writes them |
| --- | --- | --- | --- |
| **E-commerce order management** (`oms`) | Postgres | `customers`, `orders`, `order_lines` (status, fulfilling location, carrier and tracking, awaited transfer) | `customer_id` = `CUS-7F3A21C9` (canonical); `order_no` = `W1004821`; `sku` = `LM-103084-NVY-S`; locations `S014`, `DC1`; awaited transfer as a bare integer `55026` |
| **Store point of sale** (`pos`) | SQLite | `receipts`, `receipt_lines` | No customer key, only the loyalty card barcode scanned at the till, an integer `620000048213`; products by EAN-13; store as integer `14`; receipt id `014-20261127-0042` |
| **Inventory and warehouse** (`inventory`) | DuckDB | `items` (EAN, style, colour, size), `stock` (location × EAN), `transfers` | Products by EAN only (the SKU string is derivable from style, colour and size); locations as `0014`, DC as `9001`; transfers `TR-055026` |
| **Loyalty** (`loyalty`) | SQLite | `members` (tier, card number), `points_ledger` | `member_no` = `LM00048213`; customer as lower-case hex `7f3a21c9`; card number shared with POS |
| **Returns** (`returns`) | DuckDB | `returns` | No customer key at all: only the origin, a web order number or a store receipt id; products by EAN |
| **Customer service** (`service`) | MongoDB | `cases` | Customer as `cus_7f3a21c9`; subject as `#W1004821` for an order or `RMA-77390` for a return |

How a row reaches its customer:

```
Service.customer ──┐                                  ┌─ Returns (origin web)
Loyalty.ecom_ref ──┼── OMS.customer_id ── OMS.order_no ┤
                   │                                  └─ OMS.order_lines ── WMS.transfers (awaited), WMS.stock (via SKU → EAN)
Loyalty.card_number ── POS.loyalty_card ── POS.receipt_id ── Returns (origin store)
```

Store purchases and their returns reach a customer only through the loyalty card, and only when it was scanned (about 10% of member receipts are anonymous, as in real stores). Returns never carry a customer key. Products are SKU strings in the OMS and EAN codes everywhere else. Every key transform is deterministic and reversible, and none needs fuzzy matching: names repeat on purpose, as in the bank set.

Prototype volumes (seed 20261127): 1,500 customers, 1,238 loyalty members, 3,372 web orders, 3,991 store receipts, 7,438 ledger entries, 657 returns, 240 service cases, 678 SKUs, 8,814 stock rows, 140 transfers. That is a little larger than bank (944 customers), and the build can tune it.

## Data generator

One seeded Python generator builds a canonical model first, then writes each source with its own key formats. The same code drives the live change stream.

- **Baseline.** 90 days of history up to the domain clock. Old orders are delivered or cancelled; recent ones are being picked, in transit, ready for pickup or waiting for stock on a named transfer. Returns follow delivered lines through label issued, in transit, received, refund pending and refunded. Cases are more likely on late orders and slow refunds. Tiers come from points earned in the last 365 days (Gold 1,500+, Silver 600+).
- **Rules keep sources consistent.** A line waiting for stock always names a transfer to its store (pickup) or the DC; a pickup order's lines fulfil from its pickup store; a store return exists only for a receipt with a scanned card; points earned match the spend on the order or receipt.
- **Live events** (sale-day rates, proposed): store sales with stock decrements about 1 per second; new web orders about 1 per 10 seconds; line status changes (picked, shipped, delivered, ready for pickup) about 1 per 5 seconds; transfers changing status, including delays, a few per hour; returns advancing and refunds paid about 1 per minute; cases opened and closed about 1 per minute; points posted with every sale.
- **Nightly reset** regenerates the baseline for the new business date (same seed, dates shifted), so "today" stays the site's date. The hospitality dataset needs the same reset, and it will be one shared script.

The prototype writes the six schemas as six SQLite files to keep it short; the build writes them as schemas of `retailsrc`, and its checking SQL becomes the questions' `live.json`.

## Draft questions

Answers below are from the prototype at its seed, and each one is computed twice: once from the canonical model in Python, and once with SQL over the six split sources only, joining keys the way the direct agent has to. The prototype stops if the two disagree. That SQL becomes each question's `live.json` entry, so the live checker on main computes the expected answer at run time with no new code. Answers use the checker's existing kinds (`count`, `money`, `ids`, `labeled`, `text`, `all`). The customers named in single-customer questions go on `live.json`'s `protected_customers` list, as for bank.

| # | Group | Question | Systems | Answer at seed |
| --- | --- | --- | --- | --- |
| 1 | One system | How many web orders have at least one line that is awaiting stock right now? | OMS | 441 |
| 2 | One system | How many stock transfers are delayed right now, and how many units do they carry in total? | WMS | 27 transfers, 527 units |
| 3 | One customer | Customer CUS-0FCF929F is asking where their things are. List their web orders that are not yet complete, and for every line waiting for stock give the SKU and the date the stock is expected. | OMS, WMS | W1004008, W1004014; LM-103084-NVY-S due 2026-11-30, LM-103445-NVY-OS due 2026-11-29 |
| 4 | One customer | Customer CUS-1A103504 wants to know about their refunds. List their returns not yet refunded or rejected, from web orders and store purchases, and the total still to be refunded. | Returns, OMS, POS, Loyalty | RMA-77390, RMA-78559; S$77.98 |
| 5 | One customer | Give the service desk a snapshot of customer CUS-046C107B: how many web orders are still open, how many returns are in progress, and their loyalty tier and points balance. | OMS, Returns, POS, Loyalty | 2 open orders, 1 return, Silver, 1,235 points |
| 6 | One customer | Customer CUS-5E43FE1E has an open where-is-my-order case. For the order it is about, give the tracking numbers of the parts already shipped and the expected date of any part still waiting for stock. | Service, OMS, WMS | W1004166: tracking SG2D80B78B91; rest due 2026-11-30 |
| 7 | Many customers | How many Gold-tier loyalty members have a web order line waiting for stock right now? | Loyalty, OMS | 117 |
| 8 | Many customers | Transfer TR-055026 is delayed. Which customers have an order line waiting on it, and how many of them are Gold-tier? | WMS, OMS, Loyalty | 9 customers (listed), 2 Gold |
| 9 | Many customers | Store S004 wants to call customers whose pickup orders have been ready for more than 3 days and who also have an open service case. List those order numbers. | OMS, Service | W1004374, W1006386, W1009479 |
| 10 | Many customers | Refunds still pending more than 5 days after we received the return: how many customers are affected, how many are Gold-tier, and what is the total owed? | Returns, OMS, POS, Loyalty | 75 customers, 32 Gold, S$9,000.99 |
| 11 | Many customers | Customer care wants to extend bonus points expiring in the next 3 days for members who still have a web order on its way or waiting for stock. How many members, and how many points in total? | Loyalty, OMS | 26 members, 5,300 points |
| 12 | Many customers | Which web orders have a line being picked at store S007 that the store has none of on hand right now? List them so they can be reallocated. | OMS, WMS | 9 orders (listed) |

Against Paul's criteria:

- **Operational, not analytical.** Each is something a service agent, store manager or care lead acts on today: call, reallocate, chase, extend.
- **Fails the nightly-warehouse test.** Each depends on intra-day state: line status (1, 3, 6, 7, 9, 12), stock (12), transfer status (2, 8), refund status (4, 5, 10), open cases (6, 9), points (5, 11). By mid-afternoon on a sale day a midnight copy gets every one of them wrong, which also makes retail a good fit for the nightly warehouse agent.
- **Realistic, not rigged.** The joins are the ones real retail stacks force: returns systems that know only an order or receipt, POS that knows only a card, SKU against EAN. The two controls (1, 2) should tie, and question 9 (two systems, one store) is expected to show a small gap.

Expected spread, from the bank lessons (single customer about 2x, many customers 4 to 11x, driven by joins): questions 3 to 6 around 1.5 to 2.5x, 9 and 12 around 2x, and 7, 8, 10 and 11 the widest, with 10 likely the largest because it needs two key paths (web via OMS, store via POS and loyalty) into the loyalty tier.

## How Tapstate consolidates it

Tapstate resolves every key to its canonical form (customer `CUS-…`, SKU string, location `S014`, transfer `TR-…`, order `W…`) and keeps three kinds of collection. Following the bank lesson, ledgers and fast-moving item state stay out of the customer document.

| Collection | One document per | Contents |
| --- | --- | --- |
| `customer` | Customer (1,500) | Profile; `loyalty` (member number, card number, tier, points balance, points expiring with dates); `orders` with `lines` (SKU, EAN, description, status, status since, fulfilling location, carrier and tracking, and for a line waiting for stock its transfer's id, status and ETA); `returns` (origin resolved to the order or receipt, status, amount, dates); `cases` (subject resolved to the order or return id); recent store receipt ids |
| `points_ledger` | Ledger entry (about 7,400) | Canonical `customer_id`, kind, points, source order or receipt, expiry |
| `receipts` | Store receipt (about 4,000) | Canonical `customer_id` when a card was scanned, store, time, lines with SKU and EAN |
| `stock` | Location and SKU (about 8,800) | Canonical location and SKU, EAN, on hand |
| `transfers` | Transfer (140) | Canonical ids, from and to location, SKU, units, status, ETA, and the customers and order lines waiting on it |

Transfer status and ETA are copied onto waiting lines because they change a few times an hour; stock is not, because it changes every second, so question 12 still needs one lookup in `stock`, with matching keys.

## Fit with the app

Retail plugs in the way bank does on main, and the hospitality design (PR #26) uses the same layout, so both new industries share it:

- `server/data/retail/`: `arms.yaml` (direct, tapstate, warehouse), `descriptions/`, `questions.json`, `live.json`, `catalog.yaml`.
- `retailsrc` in Postgres with six schemas, and `deploy/retailsrc-roles.sql` modelled on the bank roles.
- A generator module per domain, with the same entry points for the baseline, the live events and the nightly reset.

Two small shared additions, proposed with the hospitality thread: `%(now)s` next to `%(today)s` in live SQL (questions 9, 10 and 12 compare against the current time), and the nightly reset that regenerates the baseline for the new business date. One thread adds each and the other reuses it. Neither touches the web app's UI.

## Build plan, after this is approved

1. Generator module for retail, writing the `retailsrc` schemas, with the shared nightly reset.
2. `arms.yaml`, the three descriptions, `questions.json` and `live.json`; tests that the Python and SQL answers agree at the seed.
3. Tapstate view builder for the five collections and a verifier that checks it field for field against the sources.
4. Live event stream on the same rules.
5. Recorded runs on Bedrock to fill each question's `recorded` block, then the launch list.

## Open points for Paul

- The retailer: a fictional Singapore home and apparel chain on a sale day. A grocery or electronics chain would also work.
- Size: 1,500 customers as prototyped, or larger to widen the many-customer gap.
- Whether question 9's expected small gap is welcome as a near-tie example, or should be swapped for a harder one.
