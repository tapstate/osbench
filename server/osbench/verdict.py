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


def multi(items, labels):
    """The winner of three or more agents: among the correct ones, the one with the fewest tokens, if
    every other correct agent used TIE_RATIO times as many or more; otherwise a tie between those
    within TIE_RATIO of the fewest. Returns (winner, why, tied agents or None)."""
    name = lambda k: labels.get(k, k)
    good = [(k, r) for k, r in items if r["correct"]]
    if not good:
        return None, "No agent answered correctly.", None
    wrong = [name(k) for k, r in items if not r["correct"]]
    lead = ("All correct; " if not wrong else
            f"{_join([name(k) for k, _ in good])} correct, {_join(wrong)} not; ")
    if len(good) == 1:
        return good[0][0], f"Only the {name(good[0][0])} agent answered correctly.", None
    good.sort(key=lambda kr: kr[1]["tokens"]["total"])
    best, bt = good[0][0], good[0][1]["tokens"]["total"]
    close = [k for k, r in good if bt and r["tokens"]["total"] / bt < TIE_RATIO]
    if len(close) > 1:
        return "tie", lead + f"{_join([name(k) for k in close])} used tokens within {TIE_RATIO}x of each other.", close
    nxt = good[1][1]["tokens"]["total"]
    return best, lead + f"{name(best)} used {round(nxt / bt, 2) if bt else '∞'}x fewer tokens than the next correct agent.", None


def _join(xs):
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def score(answer: str | None, spec: list) -> bool:
    return bool(answer) and checker.holds(spec, answer)


def unchecked(arms: dict[str, dict], comparable: bool, agreement: dict | None = None,
              labels: dict[str, str] | None = None) -> dict:
    """The verdict for a visitor's own question: nothing to check the answers against, so no winner,
    only each agent's effort and whether their answers agree."""
    labels = {**LABELS, **(labels or {})}
    items = list(arms.items())
    (ka, a), (kb, b) = items[0], items[-1]
    for _, r in items:
        r["correct"], r["stale"] = None, False
    ta, tb = a["tokens"]["total"], b["tokens"]["total"]
    token_ratio = round(ta / tb, 2) if tb else None
    latency_ratio = round(a["elapsed_s"] / b["elapsed_s"], 2) if b["elapsed_s"] else None
    if token_ratio:
        less = labels.get(kb, kb) if token_ratio >= 1 else labels.get(ka, ka)
        r = token_ratio if token_ratio >= 1 else round(1 / token_ratio, 2)
        effort = f"The {less} agent used {r}x fewer tokens." if r != 1 else "Both agents used the same number of tokens."
    else:
        effort = "Token use can't be compared, because an agent used none."
    why = "This is your own question, so there is no expected answer to check against. " + effort
    if agreement and agreement.get("note"):
        why += " " + agreement["note"]
    return {"winner": None, "checked": False, "why": why, "token_ratio": token_ratio, "latency_ratio": latency_ratio,
            "pair": [k for k, _ in items], "tied": None,
            "ratios": {k: {"tokens": round(r["tokens"]["total"] / tb, 2) if tb else None,
                           "latency": round(r["elapsed_s"] / b["elapsed_s"], 2) if b["elapsed_s"] else None}
                       for k, r in items},
            "expected": "", "agreement": agreement, "context": None, "comparable": comparable,
            "rule": "Your own questions are not checked: there is no expected answer, so no agent wins. Compare the "
                    "tokens, time, turns and tool calls, and read the answers yourself."}


def verdict(question, arms: dict[str, dict], model: str, comparable: bool, reference: dict | None = None,
            expected=None, labels: dict[str, str] | None = None) -> dict:
    """arms: two agents' results in page order, e.g. {"direct": {...}, "tapstate": {...}}, each with answer,
    tokens.total, elapsed_s, turns, tool_calls.
    reference: the replay library's recording of this question with this model, if any (its summary()).
    expected: a live.Expected, or None for the question's fixed answer."""
    labels = {**LABELS, **(labels or {})}
    items = list(arms.items())
    (ka, a), (kb, b) = items[0], items[-1]          # ratios are the first agent's figure over the last one's
    la, lb = labels.get(ka, ka), labels.get(kb, kb)
    specs = (expected.specs if expected and expected.specs else None) or [question.answer]
    at_load = expected.at_load if expected else None
    for _, r in items:
        r["correct"] = any(score(r.get("answer"), s) for s in specs if s is not None)
        r["stale"] = bool(not r["correct"] and at_load and at_load not in specs and score(r.get("answer"), at_load))
    ta, tb = a["tokens"]["total"], b["tokens"]["total"]
    token_ratio = round(ta / tb, 2) if tb else None
    latency_ratio = round(a["elapsed_s"] / b["elapsed_s"], 2) if b["elapsed_s"] else None
    tied = None
    if len(items) == 2:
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
    else:
        winner, why, tied = multi(items, labels)
    why = why[0].upper() + why[1:]
    for k, r in items:
        label = labels.get(k, k)
        if r["stale"]:
            why += f" The {label} agent's answer was right as of the nightly load, not now."
        if r.get("answer") and r.get("submitted") is False:
            why += f" The {label} agent's answer was taken from its final message; it did not submit it."
    if expected and expected.moved:
        why += " The data this answer depends on changed during the run, so each value it took was accepted."
    rec = question.recorded or {}
    context = None
    pair = tuple(arms)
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
    pair = tuple(arms)
    out = {"winner": winner, "checked": True, "why": why, "token_ratio": token_ratio, "latency_ratio": latency_ratio,
           "pair": list(pair), "tied": tied,
           # Each agent's tokens and time over the last agent's (Tapstate on the page), for three-agent runs.
           "ratios": {k: {"tokens": round(r["tokens"]["total"] / tb, 2) if tb else None,
                          "latency": round(r["elapsed_s"] / b["elapsed_s"], 2) if b["elapsed_s"] else None}
                      for k, r in items}, "expected": " or ".join(checker.describe(s) for s in specs if s is not None),
           "context": context, "comparable": comparable,
           "rule": f"A correct answer beats a wrong one; if both are correct, fewer tokens wins at {TIE_RATIO}x "
                   f"or more, otherwise a tie."}
    if expected:
        out["live"] = {"moved": expected.moved, "values": len(expected.specs),
                       "at_load": checker.describe(at_load) if at_load else None, "error": expected.error}
    return out
