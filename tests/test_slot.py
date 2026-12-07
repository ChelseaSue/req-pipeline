"""处理位置 (user rule 2026-12-07): only an item in an automatic step holds the pipeline. Waiting for a person
(review, blocked) lets the queue go on; an item approved / resumed while another one runs waits first in the queue
(resume_to) until that one reaches a waiting point: the running item is not interrupted."""
from datetime import datetime, timedelta

import pytest

from orchestrator import webdata
from orchestrator.__main__ import run_loop
from orchestrator.fake import FakeExecutor
from orchestrator.machine import Workflow
from orchestrator.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


def new(store, title):
    return store.create(title=title, description="d", acceptance_criteria=["c"], project="demo-fw")["id"]


def st(store, rid):
    return store.load(rid)["status"]


def settle(wf, limit=200):
    for _ in range(limit):
        if wf.tick() is None:
            return
    raise AssertionError("pipeline did not settle")


def tick_until(wf, store, rid, status, limit=50):
    for _ in range(limit):
        if st(store, rid) == status:
            return
        wf.tick()
    raise AssertionError(f"{rid} never reached {status}")


def test_review_lets_the_next_item_design(store):
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2 = new(store, "一"), new(store, "二")
    tick_until(wf, store, r1, "pending_approval")
    assert st(store, r2) == "new" and wf.active() is None
    wf.tick()
    assert st(store, r2) == "design_a" and wf.active()["id"] == r2


def test_approved_while_another_runs_waits_first_in_line(store):
    ex = FakeExecutor()
    wf = Workflow(store, ex, 3)
    r1, r2 = new(store, "一"), new(store, "二")
    tick_until(wf, store, r1, "pending_approval")
    tick_until(wf, store, r2, "design_b")
    r3 = new(store, "三")
    wf.approve(r1, "A")
    r = store.load(r1)
    assert r["status"] == "new" and r["resume_to"] == "doc_update" and r["worktree"] and ex.approved == [r1]
    assert f"当前在处理 {r2}，它走到等待点后接着从 doc_update 继续" in r["history"][-1]["note"]
    assert webdata.status_text(r) == "排队中 · 等待继续：" + webdata.label("doc_update")
    assert webdata.where(r) == "doc_update"
    wf.tick()
    assert st(store, r2) == "review_a" and st(store, r1) == "new"       # r2 is not interrupted
    tick_until(wf, store, r2, "pending_approval")
    wf.tick()
    assert st(store, r1) == "doc_update" and st(store, r3) == "new"     # ahead of the new item r3
    assert "resume_to" not in store.load(r1)


def test_approved_with_nothing_running_goes_on_at_once(store):
    wf = Workflow(store, FakeExecutor(), 3)
    rid = new(store, "一")
    settle(wf)
    wf.approve(rid, "B")
    assert st(store, rid) == "doc_update"


def test_blocked_lets_the_queue_go_on_and_resume_waits(store):
    class Flaky(FakeExecutor):
        def __init__(self):
            super().__init__()
            self.fail_once = True

        def run_step(self, step, req):
            if step == "design_a" and self.fail_once:
                self.fail_once = False
                from orchestrator.machine import Outcome
                return Outcome("timeout", message="超时")
            return super().run_step(step, req)
    wf = Workflow(store, Flaky(), 3)
    r1, r2 = new(store, "一"), new(store, "二")
    wf.tick(); wf.tick()
    assert st(store, r1) == "blocked"
    wf.tick()
    assert st(store, r2) == "design_a"
    wf.resume(r1, note="网络恢复了")
    r = store.load(r1)
    assert r["status"] == "new" and r["resume_to"] == "design_a"
    tick_until(wf, store, r2, "pending_approval")
    wf.tick()
    assert st(store, r1) == "design_a"


def test_overdue_review_of_a_waiting_item_is_approved_and_queued(store):
    wf = Workflow(store, FakeExecutor(), 3, auto_approve_minutes=60)
    r1, r2 = new(store, "一"), new(store, "二")
    tick_until(wf, store, r1, "pending_approval")
    tick_until(wf, store, r2, "design_b")
    r = store.load(r1)
    r["history"][-1]["time"] = (datetime.now().astimezone() - timedelta(minutes=61)).isoformat(timespec="seconds")
    store.save(r)
    assert wf.next_auto_approve_s() == 0
    assert "超时自动通过" in wf.tick()
    r = store.load(r1)
    assert r["status"] == "new" and r["resume_to"] == "doc_update" and r["selected_proposal"] == "B"
    assert st(store, r2) == "design_b"


