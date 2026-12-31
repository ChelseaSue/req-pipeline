"""What the workbench pages (UI v4) show about a work item, as plain data: status text and colour, the stage bar,
the development branch and where it comes from, the last failure, the agent's recent actions, the timeline.

Pure functions of an item (and its project entry / agent config), so they are tested without a browser.
The web pages call the item a "任务"; the CLI and the notifications keep their own words (report.STATUS_TEXT).
"""
from __future__ import annotations

import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from orchestrator.machine import blocked_step
from orchestrator.report import STATUS_TEXT
from orchestrator.store import SKIP_SHORT, merges, skips

# Labels on the pages: "阻塞" for blocked (the CLI says 需要人工处理), and the review steps by what they review.
WEB_STATUS = {**STATUS_TEXT, "blocked": "阻塞", "doc_update": "文档更新",
              "review_a": "评审方案 B", "review_b": "评审方案 A"}
HISTORY = ("done", "rejected", "cancelled", "unrelated")   # 历史任务; everything else is a 当前任务

# The stage bar: six stages, each a group of workflow states.
STAGES = (
    ("方案与评审", ("design_a", "design_b", "review_a", "review_b")),
    ("人工审核", ("pending_approval",)),
    ("文档与编码", ("doc_update", "develop")),
    ("评审与编译", ("code_review", "build_setup", "build_check")),
    ("单元验证", ("unit_verify",)),
    ("合并", ("merging",)),
    ("验收", ("pending_acceptance",)),
)
STAGE_OF = {s: i for i, (_, states) in enumerate(STAGES) for s in states}

CLI_NAMES = {"claude": "Claude Code", "codex": "Codex"}
TOOL_VERBS = {"Read": "读取", "NotebookRead": "读取", "Glob": "查找", "Grep": "查找", "LS": "查找",
              "Edit": "修改", "MultiEdit": "修改", "Write": "写入", "NotebookEdit": "修改",
              "Bash": "执行", "PowerShell": "执行", "Task": "子任务", "Agent": "子任务", "TodoWrite": "计划",
              "WebFetch": "查询", "WebSearch": "查询", "Skill": "加载技能", "StructuredOutput": "返回结果"}
FAILED_OUTCOMES = ("fail", "conflict", "timeout", "agent_error", "env", "blocked")


def label(state: str | None) -> str:
    return WEB_STATUS.get(state or "", state or "-")


NOT_MERGED = {"merging": "整理与推送"}            # states of an item that is not merged into the development branch


def label_of(req: dict[str, Any], state: str | None) -> str:
    return NOT_MERGED.get(state or "") if not merges(req) and state in NOT_MERGED else label(state)


def is_history(req: dict[str, Any]) -> bool:
    return req["status"] in HISTORY


def tone(req: dict[str, Any]) -> str:
    """Colour of the status chip: blue running, amber review / not pushed, purple paused, red blocked,
    green done, grey queued or other end states (v4 样式规范)."""
    s = req["status"]
    if s == "done":
        return "amber" if req.get("push_pending") else "green"
    return {"pending_approval": "amber", "pending_acceptance": "amber", "paused": "purple", "blocked": "red",
            "new": "grey", "rejected": "grey", "cancelled": "grey", "unrelated": "grey"}.get(s, "blue")


def where(req: dict[str, Any]) -> str:
    """The workflow state an item is at: its status, or for paused / blocked the state it stopped in,
    for rejected the review, for cancelled the last state it was in before."""
    s = req["status"]
    if s == "new" and req.get("resume_to"):              # approved / resumed while another item ran: where it goes on
        return req["resume_to"]
    if s == "paused":
        return req.get("paused_from") or "new"
    if s == "blocked":
        return blocked_step(req) or "new"
    if s in ("rejected", "unrelated"):
        return "pending_approval"
    if s == "cancelled":
        frm = next((h["from"] for h in reversed(req.get("history") or [])
                    if h.get("to") == "cancelled" and h.get("from")), "new")
        return where({**req, "status": frm}) if frm in ("paused", "blocked") else frm
    return s


def status_text(req: dict[str, Any]) -> str:
    """'编码', '已暂停 · 设计方案 B', '阻塞 · 编译适配' … (the 未推送 mark is a separate chip)."""
    s = req["status"]
    text = label_of(req, s)
    if s in ("paused", "blocked"):
        at = where(req)
        if at and at != "new":
            text += " · " + label_of(req, at)
    elif s == "new" and req.get("resume_to"):
        text += " · 等待继续：" + label_of(req, req["resume_to"])
    return text


