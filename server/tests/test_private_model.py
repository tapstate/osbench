import asyncio
import json
import os
import stat
import sys

from conftest import DIRECT_SCRIPT, STATE_SCRIPT
from osbench.api import create_app
from osbench.backends.base import Limits
from osbench.backends.claude_code import ClaudeCodeBackend
from osbench.backends.fake import FakeBackend
from test_webapp import client, drain, guards

KEY = "s3cret-key"


def backends():
    main = FakeBackend({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT})
    main.name = "bedrock"
    cc = FakeBackend({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT})
    cc.name, cc.comparable = "claude-code", False
    return main, cc


def test_private_model_only_with_the_admin_key(data_dir, monkeypatch):
    monkeypatch.setenv("OSB_ADMIN_TOKEN", KEY)
    main, cc = backends()
    g = guards(per_visitor=0)               # visitors have no live runs left; the owner's private runs still go
    app = create_app(backend=main, domain="toy", sandbox_mode="local", data_dir=data_dir, guards=g, private_backend=cc)
    admin = {"x-osb-admin": KEY}

    async def go():
        async with client(app) as c:
            public = (await c.get("/api/models")).json()["models"]
            assert not any(m.get("private") for m in public)
            wrong = (await c.get("/api/models", headers={"x-osb-admin": "nope"})).json()["models"]
            assert not any(m.get("private") for m in wrong)
            mine = (await c.get("/api/models", headers=admin)).json()["models"]
            priv = [m for m in mine if m.get("private")]
            assert [m["id"] for m in priv] == ["claude-code:opus"]
            st = (await c.get("/api/status?model=claude-code:opus", headers=admin)).json()
            assert st["live"] and st["admin"] and st["comparable"] is False
            assert (await c.get("/api/status")).json()["admin"] is False
            no = await c.post("/api/runs", json={"question_id": "toy-1", "model": "claude-code:opus"})
            assert no.status_code == 400                                  # not offered without the key
            run = (await c.post("/api/runs", json={"question_id": "toy-1", "model": "claude-code:opus"},
                                headers=admin)).json()
            await drain(c, run["id"])
            got = (await c.get(f"/api/runs/{run['id']}")).json()
            assert got["backend"] == "claude-code" and got["comparable"] is False
            assert got["model_label"] == "Claude Code headless (opus)"
            assert got["result"]["verdict"]["winner"] == "tapstate"
            assert g.ledger.spent() == 0                                   # nothing booked on the budget
    asyncio.run(go())


def test_no_private_model_without_a_key(data_dir, monkeypatch):
    monkeypatch.delenv("OSB_ADMIN_TOKEN", raising=False)
    main, cc = backends()
    app = create_app(backend=main, domain="toy", sandbox_mode="local", data_dir=data_dir, guards=guards(),
                     private_backend=cc)

    async def go():
        async with client(app) as c:
            ms = (await c.get("/api/models", headers={"x-osb-admin": ""})).json()["models"]
            assert not any(m.get("private") for m in ms)
    asyncio.run(go())


FAKE_CLAUDE = r'''#!{py}
import json, sys
sys.stdin.read()
def out(m): print(json.dumps(m), flush=True)
u1 = {"input_tokens": 3, "output_tokens": 40, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 1500}
u2 = {"input_tokens": 2, "output_tokens": 30, "cache_read_input_tokens": 1500, "cache_creation_input_tokens": 200}
out({"type": "system", "subtype": "init"})
# One model call streamed as two assistant messages (a text block, then a tool call): one turn.
out({"type": "assistant", "message": {"id": "msg_1", "usage": u1, "content": [{"type": "text", "text": "Looking."}]}})
out({"type": "assistant", "message": {"id": "msg_1", "usage": u1, "content": [{"type": "tool_use", "name": "mcp__osb__list_db", "input": {}}]}})
out({"type": "user", "message": {"content": []}})
out({"type": "assistant", "message": {"id": "msg_2", "usage": u2, "content": [{"type": "text", "text": "The answer is 1."}]}})
# Claude Code's own total, here deliberately different, to show the per-call sum is what counts.
out({"type": "result", "subtype": "success", "num_turns": 3, "result": "The answer is 1.", "is_error": False,
     "usage": {"input_tokens": 999, "output_tokens": 999}})
'''


class StubTools:
    class databases:
        config = {}

    class sandbox:
        mode = "local"


def run_fake(tmp_path, limits):
    exe = tmp_path / "claude"
    exe.write_text(FAKE_CLAUDE.replace("{py}", sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    events = []

    async def emit(ev):
        events.append(ev)
    res = asyncio.run(ClaudeCodeBackend(claude=str(exe)).run("opus", "sys", "q", StubTools(), emit, limits))
    return res, events


def test_claude_code_counts_one_turn_per_model_call(tmp_path):
    res, events = run_fake(tmp_path, Limits())
    turns = [e for e in events if e["type"] == "turn"]
    assert res.turns == 2 and [e["turn"] for e in turns] == [1, 2]
    assert turns[0]["turn_tokens"]["total"] == 1543 and turns[1]["tokens"]["total"] == 1543 + 1732
    assert res.tokens.total == 1543 + 1732 and res.tokens.cache_read == 1500


def test_claude_code_stops_at_the_token_limit(tmp_path):
    res, _ = run_fake(tmp_path, Limits(max_tokens=1000))
    assert res.stop == "token_limit" and res.turns == 1
