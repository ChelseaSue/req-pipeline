"""设计板块 (user request 2026-12-18): DS-xxx tasks generating SRS / SAD, sharing the processing slot with development."""
import json
import re
import shutil
from pathlib import Path

import docx
import pytest

from orchestrator import control, srs_check
from orchestrator.agents import AgentResult
from orchestrator.config import Home
from orchestrator import design as dz
from orchestrator.design import (INPUTS, DesignFlow, DesignStore, ActionError, gap_rows, input_keys,
                                 merge_scan, plantuml_shim, problems_before_start, required_inputs, scan)
from orchestrator.fake import FakeExecutor, fake_design_runner
from orchestrator.machine import Workflow
from orchestrator.scheduler import Scheduler
from orchestrator.store import Store


def project_dir(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for rel in ("系统需求/SYS-001 系统功能需求.docx", "芯片/MCU 参考手册.pdf", "软件需求/软件需求规范模板.docx",
                "软件架构/软件架构设计规格说明书.doc", "软件需求/软件需求分析指南.doc", "通信矩阵/CAN_Matrix.xlsx", "HSI/端口定义.xlsx",
                "src/main.c"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    return root


class FakeScripts:
    def __init__(self, gates_ok=True, render_code=0):
        self.calls, self.gates_ok, self.render_code = [], gates_ok, render_code

    def run(self, skill, script, args, path_first=None, timeout=900):
        self.calls.append((skill, script, args, path_first))
        if script in ("trace_check.py", "layer_check.py"):
            return (0 if self.gates_ok else 1), ("PASS" if self.gates_ok else "未覆盖需求 2 条")
        if script == "check_sad_structure.py":
            return 0, json.dumps({"errors": [], "notes": [], "sections": 9})
        if script == "render_diagrams.py":
            Path(args[args.index("--rendered-md") + 1]).write_text("rendered", encoding="utf-8")
            if self.render_code:
                return self.render_code, "WARN mermaid 渲染失败 (diagram_02.mmd)\nERROR: 1 个图未渲染，见上方 WARN"
            return 0, ""
        if script.startswith("build_"):
            Path(args[args.index("--out") + 1]).write_bytes(b"docx")
            return 0, ""
        return 0, ""

    def check_form(self, doc, path):
        return []

    def plantuml(self):
        return "C:/shim", ""

    def to_docx(self, src, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / (src.stem + ".docx")
        p.write_bytes(b"docx")
        self.calls.append(("convert", src.name))
        return p


@pytest.fixture
def env(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    root = project_dir(tmp_path)
    store = DesignStore(h)
    scripts = FakeScripts()
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=fake_design_runner,
                      scripts=scripts)
    return h, root, store, flow, scripts


def make_task(store, root, kind="joint", word=False, out=None):
    found = scan(kind, root)
    assert not found["error"], found["error"]
    inputs = merge_scan({}, found["inputs"])
    return store.create(kind=kind, title="诊断服务", project="", root=str(root),
                        output_dir=str(out or root / "design"), word=word, inputs=inputs)


def run_all(flow, limit=20, accept=True, push=False):
    """Tick until nothing is left to do; then, with `accept`, a person accepts every task waiting in 待验收
    (2026-12-25) -- the tests of the review itself are in test_design_review.py. A refused acceptance (the commit
    could not be made) leaves the task in review with accept_error."""
    for _ in range(limit):
        if not flow.tick():
            break
    if accept:
        from orchestrator.design import ActionError
        for t in flow.store.all():
            if t["status"] == "review":
                try:
                    flow.accept(t["id"], push=push)
                except ActionError:
                    pass


def test_scan_finds_inputs_with_the_skills_scripts_and_keeps_hand_picked_files(env, tmp_path):
    h, root, store, flow, _ = env
    found = scan("joint", root)
    ins = found["inputs"]
    assert ins["system_req"] == [(root / "系统需求/SYS-001 系统功能需求.docx").as_posix()]
    # company forms by their names, no form numbers needed; a guide next to them is no template (user, 2026-12-20)
    assert ins["srs_template"] == [(root / "软件需求/软件需求规范模板.docx").as_posix()]
    assert ins["sad_template"] == [(root / "软件架构/软件架构设计规格说明书.doc").as_posix()]
    assert ins["code_root"] == [(root / "src").as_posix()]              # a folder, from the main.c marker
    assert ins["comm_matrix"] and ins["hsi"]
    manual = {"system_req": {"paths": ["D:/other/SYS.docx"], "candidates": [], "source": "手动选择"}}
    rows = merge_scan(manual, ins)
    assert rows["system_req"]["paths"] == ["D:/other/SYS.docx"] and rows["system_req"]["source"] == "手动选择"
    assert rows["comm_matrix"]["source"] == "脚本匹配"
    two = merge_scan({}, {**ins, "system_req": ["a.docx", "b.docx"]})
    assert two["system_req"]["paths"] == [] and two["system_req"]["candidates"] == ["a.docx", "b.docx"]   # no guessing
    assert "目录不存在" in scan("srs", tmp_path / "nope")["error"]


def test_the_folder_a_project_lies_in_does_not_say_what_its_files_are(tmp_path):
    root = project_dir(tmp_path / ".cache" / "HSI 架构计划")
    for kind in ("srs", "sad"):
        ins = scan(kind, root)["inputs"]
        assert [Path(p).name for p in ins["comm_matrix"]] == ["CAN_Matrix.xlsx"], kind
        assert [Path(p).name for p in ins["hsi"]] == ["端口定义.xlsx"], kind


def test_the_chip_specification_is_required_for_requirements_and_architecture(env):
    """User requests: 芯片规格说明书 is a required input of the software requirements (2026-12-25) and the architecture
    tasks (2026-12-29); matrix-only tasks and the detailed design do not have it."""
    h, root, store, flow, _ = env
    for kind in ("srs", "sad"):
        assert scan(kind, root)["inputs"]["chip_spec"] == [(root / "芯片/MCU 参考手册.pdf").as_posix()]
    for kind in ("srs", "sad", "joint"):
        assert "chip_spec" in required_inputs(kind, False)
    for kind in ("swdd", dz.TRACE_ONLY, dz.SAD_TRACE):
        assert "chip_spec" not in input_keys(kind)
    task = make_task(store, root, kind="srs")
    task["inputs"]["chip_spec"] = {"paths": [], "candidates": [], "source": ""}
    assert "缺少必需输入：芯片规格说明书" in problems_before_start(task)


def test_hsi_and_the_communication_matrix_are_required_for_requirements(env):
    """User requests 2026-12-29; the architecture needs the matrix, its HSI is optional. What must be there comes first; a document generated before the rule can still be
    revised and exported, not generated again."""
    h, root, store, flow, _ = env
    assert dz.shown_inputs("srs", True, True)[:4] == ["system_req", "chip_spec", "hsi", "comm_matrix"]
    assert dz.shown_inputs("srs", True, True)[-2:] == [k for k in input_keys("srs") if k.endswith("_template")]
    assert dz.shown_inputs("sad", True, True)[:3] == ["srs", "chip_spec", "comm_matrix"]
    assert "hsi" in dz.shown_inputs("sad", True, True) and "hsi" in required_inputs("joint", False)
    for kind in ("swdd", dz.TRACE_ONLY, dz.SAD_TRACE):
        assert not {"hsi", "comm_matrix"} & set(required_inputs(kind, True, True))
    sad = make_task(store, root, kind="sad")
    for key in ("chip_spec", "hsi", "comm_matrix"):
        sad["inputs"][key] = {"paths": [], "candidates": [], "source": ""}
    lost = [p for p in problems_before_start(sad) if p.startswith("缺少必需输入")]
    assert lost == [f"缺少必需输入：{x}" for x in ("软件需求规范 SRS", "芯片规格说明书", "通信矩阵")]
    assert not [p for p in dz.problems_before_resume(sad, "revise") if p.startswith("缺少必需输入")]
    task = make_task(store, root, kind="srs")
    assert problems_before_start(task) == []
    for key in ("hsi", "comm_matrix"):
        task["inputs"][key] = {"paths": [], "candidates": [], "source": ""}
    missing = ["缺少必需输入：软硬件接口 HSI", "缺少必需输入：通信矩阵"]
    assert problems_before_start(task) == dz.problems_before_resume(task, "gen_srs") == missing
    assert dz.problems_before_resume(task, "revise") == dz.problems_before_resume(task, "export") == []


def test_a_scan_opens_only_what_can_be_a_template(tmp_path, monkeypatch):
    """A scan took 6 seconds and offered 8 templates (user, 2026-12-29): the project's own SRS has the same document
    name as the company form. The file called a template is it; files are opened only when several are left."""
    asked = []
    monkeypatch.setattr(dz, "_check_template", lambda form, p: asked.append(Path(p).name) or
                        (["不能用"] if "坏" in p else []))
    names = ["甲_软件需求规格说明书_V1.0.docx", "甲_软件需求规格说明书_V1.1.docx", "软件需求规格说明书模板_V3.docx"]
    for n in names + ["坏模板.docx", "旧模板.doc"]:
        (tmp_path / n).write_text(n, encoding="utf-8")
    p = {n: (tmp_path / n).as_posix() for n in names + ["坏模板.docx", "旧模板.doc"]}
    assert dz.pick_forms({"srs_template": [p[n] for n in names]})["srs_template"] == [p[names[2]]] and not asked
    # several called a template: opened, once per version of the file
    for _ in range(2):
        assert dz.pick_forms({"srs_template": [p[names[2]], p["坏模板.docx"]]})["srs_template"] == [p[names[2]]]
    assert sorted(asked) == sorted([names[2], "坏模板.docx"])
    # none is called one (the company SAD form): all stay; a .doc is not converted for a scan
    asked.clear()
    assert len(dz.pick_forms({"sad_template": [p[n] for n in names[:2]]})["sad_template"]) == 2 and len(asked) == 2
    asked.clear()
    assert len(dz.pick_forms({"srs_template": [p[names[2]], p["旧模板.doc"]]})["srs_template"]) == 2
    assert "旧模板.doc" not in asked


def test_the_architecture_takes_the_functional_safety_documents(tmp_path):
    """User request 2026-12-29. They are known by their usual short names too, and .git is not searched."""
    for rel in ("产品需求/甲_FSR_V1.docx", "系统需求/甲_TSR&TSC_V1.docx", "软件需求/功能安全控制器软件需求规范.md",
                ".git/功能安全/x.docx", "通信矩阵/CAN_Matrix.xlsx"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(rel, encoding="utf-8")
    for kind in ("srs", "sad"):
        got = scan(kind, tmp_path)["inputs"]
        assert {"甲_FSR_V1.docx", "甲_TSR&TSC_V1.docx"} <= {Path(p).name for p in got["safety_req"]}, kind
        assert not any("/.git/" in p for v in got.values() for p in v)
    assert [Path(p).name for p in got["srs"]] == ["功能安全控制器软件需求规范.md"] and "srs" not in str(got["safety_req"])
    assert "safety_req" in input_keys("sad") and "safety_req" not in required_inputs("sad", False)


def test_an_srs_leaves_the_components_to_the_architecture_and_requirements_already_there_alone(env, tmp_path):
    """User decision 2026-12-30: requirements are verified by black-box tests; only what is newly written follows that."""
    h, root, store, flow, scripts = env
    task = make_task(store, root, kind="srs")
    prompt = dz.gen_prompt(task, "srs", Path("job.json"))
    assert "「写到哪一层」" in prompt and "软件组件划分、任务划分、中断优先级、存储地址归软件架构" in prompt
    assert "建议分解" not in prompt and "「写到哪一层」" not in dz.gen_prompt(task, "sad", Path("job.json"))
    assert dz.earlier_md(task, "srs") == "" and "--earlier" not in prompt      # nothing was there before
    md = Path(dz.out_dir(task, "srs")) / dz.out_names(task, "srs")["md"]
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("# 旧 SRS\n", encoding="utf-8")
    task["backup"] = flow._backup(task)
    old = dz.earlier_md(task, "srs")
    assert Path(old).read_text(encoding="utf-8") == "# 旧 SRS\n" and f"--earlier {old}" in dz.gen_prompt(task, "srs", Path("j"))
    flow._structure_gate(task, md)
    call = [c for c in scripts.calls if c[1] == "check_srs_structure.py"][-1][2]
    assert call[call.index("--earlier") + 1] == old
    assert f"（带 `--earlier {old}`）" in srs_check.fix_prompt("a.md", [], ["甲"], earlier=old)
    # only a Word file was there: what it says is the earlier version
    md.unlink()
    shutil.rmtree(task["backup"])
    d = docx.Document()
    d.add_heading("旧的 Word", 1)
    d.save(str(md.with_name(dz.out_names(task, "srs")["docx"])))
    task["backup"] = flow._backup(task)
    assert dz.earlier_md(task, "srs") == "" and flow._seed_from_word(task, "srs")
    assert "旧的 Word" in Path(dz.earlier_md(task, "srs")).read_text(encoding="utf-8")


def test_nothing_is_asked_about_the_design_and_a_note_reaches_the_agent(env):
    """User decision 2026-12-29: 范围决定 is gone; the agent settles those from the inputs, AUTOSAR only on evidence, and
    says so; what a person wants in particular is a 补充说明."""
    h, root, store, flow, _ = env
    for kind in ("srs", "sad", "joint"):
        task = make_task(store, root, kind=kind)
        assert {r["kind"] for r in gap_rows(task)} == {"input"}
        assert not any("AUTOSAR" in p or "决策" in p for p in problems_before_start(task))
        for doc in dz.docs_of(kind):
            job, prompt = dz.build_job(task, doc), dz.gen_prompt(task, doc, Path("job.json"))
            assert "note" not in job and "`note`" not in prompt and "设计决定从输入确定" in prompt
            assert not {d["key"] for d in job["decisions"]} & set(dz.OLD_DECISIONS)
            assert ("默认不采用 AUTOSAR" in prompt) == ("`platform`" in prompt) == (doc == "sad")
            task["note"] = " 调度用裸机前后台 "
            assert dz.build_job(task, doc)["note"] == "调度用裸机前后台" and "优先于各输入" in dz.gen_prompt(task, doc, Path("j"))
            task.pop("note")
    assert "platform" in dz.SAD_RESULT_SCHEMA["required"] and "platform" not in dz.RESULT_SCHEMA["properties"]
    sad = make_task(store, root, kind="sad")
    sad["inputs"]["srs"] = {"paths": [(root / "src/main.c").as_posix()]}
    store.save(sad)
    flow.confirm(sad["id"], {})
    run_all(flow)
    assert "不采用 AUTOSAR" in store.load(sad["id"])["results"]["sad"]["platform"]


def test_scope_decisions_of_an_older_task_become_its_note(env):
    h, root, store, flow, _ = env
    task = make_task(store, root, kind="sad")
    task["decisions"] = {"autosar": {"choice": "decision", "text": "采用 AUTOSAR Classic"}, "nvm": {"choice": "na", "text": ""},
                         "rtos": {"choice": "tbd"}, "hara": {"choice": "na", "text": ""}}
    assert dz.task_note(task) == "NVM 数据字典：本期不涉及\n架构平台（是否采用 AUTOSAR）：采用 AUTOSAR Classic"
    task["feedback"] = [{"round": 1, "text": "改 3.1"}]
    job = dz.build_revise_job(task)
    assert job["note"] == dz.task_note(task) and [d["key"] for d in job["decisions"]] == ["hara"]   # still told when revising
    task["decisions"]["autosar"] = {"choice": "na", "text": ""}
    assert "不采用 AUTOSAR" in dz.task_note(task)
    task["note"] = ""                                          # cleared on the page: nothing comes back
    assert dz.task_note(task) == ""


def test_gaps_block_start_until_required_inputs_are_there(env):
    h, root, store, flow, _ = env
    task = make_task(store, root, kind="sad")                  # SAD needs an SRS: there is none in the project
    rows = {r["key"]: r for r in gap_rows(task)}
    assert rows["srs"]["state"] == "required"
    assert "brownfield" not in rows and rows["code_root"]["paths"] == [(root / "src").as_posix()]   # the code is followed
    probs = problems_before_start(task)
    assert any("软件需求规范" in p for p in probs)
    with pytest.raises(ActionError):
        flow.confirm(task["id"], {})
    word = make_task(store, root, kind="srs", word=True)
    word["inputs"]["srs_template"] = {"paths": [], "candidates": []}
    assert not any("027" in p or "模板" in p for p in problems_before_start(word))   # the form is optional
    keys = {r["key"]: r for r in gap_rows(word)}
    assert keys["srs_template"]["choice"] == "na" and keys["srs_template"]["text"] == "按内置版式生成"
    assert "srs_template" not in {r["key"] for r in gap_rows(make_task(store, root, kind="srs"))}   # no Word: hidden


def test_joint_design_runs_srs_then_sad_then_checks(env):
    h, root, store, flow, scripts = env
    task = make_task(store, root)
    flow.confirm(task["id"], {"hara": {"choice": "na", "text": ""}})
    assert store.load(task["id"])["status"] == "queued"
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t["history"][-1]
    assert [h["to"] for h in t["history"]] == ["draft", "queued", "gen_srs", "gen_sad", "export", "review", "done"]
    srs, sad = Path(t["results"]["srs"]["md"]), Path(t["results"]["sad"]["md"])
    assert srs.parent == root / "design" and srs.is_file() and sad.is_file()
    job = json.loads((h.runs / t["id"] / "sad_job.json").read_text(encoding="utf-8"))
    assert job["inputs"][0] == {"key": "srs", "label": "软件需求规范 SRS", "path": srs.as_posix(), "source": "步骤传递"}
    assert {"key": "hara", "label": "功能安全 HARA / ASIL", "choice": "na", "text": ""} in job["decisions"]
    assert [g["name"] for g in t["results"]["sad"]["gates"]] == ["双向追溯", "分层自洽", "SAD 结构（所选模板）"]
    assert all(g["ok"] for g in t["results"]["sad"]["gates"])
    assert t["results"]["sad"]["tbd"] >= 1                     # counted from the document itself
    assert not any(c[1] == "render_diagrams.py" for c in scripts.calls)   # no Word asked


def test_word_output_is_built_on_the_chosen_company_form_and_renders_with_the_plantuml_shim(env):
    """User decision 2026-12-19: a chosen 027 / 032 form is the shell of the Word file; none, the built-in layout."""
    h, root, store, flow, scripts = env
    task = make_task(store, root, kind="joint", word=True)
    tpl = task["inputs"]["srs_template"]["paths"][0]
    task["inputs"]["sad_template"] = {"paths": [], "candidates": []}      # no 032: the built-in layout
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert Path(t["results"]["srs"]["docx"]).is_file() and Path(t["results"]["sad"]["docx"]).is_file()
    builds = {c[1]: c[2] for c in scripts.calls if c[1].startswith("build_")}
    assert list(builds) == ["build_srs_docx.py", "build_sad_docx.py"]
    assert builds["build_srs_docx.py"][-2:] == ["--template", tpl] and "--template" not in builds["build_sad_docx.py"]
    job = json.loads((h.runs / t["id"] / "srs_job.json").read_text(encoding="utf-8"))
    assert not any("template" in i["key"] and "trace" not in i["key"] for i in job["inputs"])   # not the agent's
    renders = [c for c in scripts.calls if c[1] == "render_diagrams.py"]
    assert renders and all(c[3] == "C:/shim" for c in renders)


def test_the_srs_structure_is_checked_and_what_the_template_changed_in_word_is_listed(env):
    """A chapter the template does not have was left out of the Word file without a word on the task page."""
    h, root, store, flow, scripts = env
    run = scripts.run
    found = lambda errors, hints=(), n=2: json.dumps({"errors": errors, "notes": [], "hints": list(hints), "requirements": n})  # noqa: E731
    result = {"check": (1, found(["模板没有的章节「3.2 法规要求」"]))}

    def fake(skill, script, args, **kw):
        code, out = run(skill, script, args, **kw)
        if script == "check_srs_structure.py":
            return result["check"]
        if script == "build_srs_docx.py":
            return 0, "已生成：a.docx\n  - 模板没有章节「法规要求」，没有写入（含正文）"
        return code, out
    scripts.run = fake
    task = make_task(store, root, kind="srs", word=True)
    tpl = task["inputs"]["srs_template"]["paths"][0]
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")                        # shown, not failing the task
    res = t["results"]["srs"]
    assert res["docx_notes"] == ["模板没有章节「法规要求」，没有写入（含正文）"]
    assert res["gates"][0]["name"] == "SRS 结构（所选模板）" and res["gates"][0]["ok"] is False
    assert "3.2 法规要求" in res["gates"][0]["output"]
    check = next(c for c in scripts.calls if c[1] == "check_srs_structure.py")
    assert [Path(check[2][0]).as_posix(), *check[2][1:]] == [
        res["md"], "--template", tpl, "--hsi", task["inputs"]["hsi"]["paths"][0], "--json"]
    md = Path(res["md"])
    result["check"] = (1, "Traceback (most recent call last):")               # the script broke, not the document
    assert flow._structure_gate(t, md)["ok"] is None
    result["check"] = (3, "不能对照：模板里没有识别到标题层级")
    assert flow._structure_gate(t, md)["ok"] is None
    result["check"] = (1, found([f"差异{i}" for i in range(30)], ["接口「电压」只在一侧"]))    # the list is cut, never the hints
    gate = flow._structure_gate(t, md)
    assert gate["ok"] is False and "还有 10 处" in gate["output"] and gate["hints"] == ["接口「电压」只在一侧"]
    result["check"] = (0, found([], n=0))                                     # nothing was compared: no pass
    gate = flow._structure_gate(t, md)
    assert gate["ok"] is None and "没有读到需求表" in gate["output"]
    result["check"] = (0, found([], ["接口「电压」只在一侧"]))
    assert flow._structure_gate(t, md)["hints"] and flow._structure_gate(t, md)["ok"] is True
    t["inputs"]["srs_template"]["paths"] = []
    gate = flow._structure_gate(t, md)
    assert gate["ok"] is True and gate["name"] == "SRS 结构（默认结构）" and "--template" not in scripts.calls[-1][2]


def test_what_the_check_finds_goes_back_to_the_agent_before_a_person_sees_it(env):
    """User request 2026-12-28: tables and interface figure are compared and corrected by themselves, not by a person."""
    h, root, store, flow, scripts = env
    run, inner, asked = scripts.run, flow.runner, []
    state = {"left": ["接口「电压」只在一侧", "图上没有连线：甲 → 乙"], "drop": 1}
    scripts.run = lambda skill, script, args, **kw: (0, json.dumps(
        {"errors": [], "notes": [], "hints": state["left"], "requirements": 2})) if script == "check_srs_structure.py" \
        else run(skill, script, args, **kw)

    def runner(agent, spec, prompt, **kw):
        if kw["schema"] is not dz.srs_check.FIX_SCHEMA:
            return inner(agent, spec, prompt, **kw)
        asked.append(prompt)
        state["left"] = state["left"][state["drop"]:]
        return dz_result({"summary": "", "changes": [f"改动{len(asked)}"], "not_done": []})
    flow.runner = runner
    task = make_task(store, root, kind="srs")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    res = t["results"]["srs"]
    assert t["status"] == "review" and res["gates"][0]["hints"] == [] and res["gates"][0]["ok"] is True
    assert res["autofix"] == {"rounds": 2, "changes": ["改动1", "改动2"], "not_done": [], "left": []}
    assert "接口「电压」只在一侧" in asked[0] and "接口「电压」只在一侧" not in asked[1]
    assert [r.get("fix") for r in t["runs"]] == [None, 1, 2]
    # one that cannot be corrected is asked once, and is shown after that
    state.update(left=["图没有图源"], drop=0)
    asked.clear()
    task = make_task(store, root, kind="srs", out=root / "design2")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    assert len(asked) == 1 and t["status"] == "review" and t["results"]["srs"]["gates"][0]["hints"] == ["图没有图源"]


def sad_checks(flow, scripts, left):
    """Scripts whose check_sad_structure.py finds what is in `left`, a runner that corrects one item a round, the
    prompts it was asked."""
    run, inner, asked = scripts.run, flow.runner, []

    def fake(skill, script, args, **kw):
        code, out = run(skill, script, args, **kw)
        if script == "check_sad_structure.py":
            return (1 if left else 0), json.dumps({"errors": left, "notes": [], "sections": 9})
        if script == "build_sad_docx.py":
            return 0, "已生成：a.docx\n  - 模板没有章节「法规要求」，也没有对应的位置，保留在文末"
        return code, out

    def runner(agent, spec, prompt, **kw):
        if kw["schema"] is not dz.srs_check.FIX_SCHEMA:
            return inner(agent, spec, prompt, **kw)
        asked.append(prompt)
        del left[:1]
        return dz_result({"summary": "", "changes": [f"改动{len(asked)}"], "not_done": []})
    scripts.run, flow.runner = fake, runner
    return asked


def test_the_architecture_follows_the_chosen_template_too(env):
    """User request 2026-12-29: as the SRS -- the agent gets the template, what differs goes back to it, what adapting
    the Word file changed is listed."""
    h, root, store, flow, scripts = env
    asked = sad_checks(flow, scripts, ["缺少模板章节「网络安全设计」", "章节顺序与模板不同：「2 架构」"])
    task = make_task(store, root, kind="sad", word=True)
    task["inputs"]["srs"] = {"paths": [str(root / "系统需求/SYS-001 系统功能需求.docx")]}
    store.save(task)
    tpl = task["inputs"]["sad_template"]["paths"][0]
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    assert t["status"] == "review", t.get("fail_reason")
    res = t["results"]["sad"]
    assert json.loads((h.runs / t["id"] / "sad_job.json").read_text(encoding="utf-8"))["template"] == tpl
    assert "check_sad_structure.py（带 `--template`" in dz.gen_prompt(t, "sad", Path("j.json"))
    assert res["autofix"] == {"rounds": 2, "changes": ["改动1", "改动2"], "not_done": [], "left": []}
    assert "缺少模板章节「网络安全设计」" in asked[0] and "网络安全设计" not in asked[1] and tpl in asked[0]
    gate = res["gates"][2]
    assert gate["name"] == "SAD 结构（所选模板）" and gate["ok"] is True and "差异 0 处" in gate["output"]
    assert res["docx_notes"] == ["模板没有章节「法规要求」，也没有对应的位置，保留在文末"]
    # a script that fails is not a document that fails
    run = scripts.run
    scripts.run = lambda *a, **k: (1, "Traceback (most recent call last):")
    assert flow._sad_gate(t, Path(res["md"]))["ok"] is None
    scripts.run = run
    # changed after 验收不通过: only what the change brought in, compared with the version before it
    calls = len(scripts.calls)
    flow.feedback(t["id"], "补充一节")
    run_all(flow, accept=False)
    checks = [c[2] for c in scripts.calls[calls:] if c[1] == "check_sad_structure.py"]
    before = Path(checks[0][checks[0].index("--baseline") + 1])
    assert before.is_file() and "补充一节" not in before.read_text(encoding="utf-8") and "--baseline" not in checks[-1]
    job = json.loads(next((h.runs / t["id"]).glob("revise*job*.json")).read_text(encoding="utf-8"))
    assert job["template"] == tpl and not any(i["key"].endswith("_template") for i in job["inputs"])


def test_an_architecture_without_a_template_is_compared_with_the_default_structure_only_when_it_is_new(env):
    h, root, store, flow, scripts = env
    asked = sad_checks(flow, scripts, [])
    task = make_task(store, root, kind="sad", word=True)
    task["inputs"].update(srs={"paths": [str(root / "系统需求/SYS-001 系统功能需求.docx")]}, sad_template={"paths": []})
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert t["results"]["sad"]["gates"][2]["name"] == "SAD 结构（默认结构）" and not asked
    t["results"]["sad"]["updated_from"] = "旧架构.md"           # it was there before: its own structure stays
    assert not dz.sad_structure_applies(t)
    t["inputs"]["sad_template"]["paths"] = ["x.docx"]
    assert dz.sad_structure_applies(t)


def test_the_interface_figure_is_drawn_by_the_workbench_and_a_failure_is_shown(env, monkeypatch):
    """User decision 2026-12-28: from the input / output tables, into the task's picture folder."""
    from test_interface_figure import srs
    h, root, store, flow, scripts = env
    inner = flow.runner

    def runner(agent, spec, prompt, **kw):
        r = inner(agent, spec, prompt, **kw)
        for md in (root / "design").rglob("*_SRS.md"):
            srs(md)
        return r
    flow.runner = runner
    task = make_task(store, root, kind="srs", out=root / "design")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    md = Path(t["results"]["srs"]["md"])
    assert t["status"] == "review" and "figure" not in t["results"]["srs"]["autofix"]
    assert (md.parent / "srs_images" / "功能间接口图.vsdx").is_file()
    assert "(srs_images/功能间接口图.png)" in md.read_text(encoding="utf-8")
    monkeypatch.setattr(dz.srs_check, "draw", lambda *a: "功能间接口图没有生成：缺少 Pillow")
    task = make_task(store, root, kind="srs", out=root / "design2")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    assert t["status"] == "review" and "缺少 Pillow" in t["results"]["srs"]["autofix"]["figure"]


def test_the_hardware_figure_is_drawn_from_the_hsi_and_its_contradictions_are_confirmed_by_a_person(env):
    """User decision 2026-12-28: chapter 软/硬件环境 from the HSI chosen for the task."""
    from test_hardware_figure import doc, hsi
    h, root, store, flow, scripts = env
    inner, asked = flow.runner, []
    x = hsi(root / "HSI" / "端口定义.xlsx")
    run = scripts.run
    scripts.run = lambda skill, script, args, **kw: (asked.append(args) or (0, json.dumps(
        {"errors": [], "notes": [], "hints": [], "requirements": 2, "source": ["PA2 分给了两个信号"]}))) \
        if script == "check_srs_structure.py" else run(skill, script, args, **kw)

    def runner(agent, spec, prompt, **kw):
        r = inner(agent, spec, prompt, **kw)
        for md in (root / "design").rglob("*_SRS.md"):
            doc(md)
        return r
    flow.runner = runner
    task = make_task(store, root, kind="srs", out=root / "design")
    task["inputs"]["hsi"] = {"paths": [str(x)], "source": "手动选择"}
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    assert t["status"] == "review" and "figure" not in t["results"]["srs"]["autofix"]
    md = Path(t["results"]["srs"]["md"])
    assert "(srs_images/硬件环境图.png)" in md.read_text(encoding="utf-8") and (md.parent / "srs_images" / "硬件环境图.vsdx").is_file()
    assert asked and all(a[a.index("--hsi") + 1] == str(x) for a in asked)
    mine = [c for c in dz.conflict_items(t) if c["item"].startswith("HSI 自身矛盾")]
    assert len(mine) == 1 and "PA2 分给了两个信号" in mine[0]["document"] and mine[0]["choice"] == ""


def dz_result(data):
    from orchestrator.agents import AgentResult
    return AgentResult(ok=True, attempts=1, duration_s=0.1, logs=[], data=data)


def test_a_diagram_that_did_not_render_still_gives_the_word_file_with_a_warning(env):
    """The skills return 1 when a diagram was not rendered (WSL2 support, 2026-12-22): the Word file is still built,
    the diagram stays as code and is listed first (user decision 2026-12-22); no rendered Markdown fails the export."""
    h, root, store, flow, scripts = env
    scripts.render_code = 1
    task = make_task(store, root, kind="joint", word=True)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    for doc in ("srs", "sad"):
        assert Path(t["results"][doc]["docx"]).is_file()
        assert t["results"][doc]["render_warnings"][0].startswith("1 个图未渲染：Word 里这些图保留为代码")
    scripts.render_code = 2                                                   # the script itself failed
    task = make_task(store, root, kind="srs", word=True)
    flow.confirm(task["id"], {})
    run_all(flow)
    assert store.load(task["id"])["status"] == "failed"


def test_chosen_forms_are_remembered_and_checked_against_the_aligned_version(env, tmp_path):
    from orchestrator.design import check_template, remember_templates, remembered_templates
    from tests.test_template_shell import form
    h, root, store, flow, _ = env
    good, bad = form(tmp_path / "027.docx", "srs"), form(tmp_path / "037.docx", "swdd")
    assert check_template("srs", str(good)) == []
    assert check_template("srs", str(bad))                               # a 037 form is no SRS shell
    remember_templates(h, {"srs_template": {"paths": [str(good)]}, "sad_template": {"paths": []}})
    assert remembered_templates(h) == {"srs_template": str(good)}


def test_a_failed_step_is_retried_from_that_step_and_cancel_stops_it(env):
    h, root, store, flow, _ = env
    calls = []

    def flaky(agent, spec, prompt, **kw):
        calls.append(prompt)
        if "gen_sad" in str(kw["log_base"]) and len(calls) == 2:
            return AgentResult(ok=False, error_kind="timeout", error="超时")
        return fake_design_runner(agent, spec, prompt, **kw)
    flow.runner = flaky
    task = make_task(store, root)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "failed" and t["failed_step"] == "gen_sad" and "超时" in t["fail_reason"]
    flow.retry(task["id"])
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done" and len(calls) == 3              # the SRS was not generated again
    other = make_task(store, root, kind="srs")
    flow.confirm(other["id"], {})
    assert flow.cancel(other["id"]) == "已取消" and store.load(other["id"])["status"] == "cancelled"
    third = make_task(store, root, kind="srs")
    flow.confirm(third["id"], {})
    flow.tick()                                                   # queued -> gen_srs
    control.request(h.runs, third["id"], "cancel", "不要了")
    flow.tick()
    assert store.load(third["id"])["status"] == "cancelled"


def test_design_and_development_share_one_processing_slot(env, tmp_path):
    h, root, dstore, flow, _ = env
    s = Store(h.requirements, h.events)
    wf = Workflow(s, FakeExecutor(), 3, runs_dir=h.runs)
    sched = Scheduler(wf, flow)
    task = make_task(dstore, root, kind="srs")
    flow.confirm(task["id"], {})                                   # queued first
    t = dstore.load(task["id"])
    t["queued_at"] = "2000-01-01T00:00:00+08:00"                  # (both in the same second otherwise)
    dstore.save(t)
    req = s.create(title="长按", description="d", acceptance_criteria=["c"], project="demo")
    assert sched.tick() == f"{task['id']}: queued -> gen_srs"     # the earlier one starts
    assert wf.tick() is None and s.load(req["id"])["status"] == "new"   # development waits while design runs
    for _ in range(10):
        if dstore.load(task["id"])["status"] == "review":
            break
        sched.tick()
    assert dstore.load(task["id"])["status"] == "review"
    assert sched.tick() == f"{req['id']}: new -> design_a"            # waiting for acceptance holds no slot
    second = make_task(dstore, root, kind="srs")
    flow.confirm(second["id"], {})
    assert flow.tick() is None and dstore.load(second["id"])["status"] == "queued"   # and the other way round


def test_plantuml_jar_runs_through_a_shim(tmp_path, monkeypatch):
    h = Home(tmp_path / "home")
    jar = tmp_path / "plantuml-mit-1.2025.8.jar"
    jar.write_bytes(b"jar")
    monkeypatch.setattr("orchestrator.design.shutil.which", lambda n: "C:/java/bin/java.exe" if n == "java" else None)
    d, problem = plantuml_shim(h, {"tools": {"plantuml_jar": str(jar)}})
    assert problem == "" and (Path(d) / "plantuml.cmd").read_text(encoding="utf-8").startswith('@"C:/java/bin/java.exe" -jar')
    monkeypatch.setenv("PATH", str(jar))
    assert plantuml_shim(h, {})[1] == ""                           # a jar listed on PATH counts too
    monkeypatch.setenv("PATH", "")
    assert "找不到 PlantUML" in plantuml_shim(h, {})[1]


def test_a_removed_file_stays_out_after_a_rescan_and_sad_drafts_are_no_block_diagrams(tmp_path):
    """User request 2026-12-19: an × after each file takes it out; the scan filed every "…架构…" document (SAD drafts
    in 软件架构/) as a hardware block diagram."""
    from orchestrator.design import remove_path
    root = project_dir(tmp_path)
    for rel in ("软件架构/整机_统一分层架构设计_V0.5.md", "硬件架构/系统框图.vsdx"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x")
    found = scan("srs", root)["inputs"]
    assert found["hw_arch"] == [(root / "硬件架构/系统框图.vsdx").as_posix()]
    rows = merge_scan({}, found)
    hsi = rows["hsi"]["paths"][0]
    rows["hsi"] = remove_path(rows["hsi"], hsi)
    assert rows["hsi"]["paths"] == [] and rows["hsi"]["source"] == ""
    again = merge_scan(rows, scan("srs", root)["inputs"])
    assert again["hsi"]["paths"] == [] and hsi in again["hsi"]["candidates"]     # not added back


def test_joint_design_writes_each_document_to_its_own_folder(env):
    """User rule 2026-12-19: SRS to <project>/aspice/swe.1, SAD to <project>/aspice/swe.2 by default."""
    from orchestrator.design import default_out, out_dir
    h, root, store, flow, _ = env
    assert default_out("D:/fw", "srs") == "D:/fw/aspice/swe.1" and default_out("D:/fw", "sad") == "D:/fw/aspice/swe.2"
    inputs = merge_scan({}, scan("joint", root)["inputs"])
    task = store.create(kind="joint", title="诊断", project="", root=str(root), word=False, inputs=inputs,
                        output_dirs={d: default_out(root, d) for d in ("srs", "sad")})
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert Path(t["results"]["srs"]["md"]).parent == root / "aspice" / "swe.1"
    assert Path(t["results"]["sad"]["md"]).parent == root / "aspice" / "swe.2"
    assert out_dir({"output_dir": "D:/old"}, "sad") == "D:/old"          # tasks from before keep their one folder


# ---------------------------------------------------------------- 软件详细设计 (user request 2026-12-19)
def swdd_project(tmp_path: Path) -> Path:
    root = tmp_path / "fw"
    for rel in ("Source/ModA/moda.c", "Source/ModA/moda.h", "Source/ModB/modb.c", "Source/main.c",
                "unit_test/ModA/test_moda.c", "Debug/gen.c", "aspice/swe.2/fw_SAD.md", "aspice/swe.2/fw_SAD.rendered.md"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("int x;\n", encoding="utf-8")
    return root


class SwddScripts(FakeScripts):
    def run(self, skill, script, args, path_first=None, timeout=900):
        self.calls.append((skill, script, args, path_first))
        if script == "md_to_docx.py":
            folder = Path(args[args.index("--swdd-root") + 1]) / args[-1]
            for md in folder.glob("*.md"):
                md.with_suffix(".docx").write_bytes(b"docx")
            return 0, "已生成\n  - 模板的章节「配置说明」SWDD 里没有，写了待补充"
        return 0, ""


def swdd_task(store, root, modules, word=False, prefix="fw"):
    from orchestrator.design import default_out
    rows = merge_scan({}, scan("swdd", root)["inputs"])
    rows["modules"] = {**rows["modules"], "paths": [(root / m).as_posix() for m in modules], "source": "手动选择"}
    return store.create(kind="swdd", title="fw软件详细设计", project="fw", root=str(root), word=word, inputs=rows,
                        output_dirs={"swdd": default_out(root, "swdd")}, prefix=prefix)


def test_swdd_scan_lists_the_modules_and_the_sad_and_picks_no_module_by_itself(tmp_path):
    root = swdd_project(tmp_path)
    found = scan("swdd", root)
    assert not found["error"]
    ins = found["inputs"]
    assert ins["modules"] == [(root / "Source/ModA").as_posix(), (root / "Source/ModB").as_posix()]   # not unit_test/Debug
    assert ins["sad_doc"] == [(root / "aspice/swe.2/fw_SAD.md").as_posix()]
    rows = merge_scan({}, ins)
    assert rows["modules"]["paths"] == [] and rows["sad_doc"]["paths"] == ins["sad_doc"]   # each module is an agent run
    (root / "App/Ctrl").mkdir(parents=True)
    (root / "App/Ctrl/ctrl.c").write_text("int c;\n", encoding="utf-8")
    own = scan("swdd", root, {"repo": str(root), "module_roots": ["App"]})["inputs"]["modules"]
    assert own == [(root / "App/Ctrl").as_posix()]                               # the project's setting wins
    other = scan("swdd", root, {"repo": str(tmp_path / "elsewhere"), "module_roots": ["App"]})["inputs"]["modules"]
    assert (root / "Source/ModA").as_posix() in other                            # only for the project's own folder
    store = DesignStore(Home(tmp_path / "home"))
    task = store.create(kind="swdd", title="t", project="", root=str(root), word=False, inputs=rows,
                        output_dirs={"swdd": str(root / "aspice/swe.3")})
    assert "请选择要生成详细设计的模块" in problems_before_start(task)


def test_swdd_generates_one_document_per_module_into_swe3(tmp_path):
    h = Home(tmp_path / "home")
    root = swdd_project(tmp_path)
    store = DesignStore(h)
    calls = []

    def runner(agent, spec, prompt, **kw):
        calls.append((prompt, kw))
        return fake_design_runner(agent, spec, prompt, **kw)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=runner,
                      scripts=SwddScripts())
    task = swdd_task(store, root, ["Source/ModA", "Source/ModB"])
    rows = {r["key"]: r for r in gap_rows(task)}
    assert rows["modules"]["state"] == "found" and rows["supplements"]["text"] == "不使用"
    assert not problems_before_start(task)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert [x["to"] for x in t["history"]] == ["draft", "queued", "gen_swdd", "gen_swdd", "export", "review", "done"]
    for m in ("ModA", "ModB"):
        md = root / "aspice/swe.3" / m / f"fw_{m}_Software_Detailed_Design_Document_EN.md"
        assert t["results"]["swdd"]["modules"][m]["md"] == md.as_posix() and md.is_file()
    job = json.loads((h.runs / t["id"] / "swdd_ModA_job.json").read_text(encoding="utf-8"))
    assert job["module"] == {"name": "ModA", "path": (root / "Source/ModA").as_posix()} and job["prefix"] == "fw"
    assert job["sad"] == (root / "aspice/swe.2/fw_SAD.md").as_posix() and job["existing"] is False
    assert job["cscope"]["db"].startswith((h.runs / t["id"]).as_posix())         # not in the project
    files = (h.runs / t["id"] / "cscope.files").read_text(encoding="utf-8").split()
    assert (root / "Source/ModA/moda.c").as_posix() in files and not any("unit_test" in f for f in files)
    prompt, kw = calls[0]
    assert "swdd-generator" in prompt and "工作台调用模式" in prompt
    assert kw["workdir"] == root / "aspice/swe.3/ModA" and root.as_posix() in kw["policy"].add_dirs
    assert "Bash(cscope *)" in kw["policy"].allowed_tools


def test_swdd_sources_in_folders_with_spaces_reach_cscope_through_links(tmp_path):
    """Lesson 70: cscope cannot read back a database whose file paths contain a space; the links live only while the
    agent runs (a later clean-up of the run folder must never follow them into the project)."""
    h = Home(tmp_path / "home")
    root = swdd_project(tmp_path)
    (root / "Source/ModA/Sub Dir").mkdir()
    (root / "Source/ModA/Sub Dir/deep.c").write_text("int d;\n", encoding="utf-8")
    store = DesignStore(h)
    seen = {}

    def runner(agent, spec, prompt, **kw):
        job = json.loads(Path(prompt.split("任务文件：")[1].split("。")[0]).read_text(encoding="utf-8"))
        files = Path(job["cscope"]["files"]).read_text(encoding="utf-8").split("\n")
        seen.update(job=job, files=files, reachable=all(Path(f).is_file() for f in files if f))
        return fake_design_runner(agent, spec, prompt, **kw)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=runner,
                      scripts=SwddScripts())
    task = swdd_task(store, root, ["Source/ModA"])
    flow.confirm(task["id"], {})
    run_all(flow)
    assert store.load(task["id"])["status"] == "done"
    links = h.runs / task["id"] / "cs"
    assert seen["job"]["cscope"]["path_map"] == {(links / "d1").as_posix(): (root / "Source/ModA/Sub Dir").as_posix()}
    assert not any(" " in f for f in seen["files"]) and seen["reachable"]
    assert (links / "d1" / "deep.c").as_posix() in seen["files"]
    assert not links.exists() and (root / "Source/ModA/Sub Dir/deep.c").is_file()


def test_swdd_retry_goes_on_with_the_modules_not_done_and_word_uses_the_skill_scripts(tmp_path):
    h = Home(tmp_path / "home")
    root = swdd_project(tmp_path)
    store = DesignStore(h)
    scripts = SwddScripts()
    seen = []

    def flaky(agent, spec, prompt, **kw):
        seen.append(Path(kw["workdir"]).name)
        if Path(kw["workdir"]).name == "ModB" and seen.count("ModB") == 1:
            return AgentResult(ok=False, error_kind="timeout", error="超时")
        return fake_design_runner(agent, spec, prompt, **kw)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=flaky, scripts=scripts)
    task = swdd_task(store, root, ["Source/ModA", "Source/ModB"], word=True)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "failed" and t["failed_step"] == "gen_swdd" and "ModB" in t["fail_reason"]
    flow.retry(task["id"])
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert seen == ["ModA", "ModB", "ModB"]                                       # ModA was not generated again
    used = [(c[1], c[2][-1]) for c in scripts.calls]
    assert ("extract_diagrams.py", "ModA") in used and ("md_to_docx.py", "ModB") in used
    assert all(c[3] == "C:/shim" for c in scripts.calls if c[1] == "extract_diagrams.py")
    assert Path(t["results"]["swdd"]["modules"]["ModA"]["docx"]).is_file()
    assert [m["docx_notes"] for m in t["results"]["swdd"]["modules"].values()] == [["模板的章节「配置说明」SWDD 里没有，写了待补充"], []]   # listed once
    again = flow.update_draft(task["id"])                                          # 重新生成 starts from scratch
    flow.confirm(again["id"], {})
    assert store.load(task["id"])["results"] == {}


def test_what_the_swdd_template_adds_is_written_and_the_rest_given_back(tmp_path):
    """User request 2026-12-30: the job names the chapters only the template has with their instructions; what the
    document then lacks goes back to the agent, and a limit in that round pauses the module instead of finishing it."""
    from orchestrator import srs_check
    h, root, store = Home(tmp_path / "home"), swdd_project(tmp_path), DesignStore(Home(tmp_path / "home"))
    tpl = tmp_path / "037.docx"
    tpl.write_bytes(b"x")
    added = [{"chapter": "", "title": "配置说明", "asks": "说明配置项由谁修改", "parts": []}]
    lack = "缺少模板章节「配置说明」；编写说明：说明配置项由谁修改"

    class Diff(SwddScripts):
        def run(self, skill, script, args, path_first=None, timeout=900):
            if script == "template_diff.py" and "--added" in args:
                return 0, json.dumps({"added": added}, ensure_ascii=False)
            if script == "template_diff.py":
                ok = "由标定人员修改" in Path(args[-1]).read_text(encoding="utf-8")
                return (0 if ok else 1), json.dumps({"errors": [] if ok else [lack]}, ensure_ascii=False)
            return super().run(skill, script, args, path_first, timeout)
    PROMPT_MD = re.compile("软件详细设计 `(.+?)`")
    prompts, limited = [], [True]

    def runner(agent, spec, prompt, **kw):
        prompts.append(prompt)
        if kw["schema"] is not srs_check.FIX_SCHEMA:
            return fake_design_runner(agent, spec, prompt, **{k: v for k, v in kw.items() if k != "resume"})
        if limited:
            limited.clear()
            return AgentResult(ok=False, error_kind="quota", error="You've hit your 5-hour limit", session_id="s1")
        md = Path(PROMPT_MD.search(prompts[1]).group(1))
        md.write_text(md.read_text(encoding="utf-8") + "\n## 4 配置说明\n\n由标定人员修改。\n", encoding="utf-8")
        return AgentResult(ok=True, data={"summary": "补了", "changes": ["补写 4 配置说明"], "not_done": []})
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=runner, scripts=Diff())
    task = swdd_task(store, root, ["Source/ModA"])
    task["inputs"]["swdd_template"] = {"paths": [tpl.as_posix()], "candidates": [], "source": "手动选择"}
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "paused" and t["pause"]["step"] == "gen_swdd", t.get("fail_reason")
    job = json.loads((h.runs / t["id"] / "swdd_ModA_job.json").read_text(encoding="utf-8"))
    assert job["added"] == added and job["template"] == tpl.as_posix()
    assert "章节或小节 1 个（配置说明）" in prompts[0] and "以它为准" in prompts[0] and lack in prompts[1]
    flow.go_on(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert len(prompts) == 3                                 # the document itself was not written again
    assert t["results"]["swdd"]["modules"]["ModA"]["autofix"]["changes"] == ["补写 4 配置说明"]


def test_swdd_modules_with_the_same_folder_name_are_refused(tmp_path):
    root = swdd_project(tmp_path)
    (root / "Other/ModA").mkdir(parents=True)
    (root / "Other/ModA/x.c").write_text("int y;\n", encoding="utf-8")
    task = swdd_task(DesignStore(Home(tmp_path / "home")), root, ["Source/ModA", "Other/ModA"])
    assert any("同名" in p for p in problems_before_start(task))


def test_swdd_diagrams_are_named_after_the_module_directory_not_the_file_name(tmp_path):
    """User rule 2026-12-19: the module name is the directory name only. extract_diagrams.py used to take the last
    all-uppercase segment of the file name, so module "Diag" with prefix "BBS_K311_APP" became "APP"."""
    import importlib.util
    from orchestrator.design import SKILLS
    spec = importlib.util.spec_from_file_location("extract_diagrams", SKILLS / "swdd-generator/scripts/extract_diagrams.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    md = tmp_path / "swdd" / "Diag" / "BBS_K311_APP_Diag_Software_Detailed_Design_Document_EN.md"
    md.parent.mkdir(parents=True)
    md.write_text("#### 2.4.1 Static Diagram Picture\n\n```mermaid\ngraph LR\n  A --> B\n```\n\n"
                  "### 2.6 Dynamic Behavior\n\n```plantuml\n@startuml\nA -> B : f()\n@enduml\n```\n", encoding="utf-8")
    assert mod.module_name_from_md(md) == "Diag"
    assert [name for _, name, _ in mod.extract_blocks(md)] == ["Diag_Static_Diagram", "Diag_Dynamic_Behavior"]


def test_the_shared_task_list_shows_the_queue_in_the_order_the_scheduler_runs_it(env, tmp_path):
    """User request 2026-12-19: one 任务列表 for every board; queued tasks carry their place (第 N 位), computed with
    the scheduler's own rule: returning first, then time, a development item first on a tie."""
    from orchestrator.scheduler import queue_order
    h, root, dstore, flow, _ = env
    s = Store(h.requirements, h.events)
    wf = Workflow(s, FakeExecutor(), 3, runs_dir=h.runs)
    sched = Scheduler(wf, flow)
    old = s.create(title="早", description="d", acceptance_criteria=["c"], project="demo")
    task = make_task(dstore, root, kind="srs")
    flow.confirm(task["id"], {})
    t = dstore.load(task["id"])
    t["queued_at"] = "2000-01-01T00:00:00+08:00"                  # queued before the development item was created
    dstore.save(t)
    new = s.create(title="晚", description="d", acceptance_criteria=["c"], project="demo")
    order = queue_order(s.all(), dstore.all())
    assert order == [task["id"], old["id"], new["id"]]
    assert sched.tick() == f"{task['id']}: queued -> gen_srs"     # the list's first place is the one that starts

    from orchestrator.web import Backend
    h.config.write_text("projects: {}\n", encoding="utf-8")
    rows = Backend(h).task_rows()
    assert [r["id"] for r in rows][:3] == [task["id"], old["id"], new["id"]]   # processing, then 第 1 / 2 位
    assert rows[0]["running"] and rows[0]["url"] == f"/design/{task['id']}" and rows[0]["board"] == "design"
    assert [r["queue_no"] for r in rows[1:3]] == [1, 2] and rows[1]["url"] == f"/req/{old['id']}"


# ------------------------------------------------------------------ 追溯矩阵 (lesson 72)
class TraceScripts(FakeScripts):
    """Fake render / Word, but the real build_trace_matrix.py of the skills."""
    def run(self, skill, script, args, path_first=None, timeout=900):
        if script == "build_trace_matrix.py":
            from orchestrator.design import ScriptRunner
            self.calls.append((skill, script, args, path_first))
            return ScriptRunner(None, {}).run(skill, script, args)
        return super().run(skill, script, args, path_first, timeout)


def test_joint_design_writes_both_trace_matrices_when_asked(tmp_path):
    from tests.test_trace_matrix import template
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    root = project_dir(tmp_path)
    template(root / "AU-QR-R&D-056-软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx",
             ["与系统需求正向", "与系统需求反向", "与系统架构正向", "与系统架构反向"])
    template(root / "AU-QR-R&D-044-软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx",
             ["正向Forward", "反向Backward"])
    store = DesignStore(h)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=fake_design_runner,
                      scripts=TraceScripts())
    inputs = merge_scan({}, scan("joint", root)["inputs"])
    assert inputs["srs_trace_template"]["paths"][0].endswith("056-软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx")
    assert inputs["sad_trace_template"]["paths"][0].endswith("044-软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx")
    plain = store.create(kind="joint", title="诊断服务", project="", root=str(root), output_dir=str(root / "d"),
                         word=False, inputs=inputs)
    assert not {"srs_trace_template", "sad_trace_template"} & {r["key"] for r in gap_rows(plain)}   # not asked: hidden
    task = store.create(kind="joint", title="诊断服务", project="", root=str(root), output_dir=str(root / "d"),
                        word=False, trace=True, inputs={**inputs, "sad_trace_template": {"paths": [], "candidates": []}})
    assert any("软件架构追溯矩阵模板" in p for p in problems_before_start(task))   # asked: the template is required
    assert not any(c.isdigit() for k in INPUTS for c in INPUTS[k]["label"])   # no form numbers on the page
    task["inputs"]["sad_trace_template"] = inputs["sad_trace_template"]
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    srs_tr, sad_tr = t["results"]["srs"]["trace"], t["results"]["sad"]["trace"]
    assert Path(srs_tr["xlsx"]) == root / "d" / "诊断服务_SRS_追溯矩阵.xlsx" and Path(srs_tr["xlsx"]).is_file()
    assert srs_tr["lines"][0].startswith("系统需求 1 条") and srs_tr["gap_count"] == 0
    assert sad_tr["lines"][0] == "软件需求 1 条，已分配到组件 1，覆盖率 100.0%" and Path(sad_tr["xlsx"]).is_file()
    sad_call = next(c for c in flow.scripts.calls if c[1] == "build_trace_matrix.py" and c[0] == "sad-generator")
    assert sad_call[2][sad_call[2].index("--srs") + 1] == t["results"]["srs"]["md"]      # the SRS of this task
    job = json.loads((h.runs / t["id"] / "srs_job.json").read_text(encoding="utf-8"))
    assert not any("trace" in i["key"] for i in job["inputs"] + job["decisions"])    # the agent never sees them


def test_swdd_trace_matrix_covers_the_whole_output_folder(tmp_path):
    from tests.test_trace_matrix import template
    h = Home(tmp_path / "home")
    root = swdd_project(tmp_path)
    template(root / "AU-QR-R&D-042-软件详细设计追溯矩阵Software Detailed Design Traceability Matrix.xlsx",
             ["正向Forward", "反向Backward"])
    (root / "aspice/swe.2/fw_SAD.md").write_text(
        "| 组件ID | 组件名 | 实现需求 |\n|---|---|---|\n| C-APP | 应用 | X_SRS_A_001 |\n| C-COM | 通信 | X_SRS_A_002 |\n",
        encoding="utf-8")
    store = DesignStore(h)
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=fake_design_runner,
                      scripts=type("S", (TraceScripts, SwddScripts), {})())
    task = swdd_task(store, root, ["Source/ModA"])
    assert task["inputs"]["swdd_trace_template"]["paths"]                 # found under the root by the scan
    task["trace"] = True
    store.save(task)
    flow.confirm(task["id"], {})
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "done", t.get("fail_reason")
    tr = t["results"]["swdd"]["trace"]
    assert Path(tr["xlsx"]) == root / "aspice/swe.3/fw_SWDD_追溯矩阵.xlsx" and Path(tr["xlsx"]).is_file()
    assert tr["lines"][0].startswith("架构组件 2 个，已有详设 1") and "组件 C-COM 尚无详设单元" in tr["gaps"]


def test_architecture_design_takes_no_system_requirement_and_joint_design_is_not_offered(env):
    """User decision 2026-12-19: the SAD is derived from the SRS only; 需求与架构联合设计 is no longer offered (its old
    tasks still run)."""
    from orchestrator.design import CREATABLE, build_job, input_keys
    h, root, store, flow, _ = env
    assert "system_req" not in input_keys("sad") and "system_req" in input_keys("srs")
    assert "system_req" not in scan("sad", root)["inputs"]
    task = make_task(store, root, kind="sad")
    assert "system_req" not in {r["key"] for r in gap_rows(task)}
    assert not any(i["key"] == "system_req" for i in build_job(task, "sad")["inputs"] + build_job(task, "sad")["decisions"])
    assert CREATABLE == ("srs", "sad", "swdd")
    old = make_task(store, root, kind="joint")                  # an old joint task still has its system requirement
    assert "system_req" in old["inputs"] and "system_req" in {i["key"] for i in build_job(old, "srs")["inputs"]}
