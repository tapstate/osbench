"""Runs an agent on AWS Bedrock through the Converse API. Credentials come from the usual AWS chain
(on the demo VM, its IAM role); no key is stored in the app."""
from __future__ import annotations

import asyncio
import os
import time

from ..tools import TOOL_SPECS, ToolRuntime
from .base import AgentResult, Backend, Emit, Limits, Tokens


def tool_config() -> dict:
    return {"tools": [{"toolSpec": {
        "name": t["name"], "description": t["description"],
        "inputSchema": {"json": {"type": "object",
                                 "properties": {k: {"type": "string", "description": d} for k, d in t["params"].items()},
                                 "required": list(t["params"])}}}} for t in TOOL_SPECS]}


def usage_tokens(usage: dict) -> Tokens:
    return Tokens(input=usage.get("inputTokens", 0), output=usage.get("outputTokens", 0),
                  cache_read=usage.get("cacheReadInputTokens", 0), cache_write=usage.get("cacheWriteInputTokens", 0))


class BedrockBackend(Backend):
    name = "bedrock"
    comparable = True

    def __init__(self, client=None, region: str | None = None, max_output_tokens: int = 4096):
        if client is None:
            import boto3
            client = boto3.client("bedrock-runtime", region_name=region or os.environ.get("AWS_REGION", "us-east-1"))
        self.client = client
        self.max_output_tokens = max_output_tokens

    async def run(self, model: str, system: str, user: str, tools: ToolRuntime, emit: Emit,
                  limits: Limits) -> AgentResult:
        messages = [{"role": "user", "content": [{"text": user}]}]
        res = AgentResult(answer=None, stop="no_answer")
        deadline = time.monotonic() + limits.timeout_s
        cfg = tool_config()
        while True:
            if res.turns >= limits.max_turns:
                res.stop = "max_turns"
                return res
            left = deadline - time.monotonic()
            if left <= 0:
                res.stop = "timeout"
                return res
            try:
                resp = await asyncio.wait_for(asyncio.to_thread(
                    self.client.converse, modelId=model, system=[{"text": system}], messages=messages,
                    toolConfig=cfg, inferenceConfig={"maxTokens": self.max_output_tokens, "temperature": 0}), left)
            except asyncio.TimeoutError:
                res.stop = "timeout"
                return res
            except Exception as e:
                res.stop, res.error = "error", f"{type(e).__name__}: {e}"
                return res
            res.turns += 1
            turn_tokens = usage_tokens(resp.get("usage", {}))
            res.tokens.add(turn_tokens)
            msg = resp["output"]["message"]
            messages.append(msg)
            text = "".join(b.get("text", "") for b in msg["content"])
            await emit({"type": "turn", "turn": res.turns, "tokens": res.tokens.as_dict(),
                        "turn_tokens": turn_tokens.as_dict(), "text": text})
            uses = [b["toolUse"] for b in msg["content"] if "toolUse" in b]
            if not uses:
                return res          # ended without return_answer: a protocol miss, scored as wrong
            results = []
            for u in uses:
                r = await asyncio.to_thread(tools.call, u["name"], u.get("input") or {})
                res.tool_calls += 1
                await emit({"type": "tool", **r.event})
                results.append({"toolResult": {"toolUseId": u["toolUseId"], "content": [{"text": r.text}],
                                               "status": "success" if r.event["ok"] else "error"}})
                if r.answer is not None and res.answer is None:
                    res.answer, res.stop = r.answer, "answered"
            if res.answer is not None:
                return res
            messages.append({"role": "user", "content": results})
