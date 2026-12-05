"""UI v4 数据统计: durations and 任务中断次数 (orchestrator/stats.py), with the samples of 走查 5:
pause -> continue, cancel after blocked, failures over the limit, re-push that succeeded."""
from datetime import date

from orchestrator import stats


def h(t, frm, to, actor="orchestrator", note=""):
    return {"time": f"2026-12-05T{t}:00+08:00", "actor": actor, "from": frm, "to": to, "note": note}


def run(step, a, b, outcome="ok", message=""):
    return {"step": step, "outcome": outcome, "message": message,
            "started_at": f"2026-12-05T{a}:00+08:00", "ended_at": f"2026-12-05T{b}:00+08:00"}


def item(rid, history, runs, status=None, **kw):
    return {"id": rid, "title": rid, "project": "demo", "kind": "requirement", "created_at": history[0]["time"],
            "status": status or history[-1]["to"], "history": history, "runs": runs, "outputs": {}, **kw}


def paused_and_continued():
    hist = [h("10:00", None, "new"), h("10:01", "new", "design_a"), h("10:05", "design_a", "paused", "human", "暂停"),
            h("10:09", "paused", "new", "human", "继续"), h("10:10", "new", "design_a"), h("10:20", "design_a", "done")]
    runs = [run("design_a", "10:01", "10:05", "stopped"), run("design_a", "10:10", "10:20")]
    return item("REQ-1", hist, runs)


def cancelled_after_blocked():
    hist = [h("10:00", None, "new"), h("10:01", "new", "develop"), h("10:11", "develop", "blocked", note="develop 超时：…"),
            h("10:20", "blocked", "cancelled", "human", "取消")]
    return item("REQ-2", hist, [run("develop", "10:01", "10:11", "timeout")])


def failed_over_the_limit():
    hist = [h("10:00", None, "new"), h("10:01", "new", "develop")]
    runs, t = [], 1
    for i in range(4):
        hist.append(h(f"10:{t + 1:02d}", "develop", "build_check"))
        runs.append(run("build_check", f"10:{t + 1:02d}", f"10:{t + 2:02d}", "fail", "编译失败（退出码 2）"))
        hist.append(h(f"10:{t + 2:02d}", "build_check", "develop" if i < 3 else "blocked",
                      note="" if i < 3 else "build_check 第 4 次失败，超过 3 次上限"))
        t += 2
    hist.append(h("10:30", "blocked", "rejected", "human", "放弃"))
    return item("REQ-3", hist, runs)


def repushed():
    hist = [h("10:00", None, "new"), h("10:01", "new", "merging"),
            h("10:02", "merging", "done", note="已在本地合并到 develop（abc），未推送到远程：develop：连不上"),
            h("11:00", "done", "done", "human", "重新推送：已推送")]
    r = item("REQ-4", hist, [run("merging", "10:01", "10:02")])
    r["outputs"] = {"merging": {"push_problems": ["develop：连不上"]}}
    return r


def test_samples_count_each_interruption_once_with_its_handlings():
    p = stats.interruptions(paused_and_continued())
    assert [(e["kind"], e["step"]) for e in p] == [("人为中断", "design_a")]
    assert [x["action"] for x in p[0]["handlings"]] == ["继续"]

    c = stats.interruptions(cancelled_after_blocked())
    assert [(e["kind"], e["step"], e["reason"]) for e in c] == [("阻塞", "develop", "超时")]
    assert [x["action"] for x in c[0]["handlings"]] == ["取消"]          # not a second interruption

    f = stats.interruptions(failed_over_the_limit())
    assert [e["kind"] for e in f] == ["失败返工"] * 3 + ["阻塞"]          # the 4th failure blocks: counted once
    assert f[-1]["reason"] == "失败超过上限" and [x["action"] for x in f[-1]["handlings"]] == ["放弃"]

    r = stats.interruptions(repushed())
    assert [(e["kind"], e["step"]) for e in r] == [("推送失败", "merging")]
    assert [x["action"] for x in r[0]["handlings"]] == ["重新推送"]
    assert stats.end_time(repushed()).hour == 10                        # the re-push keeps the first end time


def test_blocked_notes_and_routine_review_are_not_interruptions():
    hist = [h("10:00", None, "new"), h("10:01", "new", "pending_approval"),
            h("10:05", "pending_approval", "design_a", "human", "退回修改"),
            h("10:06", "design_a", "blocked", note="design_a 调用失败：quota"),
            h("10:07", "blocked", "blocked", "human", "临时分支改名"),
            h("10:08", "blocked", "design_a", "human", "人工处理后恢复"), h("10:09", "design_a", "done")]
    ints = stats.interruptions(item("REQ-5", hist, [run("design_a", "10:05", "10:06", "agent_error", "quota exceeded")]))
    assert [(e["kind"], e["reason"]) for e in ints] == [("阻塞", "额度用完")]
    assert [x["action"] for x in ints[0]["handlings"]] == ["处理", "恢复"]


def test_queued_pause_is_a_flow_level_event():
    hist = [h("10:00", None, "new"), h("10:01", "new", "paused", "human"), h("10:02", "paused", "new", "human"),
            h("10:03", "new", "design_a"), h("10:04", "design_a", "done")]
    r = stats.overall([item("REQ-6", hist, [])])
    assert r["interrupt_steps"][-1]["key"] == "flow" and r["interrupt_steps"][-1]["total"] == 1


def test_overall_durations_and_counts():
    reqs = [paused_and_continued(), cancelled_after_blocked(), failed_over_the_limit(), repushed()]
    r = stats.overall(reqs, date(2026, 12, 5), date(2026, 12, 5))
    assert r["count"] == 4
    assert r["interrupts"] == 1 + 1 + 4 + 1 and r["human_interrupts"] == 7 - 3 and r["interrupted_tasks"] == 4
    design = next(s for s in r["steps"] if s["key"] == "design_a")
    assert design["n"] == 1 and design["avg_s"] == 14 * 60                # stopped run (4 min) + redo (10 min)
    build = next(s for s in r["steps"] if s["key"] == "build_check")
    assert build["n"] == 1 and build["avg_s"] == 4 * 60
    t = next(x for x in r["tasks"] if x["id"] == "REQ-1")
    assert t["total_s"] == 20 * 60 and t["waits"]["paused"] == 4 * 60
    assert stats.overall(reqs, date(2026, 12, 6), date(2026, 12, 6))["count"] == 0
    assert stats.overall(reqs, end_status="rejected")["count"] == 1
    assert [d["kind"] for d in stats.drill(r, "build_check")] == ["失败返工"] * 3 + ["阻塞"]


def test_p90_and_texts():
    assert stats.p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == 9 and stats.p90([5]) == 5
    assert stats.duration_text(78 * 60) == "1 小时 18 分" and stats.duration_text(50 * 60) == "50 分钟"
    assert stats.minutes(None) == "—"


def test_items_in_progress_are_not_in_the_sample():
    hist = [h("10:00", None, "new"), h("10:01", "new", "develop")]
    assert stats.overall([item("REQ-7", hist, [])])["count"] == 0
