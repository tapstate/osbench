"""Singapore localisation of the published bank data (banksrc), applied once by scripts/localize.py.

The dataset is an Indian retail bank. This rewrites what a Singapore visitor would find foreign,
and leaves alone everything the agents, Tapstate's pipelines and the generator join on:

  kept      customer, account, card, loan, policy, mandate and request ids; every key format
            (CUST_ / CUST- / lower-case suffix / OURB: suffix / <code>/<account> / account_no as an
            integer); dates; statuses; segments; the relations between rows
  names     every person name (customers, account holders, nominees) gets a Singapore name; the
            same old name always gets the same new one, and distinct names stay distinct
  places    26 Indian cities become 26 Singapore towns, states become regions, addresses become
            HDB, condo or landed addresses with 6-digit postal codes, "<city> Main Branch" becomes
            "<town> Branch", IFSC codes become bank-branch codes (7391-0NN)
  contact   phones become +65 mobile numbers, e-mail local parts follow the new name
  money     INR becomes SGD, scaled to Singapore price levels rather than the exchange rate (about
            62 rupees to the dollar would make a typical salary S$1,200): one factor for everyday
            money so every account still adds up, one for loans, one for insurance (FACTORS)
  terms     UPI, NEFT, IMPS and RTGS become PayNow, GIRO, FAST and MEPS; ENACH and UPI_AUTOPAY
            mandates become GIRO and PAYNOW_AUTOPAY; RuPay cards become NETS; gold loans become
            renovation loans; EMI becomes instalment; lakh amounts in offers become dollars

Everything is deterministic (seeded hashes of the old values), so a rerun on the same baseline gives
the same result. The pure functions here are tested on their own; scripts/localize.py does the I/O.
"""
from __future__ import annotations

import hashlib
import re
from decimal import ROUND_HALF_UP, Decimal

VERSION = "sg-1"

# Scale factors from rupees to Singapore dollars, by kind of money. The everyday factor puts the
# median monthly income (Rs 74,550) near S$5,600 and the median balance (Rs 3.2 lakh) near S$24,000.
FACTORS = {"everyday": Decimal("0.075"), "loan": Decimal("0.1"), "insurance": Decimal("0.25")}

# column -> (factor kind, rounding step in dollars)
MONEY = {
    ("cbs", "customers"): {"monthly_income": ("everyday", 10)},
    ("cbs", "accounts"): {"available_balance": ("everyday", "0.01"), "hold_amount": ("everyday", "0.01")},
    ("cbs", "transactions"): {"amount": ("everyday", "0.01"), "balance_after": ("everyday", "0.01")},
    ("cbs", "deposits"): {"principal": ("everyday", "0.01"), "maturity_amount": ("everyday", "0.01"),
                          "monthly_installment": ("everyday", "0.01"), "total_deposited": ("everyday", "0.01")},
    ("cards", "cards"): {"credit_limit": ("everyday", "0.01"), "available_limit": ("everyday", "0.01")},
    ("cards", "card_controls"): {"daily_limit": ("everyday", 50)},
    ("payments", "mandates"): {"amount": ("everyday", 1)},
    ("lending", "loans"): {"outstanding": ("loan", "0.01"), "emi": ("loan", "0.01")},
    ("insurance", "policies"): {"sum_assured": ("insurance", 1000), "premium": ("insurance", "0.01")},
}

CHANNELS = {"upi": "paynow", "neft": "giro", "imps": "fast", "rtgs": "meps"}
MANDATE_TYPES = {"ENACH": "GIRO", "UPI_AUTOPAY": "PAYNOW_AUTOPAY"}
NETWORKS = {"RUPAY": "NETS"}
LOAN_TYPES = {"gold_loan": "renovation_loan"}
PAYEES = {"SIP - Mutual Fund": "RSP - Unit Trust", "Electricity Autopay": "SP Utilities"}
BANK_CODE = "7391"

