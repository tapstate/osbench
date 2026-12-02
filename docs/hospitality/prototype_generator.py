"""Prototype of the hospitality dataset generator (design stage, not the build).

Generates one seeded, fully synthetic Singapore hotel group, "Harbourlight Hotels" (four properties),
as it stands at a moment of the business day, writes it into one Postgres database with one schema
per source system (as banksrc is laid out for bank), each system writing guest, stay, room and
property keys its own way, and checks each draft question twice: once over the canonical model in
Python and once with SQL over the split sources only, the way the direct agent has to join them.
The two must agree, or the script stops.

    python3 docs/hospitality/prototype_generator.py --dsn postgresql://127.0.0.1:55433/hotelsrc [--seed N]

The SQL is in the live.json form (osbench/live.py): %(today)s is the business date and %(now)s the
site clock (the second is new, see DESIGN.md). Everything here is invented by this script: no real
guests, bookings or hotels.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
from osbench import locale_sg as L  # noqa: E402  (Singapore name lists, shared with bank)

TODAY = date(2026, 11, 29)                     # business date (a Sunday)
NOW = datetime(2026, 11, 29, 16, 0)            # site clock, SGT: check-ins under way
HISTORY_DAYS = 45                              # stays back to this many days before today
FUTURE_DAYS = 21                               # bookings up to this many days ahead
N_GUESTS = 7000

# canonical code, name, rooms, floors from, nightly rate range (SGD), and each system's code for it
PROPERTIES = [
    # code   name                          rooms lo   hi   pos  hk  channel     crm
    ("MBH", "Harbourlight Marina Bay",     300, 380, 680, 101, 1, "SGHL-MB", "MB"),
    ("ORC", "Harbourlight Orchard",        240, 280, 460, 102, 2, "SGHL-OR", "OR"),
    ("SEN", "Harbourlight Sentosa Resort", 160, 420, 920, 103, 3, "SGHL-SE", "SE"),
    ("CQY", "Harbourlight Clarke Quay",    120, 220, 360, 104, 4, "SGHL-CQ", "CQ"),
]
PROP = {p[0]: p for p in PROPERTIES}
ADDRESS = {"MBH": "8 Bayfront Link, Singapore 018960", "ORC": "301 Orchard Boulevard, Singapore 238882",
           "SEN": "21 Siloso Rise, Singapore 099981", "CQY": "5 River Valley Quay, Singapore 179024"}
PHONE = {"MBH": "+65 6311 8000", "ORC": "+65 6735 2000", "SEN": "+65 6271 9000", "CQY": "+65 6339 4000"}
OUTLETS = {  # per property: (outlet no, name, kind)
    "MBH": [(1, "Bayview Kitchen", "restaurant"), (2, "Skyline Bar", "bar"), (3, "Lumen Spa", "spa"), (4, "In-room dining", "ird")],
    "ORC": [(1, "Orchard Table", "restaurant"), (2, "The Library Bar", "bar"), (4, "In-room dining", "ird")],
    "SEN": [(1, "Driftwood Grill", "restaurant"), (2, "Palawan Pool Bar", "bar"), (3, "Tidewater Spa", "spa"), (4, "In-room dining", "ird")],
    "CQY": [(1, "Quayside Cafe", "restaurant"), (2, "Riverbar", "bar")],
}
OTAS = [("BDC", "Booking.com"), ("EXP", "Expedia"), ("AGD", "Agoda"), ("TCM", "Trip.com")]
REQUESTS = ["early check-in", "late check-out", "high floor", "baby cot", "extra bed", "airport transfer",
            "quiet room", "twin beds", "late arrival"]
CASE_CATS = ["noise", "cleanliness", "maintenance", "billing", "f&b", "staff", "amenities"]
TAX = 0.199  # 10% service charge, then 9% GST on room plus service charge


@dataclass
class Guest:
    hx: str                  # 8 hex digits; canonical id G-<HX>
    name: str
    surname: str
    email: str
    phone: str
    nationality: str
    member_no: str | None = None
    tier: str | None = None
    points: int = 0

    @property
    def gid(self):
        return f"G-{self.hx}"


@dataclass
class Stay:
    conf: int
    guest: Guest
    prop: str
    room: str | None
    room_type: str
    arrival: date
    departure: date
    rate: float
    source: str              # DIRECT | OTA | CORP
    status: str              # reserved | in_house | checked_out | cancelled | no_show
    checked_in_at: datetime | None = None
    checked_out_at: datetime | None = None
    eta: str | None = None
    ota: tuple | None = None  # (code, name, booking ref, payment model, requests)
    folio: list = field(default_factory=list)   # (posted_at, business date, code, desc, amount, pos check)


def money(x):
    return round(float(x) + 1e-9, 2)


class Model:
    def __init__(self, seed: int):
        self.r = random.Random(seed)
        self.guests: list[Guest] = []
        self.rooms: dict[tuple, dict] = {}       # (prop, room) -> {type, hk, fo, ooo_reason, updated}
        self.stays: list[Stay] = []
        self.checks: list[dict] = []
        self.tasks: list[dict] = []
        self.cases: list[dict] = []
        self.ledger: list[dict] = []
        self.ota_events: list[dict] = []
        self.prefs: list[dict] = []
        self.build()

    # --- people ------------------------------------------------------------------------------
    def person(self, i):
        r = self.r
        if r.random() < 0.55:          # Singapore residents (staycations, F&B, events)
            nm = L._candidate(r.randrange(10**9), r.choice(["male", "female"]))
            ph = f"+65 {r.choice('689')}{r.randrange(100, 999)} {r.randrange(1000, 9999)}"
            nat = "SG"
        else:
            nat, first, last, cc = r.choice([
                ("AU", ["Olivia", "Jack", "Chloe", "Liam", "Emily", "Noah"], ["Mitchell", "Nguyen", "Walker", "Taylor"], "+61 4"),
                ("JP", ["Haruto", "Yui", "Sota", "Aoi", "Ren", "Hina"], ["Sato", "Suzuki", "Takahashi", "Tanaka"], "+81 90 "),
                ("ID", ["Budi", "Siti", "Agus", "Dewi", "Rizky", "Putri"], ["Santoso", "Wijaya", "Halim", "Kusuma"], "+62 812 "),
                ("CN", ["Wang Fang", "Li Na", "Zhang Wei", "Liu Yang", "Chen Jing"], ["Wang", "Li", "Zhang", "Liu"], "+86 139 "),
                ("IN", L.IN_MALE + L.IN_FEMALE, ["Sharma", "Iyer", "Reddy", "Menon"], "+91 98"),
                ("GB", ["Oliver", "Amelia", "Harry", "Isla", "George"], ["Smith", "Clarke", "Hughes", "Wright"], "+44 7"),
            ])
            f = r.choice(first)
            nm = f if (nat == "CN" and " " in f and f.split()[0] in last) else f"{f} {r.choice(last)}"
            ph = f"{cc}{r.randrange(1000, 9999)} {r.randrange(1000, 9999)}"
        parts = nm.replace("bin ", "").replace("binti ", "").replace("s/o ", "").replace("d/o ", "").split()
        surname = parts[0] if nat in ("SG", "CN") and parts[0] in L.CN_SURNAMES + ["Wang", "Li", "Zhang", "Liu", "Chen"] else parts[-1]
        hx = f"{self.r.getrandbits(32):08X}"
        mail = f"{''.join(c for c in nm.lower() if c.isalpha())[:14]}{r.randrange(10, 99)}@{r.choice(['gmail.com', 'yahoo.com.sg', 'outlook.com', 'hotmail.com'])}"
        return Guest(hx, nm, surname, mail, ph, nat)

    # --- the group ---------------------------------------------------------------------------
    def build(self):
        r = self.r
        self.guests = [self.person(i) for i in range(N_GUESTS)]
        members = r.sample(self.guests, int(N_GUESTS * 0.42))
        for n, g in enumerate(sorted(members, key=lambda g: g.hx)):
            g.member_no = f"HL{48000 + n * 7:07d}"
        member_set = [g for g in self.guests if g.member_no]
        # members stay more often: weight the guest draw
        weights = [6 if g.member_no else 1 for g in self.guests]
        for code, _, n, lo, hi, *_ in PROPERTIES:
            floors = n // 20
            for f in range(floors):
                for k in range(1, 21):
                    rt = "Suite" if k == 20 else ("Premier" if f >= floors - 3 else "Deluxe")
                    self.rooms[(code, f"{f + 3}{k:02d}")] = {"type": rt, "hk": "INSPECTED", "fo": "VAC",
                                                            "ooo": None, "updated": NOW - timedelta(hours=3)}
        conf = 5520000
        start = TODAY - timedelta(days=HISTORY_DAYS)
        for (prop, room), info in self.rooms.items():
            _, _, _, lo, hi, *_ = PROP[prop]
            d = start - timedelta(days=r.randrange(0, 5))
            while d <= TODAY + timedelta(days=FUTURE_DAYS):
                d += timedelta(days=r.choice([0, 0, 0, 1, 1, 2]))
                nights = r.choice([1, 1, 2, 2, 2, 3, 3, 4, 5, 7])
                g = r.choices(self.guests, weights)[0]
                conf += r.randrange(1, 9)
                rate = round(r.uniform(lo, hi) * {"Deluxe": 1, "Premier": 1.3, "Suite": 2.2}[info["type"]], -1)
                src = r.choices(["DIRECT", "OTA", "CORP"], [45, 40, 15])[0]
                s = Stay(conf, g, prop, room, info["type"], d, d + timedelta(days=nights), rate, src, "reserved")
                self.stays.append(s)
                d = s.departure
        # cancellations and no-shows, never holding a room
        for _ in range(900):
            g = r.choices(self.guests, weights)[0]
            prop = r.choice(list(PROP))
            a = TODAY + timedelta(days=r.randrange(-HISTORY_DAYS, FUTURE_DAYS))
            conf += r.randrange(1, 9)
            st = "no_show" if a < TODAY and r.random() < 0.3 else "cancelled"
            self.stays.append(Stay(conf, g, prop, None, "Deluxe", a, a + timedelta(days=2),
                                   round(r.uniform(*PROP[prop][3:5]), -1), r.choices(["DIRECT", "OTA"], [1, 1])[0], st))
        self.stays.sort(key=lambda s: s.conf)
        self.lifecycle()
        self.ota()
        self.housekeeping()
        self.pos()
        self.loyalty()
        self.crm()

    def lifecycle(self):
        r = self.r
        by_room = defaultdict(list)
        for s in self.stays:
            if s.room:
                by_room[(s.prop, s.room)].append(s)
        for key, ss in by_room.items():
            ss.sort(key=lambda s: s.arrival)
            prev_out = None
            for s in ss:
                if s.departure < TODAY or (s.departure == TODAY and r.random() < 0.88):
                    s.status = "checked_out"
                    s.checked_in_at = datetime.combine(s.arrival, time(14)) + timedelta(minutes=r.randrange(0, 600))
                    if prev_out and s.checked_in_at < prev_out:
                        s.checked_in_at = prev_out + timedelta(minutes=r.randrange(60, 240))
                    s.checked_out_at = datetime.combine(s.departure, time(7)) + timedelta(minutes=r.randrange(0, 300))
                    if s.departure == TODAY:
                        s.checked_out_at = min(s.checked_out_at, NOW - timedelta(minutes=30))
                elif s.arrival < TODAY or (s.departure == TODAY):
                    s.status = "in_house"           # stayover, or a departure today not yet out
                    s.checked_in_at = datetime.combine(s.arrival, time(14)) + timedelta(minutes=r.randrange(0, 600))
                elif s.arrival == TODAY:
                    blocked = prev_out is None and any(o.status == "in_house" and o.departure == TODAY for o in ss)
                    early = r.random() < 0.42 and not blocked
                    if early:
                        s.status = "in_house"
                        s.checked_in_at = NOW - timedelta(minutes=r.randrange(5, 240))
                        if prev_out and s.checked_in_at < prev_out + timedelta(minutes=45):
                            s.status = "reserved"
                            s.checked_in_at = None
                    s.eta = f"{r.choice([15, 16, 17, 18, 19, 20, 21, 22, 23])}:00"
                    if s.status == "reserved" and r.random() < 0.12:
                        s.room = None               # not yet assigned
                else:
                    s.status = "reserved"
                    if s.arrival > TODAY + timedelta(days=1):
                        s.room = None               # rooms are assigned the day before arrival
                if s.status == "checked_out":
                    prev_out = s.checked_out_at
            # front-office status of the room right now
            occ = [s for s in ss if s.status == "in_house"]
            if occ:
                self.rooms[key]["fo"] = "OCC"
        # room and tax per night up to last night's audit, deposit at check-in, settlement at check-out
        for s in self.stays:
            if s.status not in ("in_house", "checked_out"):
                continue
            last = min(s.departure, TODAY)
            d = s.arrival
            while d < last:
                at = datetime.combine(d + timedelta(days=1), time(2, 30))
                s.folio.append((at, d, "ROOM", f"Room {s.room_type}", s.rate, None))
                s.folio.append((at, d, "TAX", "Service charge and GST", money(s.rate * TAX), None))
                d += timedelta(days=1)

    def ota(self):
        r = self.r
        for s in self.stays:
            if s.source != "OTA":
                continue
            code, name = r.choice(OTAS)
            ref = f"{code}-{r.randrange(10**9, 10**10)}"
            pay = "prepaid" if r.random() < 0.6 else "pay_at_hotel"
            req = sorted(r.sample(REQUESTS, r.choice([0, 0, 1, 1, 2])))
            s.ota = (code, name, ref, pay, req)
            created = datetime.combine(s.arrival, time(10)) - timedelta(days=r.randrange(2, 60), minutes=r.randrange(0, 600))
            self.ota_events.append({"ref": ref, "at": created, "event": "created", "detail": f"{s.arrival} to {s.departure}"})
            if r.random() < 0.15:
                self.ota_events.append({"ref": ref, "at": created + timedelta(days=1), "event": "modified", "detail": "guest details updated"})
            if s.status == "cancelled":
                self.ota_events.append({"ref": ref, "at": created + timedelta(days=2), "event": "cancelled", "detail": "cancelled by guest"})
        # deposits and settlements now that payment models are known
        for s in self.stays:
            if s.status not in ("in_house", "checked_out"):
                continue
            prepaid = s.ota and s.ota[3] == "prepaid"
            nights = (s.departure - s.arrival).days
            room_total = money(s.rate * (1 + TAX) * nights)
            if prepaid:
                s.folio.append((s.checked_in_at, s.arrival, "PAY", f"Prepaid by {s.ota[1]} (virtual card)", -room_total, None))
            elif r.random() < 0.8:
                dep = money(min(room_total, s.rate * (1 + TAX) * r.choice([1, 2, nights])))
                s.folio.append((s.checked_in_at, s.arrival, "PAY", "Deposit, card", -dep, None))

    def housekeeping(self):
        r = self.r
        tid = 880000
        arrivals = {(s.prop, s.room): s for s in self.stays if s.arrival == TODAY and s.room and s.status in ("reserved", "in_house")}
        departed = {(s.prop, s.room): s for s in self.stays if s.departure == TODAY and s.status == "checked_out"}
        for key, info in self.rooms.items():
            occ = info["fo"] == "OCC"
            if key in departed:
                out = departed[key].checked_out_at
                info["hk"] = r.choices(["DIRTY", "CLEAN", "INSPECTED"], [3, 3, 4])[0]
                info["updated"] = out + timedelta(minutes=r.randrange(5, 200)) if info["hk"] != "DIRTY" else out
                info["updated"] = min(info["updated"], NOW - timedelta(minutes=1))
                tid += 1
                self.tasks.append({"id": tid, "key": key, "kind": "cleaning", "detail": "Departure clean",
                                   "status": "done" if info["hk"] != "DIRTY" else r.choice(["open", "in_progress"]),
                                   "created": out, "done": info["updated"] if info["hk"] != "DIRTY" else None})
            elif occ:
                info["hk"] = r.choices(["CLEAN", "DIRTY"], [7, 3])[0]
                info["updated"] = NOW - timedelta(minutes=r.randrange(20, 400))
                tid += 1
                self.tasks.append({"id": tid, "key": key, "kind": "cleaning", "detail": "Stayover service",
                                   "status": "done" if info["hk"] == "CLEAN" else r.choice(["open", "open", "in_progress"]),
                                   "created": datetime.combine(TODAY, time(8)), "done": info["updated"] if info["hk"] == "CLEAN" else None})
            else:
                info["hk"] = r.choices(["INSPECTED", "CLEAN", "DIRTY"], [8, 1, 1])[0]
        # out of order: vacant rooms taken out today for repairs
        vacant = sorted(k for k, i in self.rooms.items() if i["fo"] == "VAC")
        for key in r.sample(vacant, 14):
            info = self.rooms[key]
            info["hk"] = "OOO"
            info["ooo"] = r.choice(["Air-conditioning fault", "Water leak from ceiling", "Shower drain blocked",
                                    "Carpet replacement", "Door lock fault", "Electrical fault"])
            info["updated"] = NOW - timedelta(minutes=r.randrange(15, 420))
            tid += 1
            self.tasks.append({"id": tid, "key": key, "kind": "maintenance", "detail": info["ooo"],
                               "status": r.choice(["open", "in_progress"]), "created": info["updated"], "done": None})
        # amenity requests from bookings, set up for today's arrivals
        for key, s in arrivals.items():
            for want in (s.ota[4] if s.ota else []):
                if want in ("baby cot", "extra bed"):
                    tid += 1
                    done = r.random() < 0.5
                    self.tasks.append({"id": tid, "key": key, "kind": "amenity", "detail": want.capitalize(),
                                       "status": "done" if done else "open", "created": datetime.combine(TODAY, time(9)),
                                       "done": NOW - timedelta(minutes=r.randrange(10, 300)) if done else None})
        # maintenance requests from in-house guests (some will match a complaint in CRM)
        self.guest_tasks = {}
        occ_rooms = sorted(k for k, i in self.rooms.items() if i["fo"] == "OCC")
        for key in r.sample(occ_rooms, 60):
            tid += 1
            kind = r.choice(["maintenance", "maintenance", "cleaning"])
            detail = r.choice(["Air-conditioning not cooling", "TV not working", "Shower pressure low", "Minibar fridge warm"]) \
                if kind == "maintenance" else "Re-clean requested by guest"
            created = NOW - timedelta(minutes=r.randrange(20, 1500))
            done = r.random() < 0.45
            t = {"id": tid, "key": key, "kind": kind, "detail": detail, "status": "done" if done else r.choice(["open", "in_progress"]),
                 "created": created, "done": min(created + timedelta(minutes=r.randrange(15, 180)), NOW) if done else None}
            self.tasks.append(t)
            self.guest_tasks[key] = t

    def pos(self):
        r = self.r
        n = 0
        for s in self.stays:
            if s.status not in ("in_house", "checked_out"):
                continue
            outlets = OUTLETS[s.prop]
            d = s.arrival
            end = s.checked_out_at or NOW
            while d <= min(s.departure, TODAY):
                for _ in range(r.choice([0, 0, 1, 1, 2])):
                    o = r.choice(outlets)
                    opened = datetime.combine(d, time(r.choice([7, 8, 12, 13, 14, 15, 19, 20, 21, 22])))
                    opened += timedelta(minutes=r.randrange(0, 50))
                    if opened <= s.checked_in_at or opened >= end:
                        continue
                    amt = money(r.uniform(*{"restaurant": (38, 260), "bar": (24, 180), "spa": (160, 420), "ird": (30, 120)}[o[2]]))
                    n += 1
                    closed = opened + timedelta(minutes=r.randrange(25, 110))
                    is_open = closed > NOW and s.status == "in_house"
                    settle = "room" if r.random() < 0.7 else r.choice(["card", "card", "cash"])
                    if is_open:
                        settle, closed = "room", None
                    elif closed > end:
                        closed = end - timedelta(minutes=5)
                    chk = {"no": 400000 + n, "prop": s.prop, "outlet": o, "opened": opened, "closed": closed,
                           "status": "open" if closed is None else "closed", "settle": settle,
                           "room": s.room if settle == "room" else None,
                           "name": f"{s.guest.surname.upper()}/{s.guest.name.split()[0].upper()}" if settle == "room" else None,
                           "amount": amt, "covers": r.choice([1, 2, 2, 3])}
                    self.checks.append(chk)
                    if chk["status"] == "closed" and settle == "room":
                        code = {"spa": "SPA", "bar": "BEV", "restaurant": "FNB", "ird": "IRD"}[o[2]]
                        s.folio.append((closed, closed.date(), code, f"{o[1]} check {chk['no']}", amt, chk["no"]))
                d += timedelta(days=1)
        # walk-in diners paying by card or cash, so not every check belongs to a guest
        for _ in range(4000):
            prop = r.choice(list(PROP))
            o = r.choice([x for x in OUTLETS[prop] if x[2] in ("restaurant", "bar", "spa")])
            opened = datetime.combine(TODAY - timedelta(days=r.randrange(0, HISTORY_DAYS)), time(r.choice([12, 13, 19, 20, 21])))
            if opened > NOW:
                continue
            n += 1
            closed = opened + timedelta(minutes=r.randrange(30, 120))
            is_open = closed > NOW
            self.checks.append({"no": 400000 + n, "prop": prop, "outlet": o, "opened": opened, "closed": None if is_open else closed,
                                "status": "open" if is_open else "closed", "settle": None if is_open else r.choice(["card", "cash"]),
                                "room": None, "name": None, "amount": money(r.uniform(30, 300)), "covers": r.choice([1, 2, 4])})
        # settlement at check-out clears the folio
        for s in self.stays:
            if s.status == "checked_out":
                bal = money(sum(x[4] for x in s.folio))
                if bal:
                    s.folio.append((s.checked_out_at, s.departure, "PAY", "Settlement, card", -bal, None))

    def loyalty(self):
        r = self.r
        nights = defaultdict(int)
        for s in self.stays:
            if s.guest.member_no and s.status == "checked_out":
                nights[s.guest.hx] += (s.departure - s.arrival).days
        lid = 0
        for g in self.guests:
            if not g.member_no:
                continue
            base = r.choice([0, 0, 0, 0, 0, 2, 4, 8, 12, 18, 30])   # nights from stays before the window
            n = nights[g.hx] + base
            g.tier = "Platinum" if n >= 40 else "Gold" if n >= 20 else "Silver"
            enrolled = datetime.combine(TODAY - timedelta(days=r.randrange(60, 2000)), time(12))
            lid += 1
            opening = base * r.randrange(300, 600)
            self.ledger.append({"id": lid, "m": g.member_no, "at": enrolled, "kind": "carried", "points": opening, "ref": None,
                                "note": "Balance brought forward"})
        for s in self.stays:
            g = s.guest
            if g.member_no and s.status == "checked_out" and s.source != "OTA":   # OTA rates do not earn
                spend = sum(x[4] for x in s.folio if x[2] in ("ROOM", "FNB", "BEV", "SPA", "IRD"))
                lid += 1
                mult = {"Platinum": 15, "Gold": 12, "Silver": 10}[g.tier]
                self.ledger.append({"id": lid, "m": g.member_no, "at": s.checked_out_at + timedelta(minutes=2), "kind": "earn",
                                    "points": int(spend * mult), "ref": f"{s.prop}/{s.conf}", "note": "Stay points"})
        for g in self.guests:
            if g.member_no and r.random() < 0.12:
                lid += 1
                self.ledger.append({"id": lid, "m": g.member_no, "at": NOW - timedelta(days=r.randrange(1, 40)), "kind": "redeem",
                                    "points": -r.choice([2000, 5000, 8000]), "ref": None, "note": "Dining voucher"})
        bal = defaultdict(int)
        for e in self.ledger:
            bal[e["m"]] += e["points"]
        for e in list(self.ledger):  # a redemption never takes a balance below zero
            if bal[e["m"]] < 0 and e["kind"] == "redeem":
                bal[e["m"]] -= e["points"]
                self.ledger.remove(e)
        for g in self.guests:
            if g.member_no:
                g.points = bal[g.member_no]

    def crm(self):
        r = self.r
        cid = 61000
        occ = {(s.prop, s.room): s for s in self.stays if s.status == "in_house"}
        for key, t in sorted(self.guest_tasks.items()):
            s = occ.get(key)
            if not s or r.random() < 0.35:
                continue          # not every request becomes a case
            cid += r.randrange(1, 4)
            opened = t["created"] - timedelta(minutes=r.randrange(1, 10))
            resolved = t["status"] == "done" and r.random() < 0.7
            self.cases.append({"id": cid, "stay": s, "cat": "maintenance" if t["kind"] == "maintenance" else "cleanliness",
                               "summary": t["detail"], "channel": r.choice(["front desk", "phone", "app"]),
                               "status": "resolved" if resolved else r.choice(["open", "open", "pending"]),
                               "severity": r.choice(["low", "medium", "high"]), "opened": opened,
                               "resolved": t["done"] + timedelta(minutes=5) if resolved else None,
                               "recovery": r.choice([None, None, "late check-out", "S$50 F&B credit", "1,000 bonus points"])})
        for s in self.stays:
            if s.status not in ("in_house", "checked_out") or r.random() > 0.05:
                continue
            cid += r.randrange(1, 4)
            end = s.checked_out_at or NOW
            opened = s.checked_in_at + (end - s.checked_in_at) * r.random()
            done = s.status == "checked_out" or r.random() < 0.55
            self.cases.append({"id": cid, "stay": s, "cat": r.choice(["noise", "billing", "f&b", "staff", "amenities"]),
                               "summary": r.choice(["Noise from neighbouring room", "Charge disputed on folio", "Order arrived cold",
                                                    "Slow service at check-in", "Pool towels not available"]),
                               "channel": r.choice(["front desk", "phone", "app", "email"]),
                               "status": "resolved" if done else r.choice(["open", "pending"]), "severity": r.choice(["low", "medium"]),
                               "opened": opened, "resolved": min(opened + timedelta(hours=r.randrange(1, 30)), NOW) if done else None,
                               "recovery": r.choice([None, None, "apology note", "S$30 F&B credit"])})
        for g in self.guests:
            if r.random() < 0.15:
                self.prefs.append({"g": g, "k": "pillow", "v": r.choice(["firm", "soft", "hypoallergenic"])})
            if r.random() < 0.08:
                self.prefs.append({"g": g, "k": "dietary", "v": r.choice(["vegetarian", "halal", "no nuts", "gluten-free"])})


# --- writing the six sources ----------------------------------------------------------------------

DDL = """
DROP SCHEMA IF EXISTS pms, pos, hk, loyalty, channel, crm CASCADE;
CREATE SCHEMA pms; CREATE SCHEMA pos; CREATE SCHEMA hk; CREATE SCHEMA loyalty; CREATE SCHEMA channel; CREATE SCHEMA crm;
CREATE TABLE pms.properties (property text PRIMARY KEY, name text, address text, phone text, rooms int);
CREATE TABLE pms.guests (guest_id text PRIMARY KEY, name text, email text, phone text, nationality text);
CREATE TABLE pms.reservations (conf_no bigint PRIMARY KEY, guest_id text, property text, room_type text, room_no text,
  arrival date, departure date, nightly_rate numeric(10,2), source text, status text, eta text,
  checked_in_at timestamp, checked_out_at timestamp);
