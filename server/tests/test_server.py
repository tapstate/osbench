import asyncio
import copy
import json

import httpx
import pytest

from conftest import DIRECT_SCRIPT, STATE_SCRIPT
from osbench import checker
from osbench.api import create_app
from osbench.backends.base import Limits
from osbench.backends.bedrock import BedrockBackend
from osbench.backends.fake import FakeBackend
from osbench.config import load_domain, load_models
from osbench.runs import RunManager
from osbench.sandbox import Sandbox
from osbench.tools import PREVIEW_CHARS, Databases, ToolRuntime


def runtime(data_dir, arm="direct"):
    dom = load_domain("toy", data_dir)
    return ToolRuntime(databases=Databases(dom.arms[arm].databases), sandbox=Sandbox(mode="local"))


def test_checker():
    assert checker.holds(["count", 18], "There are 18 customers.")
    assert not checker.holds(["count", 18], "There are 180 customers.")
    assert checker.holds(["money", 5208.9, 0.01], "Average EMI: Rs 5,208.90")


def test_tools_query_store_and_python(data_dir):
    rt = runtime(data_dir)
    r = rt.call("query_db", {"db_name": "cards", "query": "SELECT * FROM cards WHERE status = 'FROZEN'"})
    assert r.event["ok"] and r.event["rows"] == 2 and r.event["system"] == "cards"
    assert "var_call_1" in r.text
    py = rt.call("execute_python", {"code": "print(len(var_call_1))"})
    assert py.event["ok"] and py.text.strip().endswith('"2\\n"')


def test_tools_preview_and_errors(data_dir):
    rt = runtime(data_dir)
    big = rt.call("query_db", {"db_name": "crm", "query": "SELECT * FROM big"})
    assert big.event["result_chars"] > PREVIEW_CHARS and big.event["context_chars"] == PREVIEW_CHARS
    assert "too long to show in full" in big.text
    bad = rt.call("query_db", {"db_name": "nope", "query": "SELECT 1"})
    assert not bad.event["ok"] and "unknown database" in bad.text
    ro = rt.call("query_db", {"db_name": "cards", "query": "DELETE FROM cards"})
    assert not ro.event["ok"]                       # opened read-only
    assert rt.call("list_db", {"db_name": "crm"}).event["rows"] == 2


def test_answer_recorded(data_dir):
    rt = runtime(data_dir)
    r = rt.call("return_answer", {"answer": "42"})
    assert r.answer == "42"


def fake():
    return FakeBackend({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT})


def test_run_and_verdict(data_dir):
    async def go():
        mgr = RunManager(load_domain("toy", data_dir), fake(), sandbox_mode="local")
        run = mgr.start("toy-1", "model-a")
        types = [ev["type"] async for ev in run.stream()]
        return run, types
    run, types = asyncio.run(go())
    assert types[0] == "queued" and types[1] == "started" and types[-1] == "verdict"
    arms, v = run.result["arms"], run.result["verdict"]
    assert arms["direct"]["correct"] and arms["tapstate"]["correct"]
    assert arms["direct"]["tool_calls"] == 5 and arms["tapstate"]["tool_calls"] == 2
    assert v["winner"] == "tapstate" and v["token_ratio"] > 1.2
    assert "median token ratio was 5.0x" in v["context"]
    assert v["comparable"] is False                 # fake backend: never stored as a recording


def test_verdict_rules(data_dir):
    from osbench.verdict import verdict
    q = load_domain("toy", data_dir).questions["toy-1"]
    arm = lambda ans, tok: {"answer": ans, "tokens": {"total": tok}, "elapsed_s": 10}
    assert verdict(q, {"direct": arm("1", 1100), "tapstate": arm("1", 1000)}, "m", True)["winner"] == "tie"
    assert verdict(q, {"direct": arm("1", 900), "tapstate": arm("7", 100)}, "m", True)["winner"] == "direct"
    assert verdict(q, {"direct": arm(None, 9), "tapstate": arm("7", 9)}, "m", True)["winner"] is None
    assert "No recorded runs" in verdict(q, {"direct": arm("1", 1), "tapstate": arm("1", 1)}, "other", True)["context"]


class StubBedrock:
    """Answers like Converse: one tool call, then return_answer."""
    def __init__(self):
        self.calls = []

    def converse(self, **kw):
        self.calls.append(copy.deepcopy(kw))
        n = len(self.calls)
        use = ({"toolUseId": "t1", "name": "query_db",
                "input": {"db_name": "state", "query": "SELECT SUM(frozen_cards) n FROM customer WHERE segment='HNI'"}}
               if n == 1 else {"toolUseId": "t2", "name": "return_answer", "input": {"answer": "1"}})
        return {"output": {"message": {"role": "assistant", "content": [{"text": "ok"}, {"toolUse": use}]}},
                "stopReason": "tool_use", "usage": {"inputTokens": 100 * n, "outputTokens": 10, "totalTokens": 0}}


