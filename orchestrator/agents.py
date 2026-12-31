"""Agent call adapter: run one step of Claude Code or Codex non-interactively.

run_agent() starts the CLI, feeds the prompt on stdin, streams every output line to a
jsonl log (and to an optional callback for live progress), enforces a timeout by killing
the whole process tree, extracts the final structured result and validates it against a
JSON Schema. Crashes and invalid results are retried; timeouts are not (they go to
blocked, per the state machine rules).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import jsonschema

EventCallback = Callable[[str, dict[str, Any]], None]

TIMEOUT = "timeout"
PROCESS_ERROR = "process_error"
INVALID_RESULT = "invalid_result"
QUOTA = "quota"                 # usage / rate limit of the account: retrying immediately cannot help
STOPPED = "stopped"             # a human paused / cancelled the item while the agent was working
MODEL = "model"                 # the configured model cannot be used (CLI too old, not on this account): retrying cannot help

# DS-004 (2026-12-29): "You've hit your 5-hour limit · resets 6:40pm" was not recognised and tried again at once
_QUOTA_RE = re.compile(r"usage.?limit|rate.?limit|quota|exceeded your|too many requests|hit your .{0,30}limit", re.I)
# BUG-002: codex-cli 0.172.0 had no metadata for gpt-6.3-astra -> "The 'gpt-6.3-astra' model is not supported when using
# Codex with a ChatGPT account" (0.177.4 runs it)
_MODEL_RE = re.compile(r"model is not supported|model metadata for|model .{0,40}(does not exist|not found)|unknown model|"
                       r"invalid model", re.I)


@dataclass
class AgentSpec:
    """How to start one agent. `command` overrides executable discovery (used by tests)."""
    cli: str                                   # "claude" or "codex"
    model: str | None = None
    effort: str | None = None                  # low / medium / high / xhigh (claude also max)
    command: list[str] | None = None
    env: dict[str, str] | None = None          # extra environment, e.g. HTTPS_PROXY (codex websockets ignore the system proxy)


@dataclass
class StepPolicy:
    """What the agent may do in this step."""
    allowed_tools: list[str] = field(default_factory=list)   # claude --allowedTools
    disallowed_tools: list[str] = field(default_factory=list)
    codex_sandbox: str = "read-only"                          # read-only | workspace-write
    add_dirs: list[str] = field(default_factory=list)          # claude --add-dir: readable outside the workdir
    images: list[str] = field(default_factory=list)            # codex -i: shown with the prompt; relative to the workdir


@dataclass
class AgentResult:
    ok: bool
    data: dict[str, Any] | None = None
    error_kind: str | None = None              # timeout | process_error | invalid_result | quota
    error: str | None = None
    attempts: int = 0
    duration_s: float = 0.0
    session_id: str | None = None
    agent: str = ""                         # agent1 / agent2, set by quota.call
    model: str | None = None                   # the model that ran (Claude reports it: an alias resolved), else the one asked for
    effort: str | None = None
    usage: dict[str, Any] | None = None
    cost_usd: float | None = None
    logs: list[str] = field(default_factory=list)
    reset_at: float | None = None              # quota: when the limit is over (epoch seconds), as the CLI reported it
    cli: str = ""                              # which CLI it was (quota.call): whose account the limit belongs to
    replayed: bool = False                     # quota.call: the result kept from before the task was paused, not a new run


# ---------------------------------------------------------------- executable discovery

def _npm_global_dir(name: str) -> Path | None:
    found = shutil.which(name)
    return Path(found).parent if found else None


def resolve_command(spec: AgentSpec) -> list[str]:
    """Return the real executable, bypassing npm's .cmd/.ps1 shims (avoids cmd.exe quoting)."""
    if spec.command:
        return list(spec.command)
    npm_dir = _npm_global_dir(spec.cli)
    if spec.cli == "claude":
        if npm_dir:
            exe = npm_dir / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            if exe.exists():
                return [str(exe)]
        found = shutil.which("claude")
        if found:
            return [found]
    elif spec.cli == "codex":
        node = shutil.which("node")
        if npm_dir and node:
            js = npm_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            if js.exists():
                return [node, str(js)]
        found = shutil.which("codex")
        if found:
            return [found]
    raise FileNotFoundError(f"cannot find executable for agent cli '{spec.cli}'")


# ---------------------------------------------------------------- command lines

