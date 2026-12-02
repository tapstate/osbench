# Retail dataset: design for review

Status: approved 2026-12-01 with the defaults (apparel chain, 1,500 customers, question 9 kept as a near-tie) and built: the generator is `server/osbench/domains/retail.py`, the questions are in `server/data/retail/`. The Tapstate pipelines in `server/data/retail/tapstate/` are written but not yet applied to a Tapstate instance (see "Build status" at the end).

## Summary

The second industry is an omnichannel retailer in Singapore: a fictional home and apparel chain, "Larkmoor", with 12 stores across the island (Orchard, Tampines, Jurong East and others), a distribution centre and a web shop, on a busy sale day. Amounts are in SGD. Its data sits in six source systems, each writing customer, product and location keys its own way, the same shape as the bank dataset. The data is fully synthetic, made by a seeded generator in this repo under Apache 2.0, and the page labels it "synthetic data". The baseline is the state at 00:00 SGT of each business date, regenerated every night, so the site's clock is the domain clock.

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

The generator writes the six schemas of `retailsrc` in one transaction (rows deleted and inserted, so change capture sees ordinary changes). Its question SQL is each question's `live.json` entry.

## Questions

Answers below are as of 00:00 on 2026-12-01, the published baseline. Each one is computed twice: once from the canonical model in Python, and once with SQL over the six split sources only, joining keys the way the direct agent has to. `tests/test_retail.py` checks that the two agree on Postgres, on the published date and on another one. That SQL becomes each question's `live.json` entry, so the live checker on main computes the expected answer at run time with no new code. Answers use the checker's existing kinds (`count`, `money`, `ids`, `labeled`, `text`, `all`). The customers named in single-customer questions go on `live.json`'s `protected_customers` list, as for bank.

| # | Group | Question | Systems | Answer at seed |
| --- | --- | --- | --- | --- |
| 1 | One system | How many web orders have at least one line that is awaiting stock right now? | OMS | 455 |
| 2 | One system | How many stock transfers are delayed right now, and how many units do they carry in total? | WMS | 27 transfers, 527 units |
| 3 | One customer | Customer CUS-F38F13E7 is asking where their things are. List their web orders that are not yet complete, and for every line waiting for stock give the SKU and the date the stock is expected. | OMS, WMS | W1004168, W1004173; LM-103216-RST-M and LM-103080-BLK-S both due 2026-12-02 |
| 4 | One customer | Customer CUS-8434C000 wants to know about their refunds. List their returns not yet refunded or rejected, from web orders and store purchases, and the total still to be refunded. | Returns, OMS, POS, Loyalty | RMA-77243, RMA-78567; S$141.97 |
| 5 | One customer | Give the service desk a snapshot of customer CUS-0069F15C: how many web orders are still open, how many returns are in progress, and their loyalty tier and points balance. | OMS, Returns, POS, Loyalty | 1 open order, 2 returns, Silver, 1,536 points |
| 6 | One customer | Customer CUS-9B5F3F40 has an open where-is-my-order case. For the order it is about, give the tracking numbers of the parts already shipped and the expected date of any part still waiting for stock. | Service, OMS, WMS | W1004194: tracking SG76CDEFE4F4; rest due 2026-12-07 |
| 7 | Many customers | How many Gold-tier loyalty members have a web order line waiting for stock right now? | Loyalty, OMS | 112 |
| 8 | Many customers | Transfer TR-055026 is delayed. Which customers have an order line waiting on it, and how many of them are Gold-tier? | WMS, OMS, Loyalty | 9 customers (listed), 3 Gold |
| 9 | Many customers | Store S004 (Woodlands) wants to call customers whose pickup orders have been ready for more than 3 days and who also have an open service case. List those order numbers. | OMS, Service | W1007159, W1007822, W1009022, W1009315 |
| 10 | Many customers | Refunds still pending more than 5 days after we received the return: how many customers are affected, how many are Gold-tier, and what is the total owed? | Returns, OMS, POS, Loyalty | 64 customers, 24 Gold, S$6,395.19 |
| 11 | Many customers | Customer care wants to extend bonus points expiring in the next 3 days for members who still have a web order on its way or waiting for stock. How many members, and how many points in total? | Loyalty, OMS | 24 members, 4,200 points |
| 12 | Many customers | Which web orders have a line being picked at store S010 (Toa Payoh) that the store has none of on hand right now? List them so they can be reallocated. | OMS, WMS | W1004313, W1007209, W1007926, W1011021, W1012022 |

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

Two small shared additions, agreed with the hospitality thread, are in this build: `%(now)s` next to `%(today)s` in live SQL (`server/osbench/live.py`), and the per-date baseline in the nightly job (`scripts/generate.py`, `scripts/reset_domain.py`), driven by each domain module's `baseline(conn, business_date, seed)`. Neither touches the web app's UI.

## Build status

Built on branch `claude/retail-build`:

- **Generator** (`server/osbench/domains/retail.py`): the model, the `retailsrc` baseline for any business date, the live events with the rules above (rates per hour: sales 240, web orders 25, line moves 80, transfers 6, returns 12, cases 12), and the documents Tapstate's view must hold (`reference_view`). Over a simulated day the many-customer answers move while the single-customer ones and transfer TR-055026 stay fixed.
- **Questions** (`server/data/retail/questions.json`, `live.json`), written by `server/scripts/build_retail_questions.py`. The questions that depend on the clock start with "Current time: {now}." and use the new `%(now)s` in live SQL.
- **Agents** (`arms.yaml`, three descriptions, `catalog.yaml`): direct sources, Tapstate and the nightly warehouse. `deploy/retailsrc-roles.sql` gives each system its own read-only role.
- **Service**: `OSB_DOMAIN=retail` switches the server and the generator service (`scripts/generate.py`). At 00:00 the generator writes the new date's baseline, waits for Tapstate's view to match, and copies the view into `retail_warehouse`. `scripts/reset_domain.py --domain retail` writes a baseline by hand.
- **Tapstate**: six source files and five pipelines in `server/data/retail/tapstate/`, modelled on the bank pipeline. They have not been applied to a Tapstate instance yet. After applying them on the demo host, `scripts/check_view.py --domain retail` compares the view with `reference_view` field by field. The joins that rebuild a key with `CONCAT` and `LPAD` (SKU from the item master, transfer number to `TR-…`) are the steps most likely to need changes for Tapstate's SQL dialect.

Still to do: apply the pipelines on the demo host and fix what the verifier finds, then record runs on Bedrock to fill each question's `recorded` block.
