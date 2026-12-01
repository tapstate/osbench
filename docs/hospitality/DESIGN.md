# Hospitality dataset: design for review

Status: proposed, 2026-11-29. Nothing is built yet beyond a prototype generator that checks the draft answers ([`prototype_generator.py`](prototype_generator.py)).

## Summary

The hospitality industry is a fictional Singapore hotel group, "Harbourlight Hotels", with four properties: Marina Bay, Orchard, a Sentosa resort and Clarke Quay, 820 rooms in all. The draft is set at 4 pm SGT on a Sunday, while check-ins are under way. Amounts are in SGD, phone numbers are +65 for local guests, and times are SGT. The group's data sits in six source systems, each writing guest, stay, room and property keys its own way, in the same shape as the bank dataset. The data is fully synthetic, made by a seeded generator in this repo under Apache 2.0, and the page labels it "synthetic data".

The questions are the ones a front desk, duty manager, cashier or housekeeping supervisor asks during the day:

- what this guest owes right now
- is this guest's room ready
- which elite arrivals have rooms that are not inspected
- which in-house guests are over their credit limit

Every answer depends on state that changes through the day: check-ins and check-outs, room status, open bills, open cases and points. So a warehouse refreshed at midnight gets every one of them wrong.

## Why synthetic data

| Candidate | License | Why not |
| --- | --- | --- |
| Hotel Booking Demand (Antonio, Almeida and Nunes, 2019) | CC BY 4.0 | One table of bookings from two Portuguese hotels. It has no folio, POS, housekeeping, loyalty or cases to split, and no guest identity across stays. |
| Kaggle hotel reviews and reservations sets | Various, mostly Kaggle terms | Not cleared for redistribution, and each covers a single system |

A generator also gives the demo what it needs anyway: realistic links between systems, a change stream for the live page, and a seeded replay.

## Source systems

