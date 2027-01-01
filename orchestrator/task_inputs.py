"""输入文件 of a task page (user request 2027-01-01): which files a task was given, and which came in later.

What a task works on is in task["inputs"]; changing the configuration replaces it, so every submission is noted in
task["input_log"] ([{time, files: [{label, path}]}], only when it differs from the one before). A file that is in the
inputs now and was not in the first submission came in later; one that was there and is not any more was taken out. The
files of a round of feedback are kept with the round.

Paths are noted and shown as the project folder's: a task's worktree is deleted when the task ends."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from orchestrator import projects
from orchestrator.store import now_iso

HAND_CHANGED = "手动修改_"                # a document the person changed by hand, handed to the agent with the feedback


def row(label: str, path: Any, source: str = "") -> dict[str, str]:
    return {"label": label, "path": str(path), "source": source}


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def repo_of(task: dict[str, Any], project: dict[str, Any] | None) -> str:
    """The task's project folder, also when the project is no longer registered: a finished task's root is it."""
    w, root = task.get("work") or {}, task.get("root") or ""
    return (project or {}).get("repo") or w.get("repo") or ("" if root == w.get("worktree") else root)


def _home(task: dict[str, Any], rows: list[dict[str, str]], project: dict[str, Any] | None) -> list[dict[str, str]]:
    """The rows with the project folder's paths; `used`: the file the task really reads."""
    repo, wt = repo_of(task, project), (task.get("work") or {}).get("worktree")
    return [{**r, "used": r["path"], "path": projects.out_of_worktree(r["path"], repo, wt) if repo and wt else r["path"]}
            for r in rows]


def note(task: dict[str, Any], rows: list[dict[str, str]], project: dict[str, Any] | None, at: str = "") -> None:
    """A submission with these inputs. Changes the task; the caller saves it."""
    log = task.setdefault("input_log", [])
    files = [{"label": r["label"], "path": r["path"]} for r in _home(task, rows, project)]
    if not log or {_key(f["path"]) for f in log[-1]["files"]} != {_key(f["path"]) for f in files}:
        log.append({"time": at or now_iso(), "files": files})


def before_change(task: dict[str, Any], rows: list[dict[str, str]], project: dict[str, Any] | None) -> None:
    """The configuration is about to be changed: a task submitted before submissions were noted gets its first one."""
    if not task.get("input_log") and any(h.get("to") not in ("draft", None) for h in task.get("history") or []):
        note(task, rows, project, task.get("queued_at") or task.get("created_at") or "")


def _round_rows(fb: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for f in fb.get("files") or []:
        what = ("软件需求更新" if fb.get("srs_update") else
                "你手动改过的文档" if Path(f).name.startswith(HAND_CHANGED) else "意见的附件")
        out.append({**row(what, f), "used": f, "where": "", "when": fb.get("time", ""), "how": f"第 {fb['round']} 轮修改"})
    return out


def listing(task: dict[str, Any], rows: list[dict[str, str]], project: dict[str, Any] | None,
            extra: list[dict[str, str]] | None = None) -> dict[str, list[dict[str, str]]]:
    """{"given": what the task started with, "added": what came in later, newest first ({..., when, how}), "removed": what
    was taken out again}. `extra`: files nobody chose (the document that is updated)."""
    log = task.get("input_log") or []
    first: dict[str, int] = {}
    for i, entry in enumerate(log):
        for f in entry["files"]:
            first.setdefault(_key(f["path"]), i)
    given, added = [], []
    for r in _home(task, rows, project):
        i = first.get(_key(r["path"]), 0)
        if i:
            added.append({**r, "when": log[i]["time"], "how": "修改配置时加入"})
        else:
            given.append(r)
    now = {_key(r["path"]) for r in given + added}
    gone = {_key(f["path"]): {**f, "source": "", "used": f["path"]} for e in log for f in e["files"]}
    added += [x for fb in task.get("feedback") or [] for x in _round_rows(fb)]
    return {"given": given + _home(task, extra or [], project),
            "added": sorted(added, key=lambda r: r["when"], reverse=True),
            "removed": [f for k, f in gone.items() if k not in now]}


def to_open(r: dict[str, str]) -> tuple[str, str]:
    """(the file to open, what to say about it; "" and the reason when it is gone). The project folder's file, not the
    worktree's: a file open in Word keeps the worktree from being deleted. Unless they differ: then the one the task reads."""
    here, used = Path(r["path"]), Path(r.get("used") or r["path"])
    if here == used or not used.exists():
        return (here.as_posix(), "") if here.exists() else ("", f"文件已不在原来的位置：{here.as_posix()}")
    if not here.exists():
        return used.as_posix(), ""
    if here.is_file() and (here.stat().st_size != used.stat().st_size or here.read_bytes() != used.read_bytes()):
        return used.as_posix(), "项目文件夹里的这个文件和任务用的版本不同，打开的是任务用的版本"
    return here.as_posix(), ""
