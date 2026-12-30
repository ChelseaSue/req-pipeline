"""Documents that wait for acceptance are put into the project folder (user request 2026-12-29): a design task still
works in its own worktree, but as soon as it waits for a person its documents are where the project keeps them
(<project>/aspice/swe.2/...), not committed. A round of changes updates them there; what the person changed there by
hand meanwhile goes back into the worktree first, so nothing is lost. Acceptance commits them, cancelling takes them
out again.

Only when the project folder has the task's development branch checked out, and only as a whole: when one file cannot
be written (someone's uncommitted changes, a newer commit, open in Word) none is, and the reasons are kept in
task["placed"]["problems"]. task["placed"] = {at, files: {relative path: sha1 as written}, problems}."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

from orchestrator import gitops, projects

VIEW_KEYS = ("results", "output_dirs", "targets")


def _sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def deliverable(rel: str | None) -> bool:
    """Files of a run that belong to the project: not the renderer's intermediate Markdown, not .work / .template."""
    return bool(rel) and not rel.endswith(".rendered.md") and not any(s.startswith(".") for s in rel.split("/"))


def worktree(task: dict[str, Any]) -> Path | None:
    w = task.get("work") or {}
    return Path(w["worktree"]) if w.get("worktree") and not w.get("removed") else None


def folder(task: dict[str, Any], project: dict[str, Any] | None) -> Path | None:
    """The folder with the task's development branch checked out; None when there is none."""
    if not project or not project.get("repo") or worktree(task) is None:
        return None
    branch = (task.get("work") or {}).get("branch") or project.get("target_branch") or ""
    try:
        return gitops.checked_out_at(project["repo"], branch) if branch else None
    except gitops.GitError:
        return None


def is_placed(task: dict[str, Any]) -> bool:
    """The project folder has the documents as this task has them now."""
    p = task.get("placed") or {}
    return bool(p.get("files")) and not p.get("problems")


def view(task: dict[str, Any]) -> dict[str, Any]:
    """The task as the page shows it: the documents' paths in the project folder once they are there."""
    wt = worktree(task)
    if wt is None or not is_placed(task):
        return task
    shown = copy.deepcopy(task)
    projects.relocate(shown, wt, task["placed"]["at"], VIEW_KEYS)
    return shown


def _locked(path: Path) -> bool:
    try:
        with open(path, "r+b"):
            return False
    except OSError:
        return True


def _names(paths: list[str]) -> str:
    return "、".join(paths[:8]) + (f" 等 {len(paths)} 个" if len(paths) > 8 else "")


def place(task: dict[str, Any], project: dict[str, Any] | None, files: list[Path]) -> list[str]:
    """Write the documents into the project folder. Returns why not ([] when done). Changes task["placed"]."""
    wt, at = worktree(task), folder(task, project)
    if wt is None:
        return []                                    # a task without a project wrote into its output folder already
    before = (task.get("placed") or {}).get("files") or {}
    if at is None:
        branch = (task.get("work") or {}).get("branch") or ""
        task["placed"] = {"at": "", "files": before,
                          "problems": [f"项目文件夹没有检出开发分支 {branch}，文档留在临时工作目录"]}
        return task["placed"]["problems"]
    new = {rel: f.read_bytes() for f in files if deliverable(rel := projects.relative_in(wt, f))}
    dirty, tracked = set(gitops.dirty_files(at)), set(gitops.tracked_files(at, "HEAD"))
    base = (task.get("work") or {}).get("base") or ""
    moved = set(gitops.out(at, "-c", "core.quotepath=false", "diff", "--name-only", base, "HEAD").splitlines()) if base else set()
    mine, newer, opened = [], [], []
    for rel, data in new.items():
        dest = at / rel
        now = dest.read_bytes() if dest.is_file() else None
        if now == data:
            continue
        if rel in moved:
            newer.append(rel)
        elif now is not None and _sha(now) != before.get(rel) and (rel in dirty or rel not in tracked):
            mine.append(rel)
        elif now is not None and _locked(dest):
            opened.append(rel)
    gone = [r for r, sha in before.items() if r not in new and (at / r).is_file() and _sha((at / r).read_bytes()) == sha]
    opened += [r for r in gone if _locked(at / r)]
    problems = ([f"项目文件夹里这些文件有未提交的修改，没有覆盖：{_names(mine)}"] if mine else []) + (
        [f"开发分支上这些文件在任务开始后有了新的提交，没有覆盖：{_names(newer)}"] if newer else []) + (
        [f"这些文件正被其他程序打开（多半是 Word 或 Excel），请先关闭：{_names(opened)}"] if opened else [])
    if problems:
        task["placed"] = {"at": at.as_posix(), "files": before, "problems": problems}
        return problems
    for rel, data in new.items():
        dest = at / rel
        if not dest.is_file() or dest.read_bytes() != data:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    gitops.discard(at, gone)                          # pictures the last round had and this one does not
    task["placed"] = {"at": at.as_posix(), "files": {rel: _sha(data) for rel, data in new.items()}, "problems": []}
    return []


def pull(task: dict[str, Any]) -> list[str]:
    """What a person changed by hand in the project folder, taken into the worktree. Returns the relative paths."""
    wt, p = worktree(task), task.get("placed") or {}
    if wt is None or not is_placed(task):
        return []
    changed = []
    for rel, sha in p["files"].items():
        there = Path(p["at"]) / rel
        if not there.is_file():
            continue
        data = there.read_bytes()
        if _sha(data) != sha:
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_bytes(data)
            p["files"][rel] = _sha(data)
            changed.append(rel)
    return changed


def take_back(task: dict[str, Any]) -> list[str]:
    """Cancelled: the project folder is as it was before; files a person changed there stay. Returns those."""
    p = task.get("placed") or {}
    if not p.get("files") or not p.get("at"):
        return []
    at, kept, ours = Path(p["at"]), [], []
    for rel, sha in p["files"].items():
        f = at / rel
        if f.is_file():
            (ours if _sha(f.read_bytes()) == sha else kept).append(rel)
    for rel in ours:
        try:
            gitops.discard(at, [rel])
        except (OSError, gitops.GitError):            # open in Word
            kept.append(rel)
    for d in sorted({(at / r).parent for r in ours}, key=lambda x: len(x.parts), reverse=True):
        while d != at and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent
    task.pop("placed", None)
    return kept