# Singapore towns with their postal sector (first two digits) and region, assigned to the Indian
# cities in order of size so the busiest city becomes the busiest town.
TOWNS = [
    ("Tampines", "52", "East"), ("Woodlands", "73", "North"), ("Jurong West", "64", "West"),
    ("Sengkang", "54", "North-East"), ("Bedok", "46", "East"), ("Hougang", "53", "North-East"),
    ("Yishun", "76", "North"), ("Ang Mo Kio", "56", "North-East"), ("Bukit Batok", "65", "West"),
    ("Punggol", "82", "North-East"), ("Choa Chu Kang", "68", "West"), ("Toa Payoh", "31", "Central"),
    ("Pasir Ris", "51", "East"), ("Bukit Merah", "15", "Central"), ("Clementi", "12", "West"),
    ("Serangoon", "55", "North-East"), ("Queenstown", "14", "Central"), ("Bishan", "57", "Central"),
    ("Jurong East", "60", "West"), ("Kallang", "33", "Central"), ("Geylang", "38", "Central"),
    ("Sembawang", "75", "North"), ("Marine Parade", "44", "Central"), ("Bukit Timah", "58", "Central"),
    ("Novena", "30", "Central"), ("Tanglin", "24", "Central"),
]

CONDOS = ["The Tembusu", "Parc Esta", "Treasure Crest", "The Florence Residences", "Kingsford Waterbay",
          "Rivière Residences", "The Sail", "Lakeville", "Seaside Residences", "Botanique at Bartley"]
ROADS = ["Holland Road", "Upper Thomson Road", "East Coast Road", "Bukit Timah Road", "Dunearn Road",
         "Siglap Road", "Jalan Kembangan", "Sunset Way", "Jalan Bunga Raya", "Chancery Lane"]

# --- names ---------------------------------------------------------------------------------------

CN_SURNAMES = ["Tan", "Lim", "Lee", "Ng", "Ong", "Wong", "Goh", "Chua", "Chan", "Koh", "Teo", "Ang", "Yeo",
               "Tay", "Ho", "Low", "Toh", "Sim", "Chong", "Chia", "Seah", "Foo", "Leong", "Lau", "Quek", "Heng",
               "Phua", "Kwek", "Loh", "Poh", "Soh", "Yap"]
CN_MALE = ["Wei Ming", "Jun Jie", "Kai Wen", "Zhi Hao", "Jian Hong", "Wei Jie", "Boon Kiat", "Kok Leong",
           "Chee Keong", "Yong Sheng", "Jia Wei", "Zhen Yu", "Kian Seng", "Hock Lai", "Eng Soon", "Meng Hui",
           "Teck Seng", "Wen Hao", "Yi Xuan", "Chin Huat", "Siew Kong", "Han Wei", "Jun Hao", "Guo Liang"]
CN_FEMALE = ["Hui Min", "Mei Ling", "Xin Yi", "Jia Hui", "Shu Fen", "Li Ting", "Pei Shan", "Siew Lan",
             "Wan Ting", "Hui Ling", "Yan Ling", "Su Ying", "Bee Leng", "Mei Xuan", "Kai Xin", "Shi Min",
             "Ai Ling", "Siok Hoon", "Jing Yi", "Hui Xian", "Lay Kheng", "Xiu Ling", "Qian Hui", "Pei Ying"]
EN_MALE = ["Jason", "Daniel", "Ryan", "Marcus", "Benjamin", "Kelvin", "Darren", "Bryan", "Gabriel", "Nicholas",
           "Alvin", "Desmond", "Eugene", "Gerald", "Jonathan", "Terence", "Winston", "Raymond"]
EN_FEMALE = ["Rachel", "Michelle", "Jasmine", "Grace", "Joanne", "Cheryl", "Vivian", "Sharon", "Charmaine",
             "Amanda", "Germaine", "Felicia", "Natalie", "Jocelyn", "Valerie", "Serene", "Audrey", "Clara"]
MY_MALE = ["Muhammad Hafiz", "Ahmad Faizal", "Mohamed Rizal", "Nur Hakim", "Muhammad Irfan", "Syed Azman",
           "Khairul Anwar", "Muhammad Firdaus", "Hairul Nizam", "Zulkifli", "Mohammad Haikal", "Amirul Hakim",
           "Shahrul Nizam", "Iskandar"]
