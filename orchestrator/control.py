"""Pause / cancel / restart requests for a work item that the background loop is processing right now
(restart: the project settings it depends on changed on the 项目信息 page, see projects.fingerprint).

The loop is the only writer of an item while it runs one of its steps (two processes writing the same file would
overwrite each other's change). So for a running item the web page does not change the item itself:
  1. it leaves a request in runs/<id>/control.json,
  2. it ends the running agent (or build) through the pid file the loop wrote next to the step's log,
  3. the loop sees the process exit, finds the request, and pauses / cancels the item (no retry, no failure).
No polling: the process exit is what wakes the loop up. Items that nothing processes are changed directly.
While a request is pending, every other action on that item is refused (the page greys out its buttons).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

FILE = "control.json"
ACTIONS = ("pause", "cancel", "restart")
LABEL = {"pause": "暂停", "cancel": "取消", "restart": "重新开始"}
NEVER_KILLED = ("merging",)        # git rebase / merge: let it finish, then apply the request


def _dir(runs: Path, rid: str) -> Path:
    return Path(runs) / rid


def request(runs: Path, rid: str, action: str, note: str = "") -> None:
    if action not in ACTIONS:
        raise ValueError(action)
    d = _dir(runs, rid)
    d.mkdir(parents=True, exist_ok=True)
    (d / FILE).write_text(json.dumps({"action": action, "note": note, "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                     ensure_ascii=False), encoding="utf-8")


def pending(runs: Path, rid: str) -> dict[str, Any] | None:
    try:
        data = json.loads((_dir(runs, rid) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if data.get("action") in ACTIONS else None


def clear(runs: Path, rid: str) -> None:
    (_dir(runs, rid) / FILE).unlink(missing_ok=True)


def kill_running(runs: Path, rid: str) -> list[int]:
    """End the agent / build processes the loop is running for this item. Returns the pids that were ended."""
    from orchestrator.agents import kill_pid_tree
    killed = []
    for pid_file in sorted(_dir(runs, rid).glob("*.pid")):
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        kill_pid_tree(pid)
        killed.append(pid)
    return killed
