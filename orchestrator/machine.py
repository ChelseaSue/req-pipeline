"""V1.0 state machine (plan section 3).

The transition table below mirrors the state table in the plan; keep the two in sync.
The Workflow class never calls agents or git itself: it goes through an Executor, so the whole
machine can be tested with a fake one (orchestrator/fake.py) before the real executor exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Protocol

from orchestrator import control, quota
from orchestrator.store import Store, merges, normalize_skip, now_iso

# ------------------------------------------------------------------ the table

AGENT_STEPS = {                 # state -> the agent that runs it unless another is chosen on the page 模型设置 (models.agent_for)
    "design_a": "agent1", "design_b": "agent2",
    "review_a": "agent1", "review_b": "agent2",
    "doc_update": "agent1", "develop": "agent1", "build_setup": "agent1", "unit_verify": "agent2",
    "code_review": "agent1",
}
SCRIPT_STEPS = {"build_check", "merging"}          # run by the orchestrator, no agent
AUTO_STEPS = set(AGENT_STEPS) | SCRIPT_STEPS

# build_setup (编译适配) is entered only when needed (see _apply / _build_env): no build command yet, or a
# build failure that is the environment's fault, not the code's. The workflow itself knows no build system.
ON_OK = {
    "design_a": "design_b", "design_b": "review_a", "review_a": "review_b", "review_b": "pending_approval",
    "doc_update": "develop", "develop": "code_review", "code_review": "build_check", "build_setup": "build_check", "build_check": "unit_verify",
    "unit_verify": "merging", "merging": "pending_acceptance",
}
BUILD_SETUP_TRIES = 1          # automatic 编译适配 attempts per build-environment problem, then a person decides
HOW_TO_FIX_BUILD = ("请人工确认编译方式：在软件研发工作台「项目信息 → 编译与模块」填写参考编译脚本 / 程序的路径和编译说明"
                    "（也可以写在恢复的备注里），然后恢复到「编译适配」；已经有可用的编译命令时，直接填写编译命令后恢复到「编译门禁」")
COUNTED_NAME = {"code_review": "代码评审", "build_check": "编译门禁", "unit_verify": "单元验证"}    # as a person reads it
HOW_TO_GO_ON_REVIEW = "需要继续修改：写明意见，恢复到「编码」；确认这些不是问题：恢复到「编译门禁」放行，同样的代码不再评审。"
COUNTED = {"code_review": "review_fail", "build_check": "build_fail", "unit_verify": "unit_verify_fail"}   # fail -> develop, counted
COMMIT_AFTER = {"doc_update", "develop", "unit_verify"}                      # orchestrator commits their changes

UNRELATED = "unrelated"        # ended at review: analysis and reviewer agree the task needs no change to this software
TERMINAL = {"done", "rejected", "cancelled", UNRELATED}
QUEUED = "new"
PAUSED = "paused"              # held by a human (to change its information); does not hold the pipeline
ACCEPTANCE = "pending_acceptance"   # finished on its temporary branch (pushed); a person accepts, merging or not, or reopens it. Does not hold the pipeline
NOT_HOLDING = {QUEUED, PAUSED, ACCEPTANCE, "pending_approval", "blocked"}   # waiting: only AUTO_STEPS hold (Workflow.active)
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


def _now() -> datetime:
    return datetime.now().astimezone()       # aware, like the history times (store.now_iso); tests patch it


DEFAULT_AUTO_APPROVE_MINUTES = 60


def auto_approve_minutes(cfg: dict[str, Any]) -> int:
    """projects.yaml `auto_approve_minutes` (missing: 60; 0 or less: off; unreadable: the default)."""
    try:
        return max(0, int(cfg.get("auto_approve_minutes", DEFAULT_AUTO_APPROVE_MINUTES)))
    except (TypeError, ValueError):
        return DEFAULT_AUTO_APPROVE_MINUTES


AUTO_APPROVE_PREFIX = "超过"   # notes of an automatic approval start with "超过 N 分钟未审核，自动通过" (notify.py relies on it)


def review_totals(review: dict[str, Any] | None) -> dict[str, int] | None:
    """{"A": n, "B": n} of one review: its `totals` (steps._review sums the five dimensions), else the sum of its
    `scores` (a number per side in old or fake reviews). None when it cannot be told."""
    if not review:
        return None
    t = review.get("totals")
    if isinstance(t, dict) and all(isinstance(t.get(s), (int, float)) for s in ("A", "B")):
        return {s: t[s] for s in ("A", "B")}
    out = {}
    for s in ("A", "B"):
        v = (review.get("scores") or {}).get(s)
        if isinstance(v, dict):
            out[s] = sum(x for x in v.values() if isinstance(x, (int, float)))
        elif isinstance(v, (int, float)):
            out[s] = v
        else:
            return None
    return out


def combined_totals(req: dict[str, Any]) -> dict[str, int] | None:
    """Both reviews' totals added up per proposal (max 100 each); None until both reviews are in."""
    ts = [review_totals((req.get("reviews") or {}).get(k)) for k in ("by_agent1", "by_agent2")]
    if not all(ts):
        return None
    return {s: ts[0][s] + ts[1][s] for s in ("A", "B")}


