"""V1.0 state machine (plan section 3).

The transition table below mirrors the state table in the plan; keep the two in sync.
The Workflow class never calls agents or git itself: it goes through an Executor, so the whole
machine can be tested with a fake one (orchestrator/fake.py) before the real executor exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from orchestrator import control
from orchestrator.store import Store, normalize_skip, now_iso

# ------------------------------------------------------------------ the table

AGENT_STEPS = {                 # state -> which agent runs it
    "design_a": "agent1", "design_b": "agent2",
    "review_a": "agent1", "review_b": "agent2",
    "doc_update": "agent1", "develop": "agent1", "build_setup": "agent1", "unit_verify": "agent2",
}
SCRIPT_STEPS = {"build_check", "merging"}          # run by the orchestrator, no agent
AUTO_STEPS = set(AGENT_STEPS) | SCRIPT_STEPS

# build_setup (编译适配) is entered only when needed (see _after_develop / _build_env): no build command yet, or a
# build failure that is the environment's fault, not the code's. The workflow itself knows no build system.
ON_OK = {
    "design_a": "design_b", "design_b": "review_a", "review_a": "review_b", "review_b": "pending_approval",
    "doc_update": "develop", "develop": "build_check", "build_setup": "build_check", "build_check": "unit_verify",
    "unit_verify": "merging", "merging": "done",
}
BUILD_SETUP_TRIES = 1          # automatic 编译适配 attempts per build-environment problem, then a person decides
HOW_TO_FIX_BUILD = ("请人工确认编译方式：在研发工作台「项目信息 → 编译与模块」填写参考编译脚本 / 程序的路径和编译说明"
                    "（也可以写在恢复的备注里），然后恢复到「编译适配」；已经有可用的编译命令时，直接填写编译命令后恢复到「编译门禁」")
COUNTED = {"build_check": "build_fail", "unit_verify": "unit_verify_fail"}   # fail -> develop, counted
COMMIT_AFTER = {"doc_update", "develop", "unit_verify"}                      # orchestrator commits their changes

UNRELATED = "unrelated"        # ended at review: analysis and reviewer agree the task needs no change to this software
TERMINAL = {"done", "rejected", "cancelled", UNRELATED}
QUEUED = "new"
PAUSED = "paused"              # held by a human (to change its information); does not hold the pipeline
RESUMABLE = AUTO_STEPS | {"pending_approval"}


def unrelated_sides(req: dict[str, Any]) -> list[str]:
    """The proposals of the current round that judged the task unrelated to this project's software."""
    return [s for s in ("A", "B") if ((req.get("design") or {}).get(s) or {}).get("software_related") is False]


def blocked_step(req: dict[str, Any]) -> str:
    """The state a blocked item stopped in: `blocked_from`, recorded when it was blocked (lesson 39, like
    `paused_from` for a pause). Items blocked before the field existed: the latest move into blocked that came
    from a state, skipping blocked -> blocked notes (one made BUG-001's 恢复到 default fall back to develop)."""
    if req.get("blocked_from"):
        return req["blocked_from"]
    return next((h["from"] for h in reversed(req.get("history") or [])
                 if h.get("to") == "blocked" and h.get("from") not in (None, "blocked")), "") or ""


# ------------------------------------------------------------------ executor interface

@dataclass
class Outcome:
    """Result of running one auto step.

    kind: ok | fail (build/unit-verify failure, counted) | conflict (merging) | blocked (merging: local git problem) |
          agent_error (crash/invalid result after retries) | timeout |
          env (build_check: build environment problem -> 编译适配 / a person, not counted)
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
    def discard_uncommitted(self, req: dict[str, Any]) -> None: ...    # pause: drop the stopped step's half-done changes
    def cleanup_snapshots(self, req: dict[str, Any]) -> None: ...      # cancel / restart: remove design snapshots
    def after_step_ok(self, step: str, req: dict[str, Any]) -> None: ...  # commit the step's changes
    def changed_modules(self, req: dict[str, Any]) -> list[str]: ...
    def needs_build_setup(self, req: dict[str, Any]) -> bool: ...      # no build command yet -> 编译适配 first
    def repush(self, req: dict[str, Any]) -> tuple[bool, str]: ...     # push what an earlier merge could not


class ActionError(Exception):
    """A human action that is not allowed in the requirement's current state."""


