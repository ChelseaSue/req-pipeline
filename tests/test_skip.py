"""Skipping ASPICE processes per work item (chosen when it is created): SWE.1 / SWE.2 leave the SRS / SAD alone in
doc_update, SWE.3 skips the SWDD and with it SWE.4, SWE.4 alone leaves only the SWDD update in unit_verify."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from orchestrator import stats
from orchestrator import webdata as wd
from orchestrator.machine import Workflow
from orchestrator.store import Store, normalize_skip, skip_text, skips
from orchestrator.web import Backend
from tests.test_gitops import repo, sh  # noqa: F401  (fixture reuse)
from tests.test_steps import (approve_and, code_edit, doc_edit, env, to_approval, to_unit_verify,  # noqa: F401
                              uv_edit)
from tests.test_web_backend import FORM, detected, home  # noqa: F401

from orchestrator import projects
UT = projects.DEFAULT_UNIT_TEST["root"]          # unit tests live here by default


def set_skip(store, rid, *keys):
    r = store.load(rid)
    r["skip"] = normalize_skip(list(keys))
    store.save(r)


# ------------------------------------------------------------------ the setting itself
def test_normalize_skip_and_texts():
    assert normalize_skip(None) == [] and normalize_skip("") == [] and normalize_skip(" , ") == []
    assert normalize_skip("SWE.3，1") == ["swe1", "swe3", "swe4"]           # SWE.3 drags SWE.4 along
    assert normalize_skip(["swe4", "SWE2", "swe4"]) == ["swe2", "swe4"]
    with pytest.raises(ValueError, match="不认识的跳过项"):
        normalize_skip("swe5")
    assert skips({"skip": ["swe3"]}) == {"swe3", "swe4"} and skips({}) == set()   # hand-edited file, old items
    assert skip_text({"skip": ["swe1", "swe4"]}) == "SWE.1、SWE.4" and skip_text({}) == ""


def test_create_and_edit_record_the_skip(tmp_path):
    store = Store(tmp_path / "r", tmp_path / "events.jsonl")
    r = store.create(title="t", description="d", acceptance_criteria=["c"], project="p", skip=["swe3"])
    assert r["skip"] == ["swe3", "swe4"] and "跳过 SWE.3、SWE.4" in r["history"][0]["note"]
    assert store.create(title="t", description="d", acceptance_criteria=["c"], project="p")["skip"] == []
    wf = Workflow(store, None)
    wf.pause(r["id"])
    wf.edit(r["id"], {"skip": ["SWE.4"]})
    r = store.load(r["id"])
    assert r["skip"] == ["swe4"] and r["info_changed"]                      # continue starts over


def test_backend_submit_import_and_edit_pass_the_skip(repo, home):
    b = Backend(home, kick=lambda h: "kicked")
    b.register_project(detected(repo, home))
    rid, check = b.submit(FORM, "demo", skip=["swe1"])
    assert rid and b.store().load(rid)["skip"] == ["swe1"]
    created, _ = b.import_rows([{**FORM, "source_req_id": "A-00001"}, {**FORM, "source_req_id": "A-00002"}], "demo",
                               skip=["swe3"])
    assert [b.store().load(x)["skip"] for x in created] == [["swe3", "swe4"]] * 2   # one setting for the import
    b.control(rid, "pause")
    ok, msgs = b.update_item(rid, FORM, skip=["swe2"])
    assert ok, msgs
    assert b.store().load(rid)["skip"] == ["swe2"]


def test_cli_new_with_skip(tmp_path, repo):
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text(yaml.safe_dump({"projects": {"demo": {"repo": str(repo)}}}), encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    run = lambda *a: subprocess.run([sys.executable, str(root / "req.py"), "--home", str(home), *a],
                                    capture_output=True, text=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    p = run("new", "--project", "demo", "--title", "t", "--desc", "d", "-c", "c", "--skip", "SWE.3")
    assert p.returncode == 0 and p.stdout.strip() == "REQ-001", p.stderr
    assert "跳过的流程：SWE.3、SWE.4" in run("show", "REQ-001").stdout
    p = run("new", "--project", "demo", "--title", "t", "--desc", "d", "-c", "c", "--skip", "swe9")
    assert p.returncode != 0 and "不认识的跳过项" in p.stderr


# ------------------------------------------------------------------ SWE.1 / SWE.2: doc_update
def test_skip_swe1_updates_only_the_sad(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe1")
    req = approve_and(wf, store, rid, runner, lambda wd: doc_edit(wd))   # the agent touches both documents
    assert req["status"] == "develop", req["block_reason"]
    assert "本任务按设置跳过 SWE.1（不更新 SRS）" in runner.calls[0]["prompt"]   # design knows it too
    call = runner.calls[-1]
    assert call["step"] == "doc_update"
    assert "sad-generator" in call["prompt"] and "srs-generator" not in call["prompt"]
    assert "本任务跳过 SWE.1，SRS（`docs/SRS.md`）不更新" in call["prompt"]
    assert "docs/SAD.md" in call["rules"] and "docs/SRS.md" not in call["rules"]
    assert req["outputs"]["doc_update"]["updated_docs"] == ["docs/SAD.md"]
    wt = Path(req["worktree"])
    assert sh(wt, "show", "--name-only", "--format=", "HEAD").split() == ["docs/SAD.md"]
    assert "docs/SRS.md" in req["runs"][-1]["stray_files_discarded"]


def test_skip_swe1_and_swe2_skips_doc_update_and_tells_develop(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe1", "swe2")
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    wf.tick()
    req = store.load(rid)
    out = req["outputs"]["doc_update"]
    assert req["status"] == "develop" and out["skipped"] and "按任务设置跳过 SWE.1、SWE.2" in out["summary"]
    assert all(c["step"] != "doc_update" for c in runner.calls)            # no agent call
    assert "跳过 SWE.1 / SWE.2" not in wd.stages(req)[2]["notes"] and "文档更新已跳过" in wd.stages(req)[2]["notes"]
    runner.results["develop"] = lambda wd_: code_edit(wd_)
    wf.tick()
    pr = runner.calls[-1]["prompt"]
    assert "没有按本需求更新" in pr and "SAD 本次没有更新（跳过 SWE.2）" in pr and "已按本需求更新过" not in pr


# ------------------------------------------------------------------ SWE.3 / SWE.4: unit_verify
def swdd_edit(wd_, deviation=(), touch_tests=False, write=True, module="button"):
    if write:
        (wd_ / "docs" / "swdd" / module).mkdir(parents=True, exist_ok=True)
        (wd_ / "docs" / "swdd" / module / f"demo_{module}_SWDD.md").write_text("# SWDD\n", encoding="utf-8")
    if touch_tests:
        (wd_ / UT / module).mkdir(parents=True, exist_ok=True)
        (wd_ / UT / module / "test_x.c").write_text("/* not allowed */\n", encoding="utf-8")
    return {"summary": f"{module} SWDD 更新",
            "modules": [{"module": module, "swdd_path": f"docs/swdd/{module}/demo_{module}_SWDD.md", "swdd_changes": "新增"}],
            "design_deviation": list(deviation), "notes": [], "passed": not deviation,
            "defect_report": "改成与 SAD 一致" if deviation else ""}


def test_skip_swe3_skips_swdd_and_unit_verification(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe3")
    to_unit_verify(wf, store, rid, runner)
    n = len(runner.calls)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging" and req["outputs"]["unit_verify"]["skipped"] is True
    assert len(runner.calls) == n                                            # no agent call
    assert "已跳过 SWE.3 / SWE.4" in wd.stages(req)[4]["notes"]


def test_skip_swe4_only_updates_the_swdd(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe4")
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd_: swdd_edit(wd_, touch_tests=True)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["block_reason"]
    call = runner.calls[-1]
    assert call["agent"] == "agent2" and "swdd-generator" in call["prompt"] and "不做单元验证" in call["prompt"]
    assert "不要调用 `swuv` skill" in call["prompt"] and "`docs/swdd/`" in call["rules"]
    out = req["outputs"]["unit_verify"]
    assert out["swdd_only"] and out["passed"] and "跳过 SWE.4" in req["history"][-1]["note"]
    wt = Path(req["worktree"])
    assert sh(wt, "show", "--name-only", "--format=", "HEAD").split() == ["docs/swdd/button/demo_button_SWDD.md"]
    assert any(f.startswith(UT + "/") for f in req["runs"][-1]["stray_files_discarded"])
    assert "只更新 SWDD（跳过 SWE.4）" in wd.stages(req)[4]["notes"]


def test_skip_swe4_deviation_from_the_sad_goes_back_to_develop(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe4")
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd_: swdd_edit(wd_, deviation=["SAD 说 X，代码是 Y"])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["unit_verify_fail"] == 1
    assert "SAD 说 X，代码是 Y" in req["defect_report"] and "改成与 SAD 一致" in req["defect_report"]


def test_skip_swe4_without_an_swdd_blocks(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe4")
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd_: swdd_edit(wd_, write=False)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "blocked" and "没有产出这些模块的 SWDD：button" in req["block_reason"]


def test_skip_swe2_makes_sad_deviations_notes_not_failures(env, repo):
    h, cfg, store, wf, runner, rid = env
    set_skip(store, rid, "swe2")
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd_: uv_edit(wd_, deviation=["SAD 说 X，代码是 Y"])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["block_reason"]
    assert "本任务跳过 SWE.2" in runner.calls[-1]["prompt"] and "swuv" in runner.calls[-1]["prompt"]
    notes = req["outputs"]["unit_verify"]["notes"]
    assert any("跳过 SWE.2" in n and "SAD 说 X，代码是 Y" in n for n in notes)


# ------------------------------------------------------------------ page data and statistics
def test_stage_notes_for_partly_skipped_documents():
    base = {"id": "REQ-001", "status": "merging", "history": [], "runs": [], "counters": {}}
    s = wd.stages({**base, "skip": ["swe1"], "outputs": {"doc_update": {}}})
    assert "跳过 SWE.1" in s[2]["notes"]
    assert wd.stages({**base, "outputs": {"unit_verify": {"skipped": True}}})[4]["notes"] == ["单元验证已跳过"]


def test_stage_notes_before_the_stage_is_reached():
    item = {"id": "BUG-003", "status": "pending_approval", "runs": [], "counters": {}, "skip": ["swe1", "swe2", "swe3"],
            "history": [{"from": "build_check", "to": "develop"}], "outputs": {"doc_update": {"skipped": True}}}
    s = wd.stages(item)                                  # the rework of an earlier round is not shown for this one
    assert s[2]["notes"] == ["跳过 SWE.1 / SWE.2"] and s[4]["notes"] == ["跳过 SWE.3 / SWE.4"]
    assert wd.stages({**item, "skip": []})[2]["notes"] == []


def test_plan_after_approval_lists_only_what_will_run():
    """Lesson 59: the confirmation dialog named SRS / SAD / SWDD for an item that skips all of them."""
    from orchestrator.steps import plan_after_approval
    p = {"docs": {"srs": "docs/SRS.md", "sad": "docs/SAD.md"}, "build": {"command": "make"}}
    design = {"A": {"doc_impact": {"srs": False, "sad": True}}, "B": {"doc_impact": {"srs": False, "sad": False}}}
    req = {"id": "REQ-1", "kind": "requirement", "design": design, "merge": False}
    keep = "整理并推送临时分支 → 待验收（验收时决定是否合并）"
    assert plan_after_approval(p, req, "A") == ["建临时分支", "更新 SRS / SAD", "编码", "编译门禁", "SWDD 与单元验证", keep]
    every = {**req, "skip": ["swe1", "swe2", "swe3", "swe4"]}
    assert plan_after_approval(p, every, "A") == ["建临时分支", "编码", "编译门禁", keep]
    assert plan_after_approval(p, {**req, "skip": ["swe1", "swe4"]}, "A")[1:5] == ["更新 SAD", "编码", "编译门禁", "更新 SWDD"]
    bug = {**req, "kind": "bug", "merge": True}          # a bug fix: what the chosen analysis says it changes
    assert plan_after_approval(p, bug, "A")[1] == "更新 SAD" and plan_after_approval(p, bug, "B")[1] == "编码"
    assert plan_after_approval(p, bug, "B")[-1] == "合并与推送"
    bare = plan_after_approval({}, req, "A")             # no documents, no build command yet
    assert bare == ["建临时分支", "编码", "编译适配", "编译门禁", "SWDD 与单元验证", keep]


def test_skipped_steps_are_left_out_of_the_step_sample():
    from tests.test_stats import h, item, run
    hist = [h("10:00", None, "new"), h("10:01", "new", "unit_verify"), h("10:20", "unit_verify", "done")]
    a = item("REQ-7", hist, [run("unit_verify", "10:01", "10:01")])
    a["outputs"] = {"unit_verify": {"skipped": True}}
    b = item("REQ-8", hist, [run("unit_verify", "10:01", "10:11")])
    r = stats.overall([a, b])
    uv = next(s for s in r["steps"] if s["key"] == "unit_verify")
    assert uv["n"] == 1 and uv["avg_s"] == 600
    assert stats.task_summary(a)["skipped"] == {"unit_verify"}
