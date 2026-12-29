"""人工验收 of design tasks (user request 2026-12-25): every task waits in 待验收; 验收通过 commits, pushes and closes
it; feedback with files has the agent change the documents in place, then they are output again for acceptance."""
import json
from pathlib import Path

import pytest

from orchestrator import design as dz
from orchestrator.design import ActionError, written_docs
from tests.test_design import run_all
from tests.test_design_project import git, new_task, setup

HARA_NA = {"hara": {"choice": "na", "text": ""}}
SRS_REL = "aspice/swe.1/诊断服务_SRS.md"


def srs_in_review(tmp_path):
    repo, h, cfg, store, flow, calls = setup(tmp_path, {})
    t = new_task(store, cfg, "srs")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    return repo, h, store, flow, calls, store.load(t["id"])


def test_a_generated_document_waits_for_acceptance_and_is_committed_only_when_accepted(tmp_path):
    repo, h, store, flow, _, t = srs_in_review(tmp_path)
    tip = git(repo, "rev-parse", "develop")
    assert t["status"] == "review" and t["history"][-1]["note"].endswith("等待人工验收")
    wt = Path(t["work"]["worktree"])
    assert (wt / SRS_REL).is_file() and not t["work"].get("removed")             # in the worktree, not committed
    assert git(repo, "rev-parse", "develop") == tip and "published" not in t["results"]
    said = flow.accept(t["id"], "内容齐全")
    t = store.load(t["id"])
    assert t["status"] == "done" and t["history"][-1]["actor"] == "human"
    assert said.startswith("验收通过：内容齐全") and "已提交到开发分支 develop" in said
    assert git(repo, "rev-parse", "develop") != tip and git(repo, "show", f"develop:{SRS_REL}")
    assert t["work"]["removed"] and not wt.exists()
    with pytest.raises(ActionError):
        flow.accept(t["id"])


def test_feedback_with_files_has_the_agent_change_the_documents_then_they_wait_again(tmp_path):
    repo, h, store, flow, calls, t = srs_in_review(tmp_path)
    tip = git(repo, "rev-parse", "develop")
    with pytest.raises(ActionError, match="请填写反馈意见"):
        flow.feedback(t["id"], "  ", [("a.png", b"x")])
    said = flow.feedback(t["id"], "3.2 节超时时间改为 500 ms", [("截图.png", b"\x89PNG"), ("批注.docx", b"doc")])
    assert "第 1 轮" in said
    t = store.load(t["id"])
    assert t["status"] == "queued" and t["resume_to"] == "revise"
    files = t["feedback"][0]["files"]
    assert [Path(f).name for f in files] == ["截图.png", "批注.docx"] and all(Path(f).is_file() for f in files)
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert [x["to"] for x in t["history"]][-5:] == ["review", "queued", "revise", "export", "review"]
    md = Path(t["results"]["srs"]["md"])
    assert "第 1 轮意见：3.2 节超时时间改为 500 ms" in md.read_text(encoding="utf-8")     # changed in place
    assert t["feedback"][0]["reply"]["summary"] == "（假）按第 1 轮意见修改"
    prompt = calls[-1]
    assert "工作台验收修改模式" in prompt and "srs-generator" in prompt and md.as_posix() in prompt
    job = json.loads((h.runs / t["id"] / "revise_job.1.json").read_text(encoding="utf-8"))
    assert job["feedback"] == {"text": "3.2 节超时时间改为 500 ms", "files": files}
    assert job["documents"] == written_docs(t) and job["earlier_rounds"] == []
    assert git(repo, "rev-parse", "develop") == tip                                # still nothing committed
    flow.feedback(t["id"], "删除 4.1 节重复的表")                                  # a second round knows the first
    run_all(flow, accept=False)
    job = json.loads((h.runs / t["id"] / "revise_job.2.json").read_text(encoding="utf-8"))
    assert job["earlier_rounds"] == [{"round": 1, "text": "3.2 节超时时间改为 500 ms",
                                      "reply": "（假）按第 1 轮意见修改"}]
    flow.accept(t["id"])
    t = store.load(t["id"])
    assert t["status"] == "done" and "修改 2 轮" in t["history"][-1]["note"]
    assert git(repo, "rev-list", "--count", f"{tip}..develop") == "1"             # one commit for all the rounds
    assert "删除 4.1 节重复的表" in git(repo, "show", f"develop:{SRS_REL}")


