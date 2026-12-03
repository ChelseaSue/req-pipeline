#!/usr/bin/env python
"""Entry point of the req-pipeline skill: python <skill folder>/req.py <command> [args]

Runs `python -m orchestrator` with this folder's own virtualenv (if there is one), from this folder,
so the skill works wherever it is installed and whichever python the caller happens to use.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _python() -> str:
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


if __name__ == "__main__":
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    sys.exit(subprocess.call([_python(), "-m", "orchestrator", *sys.argv[1:]], cwd=ROOT, env=env))
