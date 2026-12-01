"""The e-mail gate: runs counted on the server, codes mailed and checked, the tester notice."""
import asyncio
import re

import httpx
import pytest

from osbench.api import create_app
from osbench.gate import Gate, GateError, LogMailer, normalize
from test_webapp import fake, guards


def gate(after=2, notify="tj@example.com"):
    return Gate(":memory:", LogMailer(), after=after, notify=notify, salt="s")


def code_of(mailer: LogMailer, to: str) -> str:
    body = [b for t, _, b in mailer.sent if t == to][-1]
    return re.search(r"\b(\d{6})\b", body).group(1)


def test_normalize():
    assert normalize("  Ann@Example.COM ") == "Ann@example.com"
    for bad in ("", "ann", "ann@", "@x.com", "a b@x.com", "ann@x", "a@x.com, b@y.com", "x" * 300 + "@x.com"):
        with pytest.raises(GateError):
            normalize(bad)


def test_counting_by_cookie_or_address():
    g = gate(after=2)
    assert not g.required("v1", "1.1.1.1", None)
    g.record("r1", "v1", "1.1.1.1")
    g.record("r2", "v1", "1.1.1.1")
    assert g.required("v1", "1.1.1.1", None)
    assert g.required(None, "1.1.1.1", None)          # cookie cleared, same address
    assert g.required("v1", "2.2.2.2", None)          # new address, same cookie
    assert not g.required("v2", "2.2.2.2", None)


def test_code_flow_and_notice():
    g = gate()
    email = g.send_code("Ann@Example.com", "v1", "1.1.1.1", "ja")
    assert email == "Ann@example.com"
    to = [t for t, _, _ in g.mailer.sent]
    assert to == ["Ann@example.com", "tj@example.com"]
    code = code_of(g.mailer, email)
    notice = g.mailer.sent[1]
    assert "Ann@example.com" in notice[1] and code not in notice[2]
    assert "確認コード" in g.mailer.sent[0][1]
    with pytest.raises(GateError) as e:
        g.check_code(email, "000000" if code != "000000" else "111111", "v1")
    assert e.value.code == "wrong_code" and e.value.extra["attempts_left"] == 4
    token = g.check_code(email, code[:3] + " " + code[3:], "v1")
    assert g.verified(token) == email
    for i in range(3):
        g.record(f"r{i}", "v1", "1.1.1.1")
    assert not g.required("v1", "1.1.1.1", token)
    assert g.required("v1", "1.1.1.1", "forged")
    with pytest.raises(GateError):                    # a code works once
        g.check_code(email, code, "v1")


def test_attempts_and_rate_limits():
    g = gate(notify=None)
    g.send_code("a@x.com", "v1", "1.1.1.1")
    code = code_of(g.mailer, "a@x.com")
    with pytest.raises(GateError) as e:
        g.send_code("a@x.com", "v1", "1.1.1.1")
    assert e.value.code == "too_soon"
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        with pytest.raises(GateError):
            g.check_code("a@x.com", wrong, "v1")
    with pytest.raises(GateError) as e:
        g.check_code("a@x.com", code, "v1")           # locked after 5 wrong codes
    assert e.value.code == "expired"
    for i in range(4):
        g.send_code(f"b{i}@x.com", "v1", "1.1.1.1")
    with pytest.raises(GateError) as e:
        g.send_code("c@x.com", "v1", "1.1.1.1")       # 5 sends an hour per visitor
    assert e.value.code == "too_many"


def test_mail_failure():
    class Broken(LogMailer):
        def send(self, *a):
            raise RuntimeError("ses down")
    g = Gate(":memory:", Broken(), after=1)
    with pytest.raises(GateError) as e:
        g.send_code("a@x.com", "v", "1.1.1.1")
    assert e.value.code == "mail_failed" and e.value.status == 502


def test_gate_off_without_mailer():
    g = Gate(":memory:", None, after=1)
    g.record("r1", "v", "1.1.1.1")
    assert not g.enabled and not g.required("v", "1.1.1.1", None)


def test_api_gate(data_dir):
    g = gate(after=2)
    app = create_app(backend=fake(), domain="toy", sandbox_mode="local", data_dir=data_dir,
                     guards=guards(per_visitor=2, per_verified=10), gate=g)

    async def wait_done(c, run_id):
        for _ in range(200):
            if (await c.get(f"/api/runs/{run_id}")).json()["done"]:
                return
            await asyncio.sleep(0.05)

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            st = (await c.get("/api/status")).json()
            assert st["gate"] == {"enabled": True, "after": 2, "used": 0, "verified": False, "required": False}
            assert "osb_v" in c.cookies
            for _ in range(2):
                r = await c.post("/api/runs", json={"question_id": "toy-1", "model": "opus"})
                assert r.status_code == 200, r.text
                await wait_done(c, r.json()["id"])
            st = (await c.get("/api/status")).json()
            assert st["gate"]["required"] and st["gate"]["used"] == 2
            r = await c.post("/api/runs", json={"question_id": "toy-1", "model": "opus", "lang": "zh"})
            assert r.status_code == 403 and r.json()["code"] == "email_required"
            assert "邮箱" in r.json()["message"]
            # a new browser from the same address is still gated
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c2:
                r2 = await c2.post("/api/runs", json={"question_id": "toy-1", "model": "opus"})
                assert r2.status_code == 403
            r = await c.post("/api/verify/start", json={"email": "bad"})
            assert r.status_code == 400 and r.json()["code"] == "invalid_email"
            r = await c.post("/api/verify/start", json={"email": "ann@x.com", "lang": "en"})
            assert r.json() == {"ok": True, "email": "ann@x.com"}
            assert [t for t, _, _ in g.mailer.sent] == ["ann@x.com", "tj@example.com"]
            r = await c.post("/api/verify/check", json={"email": "ann@x.com", "code": "12"})
            assert r.status_code == 400 and r.json()["code"] == "wrong_code"
            r = await c.post("/api/verify/check", json={"email": "ann@x.com", "code": code_of(g.mailer, "ann@x.com")})
            assert r.json() == {"ok": True} and "osb_pass" in c.cookies
            st = (await c.get("/api/status")).json()
            assert st["gate"]["verified"] and not st["gate"]["required"]
            assert st["visitor"]["per_day"] == 10 and st["live"]          # a verified visitor's larger allowance
            r = await c.post("/api/runs", json={"question_id": "toy-1", "model": "opus"})
            assert r.status_code == 200, r.text
            await wait_done(c, r.json()["id"])
    asyncio.run(go())