def test_bedrock_backend_loop(data_dir):
    stub = StubBedrock()
    events = []

    async def emit(ev):
        events.append(ev)

    res = asyncio.run(BedrockBackend(client=stub).run("model-a", "sys", "q", runtime(data_dir, "tapstate"), emit,
                                                      Limits()))
    assert res.answer == "1" and res.stop == "answered" and res.turns == 2
    assert res.tokens.total == 100 + 200 + 20
    second = stub.calls[1]["messages"]
    assert second[-1]["content"][0]["toolResult"]["toolUseId"] == "t1"
    assert {t["toolSpec"]["name"] for t in stub.calls[0]["toolConfig"]["tools"]} == {
        "query_db", "list_db", "execute_python", "return_answer"}
    assert [e["type"] for e in events] == ["turn", "tool", "turn", "tool"]


def test_bedrock_drops_rejected_temperature(data_dir):
    class ValidationException(Exception):
        pass

    class NoTemperature(StubBedrock):
        rejected = 0

        def converse(self, **kw):
            if "temperature" in kw["inferenceConfig"]:
                self.rejected += 1
                raise ValidationException("This model doesn't support the temperature parameter.")
            return super().converse(**kw)

    async def emit(ev):
        pass

    stub = NoTemperature()
    res = asyncio.run(BedrockBackend(client=stub).run("kimi", "sys", "q", runtime(data_dir, "tapstate"), emit,
                                                      Limits()))
    assert res.stop == "answered" and res.turns == 2
    assert stub.rejected == 1        # retried once, then remembered for the model


def test_bedrock_max_turns(data_dir):
    class Loop(StubBedrock):
        def converse(self, **kw):
            self.calls.append(kw)
            return {"output": {"message": {"role": "assistant", "content": [{"toolUse": {
                "toolUseId": f"t{len(self.calls)}", "name": "list_db", "input": {"db_name": "state"}}}]}},
                "usage": {"inputTokens": 1, "outputTokens": 1}}

    async def emit(ev):
        pass

    res = asyncio.run(BedrockBackend(client=Loop()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit,
                                                        Limits(max_turns=3)))
    assert res.stop == "max_turns" and res.answer is None and res.turns == 3


def test_models_catalog_shipped():
    default, models = load_models()
    assert default in models and models[default].public
    assert not any(m.public for m in models.values() if m.provider in ("Anthropic", "OpenAI"))
    assert all(m.tool_use in ("good", "weak", "none") for m in models.values())


def test_shipped_bank_domain_loads():
    dom = load_domain("bank")
    assert set(dom.arms) == {"direct", "tapstate", "warehouse"} and dom.pair == ("direct", "tapstate")
    prepared = [q for q in dom.questions.values() if not q.freshness]
    assert len(prepared) == 12 and all(q.recorded["model"] == "claude-opus-5-5" for q in prepared)
    fresh = [q for q in dom.questions.values() if q.freshness]
    assert fresh and all(q.live and q.answer is None and "{now}" in q.text for q in fresh)
    # The direct agent's six systems are six schemas of banksrc, each through its own role.
    direct = dom.arms["direct"].databases
    assert {c["schema"] for c in direct.values()} == {"cbs", "cards", "lending", "payments", "crm", "insurance"}
    assert len({c["user"] for c in direct.values()}) == 6


def test_api_end_to_end(data_dir):
    app = create_app(backend=fake(), domain="toy", sandbox_mode="local", data_dir=data_dir)

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            qs = (await c.get("/api/questions")).json()["questions"]
            assert qs[0]["id"] == "toy-1" and "answer" not in qs[0]
            models = (await c.get("/api/models")).json()
            assert models["backend"] == "fake"
            assert (await c.post("/api/runs", json={"question_id": "nope"})).status_code == 404
            run_id = (await c.post("/api/runs", json={"question_id": "toy-1",
                                                      "model": models["default"]})).json()["id"]
            seen = []
            async with c.stream("GET", f"/api/runs/{run_id}/events") as r:
                async for line in r.aiter_lines():
                    if line.startswith("data:"):
                        seen.append(json.loads(line[5:]))
            final = (await c.get(f"/api/runs/{run_id}")).json()
            return seen, final
    seen, final = asyncio.run(go())
    assert seen[-1]["type"] == "verdict" and final["done"]
    tools = [e for e in seen if e["type"] == "tool"]
    assert {e["arm"] for e in tools} == {"direct", "tapstate"}
    assert all("rows" in e or e["tool"] in ("execute_python", "return_answer") for e in tools)