def test_a_revised_srs_keeps_its_template_and_its_trace_list(tmp_path):
    """The prompt forbade every file but the SRS, so its 追溯清单 went stale; the template was not in the job."""
    repo, h, store, flow, calls, t = srs_in_review(tmp_path)
    md = Path(t["results"]["srs"]["md"])
    side = md.with_name(md.stem + "_追溯清单.md")
    assert side.is_file() and side.as_posix() in calls[0]
    tpl = md.parent / "模板.docx"
    tpl.write_bytes(b"x")
    t["inputs"]["srs_template"] = {"paths": [tpl.as_posix()], "candidates": [], "source": "手动选择"}
    job, prompt = dz.build_revise_job(t | {"feedback": [{"round": 1, "text": "x"}]}), dz.revise_prompt(t, tmp_path / "j.json")
    assert job["template"] == tpl.as_posix() and "srs_template" not in [i["key"] for i in job["inputs"]]
    assert f"追溯清单 {side.as_posix()} 随 SRS 同步更新" in prompt and "--template" in prompt
    t["inputs"]["srs_template"]["paths"] = []
    side.unlink()                                              # an older SRS: the lists are in its appendix
    assert "template" not in dz.build_revise_job(t | {"feedback": [{"round": 1, "text": "x"}]})
    prompt = dz.revise_prompt(t, tmp_path / "j.json")
    assert "同步更新" not in prompt and "默认结构" in prompt


def test_images_of_the_feedback_reach_the_agent(tmp_path):
    repo, h, store, flow, _, t = srs_in_review(tmp_path)
    seen = {}
    inner = flow.runner

    def runner(agent, spec, prompt, **kw):
        seen["images"] = kw["policy"].images
        seen["dirs"] = kw["policy"].add_dirs
        return inner(agent, spec, prompt, **kw)
    flow.runner = runner
    flow.feedback(t["id"], "见截图", [("s.png", b"\x89PNG"), ("n.txt", b"t")])
    run_all(flow, accept=False)
    shot = store.load(t["id"])["feedback"][0]["files"][0]
    assert seen["images"] == [shot]                                               # the picture only
    assert (h.runs / t["id"]).as_posix() in seen["dirs"]                         # the files can be read


def test_a_task_in_review_can_be_cancelled_and_nothing_is_committed(tmp_path):
    repo, h, store, flow, _, t = srs_in_review(tmp_path)
    tip = git(repo, "rev-parse", "develop")
    assert flow.cancel(t["id"]) == "已取消"
    t = store.load(t["id"])
    assert t["status"] == "cancelled" and not Path(t["work"]["worktree"]).exists()
    assert git(repo, "rev-parse", "develop") == tip


