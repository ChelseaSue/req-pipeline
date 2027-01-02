"""数据统计 (UI v4): durations and 任务中断次数 of finished work items, read-only, from what the workflow records
(development items here, integration tasks in stats_integrate.py; a `Board` says what differs, web_stats.py draws both).
(runs: started_at / ended_at / duration_s / outcome; history: time / actor / from / to / note).

Rules (交互与样式说明 v4, 数据统计):
- an item is in the sample once it reached done / rejected / cancelled / 与软件无关; its end is the first time it got there
  (a later 重新推送 keeps it), the total is created -> end, waits included;
- step time = the sum of every run of that step (failed, redone and stopped runs included); retries inside one run
  are already summed in that run; a step without a usable time is left out of that step's sample, and so is a
  step the item skipped (no SRS / SAD to update, SWE.1–SWE.4 skipped when it was created, no module changed);
- one interruption counts once and belongs to the step it happened in. Kinds: 人为中断 (paused, cancelled by a
  person, restarted because the project settings changed), 失败返工 (build / unit verification / merge back to
  develop; 验收退回), 阻塞 (first entry into blocked; blocked -> blocked notes skipped), 推送失败 (a merge left it
  未推送; the merge result is on merging -> pending_acceptance, on merging -> done in items from before 验收).
  Continuing, resuming, editing, abandoning, cancelling a paused / blocked item are handlings of the interruption
  before them, re-pushing is a handling of its 推送失败; listed but not counted. Routine review decisions and
  验收通过 are not counted.
RULES says the same to the user (口径与数据覆盖): change both together.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Iterable

from orchestrator.store import kind_of
from orchestrator.webdata import label

TERMINAL = ("done", "rejected", "cancelled", "unrelated")
STEP_ROWS = ("design_a", "design_b", "review_a", "review_b", "pending_approval", "doc_update", "develop", "code_review",
             "build_setup", "build_check", "unit_verify", "merging", "pending_acceptance")
WAIT_ROWS = ("pending_approval", "pending_acceptance")         # waits for a person, from the status history
STEP_LABEL = {**{s: label(s) for s in STEP_ROWS}, "pending_approval": "人工审核等待",
              "pending_acceptance": "人工验收等待", "flow": "流程级"}
KINDS = ("人为中断", "失败返工", "阻塞", "推送失败")
RUN_STEPS = set(STEP_ROWS) - set(WAIT_ROWS)
ACTIVE = set(STEP_ROWS) | {"new"}


RULES = (
    "统计对象：已完成、已拒绝、已取消或判为与软件无关的任务。结束时间是第一次到达这些状态的时间，之后重新推送不改变它。",
    "总历时：从录入到结束，包含各种等待。",
    "步骤耗时：同一步骤每次执行的时间相加，失败、重做、被停止的执行都算。没有有效时间的步骤、任务跳过的步骤，不计入该步骤的样本。",
    "中断分四类，每次只计一次，算在发生的那一步。人为中断：暂停、取消、因工程设置变更从头开始；失败返工：代码评审、编译、单元验证、"
    "合并未通过退回编码，验收退回重新分析；阻塞：进入阻塞状态，含额度用完；推送失败：合并后没有推送到远程。",
    "继续、恢复、修改信息、放弃、重新推送是对前一次中断的处置，只列出，不另计次数。审核时的通过、退回、拒绝和验收通过不算中断。")


def _t(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def end_time(req: dict[str, Any]) -> datetime | None:
    """First time the item reached an end state."""
    return next((_t(h.get("time")) for h in req.get("history") or [] if h.get("to") in TERMINAL), None)


def _run_seconds(run: dict[str, Any]) -> tuple[float | None, str]:
    a, b = _t(run.get("started_at")), _t(run.get("ended_at"))
    if a and b and b >= a:
        return (b - a).total_seconds(), "起止时间"
    d = run.get("duration_s")
    if isinstance(d, (int, float)) and d >= 0:
        return float(d), "duration_s"
    return None, ""


def status_intervals(req: dict[str, Any]) -> list[tuple[str, datetime, datetime]]:
    """(status, from, to) for every stretch the item spent in one status, up to its end."""
    hist = [h for h in req.get("history") or [] if _t(h.get("time"))]
    out = []
    for i, h in enumerate(hist):
        if h.get("to") in TERMINAL:
            break
        nxt = hist[i + 1] if i + 1 < len(hist) else None
        if nxt:
            out.append((h["to"], _t(h["time"]), _t(nxt["time"])))
    return out


def _block_reason(req: dict[str, Any], step: str, when: str, note: str) -> str:
    run = next((r for r in reversed(req.get("runs") or [])
                if r.get("step") == step and (r.get("ended_at") or "") <= when and r.get("outcome") != "stopped"), None)
    msg = str((run or {}).get("message") or "") + " " + note
    outcome = (run or {}).get("outcome")
    if outcome == "timeout" or "超时" in note:
        return "超时"
    if "GitError" in msg or outcome == "blocked":
        return "git / 合并问题"
    if outcome == "agent_error":
        return "额度用完" if any(k in msg.lower() for k in ("quota", "usage limit", "额度用完", "用量已到上限")) else "agent 调用失败"
    if outcome == "fail" or "超过" in note:
        return "失败超过上限"
    if outcome == "env" or "编译环境" in note:
        return "编译环境问题"
    return "原因未知"


def interruptions(req: dict[str, Any]) -> list[dict[str, Any]]:
    """Every interruption of one item with its handlings (see the module docstring)."""
    out: list[dict[str, Any]] = []
    hist = req.get("history") or []
    for i, h in enumerate(hist):
        frm, to, actor, note, when = h.get("from"), h.get("to"), h.get("actor"), h.get("note", ""), h.get("time", "")
        ev = None
        if to == "paused" and actor == "orchestrator":           # the account's limit (machine._pause_at_limit)
            ev = {"kind": "阻塞", "step": frm, "reason": "额度用完"}
        elif to == "paused" and frm not in ("paused", "blocked"):
            ev = {"kind": "人为中断", "step": frm, "reason": "暂停"}
        elif to == "cancelled" and frm not in ("paused", "blocked"):
            ev = {"kind": "人为中断", "step": frm, "reason": "取消"}
        elif to == "new" and frm == "pending_acceptance":
            ev = {"kind": "失败返工", "step": frm, "reason": "验收发现问题，退回重新分析"}
        elif to == "new" and frm in ACTIVE - {"new"}:
            ev = {"kind": "人为中断", "step": frm, "reason": "工程设置或任务信息变更，从头开始"}
        elif to == "develop" and frm in ("code_review", "build_check", "unit_verify", "merging"):
            reason = {"code_review": "代码评审未通过", "build_check": "编译失败", "unit_verify": "单元验证未通过", "merging": "rebase 冲突或 rebase 后编译失败"}[frm]
            ev = {"kind": "失败返工", "step": frm, "reason": reason}
        elif to == "blocked" and frm != "blocked":
            ev = {"kind": "阻塞", "step": frm, "reason": _block_reason(req, frm, when, note)}
        if ev:
            step = ev["step"] if ev["step"] in STEP_ROWS else "flow"
            out.append({**ev, "step": step, "step_label": STEP_LABEL.get(step, step), "time": when, "handlings": []})
            continue
        handling = actor == "human" and not (frm == "pending_approval" and to in ("doc_update", "design_a", "rejected", "unrelated")) \
            and not (frm == "pending_acceptance" and to == "done") and not _is_repush(h)
        if handling and out:
            out[-1]["handlings"].append({"time": when, "action": _handling_name(frm, to, note), "note": note})
    out += _push_failures(req, hist)
    return sorted(out, key=lambda e: e["time"])


def _is_repush(h: dict[str, Any]) -> bool:
    return h.get("from") == h.get("to") and h.get("to") in ("done", "pending_acceptance") \
        and h.get("note", "").startswith("重新推送")


def _push_failures(req: dict[str, Any], hist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One 推送失败 per merge that left the item 未推送 (a reopened item merges again), with its re-pushes."""
    merges = [i for i, h in enumerate(hist) if h.get("from") == "merging" and h.get("to") in ("pending_acceptance", "done")]
    push = ((req.get("outputs") or {}).get("merging") or {}).get("push_problems")
    out = []
    for n, i in enumerate(merges):
        last = n == len(merges) - 1
        if "未推送到远程" not in hist[i].get("note", "") and not (last and push):
            continue
        until = merges[n + 1] if not last else len(hist)
        out.append({"kind": "推送失败", "step": "merging", "step_label": STEP_LABEL["merging"],
                    "reason": "；".join(push)[:200] if last and push else "推送到远程失败",
                    "time": hist[i].get("time", ""),
                    "handlings": [{"time": h["time"], "action": "重新推送", "note": h.get("note", "")}
                                  for h in hist[i + 1:until] if _is_repush(h)]})
    return out


