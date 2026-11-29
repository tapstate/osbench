"""One comparison: the same question to both arms at the same moment, every step recorded as an
event, then the verdict. Events are kept in memory so a page that connects late sees the whole run."""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from . import prompts
from .backends.base import AgentResult, Backend, Limits
from .config import Domain, Question
from .sandbox import Sandbox
from .tools import Databases, ToolRuntime
from .verdict import verdict

ARMS = ("direct", "tapstate")


@dataclass
class Run:
    id: str
    question: Question
    model: str
    backend: str
    comparable: bool
    started: float = field(default_factory=time.time)
    events: list[dict] = field(default_factory=list)
    done: bool = False
    result: dict | None = None
    _cond: asyncio.Condition = field(default_factory=asyncio.Condition)

    async def add(self, event: dict):
        async with self._cond:
            event = {"seq": len(self.events), "t": round(time.time() - self.started, 2), **event}
            self.events.append(event)
            self._cond.notify_all()

    async def stream(self, since: int = 0):
        """Yields every event from `since`, then each new one, until the run is done."""
        i = since
        while True:
            async with self._cond:
                while i >= len(self.events) and not self.done:
                    await self._cond.wait()
                batch, finished = self.events[i:], self.done
            for ev in batch:
                yield ev
            i += len(batch)
            if finished and i >= len(self.events):
                return


class RunManager:
    def __init__(self, domain: Domain, backend: Backend, limits: Limits | None = None, sandbox_mode: str | None = None,
                 max_concurrent: int = 4, grace_s: float = 15.0):
        self.domain = domain
        self.backend = backend
        self.limits = limits or Limits()
        self.sandbox_mode = sandbox_mode
        self.grace_s = grace_s
        self.runs: dict[str, Run] = {}
        self.slots = asyncio.Semaphore(max_concurrent)
        self.waiting = 0

    def start(self, question_id: str, model: str) -> Run:
        q = self.domain.questions[question_id]
        run = Run(id=uuid.uuid4().hex[:12], question=q, model=model, backend=self.backend.name,
                  comparable=self.backend.comparable)
        self.runs[run.id] = run
        run.task = asyncio.create_task(self._execute(run))
        return run

    async def _execute(self, run: Run):
        self.waiting += 1
        await run.add({"type": "queued", "position": self.waiting})
        async with self.slots:
            self.waiting -= 1
            await run.add({"type": "started", "question": run.question.public(), "model": run.model,
                           "backend": run.backend, "comparable": run.comparable})
            try:
                results = await asyncio.gather(*(self._arm(run, a) for a in ARMS))
                arms = dict(zip(ARMS, results))
                run.result = {"arms": arms, "verdict": verdict(run.question, arms, run.model, run.comparable)}
                await run.add({"type": "verdict", **run.result})
            except Exception as e:
                await run.add({"type": "error", "error": f"{type(e).__name__}: {e}"})
            finally:
                async with run._cond:
                    run.done = True
                    run._cond.notify_all()

    async def _arm(self, run: Run, key: str) -> dict:
        arm = self.domain.arms[key]
        system, user = prompts.build(arm.description, run.question.text)
        tools = ToolRuntime(databases=Databases(arm.databases), sandbox=Sandbox(mode=self.sandbox_mode))

        async def emit(ev):
            await run.add({"arm": key, **ev})

        start = time.monotonic()
        try:
            # The backends keep their own deadline; this outer one also covers a tool call or a
            # backend that never returns, so every arm ends and the run always reaches its verdict.
            res = await asyncio.wait_for(self.backend.run(run.model, system, user, tools, emit, self.limits),
                                         self.limits.timeout_s + self.grace_s)
        except asyncio.TimeoutError:
            res = AgentResult(answer=None, stop="timeout",
                              error=f"the agent did not finish within {self.limits.timeout_s:g} s")
        except Exception as e:      # one arm failing must still end the run with a verdict
            res = AgentResult(answer=None, stop="error", error=f"{type(e).__name__}: {e}")
        finally:
            try:
                await asyncio.to_thread(tools.close)
            except Exception:
                pass
        res.settle()
        out = {"answer": res.answer, "submitted": res.submitted, "stop": res.stop, "turns": res.turns, "tool_calls": res.tool_calls,
               "tokens": res.tokens.as_dict(), "elapsed_s": round(time.monotonic() - start, 2), "error": res.error}
        await run.add({"arm": key, "type": "done", **out})
        return out