def auto_pick(req: dict[str, Any]) -> tuple[str | None, str]:
    """The proposal an automatic approval takes (user rule 2026-12-07, revised): the higher combined total of both
    reviews, not one reviewer's recommendation (BUG-001: agent1 recommended A, A 34+28=62 against B 32+36=68).
    Equal totals: the proposal both reviewers recommend; equal and split: none (a person decides).
    Returns (side or None, how it was chosen as text; "" when the reviews are not complete)."""
    tot = combined_totals(req)
    if not tot:
        return None, ""
    if tot["A"] != tot["B"]:
        side = "A" if tot["A"] > tot["B"] else "B"
        return side, f"两份评审合计分更高的方案 {side}（A {tot['A']} / B {tot['B']} 分）"
    recs = {((req.get("reviews") or {}).get(k) or {}).get("recommend") for k in ("by_agent1", "by_agent2")}
    if len(recs) == 1 and recs <= {"A", "B"}:
        side = recs.pop()
        return side, f"双方都推荐的方案 {side}（合计分相同，各 {tot['A']} 分）"
    return None, f"两份方案合计分相同（各 {tot['A']} 分）且双方推荐不一致"


def auto_approve_info(req: dict[str, Any], minutes: int) -> dict[str, Any] | None:
    """When a pending_approval item is approved automatically (user rule 2026-12-07): `minutes` after it last
    entered pending_approval, with the proposal auto_pick chooses (higher combined review total).

    Returns None when it never is (switched off with 0, not pending, reviews incomplete), otherwise
    {"side": "A"|"B"|None, "due": datetime | None, "why": str, "reason": str}: due is None when it keeps waiting for a
    person: the chosen proposal judged the task unrelated to this project's software (ending a task is a person's
    decision), or equal totals with split recommendations."""
    if not minutes or minutes <= 0 or req.get("status") != "pending_approval":
        return None
    side, why = auto_pick(req)
    if not why:
        return None
    if side is None:
        return {"side": None, "due": None, "why": why, "reason": f"{why}，不会自动通过，需要人工决定"}
    if (((req.get("design") or {}).get(side) or {}).get("software_related")) is False:
        return {"side": side, "due": None, "why": why, "reason": f"{why}判断与软件无关，不会自动通过，需要人工决定"}
    entered = next((h.get("time") for h in reversed(req.get("history") or []) if h.get("to") == "pending_approval"), "")
    try:
        due = datetime.fromisoformat(entered) + timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return None
    if due.tzinfo is None:
        due = due.astimezone()
    if due <= _now():
        return {"side": side, "due": due, "why": why,
                "reason": f"已超过 {minutes} 分钟未审核，后台处理程序将自动选定{why}并继续"}
    return {"side": side, "due": due, "why": why, "reason": f"{due:%m-%d %H:%M} 前未审核，将自动选定{why}并继续"}


# ------------------------------------------------------------------ executor interface