def stages(req: dict[str, Any]) -> list[dict[str, Any]]:
    """The six stages with state done / current / todo, the colour of the current one, and short notes
    (rework count, skipped document update, build setup)."""
    at, s = where(req), req["status"]
    hist = req.get("history") or []
    if s == "done":
        cur = len(STAGES)
    elif at in STAGE_OF:
        cur = STAGE_OF[at]
    else:
        cur = -1                                            # queued: nothing started
    rework = sum(1 for h in hist if h.get("to") == "develop" and h.get("from") in ("code_review", "build_check", "unit_verify", "merging"))
    outputs = req.get("outputs") or {}
    skipped_docs = bool((outputs.get("doc_update") or {}).get("skipped"))
    verify = outputs.get("unit_verify") or {}
    skip = skips(req)
    setup = any(h.get("to") == "build_setup" for h in hist)
    out = []
    for i, (name, _) in enumerate(STAGES):
        state = "done" if i < cur else ("current" if i == cur else "todo")
        if s in ("rejected", "unrelated") and i > cur:
            state = "skipped"
        notes = []
        if state == "todo":                                 # not reached yet: only what the settings leave out
            left_out = [k for k in {2: ("swe1", "swe2"), 4: ("swe3", "swe4")}.get(i, ()) if k in skip]
            if left_out:
                notes.append("跳过 " + " / ".join(SKIP_SHORT[k] for k in left_out))
        if state in ("done", "current"):
            if i == 2 and skipped_docs:
                notes.append("文档更新已跳过")
            elif i == 2 and skip & {"swe1", "swe2"}:
                notes.append("跳过 " + " / ".join(f"SWE.{k[-1]}" for k in ("swe1", "swe2") if k in skip))
            if i == 2 and rework:
                notes.append(f"返工 {rework} 次")
            if i == 3 and (outputs.get("code_review") or {}).get("waived"):
                notes.append("评审人工放行")
            if i == 3 and setup:
                notes.append("含编译适配")
            if i == 4 and "swe3" in skip:
                notes.append("已跳过 SWE.3 / SWE.4")
            elif i == 4 and (verify.get("swdd_only") or "swe4" in skip):
                notes.append("只更新 SWDD（跳过 SWE.4）")
            elif i == 4 and verify.get("skipped"):
                notes.append("单元验证已跳过")
        if name == "合并" and not merges(req):           # lesson 62: merged only if chosen at acceptance
            name = "整理推送"
            notes.append("没有合并" if req["status"] == "done" else "验收时决定是否合并")
        out.append({"name": name, "state": state, "notes": notes,
                    "tone": tone(req) if state == "current" else ""})
    return out


def branch_info(req: dict[str, Any], entry: dict[str, Any]) -> dict[str, str]:
    """The development branch line: before approval '将使用 X', after the temporary branch was created
    '本次使用的开发分支 X' (kept after the item ends), with where it comes from."""
    source = "本任务指定" if req.get("dev_branch") else "所属工程"      # no new dev_branch since 2026-12-24
    if req.get("target_branch"):
        return {"label": "本次使用的开发分支", "branch": req["target_branch"], "source": source}
    return {"label": "将使用", "branch": req.get("dev_branch") or entry.get("target_branch") or "（未设置）",
            "source": source}


