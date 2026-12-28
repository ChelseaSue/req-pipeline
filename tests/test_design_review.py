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
    with pytest.raises(ActionError, match="还有 1 处冲突没有确认"):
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