def test_acceptance_that_cannot_commit_keeps_the_task_waiting_with_the_reason(tmp_path):
    repo, h, store, flow, _, t = srs_in_review(tmp_path)
    git(repo, "checkout", "-q", "develop")                                        # someone writes the same file
    (repo / SRS_REL).parent.mkdir(parents=True, exist_ok=True)
    (repo / SRS_REL).write_text("# 别人写的\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "other")
    git(repo, "checkout", "-q", "main")
    with pytest.raises(ActionError, match="没有提交到开发分支"):
        flow.accept(t["id"])
    t = store.load(t["id"])
    assert t["status"] == "review" and "验收通过" in t["accept_error"]
    assert Path(t["work"]["worktree"]).is_dir()                                   # the documents are still there


def test_a_new_run_from_the_configuration_forgets_the_earlier_feedback(tmp_path):
    repo, h, store, flow, _, t = srs_in_review(tmp_path)
    flow.feedback(t["id"], "改一下")
    run_all(flow, accept=False)
    flow.update_draft(t["id"], title="诊断服务")
    assert store.load(t["id"])["status"] == "draft"
    flow.confirm(t["id"], HARA_NA)
    assert store.load(t["id"])["feedback"] == []


CONFLICT = {"item": "SWR-001 超时", "code": "app.c:Timeout() 用 500 ms", "document": "系统需求 SR-01-001 写 300 ms",
            "adopted": "按代码写 500 ms"}


def srs_with_conflicts(tmp_path, n=2):
    """An SRS in review whose generation reported conflicts between the inputs (code first, user 2026-12-25)."""
    from orchestrator.agents import AgentResult
    from orchestrator.fake import fake_design_runner
    repo, h, cfg, store, flow, calls = setup(tmp_path, {})

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        res = fake_design_runner(agent, spec, prompt, **kw)
        if "conflicts" in (res.data or {}):
            res = AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
                **res.data, "conflicts": [{**CONFLICT, "item": f"SWR-00{i + 1} 超时"} for i in range(n)]})
        return res
    flow.runner = runner
    t = new_task(store, cfg, "srs")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    return repo, store, flow, calls, store.load(t["id"])


def test_conflicts_between_the_inputs_are_confirmed_one_by_one_before_acceptance(tmp_path):
    from orchestrator.design import CONFLICT_RULE, conflict_items
    repo, store, flow, calls, t = srs_with_conflicts(tmp_path)
    assert t["status"] == "review" and "`adopted`" in calls[0] and CONFLICT_RULE.strip()[:20] in calls[0]
    items = conflict_items(t)
    assert [c["key"] for c in items] == ["srs:0", "srs:1"] and items[0]["choice"] == ""
    with pytest.raises(ActionError, match="2 处输入冲突没有确认"):
        flow.accept(t["id"])
    assert "还有 1 处" in flow.confirm_conflicts(t["id"], {"srs:0": {"choice": "ok"}})
    with pytest.raises(ActionError, match="1 处输入冲突没有确认"):
        flow.accept(t["id"])
    assert "可以验收通过" in flow.confirm_conflicts(t["id"], {"srs:1": {"choice": "ok"}})
    said = flow.accept(t["id"])
    assert "输入冲突 2 处已确认（保持 2 处，修改 0 处）" in said and store.load(t["id"])["status"] == "done"


def test_a_conflict_to_change_becomes_a_round_of_feedback(tmp_path):
    from orchestrator.design import conflict_items
    repo, store, flow, calls, t = srs_with_conflicts(tmp_path)
    with pytest.raises(ActionError, match="请写明要改成什么"):
        flow.confirm_conflicts(t["id"], {"srs:0": {"choice": "change", "text": " "}})
    with pytest.raises(ActionError, match="还有 1 处输入冲突没有确认"):
        flow.confirm_conflicts(t["id"], {"srs:0": {"choice": "change", "text": "按系统需求写 300 ms"}})
    said = flow.confirm_conflicts(t["id"], {"srs:1": {"choice": "ok"}})
    assert "排队按意见修改" in said
    t = store.load(t["id"])
    assert t["status"] == "queued" and t["resume_to"] == "revise"
    fb = t["feedback"][-1]
    assert "SWR-001 超时：改为 按系统需求写 300 ms" in fb["text"] and "SWR-002" not in fb["text"]
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review"
    assert [(c["choice"], c["applied"]) for c in conflict_items(t)] == [("change", 1), ("ok", 0)]
    assert "修改 1 处" in flow.accept(t["id"])


