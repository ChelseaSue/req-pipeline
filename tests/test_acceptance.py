"""人工验收 (user request 2026-12-07): after the merge an item waits in pending_acceptance; a person accepts it (done)
or reopens it with a description of the problem. Reopening keeps the merged change (no revert) and the item is
analysed again on top of it. Waiting for acceptance does not hold the processing slot."""
from datetime import date

import pytest

from orchestrator import gitops, stats
from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Workflow
from orchestrator.notify import message
from orchestrator.store import Store
from tests.test_gitops import TARGET, repo, sh  # noqa: F401  (fixture reuse)
from tests.test_steps import code_edit, doc_edit, env, to_approval, uv_edit  # noqa: F401


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


def new_req(store, title="长按熄灭"):
    return store.create(title=title, description="d", acceptance_criteria=["c"], project="demo-fw", merge=True)["id"]


def settle(wf, limit=100):
    for _ in range(limit):
        if wf.tick() is None:
            return
    raise AssertionError("pipeline did not settle")


def merged(store, wf):
    rid = new_req(store)
    settle(wf)
    wf.approve(rid, "B")
    settle(wf)
    assert store.load(rid)["status"] == "pending_acceptance"
    return rid


def test_accept_closes_and_keeps_the_unpushed_mark(store):
    wf = Workflow(store, FakeExecutor(), 3)
    rid = merged(store, wf)
    r = store.load(rid)
    r["push_pending"] = True
    store.save(r)
    wf.accept(rid, "台架上验过")
    r = store.load(rid)
    assert r["status"] == "done" and r["push_pending"] and r["acceptance_comment"] == "台架上验过"
    assert r["history"][-1]["note"] == "验收通过，关闭任务：台架上验过；未推送：临时分支保留，重新推送成功后删除" and r["history"][-1]["actor"] == "human"
    with pytest.raises(ActionError):
        wf.accept(rid)                                                      # only from pending_acceptance


def test_reopen_needs_a_comment_and_a_finished_push(store):
    wf = Workflow(store, FakeExecutor(), 3)
    rid = merged(store, wf)
    with pytest.raises(ActionError, match="验收意见"):
        wf.reopen(rid, "  ")
    r = store.load(rid)
    r["push_pending"] = True
    store.save(r)
    with pytest.raises(ActionError, match="重新推送"):
        wf.reopen(rid, "长按 2 秒没有熄灭")
    assert store.load(rid)["status"] == "pending_acceptance"


def test_reopen_archives_the_delivery_and_starts_a_new_analysis(store):
    ex = FakeExecutor()
    wf = Workflow(store, ex, 3)
    rid = merged(store, wf)
    r = store.load(rid)
    r["target_branch"], r["artifacts"] = "develop", {"merge_commit": "abc123def4567890", "changed_files": ["src/button.c"]}
    store.save(r)
    wf.reopen(rid, "长按 2 秒没有熄灭")
    r = store.load(rid)
    assert r["status"] == "new" and r["history"][-1]["note"] == "验收退回，重新分析：长按 2 秒没有熄灭"
    prev = r["previous_rounds"][-1]
    assert prev["round"] == 1 and prev["selected_proposal"] == "B" and prev["comment"] == "长按 2 秒没有熄灭"
    assert prev["after_merge"]["merge_commit"] == "abc123def4567890" and prev["after_merge"]["target_branch"] == "develop"
    assert r["deliveries"][0]["changed_files"] == ["src/button.c"] and r["deliveries"][0]["reopened"] == "长按 2 秒没有熄灭"
    assert r["design"] == {"round": 2} and r["reviews"] == {} and r["selected_proposal"] is None
    assert r["target_branch"] is None and r["worktree"] is None and r["artifacts"] == {} and r["outputs"] == {}
    assert r["review_comment"] == "长按 2 秒没有熄灭" and all(v == 0 for v in r["counters"].values())
    n = len(ex.calls)
    settle(wf)
    assert [s for _, s in ex.calls[n:]][0] == "design_a" and store.load(rid)["status"] == "pending_approval"


def test_waiting_for_acceptance_does_not_hold_the_slot(store):
    wf = Workflow(store, FakeExecutor(), 3)
    r1 = merged(store, wf)
    r2 = new_req(store, "第二个任务")
    settle(wf)
    assert store.load(r1)["status"] == "pending_acceptance" and store.load(r2)["status"] == "pending_approval"
    assert wf.active() is None                          # waiting for a review holds nothing either


def test_only_accept_reopen_or_repush_while_waiting(store):
    wf = Workflow(store, FakeExecutor(), 3)
    rid = merged(store, wf)
    for act in (lambda: wf.pause(rid), lambda: wf.cancel(rid), lambda: wf.restart(rid)):
        with pytest.raises(ActionError):
            act()
    with pytest.raises(ActionError, match="已经推送过了"):
        wf.repush(rid)                                                      # allowed here, nothing to push
    assert store.load(rid)["status"] == "pending_acceptance"