def test_close_mongo_database():
    """A pymongo Database answers any attribute with a Collection, and Collections refuse truth testing."""
    from pymongo import MongoClient
    client = MongoClient("mongodb://127.0.0.1:1/", connect=False)
    dbs = Databases({"m": {"type": "mongo", "uri": "unused", "db": "x"}})
    dbs._open["m"] = client["x"]
    closed = []
    client.close = lambda: closed.append(True)
    dbs.close()
    assert closed == [True] and not dbs._open


def test_run_finishes_when_an_arm_crashes(data_dir):
    class Crash(FakeBackend):
        async def run(self, model, system, user, tools, emit, limits):
            if "state" in tools.databases.names():
                raise RuntimeError("boom")
            return await super().run(model, system, user, tools, emit, limits)

    async def go():
        mgr = RunManager(load_domain("toy", data_dir), Crash({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT}),
                         sandbox_mode="local")
        run = mgr.start("toy-1", "model-a")
        seen = [ev async for ev in run.stream()]
        return run, seen
    run, seen = asyncio.run(asyncio.wait_for(go(), 10))
    assert run.done and seen[-1]["type"] == "verdict"
    assert {e["arm"] for e in seen if e["type"] == "done"} == {"direct", "tapstate"}
    tap = run.result["arms"]["tapstate"]
    assert tap["stop"] == "error" and "boom" in tap["error"] and tap["answer"] is None


def test_run_finishes_when_an_arm_never_returns(data_dir):
    class Hang(FakeBackend):
        async def run(self, model, system, user, tools, emit, limits):
            if "state" in tools.databases.names():
                await asyncio.Event().wait()
            return await super().run(model, system, user, tools, emit, limits)

    async def go():
        mgr = RunManager(load_domain("toy", data_dir), Hang({"cards": DIRECT_SCRIPT, "state": STATE_SCRIPT}),
                         limits=Limits(timeout_s=0.2), sandbox_mode="local", grace_s=0.1)
        run = mgr.start("toy-1", "model-a")
        return run, [ev async for ev in run.stream()]
    run, seen = asyncio.run(asyncio.wait_for(go(), 10))
    assert seen[-1]["type"] == "verdict"
    assert {e["arm"] for e in seen if e["type"] == "done"} == {"direct", "tapstate"}
    assert run.result["arms"]["tapstate"]["stop"] == "timeout"


def _run(data_dir, backend):
    async def go():
        mgr = RunManager(load_domain("toy", data_dir), backend, sandbox_mode="local")
        run = mgr.start("toy-1", "model-a")
        return run, [ev async for ev in run.stream()]
    return asyncio.run(asyncio.wait_for(go(), 10))


def test_fake_unsubmitted_final_text_counts(data_dir):
    state = [("query_db", {"db_name": "state", "query": "SELECT SUM(frozen_cards) n FROM customer WHERE segment='HNI'"}),
             ("say", {"text": "HNI customers hold 1 frozen card."})]
    run, seen = _run(data_dir, FakeBackend({"cards": DIRECT_SCRIPT, "state": state}))
    tap, direct = run.result["arms"]["tapstate"], run.result["arms"]["direct"]
    assert tap["answer"] == "HNI customers hold 1 frozen card." and tap["submitted"] is False
    assert tap["stop"] == "no_answer" and tap["correct"]
    assert direct["submitted"] is True
    done = {e["arm"]: e for e in seen if e["type"] == "done"}
    assert done["tapstate"]["submitted"] is False and done["direct"]["submitted"] is True
    assert "The Tapstate agent's answer was taken from its final message; it did not submit it." \
        in run.result["verdict"]["why"]
    assert run.result["verdict"]["winner"] in ("tapstate", "direct", "tie")


def test_no_text_and_no_submission_is_no_answer(data_dir):
    state = [("query_db", {"db_name": "state", "query": "SELECT 1"})]
    run, _ = _run(data_dir, FakeBackend({"cards": DIRECT_SCRIPT, "state": state}))
    tap = run.result["arms"]["tapstate"]
    assert tap["answer"] is None and tap["submitted"] is False and not tap["correct"]
    assert run.result["verdict"]["winner"] == "direct" and "final message" not in run.result["verdict"]["why"]


