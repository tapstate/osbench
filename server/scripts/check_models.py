"""Checks the model catalog against the AWS account before models go live.

For each entry in data/models.yaml: is it available in this region, and does a one-tool Converse
probe come back with a tool call? Prints a table; exit code 1 if a public model fails.

  python scripts/check_models.py [--region us-east-1]
"""
import argparse
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osbench.backends.bedrock import rejects_temperature  # noqa: E402
from osbench.config import load_models  # noqa: E402

PROBE_TOOL = {"tools": [{"toolSpec": {
    "name": "return_answer", "description": "Return the final answer.",
    "inputSchema": {"json": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}}}}]}


def probe(rt, model_id):
    kw = dict(modelId=model_id, toolConfig=PROBE_TOOL,
              messages=[{"role": "user", "content": [{"text": "What is 2 + 3? Reply with the tool."}]}])
    note = ""
    try:
        try:
            r = rt.converse(inferenceConfig={"maxTokens": 200, "temperature": 0}, **kw)
        except Exception as e:
            if not rejects_temperature(e):
                raise
            r = rt.converse(inferenceConfig={"maxTokens": 200}, **kw)
            note = ", no temperature"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e).removeprefix('An error occurred ')[:160]}"
    uses = [b["toolUse"] for b in r["output"]["message"]["content"] if "toolUse" in b]
    if not uses:
        return False, "answered without calling the tool"
    return True, f"tool call ok ({uses[0].get('input')}{note})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default=None)
    a = ap.parse_args()
    rt = boto3.client("bedrock-runtime", region_name=a.region)
    _, models = load_models()
    failed = False
    for m in models.values():
        ok, detail = probe(rt, m.id)
        failed |= m.public and not ok
        print(f"{'OK  ' if ok else 'FAIL'} {'public ' if m.public else 'hidden '} {m.id:45} {detail}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
