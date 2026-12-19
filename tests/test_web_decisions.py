"""Human decisions on the workbench (user request after BUG-001 waited for review with no buttons on the page):
审核 (approve with A/B + comment, return with a required comment, reject) and blocked handling (resume to a step,
optionally resetting the counters, or abandon) — same rules as the CLI, and the pipeline is kicked where work follows.
"""
import pytest
import yaml

from orchestrator.config import Home
from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Workflow
from orchestrator.web import Backend


@pytest.fixture
def backend(tmp_path, monkeypatch):
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {"p": {"repo": str(tmp_path / "repo")}},
                                        "agents": {"agent1": {"cli": "claude"}}}), encoding="utf-8")
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(h.root))
    kicks = []
    b = Backend(h, kick=lambda hh: kicks.append(1) or "已在后台启动")
    b.kicks, b.ex = kicks, FakeExecutor({"build_check": ["fail"] * 4})
    monkeypatch.setattr(Backend, "workflow", lambda self: Workflow(self.store(), self.ex, 3, project_fp=lambda r: "fp"))
    return b


def to_pending(b, kind="bug"):
    rid = b.store().create(title="t", description="d", acceptance_criteria=["c"], project="p", kind=kind)["id"]
    wf = b.workflow()
    while b.store().load(rid)["status"] != "pending_approval":
        assert wf.tick() is not None
    return rid


def test_review_data_shows_both_proposals_reviews_and_suggestion(backend, tmp_path):
    rid = to_pending(backend)
    d = backend.review_data(rid)
    assert d["round"] == 1 and d["proposals"]["A"]["summary"] == "方案 A（假）" and d["proposals"]["B"]["modules"] == ["button"]
    assert [v["who"] for v in d["reviews"]] == ["agent1", "agent2"] and d["suggested"] == "B"   # both recommend B
    assert backend.proposal_text(rid, "A") == ""                                                # file missing: no crash
    r = backend.store().load(rid)
    (tmp_path / "A.md").write_text("# 方案 A\n根因……", encoding="utf-8")
    r["design"]["A"]["file"] = str(tmp_path / "A.md")
    backend.store().save(r)
    assert backend.proposal_text(rid, "A").startswith("# 方案 A")
    shown = ("id", "title", "status", "text", "label", "url")      # the shared 任务列表 counts by label, opens url
    assert [{k: it[k] for k in shown} for it in backend.attention()] == \
        [{"id": rid, "title": "t", "status": "pending_approval", "text": "待审核", "label": "待审核", "url": f"/req/{rid}"}]


def test_approve_selects_proposal_keeps_comment_and_kicks(backend):
    rid = to_pending(backend)
    with pytest.raises(ActionError, match="A 或 B"):
        backend.decide(rid, "approve", selected="")
    msg = backend.decide(rid, "approve", comment="  CLOSE 只关输出  ", selected="B")
    r = backend.store().load(rid)
    assert "已通过" in msg and r["status"] == "doc_update" and r["selected_proposal"] == "B"
    assert r["review_comment"] == "CLOSE 只关输出" and backend.kicks == [1] and backend.ex.approved == [rid]
    with pytest.raises(ActionError, match="pending_approval"):                  # already decided
        backend.decide(rid, "reject")


def test_return_needs_a_comment_and_starts_a_new_round(backend):
    rid = to_pending(backend)
    with pytest.raises(ActionError, match="必须填写意见"):
        backend.decide(rid, "return", comment="  ")
    backend.decide(rid, "return", comment="补上会话超时退出")
    r = backend.store().load(rid)
    assert r["status"] == "design_a" and r["design"]["round"] == 2 and backend.kicks == [1]
    assert backend.review_data(rid)["previous"] == [{"round": 1, "comment": "补上会话超时退出"}]


def test_reject_ends_without_kicking(backend):
    rid = to_pending(backend)
    assert backend.decide(rid, "reject", comment="不做") == "已拒绝"
    assert backend.store().load(rid)["status"] == "rejected" and backend.kicks == [] and backend.attention() == []


def test_blocked_item_resumes_from_the_step_it_stopped_in_or_is_abandoned(backend):
    rid = to_pending(backend)
    backend.decide(rid, "approve", selected="A")
    wf = backend.workflow()
    while backend.store().load(rid)["status"] != "blocked":                     # build gate fails a 4th time
        assert wf.tick() is not None
    choices, origin = backend.resume_choices(rid)
    assert list(choices)[0] == "design_a" and list(choices).index("pending_approval") == 4
    assert origin in choices and "卡住的步骤" in choices[origin]
    assert backend.attention()[0]["status"] == "blocked"
    with pytest.raises(ActionError, match="不能恢复到"):
        backend.decide(rid, "resume", to="done")
    backend.decide(rid, "resume", to="develop", reset_counters=True, comment="改了编译命令")
    r = backend.store().load(rid)
    assert r["status"] == "develop" and not any(r["counters"].values()) and r["block_reason"] == ""
    r["block_reason"] = "x"
    backend.store().transition(r, "blocked", "orchestrator", "x")
    assert backend.decide(rid, "abandon", comment="方向不对").startswith("已放弃")
    assert backend.store().load(rid)["status"] == "rejected" and backend.ex.abandoned == [rid]


def test_dismissed_reminders_stay_hidden_until_the_item_needs_attention_again(backend):
    """忽略 on the list page: the reminders shown now disappear; the task stays in the list. When the item needs
    attention again (blocked again, a new review round ...) it is reminded again."""
    import time
    s = backend.store()
    a = s.create(title="a", description="d", acceptance_criteria=["c"], project="p")
    b = s.create(title="b", description="d", acceptance_criteria=["c"], project="p")
    s.transition(s.load(a["id"]), "pending_approval", "orchestrator", "")
    s.transition(s.load(b["id"]), "blocked", "orchestrator", "x")
    assert [it["id"] for it in backend.attention()] == [a["id"], b["id"]]
    assert backend.dismiss_attention() == 2 and backend.attention() == []
    assert len(backend.attention(include_dismissed=True)) == 2               # still waiting, only not reminded
    time.sleep(1.1)                                                          # history times have 1 s resolution
    s.transition(s.load(b["id"]), "develop", "human", "resume")
    s.transition(s.load(b["id"]), "blocked", "orchestrator", "again")
    assert [it["id"] for it in backend.attention()] == [b["id"]]             # blocked again: reminded again
    c = s.create(title="c", description="d", acceptance_criteria=["c"], project="p")
    s.transition(s.load(c["id"]), "pending_approval", "orchestrator", "")
    assert [it["id"] for it in backend.attention()] == [b["id"], c["id"]]    # a new item is reminded
    assert backend.dismiss_attention() == 2 and backend.attention() == []
    s.transition(s.load(a["id"]), "rejected", "human", "")
    backend.dismiss_attention()
    keys = backend.ui_state()["attention_dismissed"]
    assert not any(k.startswith(a["id"] + "|") for k in keys)                # finished items are dropped
