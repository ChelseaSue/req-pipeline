"""UI v4: what the workbench pages show about an item (orchestrator/webdata.py)."""
from datetime import datetime

from orchestrator import webdata as wd


def item(status, **kw):
    return {"id": "REQ-001", "status": status, "history": [], "runs": [], "outputs": {}, "counters": {}, **kw}


def h(frm, to, note=""):
    return {"time": "2026-12-05T10:00:00+08:00", "actor": "orchestrator", "from": frm, "to": to, "note": note}


def test_status_text_and_tone():
    assert wd.status_text(item("develop")) == "编码" and wd.tone(item("develop")) == "blue"
    assert wd.status_text(item("paused", paused_from="design_b")) == "已暂停 · 设计方案 B"
    blocked = item("blocked", blocked_from="build_setup")
    assert wd.status_text(blocked) == "阻塞 · 编译适配" and wd.tone(blocked) == "red"
    assert wd.status_text(item("paused", paused_from="new")) == "已暂停"
    assert wd.tone(item("done", push_pending=True)) == "amber" and wd.tone(item("done")) == "green"
    assert wd.tone(item("pending_approval")) == "amber" and wd.tone(item("new")) == "grey"
    assert wd.label("review_a") == "评审方案 B" and wd.label("blocked") == "阻塞"


def test_stages_follow_where_the_item_is():
    s = wd.stages(item("develop", history=[h("build_check", "develop")]))
    assert [x["state"] for x in s] == ["done", "done", "current", "todo", "todo", "todo", "todo"]
    assert "返工 1 次" in s[2]["notes"]
    paused = wd.stages(item("paused", paused_from="design_b"))
    assert paused[0]["state"] == "current" and paused[0]["tone"] == "purple"
    blocked = wd.stages(item("blocked", blocked_from="build_setup", history=[h("develop", "build_setup")]))
    assert blocked[3]["state"] == "current" and blocked[3]["tone"] == "red" and "含编译适配" in blocked[3]["notes"]
    assert all(x["state"] == "done" for x in wd.stages(item("done")))
    acc = wd.stages(item("pending_acceptance"))
    assert acc[-1]["name"] == "验收" and acc[-1]["state"] == "current" and acc[-1]["tone"] == "amber"
    assert all(x["state"] == "done" for x in acc[:-1])
    assert all(x["state"] == "todo" for x in wd.stages(item("new")))
    rejected = wd.stages(item("rejected"))
    assert rejected[1]["state"] == "current" and rejected[2]["state"] == "skipped"
    skipped = wd.stages(item("develop", outputs={"doc_update": {"skipped": True}}))
    assert "文档更新已跳过" in skipped[2]["notes"]
    cancelled = item("cancelled", history=[h("unit_verify", "paused"), h("paused", "cancelled")], paused_from="unit_verify")
    assert wd.where(cancelled) == "unit_verify"


def test_branch_info_before_and_after_approval():
    entry = {"target_branch": "develop"}
    assert wd.branch_info(item("design_a"), entry) == {"label": "将使用", "branch": "develop", "source": "跟随工程设置"}
    assert wd.branch_info(item("new", dev_branch="diag/dev"), entry)["source"] == "本任务指定"
    done = wd.branch_info(item("done", target_branch="autotest"), {"target_branch": "main"})
    assert done == {"label": "本次使用的开发分支", "branch": "autotest", "source": "跟随工程设置"}


def test_last_failure_takes_the_latest_failed_run():
    runs = [{"step": "build_check", "outcome": "fail", "ended_at": "2026-12-05T14:25:12+08:00",
             "message": "编译失败（退出码 1），完整日志 C:/x/build_check.1.log，末尾：\nsrc/a.c:84: error: x undeclared",
             "logs": ["C:/x/build_check.1.log"]},
            {"step": "build_check", "outcome": "ok", "message": "编译通过"}]
    f = wd.last_failure(item("unit_verify", runs=runs))
    assert f["exit_code"] == "1" and f["log"] == "build_check.1.log" and f["detail"] == "src/a.c:84: error: x undeclared"
    assert f["step_label"] == "编译门禁"
    assert wd.last_failure(item("develop", runs=[{"step": "develop", "outcome": "ok"}])) is None


def test_parse_activity_maps_tools_to_verbs():
    names = wd.agent_names({"agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}})
    rows = wd.parse_activity(["    14:25:36 agent1 Read src/diag/startup.c；Edit src/diag/startup.c",
                              "    14:27:03 agent2 执行 tools/build.cmd",
                              "    14:28:06 agent1 说明：编译自检通过",
                              "garbage"], names)
    assert [(r["time"], r["who"], r["verb"], r["target"]) for r in rows] == [
        ("14:25:36", "Claude Code", "读取", "src/diag/startup.c"),
        ("14:25:36", "Claude Code", "修改", "src/diag/startup.c"),
        ("14:27:03", "Codex", "执行", "tools/build.cmd"),
        ("14:28:06", "Claude Code", "输出", "编译自检通过")]
    assert len(wd.parse_activity(["    14:00:00 agent1 Read a；Read b；Read c；Read d；Read e"], names)) == 4


def test_short_time_today_and_other_days():
    now = datetime.fromisoformat("2026-12-05T15:00:00+08:00")
    assert wd.short_time("2026-12-05T14:28:10+08:00", now) == "14:28"
    assert wd.short_time("2026-12-04T13:54:00+08:00", now) == "12-04 13:54"
    tl = wd.timeline(item("develop", history=[h(None, "new"), h("new", "design_a")]), now)
    assert tl[0]["to"] == "设计方案 A" and tl[1]["from"] == "-"
