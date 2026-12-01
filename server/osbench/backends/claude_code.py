"""Claude Code in headless mode (`claude -p`), signed in with the owner's own Claude subscription. Used
as the whole backend for local development (OSB_BACKEND=claude-code), or as the private "Claude Code
headless" model next to Bedrock for the owner's self-testing (api.py, OSB_ADMIN_TOKEN). Never offered
to visitors.

Measured like the Bedrock backend: a turn is one model call (one assistant message id in Claude
Code's stream), its tokens are that call's usage as the API reports it, and the same turn, token and
time limits stop the agent. Our system prompt replaces Claude Code's and its built-in tools are off,
so the agent sees only our four tools; Claude Code still adds a little context of its own to every
call (about 1,500 tokens, measured with an empty question), so totals run somewhat higher than the
same model would use through Bedrock. The page labels these runs as not comparable, and they are
never stored as recordings.

The four tools are served to Claude Code by osbench.mcp_server, which writes each tool event to a
JSONL file that this backend tails and forwards.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ..tools import TOOL_SPECS, ToolRuntime
from .base import AgentResult, Backend, Emit, Limits, Tokens

SERVER = "osb"


class ClaudeCodeBackend(Backend):
    name = "claude-code"
    comparable = False

    def __init__(self, claude: str | None = None):
        self.claude = claude or os.environ.get("OSB_CLAUDE_BIN") or shutil.which("claude") or "claude"

    async def run(self, model: str, system: str, user: str, tools: ToolRuntime, emit: Emit,
                  limits: Limits) -> AgentResult:
        res = AgentResult(answer=None, stop="no_answer")
        with tempfile.TemporaryDirectory(prefix="osb-cc-") as tmp:
            tmp = Path(tmp)
            events = tmp / "events.jsonl"
            events.touch()
            (tmp / "system.txt").write_text(system)
            (tmp / "runtime.json").write_text(json.dumps({"databases": tools.databases.config,
                                                          "sandbox": tools.sandbox.mode}))
            (tmp / "mcp.json").write_text(json.dumps({"mcpServers": {SERVER: {
                "command": sys.executable,
                "args": ["-m", "osbench.mcp_server", "--runtime", str(tmp / "runtime.json"), "--events", str(events)],
                "env": {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_HOST", "PYTHONPATH")
                        or k.startswith("OSB_")} | {"PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            }}}))
            cmd = [self.claude, "-p", "--output-format", "stream-json", "--verbose", "--model", model,
                   "--system-prompt-file", str(tmp / "system.txt"), "--tools", "", "--strict-mcp-config",
                   "--mcp-config", str(tmp / "mcp.json"),
                   "--allowedTools", ",".join(f"mcp__{SERVER}__{t['name']}" for t in TOOL_SPECS),
                   "--setting-sources", "", "--max-turns", str(limits.max_turns), "--no-session-persistence"]
            env = {k: v for k, v in os.environ.items()
                   if not (k.startswith("CLAUDE") or k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"))}
            # Claude Code cuts long MCP results short (25,000 tokens by default); Bedrock agents get the
            # tool's text whole, so lift the cap. Our tools already limit what they return.
            env["MAX_MCP_OUTPUT_TOKENS"] = "1000000"
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=tmp, env=env, stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            proc.stdin.write(user.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            done = asyncio.Event()
            tail = asyncio.create_task(self._tail(events, emit, res, done))
            final = None
            seen: set[str] = set()      # one model call can arrive as several assistant messages, one per block
            per_call = Tokens()
            try:
                async with asyncio.timeout(limits.timeout_s):
                    async for raw in proc.stdout:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("type") == "assistant":
                            m = msg.get("message") or {}
                            text = "".join(b.get("text", "") for b in m.get("content", []) if b.get("type") == "text")
                            res.note_text(text)
                            mid = m.get("id") or f"call-{len(seen)}"
                            if mid in seen:
                                continue
                            seen.add(mid)
                            res.turns += 1
                            t = _tokens(m.get("usage") or {})
                            per_call.add(t)
                            await emit({"type": "turn", "turn": res.turns, "text": text,
                                        "tokens": per_call.as_dict(), "turn_tokens": t.as_dict()})
                            if per_call.total >= limits.max_tokens:
                                proc.kill()
                                res.stop = "token_limit"
                                break
                        elif msg.get("type") == "result":
                            final = msg
                    await proc.wait()
            except TimeoutError:
                proc.kill()
                res.stop = "timeout"
            done.set()
            await tail
            if final:
                if not final.get("is_error") and isinstance(final.get("result"), str):
                    res.note_text(final["result"])
                # The per-call sum, as for Bedrock; Claude Code's own total if no call reported usage.
                res.tokens = per_call if per_call.total else _tokens(final.get("usage") or {})
                res.turns = res.turns or final.get("num_turns") or 0
                if final.get("is_error") and res.answer is None and res.stop != "timeout":
                    res.stop, res.error = "error", str(final.get("result") or "")[:300]
                elif final.get("subtype") == "error_max_turns" and res.answer is None:
                    res.stop = "max_turns"
            elif per_call.total:
                res.tokens = per_call
        return res

    async def _tail(self, path: Path, emit: Emit, res: AgentResult, done: asyncio.Event):
        pos = 0
        while True:
            with path.open() as f:
                f.seek(pos)
                lines = f.readlines()
                pos = f.tell()
            for line in lines:
                if not line.endswith("\n"):
                    pos -= len(line.encode())
                    break
                ev = json.loads(line)
                res.tool_calls += 1
                if ev.get("answer") is not None and res.answer is None:
                    res.answer, res.stop = ev.pop("answer"), "answered"
                ev.pop("answer", None)
                await emit({"type": "tool", **ev})
            if done.is_set() and not lines:
                return
            await asyncio.sleep(0.1)


def _tokens(u: dict) -> Tokens:
    return Tokens(input=u.get("input_tokens", 0), output=u.get("output_tokens", 0),
                  cache_read=u.get("cache_read_input_tokens", 0), cache_write=u.get("cache_creation_input_tokens", 0))
