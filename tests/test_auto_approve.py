"""人工审核超时自动通过 (user request 2026-12-07): no review decision within auto_approve_minutes (default 60) -> the
orchestrator approves the proposal with the higher combined total of both reviews (revised the same day: not agent1's
recommendation; BUG-001 would have taken B, 32+36=68 against 34+28=62) and goes on. Not when that proposal judged the
task unrelated to this project's software (ending a task is a person's decision), nor on equal totals with split
recommendations; 0 switches it off. Split reviews are shown side by side with both reasons."""
from datetime import datetime, timedelta

import pytest
import yaml

from orchestrator import machine
from orchestrator.__main__ import run_loop
from orchestrator.config import Home
from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Workflow, auto_approve_minutes
from orchestrator.notify import Notifier, message
from orchestrator.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


def settle(wf, limit=100):
    for _ in range(limit):
        if wf.tick() is None:
            return
    raise AssertionError("pipeline did not settle")


def pending(store, wf, title="长按熄灭"):
    rid = store.create(title=title, description="d", acceptance_criteria=["c"], project="demo-fw")["id"]
    settle(wf)
    assert store.load(rid)["status"] == "pending_approval"
    return rid


def backdate(store, rid, minutes):
    """Pretend the item entered pending_approval `minutes` ago."""
    r = store.load(rid)
    h = next(h for h in reversed(r["history"]) if h["to"] == "pending_approval")
    h["time"] = (datetime.now().astimezone() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    store.save(r)


def test_config_value():
    assert auto_approve_minutes({}) == 60
    assert auto_approve_minutes({"auto_approve_minutes": 0}) == 0
    assert auto_approve_minutes({"auto_approve_minutes": "30"}) == 30
    assert auto_approve_minutes({"auto_approve_minutes": "x"}) == 60


def bug001_reviews(store, rid):
    """BUG-001's real split: agent1 recommends A (34 / 32), agent2 recommends B (28 / 36)."""
    r = store.load(rid)
    r["reviews"] = {"by_agent1": {"recommend": "A", "totals": {"A": 34, "B": 32}, "recommend_reason": "A 改动集中"},
                    "by_agent2": {"recommend": "B", "totals": {"A": 28, "B": 36}, "recommend_reason": "B 覆盖退出路径"}}
    r["consensus"] = False
    store.save(r)


def test_waits_until_due_then_takes_the_higher_combined_total(store):
    ex = FakeExecutor()
    wf = Workflow(store, ex, 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    bug001_reviews(store, rid)
    backdate(store, rid, 59)
    assert wf.tick() is None and store.load(rid)["status"] == "pending_approval"
    assert 0 < wf.next_auto_approve_s() <= 60
    backdate(store, rid, 61)
    assert wf.next_auto_approve_s() == 0
    assert "超时自动通过" in wf.tick()
    r = store.load(rid)
    assert r["status"] == "doc_update" and r["selected_proposal"] == "B" and r["review_comment"] == ""
    h = r["history"][-1]
    assert h["actor"] == "orchestrator"
    assert h["note"] == "超过 60 分钟未审核，自动通过：选定两份评审合计分更高的方案 B（A 62 / B 68 分）"
    assert ex.approved == [rid]
    settle(wf)
    assert store.load(rid)["status"] == "pending_acceptance"
    assert wf.next_auto_approve_s() is None


def test_equal_totals(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    r = store.load(rid)
    r["reviews"] = {"by_agent1": {"recommend": "A", "totals": {"A": 40, "B": 30}},
                    "by_agent2": {"recommend": "A", "totals": {"A": 30, "B": 40}}}
    store.save(r)
    assert machine.auto_pick(store.load(rid)) == ("A", "双方都推荐的方案 A（合计分相同，各 70 分）")
    r["reviews"]["by_agent2"]["recommend"] = "B"                 # equal and split: a person decides
    store.save(r)
    backdate(store, rid, 600)
    info = wf.auto_approve_plan(store.load(rid))
    assert info["side"] is None and info["due"] is None and "合计分相同" in info["reason"]
    assert wf.tick() is None and wf.next_auto_approve_s() is None


def test_not_when_the_chosen_proposal_is_unrelated(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    r = store.load(rid)
    r["design"]["B"]["software_related"] = False                # B has the higher total (fake reviews: 13 / 16)
    store.save(r)
    backdate(store, rid, 600)
    info = wf.auto_approve_plan(store.load(rid))
    assert info["due"] is None and "与软件无关" in info["reason"]
    assert wf.tick() is None and wf.next_auto_approve_s() is None
    assert store.load(rid)["status"] == "pending_approval"
    with pytest.raises(ActionError):
        wf.auto_approve(rid)


def test_switched_off_with_zero(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=0)
    rid = pending(store, wf)
    backdate(store, rid, 600)
    assert wf.auto_approve_plan(store.load(rid)) is None
    assert wf.tick() is None and wf.next_auto_approve_s() is None


def test_a_returned_review_starts_the_clock_again(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    backdate(store, rid, 50)
    wf.return_(rid, "补充按键消抖")
    settle(wf)                                                  # new round, entered pending_approval just now
    assert store.load(rid)["status"] == "pending_approval"
    assert wf.next_auto_approve_s() > 55 * 60


def test_branch_failure_blocks_instead_of_retrying(store):
    class Failing(FakeExecutor):
        def on_approved(self, req):
            raise RuntimeError("worktree 目录被占用")
    wf = Workflow(store, Failing(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    backdate(store, rid, 61)
    wf.tick()
    r = store.load(rid)
    assert r["status"] == "blocked" and r["blocked_from"] == "pending_approval"
    assert "自动通过" in r["block_reason"] and "worktree 目录被占用" in r["block_reason"]


def test_run_once_keeps_waiting_for_the_automatic_approval(store, tmp_path, monkeypatch):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    backdate(store, rid, 59)
    real_now = machine._now
    calls = {"n": 0}

    def clock():                                                # the minute passes after a few polls
        calls["n"] += 1
        return real_now() + (timedelta(minutes=2) if calls["n"] > 3 else timedelta())
    monkeypatch.setattr(machine, "_now", clock)
    out = []
    run_loop(wf, tmp_path / "o.lock", tmp_path / "kick.flag", once=True, interval=0, out=out.append)
    assert store.load(rid)["status"] == "pending_acceptance"
    assert any("自动通过，期间继续等待" in o for o in out) and any("超时自动通过" in o for o in out)


def test_notices(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(store, wf)
    r = store.load(rid)
    text = message(r, "pending_approval", "", auto_minutes=60)
    assert "前未审核，将自动选定两份评审合计分更高的方案 B（A 13 / B 16 分）并继续" in text
    assert "自动选定" not in message(r, "pending_approval", "")            # off: nothing said
    sent = []
    n = Notifier({"webhook": "http://x", "kind": "generic"}, store.events_path.parent / "notify.log",
                 post=lambda url, body, t: sent.append(body) or "ok", background=False, auto_minutes=60)
    store.listeners.append(n)
    backdate(store, rid, 61)
    wf.tick()
    assert sent[-1]["status"] == "auto_approved"
    assert "已自动通过审核" in sent[-1]["text"] and "选定两份评审合计分更高的方案 B" in sent[-1]["text"]
    n.events = {"blocked"}                                      # no review notices wanted: no auto notice either
    sent.clear()
    n(store.load(rid), "pending_approval", "doc_update", "超过 60 分钟未审核，自动通过：选定两份评审合计分更高的方案 B")
    assert sent == []


def test_review_panel_data_and_watchdog_kick(tmp_path):
    from orchestrator import web
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {}, "agents": {}, "auto_approve_minutes": 60}), encoding="utf-8")
    kicks = []
    b = web.Backend(h, kick=lambda home: kicks.append(1) or "kicked")
    st = b.store()
    wf = Workflow(st, FakeExecutor(), 3, auto_approve_minutes=60)
    rid = pending(st, wf)
    d = b.review_data(rid)
    assert d["auto_due"] and "将自动选定两份评审合计分更高的方案 B" in d["auto_approve"]
    assert d["divergence"] is None and d["combined"] == {"A": 13, "B": 16}          # fake reviews agree on B
    bug001_reviews(st, rid)
    d = b.review_data(rid)
    assert [s["reason"] for s in d["divergence"]["sides"]] == ["A 改动集中", "B 覆盖退出路径"]
    assert web.auto_approve_kick(b) == "kicked" and kicks == [1]
    h.config.write_text(yaml.safe_dump({"projects": {}, "agents": {}, "auto_approve_minutes": 0}), encoding="utf-8")
    assert b.review_data(rid)["auto_approve"] == "" and web.auto_approve_kick(b) == ""


def test_divergence_side_by_side(store):
    from orchestrator import report
    wf = Workflow(store, FakeExecutor(), 3)
    rid = pending(store, wf)
    r = store.load(rid)
    assert report.divergence(r) is None and report.divergence_lines(r) == []       # both recommend B
    dims = ("requirement_fit", "architecture", "change_scope", "risk", "testability")
    sc = lambda vals: dict(zip(dims, vals))
    r["reviews"] = {
        "by_agent1": {"recommend": "A", "scores": {"A": sc([7, 7, 8, 6, 7]), "B": sc([7, 7, 6, 6, 6])},
                      "comments": "## 方案 A\n优点……\n\n## 推荐理由\n改动集中，可直接复用现有写法。"},
        "by_agent2": {"recommend": "B", "scores": {"A": sc([6, 5, 7, 5, 5]), "B": sc([8, 7, 6, 7, 8])},
                      "recommend_reason": "B 同时处理预驱使能和异常撤销。"}}
    r["consensus"] = False
    store.save(r)
    d = report.divergence(store.load(rid))
    a1, a2 = d["sides"]
    assert (a1["recommend"], a1["totals"], a1["reason"]) == ("A", {"A": 35, "B": 32}, "改动集中，可直接复用现有写法。")
    assert (a2["recommend"], a2["totals"], a2["reason"]) == ("B", {"A": 28, "B": 36}, "B 同时处理预驱使能和异常撤销。")
    split = [x["label"] for x in d["dims"] if x["split"]]
    assert split == ["可测试性"] and d["combined"] == {"A": 63, "B": 68}
    text = "\n".join(report.divergence_lines(store.load(rid), {"agent1": "Claude Code"}))
    assert "Claude Code 推荐 A（A 35 / B 32）：改动集中" in text and "agent2 推荐 B（A 28 / B 36）：B 同时处理" in text
    assert "分歧维度：可测试性（Claude Code A 7 / B 6，agent2 A 5 / B 8）" in text and "两份评审合计：A 63 / B 68" in text
    assert "评审分歧" in "\n".join(report.review_lines(store.load(rid)))
    notice = message(store.load(rid), "pending_approval", "")
    assert "agent1 推荐 A 的理由：改动集中" in notice and "agent2 推荐 B 的理由：B 同时处理" in notice
    assert "两份评审合计：A 63 / B 68" in notice