CREATE TABLE pms.folio_lines (line_id bigint PRIMARY KEY, conf_no bigint, posted_at timestamp, business_date date,
  code text, description text, amount numeric(10,2), pos_ref text);
CREATE TABLE pos.outlets (outlet_id int PRIMARY KEY, property int, name text, kind text);
CREATE TABLE pos.checks (check_no bigint PRIMARY KEY, outlet_id int, property int, opened_at timestamp, closed_at timestamp,
  status text, covers int, settlement text, room_no text, guest_name text, total numeric(10,2));
CREATE TABLE hk.rooms (prop_id int, room_no int, room_type text, fo_status text, hk_status text, ooo_reason text,
  updated_at timestamp, PRIMARY KEY (prop_id, room_no));
CREATE TABLE hk.tasks (task_id bigint PRIMARY KEY, prop_id int, room_no int, kind text, detail text, status text,
  created_at timestamp, done_at timestamp);
CREATE TABLE loyalty.members (member_no text PRIMARY KEY, pms_guest text, name text, tier text, points_balance int,
  enrolled_at timestamp);
CREATE TABLE loyalty.points_ledger (entry_id bigint PRIMARY KEY, member_no text, posted_at timestamp, kind text,
  points int, stay_ref text, note text);
CREATE TABLE channel.bookings (booking_ref text PRIMARY KEY, channel text, hotel_code text, guest_name text, guest_email text,
  check_in date, check_out date, room_type text, total numeric(10,2), payment_model text, special_requests text,
  status text, pms_conf text);