Following main as it stands, the six systems are six schemas of one Postgres database, `hotelsrc`. That is the same layout as `banksrc`: the generator writes there, Tapstate captures changes from there, and the direct agent reaches each schema through its own read-only role that sees only that schema. (PR #12's retail draft predates that change and proposes four engines.)

| System | Schema | Tables | Keys, as that system writes them |
| --- | --- | --- | --- |
| **Property management (PMS)** | `pms` | `properties`, `guests`, `reservations` (status, room, arrival and departure, check-in and check-out times, ETA, source), `folio_lines` (ledger) | Guest `G-7F3A21C9` (canonical); stay `conf_no` as a bare integer, `5524489`; property `MBH`; room `1605` as text |
| **Point of sale, F&B and spa (POS)** | `pos` | `outlets`, `checks` (open or closed, settlement, room charged, total) | No guest key. A check charged to a room has only the property as an integer, `102`, the room as text and the name as typed at the till, `PHUA/JING`. Closed room-charge checks post to the folio with `pos_ref` = `POS 102-400213`. |
| **Housekeeping and maintenance** | `hk` | `rooms` (front-office and housekeeping status, out-of-order reason), `tasks` (cleaning, amenity, maintenance) | No guest or stay key at all. Property as `prop_id` 1 to 4, room as an integer, `1605`. |
| **Loyalty** | `loyalty` | `members` (tier, points balance), `points_ledger` | `member_no` = `HL0048213`; guest as a lower-case suffix, `7f3a21c9`; stay as `MBH/5524489` |
| **Channel manager (OTA bookings)** | `channel` | `bookings` (agency, booking reference, payment model, special requests), `booking_events` (ledger) | Booking `BDC-9007893382`; hotel `SGHL-MB`; guest only as name in capitals and email; stay as `MBH-5524489` |
| **Guest service (CRM)** | `crm` | `cases` (category, status, severity, service recovery), `preferences` | Guest `GST7F3A21C9`; stay `#5524489`; room `MB-1605` |

How a row reaches its guest:

```
loyalty.members.pms_guest ─┐
crm.cases.guest_ref ───────┼── pms.guests.guest_id ── pms.reservations.conf_no ──┬── pms.folio_lines
                           │                                                     ├── channel.bookings.pms_conf  (MBH-<conf>)
                           │                                                     ├── crm.cases.stay_ref         (#<conf>)
                           │                                                     └── loyalty.points_ledger      (MBH/<conf>)
pms.reservations (property, room_no, checked_in_at) ── pos.checks (property 101–104, room_no, opened_at)
                                                    └─ hk.rooms / hk.tasks (prop_id 1–4, room_no integer)
```

The POS and housekeeping never name a guest. An open bar bill belongs to whoever is in that room at the time it was opened. A room's status belongs to whoever is in it now or arriving into it today. Both of those are real in hotel stacks: tills charge by room number, and housekeeping works rooms, not guests. Every key transform is deterministic and needs no fuzzy matching. Names repeat on purpose, as in the bank set, so single-guest questions say "the only guest with that name".

Prototype volumes (seed 20261129, 45 days of history and 21 ahead):

| Table | Rows |
| --- | --- |
| Guests | 7,000 |
| Reservations | 16,782 (548 in house, 222 arriving today) |
| Folio lines | 93,897 |
| POS checks | 24,445 (46 open) |
| Rooms | 820 |
| Housekeeping tasks | 797 |
| Loyalty members | 2,940 |
| Points ledger entries | 8,304 |
| OTA bookings | 6,784 |
| Booking events | 8,174 |
| Cases | 577 |

The build can tune all of these.

## Data generator

One seeded Python generator builds a canonical model first, then writes each source with its own key formats. The same code drives the live change stream.

- **Baseline.** Each room has back-to-back stays from 45 days ago to 3 weeks ahead. Rooms are assigned the day before arrival. The night audit posts room, service charge and GST per night (10% service charge, then 9% GST). A deposit or an OTA virtual-card prepayment is posted at check-in, and settlement at check-out. Members earn points at check-out, except on OTA rates. Tiers come from nights stayed (Platinum 40+, Gold 20+, otherwise Silver).
- **Rules keep the sources consistent:**
  - A room has one guest at a time, and an arrival cannot check in before the last guest has left.
  - An open bill on a room was opened after its current guest checked in.
  - A closed room-charge check is on the folio once.
  - A checked-out folio balances to zero.
  - Out-of-order rooms are vacant.
  - Amenity tasks come from the booking's requests.
  - Maintenance complaints in CRM come with a task in housekeeping.
- **Live events** (proposed rates for a business day):

  | Event | What changes | Rate |
  | --- | --- | --- |
  | Check-outs | Mostly 7 am to noon; folio settled, points posted, room turns dirty with a departure-clean task | — |
  | Check-ins | Mostly 2 pm to 11 pm; deposit posted, room occupied | — |
  | Room status | Dirty, clean, inspected | About 1 per 30 seconds |
  | POS checks | Opened and closed, room charges posted to the folio | About 1 per 20 seconds |
  | Rooms out of order and back | — | A few per hour |
  | Guest requests and complaints | Cases and tasks opened and closed | About 1 per 5 minutes |
  | New and cancelled OTA bookings | — | About 1 per minute |
- **Single-guest subjects are protected.** The guests the four single-guest questions are about are never touched by live events, so those questions keep their answers, as with bank's `protected_customers`.

The prototype writes a snapshot directly rather than replaying the day's events, to keep it short.

### One thing that differs from bank and retail: the business date rolls

A hotel's state is about today: arrivals, departures, in house. A fixed baseline, as bank and the retail draft use, would make "arriving today" go stale after the first day. I propose that the nightly reset at 00:00 SGT regenerates the baseline for the new business date, seeded by the base seed plus the date. That is what a hotel's own night audit does, and it is also the moment the warehouse copies the view. Every day then starts the same way, from deterministic data dated today, and the generator plays the day forward from there. Recorded runs keep the date and seed they ran on, so they still replay.

## Draft questions

The answers below are from the prototype at its seed. Each one is computed twice: once from the canonical model in Python, and once with SQL over the six split schemas only, joining keys the way the direct agent has to. The prototype stops if the two disagree, and all 12 agree.

The SQL is already in the `live.json` form, so it becomes each question's live answer unchanged. Answers use the bank checker's existing kinds (`count`, `money`, `ids`, `text`, `all`), so the checker needs no change.

| # | Group | Question (abridged; each starts "Current time: {now}.") | Systems | Answer at seed |
| --- | --- | --- | --- | --- |
| 1 | One system | How many vacant rooms at Marina Bay are still dirty right now? | Housekeeping | 19 |
| 2 | One system | How many guests due to arrive today, across all four hotels, have not checked in yet? | PMS | 140 |
| 3 | One guest | Phua Jing Yi is at the Orchard front desk asking what they owe right now, including bills still open on their room. | PMS, POS | S$2,681.73 |
| 4 | One guest | Liyana binte Kassim arrives today and asks whether their room is ready: the room, its status, and tasks not done | PMS, housekeeping | 1605, dirty, departure clean pending |
| 5 | One guest | Muthu s/o Govindasamy has asked for the duty manager: unresolved cases from this stay, tier, points balance, and folio balance | PMS, CRM, loyalty | CS-61119; Silver; 25,200 points; S$671.44 |
| 6 | One guest | The guest in room 310 at Marina Bay booked through an OTA and asks if the room is paid: the agency, booking reference, payment model and requests | PMS, channel | BDC-9007893382, prepaid, quiet room |
| 7 | Many guests | Gold and Platinum members arriving today, not checked in, whose assigned room is not inspected yet: list confirmation numbers | PMS, loyalty, housekeeping | 12 reservations (listed) |
| 8 | Many guests | How many guests in house have an unresolved case from their current stay, and how many of them are Gold or Platinum? | PMS, CRM, loyalty | 39 guests, 5 elite |
| 9 | Many guests | Credit check: which guests in house owe more than S$2,000, counting folio balance and bills still open on their room? | PMS, POS | 48 guests (listed) |
| 10 | Many guests | Which arrivals today, not checked in, are assigned to a room that is out of order right now? | PMS, housekeeping | 5 reservations (listed) |
| 11 | Many guests | OTA arrivals today, not checked in, who asked for early check-in: how many, and how many of their rooms are inspected now? | Channel, PMS, housekeeping | 5 asked, 2 ready |
| 12 | Many guests | Gold and Platinum members in house with an unresolved maintenance or cleanliness complaint whose room still has an open maintenance or cleaning task | PMS, CRM, loyalty, housekeeping | 4 (listed) |

Full question texts and answer specs are printed by `prototype_generator.py --json`.

Against Paul's criteria:

- **Operational and customer-service, not analytical.** Each is something a person acts on now: answer the guest at the desk, re-room an arrival, settle a bill, call an unhappy member, prioritise housekeeping. None is a trend, a total over months, or a report.
- **Fails the nightly-warehouse test.** At 00:00 nobody arriving today has checked in, no rooms vacated today are dirty, no bill is open, and today's complaints, out-of-order rooms and points don't exist yet. So a midnight copy answers every question with last night's state: question 2 would count all 222 arrivals, and question 10 would find no out-of-order rooms. At 4 pm every answer depends on what changed since the morning.
- **Realistic, not rigged.** The joins are the ones real hotel stacks force:
  - Tills charge by room number.
  - Housekeeping knows rooms, not guests.
  - The channel manager and CRM carry the PMS confirmation number in their own spelling.
  - Loyalty keys on its own member number.

  The data has no planted inconsistencies or sync failures. The two controls (1, 2) should tie, and question 10 (two systems, one join) should show only a small gap.

Expected spread, from the bank lessons (single entity about 2x; many entities 4 to 11x, driven by the joins the agent does itself):

- Questions 1 and 2 around 1x.
- Questions 3 to 6 around 1.5 to 2.5x.
- Question 10 around 2x.
- Questions 7, 8, 9, 11 and 12 the widest. Question 9 is likely the largest, because the direct agent has to total a ledger per in-house stay and attribute open POS bills by room and time. Question 12 needs four key spellings.

## How Tapstate consolidates it

Tapstate resolves every key to its canonical form: guest `G-…`, stay `conf_no`, property `MBH`, room `1605`. It attributes POS checks and room status to stays by the same room-and-time rule the generator uses. Following the bank lesson, ledgers and histories stay as separate collections, not embedded in the guest or stay document.

| Collection | One document per | Contents |
| --- | --- | --- |
| `guest` | Guest (7,000) | Profile; `loyalty` (member number, tier, points balance); preferences; ids of their stays |
| `stay` | Reservation (16,800) | Canonical `conf_no` and `guest_id`, with the guest's name and tier copied; property, room, type, status, dates, check-in and check-out times, ETA, source; `booking` (OTA agency, booking reference, payment model, special requests); `folio_balance`; `open_bills` (POS checks open on the room since check-in); `room_state` (housekeeping status, out-of-order reason, open tasks) for stays in house or arriving today; `cases` from this stay with status and recovery |
| `room` | Room (820) | Canonical property and room, front-office and housekeeping status, out-of-order reason, open tasks, current stay and today's arriving stay |
| `folio_lines` | Folio line (about 94,000) | Canonical `conf_no` and `guest_id`, code, amount, POS check |
| `pos_checks` | POS check (about 24,000) | Canonical property and outlet; the stay it is attributed to when charged to a room |
| `points_ledger` | Points entry (about 8,300) | Canonical `guest_id` and `conf_no` |
| `booking_events` | OTA booking event (about 8,200) | Canonical `conf_no` |

Room status and open bills are copied onto the stay because the desk asks about them per guest, and they change only a few times a day per room. The folio balance is kept on the stay, with its lines in their own collection. So question 9 is one filter on `stay`, while the direct agent totals the folio ledger and joins the POS.

## Fit with the app

The plug-in interface fits as it is. `server/data/hotel/` gets the same files as bank:

- `arms.yaml`, with `hotelsrc` roles per schema, the Tapstate view and a warehouse
- `catalog.yaml`, for the /data page: "one guest, six spellings"
- `descriptions/direct.txt`, `descriptions/tapstate.txt` and `descriptions/warehouse.txt`
- `questions.json`, with fixed answers at the seed
- `live.json`, with the SQL above

Two small additions:

1. **`%(now)s` in live SQL.** `live.py` passes `%(today)s` only. Hotel answers depend on the clock too: an open bill, a room inspected before or after a check-in. I would add `%(now)s`, the site time as ISO text, next to it. It is a two-line change, and I'll agree it with the thread that owns the web app before adding it.
2. **The rolling business date in the reset** (above). It lives in the hotel generator, so the bank's reset is unchanged.

Agreed with the retail thread (PR #12), so both industries plug in the same way:

- Each domain has one generator module with the same three entry points: `baseline(conn, business_date, seed)`, `events(conn, rng, now)` for the live stream, and one shared reset script that takes the domain name.
- Each domain gets its own `<domain>src` Postgres database with one schema per system, and `deploy/<domain>src-roles.sql` modelled on the bank roles.
- `live.json` uses the bank format, with `protected_customers` covering the single-guest subjects.
- `%(now)s` in `live.py`, the per-domain package `server/osbench/domains/`, the per-date nightly baseline in `scripts/generate.py`, and `scripts/reset_domain.py` and `scripts/check_view.py` come from the retail build (PR #33). Hospitality reuses them as they are.
- Neither industry touches the web app's UI.

## Build plan, after this is approved

1. `server/osbench/domains/hotel.py`, in the shape of `retail.py`: `baseline`, `Generator`, `events`, the signatures, `load_warehouse`, `reference_view` and `PROBE`. Plus `deploy/hotelsrc-roles.sql`.
2. `arms.yaml`, `catalog.yaml`, the three descriptions, `questions.json` and `live.json`, plus tests that the Python and SQL answers agree at the seed, as `tests/test_live.py` does for bank.
3. The Tapstate view builder for the seven collections, and a verifier that checks it field for field against the sources.
4. The live event stream on the same rules, with protected subjects.
5. Recorded runs on Bedrock to fill each question's `recorded` block, then the launch list.

## Open points for Paul

- **The group.** Four Harbourlight properties, city and resort, 820 rooms. A single large integrated resort, or a serviced-apartment operator, would also work.
- **Size.** 820 rooms and 7,000 guests as prototyped, or larger to widen the many-guest gap.
- **Rolling business date.** Regenerate the baseline for each new day at 00:00 SGT, or keep one fixed date like bank and retail?
- **Question 10.** It is expected to show only a small gap. Keep it as a near-tie example, or swap it for a harder one?
