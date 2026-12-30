"""The call tables of a SWDD (callgraph.py): no cscope stops the three steps before an agent starts, what the document
says differently goes back to the agent (user request 2026-12-30, lessons 162 / 163)."""
import json
from pathlib import Path

from orchestrator import callgraph, cscope_tool
from orchestrator.config import Home
from orchestrator.design import DesignFlow, DesignStore
from orchestrator.fake import fake_design_runner
from tests.test_design import SwddScripts, run_all, swdd_project, swdd_task
from tests.test_steps import env, repo, to_unit_verify, uv_edit  # noqa: F401 - fixtures

NONE = (False, "找不到 cscope；自动安装没有成功：没有网络。处理办法：运行 req cscope")


def design(tmp_path, runner, modules=("Source/ModA",)):
    h = Home(tmp_path / "home")
    root = swdd_project(tmp_path)
    store = DesignStore(h)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=runner, scripts=SwddScripts())
    task = swdd_task(store, root, list(modules))
    flow.confirm(task["id"], {})
    return h, root, store, flow, task["id"]


def test_a_design_task_stops_without_cscope_and_goes_on_after_it_is_installed(tmp_path, monkeypatch):
    calls = []

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        return fake_design_runner(agent, spec, prompt, **kw)
    h, root, store, flow, did = design(tmp_path, runner, ("Source/ModA", "Source/ModB"))
    monkeypatch.setattr(cscope_tool, "ensure", lambda say=None: NONE if len(calls) == 1 else (True, "cscope 15.9"))
    run_all(flow)
    t = store.load(did)
    assert t["status"] == "failed" and "找不到 cscope" in t["fail_reason"] and "req cscope" in t["fail_reason"]
    assert len(calls) == 1 and list(t["results"]["swdd"]["modules"]) == ["ModA"]       # no agent was started for ModB
    monkeypatch.setattr(cscope_tool, "ensure", lambda say=None: (True, "cscope 15.9"))
    flow.retry(did)
    run_all(flow)
    assert store.load(did)["status"] == "done" and len(calls) == 2                     # ModA is not written again


def test_a_call_table_that_cannot_be_made_stops_the_task_too(tmp_path, monkeypatch):
    def runner(*a, **kw):
        raise AssertionError("no agent without a table")
    *_, store, flow, did = design(tmp_path, runner)
    monkeypatch.setattr(callgraph, "run_script", lambda args: (2, {"error": "cscope 建索引失败"}))
    run_all(flow)
    t = store.load(did)
    assert t["status"] == "failed" and "ModA 的函数调用关系没有分析成功：cscope 建索引失败" in t["fail_reason"]


