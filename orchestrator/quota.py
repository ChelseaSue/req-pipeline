"""The account's limit is reached in the middle of a task (user request 2026-12-30): the task is paused with the time the
limit is over, goes on by itself then, from where it stopped, and never moves to the next stage with half a step done.

What a paused step needs to go on is in runs/<编号>/resume.json, written while the step runs:
  calls   its agent runs by name: finished ones with their result (not run again), the one that was cut off with its
          session (continued in it: `claude --resume`, `codex exec resume`)
  state   what the step looked at before it changed anything (the text before a revision, the files changed before)
begin() keeps it only for a step that goes on after such a pause; every other start of a step begins empty.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from orchestrator.agents import PARTLY_DONE, QUOTA, QUOTA_TEXT, AgentResult, when_text
from orchestrator.store import now_iso

FILE = "resume.json"
RETRY = timedelta(minutes=30)                # the CLI did not say when the limit is over: tried again this often
MARGIN = timedelta(minutes=1)                # not in the very second the limit ends


# ------------------------------------------------------------------ what a step did before it was paused
def _path(runs: Path, tid: str) -> Path:
    return Path(runs) / tid / FILE


def _read(runs: Path, tid: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(runs, tid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(runs: Path, tid: str, data: dict[str, Any]) -> None:
    p = _path(runs, tid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def begin(runs: Path, tid: str, step: str) -> bool:
    """Before a step runs. True when it goes on after a pause: its memory is kept for this one run."""
    data = _read(runs, tid)
    if data.get("paused") and data.get("step") == step:
        _write(runs, tid, {**data, "paused": False, "going_on": True})
        return True
    forget(runs, tid)
    return False


def going_on(runs: Path, tid: str) -> bool:
    return bool(_read(runs, tid).get("going_on"))


def forget(runs: Path, tid: str) -> None:
    _path(runs, tid).unlink(missing_ok=True)


def state(runs: Path, tid: str, key: str, value: Any) -> Any:
    """`value` as it was when the step first got here: kept, and given back when the step goes on after a pause."""
    data = _read(runs, tid)
    kept = data.setdefault("state", {})
    if key not in kept:
        kept[key] = value
        _write(runs, tid, data)
    return kept[key]


def call(runs: Path, tid: str, key: str, runner: Callable, agent: str, spec: Any, prompt: str, *, once: bool = True,
         again: bool = False, **kw: Any) -> AgentResult:
    """runner(agent, spec, prompt, **kw), remembered as `key`. After a pause: a finished call gives its result again
    (`once`; a check's correction rounds are not such calls), the one that was cut off is continued, or asked anew
    (`again`: it changes nothing and its session cannot be gone on with, like /code-review's)."""
    before = (_read(runs, tid).get("calls") or {}).get(key) or {}
    if once and before.get("ok"):
        return AgentResult(ok=True, data=before.get("data"), session_id=before.get("session"), model=before.get("model"),
                           effort=before.get("effort"), cli=before.get("cli") or spec.cli, agent=agent, replayed=True)
    if again:
        pass
    elif before and before.get("session") and before.get("cli") == spec.cli:
        kw["resume"] = before["session"]
    elif before:
        prompt = f"{PARTLY_DONE}\n\n{prompt}"
    res = runner(agent, spec, prompt, **kw)
    res.cli, res.agent = spec.cli, agent
    data = _read(runs, tid)
    calls = data.setdefault("calls", {})
    calls.pop(key, None)
    if res.ok and once:
        calls[key] = {"ok": True, "data": res.data, "session": res.session_id, "model": res.model, "effort": res.effort,
                      "cli": spec.cli}
    elif res.error_kind == QUOTA:
        same = before.get("session") if before.get("cli") == spec.cli else None
        calls[key] = {"ok": False, "session": res.session_id or same, "cli": spec.cli}
    _write(runs, tid, data)
    return res


# ------------------------------------------------------------------ the pause
def paused_until(res: AgentResult, step: str, now: datetime | None = None) -> dict[str, str]:
    """task["pause"]: {"cli", "step", "at" (the limit is over, "" when not said), "resume_at"}."""
    now = (now or datetime.now()).astimezone()
    at = datetime.fromtimestamp(res.reset_at).astimezone() if res.reset_at else None
    if at and at <= now:                     # just over by this clock, but the account still refuses
        at, go = None, now + timedelta(minutes=5)
    else:
        go = at + MARGIN if at else now + RETRY
    return {"cli": res.cli, "step": step, "at": at.isoformat(timespec="seconds") if at else "",
            "resume_at": go.isoformat(timespec="seconds"), "error": " ".join((res.error or "").split())[:300]}


def remember(runs: Path, tid: str, step: str) -> None:
    """The step stops here and will go on: keep what it did."""
    _write(runs, tid, {**_read(runs, tid), "step": step, "paused": True, "going_on": False})


def when(pause: dict[str, Any], now: datetime | None = None) -> str:
    """18:40 恢复 / 没有给出恢复时间，18:40 再试."""
    at, go = _time(pause.get("at")), _time(pause.get("resume_at"))
    if at:
        return f"{when_text(at, now)} 恢复"
    return f"没有给出恢复时间，{when_text(go, now)} 再试" if go else "等待恢复"


def note(pause: dict[str, Any], label: str) -> str:
    """For the history and 执行动态."""
    return f"{QUOTA_TEXT}，{when(pause)}，任务暂停在「{label}」，到时从停下的地方自动继续"


def _time(iso: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(iso).astimezone() if iso else None
    except (TypeError, ValueError):
        return None


def waits(task: dict[str, Any]) -> datetime | None:
    """When a paused task goes on by itself; None when it does not (paused by a person, its information was changed)."""
    if task.get("status") != "paused" or not task.get("pause") or task.get("info_changed"):
        return None
    return _time(task["pause"].get("resume_at"))


def next_resume_s(tasks: list[dict[str, Any]], now: datetime | None = None) -> float | None:
    now = (now or datetime.now()).astimezone()
    dues = [d for d in map(waits, tasks) if d]
    return max(0.0, (min(dues) - now).total_seconds()) if dues else None


def limits(tasks: list[dict[str, Any]], now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """{cli: pause} of the accounts whose limit is reached now, from the tasks paused for it."""
    now = (now or datetime.now()).astimezone()
    out: dict[str, dict[str, Any]] = {}
    for t in tasks:
        p = t.get("pause") if t.get("status") == "paused" else None
        go = _time((p or {}).get("resume_at"))
        if go and go > now and (p["cli"] not in out or go > _time(out[p["cli"]]["resume_at"])):
            out[p["cli"]] = p
    return out


def _next_agent(task: dict[str, Any], cfg: dict[str, Any]) -> str | None:
    """The agent a queued task needs first, None when a script does its next step."""
    from orchestrator import design, models, verify
    to, kind = task.get("resume_to"), task["id"].split("-")[0]
    if kind == "DS":
        return models.agent_for(cfg, f"design.{to or design.first_step(task['kind'])}")
    if kind == "IN":
        return models.agent_for(cfg, f"integrate.{to or 'merging'}")
    if kind in ("UT", "IT"):
        return models.agent_for(cfg, f"verify.{to or verify.GEN[task['kind']]}")
    return models.agent_for(cfg, f"dev.{to or 'design_a'}")


def held_by(task: dict[str, Any], cfg: dict[str, Any], reached: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The limit a queued task waits for: starting it would only stop it in its first step. A task a person tells to go
    on, or whose time has come, is not held (it finds out)."""
    if not reached or task.get("go_on"):
        return None
    a = (cfg.get("agents") or {}).get(_next_agent(task, cfg) or "")
    return reached.get(a.get("cli", "claude")) if a else None


class Pausable:
    """What the three task boards share (design, verification, integration): stopping at the limit and going on. The
    board has store, runs, cfg, _go(task, to, note) and _say(text)."""
    LABELS: dict[str, str] = {}

    def _ran(self, task: dict[str, Any], res: AgentResult, entry: dict[str, Any]) -> None:
        """One agent run into the task's record; not again for a result kept from before the pause."""
        if not res.replayed:
            task["runs"].append(entry)

    def _out_of_quota(self, task: dict[str, Any], step: str, res: AgentResult) -> bool:
        """The run ended at the account's limit: the task is paused in this step. False for any other result."""
        if res.ok or res.error_kind != QUOTA:
            return False
        task["pause"] = paused_until(res, step)
        remember(self.runs, task["id"], step)
        why = note(task["pause"], self.LABELS.get(step, step))
        if self.on_event:
            self.on_event("工作台", {"type": "workbench", "text": why})
        self.store.transition(task, "paused", "orchestrator", why)
        return True

    def go_on(self, tid: str, why: str = "", actor: str = "human") -> None:
        """Paused -> back into the queue, for the step it stopped in."""
        task = self.store.load(tid)
        if task["status"] != "paused":
            from orchestrator.design import ActionError
            raise ActionError(f"{tid} 不在暂停状态")
        step = task.pop("pause")["step"]
        task["resume_to"], task["go_on"], task["queued_at"] = step, True, now_iso()
        self.store.transition(task, "queued", actor,
                              f"{why or '继续'}：从「{self.LABELS.get(step, step)}」停下的地方接着做")

    def go_on_due(self) -> str | None:
        """A paused task whose time has come goes on (scheduler.Scheduler.tick)."""
        now = datetime.now().astimezone()
        t = next((t for t in self.store.all() if (d := waits(t)) and d <= now), None)
        if t is None:
            return None
        self.go_on(t["id"], "用量恢复时间已到", "orchestrator")
        return f"{t['id']}: paused -> queued（用量恢复时间已到，自动继续）"

    def _starting(self, task: dict[str, Any]) -> bool:
        """The task leaves the queue. True when it goes on after a pause; else what an earlier run left is forgotten."""
        on = bool(task.pop("go_on", None))
        if not on:
            task.pop("pause", None)
            forget(self.runs, task["id"])
        return on


def keep_copy(src: Path, dest: Path) -> None:
    """Copy unless it is there already (the original, saved before the pause)."""
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
