"""Development backend: runs the agent through Claude Code in headless mode, signed in with the
developer's own Claude subscription. For local development and personal testing only, never the
public site.

Its token counts are not comparable with Bedrock's: Claude Code adds its own instructions and tool
definitions to every turn. The page labels these runs, and they are never stored as recordings.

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
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=tmp, env=env, stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            proc.stdin.write(user.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            done = asyncio.Event()
            tail = asyncio.create_task(self._tail(events, emit, res, done))
            final = None
            try:
                async with asyncio.timeout(limits.timeout_s):
                    async for raw in proc.stdout:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("type") == "assistant":
                            res.turns += 1
                            u = (msg.get("message") or {}).get("usage") or {}
                            text = "".join(b.get("text", "") for b in msg["message"].get("content", [])
                                           if b.get("type") == "text")
                            res.note_text(text)
                            await emit({"type": "turn", "turn": res.turns, "text": text,
                                        "turn_tokens": _tokens(u).as_dict()})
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
                res.tokens = _tokens(final.get("usage") or {})
                res.turns = final.get("num_turns") or res.turns
                if final.get("is_error") and res.answer is None and res.stop != "timeout":
                    res.stop, res.error = "error", str(final.get("result") or "")[:300]
                elif final.get("subtype") == "error_max_turns" and res.answer is None:
                    res.stop = "max_turns"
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
