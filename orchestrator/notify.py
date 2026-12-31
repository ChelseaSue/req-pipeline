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

from orchestrator.store import merges, now_iso

AUTO = "auto_approved"     # pending_approval -> doc_update by the orchestrator (no decision in time); sent with pending_approval
DEFAULT_EVENTS = ("pending_approval", "blocked", "pending_acceptance", "done")
TITLE = {"pending_approval": "待审核", "blocked": "需要人工处理", "done": "已完成", "rejected": "已拒绝",
         "unrelated": "与软件无关，已结束", "pending_acceptance": "已合入，待验收", AUTO: "已自动通过审核"}


def _delivered(req: dict[str, Any]) -> str:
    art = req.get("artifacts") or {}
    what = (f"已合并到 {req.get('target_branch')}（{art.get('merge_commit', '')[:8]}）" if merges(req)
            else f"改动在临时分支 {req.get('feature_branch')}（{art.get('delivered_commit', '')[:8]}）")
    return f"{what}，改动模块：{', '.join(req.get('changed_modules') or []) or '无'}"


def message(req: dict[str, Any], to: str, note: str, auto_minutes: int = 0) -> str:
    """Plain-text message, readable on a phone. Starts with [req-pipeline] (DingTalk keyword security)."""
    title = "已完成开发，待验收（验收时决定是否合并）" if to == "pending_acceptance" and not merges(req) else TITLE.get(to, to)
    lines = [f"[req-pipeline] {req['id']} {'问题 ' if req.get('kind') == 'bug' else ''}{req['title']}：{title}"]
    if note.startswith("重新推送"):                   # same state again (待验收 / 已完成): only the push result
        lines.append(note[:300])
    elif to == "pending_approval":
        for side in ("A", "B"):
            d = req["design"].get(side) or {}
            if d.get("summary"):
                lines.append(f"方案 {side}：{d['summary'][:120]}")
            if d.get("doc_impact") and req.get("kind") == "bug":
                from orchestrator.steps import doc_impact_text
                lines.append(f"  文档影响：{doc_impact_text(d['doc_impact'])[:120]}")
            if d.get("software_related") is False:
                lines.append(f"  判断与软件无关：{(d.get('software_reason') or '')[:120]}")
        from orchestrator.report import REVIEWERS, reviewer_names
        who_is = reviewer_names(req)
        for key, slot in REVIEWERS:
            r = req["reviews"].get(key)
            if r:
                t = r.get("totals", {})
                lines.append(f"{who_is[slot]} 推荐 {r.get('recommend')}（A {t.get('A')} / B {t.get('B')}）")
        from orchestrator.machine import combined_totals
        from orchestrator.report import divergence
        div = divergence(req)
        for s in (div or {}).get("sides", []):           # split recommendations: both reasons (user request 2026-12-07)
            reason = " ".join(s["reason"].split())
            lines.append(f"  {who_is[s['who']]} 推荐 {s['recommend']} 的理由：{reason[:160]}{'…' if len(reason) > 160 else ''}")
        c = combined_totals(req)
        if c:
            lines.append(f"两份评审合计：A {c['A']} / B {c['B']}")
        lines.append(f"回复方式：在 Claude Code 里说「{req['id']} 选 A」「{req['id']} 退回，意见……」或「{req['id']} 拒绝」")
        from orchestrator.machine import auto_approve_info, unrelated_sides
        if unrelated_sides(req):
            lines.append(f"同意与软件无关时说「{req['id']} 与软件无关，结束」")
        auto = auto_approve_info(req, auto_minutes)
        if auto:
            lines.append(auto["reason"])
    elif to == AUTO:
        lines.append(note[:300])
        lines.append(f"已开始开发；不同意可以在软件研发工作台详情页暂停后处理，或在 Claude Code 里说「暂停 {req['id']}」")
    elif to == "blocked":
        lines.append(f"原因：{(req.get('block_reason') or note)[:300]}")
        lines.append(f"处理：在 Claude Code 里问「{req['id']} 为什么卡住」，再决定恢复或放弃")
    elif to == "pending_acceptance":
        lines.append(_delivered(req))
        if req.get("push_pending"):
            lines.append(f"未推送到远程：{(req.get('push_problem') or '')[:200]}")
        lines.append(f"验收：在软件研发工作台详情页「验收通过」或「退回重新分析」，或在 Claude Code 里说「{req['id']} 验收通过」"
                     f"「{req['id']} 验收不通过，问题：……」")
    elif to == "done" and note.startswith("验收通过"):
        lines.append(note[:300])
    elif to == "done":
        lines.append(_delivered(req))
        if req.get("push_pending"):
            lines.append(f"未推送到远程：{(req.get('push_problem') or '')[:200]}")
            lines.append(f"处理：能连上远程后，在软件研发工作台详情页点「重新推送」，或在 Claude Code 里说「重新推送 {req['id']}」")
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
                 post: Callable[[str, dict[str, Any], float], str] = _post, background: bool = True,
                 auto_minutes: int = 0):
        cfg = cfg or {}
        self.auto_minutes = auto_minutes         # projects.yaml auto_approve_minutes: told in the review notice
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
        from orchestrator.machine import AUTO_APPROVE_PREFIX
        if frm == "pending_approval" and to == "doc_update" and note.startswith(AUTO_APPROVE_PREFIX):
            to = AUTO
        if not self.enabled or ("pending_approval" if to == AUTO else to) not in self.events:
            return                               # AUTO goes to whoever gets the review notices
        body = payload(self.kind, message(req, to, note, self.auto_minutes), req, to)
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
