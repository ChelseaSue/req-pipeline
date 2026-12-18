"""Fake executor: drives the state machine without agents or git (tests and `--fake` CLI runs).

A script maps a step to the outcomes it should return, in order, e.g.
    FakeExecutor({"build_check": ["fail", "fail", "ok"]})
Steps with no (remaining) script entry return "ok" with plausible default data.
"""
from __future__ import annotations

from typing import Any

from orchestrator.machine import Outcome
from orchestrator.store import merges

DEFAULT_DATA: dict[str, dict[str, Any]] = {
    "design_a": {"file": "private/proposals/A.md", "modules": ["button"], "summary": "方案 A（假）"},
    "design_b": {"file": "private/proposals/B.md", "modules": ["button"], "summary": "方案 B（假）"},
    "review_a": {"scores": {"A": 7, "B": 8}, "recommend": "B", "recommend_reason": "（假推荐理由）", "comments": "（假评审）"},
    "review_b": {"scores": {"A": 6, "B": 8}, "recommend": "B", "recommend_reason": "（假推荐理由）", "comments": "（假评审）"},
    "doc_update": {"updated_docs": ["docs/SRS.md", "docs/SAD.md"], "summary": "（假）"},
    "develop": {"changed_files": ["src/button/button.c"], "summary": "（假）"},
    "build_setup": {"summary": "（假）编译适配", "command": "fake-build"},
    "build_check": {"exit_code": 0},
    "unit_verify": {"passed": True, "design_deviation": "", "cases": 5, "coverage": {"statement": 100, "branch": 100}},
    "merging": {"merge_commit": "fake0000"},
}


class FakeExecutor:
    def __init__(self, script: dict[str, list[Any]] | None = None, modules: list[str] | None = None,
                 build_ready: bool = True):
        self.build_ready = build_ready          # False: no build command yet -> 编译适配 after develop
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.modules = modules or ["button"]
        self.calls: list[tuple[str, str]] = []        # (req id, step)
        self.events: list[tuple[str, str]] = []       # (action, req id): discard_uncommitted, cleanup_snapshots
        self.commits: list[tuple[str, str]] = []
        self.approved: list[str] = []
        self.abandoned: list[str] = []

    def run_step(self, step: str, req: dict[str, Any]) -> Outcome:
        self.calls.append((req["id"], step))
        queue = self.script.get(step)
        item = queue.pop(0) if queue else "ok"
        if isinstance(item, Outcome):
            return item
        if isinstance(item, Exception):
            raise item
        if item == "ok":
            if step == "build_setup":
                self.build_ready = True                  # the adapted command is saved for the project
            if step == "merging" and not merges(req):
                return Outcome("ok", {"merged": False, "commit": "fake0000"}, f"（假）没有合并，保留 {req['feature_branch']}")
            return Outcome("ok", dict(DEFAULT_DATA.get(step, {})), run={"attempts": 1, "duration_s": 0.0})
        return Outcome(item, message=f"fake {item} in {step}", run={"attempts": 1, "duration_s": 0.0})

    def on_approved(self, req: dict[str, Any]) -> None:
        self.approved.append(req["id"])
        req["target_branch"] = req.get("target_branch") or "develop/v0.1"
        from orchestrator.executor import branch_name
        req["feature_branch"] = branch_name(req, target=req["target_branch"])
        req["worktree"] = f"fake-wt/{req['id']}"

    def repush(self, req: dict[str, Any]) -> tuple[bool, str]:
        self.events.append(("repush", req["id"]))
        req["push_pending"] = False
        return True, "（假）已推送"

    def on_abandoned(self, req: dict[str, Any]) -> list[str]:
        self.abandoned.append(req["id"])
        return []

    def after_accept(self, req: dict[str, Any]) -> list[str]:
        self.events.append(("after_accept", req["id"]))
        if not merges(req):
            return [f"没有合并，临时分支 {req.get('feature_branch')} 保留"]
        if req.get("push_pending"):                     # same wording as RealExecutor.after_accept
            return ["未推送：临时分支保留，重新推送成功后删除"]
        return [f"（假）已删除临时分支 {req.get('feature_branch')}"]

    def prepare_merge(self, req: dict[str, Any]) -> None:
        self.events.append(("prepare_merge", req["id"]))

    def discard_uncommitted(self, req: dict[str, Any]) -> None:
        self.events.append(("discard_uncommitted", req["id"]))

    def cleanup_snapshots(self, req: dict[str, Any]) -> None:
        self.events.append(("cleanup_snapshots", req["id"]))

    def on_rewind(self, req: dict[str, Any], to: str) -> None:
        self.commits = [c for c in self.commits if c[0] != req["id"]]

    def after_step_ok(self, step: str, req: dict[str, Any]) -> None:
        self.commits.append((req["id"], step))

    def changed_modules(self, req: dict[str, Any]) -> list[str]:
        return list(self.modules)

    def needs_build_setup(self, req: dict[str, Any]) -> bool:
        return not self.build_ready
