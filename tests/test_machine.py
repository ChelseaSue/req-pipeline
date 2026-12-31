"""State machine tests with the fake executor (step 2 acceptance)."""
import json

import pytest

from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Outcome, Workflow
from orchestrator.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


def make(store, script=None, max_failures=3):
    ex = FakeExecutor(script)
    return Workflow(store, ex, max_failures=max_failures), ex


def new_req(store, title="按键长按 2 秒熄灭 LED"):
    return store.create(title=title, description="d", acceptance_criteria=["长按 2 秒熄灭"], project="demo-fw", merge=True)["id"]


def run_until_idle(wf, limit=100):
    for _ in range(limit):
        if wf.tick() is None:
            return
    raise AssertionError("pipeline did not settle")


def status(store, rid):
    return store.load(rid)["status"]


DESIGN_PATH = ["design_a", "design_b", "review_a", "review_b"]
BUILD_PATH = ["doc_update", "develop", "code_review", "build_check", "unit_verify", "merging"]


# ------------------------------------------------------------------ happy path

def test_happy_path_new_to_done(store):
    wf, ex = make(store)
    rid = new_req(store)
    run_until_idle(wf)
    assert status(store, rid) == "pending_approval"
    assert [s for _, s in ex.calls] == DESIGN_PATH
    r = store.load(rid)
    assert r["design"]["A"]["summary"] and r["design"]["B"]["summary"]
    assert r["consensus"] is True                      # both fake reviews recommend B

    wf.approve(rid, "B", "同意")
    assert ex.approved == [rid] and store.load(rid)["worktree"] == f"fake-wt/{rid}"
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "pending_acceptance"                # merged: a person accepts it
    assert [s for _, s in ex.calls] == DESIGN_PATH + BUILD_PATH
    assert ex.commits == [(rid, "doc_update"), (rid, "develop"), (rid, "unit_verify")]
    assert r["changed_modules"] == ["button"] and r["selected_proposal"] == "B"
    assert [h["to"] for h in r["history"]] == ["new"] + DESIGN_PATH + ["pending_approval"] + BUILD_PATH + ["pending_acceptance"]
    assert len(r["runs"]) == len(DESIGN_PATH + BUILD_PATH)
    wf.accept(rid, "验收通过")
    assert status(store, rid) == "done" and store.load(rid)["history"][-1]["note"].startswith("验收通过，关闭任务：验收通过；（假）已删除临时分支")


def test_consensus_false_when_recommendations_differ(store):
    wf, _ = make(store, {"review_b": [Outcome("ok", {"scores": {}, "recommend": "A", "comments": ""})]})
    rid = new_req(store)
    run_until_idle(wf)
    assert status(store, rid) == "pending_approval" and store.load(rid)["consensus"] is False


# ------------------------------------------------------------------ failure counters

def _to_build(store, wf):
    rid = new_req(store)
    run_until_idle(wf)
    wf.approve(rid, "A")
    return rid


@pytest.mark.parametrize("step,counter", [("code_review", "review_fail"), ("build_check", "build_fail"), ("unit_verify", "unit_verify_fail")])
def test_three_failures_go_back_fourth_blocks(store, step, counter):
    wf, ex = make(store, {step: ["fail"] * 4})
    rid = _to_build(store, wf)
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "blocked" and r["counters"][counter] == 4
    assert "第 4 次失败" in r["block_reason"]
    assert [s for _, s in ex.calls].count("develop") == 4      # initial + 3 reworks
    assert r["feedback"]["from"] == step and r["feedback"]["count"] == 4


def test_failure_then_success_carries_feedback_and_clears_it(store):
    wf, ex = make(store, {"build_check": [Outcome("fail", message="error: 'x' undeclared")]})
    rid = _to_build(store, wf)
    for _ in range(4):                                   # doc_update, develop, code_review, build_check(fail) -> develop
        wf.tick()
    r = store.load(rid)
    assert r["status"] == "develop" and r["feedback"]["detail"] == "error: 'x' undeclared"
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "pending_acceptance" and r["feedback"] is None and r["counters"]["build_fail"] == 1


