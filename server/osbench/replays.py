"""The replay library: recorded live runs, played back on the page exactly as they happened.

A replay is shown when a visitor picks "Instant replay", when live runs are off or over budget, or
when the queue is full. Each recording is one JSON file in data/<domain>/replays/:

  {"question_id", "model", "model_label", "backend", "comparable", "recorded_at",
   "events": [every event of the run, from "started" to "verdict"], "result": {"arms", "verdict"}}

Recordings are made with scripts/record.py from real Bedrock runs. Runs from the Claude Code
development backend are never recorded, because their token counts are not comparable.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

MAX_GAP_S = 4.0       # a long wait between two steps is shortened to this when played back


@dataclass
class Recording:
    path: Path
    question_id: str
    model: str
    model_label: str
    backend: str
    comparable: bool
    recorded_at: str
    events: list[dict]
    result: dict

    @property
    def pair(self) -> tuple:
        """The two agents of the recording, in page order."""
        return tuple(self.result.get("arms", {})) or ("direct", "tapstate")

    def summary(self) -> dict:
        arms = self.result.get("arms", {})
        v = self.result.get("verdict", {})
        return {"id": self.path.stem, "question_id": self.question_id, "model": self.model,
                "model_label": self.model_label, "backend": self.backend, "comparable": self.comparable,
                "recorded_at": self.recorded_at, "arms": list(self.pair), "winner": v.get("winner"), "token_ratio": v.get("token_ratio"),
                "tokens": {k: a.get("tokens", {}).get("total") for k, a in arms.items()},
                "correct": {k: a.get("correct") for k, a in arms.items()}}


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


def file_name(question_id: str, model: str, pair: tuple = ("direct", "tapstate")) -> str:
    # The Phase 1 pair keeps its original names; any other pair is named after its two agents.
    extra = "" if tuple(pair) == ("direct", "tapstate") else f"__{pair[0]}-{pair[1]}"
    return f"{safe_name(question_id)}__{safe_name(model)}{extra}.json"


class ReplayLibrary:
    def __init__(self, directory: Path):
        self.directory = directory
        self.items: dict[str, Recording] = {}
        self.reload()

    def reload(self):
        self.items = {}
        if not self.directory.is_dir():
            return
        for p in sorted(self.directory.glob("*.json")):
            raw = json.loads(p.read_text())
            self.items[p.stem] = Recording(
                path=p, question_id=raw["question_id"], model=raw["model"], model_label=raw.get("model_label", raw["model"]),
                backend=raw.get("backend", "bedrock"), comparable=raw.get("comparable", True),
                recorded_at=raw.get("recorded_at", ""), events=raw["events"], result=raw["result"])

    def list(self) -> list[dict]:
        return [r.summary() for r in self.items.values()]

    def find(self, question_id: str, model: str | None = None, pair=None) -> Recording | None:
        """The recording of this question with this model, else the newest one of the question; only
        recordings of the same two agents when `pair` is given."""
        same = [r for r in self.items.values() if r.question_id == question_id
                and (pair is None or r.pair == tuple(pair))]
        if not same:
            return None
        exact = [r for r in same if r.model == model]
        pool = exact or same
        return sorted(pool, key=lambda r: r.recorded_at)[-1]

    @staticmethod
    def save(directory: Path, run, model_label: str) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        events = [e for e in run.events if e["type"] not in ("queued",)]
        start = next((e["t"] for e in events if e["type"] == "started"), 0)
        events = [{**e, "t": round(e["t"] - start, 2)} for e in events]
        out = {"question_id": run.question.id, "model": run.model, "model_label": model_label, "backend": run.backend,
               "comparable": run.comparable, "recorded_at": run.started_iso, "events": events, "result": run.result}
        path = directory / file_name(run.question.id, run.model, run.arms)
        path.write_text(json.dumps(out, indent=1, default=str))
        return path


async def play(run, rec: Recording, speed: float = 1.0):
    """Adds the recording's events to `run` with their original spacing (long gaps shortened)."""
    last = 0.0
    for ev in rec.events:
        gap = min(MAX_GAP_S, max(0.0, (ev.get("t", last) - last))) / max(speed, 0.01)
        last = ev.get("t", last)
        if gap:
            await asyncio.sleep(gap)
        ev = {k: v for k, v in ev.items() if k not in ("seq", "t")}
        if ev["type"] == "started":
            ev.update(mode="replay", recorded_at=rec.recorded_at, recorded_model_label=rec.model_label)
        await run.add(ev)
    run.result = rec.result
