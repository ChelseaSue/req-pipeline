"""数据统计 of the 集成 board (user request 2027-01-02): durations and interruptions of finished integration tasks, in the
shape of stats.task_summary, so that stats.overall and web_stats.py serve both boards. Read-only.

Everything comes from the status history: only the agents' steps and the build check leave a run record, merging, the
release build and the final merge do not. RULES says to the user what counts as what (口径与数据覆盖).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from orchestrator import integrate as iz
from orchestrator.stats import Board, _t

WAITS = ("it_review", "pending_confirm")
STEPS = ("merging", "resolving", "build_check", "fixing", "code_review", "unit_verify", "gen_it", "it_analysis", "it_review",
         "doc_fix", "release_build", "gen_docs", "pending_confirm", "finalizing")
LABELS = {**{s: iz.STATUS_LABEL[s] for s in STEPS}, "it_review": "测试问题审核等待", "pending_confirm": "人工确认等待",
          "flow": "流程级"}
IDLE = (("queued", "排队"), ("paused", "暂停"), ("blocked", "需人工介入"), ("failed", "执行失败"))
# what sent the code back for a change, by the step that found it
REWORK = {"build_check": "编译失败", "code_review": "代码评审未通过", "release_build": "编译发布文件失败",
          "unit_verify": "单元测试未通过", "gen_it": "集成测试未通过"}        # the last two: tasks from before 2026-12-31 / 12-22
IT_FAILED, NOT_SOLVED = "集成测试未通过", "自动修改没有解决，回到人工审核"
RULES = (
    "统计对象：已完成或已取消的集成任务。没有提交过的草稿不统计；取消后又修改、重新提交的，按重新提交后的那一次统计。",
    "总历时：从提交入队到结束，包含排队和各种等待。结束后再重新推送不改变结束时间。",
    "步骤耗时：任务停在这一步的时间，多次执行的相加；工作台中途关闭的时间也在里面。没有执行的步骤不计入该步骤的样本，"
    "例如选了跳过集成测试，或没有需要评审的代码。",
    "中断分四类，每次只计一次，算在发生的那一步。失败返工：合并冲突、冲突没有解决干净、编译失败、代码评审未通过、集成测试未通过、"
    "自动修改没有解决而回到人工审核、确认时退回、目标分支有新提交需要重新合并；阻塞：需人工介入、执行失败、额度用完；"
    "人为中断：取消；推送失败：合入后没有推送到远程。",
    "需人工处理的中断，除了阻塞、取消和推送失败，还有集成测试未通过、自动修改没有解决、确认时退回。",
    "继续、重试、审核决定、重新推送是对前一次中断的处置，只列出，不另计次数。正常的「确认合入」不算中断。")


def attempt(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The history of a finished task from its submission on: of the last one that was submitted, when it was cancelled
    and submitted again. [] while the task is in progress and for a draft that never was submitted."""
    if task.get("status") not in iz.TERMINAL:
        return []
    found, now = [], []
    for h in task.get("history") or []:
        if not _t(h.get("time")):
            continue
        if now and now[-1]["to"] == "cancelled":
            now = []                                    # changed after the cancel: another attempt
        if now or h.get("to") == "queued":
            now.append(h)
        if h.get("to") in iz.TERMINAL and now:
            found = now
    return found


def intervals(hist: list[dict[str, Any]]) -> list[tuple[str, datetime, datetime]]:
    """(status, from, to) up to the end; merging one branch after another is one stretch."""
    out: list[tuple[str, datetime, datetime]] = []
    for h, nxt in zip(hist, hist[1:]):
        if h["to"] in iz.TERMINAL:
            break
        a, b = _t(h["time"]), _t(nxt["time"])
        if out and out[-1][0] == h["to"]:
            out[-1] = (h["to"], out[-1][1], b)
        else:
            out.append((h["to"], a, b))
    return out


def _short(text: str, n: int = 100) -> str:
    line = next((x.strip() for x in str(text or "").splitlines() if x.strip()), "")
    return line if len(line) <= n else line[:n] + "…"


