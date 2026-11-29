"""Cost guards, the replay library, the status endpoint and serving the built pages."""
import asyncio
import json

import httpx
import pytest

from conftest import DIRECT_SCRIPT, STATE_SCRIPT
from osbench.api import create_app
from osbench.backends.fake import FakeBackend
from osbench.config import load_domain
from osbench.guards import Guards, Ledger, Price, Refused
from osbench.replays import ReplayLibrary, file_name
from osbench.runs import RunManager


def fake():
    return FakeBackend({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT})


def guards(**kw):
    return Guards(Ledger(":memory:"), {"opus": Price(1.0, 4.0), "model-a": Price(1.0, 4.0)}, **kw)


def test_price_counts_cache_as_input():
    assert Price(1.0, 4.0).cost({"input": 500_000, "cache_read": 500_000, "output": 250_000}) == pytest.approx(2.0)


def test_budget_reservation_and_settle():
    g = guards(daily_usd=1.0, reserve_tokens=400_000)          # $0.40 reserved per run
    g.admit("r1", "opus", "v1", 0)
    g.finish("r1", "v1", 0.05)
    g.admit("r2", "opus", "v2", 0)
    assert g.ledger.spent() == pytest.approx(0.45)
    with pytest.raises(Refused) as e:                          # 0.45 + 0.40 + 0.40 > 1.0
        g.admit("r3", "opus", "v3", 0)
        g.admit("r4", "opus", "v4", 0)
    assert e.value.code == "budget"


def test_visitor_limits_and_queue():
    g = guards(per_visitor=2, max_queue=1)
    g.admit("a", "opus", "v", 0)
    with pytest.raises(Refused) as e:
        g.admit("b", "opus", "v", 0)
    assert e.value.code == "one_at_a_time"
    g.finish("a", "v", 0.01)
    g.admit("b", "opus", "v", 0)
    g.finish("b", "v", 0.01)
    with pytest.raises(Refused) as e:
        g.admit("c", "opus", "v", 0)
    assert e.value.code == "visitor_limit"
    with pytest.raises(Refused) as e:
        g.admit("d", "opus", "other", 1)
    assert e.value.code == "busy"
    with pytest.raises(Refused) as e:
        g.admit("d", "unknown-model", "other", 0)
    assert e.value.code == "unpriced"
    off = guards(live=False)
    with pytest.raises(Refused) as e:
        off.admit("x", "opus", "v", 0)
    assert e.value.code == "live_off" and e.value.status == 503
    assert off.status("v", "opus")["live"] is False


def test_visitor_is_hashed():
    g = guards()
    v = g.visitor("203.0.113.9")
    assert "203" not in v and v == g.visitor("203.0.113.9") and v != g.visitor("203.0.113.10")


def record_toy(data_dir):
    """Makes a real recording of the toy question with the fake backend."""
    async def go():
        mgr = RunManager(load_domain("toy", data_dir), fake(), sandbox_mode="local")
        run = mgr.start("toy-1", "model-a")
        async for _ in run.stream():
            pass
        return ReplayLibrary.save(data_dir / "toy" / "replays", run, "Model A")
    return asyncio.run(go())


def test_record_and_replay(data_dir):
    path = record_toy(data_dir)
    assert path.name == file_name("toy-1", "model-a")
    lib = ReplayLibrary(data_dir / "toy" / "replays")
    rec = lib.find("toy-1", "some-other-model")                 # falls back to any recording of the question
    assert rec and rec.model == "model-a" and lib.list()[0]["winner"] == "tapstate"
    assert all(e["type"] != "queued" for e in rec.events) and rec.events[0]["t"] == 0

    async def go():
        mgr = RunManager(load_domain("toy", data_dir), fake(), sandbox_mode="local")
        run = mgr.start_replay(rec, speed=100)
        return run, [e async for e in run.stream()]
    run, evs = asyncio.run(go())
    assert evs[0]["type"] == "started" and evs[0]["mode"] == "replay" and evs[-1]["type"] == "verdict"
    assert run.result["verdict"]["winner"] == "tapstate" and run.mode == "replay"


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def drain(c, run_id):
    async with c.stream("GET", f"/api/runs/{run_id}/events") as r:
        async for _ in r.aiter_lines():
            pass


def test_api_guards_and_replay_fallback(data_dir):
    record_toy(data_dir)
    g = guards(per_visitor=1)
    app = create_app(backend=fake(), domain="toy", sandbox_mode="local", data_dir=data_dir, guards=g)

    async def go():
        async with client(app) as c:
            st = (await c.get("/api/status")).json()
            assert st["live"] and st["visitor"]["runs_left"] == 1 and st["replays"] == 1
            assert st["budget"]["daily_usd"] == 30
            first = (await c.post("/api/runs", json={"question_id": "toy-1"})).json()
            assert first["mode"] == "live"
            await drain(c, first["id"])
            spent = g.ledger.spent()
            assert 0 < spent < g.estimate("opus")                # reservation replaced by the real cost
            refused = await c.post("/api/runs", json={"question_id": "toy-1"})
            assert refused.status_code == 429
            assert refused.json() == {"code": "visitor_limit", "message": refused.json()["message"], "replay": True}
            st = (await c.get("/api/status")).json()
            assert not st["live"] and st["reason"] == "visitor_limit"
            rep = (await c.post("/api/runs", json={"question_id": "toy-1", "mode": "replay"})).json()
            assert rep["mode"] == "replay"
            await drain(c, rep["id"])
            got = (await c.get(f"/api/runs/{rep['id']}")).json()
            assert got["done"] and got["mode"] == "replay" and got["result"]["verdict"]["winner"] == "tapstate"
            assert len((await c.get("/api/replays")).json()["replays"]) == 1
    asyncio.run(go())


def test_freshness_and_pages(data_dir, tmp_path, monkeypatch):
    fresh = tmp_path / "fresh.json"
    import time
    fresh.write_text(json.dumps({"updated_at": time.time(), "last_write": "2026-11-29T13:02:41Z",
                                 "lag_s": 0.6, "events_today": 47912}))
    monkeypatch.setenv("OSB_FRESHNESS_FILE", str(fresh))
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>OSBench</title>")
    (web / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(backend=fake(), domain="toy", sandbox_mode="local", data_dir=data_dir, guards=guards(),
                     web_dir=web)

    async def go():
        async with client(app) as c:
            st = (await c.get("/api/status")).json()
            assert st["freshness"]["live"] and st["freshness"]["events_today"] == 47912
            for path in ("/", "/demo", "/methods"):
                r = await c.get(path)
                assert r.status_code == 200 and "OSBench" in r.text
            assert (await c.get("/assets/app.js")).text == "console.log(1)"
            assert (await c.get("/api/nope")).status_code == 404
            assert (await c.get("/../../etc/passwd")).status_code in (200, 404)
    asyncio.run(go())


def test_verdict_cites_same_model_recording(data_dir):
    from osbench.verdict import verdict
    q = load_domain("toy", data_dir).questions["toy-1"]
    arm = lambda tok: {"answer": "1", "tokens": {"total": tok}, "elapsed_s": 5}
    ref = {"model": "nova", "recorded_at": "2026-11-29T14:00:00+00:00", "tokens": {"direct": 30000, "tapstate": 10000}}
    v = verdict(q, {"direct": arm(3000), "tapstate": arm(1000)}, "nova", True, ref)
    assert "recorded run of this question with this model (2026-11-29)" in v["context"] and "3.0x" in v["context"]
    v = verdict(q, {"direct": arm(3000), "tapstate": arm(1000)}, "other", True, ref)
    assert "No recorded runs" in v["context"]
