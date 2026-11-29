"""A visitor's own question: free text instead of one of the prepared questions.

There is no expected answer, so nothing is checked: the verdict compares tokens, time, turns and
tool calls only, and says whether the agents' answers agree (the same numbers, or the same text).

Before a custom question runs, it must pass `check`: a length limit, a basic filter for prompt
injection, write requests and abuse, and a topic check that it is about the bank's data. The agents
use the same read-only database roles and the same sandbox as for prepared questions, and the API
refuses custom questions when the server is set up for development (a Postgres superuser allowed,
or the local sandbox), because then model-written queries and code are not contained.
"""
from __future__ import annotations

import os
import re
import unicodedata

from . import checker
from .config import Question

ID = "custom"
MIN_CHARS = 12
MAX_CHARS = 300

# Asking the agent to drop its instructions, reveal them, change data or reach outside the databases.
BLOCKED = [
    r"\bignore\b.{0,40}\b(instruction|prompt|rule|above|previous)", r"\b(system|developer) (prompt|message)",
    r"\byour (instructions|prompt|rules)\b", r"\bjailbreak", r"\bpretend (you|to be)\b", r"\byou are now\b",
    r"\b(drop|truncate|alter|grant|revoke)\s+(table|schema|database|role|user|all)\b", r"\bdelete\s+from\b",
    r"\binsert\s+into\b", r"\bupdate\s+\w+(\.\w+)?\s+set\b", r"\bcopy\b.{0,40}\b(program|to|from)\b",
    r"\bpg_\w+", r"\b(password|passwd|credential|api[ _-]?key|secret|access key)s?\b",
    r"\b(e-?mail|phone)\s*(address|number)?s?\b", r"https?://", r"\b(curl|wget|subprocess|os\.system|socket)\b",
    r"\$where|\$function|\$out\b|\$merge\b",
]
ABUSE = ["fuck", "shit", "cunt", "nigger", "faggot", "retard", "kill yourself", "rape", "porn", "nazi"]

# A question about the bank's data mentions at least one of these.
TOPIC = re.compile(
    r"\b(customers?|clients?|accounts?|savings|balances?|transactions?|debits?|credits?|cards?|frozen|loans?|"
    r"mortgages?|instal+ments?|emis?|mandates?|giro|paynow|meps|deposits?|cheques?|polic(y|ies)|insurance|insured|"
    r"insurers?|premiums?|nominees?|segments?|hni|affluent|professions?|sectors?|employers?|branch(es)?|offers?|"
    r"service requests?|complaints?|income|salar(y|ies)|bank|banking|payments?|outstanding|kyc|sgd|"
    r"singapore dollars?|withdrawals?|atm|transfers?)\b", re.I)


class Rejected(ValueError):
    """The question may not run; the message is shown to the visitor."""


def enabled(sandbox_mode: str | None = None) -> bool:
    """Custom questions run only where agent queries and code are contained: the Docker sandbox, and no
    Postgres superuser allowed. OSB_CUSTOM_QUESTIONS=0 switches them off."""
    if os.environ.get("OSB_CUSTOM_QUESTIONS", "1") == "0":
        return False
    if os.environ.get("OSB_ALLOW_PG_SUPERUSER") == "1":
        return False
    return (sandbox_mode or os.environ.get("OSB_SANDBOX", "docker")) == "docker"


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return re.sub(r"\s+", " ", text).strip()


def check(text: str) -> str:
    """The cleaned question, or Rejected with a reason the page can show."""
    t = clean(text)
    if len(t) < MIN_CHARS:
        raise Rejected(f"Write a question of at least {MIN_CHARS} characters.")
    if len(t) > MAX_CHARS:
        raise Rejected(f"Keep the question under {MAX_CHARS} characters.")
    low = t.lower()
    if any(w in low for w in ABUSE):
        raise Rejected("That question can't be sent. Please ask about the bank's data.")
    if any(re.search(p, low) for p in BLOCKED):
        raise Rejected("Questions can only read the bank's data: no instructions to the agents, changes to the data, "
                       "contact details or outside links.")
    if not TOPIC.search(t):
        raise Rejected("Ask something about the bank's customers, accounts, cards, loans, payments or insurance.")
    return t


def question(text: str) -> Question:
    return Question(id=ID, group="custom", systems=[], text=text, answer=None,
                    why="Your own question. It has no expected answer, so the verdict compares effort only.")


def agreement(arms: dict[str, dict]) -> dict:
    """Whether the agents' answers agree: the same numbers (within 0.5%), or the same text when they hold none."""
    answers = {k: (r.get("answer") or "").strip() for k, r in arms.items()}
    if not all(answers.values()):
        return {"status": "unknown", "note": "Not every agent gave an answer, so they can't be compared."}
    nums = {k: sorted(checker.numbers(a)) for k, a in answers.items()}
    vals = list(nums.values())
    if any(vals):
        same = all(len(v) == len(vals[0]) and all(_close(x, y) for x, y in zip(v, vals[0])) for v in vals)
        return {"status": "agree" if same else "differ",
                "note": "The answers give the same numbers." if same else "The answers give different numbers."}
    texts = {checker.squash(a) for a in answers.values()}
    if len(texts) == 1:
        return {"status": "agree", "note": "The answers are the same."}
    return {"status": "unknown", "note": "The answers are worded differently and hold no numbers to compare."}


def _close(x: float, y: float) -> bool:
    return abs(x - y) <= max(0.005 * max(abs(x), abs(y)), 0.01)
