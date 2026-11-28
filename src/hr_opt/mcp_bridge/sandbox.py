"""Run agent-written Python in a subprocess, with generated tool modules importable.

This is process isolation for robustness (crashes, timeouts, huge outputs), not a security
boundary: the code runs with the developer's permissions and env. Do not point the agent at
untrusted input without a real sandbox (container) around it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

MAX_OUTPUT_CHARS = 8_000


@dataclass
class RunResult:
    stdout: str
    stderr: str
    returncode: int
    timed_out: bool = False

    def for_model(self) -> str:
        """Compact, truncated rendering for the model's context."""
        if self.timed_out:
            return f"TIMEOUT\n{_clip(self.stdout)}\n{_clip(self.stderr)}".strip()
        body = _clip(self.stdout) or "(no output — print() what you need to see)"
        if self.returncode != 0:
            body += f"\n--- exit code {self.returncode} ---\n{_clip(self.stderr)}"
        return body


def _clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} chars truncated] ...\n{text[-half:]}"


def run_python(
    code: str,
    *,
    servers_root: Path,
    workdir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: float = 300.0,
) -> RunResult:
    workdir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **(extra_env or {})}
    # Make `import servers.<name>` work from the repo root parent of servers_root.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(servers_root.resolve().parent), env.get("PYTHONPATH", "")]
    ).strip(os.pathsep)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        return RunResult(
            stdout=(e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""),
            stderr=(e.stderr or b"").decode() if isinstance(e.stderr, bytes) else (e.stderr or ""),
            returncode=-1,
            timed_out=True,
        )
    return RunResult(proc.stdout, proc.stderr, proc.returncode)
