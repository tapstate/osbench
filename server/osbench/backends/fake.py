"""A scripted backend for tests and for working on the page without any model: it makes the tool
calls it is given, in order, against the real tools, and reports made-up token counts."""
from __future__ import annotations

import asyncio

from ..tools import ToolRuntime
from .base import AgentResult, Backend, Emit, Limits, Tokens


class FakeBackend(Backend):
    name = "fake"
    comparable = False

    def __init__(self, scripts: dict[str, list[tuple[str, dict]]], tokens_per_turn: int = 1000, delay_s: float = 0):
        self.scripts = scripts          # key: the arm's first database name, or "*"
        self.tokens_per_turn = tokens_per_turn
        self.delay_s = delay_s

    async def run(self, model: str, system: str, user: str, tools: ToolRuntime, emit: Emit,
                  limits: Limits) -> AgentResult:
        first = tools.databases.names()[0]
        script = self.scripts.get(first) or self.scripts.get("*", [])
        res = AgentResult(answer=None, stop="no_answer")
        for name, args in script:
            if res.turns >= limits.max_turns:
                res.stop = "max_turns"
                return res
            await asyncio.sleep(self.delay_s)
            res.turns += 1
            res.tokens.add(Tokens(input=self.tokens_per_turn * res.turns, output=50))
            if name == "say":       # a turn with text only; the agent stops here, as a model would
                res.note_text(args["text"])
                await emit({"type": "turn", "turn": res.turns, "tokens": res.tokens.as_dict(), "text": args["text"]})
                return res
            await emit({"type": "turn", "turn": res.turns, "tokens": res.tokens.as_dict(), "text": ""})
            r = await asyncio.to_thread(tools.call, name, args)
            res.tool_calls += 1
            await emit({"type": "tool", **r.event})
            if r.answer is not None:
                res.answer, res.stop = r.answer, "answered"
                return res
        return res