def _handling_name(frm: str | None, to: str | None, note: str) -> str:
    if frm == to and frm != "done":                     # a note on the item (blocked -> blocked …)
        return "修改信息" if "修改" in note else "处理"
    if frm == "paused" and to == "new":
        return "继续"
    if frm == "blocked" and to == "rejected":
        return "放弃"
    if to == "cancelled":
        return "取消"
    if frm == "blocked":
        return "恢复"
    if frm == "done" and to == "done":
        return "重新推送"
    if to == "paused":
        return "暂停"
    return "处理"


def task_summary(req: dict[str, Any]) -> dict[str, Any] | None:
    """Durations and interruptions of one finished item (None while it is still in progress)."""
    end, created = end_time(req), _t(req.get("created_at"))
    if not end or not created:
        return None
    steps: dict[str, dict[str, Any]] = {s: {"segments": [], "seconds": 0.0, "known": False, "missing": False} for s in STEP_ROWS}
    for run in req.get("runs") or []:
        s = run.get("step")
        if s not in RUN_STEPS:
            continue
        secs, source = _run_seconds(run)
        steps[s]["segments"].append({"start": run.get("started_at", ""), "end": run.get("ended_at", ""),
                                     "seconds": secs, "outcome": run.get("outcome", ""), "source": source})
        if secs is None:
            steps[s]["missing"] = True
        else:
            steps[s]["seconds"] += secs
            steps[s]["known"] = True
    waits = {"new": 0.0, "paused": 0.0, "blocked": 0.0, "pending_approval": 0.0, "pending_acceptance": 0.0}
    for st, a, b in status_intervals(req):
        if st in waits:
            waits[st] += (b - a).total_seconds()
    for row in WAIT_ROWS:
        segments = [(a, b) for st, a, b in status_intervals(req) if st == row]
        steps[row].update(
            seconds=waits[row], known=bool(segments),
            segments=[{"start": a.isoformat(), "end": b.isoformat(), "seconds": (b - a).total_seconds(), "outcome": "",
                       "source": "状态历史"} for a, b in segments])
    outputs = req.get("outputs") or {}
    skipped = {s for s in ("doc_update", "unit_verify") if (outputs.get(s) or {}).get("skipped")}
    ints = interruptions(req)
    return {"id": req["id"], "title": req.get("title", ""), "project": req.get("project", ""), "kind": kind_of(req),
            "status": req["status"], "push_pending": bool(req.get("push_pending")),
            "created": created, "end": end, "total_s": (end - created).total_seconds(),
            "auto_s": sum(v["seconds"] for k, v in steps.items() if k not in WAIT_ROWS and v["known"]),
            "review_s": waits["pending_approval"], "waits": waits, "steps": steps, "skipped": skipped,
            "interruptions": ints}


