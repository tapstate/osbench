"""The Run API.

  GET  /api/health
  GET  /api/questions            prepared questions (no expected answers)
  GET  /api/models               the model picker's entries for the active backend
  POST /api/runs                 {"question_id", "model"} -> {"id"}; starts both agents
  GET  /api/runs/{id}            the run's state and, when finished, its result
  GET  /api/runs/{id}/events     server-sent events: every step of both agents, then the verdict

Settings (environment):
  OSB_BACKEND   bedrock (default) | claude-code (local development only) | fake (tests)
  OSB_DOMAIN    bank (default)
  OSB_DEV_MODEL model for the claude-code backend (default: opus)
  OSB_SANDBOX   docker (default) | local
"""
from __future__ import annotations

import json
import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from .backends.base import Backend
from .config import load_domain, load_models
from .runs import RunManager


class RunRequest(BaseModel):
    question_id: str
    model: str | None = None


def make_backend(name: str) -> Backend:
    if name == "bedrock":
        from .backends.bedrock import BedrockBackend
        return BedrockBackend()
    if name == "claude-code":
        from .backends.claude_code import ClaudeCodeBackend
        return ClaudeCodeBackend()
    raise ValueError(f"unknown backend {name!r}")


def create_app(backend: Backend | None = None, domain: str | None = None, sandbox_mode: str | None = None,
               data_dir=None) -> FastAPI:
    backend = backend or make_backend(os.environ.get("OSB_BACKEND", "bedrock"))
    kw = {"data_dir": data_dir} if data_dir else {}
    dom = load_domain(domain or os.environ.get("OSB_DOMAIN", "bank"), **kw)
    default_model, catalog = load_models(**kw)
    app = FastAPI(title="OSBench Run API")
    state: dict = {"manager": None}

    def manager() -> RunManager:
        if state["manager"] is None:      # created inside the running event loop
            state["manager"] = RunManager(dom, backend, sandbox_mode=sandbox_mode)
        return state["manager"]

    def picker() -> tuple[str, list[dict]]:
        if backend.name == "bedrock":
            models = [{"id": m.id, "label": m.label, "provider": m.provider, "tool_use": m.tool_use, "note": m.note}
                      for m in catalog.values() if m.public and m.tool_use != "none"]
            return default_model, models
        dev = os.environ.get("OSB_DEV_MODEL", "opus")
        return dev, [{"id": dev, "label": f"{dev} (Claude Code, dev only)", "provider": "Anthropic",
                      "tool_use": "good", "note": "Token counts are not comparable with Bedrock."}]

    @app.get("/api/health")
    def health():
        return {"ok": True, "backend": backend.name, "comparable": backend.comparable, "domain": dom.name}

    @app.get("/api/questions")
    def questions():
        return {"domain": dom.name, "questions": [q.public() for q in dom.questions.values()]}

    @app.get("/api/models")
    def models():
        default, entries = picker()
        return {"backend": backend.name, "comparable": backend.comparable, "default": default, "models": entries}

    @app.post("/api/runs")
    async def start(req: RunRequest):
        if req.question_id not in dom.questions:
            raise HTTPException(404, "unknown question; live runs use prepared questions only")
        default, entries = picker()
        model = req.model or default
        if model not in {m["id"] for m in entries}:
            raise HTTPException(400, f"model {model!r} is not offered")
        run = manager().start(req.question_id, model)
        return {"id": run.id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        run = manager().runs.get(run_id)
        if not run:
            raise HTTPException(404, "unknown run")
        return {"id": run.id, "question": run.question.public(), "model": run.model, "backend": run.backend,
                "comparable": run.comparable, "done": run.done, "result": run.result}

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str, since: int = 0):
        run = manager().runs.get(run_id)
        if not run:
            raise HTTPException(404, "unknown run")

        async def gen():
            async for ev in run.stream(since):
                yield {"event": ev["type"], "id": str(ev["seq"]), "data": json.dumps(ev, default=str)}

        return EventSourceResponse(gen())

    return app


def app_factory() -> FastAPI:
    """For uvicorn: uvicorn --factory osbench.api:app_factory"""
    return create_app()
