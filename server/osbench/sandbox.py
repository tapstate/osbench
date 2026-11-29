"""Runs the agent's Python code away from the server.

docker (the default and the only mode for the public site): a fresh container per call with no
network, 1 CPU, 512 MB and a 30 s limit; the stored results are mounted read-only as JSON.
local: a plain subprocess, for tests and local development only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

PRELUDE = """
import json, pathlib
for _p in sorted(pathlib.Path({store!r}).glob('*.json')):
    globals()[_p.stem] = json.loads(_p.read_text())
globals().pop("_p", None)
"""


class SandboxError(RuntimeError):
    pass


class Sandbox:
    def __init__(self, mode: str | None = None, image: str | None = None, timeout_s: int = 30):
        self.mode = mode or os.environ.get("OSB_SANDBOX", "docker")
        self.image = image or os.environ.get("OSB_SANDBOX_IMAGE", "python-data:3.12")
        self.timeout_s = timeout_s

    def run(self, code: str, storage: dict) -> str:
        # The stored results are written where the Docker daemon can see them (not a service's private /tmp).
        base = os.environ.get("OSB_SANDBOX_TMP") or None
        if base:
            Path(base).mkdir(parents=True, exist_ok=True)
        name = f"osb-py-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(prefix="osb-py-", dir=base) as tmp:
            store = Path(tmp) / "store"
            store.mkdir()
            for key, value in storage.items():
                (store / f"{key}.json").write_text(json.dumps(value, default=str))
            if self.mode == "docker":
                script = PRELUDE.format(store="/store") + "\n" + code
                os.chmod(tmp, 0o755)
                os.chmod(store, 0o755)
                for f in store.iterdir():
                    os.chmod(f, 0o644)
                cmd = ["docker", "run", "--rm", "-i", "--name", name, "--network", "none", "--cpus", "1",
                       "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "128", "--read-only",
                       "--tmpfs", "/tmp:size=64m", "--user", "65534:65534", "--cap-drop", "ALL",
                       "--security-opt", "no-new-privileges", "-v", f"{store}:/store:ro", self.image, "python", "-"]
            elif self.mode == "local":
                script = PRELUDE.format(store=str(store)) + "\n" + code
                cmd = [sys.executable, "-I", "-"]
            else:
                raise SandboxError(f"unknown sandbox mode {self.mode!r}")
            try:
                p = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=self.timeout_s,
                                   cwd=tmp)
            except subprocess.TimeoutExpired:
                if self.mode == "docker":     # stopping the client does not stop the container
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
                raise SandboxError(f"the code ran longer than {self.timeout_s} s and was stopped")
            out = (p.stdout or "") + (("\n" + p.stderr) if p.returncode else "")
            if p.returncode:
                raise SandboxError(out.strip()[-4000:] or f"exit code {p.returncode}")
            return out