def test_unit_verify_failure_records_defect_and_deviation(store):
    fail = Outcome("fail", {"design_deviation": "SWDD 多了一个状态"}, message="2 个用例失败")
    wf, _ = make(store, {"unit_verify": [fail]})
    rid = _to_build(store, wf)
    for _ in range(5):                                   # doc_update, develop, code_review, build_check, unit_verify(fail) -> develop
        wf.tick()
    r = store.load(rid)
    assert r["status"] == "develop"
    assert r["defect_report"] == "2 个用例失败" and r["design_deviation"] == "SWDD 多了一个状态"


def test_merge_conflict_goes_back_without_counting(store):
    wf, ex = make(store, {"merging": [Outcome("conflict", {"files": ["src/button/button.c"]}, "rebase 冲突")]})
    rid = _to_build(store, wf)
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "pending_acceptance"
    assert r["counters"] == {"review_fail": 0, "build_fail": 0, "unit_verify_fail": 0}
    assert [s for _, s in ex.calls].count("merging") == 2


# ------------------------------------------------------------------ agent errors / timeouts

@pytest.mark.parametrize("kind,word", [("agent_error", "调用失败"), ("timeout", "超时")])
def test_agent_error_and_timeout_block_without_counting(store, kind, word):
    wf, _ = make(store, {"develop": [kind]})
    rid = _to_build(store, wf)
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "blocked" and word in r["block_reason"]
    assert r["counters"] == {"review_fail": 0, "build_fail": 0, "unit_verify_fail": 0}


def test_executor_exception_blocks_instead_of_crashing(store):
    wf, _ = make(store, {"design_b": [RuntimeError("boom")]})
    rid = new_req(store)
    run_until_idle(wf)
    assert status(store, rid) == "blocked" and "boom" in store.load(rid)["block_reason"]


def test_commit_failure_blocks(store):
    wf, ex = make(store)
    ex.after_step_ok = lambda step, req: (_ for _ in ()).throw(OSError("git commit failed"))
    rid = _to_build(store, wf)
    run_until_idle(wf)
    r = store.load(rid)
    assert r["status"] == "blocked" and "git commit failed" in r["block_reason"]


# ------------------------------------------------------------------ human actions

def test_return_restarts_design_with_next_round(store):
    wf, ex = make(store)
    rid = new_req(store)
    run_until_idle(wf)
    wf.return_(rid, "方案都没考虑掉电保存")
    r = store.load(rid)
    assert r["status"] == "design_a" and r["design"] == {"round": 2} and r["reviews"] == {}
    assert r["previous_rounds"][0]["round"] == 1 and r["previous_rounds"][0]["design"]["A"]
    assert r["review_comment"] == "方案都没考虑掉电保存"
    run_until_idle(wf)
    assert status(store, rid) == "pending_approval" and store.load(rid)["design"]["round"] == 2


def test_return_needs_comment(store):
    wf, _ = make(store)
    rid = new_req(store)
    run_until_idle(wf)
    with pytest.raises(ActionError):
        wf.return_(rid, "  ")


def test_reject(store):
    wf, ex = make(store)
    rid = new_req(store)
    run_until_idle(wf)
    wf.reject(rid, "不做了")
    assert status(store, rid) == "rejected" and ex.approved == []


def test_actions_in_wrong_state_are_refused(store):
    wf, _ = make(store)
    rid = new_req(store)
    with pytest.raises(ActionError):
        wf.approve(rid, "A")
    with pytest.raises(ActionError):
        wf.resume(rid, "develop")
    run_until_idle(wf)
    with pytest.raises(ActionError):
        wf.approve(rid, "C")
    with pytest.raises(ActionError):
        wf.step(rid)                                     # pending_approval is not automatic


def test_approve_keeps_pending_if_worktree_creation_fails(store):
    wf, ex = make(store)
    ex.on_approved = lambda req: (_ for _ in ()).throw(OSError("worktree exists"))
    rid = new_req(store)
    run_until_idle(wf)
    with pytest.raises(OSError):
        wf.approve(rid, "A")
    assert status(store, rid) == "pending_approval"


def test_resume_from_blocked(store):
    wf, _ = make(store, {"build_check": ["fail"] * 4})
    rid = _to_build(store, wf)
    run_until_idle(wf)
    with pytest.raises(ActionError):
        wf.resume(rid, "done")
    wf.resume(rid, "develop", "手工修好了编译环境", reset_counters=True)
    r = store.load(rid)
    assert r["status"] == "develop" and r["counters"]["build_fail"] == 0 and r["block_reason"] == ""
    run_until_idle(wf)
    assert status(store, rid) == "pending_acceptance"