def _claude_args(spec: AgentSpec, policy: StepPolicy, schema_path: Path, rules_path: Path | None,
                 resume: str | None = None) -> list[str]:
    args = ["-p", "--output-format", "stream-json", "--verbose",
            "--json-schema", schema_path.read_text(encoding="utf-8")]
    if spec.model:
        args += ["--model", spec.model]
    if spec.effort:                            # user setting 2026-12-27; left out: the machine's Claude Code setting
        args += ["--effort", spec.effort]
    if rules_path:
        args += ["--append-system-prompt-file", str(rules_path)]
    if policy.allowed_tools:
        args += ["--allowedTools", ",".join(policy.allowed_tools)]
    if policy.disallowed_tools:
        args += ["--disallowedTools", ",".join(policy.disallowed_tools)]
    for d in policy.add_dirs:
        args += ["--add-dir", d]
    if resume:
        args += ["--resume", resume]
    return args


def _codex_args(spec: AgentSpec, policy: StepPolicy, workdir: Path, schema_path: Path, out_path: Path,
                resume: str | None = None) -> list[str]:
    args = ["exec", "--json", "--skip-git-repo-check",
            "-C", str(workdir), "-s", policy.codex_sandbox,
            "--output-schema", str(schema_path), "-o", str(out_path)]
    if spec.model:
        args += ["-m", spec.model]
    if spec.effort:                            # explicit, so it does not depend on each machine's ~/.codex/config.toml
        args += ["-c", f'model_reasoning_effort="{spec.effort}"']
    if policy.codex_sandbox == "workspace-write":
        # folders it may write besides the workdir (swit's workspace <工程>/aspice/swe.5 for the integration test);
        # until 2026-12-23 only claude got them (lesson 109). A read-only sandbox reads everywhere anyway.
        for d in policy.add_dirs:
            args += ["--add-dir", d]
    for image in policy.images:                # one option each, joined with "=": a bare -i also takes the arguments after it
        if "," not in image:                   # codex splits the value at commas; such a file is only named in the prompt
            args.append(f"--image={image}")
    if resume:                                 # after the options: `exec resume` itself takes no -C / -s / --add-dir
        args += ["resume", resume]
    return args + ["-"]                        # "-": read the prompt from stdin


# ---------------------------------------------------------------- process handling

def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    kill_pid_tree(proc.pid)


def kill_pid_tree(pid: int) -> None:
    """End a process and everything it started (also from another process, e.g. the web page)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _extract_json(text: str) -> Any:
    """Parse JSON from a model's final text: plain JSON, a ```json fence, or the last {...} block."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    fence = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        return json.loads(fence[-1])
    start = text.rfind("{")
    while start != -1:
        try:
            return json.loads(text[start:])
        except json.JSONDecodeError:
            start = text.rfind("{", 0, start)
    raise ValueError("no JSON object found in final message")


def _structured(evt: dict[str, Any]) -> list[Any]:
    """What a message of Claude Code's stream hands in as the structured result (the StructuredOutput tool)."""
    content = (evt.get("message") or {}).get("content")
    return [c.get("input") for c in (content if isinstance(content, list) else [])
            if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "StructuredOutput"]


