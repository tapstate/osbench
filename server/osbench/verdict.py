"""The verdict card: correct or not, tokens, latency, ratios and the winner, by the rules on the page.

Winner: a correct answer beats a wrong one. If both are correct, fewer tokens wins when the ratio
is TIE_RATIO or more; otherwise it is a tie. If both are wrong, there is no winner.

A run compares two agents, `a` (left) and `b` (right), in the order of the `arms` dict. Ratios are
a's figure divided by b's. With live answers, an answer is correct if it matches the expected
answer at any moment of the run (live.py); a wrong answer that matches the sources as of the
nightly load is marked stale.
"""
from __future__ import annotations

from . import checker

TIE_RATIO = 1.2
LABELS = {"direct": "direct sources", "tapstate": "Tapstate", "warehouse": "nightly warehouse"}


def score(answer: str | None, spec: list) -> bool:
    return bool(answer) and checker.holds(spec, answer)


def verdict(question, arms: dict[str, dict], model: str, comparable: bool, reference: dict | None = None,
            expected=None, labels: dict[str, str] | None = None) -> dict:
    """arms: two agents' results in page order, e.g. {"direct": {...}, "tapstate": {...}}, each with answer,
    tokens.total, elapsed_s, turns, tool_calls.
    reference: the replay library's recording of this question with this model, if any (its summary()).
    expected: a live.Expected, or None for the question's fixed answer."""
    labels = {**LABELS, **(labels or {})}
    (ka, a), (kb, b) = list(arms.items())
    la, lb = labels.get(ka, ka), labels.get(kb, kb)
    specs = (expected.specs if expected and expected.specs else None) or [question.answer]
    at_load = expected.at_load if expected else None
    for r in (a, b):
        r["correct"] = any(score(r.get("answer"), s) for s in specs if s is not None)
        r["stale"] = bool(not r["correct"] and at_load and at_load not in specs and score(r.get("answer"), at_load))
    ta, tb = a["tokens"]["total"], b["tokens"]["total"]
    token_ratio = round(ta / tb, 2) if tb else None
    latency_ratio = round(a["elapsed_s"] / b["elapsed_s"], 2) if b["elapsed_s"] else None
    if a["correct"] and not b["correct"]:
        winner, why = ka, f"Only the {la} agent answered correctly."
    elif b["correct"] and not a["correct"]:
        winner, why = kb, f"Only the {lb} agent answered correctly."
    elif not a["correct"] and not b["correct"]:
        winner, why = None, "Neither agent answered correctly."
    elif token_ratio is not None and token_ratio >= TIE_RATIO:
        winner, why = kb, f"Both correct; {lb} used {token_ratio}x fewer tokens."
    elif token_ratio is not None and token_ratio > 0 and 1 / token_ratio >= TIE_RATIO:
        winner, why = ka, f"Both correct; {la} used {round(1 / token_ratio, 2)}x fewer tokens."
    else:
        winner, why = "tie", f"Both correct, with token use within {TIE_RATIO}x of each other."
    why = why[0].upper() + why[1:]
    for label, r in ((la, a), (lb, b)):
        if r["stale"]:
            why += f" The {label} agent's answer was right as of the nightly load, not now."
        if r.get("answer") and r.get("submitted") is False:
            why += f" The {label} agent's answer was taken from its final message; it did not submit it."
    if expected and expected.moved:
        why += " The data this answer depends on changed during the run, so each value it took was accepted."
    rec = question.recorded or {}
    context = None
    pair = (ka, kb)
    if pair == ("direct", "tapstate") and rec and rec.get("model") == model and rec.get("tapstate_median_tokens"):
        r = rec["direct_median_tokens"] / rec["tapstate_median_tokens"]
        context = f"In {rec['runs']} recorded runs of this question with this model, the median token ratio was {r:.1f}x."
    elif reference and reference.get("model") == model and all(reference.get("tokens", {}).get(k) for k in pair):
        rt = reference["tokens"]
        context = (f"The recorded run of this question with this model ({reference.get('recorded_at', '')[:10]}) used "
                   f"{rt[ka]:,} and {rt[kb]:,} tokens, a ratio of {rt[ka] / rt[kb]:.1f}x. "
                   f"One run is not a median, so treat both as examples.")
    elif rec or reference:
        context = ("No recorded runs of this question with this model and these two agents yet, so there is no "
                   "median to compare with.")
    out = {"winner": winner, "why": why, "token_ratio": token_ratio, "latency_ratio": latency_ratio,
           "pair": list(pair), "expected": " or ".join(checker.describe(s) for s in specs if s is not None),
           "context": context, "comparable": comparable,
           "rule": f"A correct answer beats a wrong one; if both are correct, fewer tokens wins at {TIE_RATIO}x "
                   f"or more, otherwise a tie."}
    if expected:
        out["live"] = {"moved": expected.moved, "values": len(expected.specs),
                       "at_load": checker.describe(at_load) if at_load else None, "error": expected.error}
    return out