def test_reopened_round_designs_on_top_of_the_merged_change(env, repo):
    h, cfg, store, wf, runner, rid = env
    runner.results["doc_update"] = lambda wd: doc_edit(wd)
    runner.results["develop"] = lambda wd: code_edit(wd)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd)
    to_approval(wf)
    wf.approve(rid, "B")
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    merge = req["artifacts"]["merge_commit"]
    assert gitops.rev(repo, TARGET) == merge
    wf.reopen(rid, "短按时 LED 也熄灭了")
    n = len(runner.calls)
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_approval" and req["design"]["round"] == 2
    assert req["design"]["base_commit"] == merge                            # the snapshot contains the merged change
    p_a, p_b = runner.calls[n]["prompt"], runner.calls[n + 1]["prompt"]
    for p in (p_a, p_b):                                                    # both start from the merged proposal (B)
        assert "上一轮已经合入，验收时发现了问题" in p and merge[:12] in p and "短按时 LED 也熄灭了" in p
        assert "方案乙" in p and "src/button/button.c" in p
    assert gitops.rev(repo, TARGET) == merge                                # nothing reverted
    runner.results["develop"] = lambda wd: code_edit(wd, "int button(void) { return 3; }\n")
    wf.approve(rid, "A")
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert gitops.is_ancestor(repo, merge, TARGET) and req["artifacts"]["merge_commit"] != merge
    assert req["feature_branch"] and len(req["deliveries"]) == 1
    wf.accept(rid)
    assert store.load(rid)["status"] == "done"


# ------------------------------------------------------------------ 统计 / 通知
def h(t, frm, to, actor="orchestrator", note=""):
    return {"time": f"2026-12-05T{t}:00+08:00", "actor": actor, "from": frm, "to": to, "note": note}


def accepted_after_one_reopen():
    hist = [h("10:00", None, "new"), h("10:01", "new", "merging"),
            h("10:02", "merging", "pending_acceptance", note="已合并到 develop（abc）"),
            h("11:02", "pending_acceptance", "new", "human", "验收退回，重新分析：短按也熄灭"),
            h("11:03", "new", "merging"),
            h("11:04", "merging", "pending_acceptance", note="已在本地合并到 develop（def），未推送到远程：连不上"),
            h("11:30", "pending_acceptance", "pending_acceptance", "human", "重新推送：已推送"),
            h("12:04", "pending_acceptance", "done", "human", "验收通过，关闭任务")]
    return {"id": "REQ-1", "title": "t", "project": "demo", "kind": "requirement", "created_at": hist[0]["time"],
            "status": "done", "history": hist, "runs": [], "outputs": {}}


def test_stats_count_the_acceptance_wait_and_the_reopen():
    r = accepted_after_one_reopen()
    ints = stats.interruptions(r)
    assert [(e["kind"], e["step"]) for e in ints] == [("失败返工", "pending_acceptance"), ("推送失败", "merging")]
    assert ints[0]["handlings"] == [] and [x["action"] for x in ints[1]["handlings"]] == ["重新推送"]
    t = stats.task_summary(r)
    assert t["waits"]["pending_acceptance"] == (60 + 60) * 60                # 10:02-11:02 and 11:04-12:04
    assert t["steps"]["pending_acceptance"]["seconds"] == 120 * 60 and len(t["steps"]["pending_acceptance"]["segments"]) == 3
    assert t["auto_s"] == 0 and t["end"].hour == 12                          # closed when accepted
    o = stats.overall([r], date(2026, 12, 5), date(2026, 12, 5))
    row = next(s for s in o["steps"] if s["key"] == "pending_acceptance")
    assert row["label"] == "人工验收等待" and row["avg_s"] == 120 * 60
    assert o["interrupts"] == 2 and o["human_interrupts"] == 1               # 验收退回 counts as 失败返工
    waiting = {**r, "status": "pending_acceptance", "history": r["history"][:3]}
    assert stats.task_summary(waiting) is None                               # not finished yet


def test_notification_tells_how_to_accept():
    req = {"id": "REQ-9", "title": "长按熄灭", "artifacts": {"merge_commit": "abcdef123456"}, "target_branch": "develop",
           "changed_modules": ["button"], "design": {}, "reviews": {}}
    m = message(req, "pending_acceptance", "")
    assert m.startswith("[req-pipeline] REQ-9 长按熄灭：已合入，待验收")
    assert "已合并到 develop（abcdef12）" in m and "button" in m and "REQ-9 验收通过" in m
    assert "重新推送：已推送" in message(req, "pending_acceptance", "重新推送：已推送")
    assert message(req, "done", "验收通过，关闭任务").endswith("验收通过，关闭任务")