def _run_once(agent: str, spec: AgentSpec, policy: StepPolicy, prompt: str, rules: str | None,
              workdir: Path, timeout_s: float, schema: dict[str, Any], log_base: Path,
              on_event: EventCallback | None, stop_requested: Callable[[], bool] | None = None,
              resume: str | None = None) -> AgentResult:
    log_base.parent.mkdir(parents=True, exist_ok=True)

    def path(ext: str) -> Path:            # appends, so "step.try2" + ".jsonl" stays "step.try2.jsonl"
        return log_base.with_name(log_base.name + ext)

    jsonl_path = path(".jsonl")
    stderr_path = path(".stderr.log")
    schema_path = path(".schema.json")
    schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    out_path = path(".result.json")
    out_path.unlink(missing_ok=True)

    cmd = resolve_command(spec)
    if spec.cli == "claude":
        rules_path = None
        if rules:
            rules_path = path(".rules.md")
            rules_path.write_text(rules, encoding="utf-8")
        cmd += _claude_args(spec, policy, schema_path, rules_path, resume)
        stdin_text = prompt
    else:
        cmd += _codex_args(spec, policy, workdir, schema_path, out_path, resume)
        stdin_text = f"## 规则\n{rules}\n\n## 任务\n{prompt}" if rules and not resume else prompt

    from orchestrator.cscope_tool import tool_env            # TMPDIR + PATH for the Windows cscope (swdd-generator)
    popen_kw: dict[str, Any] = {"env": tool_env({**os.environ, **(spec.env or {})})}
    if os.name == "nt":
        popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kw["start_new_session"] = True

    state: dict[str, Any] = {"final": None, "session_id": None, "usage": None, "failed": None, "model": spec.model,
                             "reset_at": None, "structured": []}
    started = time.monotonic()
    with open(jsonl_path, "w", encoding="utf-8") as jsonl, open(stderr_path, "w", encoding="utf-8") as errf:
        proc = subprocess.Popen(cmd, cwd=str(workdir), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=errf, encoding="utf-8", errors="replace", **popen_kw)
        pid_path = path(".pid")            # lets the web page end this agent when a human pauses / cancels
        pid_path.write_text(str(proc.pid), encoding="utf-8")

        def reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                jsonl.write(line)
                jsonl.flush()
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(evt, dict):
                    continue
                t = evt.get("type")
                if spec.cli == "claude":
                    if t == "system" and evt.get("subtype") == "init":
                        state["session_id"] = evt.get("session_id")
                        state["model"] = evt.get("model") or state["model"]
                    elif t == "rate_limit_event":          # sent with every answer; only a refused one tells when to go on
                        info = evt.get("rate_limit_info") or {}
                        if info.get("status") == "rejected" and isinstance(info.get("resetsAt"), (int, float)):
                            state["reset_at"] = float(info["resetsAt"])
                    elif t == "assistant":
                        state["structured"] += _structured(evt)
                    elif t == "result":
                        state["final"] = evt
                else:
                    if t == "thread.started":
                        state["session_id"] = evt.get("thread_id")
                    elif t == "turn.completed":
                        state["usage"] = evt.get("usage")
                    elif t == "turn.failed":
                        state["failed"] = (evt.get("error") or {}).get("message") or "turn.failed"
                if on_event:
                    try:
                        on_event(agent, evt)
                    except Exception:      # a broken progress listener must not break the run
                        pass

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        try:
            assert proc.stdin is not None
            proc.stdin.write(stdin_text)
            proc.stdin.close()             # codex waits for EOF on stdin
        except (BrokenPipeError, OSError):
            pass
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            proc.wait()
        finally:
            pid_path.unlink(missing_ok=True)
        th.join(timeout=10)

    res = AgentResult(ok=False, attempts=1, duration_s=round(time.monotonic() - started, 1),
                      session_id=state["session_id"], model=state["model"], effort=spec.effort,
                      logs=[str(jsonl_path), str(stderr_path)])
    if timed_out:
        res.error_kind, res.error = TIMEOUT, f"no result within {timeout_s}s; process tree killed"
        return res
    # Pause / cancel end the agent from the web page (control.kill_running); no polling is needed here: the exit
    # wakes us up, and the request file tells a deliberate stop from a crash (which would be retried).
    if stop_requested is not None and stop_requested():
        res.error_kind, res.error = STOPPED, "stopped by a human (pause / cancel)"
        return res

    # ---- extract the final result
    try:
        if spec.cli == "claude":
            final = state["final"]
            if final is None:
                raise RuntimeError(f"exit code {proc.returncode}, no result event (see {stderr_path.name})")
            res.session_id = final.get("session_id") or res.session_id
            res.usage, res.cost_usd = final.get("usage"), final.get("total_cost_usd")
            if final.get("is_error") or final.get("subtype") != "success":
                what = " ".join(str(x) for x in (final.get("api_error"), final.get("api_error_type")) if x)
                raise RuntimeError(f"claude reported {what or final.get('subtype')}: {str(final.get('result'))[:300]}")
            data = final.get("structured_output")
            if data is None:           # a command that runs in a session of its own (/code-review) hands it in there
                ok = jsonschema.Draft202012Validator(schema).is_valid
                data = next((d for d in reversed(state["structured"]) if ok(d)), None)
            if data is None:
                data = _extract_json(final.get("result") or "")
        else:
            res.usage = state["usage"]
            if state["failed"]:
                raise RuntimeError(f"codex turn failed: {state['failed'][:300]}")
            if proc.returncode != 0:
                raise RuntimeError(f"codex exit code {proc.returncode} (see {stderr_path.name})")
            if not out_path.exists():
                raise RuntimeError("codex wrote no final message file")
            data = _extract_json(out_path.read_text(encoding="utf-8"))
    except (RuntimeError, OSError) as e:
        res.error_kind = QUOTA if _QUOTA_RE.search(str(e)) else MODEL if _MODEL_RE.search(str(e)) else PROCESS_ERROR
        res.error = str(e)
        if res.error_kind == QUOTA:
            told = reset_time(res.error)
            res.reset_at = state["reset_at"] or (told.timestamp() if told else None)
        return res
    except ValueError as e:                # JSON decode failure
        res.error_kind, res.error = INVALID_RESULT, str(e)
        return res

    # ---- validate against the step schema
    try:
        jsonschema.Draft202012Validator(schema).validate(data)
    except jsonschema.ValidationError as e:
        res.error_kind = INVALID_RESULT
        res.error = f"schema violation at {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        res.data = data if isinstance(data, dict) else None
        return res

    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    res.ok, res.data = True, data
    return res


