"""Webhook notifications when a requirement needs a human or finishes (step 5.5).

projects.yaml:
    notify:
      kind: wecom | dingtalk | feishu | generic     # message format of the webhook
      webhook: https://...                         # empty or missing: notifications are off
      events: [pending_approval, blocked, done]    # optional, this is the default

Sending never raises: a failed notification is written to <home>/runs/notify.log and the pipeline goes on.
"""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable

from orchestrator.store import now_iso

DEFAULT_EVENTS = ("pending_approval", "blocked", "done")
TITLE = {"pending_approval": "待审核", "blocked": "需要人工处理", "done": "已完成", "rejected": "已拒绝",
         "unrelated": "与软件无关，已结束"}


def message(req: dict[str, Any], to: str, note: str) -> str:
    """Plain-text message, readable on a phone. Starts with [req-pipeline] (DingTalk keyword security)."""
    lines = [f"[req-pipeline] {req['id']} {'问题 ' if req.get('kind') == 'bug' else ''}{req['title']}：{TITLE.get(to, to)}"]
    if to == "pending_approval":
        for side in ("A", "B"):
            d = req["design"].get(side) or {}
            if d.get("summary"):
                lines.append(f"方案 {side}：{d['summary'][:120]}")
            if d.get("doc_impact") and req.get("kind") == "bug":
                from orchestrator.steps import doc_impact_text
                lines.append(f"  文档影响：{doc_impact_text(d['doc_impact'])[:120]}")
            if d.get("software_related") is False:
                lines.append(f"  判断与软件无关：{(d.get('software_reason') or '')[:120]}")
        for key, who in (("by_agent1", "agent1"), ("by_agent2", "agent2")):
            r = req["reviews"].get(key)
            if r:
                t = r.get("totals", {})
                lines.append(f"{who} 推荐 {r.get('recommend')}（A {t.get('A')} / B {t.get('B')}）")
        lines.append(f"回复方式：在 Claude Code 里说「{req['id']} 选 A」「{req['id']} 退回，意见……」或「{req['id']} 拒绝」")
        from orchestrator.machine import unrelated_sides
        if unrelated_sides(req):
            lines.append(f"同意与软件无关时说「{req['id']} 与软件无关，结束」")
    elif to == "blocked":
        lines.append(f"原因：{(req.get('block_reason') or note)[:300]}")
        lines.append(f"处理：在 Claude Code 里问「{req['id']} 为什么卡住」，再决定恢复或放弃")
    elif to == "done":
        merge = (req.get("artifacts") or {}).get("merge_commit", "")
        lines.append(f"已合并到 {req.get('target_branch')}（{merge[:8]}），改动模块：{', '.join(req.get('changed_modules') or []) or '无'}")
        if req.get("push_pending"):
            lines.append(f"未推送到远程：{(req.get('push_problem') or '')[:200]}")
            lines.append(f"处理：能连上远程后，在研发工作台详情页点「重新推送」，或在 Claude Code 里说「重新推送 {req['id']}」")
    else:
        lines.append(note[:300])
    return "\n".join(lines)


def payload(kind: str, text: str, req: dict[str, Any], to: str) -> dict[str, Any]:
    if kind == "wecom":
        return {"msgtype": "text", "text": {"content": text}}
    if kind == "dingtalk":
        return {"msgtype": "text", "text": {"content": text}}
    if kind == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    return {"id": req["id"], "title": req["title"], "status": to, "text": text}       # generic


def _post(url: str, body: dict[str, Any], timeout: float) -> str:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:              # honours HTTPS_PROXY
        return f"HTTP {resp.status} {resp.read(300).decode('utf-8', 'replace')}"


class Notifier:
    """Store listener: call it with (req, from, to, note) after every status change."""

    def __init__(self, cfg: dict[str, Any] | None, log_path: Path,
                 post: Callable[[str, dict[str, Any], float], str] = _post, background: bool = True):
        cfg = cfg or {}
        self.url = (cfg.get("webhook") or "").strip()
        self.kind = cfg.get("kind", "generic")
        self.events = set(cfg.get("events") or DEFAULT_EVENTS)
        self.log_path = Path(log_path)
        self.post = post
        self.background = background

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def __call__(self, req: dict[str, Any], frm: str | None, to: str, note: str) -> None:
        if not self.enabled or to not in self.events:
            return
        body = payload(self.kind, message(req, to, note), req, to)
        if self.background:                      # never hold up the pipeline on a slow webhook
            threading.Thread(target=self._send, args=(req["id"], to, body), daemon=False).start()
        else:
            self._send(req["id"], to, body)

    def _send(self, rid: str, to: str, body: dict[str, Any]) -> None:
        try:
            result = self.post(self.url, body, 10.0)
        except Exception as e:                   # network, HTTP error, bad URL: log and move on
            result = f"FAILED {type(e).__name__}: {e}"
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"{now_iso()} {rid} -> {to}: {result}\n")
        except OSError:
            pass
