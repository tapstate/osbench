"""The Run API, and the web pages when they are built.

  GET  /api/health
  GET  /api/status               live or not (and why), today's budget, this visitor's runs left, queue, freshness
  GET  /api/questions            prepared questions (no expected answers)
  GET  /api/models               the model picker's entries for the active backend
  GET  /api/arms                 the agents a run can compare, and the default pair
  GET  /api/data                 the data page: each source system's tables, columns, row counts and sample rows
  GET  /api/replays              the recorded runs available for instant replay
  POST /api/runs                 {"question_id", "model", "mode": "live"|"replay", "arms": [a, b], "turnstile_token"}
                                 question_id "custom" with "text": the visitor's own question, live only, not checked
                                 -> {"id", "mode"}
  POST /api/verify/start        {"email", "lang"}: the e-mail gate (gate.py): mails a code, or, with no mailer,
                                 records the address and sets the pass cookie at once ("verified": true)
  POST /api/verify/check        {"email", "code"}: checks it and sets the pass cookie
  GET  /api/runs/{id}            the run's state and, when finished, its result
  GET  /api/runs/{id}/events     server-sent events: every step of both agents, then the verdict

After OSB_EMAIL_GATE_AFTER runs (default 3), a visitor without a verified e-mail address is refused
any run with 403 {"code": "email_required"} until they give one (gate.py).

A live run that the cost guards refuse answers 429 or 503 with {"code", "message", "replay"}; replay
says whether a recording of the same question is available instead.

Settings (environment):
  OSB_BACKEND   bedrock (default) | claude-code (local development only)
  OSB_DOMAIN    bank (default)
  OSB_DEV_MODEL model for the claude-code backend (default: opus)
  OSB_ADMIN_TOKEN  with the Bedrock backend: a secret that unlocks the private "Claude Code headless" model
                (claude -p on the server's own Claude sign-in) for the owner's self-testing. A request
                carrying it in the X-OSB-Admin header sees that model in the picker and can run it; its
                runs skip the visitor limits and the budget, which it does not use. Unset: no private model.
  OSB_CC_MODEL  the model Claude Code runs as the private model (default: opus)
  OSB_SANDBOX   docker (default) | local
  OSB_WEB_DIR   the built pages (default: ../web/dist), served at / when present
  OSB_TRUST_PROXY=1  take the visitor's address from X-Forwarded-For (set it behind Caddy only)
  OSB_FRESHNESS_FILE  JSON written by the change generator, shown in the page header
  OSB_ORACLE_DSN      the live checker's read-only role on banksrc; unset means fixed expected answers (live.py)
  and the cost guards' settings, see guards.py: OSB_DAILY_BUDGET_USD, OSB_RUNS_PER_VISITOR, OSB_MAX_QUEUE,
  OSB_RESERVE_TOKENS, OSB_RUNS_PER_VERIFIED, OSB_LIVE, OSB_TURNSTILE_SITE_KEY, OSB_TURNSTILE_SECRET, OSB_LEDGER
  and the e-mail gate's, see gate.py: OSB_MAIL (ses | log), OSB_MAIL_FROM, OSB_MAIL_REGION, OSB_NOTIFY_EMAIL,
  OSB_EMAIL_GATE_AFTER, OSB_EMAIL_LOG, OSB_GATE_DB
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from pathlib import Path

import secrets

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from .backends.base import Backend
from .config import DATA_DIR, load_domain, load_models
from .gate import PASS_COOKIE, VISITOR_COOKIE, Gate, GateError
from .guards import Guards, Price, Refused
from .live import Oracle
from .catalog import Catalog
from . import custom, i18n
from .replays import ReplayLibrary
from .runs import RunManager

FRESH_S = 120       # freshness older than this is not shown as live


class RunRequest(BaseModel):
    question_id: str
    model: str | None = None
    mode: str = "live"
    arms: list[str] | None = None
    turnstile_token: str | None = None
    text: str | None = None          # with question_id "custom": the visitor's own question
    lang: str | None = None          # the page language (en, ja, zh) for the text the server writes


PRIVATE = "claude-code"       # the private model's id prefix, routed to the Claude Code backend (runs.py)


class VerifyStart(BaseModel):
    email: str
    lang: str | None = None


class VerifyCheck(BaseModel):
    email: str
    code: str


def make_backend(name: str) -> Backend:
    if name == "bedrock":
        from .backends.bedrock import BedrockBackend
        return BedrockBackend()
    if name == "claude-code":
        from .backends.claude_code import ClaudeCodeBackend
        return ClaudeCodeBackend()
    raise ValueError(f"unknown backend {name!r}")


def client_ip(request: Request) -> str:
    if os.environ.get("OSB_TRUST_PROXY") == "1":
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[-1].strip()     # the address our own proxy saw
    return request.client.host if request.client else "unknown"


def read_freshness() -> dict | None:
    path = os.environ.get("OSB_FRESHNESS_FILE")
    if not path or not Path(path).is_file():
        return None
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    data["live"] = time.time() - float(data.get("updated_at", 0)) < FRESH_S
    return data


def create_app(backend: Backend | None = None, domain: str | None = None, sandbox_mode: str | None = None,
               data_dir=None, guards: Guards | None = None, web_dir: str | Path | None = None,
               oracle: Oracle | None = None, gate: Gate | None = None,
               private_backend: Backend | None = None) -> FastAPI:
    backend = backend or make_backend(os.environ.get("OSB_BACKEND", "bedrock"))
    data_dir = Path(data_dir) if data_dir else DATA_DIR
    dom = load_domain(domain or os.environ.get("OSB_DOMAIN", "bank"), data_dir)
    default_model, catalog = load_models(data_dir)
    if backend.name == "bedrock":
        prices = {m.id: Price(**m.price) for m in catalog.values() if m.price}
    else:       # development backends run on a subscription, not on the Bedrock budget
        prices = {os.environ.get("OSB_DEV_MODEL", "opus"): Price(0, 0)}
    guards = guards or Guards.from_env(prices, data_dir)
    gate = gate or Gate.from_env(data_dir)
    replays = ReplayLibrary(data_dir / dom.name / "replays")
    data_cat = Catalog(dom, data_dir)
    oracle = oracle or Oracle.from_env()
    app = FastAPI(title="OSBench Run API")
    state: dict = {"manager": None}

    # The private model: Claude Code headless next to the Bedrock models, for the owner only.
    admin_token = os.environ.get("OSB_ADMIN_TOKEN", "")
    private_id = f"{PRIVATE}:{os.environ.get('OSB_CC_MODEL', 'opus')}"
    private = {}
    if backend.name == "bedrock" and admin_token:
        private[PRIVATE] = private_backend or make_backend("claude-code")
    private_entry = {"id": private_id, "label": f"Claude Code headless ({private_id.split(':', 1)[1]})",
                     "provider": "Anthropic", "tool_use": "good", "private": True,
                     "note": "Private, for self-testing: runs claude -p on the server's own Claude sign-in. Claude Code "
                             "adds about 1,500 tokens of its own context to each call, so tokens are not comparable "
                             "with the Bedrock models."}

    def is_admin(request: Request | None) -> bool:
        if not private or request is None:
            return False
        return hmac.compare_digest(request.headers.get("x-osb-admin", "").encode(), admin_token.encode())

    def manager() -> RunManager:
        if state["manager"] is None:      # created inside the running event loop
            def reference(qid, model, pair=None):
                rec = replays.find(qid, model, pair)
                return rec.summary() if rec and rec.model == model else None
            state["manager"] = RunManager(dom, backend, sandbox_mode=sandbox_mode, reference=reference, oracle=oracle,
                                          private=private)
        return state["manager"]

    def picker(request: Request | None = None) -> tuple[str, list[dict]]:
        if backend.name == "bedrock":
            models = [{"id": m.id, "label": m.label, "provider": m.provider, "tool_use": m.tool_use, "note": m.note}
                      for m in catalog.values() if m.public and m.tool_use != "none"]
            if is_admin(request):
                models.append(private_entry)
            return default_model, models
        dev = os.environ.get("OSB_DEV_MODEL", "opus")
        return dev, [{"id": dev, "label": f"{dev} (Claude Code, dev only)", "provider": "Anthropic",
                      "tool_use": "good", "note": "Token counts are not comparable with Bedrock."}]

    def https(request: Request) -> bool:
        proto = request.headers.get("x-forwarded-proto") if os.environ.get("OSB_TRUST_PROXY") == "1" else None
        return (proto or request.url.scheme) == "https"

    @app.middleware("http")
    async def visitor_cookie(request: Request, call_next):
        """The long-lived visitor cookie the e-mail gate counts runs by, set on an API call's first sight."""
        vid = request.cookies.get(VISITOR_COOKIE)
        fresh = not vid or len(vid) > 64
        if fresh:
            vid = secrets.token_urlsafe(16)
        request.state.vid = vid
        response = await call_next(request)
        if fresh and request.url.path.startswith("/api/"):
            response.set_cookie(VISITOR_COOKIE, vid, max_age=400 * 86400, httponly=True, samesite="lax",
                                secure=https(request))
        return response

    def visitor_id(request: Request) -> str:
        return request.state.vid

    def gate_error(e: GateError) -> JSONResponse:
        return JSONResponse({"code": e.code, "message": e.message, **e.extra}, status_code=e.status)

    def label(model: str) -> str:
        if model == private_id:
            return private_entry["label"]
        m = catalog.get(model)
        return m.label if m else model

    @app.get("/api/health")
    def health():
        return {"ok": True, "backend": backend.name, "comparable": backend.comparable, "domain": dom.name}

    @app.get("/api/status")
    def status(request: Request, model: str | None = None):
        mgr = manager()
        mgr.prune()
        default, _ = picker()
        ip = client_ip(request)
        verified = gate.verified(request.cookies.get(PASS_COOKIE)) is not None
        out = guards.status(guards.visitor(ip), model or default, verified=verified)
        out["gate"] = gate.status(visitor_id(request), ip, request.cookies.get(PASS_COOKIE))
        out.update(backend=backend.name, comparable=backend.comparable, domain=dom.name,
                   queue={"waiting": mgr.queue_len, "max": guards.max_queue},
                   freshness=read_freshness(), replays=len(replays.items),
                   custom={"enabled": custom.enabled(sandbox_mode), "max_chars": custom.MAX_CHARS, "min_chars": custom.MIN_CHARS})
        if model == private_id and is_admin(request):
            # The private model is limited only by the owner's own subscription, and is not comparable.
            out.update(live=True, reason=None, comparable=False, backend=PRIVATE)
        out["admin"] = is_admin(request)
        return out

    @app.get("/api/questions")
    def questions():
        return {"domain": dom.name, "questions": [q.public() for q in dom.questions.values()]}

    @app.get("/api/models")
    def models(request: Request):
        default, entries = picker(request)
        return {"backend": backend.name, "comparable": backend.comparable, "default": default, "models": entries}

    @app.get("/api/arms")
    def arms():
        return {"default": list(dom.pair), "freshness": list(dom.freshness_arms), "arms": [a.public() for a in dom.arms.values()],
                "live_answers": oracle is not None}

    @app.get("/api/data")
    async def data_catalog():
        """The source systems' tables, columns, row counts and sample rows, for the data page."""
        return await asyncio.to_thread(data_cat.get)

    @app.get("/api/replays")
    def replay_list():
        return {"replays": replays.list()}

    @app.post("/api/verify/start")
    async def verify_start(req: VerifyStart, request: Request):
        vid = visitor_id(request)
        try:
            out = await asyncio.to_thread(gate.submit, req.email, vid, client_ip(request), i18n.lang_of(req.lang))
        except GateError as e:
            return gate_error(e)
        res = JSONResponse({"ok": True, "email": out["email"], "verified": out["verified"]})
        if out.get("token"):          # no mailer: the address is recorded and the visitor goes on at once
            res.set_cookie(PASS_COOKIE, out["token"], max_age=400 * 86400, httponly=True, samesite="lax", secure=https(request))
        return res

    @app.post("/api/verify/check")
    def verify_check(req: VerifyCheck, request: Request, response: Response):
        vid = visitor_id(request)
        try:
            token = gate.check_code(req.email, req.code, vid)
        except GateError as e:
            return gate_error(e)
        response.set_cookie(PASS_COOKIE, token, max_age=400 * 86400, httponly=True, samesite="lax", secure=https(request))
        return {"ok": True}

    @app.post("/api/runs")
    async def start(req: RunRequest, request: Request):
        lang = i18n.lang_of(req.lang)
        tr = lambda s: i18n.localize(s, lang)
        own = None
        if req.question_id == custom.ID:
            if not custom.enabled(sandbox_mode):
                return JSONResponse({"code": "custom_off", "message": tr("Your own questions are switched off on this "
                                     "server."), "replay": False}, status_code=503)
            if req.mode == "replay":
                raise HTTPException(400, "your own questions run live only")
            try:
                own = custom.question(custom.check(req.text or ""))
            except custom.Rejected as e:
                return JSONResponse({"code": "rejected", "message": tr(str(e)), "replay": False}, status_code=400)
        elif req.question_id not in dom.questions:
            raise HTTPException(404, "unknown question")
        q = own or dom.questions[req.question_id]
        ip = client_ip(request)
        vid = visitor_id(request)
        pass_token = request.cookies.get(PASS_COOKIE)
        owner = req.model == private_id and is_admin(request)
        if not owner and gate.required(vid, ip, pass_token):
            return JSONResponse({"code": "email_required", "message": tr("Please verify your e-mail address to "
                                 "keep running questions."), "replay": False}, status_code=403)
        mgr = manager()
        mgr.prune()
        default, entries = picker(request)
        model = req.model or default
        try:
            pair = mgr.pair(req.arms, q)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if req.mode == "replay":
            rec = replays.find(req.question_id, model, pair)
            if not rec:
                raise HTTPException(404, "no recording of this question yet")
            run = mgr.start_replay(rec, lang=lang)
            gate.record(run.id, vid, ip)
            return {"id": run.id, "mode": "replay"}
        if model not in {m["id"] for m in entries}:
            raise HTTPException(400, f"model {model!r} is not offered")
        if not mgr.runnable(q):
            return JSONResponse({"code": "no_live_checker", "message": tr("This question is checked against the live "
                                 "sources, and the live checker is not running."),
                                 "replay": replays.find(req.question_id, model, pair) is not None}, status_code=503)
        run_id = mgr.new_id()
        if model == private_id:      # the owner's own subscription: no budget, visitor limits, bot check or e-mail gate
            run = mgr.start(req.question_id, model, run_id=run_id, arms=pair, question=own, lang=lang)
            return {"id": run.id, "mode": "live"}
        visitor = guards.visitor(ip)
        try:
            await guards.check_bot(req.turnstile_token, ip)
            guards.admit(run_id, model, visitor, mgr.queue_len, agents=len(pair),
                         verified=gate.verified(pass_token) is not None)
        except Refused as e:
            return JSONResponse({"code": e.code, "message": tr(e.message),
                                 "replay": replays.find(req.question_id, model, pair) is not None}, status_code=e.status)

        def done(run):
            arms = (run.result or {}).get("arms", {})
            guards.finish(run.id, visitor, guards.cost(model, arms))

        run = mgr.start(req.question_id, model, run_id=run_id, on_done=done, arms=pair, question=own, lang=lang)
        gate.record(run.id, vid, ip)
        return {"id": run.id, "mode": "live"}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        run = manager().runs.get(run_id)
        if not run:
            raise HTTPException(404, "unknown run")
        return {"id": run.id, "mode": run.mode, "question": {**run.question.public(), "text": run.text or run.question.text},
                "arms": list(run.arms), "model": run.model,
                "model_label": label(run.model), "backend": run.backend, "comparable": run.comparable,
                "done": run.done, "result": run.result and {**run.result, "verdict": i18n.verdict(run.result.get("verdict"), run.lang)}}

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str, since: int = 0):
        run = manager().runs.get(run_id)
        if not run:
            raise HTTPException(404, "unknown run")

        async def gen():
            async for ev in run.stream(since):
                if ev["type"] == "verdict" and run.lang != "en":
                    ev = {**ev, "verdict": i18n.verdict(ev.get("verdict"), run.lang)}
                yield {"event": ev["type"], "id": str(ev["seq"]), "data": json.dumps(ev, default=str)}

        return EventSourceResponse(gen(), ping=15)

    web = Path(web_dir or os.environ.get("OSB_WEB_DIR", Path(__file__).resolve().parents[2] / "web" / "dist"))
    if (web / "index.html").is_file():
        if (web / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def page(path: str):
            if path.startswith("api/"):
                raise HTTPException(404, "not found")
            f = (web / path).resolve()
            if path and f.is_file() and web.resolve() in f.parents:
                return FileResponse(f)
            return FileResponse(web / "index.html")      # the page's own routes: /, /demo, /methods

    return app


def app_factory() -> FastAPI:
    """For uvicorn: uvicorn --factory osbench.api:app_factory"""
    return create_app()