def p90(values: list[float]) -> float:
    v = sorted(values)
    return v[max(0, math.ceil(0.9 * len(v)) - 1)] if v else 0.0


@dataclass(frozen=True)
class Board:
    """What the statistics of one board have of their own."""
    url: str                                    # the statistics page
    item_url: str                               # a task's page, its id appended
    steps: tuple[str, ...]
    waits: tuple[str, ...]                      # steps that wait for a person: no part in the scale of the bars
    labels: dict[str, str]
    summary: Callable[[dict[str, Any]], dict[str, Any] | None]
    status_label: Callable[[str], str]
    end_states: dict[str, str]                  # the choices of 结束状态
    ended_text: str
    started: str                                # the word for a task's first moment
    wait_title: str                             # the person's waits as one number of a task ...
    wait_steps: tuple[str, ...]                 # ... and the steps in it
    idle: tuple[tuple[str, str], ...]           # 其他等待时间: state -> its name
    rules: tuple[str, ...]
    kinds: dict[str, str] | None = None         # the choices of 任务类型 (None: one kind only)
    optional: tuple[str, ...] = ()              # steps of older tasks: no row without one of them
    days: int = 30                              # the period shown at first


DEV = Board(url="/stats", item_url="/req/", steps=STEP_ROWS, waits=WAIT_ROWS, labels=STEP_LABEL, summary=task_summary,
            status_label=label, ended_text="完成、拒绝与取消", started="录入",
            end_states={"done": "已完成", "rejected": "已拒绝", "cancelled": "已取消", "unrelated": "与软件无关"},
            wait_title="人工审核等待", wait_steps=("pending_approval",),
            idle=(("new", "排队"), ("paused", "暂停"), ("blocked", "阻塞")), rules=RULES,
            kinds={"": "需求与问题", "requirement": "需求", "bug": "问题"})


