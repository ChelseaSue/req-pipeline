"""数据统计 of the 集成 board (orchestrator/stats_integrate.py, user request 2027-01-02): steps, waits and interruptions read
from the status history of integration tasks."""
from datetime import date

from orchestrator import stats
from orchestrator.stats_integrate import BOARD, summary


def task(*steps, tid="IN-001", **kw):
    """steps: (minute, status, actor / note ...) from 2026-12-05 10:00 on, the first one after the draft."""
    hist, frm = [{"time": "2026-12-05T09:00:00+08:00", "actor": "human", "from": None, "to": "draft", "note": "新建"}], "draft"
    for minute, to, *note in steps:
        hist.append({"time": f"2026-12-05T{10 + minute // 60:02d}:{minute % 60:02d}:00+08:00", "actor": "orchestrator",
                     "from": frm, "to": to, "note": note[0] if note else ""})
        frm = to
    return {"id": tid, "title": tid, "project": "demo", "status": frm, "history": hist, "runs": [], "results": {},
            "settings": {}, "created_at": hist[0]["time"], **kw}


START = [(0, "queued"), (2, "merging"), (3, "merging", "已合并 featA"), (4, "build_check"), (9, "code_review"), (19, "gen_it")]
END = [(60, "release_build"), (65, "gen_docs"), (70, "pending_confirm"), (100, "queued", "确认：合入目标分支、打标签、推送"),
       (101, "finalizing"), (102, "done", "已合入 main 并打标签 V1，已推送到 origin")]
REVIEWED = {"results": {"review": {"rounds": [{"passed": True}]}}}


def events(t):
    return [(e["step"], e["kind"], e["reason"], [x["action"] for x in e["handlings"]]) for e in summary(t)["interruptions"]]


def test_a_task_without_trouble():
    s = summary(task(*START, *END, **REVIEWED))
    assert s["total_s"] == 102 * 60 and s["interruptions"] == [] and not s["skipped"]       # from 提交入队, not from the draft
    assert len(s["steps"]["merging"]["segments"]) == 1 and s["steps"]["merging"]["seconds"] == 120      # two branches, one stretch
    assert s["steps"]["gen_it"]["seconds"] == 41 * 60 and s["steps"]["pending_confirm"]["seconds"] == 30 * 60
    assert s["waits"] == {"queued": 180.0, "paused": 0.0, "blocked": 0.0, "failed": 0.0}
    assert s["auto_s"] + 30 * 60 + 180 == s["total_s"]


def test_what_goes_on_by_itself_is_rework_and_needs_nobody():
    t = task((0, "queued"), (1, "merging"), (2, "resolving", "合并 featB 时有 1 个文件冲突"), (5, "resolving", "冲突标记没有清除"),
             (8, "merging"), (9, "build_check"), (12, "fixing", "编译错误，交给 agent 修改（第 1 次）"), (20, "build_check"),
             (23, "code_review"), (30, "fixing"), (35, "build_check"), (38, "code_review"), (40, "gen_it"), (50, "release_build"),
             (52, "fixing"), (55, "build_check"), (56, "code_review"), (57, "gen_it"), *END, **REVIEWED)
    assert events(t) == [("merging", "失败返工", "合并冲突", []), ("resolving", "失败返工", "冲突没有解决干净", []),
                         ("build_check", "失败返工", "编译失败", []), ("code_review", "失败返工", "代码评审未通过", []),
                         ("release_build", "失败返工", "编译发布文件失败", [])]
    res = stats.overall([t], board=BOARD)
    assert res["interrupts"] == 5 and res["human_interrupts"] == 0


def test_a_failed_integration_test_is_one_interruption_with_the_persons_decision():
    t = task(*START, (40, "it_analysis", "集成测试未通过：失败 1 条"), (45, "it_review"), (50, "queued", "人工审核集成测试问题：改代码 1 个"),
             (51, "fixing"), (55, "it_review", "没有改动"), (57, "queued", "人工审核集成测试问题：重新测试 1 个"), (58, "gen_it"), *END, **REVIEWED)
    assert events(t) == [("gen_it", "失败返工", "集成测试未通过", ["审核决定"]),
                         ("fixing", "失败返工", "自动修改没有解决，回到人工审核", ["审核决定"])]
    s = summary(t)
    assert s["steps"]["it_review"]["seconds"] == 7 * 60 and len(s["steps"]["it_review"]["segments"]) == 2
    assert stats.overall([t], board=BOARD)["human_interrupts"] == 2


def test_returned_at_the_confirmation_and_a_target_that_moved():
    t = task(*START, (60, "release_build"), (62, "gen_docs"), (64, "pending_confirm"), (70, "queued", "退回修改：版本号不对\n第二行"),
             (71, "fixing"), (75, "build_check"), (76, "code_review"), (77, "gen_it"), (80, "release_build"), (81, "gen_docs"),
             (82, "pending_confirm"), (84, "queued", "确认：合入"), (85, "finalizing"), (86, "merging", "目标分支 main 有新提交"),
             (87, "build_check"), (88, "code_review"), (89, "gen_it"), (90, "release_build"), (91, "gen_docs"),
             (92, "pending_confirm"), (93, "queued", "确认：合入"), (94, "finalizing"), (95, "done"), **REVIEWED)
    assert events(t) == [("pending_confirm", "失败返工", "确认时退回修改：版本号不对", []),
                         ("finalizing", "失败返工", "目标分支有新提交，重新合并和测试", [])]