def test_the_agent_gets_the_table_and_corrects_what_the_document_says_differently(tmp_path, call_graph_script):
    prompts = []

    def runner(agent, spec, prompt, **kw):
        prompts.append(prompt)
        if "changes" in kw["schema"]["properties"] and "调用关系表" in prompt and "不一致" in prompt:
            res = fake_design_runner(agent, spec, prompt, **kw)
            res.data.update(changes=["Run 改为 External"], not_done=[])
            return res
        return fake_design_runner(agent, spec, prompt, **kw)
    call_graph_script.said = [["Run：总览表写 Internal，按源码是 External", "Get：静态图里没有画出模块外的调用方"],
                              ["Get：静态图里没有画出模块外的调用方"], ["Get：静态图里没有画出模块外的调用方"],
                              ["Get：静态图里没有画出模块外的调用方"]]
    h, root, store, flow, did = design(tmp_path, runner)
    run_all(flow, accept=False)
    t = store.load(did)
    m = t["results"]["swdd"]["modules"]["ModA"]
    job = json.loads((h.runs / did / "swdd_ModA_job.json").read_text(encoding="utf-8"))
    assert job["call_graph"] == m["call_graph"] and Path(m["call_graph"]).parent == h.runs / did        # not in the project
    assert "`call_graph`" in prompts[0] and "不要重建" in prompts[0]
    assert "1. Run：总览表写 Internal" in prompts[1] and m["call_graph"] in prompts[1]
    assert "Run：" not in prompts[2] and "1. Get：" in prompts[2]
    assert m["autofix"]["changes"][0] == "Run 改为 External" and m["autofix"]["left"]
    gate = next(g for g in m["gates"] if g["name"].startswith("调用关系"))                 # what is left is shown
    assert gate["ok"] is False and "差异 1 处" in gate["output"] and "Get：" in gate["output"]

    # a revision: only what it brought in; what was there before stays shown, not corrected on the side
    old = ["Get：静态图里没有画出模块外的调用方"]
    call_graph_script.said = [old, [*old, "New：总览表里没有"], old, old]
    n = len(prompts)
    flow.feedback(did, "补充 Run 的说明")
    run_all(flow, accept=False)
    t = store.load(did)
    assert t["status"] == "review" and len(prompts) == n + 2
    job = json.loads((h.runs / did / "revise_job.1.json").read_text(encoding="utf-8"))
    assert list(job["call_graph"]) == ["ModA"] and "`call_graph`" in prompts[n]
    assert "New：总览表里没有" in prompts[n + 1] and "Get：" not in prompts[n + 1]


def test_the_index_is_built_once_for_all_modules_and_again_when_a_source_changed(tmp_path, call_graph_script):
    import os
    root = swdd_project(tmp_path)
    mods = {"ModA": str(root / "Source/ModA"), "ModB": str(root / "Source/ModB")}
    callgraph.prepare(root, mods, tmp_path / "run").unlink()
    callgraph.prepare(root, mods, tmp_path / "run").unlink()
    assert ["--rebuild" in c for c in call_graph_script.calls] == [True, False, False, False]
    late = (tmp_path / "run" / "cscope.out").stat().st_mtime + 10
    os.utime(root / "Source/ModA/moda.c", (late, late))
    callgraph.prepare(root, mods, tmp_path / "run").unlink()
    assert "--rebuild" in call_graph_script.calls[4]


def test_a_development_item_waits_for_a_person_without_cscope(env, repo, monkeypatch):  # noqa: F811
    wf, store, runner, rid = _dev(env)
    monkeypatch.setattr(cscope_tool, "ensure", lambda say=None: NONE)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "blocked" and "找不到 cscope" in req["block_reason"] and "处理后继续" in req["block_reason"]
    assert all(c["step"] != "unit_verify" for c in runner.calls)
    monkeypatch.setattr(cscope_tool, "ensure", lambda say=None: (True, "cscope 15.9"))
    wf.resume(rid)
    wf.tick()
    assert store.load(rid)["status"] == "merging"


def test_a_development_item_says_what_still_differs_and_is_not_sent_back(env, repo, call_graph_script):  # noqa: F811
    wf, store, runner, rid = _dev(env)
    wt = Path(store.load(rid)["worktree"])
    seen = {}

    def edit(wd):
        seen["files"] = sorted(p.name for p in (wt / ".callgraph").iterdir())
        return uv_edit(wd)
    runner.results["unit_verify"] = edit
    call_graph_script.said = [["Btn_Run：总览表写 Internal，按源码是 External"]]
    wf.tick()
    req = store.load(rid)
    assert "call_graph_button.json" in seen["files"] and "cs" not in seen["files"]        # no links left in the worktree
    prompt = next(c["prompt"] for c in runner.calls if c["step"] == "unit_verify")
    assert "`.callgraph/call_graph_button.json`" in prompt
    assert req["status"] == "merging" and any("Btn_Run：" in x for x in req["outputs"]["unit_verify"]["notes"])
    assert not (wt / ".callgraph").exists()


def _dev(env):  # noqa: F811
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd)
    return wf, store, runner, rid
