"""One comparison: the same question to both arms at the same moment, every step recorded as an
event, then the verdict. Events are kept in memory so a page that connects late sees the whole run."""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable

from . import prompts
from .backends.base import AgentResult, Backend, Limits
from .config import Domain, Question
from .live import Expected, Oracle, render
from .replays import Recording, play
from .sandbox import Sandbox
from .tools import Databases, ToolRuntime
from . import custom
from .verdict import unchecked, verdict

ARMS = ("direct", "tapstate")     # the default pair; a run may name any two of the domain's arms


@dataclass
class Run:
    id: str
    question: Question
    model: str
    backend: str
    comparable: bool
    mode: str = "live"            # live | replay
    arms: tuple = ARMS
    text: str = ""                # the question as sent, with the site's clock filled in
    lang: str = "en"              # the visitor's page language, for the verdict's text (i18n.py)
    started: float = field(default_factory=time.time)
    events: list[dict] = field(default_factory=list)
    done: bool = False
    result: dict | None = None
    _cond: asyncio.Condition = field(default_factory=asyncio.Condition)

    @property
    def started_iso(self) -> str:
        return datetime.fromtimestamp(self.started, timezone.utc).isoformat(timespec="seconds")

    async def finish(self):
        async with self._cond:
            self.done = True
            self._cond.notify_all()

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
                 max_concurrent: int = 4, grace_s: float = 15.0, reference=None, oracle: Oracle | None = None,
                 private: dict[str, Backend] | None = None):
        self.domain = domain
        self.oracle = oracle            # live expected answers; None means each question's fixed answer
        self.backend = backend
        # Private models, "<prefix>:<model>": run on another backend, e.g. "claude-code:opus" (api.py).
        self.private = private or {}
        self.limits = limits or Limits()
        self.sandbox_mode = sandbox_mode
        self.grace_s = grace_s
        self.reference = reference      # (question_id, model) -> recording summary, for the verdict's context
        self.runs: dict[str, Run] = {}
        self.slots = asyncio.Semaphore(max_concurrent)
        self.waiting = 0

    @property
    def queue_len(self) -> int:
        return self.waiting

    def new_id(self) -> str:
        return uuid.uuid4().hex[:12]

    def pair(self, arms=None, question: Question | None = None) -> tuple:
        """The agents a run compares, two or three, checked against the domain's arms. Without a choice:
        the domain's freshness_arms for a freshness question, its pair for any other."""
        if not arms:
            arms = self.domain.freshness_arms if question and question.freshness and self.domain.freshness_arms \
                else self.domain.pair
        pair = tuple(arms)
        if len(pair) not in (2, 3) or len(set(pair)) != len(pair) or any(a not in self.domain.arms for a in pair):
            raise ValueError(f"a run compares two or three different agents of: {', '.join(self.domain.arms)}")
        return pair

    def backend_for(self, model: str) -> tuple[Backend, str]:
        """The backend a model runs on, and the model id that backend expects."""
        prefix, _, rest = model.partition(":")
        if rest and prefix in self.private:
            return self.private[prefix], rest
        return self.backend, model

    def runnable(self, q: Question) -> bool:
        """A question without a fixed answer needs the live checker; a visitor's own has none to check."""
        return q.id == custom.ID or q.answer is not None or (q.live is not None and self.oracle is not None)

    def start(self, question_id: str, model: str, run_id: str | None = None,
              on_done: Callable[[Run], Awaitable[None] | None] | None = None, arms=None,
              question: Question | None = None, lang: str = "en") -> Run:
        """question: a visitor's own question (custom.question), instead of a prepared one by id."""
        q = question or self.domain.questions[question_id]
        backend, _ = self.backend_for(model)
        run = Run(id=run_id or self.new_id(), question=q, model=model, backend=backend.name,
                  comparable=backend.comparable, arms=self.pair(arms, q), text=q.text, lang=lang)
        self.runs[run.id] = run
        run.task = asyncio.create_task(self._execute(run, on_done))
        return run

    def start_replay(self, rec: Recording, speed: float = 1.0, lang: str = "en") -> Run:
        q = self.domain.questions[rec.question_id]
        run = Run(id=self.new_id(), question=q, model=rec.model, backend=rec.backend, comparable=rec.comparable,
                  mode="replay", arms=tuple(rec.pair), text=q.text, lang=lang)
        self.runs[run.id] = run

        async def go():
            try:
                await play(run, rec, speed)
            except Exception as e:
                await run.add({"type": "error", "error": f"{type(e).__name__}: {e}"})
            finally:
                await run.finish()
        run.task = asyncio.create_task(go())
        return run

    def prune(self, keep_s: float = 3600, max_runs: int = 500):
        """Forgets finished runs older than keep_s, so memory stays bounded on a long-lived server."""
        now = time.time()
        old = [k for k, r in self.runs.items() if r.done and now - r.started > keep_s]
        for k in old:
            del self.runs[k]
        if len(self.runs) > max_runs:
            for k in sorted((k for k, r in self.runs.items() if r.done), key=lambda k: self.runs[k].started)[
                    :len(self.runs) - max_runs]:
                del self.runs[k]

    async def _execute(self, run: Run, on_done=None):
        self.waiting += 1
        await run.add({"type": "queued", "position": self.waiting})
        async with self.slots:
            self.waiting -= 1
            q = run.question
            expected, watcher, stop = None, None, asyncio.Event()
            try:
                if q.live and self.oracle:
                    # The expected answer as the sources stand now, then watched until both agents finish.
                    at = self.oracle.now()
                    run.text = render(q.text, at)
                    expected = Expected(at_load=self.oracle.at_load(q.id))
                    expected.add(await asyncio.to_thread(self.oracle.compute, q.live, at))
                    watcher = asyncio.create_task(self.oracle.watch(q.live, at, expected, stop))
                elif "{now}" in q.text or "{today}" in q.text:
                    raise RuntimeError("this question needs the live checker, which is not configured")
                await run.add({"type": "started", "question": {**q.public(), "text": run.text}, "model": run.model,
                               "backend": run.backend, "comparable": run.comparable, "arms": list(run.arms),
                               "agents": {k: self.domain.arms[k].public() for k in run.arms}})
                results = await asyncio.gather(*(self._arm(run, a) for a in run.arms))
                if watcher:
                    stop.set()
                    await watcher
                arms = dict(zip(run.arms, results))
                if q.id == custom.ID:
                    run.result = {"arms": arms, "verdict": unchecked(arms, run.comparable, custom.agreement(arms))}
                    await run.add({"type": "verdict", **run.result})
                    return
                run.result = {"arms": arms, "verdict": verdict(q, arms, run.model, run.comparable,
                                                               self.reference(q.id, run.model, run.arms)
                                                               if self.reference else None,
                                                               expected=expected)}
                await run.add({"type": "verdict", **run.result})
            except Exception as e:
                await run.add({"type": "error", "error": f"{type(e).__name__}: {e}"})
            finally:
                if watcher and not watcher.done():
                    watcher.cancel()
                if on_done:
                    try:
                        r = on_done(run)
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:
                        pass
                await run.finish()

    async def _arm(self, run: Run, key: str) -> dict:
        arm = self.domain.arms[key]
        system, user = prompts.build(arm.description, run.text or run.question.text)
        tools = ToolRuntime(databases=Databases(arm.databases), sandbox=Sandbox(mode=self.sandbox_mode))

        async def emit(ev):
            await run.add({"arm": key, **ev})

        start = time.monotonic()
        try:
            # The backends keep their own deadline; this outer one also covers a tool call or a
            # backend that never returns, so every arm ends and the run always reaches its verdict.
            backend, model = self.backend_for(run.model)
            res = await asyncio.wait_for(backend.run(model, system, user, tools, emit, self.limits),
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