MY_FEMALE = ["Nur Aisyah", "Siti Nurhaliza", "Nurul Huda", "Farah Diana", "Siti Aminah", "Nur Syafiqah",
             "Aishah", "Noraini", "Zarina", "Nur Hidayah", "Siti Khadijah", "Nurul Ain", "Syahirah", "Liyana"]
MY_FATHERS = ["Rahman", "Ismail", "Hassan", "Osman", "Yusof", "Salleh", "Abdullah", "Ibrahim", "Aziz", "Hamid",
              "Jamal", "Latiff", "Kassim", "Mohamed"]
IN_MALE = ["Rajesh", "Suresh", "Arun", "Vikram", "Ganesh", "Prakash", "Ravi", "Karthik", "Sivakumar", "Dinesh",
           "Muthu", "Naveen", "Vijay", "Ramesh"]
IN_FEMALE = ["Priya", "Kavitha", "Deepa", "Lakshmi", "Meena", "Revathi", "Anitha", "Shalini", "Divya", "Nirmala",
             "Vasanthi", "Malathi", "Sangeetha", "Usha"]
IN_FATHERS = ["Raman", "Krishnan", "Subramaniam", "Pillai", "Nair", "Govindasamy", "Rajoo", "Maniam", "Chandran",
              "Muthusamy", "Ramasamy", "Selvaraj", "Kannan", "Arumugam"]
EU_MALE = ["Adrian", "Mark", "Peter", "Christopher", "Matthew", "Andrew"]
EU_FEMALE = ["Melissa", "Joanna", "Claire", "Sarah", "Andrea", "Natasha"]
EU_SURNAMES = ["de Souza", "Pereira", "Rodrigues", "Fernandez", "D'Cruz", "Oliveiro", "Monteiro", "Sequeira",
               "de Silva", "Theseira", "Shepherdson", "Westerhout"]

# Indian first names that end in a vowel but are male, for guessing a nominee's gender.
_MALE_ENDINGS_EXCEPT = {"krishna", "aditya", "surya", "rama", "shiva", "siva", "chaitanya", "abhishek",
                        "ravi", "hari", "mani", "bala", "raja", "jishnu", "vishnu", "sai", "anna", "appa",
                        "chandra", "narayana", "venkata", "ramana", "dr."}


def h(*parts: str) -> int:
    return int(hashlib.sha256("|".join((VERSION,) + parts).encode()).hexdigest()[:12], 16)


def guess_gender(name: str) -> str:
    first = name.replace("Dr. ", "").split()[0].lower().strip(".")
    if first in _MALE_ENDINGS_EXCEPT:
        return "male"
    return "female" if first.endswith(("a", "i", "ee", "ya", "mi", "ni")) else "male"