def run_agent(agent: str, spec: AgentSpec, prompt: str, *, workdir: Path, timeout_s: float,
              schema: dict[str, Any], log_base: Path, policy: StepPolicy | None = None,
              rules: str | None = None, retries: int = 1,
              on_event: EventCallback | None = None, stop_requested: Callable[[], bool] | None = None,
              resume: str | None = None) -> AgentResult:
    """Run one agent step.

    resume: the session that was cut off by the account's limit (quota.call): it goes on where it stopped; when the CLI
    no longer has it, the step is asked again in full, told that part of it is done.

    log_base: e.g. runs/REQ-001/design_a  ->  design_a.jsonl, design_a.stderr.log, design_a.result.json
              (retries go to design_a.try2.*).
    Retries `retries` times on process_error / invalid_result; never on timeout or quota (account limit).
    """
    policy = policy or StepPolicy()
    log_base = Path(log_base).resolve()    # the agent runs in workdir, so every path we pass must be absolute
    logs: list[str] = []
    total = 0.0
    res = AgentResult(ok=False)
    if resume:
        res = _run_once(agent, spec, policy, CONTINUE, rules, Path(workdir), timeout_s, schema,
                        log_base.with_name(f"{log_base.name}.resume"), on_event, stop_requested, resume)
        res.session_id = res.session_id or resume
        if res.ok or res.error_kind in (TIMEOUT, QUOTA, STOPPED, MODEL):
            if not res.ok and on_event:
                on_event(agent, {"type": "attempt_failed", "text": short_fail(res)})
            return res
        if on_event:
            on_event(agent, {"type": "attempt_failed", "text": "没能接上中断前的会话，按原要求在已写内容的基础上继续"})
        logs, total, prompt = list(res.logs), res.duration_s, f"{PARTLY_DONE}\n\n{prompt}"
    for attempt in range(1, retries + 2):
        base = log_base if attempt == 1 else log_base.with_name(f"{log_base.name}.try{attempt}")
        res = _run_once(agent, spec, policy, prompt, rules, Path(workdir), timeout_s, schema, base, on_event,
                        stop_requested)
        logs += res.logs
        total += res.duration_s
        res.attempts, res.logs, res.duration_s = attempt, logs, round(total, 1)
        last = attempt > retries or res.error_kind in (TIMEOUT, QUOTA, STOPPED, MODEL)
        if not res.ok and on_event:            # the reason belongs in 执行动态 too, whichever board runs the agent
            on_event(agent, {"type": "attempt_failed", "text": short_fail(res) + ("" if last else "，马上再试一次")})
        if res.ok or last:
            break
    return res


# the rest of a step cut off by the account's limit (user request 2026-12-30: go on where it stopped)
CONTINUE = ("上次因为账号的用量用完，这项工作在中途被打断，现在接着做。先看已经做到哪里（已写的文件、已完成的部分），从停下的地方继续："
            "不要从头重做，也不要跳过还没做完的部分。原来的要求全部不变。"
            "全部做完后，按原来要求的 JSON 格式返回结果，内容说的是整项工作，不只是这次续做的部分。")
PARTLY_DONE = ("（这项工作上次因为账号的用量用完在中途被打断，工作目录里可能有已经写了一部分的文件。先看已经写到哪里，在它们的基础上继续，"
               "不要从头重做，也不要把没写完的当成已完成。）")