def _event(h: dict[str, Any], task: dict[str, Any]) -> dict[str, Any] | None:
    frm, to, note = h.get("from"), h.get("to"), h.get("note") or ""
    if to == "cancelled":
        return None if frm in ("paused", "blocked", "failed", "draft") else {"kind": "人为中断", "reason": "取消"}
    if to == "paused":
        return {"kind": "阻塞", "reason": "额度用完"}
    if to in ("blocked", "failed"):
        return {"kind": "阻塞", "reason": f"{'需人工介入' if to == 'blocked' else '执行失败'}：{_short(note) or '原因没有记录'}"}
    if to == "fixing" and frm in REWORK:
        return {"kind": "失败返工", "reason": REWORK[frm]}
    if to == "resolving" and frm in ("merging", "resolving"):
        return {"kind": "失败返工", "reason": "合并冲突" if frm == "merging" else "冲突没有解决干净"}
    if to == "it_analysis" and frm == "gen_it":
        return {"kind": "失败返工", "reason": IT_FAILED, "human": True}
    if to == "it_review" and frm in ("fixing", "doc_fix"):
        return {"kind": "失败返工", "reason": NOT_SOLVED, "human": True}
    if to == "merging" and frm == "finalizing":
        return {"kind": "失败返工", "reason": "目标分支有新提交，重新合并和测试"}
    if to == "queued" and frm == "pending_confirm" and note.startswith("退回"):
        return {"kind": "失败返工", "reason": f"确认时{_short(note)}", "human": True}
    if to == "done" and frm == "finalizing" and "推送失败" in note:
        left = ((task.get("results") or {}).get("final") or {}).get("push_errors") or []
        return {"kind": "推送失败", "reason": _short("；".join(left), 200) or "推送到远程失败"}
    return None


def _handling(h: dict[str, Any]) -> tuple[str, Any] | None:
    """(what was done, which interruptions it can belong to)."""
    frm, to = h.get("from"), h.get("to")
    stopped = lambda e: e["kind"] == "阻塞"
    if frm == to == "done":
        return "重新推送", lambda e: e["kind"] == "推送失败"
    if to == "cancelled":
        return "取消", stopped
    if frm in ("paused", "blocked", "failed"):
        return {("failed", "queued"): "重试", ("failed", "draft"): "修改配置"}.get((frm, to), "继续"), stopped
    if frm == "draft" and to == "queued":
        return "重新提交", stopped
    if frm == "it_review" and to == "queued":
        return "审核决定", lambda e: e["reason"] in (IT_FAILED, NOT_SOLVED)
    return None


def interruptions(task: dict[str, Any], hist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every interruption of one attempt, oldest first, with what was done about it."""
    out: list[dict[str, Any]] = []
    for h in hist:
        e = _event(h, task)
        if e:
            step = h["from"] if h.get("from") in STEPS else "flow"
            out.append({**e, "step": step, "step_label": LABELS[step], "time": h["time"], "handlings": []})
            continue
        what = _handling(h)
        of = next((e for e in reversed(out) if what[1](e)), None) if what else None
        if of:
            of["handlings"].append({"time": h["time"], "action": what[0], "note": h.get("note") or ""})
    return out


def summary(task: dict[str, Any]) -> dict[str, Any] | None:
    """Durations and interruptions of one finished integration task (None: in progress, or never submitted)."""
    hist = attempt(task)
    if not hist:
        return None
    created = _t(hist[0]["time"])
    end = next(_t(h["time"]) for h in hist if h["to"] in iz.TERMINAL)
    steps: dict[str, dict[str, Any]] = {s: {"segments": [], "seconds": 0.0, "known": False, "missing": False} for s in STEPS}
    waits = {k: 0.0 for k, _ in IDLE}
    for st, a, b in intervals(hist):
        secs = (b - a).total_seconds()
        if st in waits:
            waits[st] += secs
        elif st in steps:
            steps[st]["segments"].append({"start": a.isoformat(), "end": b.isoformat(), "seconds": secs, "outcome": "",
                                          "source": "状态历史"})
            steps[st]["seconds"] += secs
            steps[st]["known"] = True
    skipped = set()
    if (task.get("settings") or {}).get("skip_it"):
        skipped.add("gen_it")
    reviewed = ((task.get("results") or {}).get("review") or {}).get("rounds") or any(
        r.get("step") == "code_review" for r in task.get("runs") or [])
    if steps["code_review"]["segments"] and not reviewed:
        skipped.add("code_review")                      # no merged code that needed a review
    return {"id": task["id"], "title": task.get("title", ""), "project": task.get("project", ""), "kind": "integrate",
            "status": task["status"], "push_pending": bool(task.get("push_pending")),
            "created": created, "end": end, "total_s": (end - created).total_seconds(),
            "auto_s": sum(v["seconds"] for k, v in steps.items() if k not in WAITS),
            "waits": waits, "steps": steps, "skipped": skipped, "interruptions": interruptions(task, hist)}


BOARD = Board(url="/integrate/stats", item_url="/integrate/", steps=STEPS, waits=WAITS, labels=LABELS, summary=summary,
              status_label=lambda s: iz.STATUS_LABEL.get(s, s), ended_text="完成与取消", started="提交",
              end_states={"done": "已完成", "cancelled": "已取消"}, wait_title="人工审核和确认等待", wait_steps=WAITS, idle=IDLE,
              rules=RULES, optional=("unit_verify",), days=90)