def test_an_architecture_task_lists_its_conflicts_in_a_workbook(tmp_path):
    """User request 2026-12-29: the SRS decides, every conflict goes into a list, then a person accepts or says what to
    change; the decisions are written back into the list, which is committed with the document."""
    import openpyxl
    from orchestrator.agents import AgentResult
    from orchestrator.design import conflict_list_path
    from orchestrator.fake import fake_design_runner
    repo, h, cfg, store, flow, calls = setup(tmp_path, {"srs": "docs/SRS.md", "sad": "docs/SAD.md"})
    one = {"item": "SWC_COM 超时", "srs": "SWR-001 写 300 ms", "code": "", "document": "=HSI 写 500 ms", "adopted": "300 ms，按软件需求"}

    def runner(agent, spec, prompt, **kw):
        res = fake_design_runner(agent, spec, prompt, **kw)
        if "conflicts" in (res.data or {}):
            assert "srs" in kw["schema"]["properties"]["conflicts"]["items"]["required"]
            res = AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={**res.data, "conflicts": [one, one]})
        return res
    flow.runner = runner

    def rows(t):
        ws = openpyxl.load_workbook(t["results"]["sad"]["conflict_list"]).active
        return [[c.value for c in r] for r in ws.iter_rows(min_row=4)]
    t = new_task(store, cfg, "sad")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert t["results"]["sad"]["conflict_list"] == conflict_list_path(t) and conflict_list_path(t).endswith("SAD_冲突清单.xlsx")
    assert [r[3] for r in rows(t)] == ["SWR-001 写 300 ms"] * 2 and rows(t)[0][5] == "=HSI 写 500 ms"
    assert [r[7] for r in rows(t)] == ["待确认"] * 2
    with pytest.raises(ActionError, match="2 处输入冲突没有确认"):
        flow.accept(t["id"])
    flow.confirm_conflicts(t["id"], {"sad:0": {"choice": "ok"}, "sad:1": {"choice": "change", "text": "写 500 ms"}})
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review" and [r[7:9] for r in rows(t)] == [["保持", None], ["修改（第 1 轮）", "写 500 ms"]]
    flow.accept(t["id"])
    t = store.load(t["id"])
    assert "docs/SAD_冲突清单.xlsx" in t["results"]["published"]["files"]
    assert [r[7] for r in rows(t)] == ["保持", "修改（第 1 轮）"]
    # nothing found is said too; no such list for a requirements task
    from orchestrator.design import write_conflict_list
    write_conflict_list({**t, "results": {"sad": {"md": "x", "conflicts": []}}}, tmp_path / "none.xlsx")
    ws = openpyxl.load_workbook(tmp_path / "none.xlsx").active
    assert "没有发现" in ws["C4"].value and not conflict_list_path({**t, "kind": "srs"})


PROPOSE = [{"id": "01", "item": "调度方式", "section": "6.1", "proposal": "裸机前后台", "reason": "任务少"},
           {"id": "02", "item": "任务划分", "section": "7.1", "proposal": "1 ms / 10 ms", "reason": "按检测周期"},
           {"id": "3", "item": "看门狗", "section": "7.4", "proposal": "窗口看门狗", "reason": "芯片支持"}]
BODY = ("## 6.1 调度\n采用裸机前后台。 【待评审-01】\n\n## 7.1 任务\n| 任务 | 周期 |\n|---|---|\n| T1 | 1 ms【待评审-02】 |\n"
        "\n## 7.4 看门狗\n用窗口看门狗。【待评审-03】\n\n## 7.5 其他\n预留 20% 余量。【待评审-09】\n")


def sad_with_proposals(tmp_path):
    from orchestrator.agents import AgentResult
    from orchestrator.fake import fake_design_runner
    repo, h, cfg, store, flow, calls = setup(tmp_path, {"srs": "docs/SRS.md", "sad": "docs/SAD.md"})

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        res = fake_design_runner(agent, spec, prompt, **kw)
        if "proposals" in (res.data or {}):
            assert "proposals" in kw["schema"]["required"]
            md = Path(res.data["md_path"])
            md.write_text(md.read_text(encoding="utf-8") + BODY, encoding="utf-8")
            res = AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={**res.data, "proposals": [dict(p) for p in PROPOSE]})
        return res
    flow.runner = runner
    t = new_task(store, cfg, "sad")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    return store, flow, calls, store.load(t["id"])