def test_stops_and_what_was_done_about_them():
    t = task((0, "queued"), (1, "merging"), (2, "blocked", "git 操作失败：x"), (10, "queued", "继续"), (11, "merging"),
             (12, "build_check"), (13, "code_review"), (14, "paused", "额度"), (34, "queued"), (35, "code_review"),
             (36, "gen_it"), (40, "failed", "集成测试没有完成：超时"), (45, "queued", "重试"), (46, "gen_it"), *END, **REVIEWED)
    assert events(t) == [("merging", "阻塞", "需人工介入：git 操作失败：x", ["继续"]), ("code_review", "阻塞", "额度用完", ["继续"]),
                         ("gen_it", "阻塞", "执行失败：集成测试没有完成：超时", ["重试"])]
    assert summary(t)["waits"] == {"queued": 300.0, "paused": 1200.0, "blocked": 480.0, "failed": 300.0}


def test_cancelled_and_submitted_again():
    assert events(task(*START, (30, "cancelled", "取消"))) == [("gen_it", "人为中断", "取消", [])]
    assert events(task((0, "queued"), (5, "cancelled", "取消"))) == [("flow", "人为中断", "取消", [])]
    assert stats.overall([task((0, "queued"), (5, "cancelled"))], board=BOARD)["interrupt_steps"][-1]["label"] == "流程级"
    after_stop = task((0, "queued"), (1, "merging"), (2, "blocked", "x"), (9, "cancelled", "取消"))
    assert [e[3] for e in events(after_stop)] == [["取消"]]                       # the end of that stop, not one more
    again = task((0, "queued"), (1, "merging"), (30, "cancelled"), (40, "draft", "修改配置"), *[(50 + m, *x) for m, *x in START],
                 *[(50 + m, *x) for m, *x in END], **REVIEWED)
    assert summary(again)["total_s"] == 102 * 60 and events(again) == []          # only the attempt that was submitted last
    dropped = task((0, "queued"), (1, "merging"), (30, "cancelled"), (40, "draft", "修改配置"), (45, "cancelled"))
    assert summary(dropped)["total_s"] == 30 * 60


def test_a_push_that_failed_and_was_done_again():
    note = "已合入 main（abc）并打标签 V1；推送失败，可重新推送"
    t = task(*START, *END[:-1], (102, "done", note), (200, "done", "重新推送：已推送"), **REVIEWED)
    s = summary(t)
    assert events(t) == [("finalizing", "推送失败", "推送到远程失败", ["重新推送"])] and s["total_s"] == 102 * 60
    left = task(*START, *END[:-1], (102, "done", note), results={"final": {"push_errors": ["main：拒绝"]}})
    assert events(left)[0][2] == "main：拒绝"


def test_steps_that_did_nothing_are_no_sample():
    t = task(*START, *END, settings={"skip_it": True})
    assert summary(t)["skipped"] == {"gen_it", "code_review"}
    rows = {r["key"]: r for r in stats.overall([t], board=BOARD)["steps"]}
    assert rows["gen_it"]["n"] == rows["code_review"]["n"] == 0 and rows["build_check"]["n"] == 1
    assert "unit_verify" not in rows                                              # only with a task that has it
    old = task((0, "queued"), (1, "merging"), (2, "build_check"), (3, "unit_verify"), (9, "fixing"), (10, "build_check"),
               (11, "unit_verify"), (12, "gen_it"), *END)
    rows = {r["key"]: r for r in stats.overall([t, old], board=BOARD)["steps"]}
    assert rows["unit_verify"]["avg_s"] == 7 * 60 and events(old) == [("unit_verify", "失败返工", "单元测试未通过", [])]


def test_drafts_and_tasks_in_progress_are_not_in_the_sample():
    drafts = [task(), task((5, "cancelled")), task(*START), task(*START, *END[:3])]
    assert [summary(t) for t in drafts] == [None] * 4
    done = task(*START, *END, tid="IN-009", **REVIEWED)
    pick = lambda **kw: stats.overall([*drafts, done], board=BOARD, **kw)["count"]
    assert pick() == pick(end_status="done", project="demo") == pick(start=date(2026, 12, 5), end=date(2026, 12, 5)) == 1
    assert pick(end_status="cancelled") == pick(project="x") == pick(start=date(2026, 12, 6)) == 0


def test_every_state_of_the_board_has_its_place():
    """A new state of an integration task has to be counted somewhere (lesson 47)."""
    from orchestrator import integrate as iz
    known = set(BOARD.steps) | {k for k, _ in BOARD.idle} | set(iz.TERMINAL) | {"draft"}
    assert set(iz.STATUS_LABEL) <= known and set(iz.STEPS) <= set(BOARD.steps)