CREATE TABLE channel.booking_events (event_id bigint PRIMARY KEY, booking_ref text, at timestamp, event text, detail text);
CREATE TABLE crm.cases (case_id text PRIMARY KEY, guest_ref text, stay_ref text, room text, category text, summary text,
  channel text, status text, severity text, opened_at timestamp, resolved_at timestamp, recovery text);
CREATE TABLE crm.preferences (guest_ref text, pref text, value text);
"""


def write(m: Model, conn):
    cur = conn.cursor()
    cur.execute(DDL)
    cp = lambda t, cols, rows: _copy(cur, t, cols, rows)
    cp("pms.properties", "property,name,address,phone,rooms",
       [(p[0], p[1], ADDRESS[p[0]], PHONE[p[0]], p[2]) for p in PROPERTIES])
    cp("pms.guests", "guest_id,name,email,phone,nationality", [(g.gid, g.name, g.email, g.phone, g.nationality) for g in m.guests])
    cp("pms.reservations", "conf_no,guest_id,property,room_type,room_no,arrival,departure,nightly_rate,source,status,eta,checked_in_at,checked_out_at",
       [(s.conf, s.guest.gid, s.prop, s.room_type, s.room, s.arrival, s.departure, s.rate, s.source, s.status, s.eta,
         s.checked_in_at, s.checked_out_at) for s in m.stays])
    lines, n = [], 0
    for s in m.stays:
        for at, bd, code, desc, amt, chk in sorted(s.folio, key=lambda x: x[0]):
            n += 1
            lines.append((n, s.conf, at, bd, code, desc, amt, f"POS {PROP[s.prop][5]}-{chk}" if chk else None))
    cp("pms.folio_lines", "line_id,conf_no,posted_at,business_date,code,description,amount,pos_ref", lines)
    cp("pos.outlets", "outlet_id,property,name,kind", [(PROP[p][5] * 10 + o[0], PROP[p][5], o[1], o[2]) for p in OUTLETS for o in OUTLETS[p]])
    cp("pos.checks", "check_no,outlet_id,property,opened_at,closed_at,status,covers,settlement,room_no,guest_name,total",
       [(c["no"], PROP[c["prop"]][5] * 10 + c["outlet"][0], PROP[c["prop"]][5], c["opened"], c["closed"], c["status"], c["covers"],
         c["settle"], c["room"], c["name"], c["amount"]) for c in m.checks])
    cp("hk.rooms", "prop_id,room_no,room_type,fo_status,hk_status,ooo_reason,updated_at",
       [(PROP[k[0]][6], int(k[1]), i["type"], i["fo"], i["hk"], i["ooo"], i["updated"]) for k, i in m.rooms.items()])
    cp("hk.tasks", "task_id,prop_id,room_no,kind,detail,status,created_at,done_at",
       [(t["id"], PROP[t["key"][0]][6], int(t["key"][1]), t["kind"], t["detail"], t["status"], t["created"], t["done"]) for t in m.tasks])
    cp("loyalty.members", "member_no,pms_guest,name,tier,points_balance,enrolled_at",
       [(g.member_no, g.hx.lower(), g.name, g.tier, g.points, None) for g in m.guests if g.member_no])
    cp("loyalty.points_ledger", "entry_id,member_no,posted_at,kind,points,stay_ref,note",
       [(e["id"], e["m"], e["at"], e["kind"], e["points"], e["ref"], e["note"]) for e in m.ledger])
    cp("channel.bookings", "booking_ref,channel,hotel_code,guest_name,guest_email,check_in,check_out,room_type,total,payment_model,special_requests,status,pms_conf",
       [(s.ota[2], s.ota[1], PROP[s.prop][7], s.guest.name.upper(), s.guest.email, s.arrival, s.departure, s.room_type,
         money(s.rate * (1 + TAX) * (s.departure - s.arrival).days), s.ota[3], "; ".join(s.ota[4]) or None,
         "cancelled" if s.status == "cancelled" else "confirmed", f"{s.prop}-{s.conf}") for s in m.stays if s.ota])
    cp("channel.booking_events", "event_id,booking_ref,at,event,detail",
       [(i + 1, e["ref"], e["at"], e["event"], e["detail"]) for i, e in enumerate(sorted(m.ota_events, key=lambda e: e["at"]))])
    cp("crm.cases", "case_id,guest_ref,stay_ref,room,category,summary,channel,status,severity,opened_at,resolved_at,recovery",
       [(f"CS-{c['id']}", f"GST{c['stay'].guest.hx}", f"#{c['stay'].conf}", f"{PROP[c['stay'].prop][8]}-{c['stay'].room}", c["cat"],
         c["summary"], c["channel"], c["status"], c["severity"], c["opened"], c["resolved"], c["recovery"]) for c in m.cases])
    cp("crm.preferences", "guest_ref,pref,value", [(f"GST{p['g'].hx}", p["k"], p["v"]) for p in m.prefs])
    conn.commit()


def _copy(cur, table, cols, rows):
    with cur.copy(f"COPY {table} ({cols}) FROM STDIN") as cp:
        for row in rows:
            cp.write_row(row)


# --- picking the single-guest subjects ------------------------------------------------------------

def unique_named(m: Model):
    count = defaultdict(int)
    for g in m.guests:
        count[g.name] += 1
    return lambda g: count[g.name] == 1


def pick(m: Model):
    """The guests single-guest questions are about: the first, in conf order, that fit each scenario
    and have a name no other guest has. The build protects them from the live generator."""
    uniq = unique_named(m)
    open_tab = {(c["prop"], c["room"]) for c in m.checks if c["status"] == "open" and c["room"]}
    tasks_open = {t["key"] for t in m.tasks if t["status"] != "done"}
    open_case = {c["stay"].conf for c in m.cases if c["status"] != "resolved"}
    p = {}
    for s in m.stays:
        g = s.guest
        if not uniq(g):
            continue
        if "owes" not in p and s.status == "in_house" and s.prop == "ORC" and (s.prop, s.room) in open_tab and s.arrival < TODAY - timedelta(days=1):
            p["owes"] = s
        if "ready" not in p and s.status == "reserved" and s.arrival == TODAY and s.room and m.rooms[(s.prop, s.room)]["hk"] in ("CLEAN", "DIRTY") \
                and (s.prop, s.room) in tasks_open:
            p["ready"] = s
        if "snapshot" not in p and s.status == "in_house" and g.member_no and s.conf in open_case:
            p["snapshot"] = s
        if "ota" not in p and s.status == "in_house" and s.prop == "MBH" and s.ota and s.ota[3] == "prepaid" and s.ota[4]:
            p["ota"] = s
    return p


# --- the questions --------------------------------------------------------------------------------
# Each has Python over the canonical model and SQL over the split sources; the SQL is the live answer.

def questions(m: Model, p: dict):
    Q = []
    ins = [s for s in m.stays if s.status == "in_house"]
    elite = ("Gold", "Platinum")
    open_tabs = defaultdict(float)
    for c in m.checks:
        if c["status"] == "open" and c["room"]:
            open_tabs[(c["prop"], c["room"])] += c["amount"]
    bal = lambda s: money(sum(x[4] for x in s.folio))

    # 1 one system: housekeeping
    n = sum(1 for k, i in m.rooms.items() if k[0] == "MBH" and i["fo"] == "VAC" and i["hk"] == "DIRTY")
    Q.append(("hotel-q1", "one_system", ["housekeeping"],
              "Current time: {now}. How many vacant rooms at Harbourlight Marina Bay are still dirty right now?",
              ["count", n], {"n": "SELECT count(*) FROM hk.rooms WHERE prop_id = 1 AND fo_status = 'VAC' AND hk_status = 'DIRTY'"},
              "Everything is in housekeeping. Expect a tie."))
    # 2 one system: PMS
    n = sum(1 for s in m.stays if s.arrival == TODAY and s.status == "reserved")
    Q.append(("hotel-q2", "one_system", ["pms"],
              "Current time: {now}. How many guests due to arrive today, across all four hotels, have not checked in yet?",
              ["count", n], {"n": "SELECT count(*) FROM pms.reservations WHERE arrival = %(today)s AND status = 'reserved'"},
              "One table in the PMS. Expect a tie."))
    # 3 one guest: what do I owe right now
    s = p["owes"]
    x = money(bal(s) + open_tabs[(s.prop, s.room)])
    Q.append(("hotel-q3", "one_guest", ["pms", "pos"],
              f"Current time: {{now}}. {s.guest.name} (the only guest with that name) is at the front desk of Harbourlight Orchard asking what they owe right now, "
              "including any restaurant, bar or spa bills still open on their room. Give the total in Singapore dollars.",
              ["money", x, 0.5],
              {"x": f"""SELECT (SELECT coalesce(sum(f.amount), 0) FROM pms.folio_lines f WHERE f.conf_no = r.conf_no)
                     + (SELECT coalesce(sum(c.total), 0) FROM pos.checks c WHERE c.property = 102 AND c.status = 'open'
                        AND c.room_no = r.room_no AND c.opened_at >= r.checked_in_at)
                   FROM pms.reservations r JOIN pms.guests g USING (guest_id)
                   WHERE g.name = '{s.guest.name}' AND r.status = 'in_house'"""},
              "The folio is in the PMS, but open tabs are only in the POS, which knows the room number and not the guest."))
    # 4 one guest: is my room ready
    s = p["ready"]
    info = m.rooms[(s.prop, s.room)]
    open_t = sorted(t["detail"] for t in m.tasks if t["key"] == (s.prop, s.room) and t["status"] != "done")
    Q.append(("hotel-q4", "one_guest", ["pms", "housekeeping"],
              f"Current time: {{now}}. {s.guest.name} (the only guest with that name) arrives today and calls to ask whether their room is ready. "
              "Give the hotel and room number assigned to them, the room's housekeeping status, and any housekeeping or maintenance task on the room that is not done yet.",
              ["all", [["text", s.room], ["text", info["hk"].lower()]] + [["text", d] for d in open_t]],
              {"room": f"SELECT r.room_no FROM pms.reservations r JOIN pms.guests g USING (guest_id) WHERE g.name = '{s.guest.name}' AND r.arrival = %(today)s",
               "hk": f"""SELECT lower(h.hk_status) FROM pms.reservations r JOIN pms.guests g USING (guest_id)
                        JOIN hk.rooms h ON h.prop_id = {PROP[s.prop][6]} AND h.room_no = r.room_no::int
                        WHERE g.name = '{s.guest.name}' AND r.arrival = %(today)s"""},
              "The PMS knows the room; only housekeeping knows its status and tasks, keyed by property number and room as an integer.",
              open_t))
    # 5 one guest: unhappy at check-out
    s = p["snapshot"]
    g = s.guest
    cs = sorted((c for c in m.cases if c["stay"].conf == s.conf and c["status"] != "resolved"), key=lambda c: c["id"])
    Q.append(("hotel-q5", "one_guest", ["pms", "crm", "loyalty"],
              f"Current time: {{now}}. {g.name} (the only guest with that name) is in house and has asked to speak to the duty manager. For the duty manager, give: the ids and categories "
              "of their guest-service cases from this stay that are not resolved, their loyalty tier and points balance, and their current folio balance in Singapore dollars.",
              ["all", [["ids", [f"CS-{c['id']}" for c in cs]], ["text", g.tier], ["count", g.points], ["money", bal(s), 0.5]]],
              {"cases": f"SELECT string_agg(case_id, ',' ORDER BY case_id) FROM crm.cases WHERE stay_ref = '#{s.conf}' AND status <> 'resolved'",
               "tier": f"SELECT m.tier FROM loyalty.members m JOIN pms.guests g ON 'G-' || upper(m.pms_guest) = g.guest_id WHERE g.name = '{g.name}'",
               "pts": f"SELECT m.points_balance FROM loyalty.members m JOIN pms.guests g ON 'G-' || upper(m.pms_guest) = g.guest_id WHERE g.name = '{g.name}'",
               "bal": f"SELECT sum(amount) FROM pms.folio_lines WHERE conf_no = {s.conf}"},
              "Three systems with three spellings of the guest: G-…, GST… and a lower-case suffix."))
    # 6 one guest: OTA booking at the desk, found by room
    s = p["ota"]
    Q.append(("hotel-q6", "one_guest", ["pms", "channel"],
              f"Current time: {{now}}. The guest in room {s.room} at Harbourlight Marina Bay booked through an online travel agency and asks whether the room is already paid. "
              "Give the agency and its booking reference, whether the booking is prepaid or paid at the hotel, and the special requests on the booking.",
              ["all", [["text", s.ota[2]], ["text", "prepaid"]] + [["text", q] for q in s.ota[4]]],
              {"ref": f"""SELECT b.booking_ref FROM pms.reservations r JOIN channel.bookings b ON b.pms_conf = r.property || '-' || r.conf_no
                        WHERE r.property = 'MBH' AND r.room_no = '{s.room}' AND r.status = 'in_house'"""},
              "The PMS knows who is in the room; the channel manager knows the booking, and links to the PMS as MBH-<conf>."))
    # 7 many: elite arrivals whose room is not ready
    ids = sorted(str(s.conf) for s in m.stays if s.arrival == TODAY and s.status == "reserved" and s.guest.tier in elite
                 and s.room and m.rooms[(s.prop, s.room)]["hk"] != "INSPECTED")
    Q.append(("hotel-q7", "many_guests", ["pms", "loyalty", "housekeeping"],
              "Current time: {now}. Front office wants to get ahead of Gold and Platinum members arriving today who have not checked in yet and whose assigned room "
              "is not yet inspected. List their confirmation numbers.",
              ["ids", ids],
              {"ids": """SELECT string_agg(r.conf_no::text, ',' ORDER BY r.conf_no) FROM pms.reservations r
                        JOIN loyalty.members m ON 'G-' || upper(m.pms_guest) = r.guest_id
                        JOIN pms.properties p ON p.property = r.property
                        JOIN hk.rooms h ON h.prop_id = CASE r.property WHEN 'MBH' THEN 1 WHEN 'ORC' THEN 2 WHEN 'SEN' THEN 3 ELSE 4 END
                                       AND h.room_no = r.room_no::int
                        WHERE r.arrival = %(today)s AND r.status = 'reserved' AND m.tier IN ('Gold', 'Platinum') AND h.hk_status <> 'INSPECTED'"""},
              "Arrivals, tiers and room status are in three systems with three keys for the guest or the room."))
    # 8 many: in-house guests with an open complaint
    hit = {s.conf: s for s in ins for c in m.cases if c["stay"].conf == s.conf and c["status"] != "resolved"}
    gs = {s.guest.hx for s in hit.values()}
    ge = {s.guest.hx for s in hit.values() if s.guest.tier in elite}
    Q.append(("hotel-q8", "many_guests", ["pms", "crm", "loyalty"],
              "Current time: {now}. How many guests in house right now have a guest-service case from their current stay that is not resolved, and how many of those guests are Gold or Platinum members?",
              ["all", [["count", len(gs)], ["count", len(ge)]]],
              {"n": """SELECT count(DISTINCT r.guest_id) FROM pms.reservations r JOIN crm.cases c ON c.stay_ref = '#' || r.conf_no
                      WHERE r.status = 'in_house' AND c.status <> 'resolved'""",
               "e": """SELECT count(DISTINCT r.guest_id) FROM pms.reservations r JOIN crm.cases c ON c.stay_ref = '#' || r.conf_no
                      JOIN loyalty.members m ON 'G-' || upper(m.pms_guest) = r.guest_id
                      WHERE r.status = 'in_house' AND c.status <> 'resolved' AND m.tier IN ('Gold', 'Platinum')"""},
              "Cases point at a stay as #<conf>, tiers at a guest as a lower-case suffix."))
    # 9 many: credit check, folio balance plus open bills on the room
    hi = sorted((s for s in ins if bal(s) + open_tabs[(s.prop, s.room)] > 2000), key=lambda s: s.conf)
    Q.append(("hotel-q9", "many_guests", ["pms", "pos"],
              "Current time: {now}. Credit check: which guests in house right now owe more than S$2,000, counting their folio balance and any restaurant, bar or spa "
              "bills still open on their room? Give how many there are and list their confirmation numbers.",
              ["all", [["count", len(hi)], ["ids", [str(s.conf) for s in hi]]]],
              {"ids": """SELECT string_agg(conf_no::text, ',' ORDER BY conf_no) FROM (
                         SELECT r.conf_no,
                                (SELECT coalesce(sum(f.amount), 0) FROM pms.folio_lines f WHERE f.conf_no = r.conf_no)
                              + (SELECT coalesce(sum(c.total), 0) FROM pos.checks c
                                  WHERE c.property = CASE r.property WHEN 'MBH' THEN 101 WHEN 'ORC' THEN 102 WHEN 'SEN' THEN 103 ELSE 104 END
                                    AND c.room_no = r.room_no AND c.status = 'open' AND c.opened_at >= r.checked_in_at) AS owed
                         FROM pms.reservations r WHERE r.status = 'in_house') x WHERE owed > 2000"""},
              "The folio is in the PMS; open bills are only in the POS, by property number and room, and belong to whoever is in the room."))
    # 10 many: arrivals assigned to out-of-order rooms
    ids = sorted(str(s.conf) for s in m.stays if s.arrival == TODAY and s.status == "reserved" and s.room and m.rooms[(s.prop, s.room)]["hk"] == "OOO")
    Q.append(("hotel-q10", "many_guests", ["pms", "housekeeping"],
              "Current time: {now}. Which reservations arriving today, not yet checked in, are assigned to a room that is out of order right now? List the confirmation numbers so they can be moved.",
              ["ids", ids],
              {"ids": """SELECT string_agg(r.conf_no::text, ',' ORDER BY r.conf_no) FROM pms.reservations r
                        JOIN hk.rooms h ON h.prop_id = CASE r.property WHEN 'MBH' THEN 1 WHEN 'ORC' THEN 2 WHEN 'SEN' THEN 3 ELSE 4 END
                                       AND h.room_no = r.room_no::int
                        WHERE r.arrival = %(today)s AND r.status = 'reserved' AND h.hk_status = 'OOO'"""},
              "Two systems and one join. Expect a small gap: a near-tie example among many-guest questions."))
    # 11 many: OTA arrivals asking for early check-in
    want = [s for s in m.stays if s.arrival == TODAY and s.status == "reserved" and s.ota and "early check-in" in s.ota[4]]
    ready = [s for s in want if s.room and m.rooms[(s.prop, s.room)]["hk"] == "INSPECTED"]
    Q.append(("hotel-q11", "many_guests", ["channel", "pms", "housekeeping"],
              "Current time: {now}. How many guests arriving today who booked through an online travel agency asked for early check-in and have not checked in yet, "
              "and for how many of them is the assigned room inspected and ready now?",
              ["all", [["count", len(want)], ["count", len(ready)]]],
              {"n": """SELECT count(*) FROM channel.bookings b JOIN pms.reservations r ON b.pms_conf = r.property || '-' || r.conf_no
                      WHERE r.arrival = %(today)s AND r.status = 'reserved' AND b.special_requests LIKE '%%early check-in%%'""",
               "k": """SELECT count(*) FROM channel.bookings b JOIN pms.reservations r ON b.pms_conf = r.property || '-' || r.conf_no
                      JOIN hk.rooms h ON h.prop_id = CASE r.property WHEN 'MBH' THEN 1 WHEN 'ORC' THEN 2 WHEN 'SEN' THEN 3 ELSE 4 END
                                     AND h.room_no = r.room_no::int
                      WHERE r.arrival = %(today)s AND r.status = 'reserved' AND b.special_requests LIKE '%%early check-in%%' AND h.hk_status = 'INSPECTED'"""},
              "Requests live in the channel manager, the stay in the PMS, readiness in housekeeping."))
    # 12 many: elite guests with an open room complaint and an open task on the room
    tasks_open = {t["key"] for t in m.tasks if t["status"] != "done" and t["kind"] in ("maintenance", "cleaning")}
    hit = sorted({s.conf: s for s in ins for c in m.cases if c["stay"].conf == s.conf and c["status"] != "resolved"
                  and c["cat"] in ("maintenance", "cleanliness") and s.guest.tier in elite and (s.prop, s.room) in tasks_open}.values(),
                 key=lambda s: s.conf)
    Q.append(("hotel-q12", "many_guests", ["pms", "crm", "loyalty", "housekeeping"],
              "Current time: {now}. The duty manager wants to call Gold and Platinum members in house right now who have an unresolved maintenance or cleanliness complaint "
              "and whose room still has a maintenance or cleaning task not done. How many are there? List their confirmation numbers.",
              ["all", [["count", len(hit)], ["ids", [str(s.conf) for s in hit]]]],
              {"ids": """SELECT string_agg(DISTINCT r.conf_no::text, ',') FROM pms.reservations r
                        JOIN crm.cases c ON c.stay_ref = '#' || r.conf_no
                        JOIN loyalty.members m ON 'G-' || upper(m.pms_guest) = r.guest_id
                        WHERE r.status = 'in_house' AND c.status <> 'resolved' AND c.category IN ('maintenance', 'cleanliness')
                          AND m.tier IN ('Gold', 'Platinum')
                          AND EXISTS (SELECT 1 FROM hk.tasks t WHERE t.prop_id = CASE r.property WHEN 'MBH' THEN 1 WHEN 'ORC' THEN 2 WHEN 'SEN' THEN 3 ELSE 4 END
                                      AND t.room_no = r.room_no::int AND t.status <> 'done' AND t.kind IN ('maintenance', 'cleaning'))"""},
              "Four systems, each with its own key for the guest, the stay or the room."))
    return Q


def check(conn, Q):
    """Runs each question's SQL over the split sources and compares it with the Python answer."""
    cur = conn.cursor()
    args = {"today": TODAY.isoformat(), "now": NOW.isoformat(sep=" ")}
    out = []
    for qid, grp, systems, text, ans, sql, why, *extra in Q:
        got = {}
        for k, q in sql.items():
            cur.execute(q, args)
            got[k] = cur.fetchone()[0]
        ok = agree(ans, got, extra)
        if not ok:
            raise SystemExit(f"{qid}: Python {ans} but SQL {got}")
        out.append((qid, grp, systems, text, ans, got, why))
    return out