def test_pausing_a_waiting_item_keeps_its_place(store):
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2 = new(store, "一"), new(store, "二")
    tick_until(wf, store, r1, "pending_approval")
    tick_until(wf, store, r2, "design_b")
    wf.approve(r1, "A")
    wf.pause(r1)
    r = store.load(r1)
    assert r["status"] == "paused" and r["paused_from"] == "doc_update" and "resume_to" not in r
    assert wf.continue_(r1) is False
    assert store.load(r1)["resume_to"] == "doc_update"


def test_run_once_interleaves_and_finishes_both(store, tmp_path):
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2 = new(store, "一"), new(store, "二")
    run_loop(wf, tmp_path / "o.lock", tmp_path / "kick.flag", once=True, interval=0, out=lambda s: None)
    assert st(store, r1) == st(store, r2) == "pending_approval"            # both designs ran while r1 waited
    wf.approve(r1, "A"); wf.approve(r2, "B")
    run_loop(wf, tmp_path / "o.lock", tmp_path / "kick.flag", once=True, interval=0, out=lambda s: None)
    assert st(store, r1) == st(store, r2) == "pending_acceptance"


def test_page_says_when_an_approved_item_waits(tmp_path):
    import yaml
    from orchestrator import web
    from orchestrator.config import Home
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {}, "agents": {}, "auto_approve_minutes": 0}), encoding="utf-8")
    b = web.Backend(h, kick=lambda home: "kicked")
    s = b.store()
    wf = Workflow(s, FakeExecutor(), 3)
    r1, r2 = new(s, "一"), new(s, "二")
    tick_until(wf, s, r1, "pending_approval")
    tick_until(wf, s, r2, "design_b")
    b.workflow = lambda: Workflow(b.store(), FakeExecutor(), 3)          # no real git in this test
    msg = b.decide(r1, "approve", selected="A")
    assert msg.startswith("已通过，选定方案 A；当前在处理 " + r2) and "走到等待点" in msg and msg.endswith("kicked")


def test_a_waiting_item_is_edited_only_after_a_pause(store):
    from orchestrator.machine import ActionError
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2 = new(store, "一"), new(store, "二")
    tick_until(wf, store, r1, "pending_approval")
    tick_until(wf, store, r2, "design_b")
    wf.approve(r1, "A")
    with pytest.raises(ActionError, match="先暂停"):
        wf.edit(r1, {"title": "改"})
    wf.pause(r1)
    wf.edit(r1, {"title": "改"})
    assert wf.continue_(r1) is True                     # changed information: starts over


def test_items_back_in_the_queue_go_by_creation_time(store):
    """User rule 2026-12-07 (revised): several items back in the queue are taken by when they were first created,
    not by why or when they came back; all of them before items that never started."""
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2, r3 = new(store, "一"), new(store, "二"), new(store, "三")
    tick_until(wf, store, r1, "pending_approval")
    tick_until(wf, store, r2, "pending_approval")
    tick_until(wf, store, r3, "design_b")
    r4 = new(store, "四")
    wf.approve(r2, "A")                                  # approved first, but created after r1
    wf.return_(r1, "补充消抖")                           # returned later: back to design_a
    assert store.load(r1)["resume_to"] == "design_a" and store.load(r2)["resume_to"] == "doc_update"
    tick_until(wf, store, r3, "pending_approval")
    wf.tick()
    assert st(store, r1) == "design_a" and st(store, r2) == "new" and st(store, r4) == "new"
    tick_until(wf, store, r1, "pending_approval")
    wf.tick()
    assert st(store, r2) == "doc_update" and st(store, r4) == "new"   # r4 never started: after both


def test_items_back_in_the_queue_go_before_never_started_older_ones(store):
    wf = Workflow(store, FakeExecutor(), 3)
    r1, r2, r3 = new(store, "一"), new(store, "二"), new(store, "三")
    wf.pause(r1)                                         # r1 is the oldest but never starts
    tick_until(wf, store, r2, "pending_approval")
    tick_until(wf, store, r3, "design_b")
    wf.continue_(r1)
    wf.return_(r2, "补充消抖")                           # r2 comes back while r3 runs
    tick_until(wf, store, r3, "pending_approval")
    wf.tick()
    assert st(store, r2) == "design_a" and st(store, r1) == "new"