@dataclass
class Outcome:
    """Result of running one auto step.

    kind: ok | fail (build/unit-verify failure, counted) | conflict (merging) | blocked (merging: local git problem) |
          quota (the account's limit: paused, data = quota.paused_until) |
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
    def after_accept(self, req: dict[str, Any]) -> list[str]: ...      # 验收通过: delete temporary branches; notes
    def prepare_merge(self, req: dict[str, Any]) -> None: ...          # 验收通过并合并: worktree of the kept branch again


def delivered_text(req: dict[str, Any]) -> str:
    return "已合入开发分支" if merges(req) else "已完成开发（改动在临时分支上，验收时决定是否合并）"


class ActionError(Exception):
    """A human action that is not allowed in the requirement's current state."""


# ------------------------------------------------------------------ workflow

class Workflow:
    def __init__(self, store: Store, executor: Executor, max_failures: int = 3, runs_dir: Path | None = None,
                 project_fp: Callable[[dict[str, Any]], str] | None = None, auto_approve_minutes: int = 0):
        self.store = store
        self.ex = executor
        self.max_failures = max_failures
        self.auto_approve_minutes = int(auto_approve_minutes or 0)   # 0: a pending review waits for a person
        self.runs = Path(runs_dir) if runs_dir else store.events_path.parent     # control requests live here
        self.project_fp = project_fp or (lambda req: "")    # fingerprint of the item's project settings
        # another board's item holding the processing slot (design tasks share it, user rule 2026-12-18);
        # set by scheduler.Scheduler / the web backend. None: only this workflow's items count.
        self.others: Callable[[], dict[str, Any] | None] | None = None

    # ---------------------------------------------------------- queue / loop
    def active(self) -> dict[str, Any] | None:
        """The requirement currently holding the pipeline (V1.0 runs one at a time).

        Only an item in an automatic step holds it (user rule 2026-12-07): waiting for a person (pending_approval,
        blocked, pending_acceptance, paused) lets the queue go on, so that waiting time is not lost.
        """
        busy = [r for r in self.store.all() if r["status"] in AUTO_STEPS]
        return busy[0] if busy else None

    @staticmethod
    def _queue_rank(req: dict[str, Any]) -> int:
        """Queue order (user rules 2026-12-07): items that come back into the queue (approved / resumed / returned
        while another one ran, continued after a pause, reopened at acceptance, restarted) before items that never
        started; within each group by original creation time (store.all order, the sort is stable)."""
        started = req.get("resume_to") or any(h.get("to") in AUTO_STEPS for h in req.get("history") or [])
        return 0 if started else 1

    def queue_key(self, req: dict[str, Any]) -> tuple:
        """Position in the queue, comparable with design tasks' (scheduler.Scheduler): returning items first, then
        by creation time."""
        return self._queue_rank(req), req.get("created_at", ""), req.get("seq", 0)

    def tick_reviews(self) -> str | None:
        """Reviews not decided in time are approved automatically: any of them, they hold nothing."""
        for r in self.store.all():
            if r["status"] == "pending_approval":
                info = self.auto_approve_plan(r)
                if info and info["due"] and _now() >= info["due"]:
                    self.auto_approve(r["id"])
                    return f"{r['id']}: pending_approval -> {self.store.load(r['id'])['status']}（超时自动通过）"
        return None

    def next_queued(self, ready: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any] | None:
        queued = sorted((r for r in self.store.all() if r["status"] == QUEUED and (not ready or ready(r))), key=self.queue_key)
        return queued[0] if queued else None

    def start(self, req: dict[str, Any]) -> str:
        """Take a queued item out of the queue into its first (or resumed) step."""
        to = req.pop("resume_to", None) or "design_a"           # set by continue_ / _go (where it goes on from)
        if not req.pop("go_on", None):                 # not after a pause at the account's limit: nothing to go on with
            quota.forget(self.runs, req["id"])
        if to == "design_a" and not req.get("previous_rounds"):
            label = "问题，开始根因分析和设计" if req.get("kind") == "bug" else "需求，开始设计"
            note = f"轮到该{label}"
        else:
            note = f"轮到该{'问题' if req.get('kind') == 'bug' else '需求'}，从 {to} 继续"
        req["project_fp"] = self.project_fp(req)       # the settings this run works with (see step)
        self.store.transition(req, to, "orchestrator", note)
        return f"{req['id']}: new -> {to}"

    def tick(self) -> str | None:
        """Advance the pipeline by at most one step. Returns what happened, or None if idle (or another board's
        item holds the processing slot: then nothing new starts here)."""
        what = self.tick_reviews()
        if what:
            return what
        req = self.active()
        if req is None:
            if self.others and self.others():
                return None
            nxt = self.next_queued()
            return self.start(nxt) if nxt else None
        before = req["status"]
        self.step(req["id"])
        return f"{req['id']}: {before} -> {self.store.load(req['id'])['status']}"

    def _go(self, req: dict[str, Any], to: str, actor: str, note: str) -> None:
        """Back from waiting for a person into `to`. Into an automatic step while another item holds the pipeline:
        back in the queue instead (resume_to; ahead of never-started items, see _queue_rank), it goes on once that item reaches a waiting point (user rule
        2026-12-07: the running item is not interrupted)."""
        busy = (self.active() or (self.others() if self.others else None)) if to in AUTO_STEPS else None
        if busy and busy["id"] != req["id"]:
            req["resume_to"] = to
            self.store.transition(req, QUEUED, actor,
                                  f"{note}；当前在处理 {busy['id']}，它走到等待点后接着从 {to} 继续".lstrip("；"))
        else:
            self.store.transition(req, to, actor, note)

    # ---------------------------------------------------------- automatic approval
    def auto_approve_plan(self, req: dict[str, Any]) -> dict[str, Any] | None:
        return auto_approve_info(req, self.auto_approve_minutes)

    def next_auto_approve_s(self) -> float | None:
        """Seconds until the earliest pending review is approved automatically (0 when overdue), None when no
        review will be: run --once keeps waiting instead of stopping (nothing else would wake it up in time)."""
        dues = [i["due"] for r in self.store.all() if r["status"] == "pending_approval"
                for i in [self.auto_approve_plan(r)] if i and i["due"]]
        return max(0.0, (min(dues) - _now()).total_seconds()) if dues else None

    def auto_approve(self, rid: str) -> None:
        """No review decision within auto_approve_minutes: go on with the proposal auto_pick chooses. Rechecked on
        the fresh item (a person may have decided meanwhile). A failure to create the branch blocks the item with
        the reason, instead of retrying every pass."""
        req = self._load_in(rid, "pending_approval")
        info = self.auto_approve_plan(req)
        if not info or not info["due"] or _now() < info["due"]:
            raise ActionError(f"{rid} 还不能自动通过")
        side = info["side"]
        note = f"{AUTO_APPROVE_PREFIX} {self.auto_approve_minutes} 分钟未审核，自动通过：选定{info['why']}"
        try:
            self._approve(req, side, "", "orchestrator", note)
        except ActionError:
            raise
        except Exception as e:
            self._block(self.store.load(rid), f"{note}，但创建开发分支失败：{type(e).__name__}: {e}")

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
        quota.begin(self.runs, rid, step)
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
            req["runs"].append({"step": step, "executor": out.run.get("agent") or AGENT_STEPS.get(step, "orchestrator"),
                                "outcome": "stopped", "message": f"{control.LABEL[ctl['action']]}，丢弃本步结果（{out.kind}）",
                                "ended_at": now_iso(), **out.run})
            self.apply_control(req, ctl)
            return out
        self._apply(req, step, out)
        return out

    # ---------------------------------------------------------- applying results
    def _apply(self, req: dict[str, Any], step: str, out: Outcome) -> None:
        req["runs"].append({
            "step": step, "executor": out.run.get("agent") or AGENT_STEPS.get(step, "orchestrator"), "outcome": out.kind,
            "message": out.message[:2000], "ended_at": now_iso(), **out.run,
        })

        if out.kind == "quota":
            self._pause_at_limit(req, step, out.data)
            return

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
            if step == "merging" and req.pop("merge_at_accept", None):
                notes = self._after_accept(req)      # merged at 验收通过 (lesson 62): the item is closed now
                self.store.transition(req, "done", "orchestrator", (out.message or "合并完成") + "；任务关闭"
                                      + "".join("；" + n for n in notes))
                return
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
            if step == "code_review":
                req["counters"][COUNTED[step]] = 0           # passed: later changes get their own rounds
                if self.ex.needs_build_setup(req):
                    nxt = "build_setup"
            self.store.transition(req, nxt, "orchestrator", out.message or f"{step} 完成")
            return

        if out.kind == "fail" and step in COUNTED:
            key = COUNTED[step]
            req["counters"][key] = req["counters"].get(key, 0) + 1      # an item from before the step has no such counter
            n = req["counters"][key]
            req["feedback"] = {"from": step, "kind": "fail", "count": n, "detail": out.message, "data": out.data}
            if step == "code_review":
                req["outputs"][step] = out.data          # the next review reads what this one found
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
                self._block(req, f"{COUNTED_NAME[step]}第 {n} 次失败，超过 {self.max_failures} 次上限"
                            + (f"。{HOW_TO_GO_ON_REVIEW}还没有解决的问题：\n{out.message}" if step == "code_review" else ""))
            else:
                self.store.transition(req, "develop", "orchestrator", f"{COUNTED_NAME[step]}失败（{n}/{self.max_failures}），退回修改")
            return

        if out.kind == "conflict" and step == "merging":
            req["feedback"] = {"from": "merging", "kind": "conflict", "detail": out.message, "data": out.data}
            again = ""
            if req.pop("merge_at_accept", None):     # the code changes again: a person looks at it before it is closed
                again = "；解决后照常编译、单元验证并合并，合并后回到待验收，请再确认一次"
            self.store.transition(req, "develop", "orchestrator", "rebase 冲突，退回解决" + again)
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

    def _pause_at_limit(self, req: dict[str, Any], step: str, pause: dict[str, Any]) -> None:
        """The account's limit ended the step (user request 2026-12-30): paused like by a person, but what the agent has
        written stays in the worktree, and the item goes on by itself when the limit is over (go_on_due)."""
        req["pause"] = {**pause, "step": step}
        quota.remember(self.runs, req["id"], step)
        req["paused_from"], req["paused_project_fp"], req["info_changed"] = step, self.project_fp(req), False
        self.store.transition(req, PAUSED, "orchestrator", quota.note(req["pause"], step))

    def go_on_due(self) -> str | None:
        """An item paused at the account's limit whose time has come goes on (scheduler.Scheduler.tick)."""
        r = next((r for r in self.store.all() if (d := quota.waits(r)) and d <= _now()), None)
        if r is None:
            return None
        self.continue_(r["id"], actor="orchestrator", why="用量恢复时间已到，自动继续")
        return f"{r['id']}: paused -> {QUEUED}（用量恢复时间已到，自动继续）"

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
        self._approve(req, selected, comment, "human", f"审核通过，选定方案 {selected}。{comment}".strip())

    def _approve(self, req: dict[str, Any], selected: str, comment: str, actor: str, note: str) -> None:
        if selected not in ("A", "B"):
            raise ActionError("选定方案只能是 A 或 B")
        req["selected_proposal"] = selected
        req["review_comment"] = comment
        self.ex.on_approved(req)          # creates worktree; if it raises, the requirement stays pending
        self._drop_snapshots(req)         # the design snapshot is no longer needed (unless another item designs)
        self._go(req, "doc_update", actor, note)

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
        self._go(req, "design_a", "human", f"退回修改：{comment}")

    def reject(self, rid: str, comment: str = "") -> None:
        req = self._load_in(rid, "pending_approval")
        req["review_comment"] = comment
        self._drop_snapshots(req)
        self.store.transition(req, "rejected", "human", f"拒绝：{comment}".strip("：: "))

    def close_unrelated(self, rid: str, comment: str = "") -> None:
        """End an item at review because it needs no change to this project's software: offered only when at least one
        proposal judged so (the human confirms it). Nothing was branched yet; the design snapshots are removed."""
        req = self._load_in(rid, "pending_approval")
        sides = unrelated_sides(req)
        if not sides:
            raise ActionError("两份方案都判断需要改动本工程软件；不做这项任务请用「拒绝」")
        req["review_comment"] = comment
        self._drop_snapshots(req)
        self.store.transition(req, UNRELATED, "human",
                              f"确认与软件无关，结束（方案 {' / '.join(sides)} 的判断）" + (f"：{comment}" if comment else ""))

    # ---------------------------------------------------------- acceptance (after the merge)
    def accept(self, rid: str, comment: str = "", merge: bool = False) -> None:
        """验收通过 (user rule 2026-12-17: whether to merge is decided here, not when the item is created).
        merge: the kept temporary branch goes into the development branch through the merging step (sync, rebase,
        rebuild when the development branch moved, --no-ff merge, push); the item is closed when that succeeds and
        its temporary branches are deleted. A rebase conflict sends it to develop and back to 待验收 once merged.
        Not merging: closed now, the temporary branch stays. An item merged before acceptance (created before
        2026-12-17 with 合并 chosen) is only closed. A 未推送 mark stays (re-push later)."""
        req = self._load_in(rid, ACCEPTANCE)
        req["acceptance_comment"] = comment
        if merge and not merges(req):
            req["merge"], req["merge_at_accept"] = True, now_iso()
            try:
                self.ex.prepare_merge(req)
            except Exception as e:                   # noqa: BLE001 - nothing changed: it stays 待验收
                raise ActionError(f"没能开始合并：{e}") from e
            self._go(req, "merging", "human", "验收通过，合并进开发分支" + (f"：{comment}" if comment else ""))
            return
        notes = self._after_accept(req)
        self.store.transition(req, "done", "human", "验收通过，关闭任务" + (f"：{comment}" if comment else "")
                              + "".join("；" + n for n in notes))

    def _after_accept(self, req: dict[str, Any]) -> list[str]:
        """Clean up after 验收通过 (user request 2026-12-14): temporary branches, the design snapshot, build output left
        next to the worktree. A cleanup failure is noted, it never keeps the item open."""
        try:
            notes = self.ex.after_accept(req)
        except Exception as e:                       # noqa: BLE001 - the acceptance itself stands
            notes = [f"清理临时分支时出错：{type(e).__name__}: {e}"]
        if not req.get("push_pending") and not any("没有删除" in n or "出错" in n for n in notes):
            req["branches_cleaned"] = now_iso()       # housekeeping.cleanup skips it
        self._drop_snapshots(req)
        return notes

    def reopen(self, rid: str, comment: str) -> None:
        """验收退回: the merged work has a problem. The change stays on the development branch (user rule
        2026-12-07: no revert); the item goes back into the queue and its next round analyses the problem on top of
        the merged code (steps._design: design_reopen.md). An item that was not merged goes on from its temporary branch,
        in a new one; the delivered branch stays as it is (projects.start_point). Not while the push is pending: the next round merges into
        the development branch again, the earlier temporary branch and unpushed commits must be pushed first."""
        req = self._load_in(rid, ACCEPTANCE)
        if not comment.strip():
            raise ActionError("退回必须填写验收意见：补充描述发现的问题")
        if req.get("push_pending"):
            raise ActionError(f"{rid} 还没有推送成功：请先「重新推送」，再退回")
        merged = {"target_branch": req.get("target_branch"), "feature_branch": req.get("feature_branch"),
                  "merge_commit": (req.get("artifacts") or {}).get("merge_commit", ""),
                  "merged": merges(req), "commit": (req.get("artifacts") or {}).get("delivered_commit", ""),
                  "changed_files": (req.get("artifacts") or {}).get("changed_files") or [],
                  "changed_modules": req.get("changed_modules") or [], "at": now_iso()}
        req.setdefault("deliveries", []).append({"round": req["design"]["round"], **merged, "reopened": comment})
        req["previous_rounds"].append({
            "round": req["design"]["round"], "design": req["design"], "reviews": req["reviews"],
            "consensus": req["consensus"], "selected_proposal": req["selected_proposal"],
            "review_comment": req["review_comment"], "comment": comment, "after_merge": merged})
        req["design"] = {"round": req["design"]["round"] + 1}
        req["reviews"], req["consensus"], req["selected_proposal"], req["review_comment"] = {}, None, None, comment
        req["target_branch"] = req["feature_branch"] = req["worktree"] = None
        req["changed_modules"], req["artifacts"], req["outputs"] = [], {}, {}
        req["design_deviation"] = req["defect_report"] = req["block_reason"] = ""
        req["feedback"] = None
        req["counters"] = {k: 0 for k in req["counters"]}
        for k in ("resume_to", "project_fp", "push_problem"):
            req.pop(k, None)
        self.store.transition(req, QUEUED, "human", f"验收退回，重新分析：{comment}")

    def repush(self, rid: str, note: str = "") -> str:
        """重新推送 an item whose push failed (lesson 38: no connection only leaves it 未推送, not blocked); while it
        waits for acceptance or after it was closed."""
        req = self._load_in(rid, "done", ACCEPTANCE)
        if not req.get("push_pending"):
            raise ActionError(f"{rid} 已经推送过了，不需要重新推送")
        ok, msg = self.ex.repush(req)
        if ok and req["status"] == "done":          # accepted while unpushed: clean up now that it is pushed
            msg += "".join("；" + n for n in self._after_accept(req))
        self.store.transition(req, req["status"], "human", "重新推送：" + msg + (f"。{note}" if note else ""))
        if not ok:
            raise ActionError(msg)
        return msg

    def abandon(self, rid: str, comment: str = "") -> None:
        """Give up a blocked requirement: clean up its worktree/branch and end it as rejected."""
        req = self._load_in(rid, "blocked")
        warnings = self.ex.on_abandoned(req)
        self._drop_snapshots(req)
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
        if status in TERMINAL or status in (PAUSED, ACCEPTANCE):
            raise ActionError(f"{rid} 当前状态是 {status}，不能暂停" + (f"：{delivered_text(req)}，只能验收通过或退回" if status == ACCEPTANCE else ""))
        if req.get("worktree") and status in AUTO_STEPS:
            self.ex.discard_uncommitted(req)
        # a queued item that goes on from somewhere (approved / resumed while another ran) keeps that place
        req["paused_from"] = (req.pop("resume_to", None) or status) if status == QUEUED else status
        req["paused_project_fp"] = self.project_fp(req)
        req["info_changed"] = False
        self.store.transition(req, PAUSED, actor, f"暂停（停在 {req['paused_from']}）。{note}".strip())

    def cancel(self, rid: str, note: str = "", actor: str = "human", req: dict[str, Any] | None = None) -> None:
        """End an item for good: clean up its worktree, branch and snapshots. It cannot be continued."""
        req = req or self.store.load(rid)
        if req["status"] in TERMINAL:
            raise ActionError(f"{rid} 已经结束（{req['status']}），不能取消")
        if req["status"] == ACCEPTANCE:
            raise ActionError(f"{rid} {delivered_text(req)}，不能取消：请验收通过，或退回重新分析")
        warnings = self._cleanup(req)
        req["block_reason"] = ""
        self.store.transition(req, "cancelled", actor,
                              ("取消。" + note).strip() + ("；" + "；".join(warnings) if warnings else ""))

    def continue_(self, rid: str, note: str = "", actor: str = "human", why: str = "继续") -> bool:
        """Back into the queue. Returns True when it starts over: the item's information or its project's settings
        changed while it was paused (same effect as cancel + resubmit); otherwise it resumes where it stopped."""
        req = self._load_in(rid, PAUSED)
        fp_then, fp_now = req.get("paused_project_fp") or "", self.project_fp(req)
        restart = bool(req.get("info_changed")) or (bool(fp_then) and bool(fp_now) and fp_then != fp_now)
        if restart:
            warnings = self._reset(req, "暂停期间修改了信息")
            req["resume_to"] = None
            msg = f"{why}：暂停期间修改了信息，从头开始" + ("；" + "；".join(warnings) if warnings else "")
        else:
            frm = req.get("paused_from") or QUEUED
            req["resume_to"] = None if frm == QUEUED else frm
            msg = f"{why}：从中断处（{frm}）继续"
            if req.get("pause"):
                req["go_on"] = True               # the step goes on where the limit cut it off (quota.py)
        for k in ("pause", "paused_from", "paused_project_fp", "info_changed"):
            req.pop(k, None)
        self._note(req, note, "继续")
        self.store.transition(req, QUEUED, actor, (msg + "。" + note).strip("。") if note else msg)
        return restart

    def restart(self, rid: str, note: str = "", actor: str = "orchestrator", req: dict[str, Any] | None = None) -> None:
        """Start an item in progress over (back into the queue, first in line): the project settings it was working
        with changed (repository, branch, documents ...; not 编译与模块). Paused items are left alone: continue_
        sees the change itself."""
        req = req or self.store.load(rid)
        if req["status"] in TERMINAL or req["status"] in (PAUSED, ACCEPTANCE):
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
        if req["status"] == QUEUED and req.get("resume_to"):
            raise ActionError(f"{rid} 已经开始（排队等着从 {req['resume_to']} 继续）：先暂停，再修改信息")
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
        if req["status"] == PAUSED and (changes or attachments):
            req["info_changed"] = True
        added = f"，追加附件 {len(attachments)} 个" if attachments else ""
        self.store.transition(req, req["status"], actor, f"修改信息{added}")

    def _cleanup(self, req: dict[str, Any]) -> list[str]:
        warnings = self.ex.on_abandoned(req) if req.get("worktree") else []
        self._drop_snapshots(req)
        return warnings

    DESIGN_STEPS = ("design_a", "design_b", "review_a", "review_b")

    def _drop_snapshots(self, req: dict[str, Any]) -> None:
        """Remove the project's design snapshots, unless another item of the same project is designing or reviewing
        right now and reads one of them (possible since waiting items free the slot, lesson 50); the next design
        start removes stale ones anyway (gitops.ensure_snapshot)."""
        busy = any(r["id"] != req["id"] and r.get("project") == req.get("project") and r["status"] in self.DESIGN_STEPS
                   for r in self.store.all())
        if not busy:
            try:
                self.ex.cleanup_snapshots(req)
            except Exception:                        # noqa: BLE001 - best effort, a locked folder goes next time
                pass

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
        for k in ("pause", "go_on"):
            req.pop(k, None)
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
        self._go(req, to, "human", f"调试：回退到 {to} 重跑。{note}".strip())

    def resume(self, rid: str, to: str = "", note: str = "", reset_counters: bool = False) -> None:
        """Resume a blocked item; without `to`, from the state it stopped in (blocked_from)."""
        req = self._load_in(rid, "blocked")
        to = to or blocked_step(req)
        if to not in RESUMABLE:
            raise ActionError(f"不能恢复到 {to}；可选：{', '.join(sorted(RESUMABLE))}")
        if reset_counters:
            req["counters"] = {k: 0 for k in req["counters"]}
        if blocked_step(req) == "code_review" and to in ("build_setup", "build_check", "unit_verify", "merging"):
            self.ex.accept_review(req)                  # a person let the code go as it is: not reviewed again
            req["feedback"] = None
            last = req["outputs"].get("code_review")
            if last and not last.get("passed", True):
                req["outputs"]["code_review"] = {**last, "passed": True, "waived": note.strip() or "人工放行"}
        req["block_reason"] = ""
        req.pop("blocked_from", None)
        req.pop("build_setup_tries", None)              # a person has looked at it: automatic tries start again
        self._note(req, note, f"恢复到 {to}")
        self._go(req, to, "human", f"人工处理后恢复。{note}".strip())

    @staticmethod
    def _note(req: dict[str, Any], note: str, when: str) -> None:
        """Keep what a person wrote when resuming / continuing: every later agent step gets it (steps._context).
        Lesson 35: the note "use build_all.bat" only went into the history and no step ever saw it."""
        if note.strip():
            req.setdefault("human_notes", []).append({"at": now_iso(), "when": when, "note": note.strip()})
