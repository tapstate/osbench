"""The verdict card: correct or not, tokens, latency, ratios and the winner, by the rules on the page.

Winner: a correct answer beats a wrong one. If both are correct, fewer tokens wins when the ratio
is TIE_RATIO or more; otherwise it is a tie. If both are wrong, there is no winner.
"""
from __future__ import annotations

from . import checker

TIE_RATIO = 1.2


def score(answer: str | None, spec: list) -> bool:
    return bool(answer) and checker.holds(spec, answer)


def verdict(question, arms: dict[str, dict], model: str, comparable: bool, reference: dict | None = None) -> dict:
    """arms: {"direct": {...}, "tapstate": {...}}, each with answer, tokens.total, elapsed_s, turns, tool_calls.
    reference: the replay library's recording of this question with this model, if any (its summary())."""
    d, t = arms["direct"], arms["tapstate"]
    for a in (d, t):
        a["correct"] = score(a.get("answer"), question.answer)
    dt, tt = d["tokens"]["total"], t["tokens"]["total"]
    token_ratio = round(dt / tt, 2) if tt else None
    latency_ratio = round(d["elapsed_s"] / t["elapsed_s"], 2) if t["elapsed_s"] else None
    if d["correct"] and not t["correct"]:
        winner, why = "direct", "Only the direct sources agent answered correctly."
    elif t["correct"] and not d["correct"]:
        winner, why = "tapstate", "Only the Tapstate agent answered correctly."
    elif not d["correct"] and not t["correct"]:
        winner, why = None, "Neither agent answered correctly."
    elif token_ratio is not None and token_ratio >= TIE_RATIO:
        winner, why = "tapstate", f"Both correct; Tapstate used {token_ratio}x fewer tokens."
    elif token_ratio is not None and token_ratio > 0 and 1 / token_ratio >= TIE_RATIO:
        winner, why = "direct", f"Both correct; direct sources used {round(1 / token_ratio, 2)}x fewer tokens."
    else:
        winner, why = "tie", f"Both correct, with token use within {TIE_RATIO}x of each other."
    for label, a in (("direct sources", d), ("Tapstate", t)):
        if a.get("answer") and a.get("submitted") is False:
            why += f" The {label} agent's answer was taken from its final message; it did not submit it."
    rec = question.recorded or {}
    context = None
    if rec and rec.get("model") == model and rec.get("tapstate_median_tokens"):
        r = rec["direct_median_tokens"] / rec["tapstate_median_tokens"]
        context = f"In {rec['runs']} recorded runs of this question with this model, the median token ratio was {r:.1f}x."
    elif reference and reference.get("model") == model and all(reference.get("tokens", {}).get(k) for k in ("direct", "tapstate")):
        rt = reference["tokens"]
        context = (f"The recorded run of this question with this model ({reference.get('recorded_at', '')[:10]}) used "
                   f"{rt['direct']:,} and {rt['tapstate']:,} tokens, a ratio of {rt['direct'] / rt['tapstate']:.1f}x. "
                   f"One run is not a median, so treat both as examples.")
    elif rec:
        context = "No recorded runs of this question with this model yet, so there is no median to compare with."
    return {"winner": winner, "why": why, "token_ratio": token_ratio, "latency_ratio": latency_ratio,
            "expected": checker.describe(question.answer), "context": context, "comparable": comparable,
            "rule": f"A correct answer beats a wrong one; if both are correct, fewer tokens wins at {TIE_RATIO}x "
                    f"or more, otherwise a tie."}
