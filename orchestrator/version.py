"""Which code a process runs, so a program update is noticed without remembering to restart anything.

The fingerprint covers the Python sources only: prompts, schemas and the configuration are read again by every step,
so changing them needs no restart. It is a hash of the file contents (no git needed: the released copy has none).
Reading the sources takes about a millisecond, so it is computed afresh each time (a cache keyed on mtime and size
missed a same-size edit made within the file system's time resolution).

The web server and the background loop each record the fingerprint they started with:
- the pages show 程序已更新 · 重启服务 when the files on disk differ (web_pages.update_notice);
- the loop stops between two steps and hands over to a loop running the new code (__main__.run_loop);
- the desktop shortcut restarts a server that runs other code than the files on disk (launcher.ensure_server).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from orchestrator.config import CODE_ROOT

_started: dict[Path, str] = {}


def _sources(root: Path) -> list[Path]:
    return sorted(p for p in (root / "orchestrator").rglob("*.py") if "__pycache__" not in p.parts)


def fingerprint(root: Path = CODE_ROOT) -> str:
    """12 hex digits identifying the Python code under root/orchestrator as it is on disk now."""
    root = Path(root)
    h = hashlib.sha1()
    for p in _sources(root):
        try:
            data = p.read_bytes()
        except OSError:                         # being replaced right now: the next call sees it
            data = b""
        h.update(p.relative_to(root).as_posix().encode() + bytes(1) + data + bytes(1))
    return h.hexdigest()[:12]


def started(root: Path = CODE_ROOT) -> str:
    """The fingerprint this process started with (taken on the first call: call it early)."""
    root = Path(root)
    if root not in _started:
        _started[root] = fingerprint(root)
    return _started[root]


def changed(root: Path = CODE_ROOT) -> bool:
    """The code on disk differs from the code this process started with."""
    return fingerprint(root) != started(root)
