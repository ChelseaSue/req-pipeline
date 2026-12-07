"""Human-readable summaries of a work item (requirement or bug), shared by the CLI, notifications and the web page."""
from __future__ import annotations

from typing import Any

from orchestrator.store import KIND_LABEL, kind_of

STATUS_TEXT = {
    "new": "排队中", "design_a": "设计方案 A", "design_b": "设计方案 B", "review_a": "评审（agent1）",
    "review_b": "评审（agent2）", "pending_approval": "待审核", "doc_update": "更新 SRS/SAD", "develop": "编码",
    "build_setup": "编译适配", "build_check": "编译门禁", "unit_verify": "SWDD 与单元验证", "merging": "合并与推送", "done": "已完成",
    "rejected": "已拒绝", "blocked": "需要人工处理", "paused": "已暂停", "cancelled": "已取消",
    "unrelated": "与软件无关",
}


def review_lines(r: dict[str, Any]) -> list[str]:
    """What a human needs to decide at pending_approval (also readable on a phone)."""
    label = KIND_LABEL[kind_of(r)]
    out = [f"{r['id']} [{r['status']}] {label}：{r['title']}（设计轮次 {r['design']['round']}）"]
    if r.get("source_req_id"):
        out.append(f"{label}ID：{r['source_req_id']}")
    if r["description"]:
        out.append(f"{'问题现象' if kind_of(r) == 'bug' else '需求'}：{r['description']}")
    out += [f"验证准则 {i}：{c}" for i, c in enumerate(r["acceptance_criteria"], 1)]
    for side in ("A", "B"):
        d = r["design"].get(side)
        if d:
            out += ["", f"方案 {side}（{d.get('chars', '?')} 字，涉及模块：{', '.join(d.get('modules') or []) or '无'}）",
                    f"  {d.get('summary', '')}"]
            if d.get("doc_impact"):
                from orchestrator.steps import doc_impact_text
                out.append(f"  文档影响：{doc_impact_text(d['doc_impact'])}")
            if d.get("software_related") is False:
                from orchestrator.steps import software_text
                out.append(f"  软件相关性：{software_text(False, d.get('software_reason', ''))}")
            out.append(f"  全文：{d.get('file', '')}")
    for key, who in (("by_agent1", "agent1"), ("by_agent2", "agent2")):
        v = r["reviews"].get(key)
        if not v:
            continue
        t = v.get("totals", {})
        out += ["", f"{who} 评审：推荐 {v.get('recommend')}（A {t.get('A')} 分 / B {t.get('B')} 分，满分 50）"]
        out += [f"  - 必须处理：{m}" for m in v.get("must_fix", [])]
        if v.get("software_opinion"):
            out.append(f"  对\"与软件无关\"的意见：{v['software_opinion']}")
    if r.get("consensus") is not None:
        out += ["", f"双方推荐{'一致' if r['consensus'] else '不一致'}"]
    from orchestrator.machine import unrelated_sides
    if unrelated_sides(r):
        out.append(f"方案 {' / '.join(unrelated_sides(r))} 判断与软件无关：同意时可以直接结束任务（unrelated {r['id']}）")
    out += [f"文档与方案不同：{p}" for p in (r["outputs"].get("doc_update") or {}).get("proposal_deviations", [])]
    return out
