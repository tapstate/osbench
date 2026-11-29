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


@dataclass
class Question:
    id: str
    group: str
    systems: list[str]
    text: str
    answer: list
    why: str
    recorded: dict = field(default_factory=dict)

    def public(self) -> dict:
        """What the page may see: everything but the expected answer."""
        return {"id": self.id, "group": self.group, "systems": self.systems, "text": self.text,
                "why": self.why, "recorded": self.recorded}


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


def load_domain(name: str, data_dir: Path = DATA_DIR) -> Domain:
    base = data_dir / name
    raw = expand(yaml.safe_load((base / "arms.yaml").read_text()))
    arms = {k: Arm(key=k, label=v["label"], description=(base / v["description_file"]).read_text(),
                   databases=v["databases"]) for k, v in raw["arms"].items()}
    qs = json.loads((base / "questions.json").read_text())["questions"]
    questions = {q["id"]: Question(id=q["id"], group=q["group"], systems=q["systems"], text=q["text"],
                                   answer=q["answer"], why=q["why"], recorded=q.get("recorded", {})) for q in qs}
    return Domain(name=name, arms=arms, questions=questions)


def load_models(data_dir: Path = DATA_DIR) -> tuple[str, dict[str, Model]]:
    raw = yaml.safe_load((data_dir / "models.yaml").read_text())
    models = {m["id"]: Model(id=m["id"], label=m["label"], provider=m["provider"], public=m["public"],
                             tool_use=m["tool_use"], note=m.get("note", ""), price=m.get("price")) for m in raw["models"]}
    return raw["default"], models