def _candidate(seed: int, gender: str) -> str:
    male = gender == "male"
    r = seed % 100
    s = seed // 100
    if r < 74:                                    # Chinese, surname first, sometimes with an English name
        sur = CN_SURNAMES[s % len(CN_SURNAMES)]
        given = (CN_MALE if male else CN_FEMALE)[(s // 32) % 24]
        if (s // 768) % 5 < 2:
            en = (EN_MALE if male else EN_FEMALE)[(s // 3840) % 18]
            return f"{en} {sur} {given}"
        return f"{sur} {given}"
    if r < 87:                                    # Malay
        given = (MY_MALE if male else MY_FEMALE)[s % 14]
        return f"{given} {'bin' if male else 'binte'} {MY_FATHERS[(s // 14) % 14]}"
    if r < 96:                                    # Indian Singaporean
        given = (IN_MALE if male else IN_FEMALE)[s % 14]
        return f"{given} {'s/o' if male else 'd/o'} {IN_FATHERS[(s // 14) % 14]}"
    return f"{(EU_MALE if male else EU_FEMALE)[s % 6]} {EU_SURNAMES[(s // 6) % 12]}"


def name_map(names: dict[str, str]) -> dict[str, str]:
    """{old name: gender} -> {old name: new name}, one-to-one, the same on every run."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for old in sorted(names):
        if old.strip() in ("", "—", "-"):
            out[old] = old
            continue
        doctor = old.startswith("Dr. ")
        base = old[4:] if doctor else old
        i = 0
        while True:
            new = _candidate(h("name", base, str(i)), names[old])
            if doctor:
                new = "Dr. " + new
            if new not in used:
                break
            i += 1
        used.add(new)
        out[old] = new
    return out


# --- places and contacts -----------------------------------------------------------------------

def town_map(city_counts: dict[str, int]) -> dict[str, tuple[str, str, str]]:
    """{Indian city: rows} -> {Indian city: (town, postal sector, region)}, biggest first."""
    cities = sorted(city_counts, key=lambda c: (-city_counts[c], c))
    if len(cities) > len(TOWNS):
        raise ValueError(f"{len(cities)} cities but only {len(TOWNS)} towns")
    return {c: TOWNS[i] for i, c in enumerate(cities)}


def address(customer_id: str, town: tuple[str, str, str], income_rank: float) -> tuple[str, str, str]:
    """(line1, line2, postal code). The top tenth by income lives landed or in a condo, the rest in HDB."""
    name, sector, _ = town
    x = h("addr", customer_id)
    postal = f"{sector}{x % 10000:04d}"
    floor, unit = 2 + x % 18, 10 + (x // 18) % 90
    if income_rank >= 0.95:
        return f"{1 + x % 80} {ROADS[(x // 80) % len(ROADS)]}", f"Singapore {postal}", postal
    if income_rank >= 0.85:
        return (f"{1 + x % 30} {ROADS[(x // 30) % len(ROADS)]}, #{floor:02d}-{unit:02d}, {CONDOS[(x // 7) % len(CONDOS)]}",
                f"Singapore {postal}", postal)
    blk = 100 + x % 800
    street = f"{name} {'Avenue' if x % 2 else 'Street'} {1 + (x // 2) % 9}"
    return f"Blk {blk} {street}, #{floor:02d}-{unit:02d}", f"Singapore {postal}", postal


def phone(old: str) -> str:
    x = h("phone", old)
    return f"+65 {8 + x % 2}{(x // 2) % 1000:03d} {(x // 2000) % 10000:04d}"


def email(old: str, new_name: str) -> str:
    local, _, domain = old.partition("@")
    base = re.sub(r"\b(bin|binte|s/o|d/o)\b", " ", new_name.replace("Dr. ", ""))
    parts = [p for p in re.sub(r"[^a-z ]", "", base.lower()).split() if p]
    local = ".".join(parts[:2]) + (str(h("mail", old) % 90 + 10) if len(parts) else "")
    if domain.endswith(".co.in"):
        domain = domain[: -len(".co.in")] + ".com.sg"
    elif domain.endswith(".in"):
        domain = domain[: -len(".in")] + ".sg"
    return f"{local}@{domain}" if domain else old


def branch_code(ifsc: str, index: int) -> str:
    return f"{BANK_CODE}-{index + 1:03d}"


# --- money and text ------------------------------------------------------------------------------

def scale(v, kind: str, step) -> Decimal | int | float | None:
    if v is None:
        return None
    x = Decimal(str(v)) * FACTORS[kind]
    st = Decimal(str(step))
    r = (x / st).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * st
    if isinstance(v, int) and not isinstance(v, bool):
        return int(r)
    if isinstance(v, float):
        return float(r)
    return r.quantize(Decimal("0.01")) if st < 1 else r


def sgd(x: Decimal) -> str:
    x = Decimal(x)
    if x == x.to_integral_value():
        return f"S${int(x):,}"
    return f"S${x:,.2f}"


_RUPEE = re.compile(r"(?:₹|Rs\.?|INR)\s?(\d+(?:,\d{2,3})*(?:\.\d+)?)(?:\s*(lakhs?|lacs?|crores?|cr|l)\b)?", re.I)


def _rupees_to_sgd(m: re.Match) -> str:
    v = Decimal(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    if unit.startswith(("lakh", "lac")) or unit == "l":
        v *= 100000
    elif unit.startswith("cr"):
        v *= 10000000
    v = (v * FACTORS["everyday"])
    step = Decimal(1000) if v >= 10000 else Decimal(50) if v >= 1000 else Decimal(1)
    return sgd((v / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step)


WORDS = [
    (r"\bUPI AutoPay\b", "PayNow AutoPay"), (r"\bUPI\b", "PayNow"), (r"\bNEFT\b", "GIRO"), (r"\bIMPS\b", "FAST"),
    (r"\bRTGS\b", "MEPS"), (r"\bNACH\b", "GIRO"), (r"\beNACH\b", "GIRO"), (r"\bENACH\b", "GIRO"),
    (r"\bRupay\b", "NETS"), (r"\bRuPay\b", "NETS"), (r"\bRUPAY\b", "NETS"), (r"\bEMI\b", "instalment"),
    (r"\bEMIs\b", "instalments"), (r"\bPvt\.? Ltd\.?", "Pte. Ltd."), (r"\bKCC\b", "credit card"),
    (r"\bSIP\b", "RSP"), (r"\bgold loan\b", "renovation loan"), (r"\bGold Loan\b", "Renovation Loan"),
    (r"\bPAN card\b", "NRIC"), (r"\bAadhaar\b", "NRIC"),
    # Indian brands and utilities that turn up in transaction descriptions
    (r"\b(?:KSEB|BESCOM|MSEDCL|MSEB|TNEB|BSES|TPDDL|CESC|UPPCL)\b", "SP Group"), (r"\b(?:Jio|Airtel)\b", "Singtel"),
    (r"\b(?:BSNL|Vodafone Idea|Vi)\b", "StarHub"), (r"\b(?:Paytm|PhonePe)\b", "PayLah!"), (r"\bGPay\b", "PayNow"),
    (r"\bSwiggy\b", "GrabFood"), (r"\bZomato\b", "foodpanda"), (r"\bFlipkart\b", "Lazada"), (r"\bMyntra\b", "Zalora"),
    (r"\bBigBasket\b", "RedMart"), (r"\bIRCTC\b", "SimplyGo"), (r"\bOla\b", "Grab"), (r"\bLIC\b", "Great Eastern"),
    (r"\bDTH\b", "Cable TV"), (r"\bFASTag\b", "ERP"), (r"\bBharat Griha Raksha\b", "HomeShield"),
]


_LOCALITY = re.compile(r"\b(?:[A-Z][A-Za-z]+ ){1,3}(?:Nagar|Puram|Layout|Vihar|Colony)\b")


def text(s: str | None, places: dict[str, str]) -> str | None:
    """Rupee amounts to dollars, Indian payment and product terms to Singapore ones, places to towns."""
    if not s:
        return s
    out = _RUPEE.sub(_rupees_to_sgd, s)
    for pat, rep in WORDS:
        out = re.sub(pat, rep, out)
    # The source data uses the invented locality "Vanita Mitra Nagar" where a real name would say India
    # ("Deloitte Vanita Mitra Nagar"); other "<name> Nagar" and "<name> Layout" localities become towns.
    out = re.sub(r"\bVanita Mitra Nagar\b", "Singapore", out)
    out = _LOCALITY.sub(lambda m: TOWNS[h("locality", m.group(0)) % len(TOWNS)][0], out)
    out = re.sub(r"\bRs\.?(?=\s|$)", "S$", out)
    for old, new in places.items():
        out = re.sub(rf"\b{re.escape(old)}\b", new, out)
    out = re.sub(r"\bGovernment of Singapore\b|\bGovernment of [A-Z][a-z]+(?: [A-Z][a-z]+)?\b", "Singapore Public Service", out)
    return re.sub(r"\bSMRT,? \(?Singapore Public Service\)?", "SMRT", out)


PROFESSIONS = {"Railway Employee": "MRT Operations Staff", "Agri Trader": "Food Importer", "Dairy Owner": "Hawker Stall Owner",
               "Police Constable": "Police Officer", "Government Clerk": "Civil Servant", "Cab Driver": "Private-Hire Driver",
               "Government Officer": "Civil Service Officer", "Farmer": "Hawker"}
SECTORS = {"Agriculture": "Food & Agri-trade"}