def test_what_the_agent_suggested_is_confirmed_before_acceptance_and_written_into_the_document(tmp_path):
    """User decision 2026-12-29: a suggestion marked 待评审 was in the text only and could be accepted unseen."""
    from orchestrator.design import proposal_items
    store, flow, calls, t = sad_with_proposals(tmp_path)
    assert t["status"] == "review", t.get("fail_reason")
    assert "【待评审-01】" in calls[0] and "`proposals`" in calls[0]
    items = proposal_items(t)
    assert [p["key"] for p in items] == ["sad:p0", "sad:p1", "sad:p2", "sad:p3"] and all(p["marked"] for p in items)
    assert items[3]["section"] == "7.5 其他" and items[3]["proposal"] == "预留 20% 余量。"        # marked, not reported: listed
    with pytest.raises(ActionError, match="还有 4 条设计建议没有确认"):
        flow.accept(t["id"])
    assert "还有 2 条设计建议" in flow.confirm_conflicts(t["id"], {"sad:p0": {"choice": "ok"}, "sad:p1": {"choice": "ok"}})
    md = Path(t["results"]["sad"]["md"])
    assert "【待评审-01】" in md.read_text(encoding="utf-8")                        # nothing written until all are settled
    said = flow.confirm_conflicts(t["id"], {"sad:p2": {"choice": "hold", "text": "等平台组"}, "sad:p3": {"choice": "ok"}})
    t = store.load(t["id"])
    assert "排队" in said and t["status"] == "queued" and t["resume_to"] == "export" and not t.get("feedback")
    n, tbd = len(calls), t["results"]["sad"]["tbd"]
    run_all(flow, accept=False)
    t = store.load(t["id"])
    text = md.read_text(encoding="utf-8")
    assert t["status"] == "review" and len(calls) == n                             # no agent needed
    assert "采用裸机前后台。\n" in text and "| T1 | 1 ms |" in text and "【待评审-" not in text
    assert "用窗口看门狗。【TBD-待评审：看门狗（等平台组）】" in text and t["results"]["sad"]["tbd"] == tbd + 1
    assert "设计建议 4 条已确认（采用 3 条，修改 0 条，待定 1 条）" in flow.accept(t["id"])


def test_a_suggestion_to_change_goes_to_the_agent_and_a_dropped_mark_counts_as_dealt_with(tmp_path):
    from orchestrator.design import proposal_items
    store, flow, calls, t = sad_with_proposals(tmp_path)
    md = Path(t["results"]["sad"]["md"])
    inner = flow.runner

    def runner(agent, spec, prompt, **kw):                                         # free feedback on 7.4: its mark goes
        res = inner(agent, spec, prompt, **kw)
        md.write_text(md.read_text(encoding="utf-8").replace("【待评审-03】", ""), encoding="utf-8")
        return res
    flow.runner = runner
    flow.feedback(t["id"], "7.4 改用独立看门狗")
    run_all(flow, accept=False)
    assert "意见没有提到的不要动" in calls[-1]
    flow.runner = inner
    items = proposal_items(store.load(t["id"]))
    assert [p["choice"] for p in items] == ["", "", "change", ""] and items[2]["applied"] == 1
    said = flow.confirm_conflicts(t["id"], {"sad:p0": {"choice": "change", "text": "用 RTOS"}, "sad:p1": {"choice": "ok"},
                                            "sad:p3": {"choice": "ok"}})
    fb = store.load(t["id"])["feedback"][-1]["text"]
    assert "排队按意见修改" in said and "调度方式（标记【待评审-01】）：改为 用 RTOS" in fb and "任务划分" not in fb
    run_all(flow, accept=False)
    text = md.read_text(encoding="utf-8").split("<!--")[0]
    assert "【待评审-" not in text                                                  # one left by the agent goes too
    assert "修改 2 条" in flow.accept(t["id"])