def needs_person(event: dict[str, Any]) -> bool:
    """An interruption a person had to deal with; most rework goes on by itself."""
    return bool(event.get("human", event["kind"] != "失败返工"))


def overall(reqs: Iterable[dict[str, Any]], start: date | None = None, end: date | None = None,
            project: str = "", kind: str = "", end_status: str = "", board: Board = DEV) -> dict[str, Any]:
    """综合统计 over the items that ended in [start, end] (local dates, both included)."""
    tasks = []
    for r in reqs:
        s = board.summary(r)
        if not s:
            continue
        d = s["end"].date()
        if (start and d < start) or (end and d > end) or (project and s["project"] != project) \
                or (kind and s["kind"] != kind) or (end_status and s["status"] != end_status):
            continue
        tasks.append(s)
    totals = [t["total_s"] for t in tasks]
    step_rows, int_rows = [], []
    rows = [k for k in board.steps if k not in board.optional or any(t["steps"][k]["segments"] for t in tasks)]
    for key in rows:
        vals = [t["steps"][key]["seconds"] for t in tasks if t["steps"][key]["known"] and key not in t["skipped"]]
        step_rows.append({"key": key, "label": board.labels[key], "n": len(vals),
                          "avg_s": sum(vals) / len(vals) if vals else None, "p90_s": p90(vals) if vals else None})
    all_ints = [(t, e) for t in tasks for e in t["interruptions"]]
    keys = rows + (["flow"] if any(e["step"] == "flow" for _, e in all_ints) else [])
    for key in keys:
        by = {k: sum(1 for _, e in all_ints if e["step"] == key and e["kind"] == k) for k in KINDS}
        int_rows.append({"key": key, "label": board.labels[key], "by_kind": by, "total": sum(by.values())})
    n_int = len(all_ints)
    missing = sorted({t["id"] for t in tasks for k, v in t["steps"].items() if v["missing"]})
    unknown = sum(1 for _, e in all_ints if e["reason"] == "原因未知")
    return {"tasks": tasks, "count": len(tasks),
            "avg_total_s": sum(totals) / len(totals) if totals else None,
            "median_total_s": statistics.median(totals) if totals else None,
            "interrupts": n_int, "human_interrupts": sum(1 for _, e in all_ints if needs_person(e)),
            "interrupted_tasks": sum(1 for t in tasks if t["interruptions"]),
            "steps": step_rows, "interrupt_steps": int_rows,
            "coverage": {"missing_time_tasks": missing, "unknown_reason": unknown,
                         "first_end": min((t["end"] for t in tasks), default=None),
                         "last_end": max((t["end"] for t in tasks), default=None)}}


def drill(result: dict[str, Any], step: str) -> list[dict[str, Any]]:
    """The interruptions behind one bar of the interruption chart, with their tasks."""
    return [{"id": t["id"], "title": t["title"], "project": t["project"], **e}
            for t in result["tasks"] for e in t["interruptions"] if e["step"] == step]


def minutes(seconds: float | None) -> str:
    return "—" if seconds is None else str(round(seconds / 60))


def duration_text(seconds: float | None) -> str:
    """'1 小时 18 分' / '50 分钟' / '—'."""
    if seconds is None:
        return "—"
    m = round(seconds / 60)
    return f"{m // 60} 小时 {m % 60:02d} 分" if m >= 60 else f"{m} 分钟"
