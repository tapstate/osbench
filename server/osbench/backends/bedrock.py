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


MODEL_ERROR_RETRIES = 2
RETRY_TEMPERATURE = 0.5


THROTTLED = {"ThrottlingException", "ServiceQuotaExceededException", "TooManyRequestsException"}
THROTTLED_TEXT = ("Bedrock throttled this model: too many requests for its quota on this account, even after "
                  "retrying. Try again in a minute, or pick another model.")


def rejects_temperature(e: Exception) -> bool:
    """Some Bedrock models (e.g. Kimi K3) refuse any temperature value with a ValidationException."""
    return type(e).__name__ == "ValidationException" and "temperature" in str(e)


class BedrockBackend(Backend):
    name = "bedrock"
    comparable = True

    def __init__(self, client=None, region: str | None = None, max_output_tokens: int = 4096):
        if client is None:
            import boto3
            from botocore.config import Config
            # Throttling is common on shared cross-region profiles (Kimi K3 through "global."): back off
            # and retry well past botocore's default of 2 retries before giving up on the turn.
            client = boto3.client("bedrock-runtime", region_name=region or os.environ.get("AWS_REGION", "us-east-1"),
                                  config=Config(retries={"mode": "adaptive", "max_attempts": 10}, read_timeout=120))
        self.client = client
        self.max_output_tokens = max_output_tokens
        self.no_temperature: set[str] = set()    # models that reject the temperature setting

    def _inference(self, model: str) -> dict:
        cfg = {"maxTokens": self.max_output_tokens}
        if model not in self.no_temperature:
            cfg["temperature"] = 0
        return cfg

    def _converse(self, model: str, **kw):
        """One Converse call. A model that rejects `temperature` is retried, and remembered, without it;
        a ModelErrorException (e.g. Nova's "Model produced invalid sequence as part of ToolUse") is
        retried up to MODEL_ERROR_RETRIES times, sampling at RETRY_TEMPERATURE for that call only."""
        attempt = 0
        while True:
            cfg = self._inference(model)
            if attempt and "temperature" in cfg:
                cfg["temperature"] = RETRY_TEMPERATURE     # at 0 the same request fails the same way
            try:
                return self.client.converse(modelId=model, inferenceConfig=cfg, **kw)
            except Exception as e:
                if "temperature" in cfg and rejects_temperature(e):
                    # The set may already hold the model: both agents send their first call at once.
                    self.no_temperature.add(model)
                    continue
                if type(e).__name__ == "ModelErrorException" and attempt < MODEL_ERROR_RETRIES:
                    attempt += 1
                    time.sleep(0.2 * attempt)
                    continue
                raise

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
            if res.tokens.total >= limits.max_tokens:
                res.stop = "token_limit"
                return res
            left = deadline - time.monotonic()
            if left <= 0:
                res.stop = "timeout"
                return res
            try:
                resp = await asyncio.wait_for(asyncio.to_thread(
                    self._converse, model, system=[{"text": system}], messages=messages, toolConfig=cfg), left)
            except asyncio.TimeoutError:
                res.stop = "timeout"
                return res
            except Exception as e:
                if type(e).__name__ in THROTTLED:
                    res.stop, res.error = "throttled", THROTTLED_TEXT
                else:
                    res.stop, res.error = "error", f"{type(e).__name__}: {e}"
                return res
            res.turns += 1
            turn_tokens = usage_tokens(resp.get("usage", {}))
            res.tokens.add(turn_tokens)
            msg = resp["output"]["message"]
            messages.append(msg)
            text = "".join(b.get("text", "") for b in msg["content"])
            res.note_text(text)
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