def test_bedrock_unsubmitted_final_text_counts(data_dir):
    class TextOnly(StubBedrock):
        def converse(self, **kw):
            self.calls.append(kw)
            if len(self.calls) == 1:
                return {"output": {"message": {"role": "assistant", "content": [
                    {"text": "Checking."}, {"toolUse": {"toolUseId": "t1", "name": "query_db", "input": {
                        "db_name": "state", "query": "SELECT SUM(frozen_cards) n FROM customer WHERE segment='HNI'"}}}]}},
                    "usage": {"inputTokens": 10, "outputTokens": 1}}
            return {"output": {"message": {"role": "assistant", "content": [{"text": "HNI customers hold 1 frozen card."}]}},
                    "usage": {"inputTokens": 10, "outputTokens": 1}}

    async def emit(ev):
        pass

    res = asyncio.run(BedrockBackend(client=TextOnly()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit,
                                                            Limits())).settle()
    assert res.answer == "HNI customers hold 1 frozen card." and res.submitted is False and res.stop == "no_answer"


def test_submitted_answer_wins_over_final_text(data_dir):
    async def emit(ev):
        pass
    res = asyncio.run(BedrockBackend(client=StubBedrock()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit,
                                                               Limits())).settle()
    assert res.answer == "1" and res.submitted is True


def test_bedrock_token_limit(data_dir):
    class Big(StubBedrock):
        def converse(self, **kw):
            self.calls.append(kw)
            return {"output": {"message": {"role": "assistant", "content": [{"toolUse": {
                "toolUseId": f"t{len(self.calls)}", "name": "list_db", "input": {"db_name": "state"}}}]}},
                "usage": {"inputTokens": 60_000, "outputTokens": 10}}

    async def emit(ev):
        pass

    res = asyncio.run(BedrockBackend(client=Big()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit,
                                                       Limits(max_tokens=100_000)))
    assert res.stop == "token_limit" and res.turns == 2


def test_bedrock_retries_model_error(data_dir):
    class ModelErrorException(Exception):
        pass

    class Flaky(StubBedrock):
        failures = 0

        def converse(self, **kw):
            if kw["inferenceConfig"].get("temperature") == 0:
                self.failures += 1
                raise ModelErrorException("Model produced invalid sequence as part of ToolUse.")
            return super().converse(**kw)

    class Broken(StubBedrock):
        def converse(self, **kw):
            raise ModelErrorException("Model produced invalid sequence as part of ToolUse.")

    async def emit(ev):
        pass

    res = asyncio.run(BedrockBackend(client=Flaky()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit, Limits()))
    assert res.stop == "answered" and res.answer == "1"
    res = asyncio.run(BedrockBackend(client=Broken()).run("m", "s", "q", runtime(data_dir, "tapstate"), emit, Limits()))
    assert res.stop == "error" and "ModelErrorException" in res.error


def test_python_runs_with_nothing_stored():
    """The first tool call can be execute_python, before any result is stored."""
    assert Sandbox(mode="local").run("print(6 * 7)", {}).strip() == "42"


def test_bedrock_temperature_rejection_race(data_dir):
    """Both agents start at once: the other agent may already have marked the model as rejecting
    temperature while this agent's request (sent with it) is still failing."""
    class ValidationException(Exception):
        pass

    backend = BedrockBackend(client=None)

    class Racy(StubBedrock):
        def converse(self, **kw):
            if "temperature" in kw["inferenceConfig"]:
                backend.no_temperature.add(kw["modelId"])      # the other agent got there first
                raise ValidationException("This model doesn't support the temperature field.")
            return super().converse(**kw)

    backend.client = Racy()

    async def emit(ev):
        pass

    res = asyncio.run(backend.run("kimi", "s", "q", runtime(data_dir, "tapstate"), emit, Limits()))
    assert res.stop == "answered", res.error


def test_tool_event_carries_a_small_sample(data_dir):
    rt = runtime(data_dir)
    r = rt.call("query_db", {"db_name": "crm", "query": "SELECT * FROM big"})
    assert r.event["sample"]["columns"] == ["x"] and len(r.event["sample"]["rows"]) == 5
    assert len(r.event["sample"]["rows"][0][0]) <= 61
    t = rt.call("list_db", {"db_name": "crm"})
    assert "customers" in t.event["preview"]
    assert "sample" not in rt.call("return_answer", {"answer": "1"}).event


def test_bedrock_throttling_is_reported_plainly(data_dir):
    class ThrottlingException(Exception):
        pass

    class Throttled(StubBedrock):
        def converse(self, **kw):
            raise ThrottlingException("Too many requests, please wait before trying again.")

    async def emit(ev):
        pass

    res = asyncio.run(BedrockBackend(client=Throttled()).run("kimi", "s", "q", runtime(data_dir, "tapstate"), emit, Limits()))
    assert res.stop == "throttled" and res.error.startswith("Bedrock throttled")
