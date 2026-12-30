"""Turn raw agent events (claude stream-json / codex jsonl) into one-line progress text.

Used by the CLI now and by the SSE front end later. Returns None for events not worth showing.
"""
from __future__ import annotations

import re
from pathlib import PurePath
from typing import Any

_PATH_KEYS = ("file_path", "path", "pattern", "command", "url", "query")


def _short(s: Any, n: int = 120) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _size(n: int) -> str:
    return f"约 {n / 10000:.1f} 万字" if n >= 10000 else f"约 {n} 字"


_PY = r"(?:^|[\s&;|(\"'/\\])(?:py|python[0-9.]*)(?:\.exe)?\"?(?:\s+-[A-Za-z0-9]\s*\S*?)*"


def command_text(cmd: str) -> str:
    """A shell command as a person reads it: 运行脚本 extract_docx.py, 运行 Python 代码片段, or the command itself
    (the long `python -X utf8 -c "..."` lines said nothing on the task pages, user request 2026-12-24)."""
    c = " ".join(str(cmd).split())
    m = re.search(_PY + r"\s+[\"']?([^\s\"']+\.py)\b", c)
    if m:
        return f"运行脚本 {PurePath(m.group(1).replace(chr(92), '/')).name}"
    if re.search(_PY + r"\s+-c\b", c) or re.search(_PY + r"\s+-\s*<<", c):
        return "运行 Python 代码片段"
    return _short(c, 100)


def tool_text(name: str, inp: dict[str, Any]) -> str:
    """One tool call: the tool's name, then what it worked on (a Write also says how much it wrote)."""
    if name in ("Bash", "PowerShell"):
        return f"{name} {command_text(inp.get('command', ''))}"
    if name == "Write":
        return f"Write {_short(inp.get('file_path', ''), 100)}（{_size(len(str(inp.get('content') or '')))}）"
    if name == "Skill":
        return f"Skill {inp.get('skill') or inp.get('command') or ''}".strip()
    arg = next((inp[k] for k in _PATH_KEYS if k in inp), "")
    return f"{name} {_short(arg, 100)}".strip()


def describe(agent: str, evt: dict[str, Any]) -> str | None:
    t = evt.get("type")
    if t == "workbench":                         # a step of the workbench's own scripts (校验与输出)
        return f"{agent} {evt.get('text', '')}"
    # ---- claude
    if t == "assistant":
        parts = []
        for c in (evt.get("message") or {}).get("content") or []:
            if c.get("type") == "tool_use":
                parts.append(tool_text(str(c.get("name") or ""), c.get("input") or {}))
            elif c.get("type") == "text" and c.get("text", "").strip():
                parts.append("说明：" + _short(c["text"], 80))
        return f"{agent} " + "；".join(parts) if parts else None
    if t == "attempt_failed":                    # agents.run_agent: why this run ended
        return f"{agent} 失败：" + _short(evt.get("text", ""), 200).replace("；", "，")
    if t == "result" and evt.get("is_error"):    # said "结束（success）" when the account's limit ended the run
        return None                              # attempt_failed follows
    if t == "result":
        return f"{agent} 结束（{evt.get('subtype')}，{round((evt.get('duration_ms') or 0) / 1000)}s）"
    # ---- codex
    if t in ("item.started", "item.completed"):
        item = evt.get("item") or {}
        it = item.get("type")
        if it == "command_execution" and t == "item.started":
            return f"{agent} 执行 {command_text(item.get('command', ''))}"
        if it == "agent_message" and t == "item.completed":
            return f"{agent} 说明：" + _short(item.get("text", ""), 80)
        if it == "file_change" and t == "item.completed":
            files = [c.get("path", "") for c in item.get("changes") or []]
            return f"{agent} 改文件 {_short(', '.join(files), 110)}"
        return None
    if t == "turn.completed":
        u = evt.get("usage") or {}
        return f"{agent} 结束（输入 {u.get('input_tokens')} / 输出 {u.get('output_tokens')} tokens）"
    return None