QUOTA_TEXT = "agent 账号的用量已到上限"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def reset_time(error: str, now: datetime | None = None) -> datetime | None:
    """When the limit is over, from the CLI's words: "resets 6:40pm (Asia/Taipei)", "resets Jan 3, 12am", "try again in 3
    hours 20 minutes", "try again at 6:40 PM". None when it does not say."""
    now = (now or datetime.now()).astimezone()
    m = re.search(r"(?:resets?|try again)\s+in\s+((?:\d+\s*[a-z]+[\s,]*)+)", error, re.I)
    if m:
        unit = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
        left = {unit[u.lower()]: int(n) for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1), re.I)}
        return now + timedelta(**left) if left else None
    m = re.search(r"(?:resets?(?:\s+at)?|try again at)\s+(?!in\b)([^\n\"(（）。]{1,40})(?:\(([\w/+-]+)\))?", error, re.I)
    c = m and (re.search(r"\b(\d{1,2})(?::(\d\d))?\s*([ap])m\b", m.group(1), re.I)
               or re.search(r"\b(\d{1,2}):(\d\d)()\b", m.group(1)))
    if not c:
        return None
    if m.group(2):
        try:
            from zoneinfo import ZoneInfo
            now = now.astimezone(ZoneInfo(m.group(2)))
        except Exception:                      # noqa: BLE001 - an unknown zone, no tzdata: this computer's
            pass
    hour = int(c.group(1)) % 12 + (12 if c.group(3).lower() == "p" else 0) if c.group(3) else int(c.group(1))
    day = re.search(rf"\b({'|'.join(_MONTHS)})[a-z]*\.?\s+(\d{{1,2}})", m.group(1), re.I)
    try:
        at = now.replace(hour=hour, minute=int(c.group(2) or 0), second=0, microsecond=0)
        if day:
            at = at.replace(month=_MONTHS.index(day.group(1).lower()) + 1, day=int(day.group(2)))
            if at < now - timedelta(days=180):
                at = at.replace(year=at.year + 1)
        elif at < now - timedelta(minutes=10):
            at += timedelta(days=1)
    except ValueError:
        return None
    return at.astimezone()


def when_text(at: datetime, now: datetime | None = None) -> str:
    """18:40 today, 明天 09:10, 01-03 00:00 on other days."""
    now = (now or datetime.now()).astimezone()
    days = (at.astimezone().date() - now.date()).days
    return at.astimezone().strftime("%H:%M" if days == 0 else "明天 %H:%M" if days == 1 else "%m-%d %H:%M")


def _limit_text(error: str, reset_at: float | None = None) -> str:
    """`QUOTA_TEXT` with when the limit is over: `reset_at`, else as the CLI said it."""
    if reset_at:
        return f"{QUOTA_TEXT}，{when_text(datetime.fromtimestamp(reset_at))} 恢复"
    m = re.search(r"(?:resets?|try again)\s+in\s+((?:\d+\s*(?:days?|hours?|minutes?)[\s,]*)+)", error, re.I)
    if m:
        left = m.group(1)
        for en, zh in (("days?", "天"), ("hours?", "小时"), ("minutes?", "分钟")):
            left = re.sub(rf"\s*{en}[\s,]*", f" {zh} ", left, flags=re.I)
        return f"{QUOTA_TEXT}，{left.strip()}后恢复"
    m = re.search(r"(?:resets?(?:\s+at)?|try again at)\s+(?!in\b)([^\n\"(（）.。]{1,40})", error, re.I)
    if not m:
        return QUOTA_TEXT

    def clock(t: re.Match) -> str:
        return f"{int(t.group(1)) % 12 + (12 if t.group(3).lower() == 'pm' else 0):02d}:{t.group(2) or '00'}"
    when = re.sub(r"\b(\d{1,2})(?::(\d\d))?\s*([ap]m)\b", clock, m.group(1).strip(), flags=re.I)
    return f"{QUOTA_TEXT}，{when} 恢复"


def short_fail(res: AgentResult) -> str:
    """Why the agent stopped, in a few words (a line of 执行动态)."""
    error = " ".join((res.error or "").split())
    if res.error_kind == QUOTA:
        return _limit_text(error, res.reset_at)
    if res.error_kind == TIMEOUT:
        return "超过本步的时间上限还没有结束，已停止 agent"
    if res.error_kind == STOPPED:
        return "已按人工请求停止"
    if res.error_kind == MODEL:
        return "设置的型号用不了"
    if res.error_kind == INVALID_RESULT:
        return "agent 返回的结果格式不对"
    return f"agent 异常结束（{error[:120]}）"