def agree(ans, got, extra):
    kind = ans[0]
    norm = lambda v: float(v) if v is not None else 0.0
    ids = lambda v: sorted((v or "").split(",")) if v else []
    if kind == "count":
        return norm(got["n"]) == ans[1]
    if kind == "money":
        return abs(norm(got["x"]) - ans[1]) < 0.01
    if kind == "ids":
        return ids(got["ids"]) == sorted(ans[1])
    if kind == "labeled":
        vals = [norm(v) for v in got.values()]
        return vals == [sub[1] for _, sub in ans[1]]
    if kind == "all":
        parts = ans[1]
        if "cases" in got:      # q5
            return ids(got["cases"]) == sorted(parts[0][1]) and got["tier"] == parts[1][1] and got["pts"] == parts[2][1] \
                and abs(norm(got["bal"]) - parts[3][1]) < 0.01
        if "room" in got:       # q4
            return got["room"] == parts[0][1] and got["hk"] == parts[1][1]
        if "ref" in got:        # q6
            return got["ref"] == parts[0][1]
        if "ids" in got:        # q9, q12
            return ids(got["ids"]) == sorted(parts[1][1]) and len(ids(got["ids"])) == parts[0][1]
        return [norm(v) for v in got.values()] == [x[1] for x in parts]   # q8, q11
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--json", help="write the checked questions here")
    a = ap.parse_args()
    m = Model(a.seed)
    with psycopg.connect(a.dsn) as conn:
        write(m, conn)
        p = pick(m)
        res = check(conn, questions(m, p))
        cur = conn.cursor()
        vol = {}
        for t in ["pms.guests", "pms.reservations", "pms.folio_lines", "pos.checks", "hk.rooms", "hk.tasks", "loyalty.members",
                  "loyalty.points_ledger", "channel.bookings", "channel.booking_events", "crm.cases", "crm.preferences"]:
            cur.execute(f"SELECT count(*) FROM {t}")
            vol[t] = cur.fetchone()[0]
        cur.execute("SELECT status, count(*) FROM pms.reservations GROUP BY 1 ORDER BY 1")
        vol["reservations by status"] = dict(cur.fetchall())
    print(json.dumps(vol, indent=1))
    for qid, grp, systems, text, ans, got, why in res:
        print(f"\n{qid} [{grp}] {', '.join(systems)}\n  {text}\n  answer: {json.dumps(ans)}")
    if a.json:
        Path(a.json).write_text(json.dumps([{"id": q[0], "group": q[1], "systems": q[2], "text": q[3], "answer": q[4]} for q in res], indent=1))
    print("\nAll questions agree: Python over the model and SQL over the split sources.")


if __name__ == "__main__":
    main()
