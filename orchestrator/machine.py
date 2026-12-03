"""V1.0 state machine (plan section 3).

The transition table below mirrors the state table in the plan; keep the two in sync.
The Workflow class never calls agents or git itself: it goes through an Executor, so the whole
machine can be tested with a fake one (orchestrator/fake.py) before the real executor exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from orchestrator.store import Store, now_iso

# ------------------------------------------------------------------ the table

AGENT_STEPS = {                 # state -> which agent runs it
    "design_a": "agent1", "design_b": "agent2",
    "review_a": "agent1", "review_b": "agent2",
    "doc_update": "agent1", "develop": "agent1", "unit_verify": "agent2",
}
SCRIPT_STEPS = {"build_check", "merging"}          # run by the orchestrator, no agent
AUTO_STEPS = set(AGENT_STEPS) | SCRIPT_STEPS

ON_OK = {
    "design_a": "design_b", "design_b": "review_a", "review_a": "review_b", "review_b": "pending_approval",
    "doc_update": "develop", "develop": "build_check", "build_check": "unit_verify",
    "unit_verify": "merging", "merging": "done",
}
COUNTED = {"build_check": "build_fail", "unit_verify": "unit_verify_fail"}   # fail -> develop, counted
COMMIT_AFTER = {"doc_update", "develop", "unit_verify"}                      # orchestrator commits their changes

TERMINAL = {"done", "rejected"}
QUEUED = "new"
RESUMABLE = AUTO_STEPS | {"pending_approval"}


# ------------------------------------------------------------------ executor interface

@dataclass
class Outcome:
    """Result of running one auto step.

    kind: ok | fail (build/unit-verify failure, counted) | conflict (merging) |
          agent_error (crash/invalid result after retries) | timeout
    """
    kind: str
    data: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    run: dict[str, Any] = field(default_factory=dict)   # attempts, duration_s, logs, session_id, usage ...


class Executor(Protocol):
    def run_step(self, step: str, req: dict[str, Any]) -> Outcome: ...
    def on_approved(self, req: dict[str, Any]) -> None: ...            # create worktree + feature branch
    def on_abandoned(self, req: dict[str, Any]) -> list[str]: ...      # remove worktree + branch; returns warnings
    def on_rewind(self, req: dict[str, Any], to: str) -> None: ...     # debugging: undo commits of `to` and later steps
    def after_step_ok(self, step: str, req: dict[str, Any]) -> None: ...  # commit the step's changes
    def changed_modules(self, req: dict[str, Any]) -> list[str]: ...


class ActionError(Exception):
    """A human action that is not allowed in the requirement's current state."""


# ------------------------------------------------------------------ workflow

