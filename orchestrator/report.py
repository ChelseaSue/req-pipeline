"""Human-readable summaries of a work item (requirement or bug), shared by the CLI, notifications and the web page."""
from __future__ import annotations

from typing import Any

from orchestrator.store import KIND_LABEL, kind_of

STATUS_TEXT = {
    "new": "排队中", "design_a": "设计方案 A", "design_b": "设计方案 B", "review_a": "方案评审 1",
    "review_b": "方案评审 2", "pending_approval": "待审核", "doc_update": "更新 SRS/SAD", "develop": "编码", "code_review": "代码评审",
    "build_setup": "编译适配", "build_check": "编译门禁", "unit_verify": "SWDD 与单元验证", "merging": "合并与推送", "done": "已完成",
    "rejected": "已拒绝", "blocked": "需要人工处理", "paused": "已暂停", "cancelled": "已取消",
    "unrelated": "与软件无关", "pending_acceptance": "待验收",
}


DIM_LABEL = {"requirement_fit": "需求符合度", "architecture": "架构一致性", "change_scope": "改动范围", "risk": "风险",
             "testability": "可测试性"}        # order and keys as steps.SCORE_DIMS / prompts/review.md
# The two reviews of the proposals (review_a, review_b) and the name each goes by in the data: the agent that writes it
# unless another one is chosen on the page 模型设置; who really wrote it is in the review itself (`agent`)
REVIEWERS = (("by_agent1", "agent1"), ("by_agent2", "agent2"))
PARAGRAPH = 2 * chr(10)


def reviewer_names(r: dict[str, Any], names: dict[str, str] | None = None) -> dict[str, str]:
    """REVIEWERS' name -> who wrote that review, as shown to a person (`names`: agent -> product); told apart by their
    number when both read the same."""
    who = {slot: ((r.get("reviews") or {}).get(key) or {}).get("agent") or slot for key, slot in REVIEWERS}
    out = {slot: (names or {}).get(a, a) for slot, a in who.items()}
    if len(set(out.values())) == 1:
        out = {slot: f"{name}（评审 {i}）" for i, (slot, name) in enumerate(out.items(), 1)}
    return out


def recommend_reason(review: dict[str, Any]) -> str:
    """A review's reason for its recommendation: `recommend_reason` (review.json since 2026-12-07); older reviews
    only have `comments`, whose 推荐理由 part is taken (from that heading on), else its last paragraph."""
    reason = (review.get("recommend_reason") or "").strip()
    if reason:
        return reason
    text = (review.get("comments") or "").strip()
    i = text.find("推荐理由")
    if i >= 0:
        text = text[i + len("推荐理由"):].lstrip("：:*# \r\n")
    elif PARAGRAPH in text:
        text = text.rsplit(PARAGRAPH, 1)[-1]
    return text[:1200] + ("…" if len(text) > 1200 else "")


def divergence(r: dict[str, Any]) -> dict[str, Any] | None:
    """The two reviews side by side when they recommend different proposals (user request 2026-12-07), None when they
    agree or one is missing: each reviewer's recommendation, totals and reason; every score dimension with both
    reviewers' A / B scores, `split` where they prefer different proposals; and the combined totals."""
    from orchestrator.machine import combined_totals, review_totals
    reviews = [(who, (r.get("reviews") or {}).get(key)) for key, who in REVIEWERS]
    if not all(v for _, v in reviews):
        return None
    recs = [v.get("recommend") for _, v in reviews]
    if recs[0] == recs[1]:
        return None
    sides = [{"who": who, "recommend": v.get("recommend"), "totals": review_totals(v) or {},
              "reason": recommend_reason(v)} for who, v in reviews]
    dims = []
    for key, label in DIM_LABEL.items():
        row: dict[str, Any] = {"key": key, "label": label}
        prefs = []
        for who, v in reviews:
            sc = v.get("scores") or {}
            a, b = (sc[s].get(key) if isinstance(sc.get(s), dict) else None for s in ("A", "B"))
            row[who] = {"A": a, "B": b}
            prefs.append(0 if a is None or b is None else (a > b) - (a < b))
        row["split"] = prefs[0] * prefs[1] < 0
        if any(row[who]["A"] is not None for who, _ in reviews):
            dims.append(row)
    return {"sides": sides, "dims": dims, "combined": combined_totals(r)}


def divergence_lines(r: dict[str, Any], names: dict[str, str] | None = None) -> list[str]:
    """divergence() as text (CLI review summary, notifications); [] when the reviews agree."""
    d = divergence(r)
    if not d:
        return []
    names = reviewer_names(r, names)
    out = ["", "评审分歧（双方推荐不一致）："]
    for s in d["sides"]:
        t = s["totals"]
        out.append(f"- {names.get(s['who'], s['who'])} 推荐 {s['recommend']}（A {t.get('A')} / B {t.get('B')}）：{s['reason']}")
    split = [x for x in d["dims"] if x["split"]]
    if split:
        def scores(x: dict[str, Any]) -> str:
            return "，".join(f"{names.get(w, w)} A {x[w]['A']} / B {x[w]['B']}" for w in ("agent1", "agent2"))
        out.append("  分歧维度：" + "；".join(f"{x['label']}（{scores(x)}）" for x in split))
    c = d["combined"]
    if c:
        out.append(f"  两份评审合计：A {c['A']} / B {c['B']}（满分 100）")
    return out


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
    who_is = reviewer_names(r)
    for key, slot in REVIEWERS:
        v = r["reviews"].get(key)
        if not v:
            continue
        t = v.get("totals", {})
        out += ["", f"{who_is[slot]} 评审：推荐 {v.get('recommend')}（A {t.get('A')} 分 / B {t.get('B')} 分，满分 50）"]
        out += [f"  - 必须处理：{m}" for m in v.get("must_fix", [])]
        if v.get("software_opinion"):
            out.append(f"  对\"与软件无关\"的意见：{v['software_opinion']}")
    if r.get("consensus") is not None:
        out += ["", f"双方推荐{'一致' if r['consensus'] else '不一致'}"]
    from orchestrator.machine import combined_totals
    c = combined_totals(r)
    if c and r.get("consensus") is not False:
        out.append(f"两份评审合计：A {c['A']} / B {c['B']}（满分 100）")
    out += divergence_lines(r)
    from orchestrator.machine import unrelated_sides
    if unrelated_sides(r):
        out.append(f"方案 {' / '.join(unrelated_sides(r))} 判断与软件无关：同意时可以直接结束任务（unrelated {r['id']}）")
    out += [f"文档与方案不同：{p}" for p in (r["outputs"].get("doc_update") or {}).get("proposal_deviations", [])]
    return out
