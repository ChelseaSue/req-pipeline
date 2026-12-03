"""Turn raw agent events (claude stream-json / codex jsonl) into one-line progress text.

Used by the CLI now and by the SSE front end later. Returns None for events not worth showing.
"""
from __future__ import annotations

from typing import Any

_PATH_KEYS = ("file_path", "path", "pattern", "command", "url", "query")


def _short(s: Any, n: int = 120) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe(agent: str, evt: dict[str, Any]) -> str | None:
    t = evt.get("type")
    # ---- claude
    if t == "assistant":
        parts = []
        for c in (evt.get("message") or {}).get("content") or []:
            if c.get("type") == "tool_use":
                inp = c.get("input") or {}
                arg = next((inp[k] for k in _PATH_KEYS if k in inp), "")
                parts.append(f"{c.get('name')} {_short(arg, 100)}".strip())
            elif c.get("type") == "text" and c.get("text", "").strip():
                parts.append("说明：" + _short(c["text"], 80))
        return f"{agent} " + "；".join(parts) if parts else None
    if t == "result":
        return f"{agent} 结束（{evt.get('subtype')}，{round((evt.get('duration_ms') or 0) / 1000)}s）"
    # ---- codex
    if t in ("item.started", "item.completed"):
        item = evt.get("item") or {}
        it = item.get("type")
        if it == "command_execution" and t == "item.started":
            return f"{agent} 执行 {_short(item.get('command', ''), 110)}"
        if it == "agent_message" and t == "item.completed":
            return f"{agent} 说明：" + _short(item.get("text", ""), 80)
        if it == "file_change" and t == "item.completed":
            files = [c.get("path", "") for c in item.get("changes") or []]
            return f"{agent} 改文件 {_short(', '.join(files), 110)}"
        return None
    if t == "turn.completed":
        u = evt.get("usage") or {}
        return f"{agent} 结束（输入 {u.get('input_tokens')} / 输出 {u.get('output_tokens')} tokens）"
    if t == "turn.failed":
        return f"{agent} 失败：{_short((evt.get('error') or {}).get('message', ''))}"
    return None