class Workflow:
    def __init__(self, store: Store, executor: Executor, max_failures: int = 3):
        self.store = store
        self.ex = executor
        self.max_failures = max_failures

    # ---------------------------------------------------------- queue / loop
    def active(self) -> dict[str, Any] | None:
        """The requirement currently holding the pipeline (V1.0 handles one at a time).

        Anything not queued and not finished holds it, including pending_approval and blocked.
        """
        busy = [r for r in self.store.all() if r["status"] not in TERMINAL and r["status"] != QUEUED]
        return busy[0] if busy else None

    def tick(self) -> str | None:
        """Advance the pipeline by at most one step. Returns what happened, or None if idle."""
        req = self.active()
        if req is None:
            queued = [r for r in self.store.all() if r["status"] == QUEUED]
            if not queued:
                return None
            req = queued[0]
            self.store.transition(req, "design_a", "orchestrator", "轮到该需求，开始设计")
            return f"{req['id']}: new -> design_a"
        if req["status"] in AUTO_STEPS:
            before = req["status"]
            self.step(req["id"])
            return f"{req['id']}: {before} -> {self.store.load(req['id'])['status']}"
        return None                      # waiting for a human (pending_approval / blocked)

    def step(self, rid: str) -> Outcome:
        """Run the requirement's current auto step once and apply the result (also used for debugging)."""
        req = self.store.load(rid)
        step = req["status"]
        if step not in AUTO_STEPS:
            raise ActionError(f"{rid} 当前状态是 {step}，不是自动执行的步骤")
        started = now_iso()
        try:
            out = self.ex.run_step(step, req)
        except Exception as e:           # a bug or environment problem in the executor must not kill the loop
            out = Outcome("agent_error", message=f"executor raised {type(e).__name__}: {e}")
        out.run.setdefault("started_at", started)
        self._apply(req, step, out)
        return out

    # ---------------------------------------------------------- applying results
    def _apply(self, req: dict[str, Any], step: str, out: Outcome) -> None:
        req["runs"].append({
            "step": step, "executor": AGENT_STEPS.get(step, "orchestrator"), "outcome": out.kind,
            "message": out.message[:2000], "ended_at": now_iso(), **out.run,
        })

        if out.kind in ("agent_error", "timeout"):
            self._block(req, f"{step} {'超时' if out.kind == 'timeout' else '调用失败'}：{out.message}")
            return

        if out.kind == "ok":
            self._store_outputs(req, step, out.data)
            try:
                if step == "build_check":
                    req["changed_modules"] = self.ex.changed_modules(req)
                if step in COMMIT_AFTER:
                    self.ex.after_step_ok(step, req)
            except Exception as e:
                self._block(req, f"{step} 成功后，编排程序处理失败：{type(e).__name__}: {e}")
                return
            if step == "develop":
                req["feedback"] = None   # the rework request has been handled
            self.store.transition(req, ON_OK[step], "orchestrator", out.message or f"{step} 完成")
            return

        if out.kind == "fail" and step in COUNTED:
            key = COUNTED[step]
            req["counters"][key] += 1
            n = req["counters"][key]
            req["feedback"] = {"from": step, "kind": "fail", "count": n, "detail": out.message, "data": out.data}
            if step == "unit_verify":
                req["defect_report"] = out.message
                req["design_deviation"] = out.data.get("design_deviation", "") or ""
                # Commit the SWDD and tests even though verification failed: they are evidence, and the next
                # unit_verify updates them incrementally. Left uncommitted they would leak into develop's commit.
                req["outputs"][step] = {**out.data, "summary": f"单元验证未通过（第 {n} 次）"}
                try:
                    self.ex.after_step_ok(step, req)
                except Exception as e:
                    self._block(req, f"{step} 失败后提交验证产物出错：{type(e).__name__}: {e}")
                    return
            if n > self.max_failures:
                self._block(req, f"{step} 第 {n} 次失败，超过 {self.max_failures} 次上限")
            else:
                self.store.transition(req, "develop", "orchestrator", f"{step} 失败（{n}/{self.max_failures}），退回修改")
            return

        if out.kind == "conflict" and step == "merging":
            req["feedback"] = {"from": "merging", "kind": "conflict", "detail": out.message, "data": out.data}
            self.store.transition(req, "develop", "orchestrator", "rebase 冲突，退回解决")
            return

        self._block(req, f"{step} 返回了无法处理的结果 '{out.kind}'")

    def _store_outputs(self, req: dict[str, Any], step: str, data: dict[str, Any]) -> None:
        req["outputs"][step] = data
        if step in ("design_a", "design_b"):
            req["design"]["A" if step == "design_a" else "B"] = {**data, "submitted_at": now_iso()}
        elif step in ("review_a", "review_b"):
            req["reviews"]["by_agent1" if step == "review_a" else "by_agent2"] = data
            if step == "review_b":
                r1 = req["reviews"].get("by_agent1", {}).get("recommend")
                r2 = data.get("recommend")
                req["consensus"] = bool(r1) and r1 == r2     # display only, not a branch (plan section 3)
        elif step == "unit_verify":
            req["design_deviation"] = data.get("design_deviation", "") or ""
            req["defect_report"] = ""

    def _block(self, req: dict[str, Any], reason: str) -> None:
        req["block_reason"] = reason
        self.store.transition(req, "blocked", "orchestrator", reason)

    # ---------------------------------------------------------- human actions
    def _load_in(self, rid: str, *states: str) -> dict[str, Any]:
        req = self.store.load(rid)
        if req["status"] not in states:
            raise ActionError(f"{rid} 当前状态是 {req['status']}，该操作只能在 {' / '.join(states)} 状态下进行")
        return req

    def approve(self, rid: str, selected: str, comment: str = "") -> None:
        req = self._load_in(rid, "pending_approval")
        if selected not in ("A", "B"):
            raise ActionError("选定方案只能是 A 或 B")
        req["selected_proposal"] = selected
        req["review_comment"] = comment
        self.ex.on_approved(req)          # creates worktree; if it raises, the requirement stays pending
        self.store.transition(req, "doc_update", "human", f"审核通过，选定方案 {selected}。{comment}".strip())

    def return_(self, rid: str, comment: str) -> None:
        req = self._load_in(rid, "pending_approval")
        if not comment.strip():
            raise ActionError("退回必须填写意见")
        req["previous_rounds"].append({
            "round": req["design"]["round"], "design": req["design"], "reviews": req["reviews"],
            "consensus": req["consensus"], "comment": comment,
        })
        req["design"] = {"round": req["design"]["round"] + 1}
        req["reviews"], req["consensus"], req["review_comment"] = {}, None, comment
        self.store.transition(req, "design_a", "human", f"退回修改：{comment}")

    def reject(self, rid: str, comment: str = "") -> None:
        req = self._load_in(rid, "pending_approval")
        req["review_comment"] = comment
        self.store.transition(req, "rejected", "human", f"拒绝：{comment}".strip("：: "))

    def abandon(self, rid: str, comment: str = "") -> None:
        """Give up a blocked requirement: clean up its worktree/branch and end it as rejected."""
        req = self._load_in(rid, "blocked")
        warnings = self.ex.on_abandoned(req)
        req["review_comment"] = comment
        note = "放弃：" + (comment or req["block_reason"]) + ("；" + "；".join(warnings) if warnings else "")
        req["block_reason"] = ""
        self.store.transition(req, "rejected", "human", note)

    def rewind(self, rid: str, to: str, note: str = "", reset_counters: bool = False) -> None:
        """Debugging: put a requirement back to an earlier auto step and undo that step's (and later) commits,
        so one step can be re-run with `step`. Counters are left alone."""
        req = self.store.load(rid)
        if req["status"] in TERMINAL or req["status"] == QUEUED:
            raise ActionError(f"{rid} 当前状态是 {req['status']}，不能回退")
        if to not in AUTO_STEPS:
            raise ActionError(f"只能回退到自动执行的步骤；可选：{', '.join(sorted(AUTO_STEPS))}")
        self.ex.on_rewind(req, to)
        if reset_counters:
            req["counters"] = {k: 0 for k in req["counters"]}
        req["block_reason"] = ""
        self.store.transition(req, to, "human", f"调试：回退到 {to} 重跑。{note}".strip())

    def resume(self, rid: str, to: str, note: str = "", reset_counters: bool = False) -> None:
        req = self._load_in(rid, "blocked")
        if to not in RESUMABLE:
            raise ActionError(f"不能恢复到 {to}；可选：{', '.join(sorted(RESUMABLE))}")
        if reset_counters:
            req["counters"] = {k: 0 for k in req["counters"]}
        req["block_reason"] = ""
        self.store.transition(req, to, "human", f"人工处理后恢复。{note}".strip())