def fail_text(res: AgentResult, again: str = "点「重试」") -> str:
    """Why a step failed and what to do about it, for the task page. `again`: how the task goes on."""
    todo = {QUOTA: f"任务在这里中断，不是文档或配置的问题。额度恢复后{again}，或先在「模型设置」里换一个型号、把这一步换给另一个 agent，再{again}",
            TIMEOUT: f"可以{again}再做一次；内容确实多时，在 projects.yaml 的 timeouts 里调大这一步的时间",
            MODEL: "多半是命令行版 codex / claude 太旧，不认识这个型号（VS Code 扩展自带的版本可能更新）：在「模型设置」里检测并升级，"
                   "或换成清单里有的型号；没有 VS Code 扩展时用 `npm install -g @openai/codex@latest`（Claude Code 用 "
                   f"`npm install -g @anthropic-ai/claude-code@latest`）。处理后{again}",
            }.get(res.error_kind or "", f"可以{again}再做一次")
    return f"{short_fail(res)}。{todo}。（原文：{(res.error or '').strip()[:300]}）"


def interrupted(reason: str) -> bool:
    """A recorded reason that is the account's limit, also as it was written before 2026-12-29."""
    return QUOTA_TEXT in reason or ("process_error" in reason and bool(_QUOTA_RE.search(reason)))


def reason_text(reason: str) -> str:
    """A recorded reason for the page: an old, untranslated limit in words."""
    if QUOTA_TEXT in reason or not interrupted(reason):
        return reason
    return fail_text(AgentResult(ok=False, error_kind=QUOTA, error=reason))


def reason_short(reason: str, n: int) -> str:
    """The same for a cell of the task list."""
    return _limit_text(reason).replace("agent 账号的", "") if interrupted(reason) else reason[:n]


# GPT-6.3 Astra High (user setting 2026-12-14); SWDD + unit verification at Medium (user setting 2026-12-18)
STEP_EFFORT = {"code_review": "medium"}          # 检查强度 of the code review, either CLI (user decision 2026-12-31)
CODEX_DEFAULTS = {"model": "gpt-6.3-astra", "effort": "high", "step_effort": {"unit_verify": "medium"}}


def spec_from_config(cfg: dict[str, Any], agent: str, step: str | None = None) -> AgentSpec:
    """An agent's settings for one stage (models.STAGES: `verify.gen_ut`; a bare step name is a development step).

    Model: the stage on the page 模型设置, the agent's default there, `model` in projects.yaml, the built-in default.
    Effort: the stage on the page, `step_effort` in projects.yaml, the built-in one for the step (code review at medium;
    Codex: unit verification at medium), the agent's default on the page, `effort` in projects.yaml, the built-in default.
    With 始终选择最新 on the page, the model found this way stands for the newest of its series (models.follow_latest).
    A Codex agent without any gets CODEX_DEFAULTS, passed explicitly so the result does not depend on each machine's
    ~/.codex/config.toml; a Claude agent without any keeps the machine's Claude Code settings."""
    from orchestrator import models
    a = cfg["agents"][agent]
    env = {k: str(v) for k, v in (a.get("env") or {}).items()}
    defaults = CODEX_DEFAULTS if a["cli"] == "codex" else {}
    per_step = {**STEP_EFFORT, **defaults.get("step_effort", {}), **(a.get("step_effort") or {})}
    stage = models.stage_of(step)
    own = models.chosen(cfg, "stages", stage.key, a["cli"]) if stage else {}
    page = models.chosen(cfg, "agents", agent, a["cli"])
    effort = (own.get("effort") or (per_step.get(stage.legacy if stage else step) if step else None)
              or page.get("effort") or a.get("effort") or defaults.get("effort"))
    model = own.get("model") or page.get("model") or a.get("model") or defaults.get("model")
    if (cfg.get("models") or {}).get("latest"):
        model, effort = models.follow_latest(cfg, agent, model, effort)
    return AgentSpec(cli=a["cli"], model=model,
                     effort=None if effort == models.NO_EFFORT else effort, command=a.get("command"), env=env or None)


if __name__ == "__main__":                 # quick manual check: python -m orchestrator.agents
    for name in ("claude", "codex"):
        print(name, resolve_command(AgentSpec(cli=name)), file=sys.stderr)
