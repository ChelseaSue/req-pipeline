"""Cleaning up after finished work items (user request 2026-12-14).

Done as things happen (machine.py / executor.py): worktrees and local temporary branches at merge / cancel / abandon,
temporary branches (local and remote) at 验收通过, design snapshots whenever no other item of the project designs,
build output a task left next to its worktree. Here:
  * prune_logs: the step logs under runs/<id> of items finished more than `log_retention_days` ago (projects.yaml,
    default 90, 0 = keep), and old loop-*.log files. The timeline, statistics and proposal texts stay.
  * cleanup: `req cleanup [--dry-run]`, the same rules applied to what is left from before (e.g. BUG-001's remote
    temporary branch, a stray 03_VRM_Output under worktree_root, the worktree of a finished design / verification
    task whose folder was locked) plus prune_logs.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from orchestrator.config import Home
from orchestrator.executor import removable_branches
from orchestrator.machine import TERMINAL, Workflow
from orchestrator.store import Store, now_iso

DEFAULT_LOG_RETENTION_DAYS = 90
DESIGN_STEPS = Workflow.DESIGN_STEPS


def log_retention_days(cfg: dict[str, Any]) -> int:
    """projects.yaml `log_retention_days` (missing: 90; 0 or less: keep the logs; unreadable: the default)."""
    try:
        return max(0, int(cfg.get("log_retention_days", DEFAULT_LOG_RETENTION_DAYS)))
    except (TypeError, ValueError):
        return DEFAULT_LOG_RETENTION_DAYS


def _finished_at(req: dict[str, Any]) -> datetime | None:
    try:
        t = datetime.fromisoformat((req.get("history") or [{}])[-1].get("time", ""))
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def prune_logs(h: Home, store: Store, days: int, now: datetime | None = None, dry_run: bool = False) -> list[str]:
    """Delete runs/<id> of items finished more than `days` ago, and loop-*.log files older than that.
    Returns what was (or, with dry_run, would be) removed. days <= 0: nothing."""
    if days <= 0:
        return []
    now = now or datetime.now().astimezone()
    cutoff = now - timedelta(days=days)
    out = []
    for r in store.all():
        d = h.runs / r["id"]
        at = _finished_at(r)
        if r["status"] in TERMINAL and at and at < cutoff and d.is_dir():
            out.append(f"{r['id']} 的过程日志（{d}）")
            if not dry_run:
                shutil.rmtree(d, ignore_errors=True)
                r["logs_pruned_at"] = now_iso()
                store.save(r)
    for f in sorted(h.runs.glob("loop-*.log")):
        try:
            old = datetime.fromtimestamp(f.stat().st_mtime).astimezone() < cutoff
        except OSError:
            continue
        if old:
            out.append(f"后台程序日志 {f.name}")
            if not dry_run:
                f.unlink(missing_ok=True)
    return out


def cleanup(h: Home, cfg: dict[str, Any], store: Store, executor: Any, dry_run: bool = False) -> list[str]:
    """Apply today's cleanup rules to what earlier items left behind. Returns one line per thing removed (or, with
    dry_run, to be removed). Remote branches are only deleted for accepted (done) items that were pushed."""
    from orchestrator import gitops
    out: list[str] = []
    items = store.all()
    # 1. temporary branches of accepted items
    for r in items:
        if r["status"] != "done" or r.get("branches_cleaned") or r.get("push_pending") or not r.get("feature_branch"):
            continue
        p = (cfg.get("projects") or {}).get(r.get("project"), {})
        if not p.get("repo") or not (Path(p["repo"]) / ".git").exists():
            continue
        gone = removable_branches(r)                 # none for an item that was not merged: its branch is kept
        if not gone:
            continue
        if dry_run:
            out.append(f"{r['id']}：删除临时分支 {'、'.join(gone)}（本地和远程）")
            continue
        notes = executor.after_accept(r)
        if not any("没有删除" in n for n in notes):
            r["branches_cleaned"] = now_iso()
            store.save(r)
        out += [f"{r['id']}：{n}" for n in notes]
    # 2. design snapshots and 3. stray build output under worktree_root, per project
    from orchestrator.projects import same_path
    projs = cfg.get("projects") or {}
    for name, p in projs.items():
        repo, root = Path(p.get("repo") or ""), Path(p.get("worktree_root") or "")
        if not (repo / ".git").exists() or not p.get("worktree_root"):
            continue
        designing = any(r.get("project") == name and r["status"] in DESIGN_STEPS for r in items)
        # the repository's other projects (other branches, 2026-12-24) keep theirs
        others = [Path(e["worktree_root"]) for n, e in projs.items() if n != name and e.get("worktree_root")
                  and e.get("repo") and same_path(e["repo"], repo)]
        snaps = [Path(w["worktree"]).name for w in gitops.worktrees(repo)
                 if Path(w["worktree"]).name.startswith(gitops.SNAPSHOT_PREFIX)
                 and not any(gitops._same(Path(w["worktree"]).parent, o) for o in others)]
        if snaps and not designing:
            out.append(f"工程 {name}：删除设计快照 {'、'.join(snaps)}")
            if not dry_run:
                gitops.remove_snapshots(repo, root, others)
        stray = gitops.prune_root(repo, root, None, dry_run=dry_run)
        if stray:
            out.append(f"工程 {name}：清理 {root} 下工作目录外的编译输出 {'、'.join(stray)}")
    # 4. the worktree a finished design / verification task left (its folder was locked when it ended)
    out += task_worktrees(h, cfg, dry_run)
    # 5. old logs
    out += prune_logs(h, store, log_retention_days(cfg), dry_run=dry_run)
    return out


def task_worktrees(h: Home, cfg: dict[str, Any], dry_run: bool = False) -> list[str]:
    """Worktrees of design / verification tasks that are done or cancelled (each task works in its own, 2026-12-24;
    it is removed when the task ends, unless a file in it was locked then)."""
    from orchestrator import design as dz
    from orchestrator import projects
    from orchestrator import verify as vz
    out = []
    for store, terminal in ((dz.DesignStore(h), dz.TERMINAL), (vz.VerifyStore(h), vz.TERMINAL)):
        for t in store.all():
            w = t.get("work") or {}
            if t["status"] not in terminal or not w.get("worktree") or w.get("removed") and not Path(w["worktree"]).exists():
                continue
            p = (cfg.get("projects") or {}).get(t.get("project") or "") or {}
            if not p.get("repo"):
                continue
            out.append(f"{t['id']}：删除临时工作目录 {w['worktree']}")
            if not dry_run:
                w["removed"] = False                    # remove it again even if it was marked
                warnings = projects.drop_task_workspace(t, p)
                store.save(t)
                out += [f"{t['id']}：{x}" for x in warnings]
    return out