# ------------------------------------------------------------------ queue and storage

def test_waiting_for_a_person_lets_the_queue_go_on(store):
    """User rule 2026-12-07: only automatic steps hold the slot; a review lets the next item run its design."""
    wf, ex = make(store)
    r1, r2 = new_req(store, "需求一"), new_req(store, "需求二")
    run_until_idle(wf)
    assert status(store, r1) == "pending_approval" and status(store, r2) == "pending_approval"
    wf.approve(r1, "A")
    run_until_idle(wf)
    assert status(store, r1) == "pending_acceptance" and status(store, r2) == "pending_approval"
    assert {rid for rid, _ in ex.calls} == {r1, r2}


def test_blocked_requirement_lets_the_queue_go_on(store):
    wf, _ = make(store, {"design_a": ["timeout"]})
    r1, r2 = new_req(store), new_req(store)
    run_until_idle(wf)
    assert status(store, r1) == "blocked" and status(store, r2) == "pending_approval"


def test_ids_history_and_events(store, tmp_path):
    a, b = new_req(store), new_req(store)
    assert (a, b) == ("REQ-001", "REQ-002")
    wf, _ = make(store)
    run_until_idle(wf)
    events = [json.loads(l) for l in (tmp_path / "runs" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["to"] == "new" and events[-1] == {**events[-1], "id": "REQ-002", "to": "pending_approval"}
    assert not list((tmp_path / "requirements").glob("*.tmp"))       # atomic writes leave no temp files


def test_step_runs_exactly_one_step(store):
    wf, ex = make(store)
    rid = new_req(store)
    wf.tick()                                           # new -> design_a (no agent call)
    assert ex.calls == []
    wf.step(rid)
    assert ex.calls == [(rid, "design_a")] and status(store, rid) == "design_b"


# ------------------------------------------------------------------ abandon (step 3)
def test_abandon_only_from_blocked(store):
    wf, ex = make(store, {"design_a": ["agent_error"]})
    rid = new_req(store)
    with pytest.raises(ActionError):
        wf.abandon(rid, "x")                       # still queued
    run_until_idle(wf)
    assert status(store, rid) == "blocked"
    wf.abandon(rid, "不做了")
    req = store.load(rid)
    assert req["status"] == "rejected" and ex.abandoned == [rid] and req["block_reason"] == ""
    assert "不做了" in req["history"][-1]["note"]


# ------------------------------------------------------------------ rewind (debugging, step 4)
def test_rewind_to_earlier_step(store):
    wf, ex = make(store, {"unit_verify": ["agent_error"]})
    rid = new_req(store)
    run_until_idle(wf)
    wf.approve(rid, "A")
    run_until_idle(wf)
    assert status(store, rid) == "blocked"
    wf.rewind(rid, "doc_update", "改了提示词")
    req = store.load(rid)
    assert req["status"] == "doc_update" and req["block_reason"] == "" and "改了提示词" in req["history"][-1]["note"]
    with pytest.raises(ActionError):
        wf.rewind(rid, "pending_approval")


def test_blocked_step_skips_entries_that_only_annotate_a_blocked_item(store):
    """Lesson 39: a blocked -> blocked note (BUG-001's branch rename) must not hide where the item stopped."""
    from orchestrator.machine import blocked_step
    wf, _ = make(store, {"merging": [Outcome("blocked", message="合并没有完成")]})
    rid = _to_build(store, wf)
    run_until_idle(wf)
    req = store.load(rid)
    assert req["status"] == "blocked" and req["blocked_from"] == "merging" and blocked_step(req) == "merging"
    store.transition(req, "blocked", "human", "临时分支改名")
    assert blocked_step(store.load(rid)) == "merging"
    old = {k: v for k, v in store.load(rid).items() if k != "blocked_from"}    # blocked before the field existed
    assert blocked_step(old) == "merging" and blocked_step({"history": []}) == ""
    wf.resume(rid)                                     # no target given: back to the state it stopped in
    req = store.load(rid)
    assert req["status"] == "merging" and "blocked_from" not in req
