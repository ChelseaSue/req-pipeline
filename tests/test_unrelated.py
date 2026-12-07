"""A task the analysis finds unrelated to this project's software: it still goes to review, and when the human agrees
it ends there as 与软件无关 (no branch, no code change)."""
from pathlib import Path

import pytest
import yaml

from orchestrator import stats
from orchestrator import webdata as wd
from orchestrator.machine import ActionError, unrelated_sides
from orchestrator.notify import message
from orchestrator.report import review_lines
from tests.test_gitops import repo  # noqa: F401  (fixture reuse)
from tests.test_steps import design_result, env, review_result, to_approval  # noqa: F401


def unrelated(side):
    return {**design_result(side), "modules": [], "files": [], "doc_impact": {"srs": False, "sad": False, "reason": "无"},
            "software_related": False, "software_reason": "LED 不亮是灯板虚焊，软件输出正常"}


def to_review(env, a_unrelated=True, b_unrelated=False):
    h, cfg, store, wf, runner, rid = env
    runner.results.update({
        "design_a": lambda wd_: unrelated("A") if a_unrelated else design_result("A"),
        "design_b": lambda wd_: unrelated("B") if b_unrelated else design_result("B"),
        "review_a": lambda wd_: {**review_result("A"), "software_opinion": "同意：GPIO 输出波形正常"},
    })
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_approval", req["block_reason"]
    return req


def test_design_and_review_carry_the_judgement(env, repo):
    h, cfg, store, wf, runner, rid = env
    req = to_review(env)
    a = req["design"]["A"]
    assert a["software_related"] is False and "虚焊" in a["software_reason"]
    assert req["design"]["B"]["software_related"] is True and unrelated_sides(req) == ["A"]
    text = Path(a["file"]).read_text(encoding="utf-8")
    assert "> 软件相关性：与软件无关，不需要改动本工程代码（LED 不亮是灯板虚焊，软件输出正常）" in text
    assert "> 软件相关性：需要改动本工程软件" in Path(req["design"]["B"]["file"]).read_text(encoding="utf-8")
    assert "判断与软件无关" in req["history"][2]["note"]                     # design_a -> design_b note
    design = next(c for c in runner.calls if c["step"] == "design_a")
    assert "software_related" in design["prompt"] and "先判断这个需求是否需要改动本工程的软件" in design["prompt"]
    review = next(c for c in runner.calls if c["step"] == "review_a")
    assert "软件相关性" in review["prompt"] and "与软件无关，不需要改动本工程代码" in review["prompt"]
    assert req["reviews"]["by_agent1"]["software_opinion"] == "同意：GPIO 输出波形正常"
    lines = "\n".join(review_lines(req))
    assert "软件相关性：与软件无关" in lines and "同意：GPIO 输出波形正常" in lines and f"unrelated {rid}" in lines
    assert f"「{rid} 与软件无关，结束」" in message(req, "pending_approval", "")


def test_human_agrees_and_the_task_ends_without_a_branch(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_review(env)
    with pytest.raises(KeyError):
        wf.close_unrelated("REQ-999")
    wf.close_unrelated(rid, "转硬件组处理")
    req = store.load(rid)
    assert req["status"] == "unrelated" and req["worktree"] is None and req["feature_branch"] is None
    assert req["review_comment"] == "转硬件组处理" and "确认与软件无关，结束（方案 A 的判断）：转硬件组处理" in req["history"][-1]["note"]
    assert wf.tick() is None                                                  # does not hold the pipeline
    with pytest.raises(ActionError):
        wf.close_unrelated(rid)                                               # already ended


def test_not_offered_when_both_proposals_need_software(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_review(env, a_unrelated=False)
    with pytest.raises(ActionError, match="请用「拒绝」"):
        wf.close_unrelated(rid)
    assert store.load(rid)["status"] == "pending_approval"


def test_backend_decide_and_review_data(env, repo, monkeypatch):
    from orchestrator.web import Backend
    h, cfg, store, wf, runner, rid = env
    to_review(env, b_unrelated=True)
    h.config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    b = Backend(h, kick=lambda hh: "kicked")
    monkeypatch.setattr(Backend, "workflow", lambda self: wf)
    data = b.review_data(rid)
    assert data["unrelated"] == ["A", "B"] and data["proposals"]["A"]["software_related"] is False
    assert data["reviews"][0]["software_opinion"] == "同意：GPIO 输出波形正常"
    assert b.decide(rid, "unrelated", "硬件问题") == "已结束：与软件无关"
    assert store.load(rid)["status"] == "unrelated"


def test_pages_and_statistics_treat_it_as_ended():
    r = {"id": "REQ-001", "status": "unrelated", "history": [], "runs": [], "outputs": {}, "counters": {}}
    assert wd.is_history(r) and wd.tone(r) == "grey" and wd.label("unrelated") == "与软件无关"
    s = wd.stages(r)
    assert s[1]["state"] == "current" and all(x["state"] == "skipped" for x in s[2:])
    from tests.test_stats import h, item
    hist = [h("10:00", None, "new"), h("10:01", "new", "design_a"), h("10:20", "design_a", "pending_approval"),
            h("10:30", "pending_approval", "unrelated", "human", "确认与软件无关，结束")]
    t = stats.task_summary(item("REQ-9", hist, []))
    assert t and t["status"] == "unrelated" and t["interruptions"] == [] and t["total_s"] == 30 * 60
    assert stats.overall([item("REQ-9", hist, [])], end_status="unrelated")["count"] == 1