# ------------------------------------------------------------------ workflow

class Workflow:
    def __init__(self, store: Store, executor: Executor, max_failures: int = 3, runs_dir: Path | None = None,
                 project_fp: Callable[[dict[str, Any]], str] | None = None):
        self.store = store
        self.ex = executor
        self.max_failures = max_failures
        self.runs = Path(runs_dir) if runs_dir else store.events_path.parent     # control requests live here
        self.project_fp = project_fp or (lambda req: "")    # fingerprint of the item's project settings

    # ---------------------------------------------------------- queue / loop
    def active(self) -> dict[str, Any] | None:
        """The requirement currently holding the pipeline (V1.0 handles one at a time).

        Anything not queued, not paused and not finished holds it, including pending_approval and blocked.
        """
        busy = [r for r in self.store.all() if r["status"] not in TERMINAL and r["status"] not in (QUEUED, PAUSED)]
        return busy[0] if busy else None

    def tick(self) -> str | None:
        """Advance the pipeline by at most one step. Returns what happened, or None if idle."""
        req = self.active()
        if req is None:
            queued = [r for r in self.store.all() if r["status"] == QUEUED]
            if not queued:
                return None
            req = queued[0]
            to = req.pop("resume_to", None) or "design_a"           # set by continue_ (from where it was paused)
            if to == "design_a":
                label = "问题，开始根因分析和设计" if req.get("kind") == "bug" else "需求，开始设计"
                note = f"轮到该{label}"
            else:
                note = f"轮到该{'问题' if req.get('kind') == 'bug' else '需求'}，从暂停处（{to}）继续"
            req["project_fp"] = self.project_fp(req)       # the settings this run works with (see step)
            self.store.transition(req, to, "orchestrator", note)
            return f"{req['id']}: new -> {to}"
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
        ctl = control.pending(self.runs, rid)
        if ctl:                          # paused / cancelled before the step started
            self.apply_control(req, ctl)
            return Outcome("stopped", message=f"{control.LABEL[ctl['action']]}：未执行 {step}")
        fp_then, fp_now = req.get("project_fp") or "", self.project_fp(req)
        if fp_then and fp_now and fp_then != fp_now and step != "merging":
            # The project settings changed since this item started (e.g. projects.yaml edited by hand; the page
            # restarts items itself): what was done so far is based on the old ones. 编译与模块 do not count.
            self.restart(rid, "工程设置已修改", req=req)
            return Outcome("stopped", message=f"工程设置已修改：未执行 {step}，从头开始")
        started = now_iso()
        try:
            out = self.ex.run_step(step, req)
        except Exception as e:           # a bug or environment problem in the executor must not kill the loop
            out = Outcome("agent_error", message=f"executor raised {type(e).__name__}: {e}")
        out.run.setdefault("started_at", started)
        ctl = control.pending(self.runs, rid)
        if ctl and ctl["action"] == "restart" and step == "merging" and out.kind == "ok":
            control.clear(self.runs, rid)   # already merged: starting over is pointless, finish normally
            ctl = None
        if ctl:                          # a human paused / cancelled it meanwhile: the step's result is discarded
            req["runs"].append({"step": step, "executor": AGENT_STEPS.get(step, "orchestrator"), "outcome": "stopped",
                                "message": f"{control.LABEL[ctl['action']]}，丢弃本步结果（{out.kind}）",
                                "ended_at": now_iso(), **out.run})
            self.apply_control(req, ctl)
            return out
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

        if out.kind == "env":            # build_check: no build command, or tool / path / dependency missing
            self._build_env(req, out.message)
            return

        if out.kind == "fail" and step == "build_setup":
            self._block(req, f"编译适配没能让工程编译通过：{out.message}。{HOW_TO_FIX_BUILD}")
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
            nxt = ON_OK[step]
            if step == "build_check":
                req.pop("build_setup_tries", None)          # builds now: a later environment problem gets a new try
            if step == "develop":
                env = out.data.get("build_env_problem") or {}
                after_build_failure = (req.get("feedback") or {}).get("from") == "build_check"
                req["feedback"] = None   # the rework request has been handled
                if env.get("is_env_problem") and after_build_failure:
                    # The develop agent read the build log and found no code problem: not a counted failure.
                    req["counters"]["build_fail"] = max(0, req["counters"]["build_fail"] - 1)
                    self._build_env(req, f"开发步骤判断上次编译失败不是代码问题：{env.get('reason', '')}")
                    return
                if self.ex.needs_build_setup(req):
                    nxt = "build_setup"
            self.store.transition(req, nxt, "orchestrator", out.message or f"{step} 完成")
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

        if out.kind == "blocked":        # merging: a local git problem a person has to look at (lesson 38)
            self._block(req, out.message)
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

    def _build_env(self, req: dict[str, Any], reason: str) -> None:
        """A build problem that is not the code's fault: let 编译适配 work out how to build (once), then a person."""
        tries = req.get("build_setup_tries", 0)
        short = reason if len(reason) <= 1500 else reason[:1500] + "…"
        if tries < BUILD_SETUP_TRIES:
            req["build_setup_tries"] = tries + 1
            self.store.transition(req, "build_setup", "orchestrator", f"编译环境问题，先做编译适配：{short}")
        else:
            self._block(req, f"编译环境问题，编译适配后仍未解决：{short}。{HOW_TO_FIX_BUILD}")

    def _block(self, req: dict[str, Any], reason: str) -> None:
        req["block_reason"] = reason
        if req["status"] != "blocked":
            req["blocked_from"] = req["status"]     # lesson 39: the state it stopped in, like paused_from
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

    def close_unrelated(self, rid: str, comment: str = "") -> None:
        """End an item at review because it needs no change to this project's software: offered only when at least one
        proposal judged so (the human confirms it). Nothing was branched yet; the design snapshots are removed."""
        req = self._load_in(rid, "pending_approval")
        sides = unrelated_sides(req)
        if not sides:
            raise ActionError("两份方案都判断需要改动本工程软件；不做这项任务请用「拒绝」")
        req["review_comment"] = comment
        self.ex.cleanup_snapshots(req)
        self.store.transition(req, UNRELATED, "human",
                              f"确认与软件无关，结束（方案 {' / '.join(sides)} 的判断）" + (f"：{comment}" if comment else ""))

    def repush(self, rid: str, note: str = "") -> str:
        """重新推送 a done item whose push failed (lesson 38: no connection only leaves it 未推送, not blocked)."""
        req = self._load_in(rid, "done")
        if not req.get("push_pending"):
            raise ActionError(f"{rid} 已经推送过了，不需要重新推送")
        ok, msg = self.ex.repush(req)
        self.store.transition(req, "done", "human", "重新推送：" + msg + (f"。{note}" if note else ""))
        if not ok:
            raise ActionError(msg)
        return msg

    def abandon(self, rid: str, comment: str = "") -> None:
        """Give up a blocked requirement: clean up its worktree/branch and end it as rejected."""
        req = self._load_in(rid, "blocked")
        warnings = self.ex.on_abandoned(req)
        req["review_comment"] = comment
        note = "放弃：" + (comment or req["block_reason"]) + ("；" + "；".join(warnings) if warnings else "")
        req["block_reason"] = ""
        self.store.transition(req, "rejected", "human", note)

    # ---------------------------------------------------------- pause / continue / cancel / edit
    def apply_control(self, req: dict[str, Any], ctl: dict[str, Any]) -> None:
        """Carry out a pause / cancel / restart request left by the web page (control.py), then clear it."""
        try:
            if ctl["action"] == "pause":
                self.pause(req["id"], ctl.get("note", ""), req=req)
            elif ctl["action"] == "restart":
                self.restart(req["id"], ctl.get("note", ""), req=req)
            else:
                self.cancel(req["id"], ctl.get("note", ""), req=req)
        except ActionError:
            pass                         # already paused / finished: nothing left to do
        control.clear(self.runs, req["id"])

    def pause(self, rid: str, note: str = "", actor: str = "human", req: dict[str, Any] | None = None) -> None:
        """Hold an item to change its information. A stopped step's uncommitted changes are dropped; continue_
        redoes that step from its start (or starts over when the information changed meanwhile)."""
        req = req or self.store.load(rid)
        status = req["status"]
        if status in TERMINAL or status == PAUSED:
            raise ActionError(f"{rid} 当前状态是 {status}，不能暂停")
        if req.get("worktree") and status in AUTO_STEPS:
            self.ex.discard_uncommitted(req)
        req["paused_from"] = status
        req["paused_project_fp"] = self.project_fp(req)
        req["info_changed"] = False
        self.store.transition(req, PAUSED, actor, f"暂停（停在 {status}）。{note}".strip())

    def cancel(self, rid: str, note: str = "", actor: str = "human", req: dict[str, Any] | None = None) -> None:
        """End an item for good: clean up its worktree, branch and snapshots. It cannot be continued."""
        req = req or self.store.load(rid)
        if req["status"] in TERMINAL:
            raise ActionError(f"{rid} 已经结束（{req['status']}），不能取消")
        warnings = self._cleanup(req)
        req["block_reason"] = ""
        self.store.transition(req, "cancelled", actor,
                              ("取消。" + note).strip() + ("；" + "；".join(warnings) if warnings else ""))

    def continue_(self, rid: str, note: str = "", actor: str = "human") -> bool:
        """Back into the queue. Returns True when it starts over: the item's information or its project's settings
        changed while it was paused (same effect as cancel + resubmit); otherwise it resumes where it stopped."""
        req = self._load_in(rid, PAUSED)
        fp_then, fp_now = req.get("paused_project_fp") or "", self.project_fp(req)
        restart = bool(req.get("info_changed")) or (bool(fp_then) and bool(fp_now) and fp_then != fp_now)
        if restart:
            warnings = self._reset(req, "暂停期间修改了信息")
            req["resume_to"] = None
            msg = "继续：暂停期间修改了信息，从头开始" + ("；" + "；".join(warnings) if warnings else "")
        else:
            frm = req.get("paused_from") or QUEUED
            req["resume_to"] = None if frm == QUEUED else frm
            msg = f"继续：从中断处（{frm}）继续"
        for k in ("paused_from", "paused_project_fp", "info_changed"):
            req.pop(k, None)
        self._note(req, note, "继续")
        self.store.transition(req, QUEUED, actor, (msg + "。" + note).strip("。") if note else msg)
        return restart

    def restart(self, rid: str, note: str = "", actor: str = "orchestrator", req: dict[str, Any] | None = None) -> None:
        """Start an item in progress over (back into the queue, first in line): the project settings it was working
        with changed (repository, branch, documents ...; not 编译与模块). Paused items are left alone: continue_
        sees the change itself."""
        req = req or self.store.load(rid)
        if req["status"] in TERMINAL or req["status"] == PAUSED:
            raise ActionError(f"{rid} 当前状态是 {req['status']}，不需要重新开始")
        frm = req["status"]
        warnings = self._reset(req, note or "工程设置已修改")
        for k in ("resume_to", "project_fp"):
            req.pop(k, None)
        msg = f"{note or '工程设置已修改'}，从头开始（原在 {frm}）" + ("；" + "；".join(warnings) if warnings else "")
        self.store.transition(req, QUEUED, actor, msg)

    def would_restart(self, req: dict[str, Any]) -> bool:
        fp_then, fp_now = req.get("paused_project_fp") or "", self.project_fp(req)
        return bool(req.get("info_changed")) or (bool(fp_then) and bool(fp_now) and fp_then != fp_now)

    def edit(self, rid: str, changes: dict[str, Any], attachments: list[tuple[str, bytes]] | None = None,
             actor: str = "human") -> None:
        """Change a paused or queued item's information (title, description, criteria, attributes, ID) and add
        attachments. On a paused item this makes the next continue start over."""
        req = self._load_in(rid, PAUSED, QUEUED)
        if changes.get("project") and changes["project"] != req["project"]:
            self._cleanup(req)               # worktree / snapshots belong to the old project: remove them first
            req["project"] = changes["project"]
        for k in ("title", "description", "acceptance_criteria", "source_req_id", "attributes", "dev_branch"):
            if k in changes:
                req[k] = changes[k]
        if "skip" in changes:
            req["skip"] = normalize_skip(changes["skip"])
        if attachments:
            req["attachments"] = list(req.get("attachments") or []) + self.store.add_attachments(req, attachments)
        if req["status"] == PAUSED:
            req["info_changed"] = True
        added = f"，追加附件 {len(attachments)} 个" if attachments else ""
        self.store.transition(req, req["status"], actor, f"修改信息{added}")

    def _cleanup(self, req: dict[str, Any]) -> list[str]:
        warnings = self.ex.on_abandoned(req) if req.get("worktree") else []
        self.ex.cleanup_snapshots(req)
        return warnings

    def _reset(self, req: dict[str, Any], reason: str) -> list[str]:
        """Clean up and forget all progress, as if the item had just been submitted. The old proposals are kept
        under discarded_rounds for the record; they are not handed to the agents as rework input."""
        warnings = self._cleanup(req)
        if req["design"].get("A") or req["design"].get("B") or req["previous_rounds"]:
            req.setdefault("discarded_rounds", []).append({
                "reason": reason, "at": now_iso(), "design": req["design"], "reviews": req["reviews"],
                "previous_rounds": req["previous_rounds"], "selected_proposal": req["selected_proposal"],
                "review_comment": req["review_comment"]})
        used = [req["design"].get("round", 1)] + [r.get("round", 1) for r in req["previous_rounds"]]
        req["design"] = {"round": max(used) + 1}          # new proposal folders, the old ones stay readable
        req["reviews"], req["consensus"], req["previous_rounds"] = {}, None, []
        req["selected_proposal"], req["review_comment"] = None, ""
        req["target_branch"] = req["feature_branch"] = req["worktree"] = None
        req["changed_modules"], req["artifacts"], req["outputs"] = [], {}, {}
        req["design_deviation"] = req["defect_report"] = req["block_reason"] = ""
        req["feedback"] = None
        req["counters"] = {k: 0 for k in req["counters"]}
        return warnings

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

    def resume(self, rid: str, to: str = "", note: str = "", reset_counters: bool = False) -> None:
        """Resume a blocked item; without `to`, from the state it stopped in (blocked_from)."""
        req = self._load_in(rid, "blocked")
        to = to or blocked_step(req)
        if to not in RESUMABLE:
            raise ActionError(f"不能恢复到 {to}；可选：{', '.join(sorted(RESUMABLE))}")
        if reset_counters:
            req["counters"] = {k: 0 for k in req["counters"]}
        req["block_reason"] = ""
        req.pop("blocked_from", None)
        req.pop("build_setup_tries", None)              # a person has looked at it: automatic tries start again
        self._note(req, note, f"恢复到 {to}")
        self.store.transition(req, to, "human", f"人工处理后恢复。{note}".strip())

    @staticmethod
    def _note(req: dict[str, Any], note: str, when: str) -> None:
        """Keep what a person wrote when resuming / continuing: every later agent step gets it (steps._context).
        Lesson 35: the note "use build_all.bat" only went into the history and no step ever saw it."""
        if note.strip():
            req.setdefault("human_notes", []).append({"at": now_iso(), "when": when, "note": note.strip()})