def merge_info(req: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """The item's temporary branch and what it is merged into, for the top of the task page: {"temp": branch name or "",
    "temp_note": why there is none / what became of it, "merge": bool, "target": development branch, "source"}."""
    b, s, temp = branch_info(req, entry), req["status"], req.get("feature_branch") or ""
    if not temp:
        note = "没有创建" if s in HISTORY else "审核通过后创建"
    elif s in ("cancelled", "rejected") or (s == "done" and merges(req) and req.get("branches_cleaned")):
        note = "已删除"
    elif not merges(req) and s in ("pending_acceptance", "done"):
        note = "已保留" if s == "done" else "已推送，验收时决定是否合并" if not req.get("push_pending") else "还没有推送"
    else:
        note = ""
    decision = "不合并" if s == "done" or s in ("cancelled", "rejected", "unrelated") else "验收时决定"
    return {"temp": temp, "temp_note": note, "merge": merges(req), "decision": decision, "target": b["branch"],
            "source": b["source"]}


def last_failure(req: dict[str, Any]) -> dict[str, Any] | None:
    """The latest failed run: when, which step, exit code, log file name and the tail / defect report."""
    for r in reversed(req.get("runs") or []):
        if r.get("outcome") not in FAILED_OUTCOMES:
            continue
        msg = str(r.get("message") or "")
        code = re.search(r"退出码 (-?\d+)", msg)
        tail = msg.split("末尾：", 1)[1].strip() if "末尾：" in msg else msg.strip()
        logs = r.get("logs") or []
        return {"time": r.get("ended_at", ""), "step": r.get("step", ""), "step_label": label(r.get("step")),
                "outcome": r.get("outcome"), "exit_code": code.group(1) if code else "",
                "log": Path(str(logs[0])).name if logs else "", "detail": tail[-3000:]}
    return None


def agent_names(cfg: dict[str, Any]) -> dict[str, str]:
    """agent1 / agent2 -> the product name shown on the page (Claude Code / Codex)."""
    out = {}
    for key, a in (cfg.get("agents") or {}).items():
        cli = str((a or {}).get("cli") or "")
        out[key] = CLI_NAMES.get(cli, cli or key)
    return out


def parse_activity(lines: list[str], names: dict[str, str], keep: int = 4) -> list[dict[str, str]]:
    """Lines 'HH:MM:SS agent1 Read src/a.c；Edit src/a.c' from the loop log -> rows (time, who, verb, target)."""
    rows = []
    for line in lines:
        m = re.match(r"\s*(\d\d:\d\d:\d\d) (agent\d|工作台) (.*)$", line)
        if not m:
            continue
        t, agent, rest = m.groups()
        if agent == "工作台":                     # the workbench's own scripts (校验与输出)
            rows.append({"time": t, "who": agent, "verb": agent, "target": rest.strip()})
            continue
        who = names.get(agent, agent)
        for part in [p.strip() for p in rest.split("；") if p.strip()]:
            if part.startswith("说明："):
                verb, target = "输出", part[3:]
            elif part.startswith("执行 "):
                verb, target = "执行", part[3:]
            elif part.startswith("改文件 "):
                verb, target = "修改", part[4:]
            elif part.startswith("结束"):
                verb, target = "完成", part[2:].strip("（）()")
            elif part.startswith("失败："):
                verb, target = "失败", part[3:]
            else:
                tool, _, arg = part.partition(" ")
                verb, target = TOOL_VERBS.get(tool, tool), arg
            target = target.strip()
            if verb == "执行" and target.startswith("运行"):     # 运行脚本 x.py / 运行 Python 代码片段 (progress.command_text)
                verb, _, target = target.partition(" ")
            rows.append({"time": t, "who": who, "verb": verb, "target": target})
    return rows[-keep:]


_TURN_RE = re.compile(r"^\d\d:\d\d:\d\d  ([A-Z]+-\d+): (\w+) -> (\w+)")
_ACTION_RE = re.compile(r"^\s+\d\d:\d\d:\d\d (?:agent\d|工作台) ")


@lru_cache(maxsize=64)
def _log_blocks(path: str, mtime: int, size: int) -> list[tuple[str, str, list[str]]]:
    """A loop log as (task, step, action lines). A step's actions are printed before the line that ends it, so they
    belong to the next `DS-003: gen_sad -> export` line; those after the last line to the step it started. "" for a
    task or step the log does not say (a loop that went on with a running step)."""
    out: list[tuple[str, str, list[str]]] = []
    acts: list[str] = []
    now = ("", "")
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _TURN_RE.match(line)
        if m:
            if acts:
                out.append((m.group(1), m.group(2), acts))
                acts = []
            now = (m.group(1), m.group(3))
        elif _ACTION_RE.match(line):
            acts.append(line)
    if acts:
        out.append((*now, acts))
    return out


def task_log(runs: Path, tid: str, names: dict[str, str], since: str = "", running: str = "") -> list[dict[str, str]]:
    """Everything the agents and scripts did for one task, oldest first, from the loop logs (user request 2026-12-29:
    the page showed only the last few actions, each pushing out an older one). A row {"head": step} starts each step.
    `since`: when the task was made; `running`: the step it is in now, for a log that began in the middle of it."""
    try:
        start = datetime.fromisoformat(since).timestamp() if since else 0.0
    except ValueError:
        start = 0.0
    rows: list[dict[str, str]] = []
    last = ""
    for p in sorted(Path(runs).glob("loop-*.log")):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime < start:
            continue
        for task, step, acts in _log_blocks(str(p), st.st_mtime_ns, st.st_size):
            if (task or (tid if running else "")) != tid:
                continue
            step = step or running
            if step != last:
                rows.append({"head": step})
                last = step
            for r in parse_activity(acts, names, keep=0):
                rows.append({**r, "target": short_paths(r["target"])})
    return rows


def short_paths(text: str) -> str:
    """A file's name for its full path (the worktree paths filled the line)."""
    return re.sub(r"\b[A-Za-z]:(?:[\\/][^\s\\/（]+)*[\\/]([^\s\\/（]+)", r"\1", text)


def short_time(iso: str, now: datetime | None = None) -> str:
    """'14:28' today, '12-04 13:54' on other days (v4: 更新时间当天显示时分，跨日显示月日和时分)."""
    if not iso:
        return ""
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return iso[5:16].replace("T", " ")
    now = now or datetime.now(t.tzinfo)
    return t.strftime("%H:%M") if t.date() == now.date() else t.strftime("%m-%d %H:%M")


def timeline(req: dict[str, Any], now: datetime | None = None) -> list[dict[str, str]]:
    """Every status change, newest first."""
    return [{"time": short_time(h.get("time", ""), now), "full_time": h.get("time", "")[:19].replace("T", " "),
             "actor": h.get("actor", ""), "from": label_of(req, h.get("from")), "to": label_of(req, h.get("to")),
             "note": h.get("note", "")} for h in reversed(req.get("history") or [])]
