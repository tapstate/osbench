"""Loads a domain's arms, questions and the model catalog from the data directory."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DATA_DIR = Path(os.environ.get("OSB_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
_VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")


def expand(value):
    """Expands ${VAR} and ${VAR:-default} in every string of a loaded YAML tree."""
    if isinstance(value, str):
        return _VAR.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand(v) for v in value]
    return value


@dataclass
class Arm:
    key: str
    label: str
    description: str
    databases: dict[str, dict]
    reads: str = ""               # one line for the page: what this agent's tools reach

    def public(self) -> dict:
        return {"key": self.key, "label": self.label, "reads": self.reads, "databases": list(self.databases)}


@dataclass
class Question:
    id: str
    group: str
    systems: list[str]
    text: str
    answer: list
    why: str
    recorded: dict = field(default_factory=dict)
    # Computed from the live sources when a run starts (live.py), replacing `answer`:
    # {"answer": spec with "$name" placeholders, "sql": {name: query returning one value}}
    live: dict | None = None
    freshness: bool = False       # a question about today's changes, where a nightly copy falls behind
    title: str = ""               # the plain-English wording the page lists; `text` is what the agents are asked

    def public(self) -> dict:
        """What the page may see: everything but the expected answer."""
        return {"id": self.id, "group": self.group, "systems": self.systems, "text": self.text,
                "title": self.title or self.text, "why": self.why, "recorded": self.recorded, "live": self.live is not None,
                "freshness": self.freshness}


@dataclass
class Model:
    id: str
    label: str
    provider: str
    public: bool
    tool_use: str
    note: str = ""
    price: dict | None = None     # {"input": usd per million tokens, "output": ...}


@dataclass
class Domain:
    name: str
    arms: dict[str, Arm]
    questions: dict[str, Question]
    pair: tuple[str, str] = ("direct", "tapstate")      # the two agents a run compares unless it names others
    # On a freshness question, all three side by side: current but costly, cheap but a day old, and both.
    freshness_arms: tuple = ()


def load_domain(name: str, data_dir: Path = DATA_DIR) -> Domain:
    base = data_dir / name
    raw = expand(yaml.safe_load((base / "arms.yaml").read_text()))
    arms = {k: Arm(key=k, label=v["label"], description=(base / v["description_file"]).read_text(),
                   databases=v["databases"], reads=v.get("reads", "")) for k, v in raw["arms"].items()}
    qs = json.loads((base / "questions.json").read_text())["questions"]
    # live.json: live answers for the prepared questions, and the freshness questions. Kept apart from
    # questions.json so the two can change independently.
    live = json.loads((base / "live.json").read_text()) if (base / "live.json").is_file() else {}
    qs = qs + live.get("questions", [])
    answers = live.get("answers", {})
    questions = {q["id"]: Question(id=q["id"], group=q["group"], systems=q["systems"], text=q["text"],
                                   answer=q["answer"], why=q["why"], recorded=q.get("recorded", {}),
                                   live=q.get("live") or answers.get(q["id"]), freshness=q.get("freshness", False),
                                   title=q.get("title", ""))
                 for q in qs}
    pair = tuple(raw.get("pair", ("direct", "tapstate")))
    return Domain(name=name, arms=arms, questions=questions, pair=pair, freshness_arms=tuple(raw.get("freshness_arms", ())))


def load_models(data_dir: Path = DATA_DIR) -> tuple[str, dict[str, Model]]:
    raw = yaml.safe_load((data_dir / "models.yaml").read_text())
    models = {m["id"]: Model(id=m["id"], label=m["label"], provider=m["provider"], public=m["public"],
                             tool_use=m["tool_use"], note=m.get("note", ""), price=m.get("price")) for m in raw["models"]}
    return raw["default"], models
