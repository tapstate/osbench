"""What every model backend provides: run one agent to the end, reporting each step as it happens."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..tools import ToolRuntime

Emit = Callable[[dict], Awaitable[None]]


@dataclass
class Limits:
    max_turns: int = 20
    timeout_s: float = 120.0


@dataclass
class Tokens:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write

    def add(self, other: "Tokens"):
        self.input += other.input
        self.output += other.output
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write

    def as_dict(self) -> dict:
        return {"input": self.input, "output": self.output, "cache_read": self.cache_read,
                "cache_write": self.cache_write, "total": self.total}


@dataclass
class AgentResult:
    answer: str | None            # None: the agent never called return_answer
    stop: str                     # answered | no_answer | max_turns | timeout | error
    turns: int = 0
    tool_calls: int = 0
    tokens: Tokens = field(default_factory=Tokens)
    error: str | None = None


class Backend:
    """name: shown on the page. comparable: whether its token counts may be compared with Bedrock's
    and stored as recordings (False for the Claude Code development backend)."""
    name = "base"
    comparable = True

    async def run(self, model: str, system: str, user: str, tools: ToolRuntime, emit: Emit,
                  limits: Limits) -> AgentResult:
        raise NotImplementedError
