"""验证板块 (user request 2026-12-19): UT-xxx unit tests (swuv) and IT-xxx integration tests (swit), configured on one
page and queued in one step, sharing the processing slot with development and design."""
import json
from pathlib import Path

import pytest

from orchestrator import verify as vz
from orchestrator.agents import AgentResult
from orchestrator.config import Home
from orchestrator.design import ActionError, DesignFlow, DesignStore
from orchestrator.fake import FakeExecutor, FakeVerifyScripts, fake_design_runner, fake_verify_runner
from orchestrator.machine import Workflow
from orchestrator.scheduler import Scheduler, queue_order
from orchestrator.store import Store

CFG = {"agent_retry": 0, "agents": {"agent2": {"cli": "claude"}}}


def write(p: Path, text: str = "x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def project(tmp_path: Path) -> Path:
    root = tmp_path / "fw"
    for rel in ("Source/Diag/diag.c", "Source/Diag/diag.h", "Source/Power/power.c", "Source/Can/can.c",
                "aspice/swe.3/Diag/fw_Diag_Software_Detailed_Design_Document_EN.md",
                "aspice/swe.3/Power/fw_Power_Software_Detailed_Design_Document_EN.md",
                "aspice/swe.2/fw_SAD.md",
                "模板/AU-QR-R&D-046-软件单元测试用例模板Software_Unit_Test_Case_Template_V1.0.xls",
                "模板/AU-QR-R&D-048-软件单元测试报告Software_Unit_Test_Report_V1.0.xlsx",
                "模板/AU-QR-R&D-038-软件单元测试追溯矩阵Software Unit Test Traceability Matrix.xlsx",
                "模板/AU-QR-R&D-231-软件单元验证策略Software Unit Validation Strategy_V1.3.doc",
                "SWE5/AU-QR-R&D-052-软件集成测试用例Software Integration Test Cases-V1.3.xls",
                "SWE5/AU-QR-R&D-236-软件集成测试记录Software Integration Test Records-V1.2.xlsx",
                "SWE5/AU-QR-R&D-238-软件集成测试报告Software Integration Test Report-V1.2.xlsx",
                "SWE5/软件集成和集成测试策略模版.doc", "SWE5/软件集成测试指南.doc",      # no form numbers: found by name
                "SWE5/软件集成测试追溯矩阵.xlsx", "SWE5/软件集成回归测试记录.xlsx",
                "Debug_FLASH/fw.map"):
        write(root / rel)
    return root


@pytest.fixture
def env(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    root = project(tmp_path)
    store = vz.VerifyStore(h)
    flow = vz.VerifyFlow(store, CFG, runner=fake_verify_runner, scripts=FakeVerifyScripts())
    return h, root, store, flow


def ut_task(h, store, root, modules=("Diag",), deliverables=True):
    found = vz.scan_ut(h, root)
    assert not found["error"], found["error"]
    paths = [m for m in found["modules"] if Path(m).name in modules]
    inputs = {"modules": {"paths": paths, "candidates": found["modules"], "source": "手动选择"},
              "swdd": {n: {"path": (c[0] if c else ""), "candidates": c, "source": "脚本匹配"}
                       for n, c in found["swdd"].items()},
              **{f"tpl_{k}": {"paths": found["templates"][k][:1], "candidates": found["templates"][k], "source": "脚本匹配"}
                 for k in vz.UT_TEMPLATES},
              "strategy": {"paths": found["strategy"][:1], "candidates": found["strategy"], "source": "脚本匹配"}}
    return store.create(kind="ut", title="单元测试", root=str(root), out_dir=vz.default_out(root, "ut"), inputs=inputs,
                        settings={"asil": "QM", "statement": 100, "branch": 100, "deliverables": deliverables})


COMPONENTS = [{"short": "DIAG", "id": "C-DIAG", "name": "Diagnosis"}, {"short": "SWC_Power", "id": "C-PWR", "name": "Power"},
              {"short": "MCAL", "id": "C-MCAL", "name": "Vendor drivers"}]


def it_task(store, root, regression=None, components=None):
    mods = vz.find_modules(root)
    comps = vz.match_components(components or COMPONENTS, mods)
    for c in comps:
        if not c["dir"]:
            c["source"] = "不在范围"
    inputs = {"sad": {"paths": [(root / "aspice/swe.2/fw_SAD.md").as_posix()], "source": "脚本匹配"},
              "templates_dir": {"paths": [(root / "SWE5").as_posix()], "source": "脚本匹配"},
              "map": {"paths": [], "candidates": []}, "components": comps}
    return store.create(kind="it", title="集成测试", root=str(root), out_dir=vz.default_out(root, "it"), inputs=inputs,
                        settings={"version": "V1.0", "language": "zh", "mode": "full",
                                  "people": {"author": "张工", "tester": "", "reviewer": "", "approver": ""}},
                        regression=regression or {})


def run_all(flow, limit=30):
    for _ in range(limit):
        if not flow.tick():
            return


# ------------------------------------------------------------------ unit tests
def test_unit_test_scan_finds_modules_their_swdd_and_the_templates(env):
    h, root, _, _ = env
    found = vz.scan_ut(h, root)
    assert [Path(m).name for m in found["modules"]] == ["Can", "Diag", "Power"]
    assert found["swdd"]["Diag"] == [(root / "aspice/swe.3/Diag/fw_Diag_Software_Detailed_Design_Document_EN.md").as_posix()]
    assert found["swdd"]["Can"] == []                                       # 设计 → 软件详细设计 not run for Can
    assert Path(found["templates"]["case"][0]).name.startswith("AU-QR-R&D-046")
    assert Path(found["templates"]["trace"][0]).name.startswith("AU-QR-R&D-038")
    assert Path(found["strategy"][0]).name.startswith("AU-QR-R&D-231")


def test_a_module_without_swdd_cannot_be_submitted(env):
    """User decision 2026-12-19: no degraded mode without an SWDD."""
    h, root, store, flow = env
    t = ut_task(h, store, root, modules=("Diag", "Can"))
    probs = vz.problems_before_start(t)
    assert any("模块 Can 没有 SWDD" in p for p in probs)
    with pytest.raises(ActionError):
        flow.submit(t["id"])
    t["inputs"]["tpl_case"]["paths"] = []
    assert any("软件单元测试用例模板" in p for p in vz.problems_before_start(t))   # Excel deliverables need the templates


def test_a_swdd_chosen_by_hand_is_the_one_the_agent_gets(env):
    """User request 2026-12-31: 选择详设 on each row, for a module without a match or with the wrong one (lesson 175)."""
    h, root, store, flow = env
    t = ut_task(h, store, root, modules=("Can",))
    own = root / "handover" / "can_design.md"                               # any folder, any name
    own.parent.mkdir()
    own.write_text("# Can\n", encoding="utf-8")
    assert vz.swdd_unusable(own) == ""
    assert ".md" in vz.swdd_unusable("x/Can_SWDD.docx") and "rendered" in vz.swdd_unusable("x/Can_SWDD.rendered.md")
    t["inputs"]["swdd"]["Can"] = {"path": own.as_posix(), "candidates": [], "source": "手动选择"}
    assert not any("SWDD" in p for p in vz.problems_before_start(t))
    assert vz.build_ut_job(t, "Can", "x", "")["swdd"] == own.as_posix()
    own.unlink()
    assert any("模块 Can 的 SWDD 已不存在" in p for p in vz.problems_before_start(t))


def test_unit_tests_run_one_agent_per_module_and_read_the_verdict_from_the_files(env):
    h, root, store, flow = env
    t = ut_task(h, store, root, modules=("Diag", "Power"))
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done" and t["results"]["passed"] and t["results"]["verdict"] == "通过"
    assert [r["module"] for r in t["runs"]] == ["Diag", "Power"]
    diag = t["results"]["modules"]["Diag"]
    ws = root / "aspice/swe.4/Diag"
    assert diag["workspace"] == ws.as_posix() and diag["statement"] == 1.0
    assert diag["files"]["unit_report"].endswith("report/unit_verification_report.html")
    assert set(diag["files"]) >= {"case_xlsx", "report_xlsx", "trace_xlsx"}
    job = json.loads((h.runs / t["id"] / "ut_Diag_job.json").read_text(encoding="utf-8"))
    assert job["swdd"].endswith("fw_Diag_Software_Detailed_Design_Document_EN.md")
    assert job["output_dir"] == "aspice/swe.4/Diag" and job["judge"] == "whole_module" and job["deliverables"]
    assert job["templates"]["report"].endswith(".xlsx") and job["strategy"].endswith(".doc")


def test_a_failing_test_ends_the_task_as_not_passed_but_missing_files_fail_it(env):
    h, root, store, _ = env

    def failing(agent, spec, prompt, **kw):
        res = fake_verify_runner(agent, spec, prompt, **kw)
        job = json.loads(Path(prompt.split("任务文件：")[1].split("。")[0]).read_text(encoding="utf-8"))
        cov = Path(job["workspace"]) / "coverage.json"
        cov.write_text(json.dumps({"statement": 0.8, "branch": 0.7, "tests_run": 6, "executed": 5, "passed": 4,
                                   "failed": 1}), encoding="utf-8")
        return res
    flow = vz.VerifyFlow(store, CFG, runner=failing, scripts=FakeVerifyScripts())
    t = ut_task(h, store, root)
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done" and not t["results"]["passed"] and t["results"]["verdict"] == "未通过（Diag）"
    reasons = t["results"]["modules"]["Diag"]["reasons"]
    assert "1 个测试失败" in reasons and any("语句覆盖率 80.0% 低于目标 100%" in r for r in reasons)

    def nothing(agent, spec, prompt, **kw):
        return AgentResult(ok=True, data={"summary": "", "cases": 0, "defects": [], "coverage_gaps": [], "notes": ""},
                           attempts=1, duration_s=1.0, logs=[])
    t2 = ut_task(h, store, root, modules=("Power",))
    flow2 = vz.VerifyFlow(store, CFG, runner=nothing, scripts=FakeVerifyScripts())
    flow2.submit(t2["id"])
    run_all(flow2)
    t2 = store.load(t2["id"])
    assert t2["status"] == "failed" and "static.json / coverage.json" in t2["fail_reason"]
    flow.retry(t2["id"])                                                    # the real runner writes them this time
    run_all(flow)
    assert store.load(t2["id"])["status"] == "done"


# ------------------------------------------------------------------ integration tests
def test_components_are_matched_by_script_and_unmatched_ones_block_until_a_person_decides(env):
    h, root, store, _ = env
    mods = vz.find_modules(root)
    rows = vz.match_components(COMPONENTS, mods)
    assert {r["short"]: Path(r["dir"]).name if r["dir"] else "" for r in rows} == {"DIAG": "Diag", "SWC_Power": "Power",
                                                                                   "MCAL": ""}
    t = it_task(store, root)
    t["inputs"]["components"][2]["source"] = ""                             # MCAL: neither matched nor decided
    assert any("1 个组件没有对应的源码目录" in p for p in vz.problems_before_start(t))
    manual = [{**rows[2], "dir": (root / "Source/Can").as_posix(), "source": "手动选择"}]
    again = vz.match_components(COMPONENTS, mods, manual)                   # a rescan keeps the person's choice
    assert Path(again[2]["dir"]).name == "Can" and again[2]["source"] == "手动选择"


def test_the_mode_comes_from_the_baseline(env):
    h, root, _, _ = env
    out, sad = root / "aspice/swe.5", root / "aspice/swe.2/fw_SAD.md"
    assert vz.detect_mode(out, sad, None)[0] == "full"
    write(out / "swit_ws/baseline/arch_model.json", json.dumps({"meta": {"sha256": vz.sha256(sad)}}))
    assert vz.detect_mode(out, sad, None) == ("execute", "SAD 与基线相同")
    write(sad, "changed")
    assert vz.detect_mode(out, sad, None)[0] == "sad-change"


def test_integration_test_writes_the_project_file_and_checks_the_deliverables_and_the_gate(env):
    h, root, store, flow = env
    pf = write(root / "aspice/swe.5/swit_project.json",
               json.dumps({"sources": {"include_dirs": ["Source/inc"]}, "environment_difference": "已写"}))
    t = it_task(store, root)
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done" and t["results"]["passed"], t.get("fail_reason")
    cfg = json.loads(pf.read_text(encoding="utf-8"))
    assert cfg["sources"]["include_dirs"] == ["Source/inc"] and cfg["environment_difference"] == "已写"   # kept
    assert cfg["sources"]["component_dirs"] == {"DIAG": "Source/Diag", "SWC_Power": "Source/Power"}
    assert cfg["scope"]["components"] == ["DIAG", "SWC_Power"] and cfg["project"]["author"] == "张工"
    assert cfg["project"]["tester"] == "【TBD-测试人员】" and cfg["content_language"] == "zh"
    assert cfg["project"]["name"] == "fw"                                 # no registered project: the folder's name
    assert set(t["results"]["deliverables"]) == set(vz.IT_DUE["full"]) and t["results"]["gate"]["ok"]

    class Gate(FakeVerifyScripts):
        def check(self, project_file, mode, rounds):
            return 1, "FAIL: 【TBD】残留 2 处"
    rec = t["results"]["deliverables"]["record"]
    reg = it_task(store, root, regression={"on": True, "previous": rec, "range": ""})
    flow2 = vz.VerifyFlow(store, CFG, runner=fake_verify_runner, scripts=Gate())
    flow2.submit(reg["id"])
    run_all(flow2)
    reg = store.load(reg["id"])
    assert reg["status"] == "done" and set(reg["results"]["deliverables"]) == {"regression", "report"}
    assert not reg["results"]["passed"] and "发布门禁" in reg["results"]["verdict"]
    assert vz.previous_records(store, str(root))[0].endswith("Regression Test Records_R1.xlsx")


def test_missing_deliverables_fail_the_integration_test(env):
    h, root, store, _ = env

    def partial(agent, spec, prompt, **kw):
        res = fake_verify_runner(agent, spec, prompt, **kw)
        for p in (root / "aspice/swe.5").glob("*Test Report*.xlsx"):
            p.unlink()
        return res
    flow = vz.VerifyFlow(store, CFG, runner=partial, scripts=FakeVerifyScripts())
    t = it_task(store, root)
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "failed" and "测试报告" in t["fail_reason"]


def test_swit_reads_the_components_of_a_sad(tmp_path):
    """The page's component list comes from swit's own ingest (its sample SAD from sad-generator)."""
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    sad = vz.SKILLS / "swit" / "evals" / "fixtures" / "mini_sad.md"
    model = vz.sad_model(h, sad)
    assert not model["error"], model["error"]
    assert len(model["components"]) == 2 and all(c["short"] for c in model["components"])
    assert vz.sad_model(h, sad)["components"] == model["components"]      # cached per SAD content


# ------------------------------------------------------------------ the processing slot
def test_three_boards_share_one_processing_slot_and_one_task_list(env, tmp_path):
    h, root, vstore, vflow = env
    s = Store(h.requirements, h.events)
    wf = Workflow(s, FakeExecutor(), 3, runs_dir=h.runs)
    dstore = DesignStore(h)
    dflow = DesignFlow(dstore, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=fake_design_runner)
    sched = Scheduler(wf, dflow, vflow)
    t = ut_task(h, vstore, root)
    vflow.submit(t["id"])
    tt = vstore.load(t["id"])
    tt["queued_at"] = "2000-01-01T00:00:00+08:00"
    vstore.save(tt)
    req = s.create(title="长按", description="d", acceptance_criteria=["c"], project="demo")
    assert queue_order(s.all(), dstore.all(), vstore.all()) == [t["id"], req["id"]]
    assert sched.tick() == f"{t['id']}: queued -> gen_ut"
    assert wf.tick() is None and dflow.tick() is None                    # the others wait while it runs
    while vstore.load(t["id"])["status"] != "done":
        sched.tick()
    assert sched.tick() == f"{req['id']}: new -> design_a"
    t2 = ut_task(h, vstore, root, modules=("Power",))
    vflow.submit(t2["id"])
    assert vflow.tick() is None and vstore.load(t2["id"])["status"] == "queued"

    from orchestrator.web import Backend
    h.config.write_text("projects: {}\n", encoding="utf-8")
    rows = {r["id"]: r for r in Backend(h).task_rows()}
    assert rows[t["id"]]["board"] == "verify" and rows[t["id"]]["url"] == f"/verify/{t['id']}"
    assert rows[t["id"]]["note"] == "通过" and rows[t2["id"]]["queue_no"] == 1


def test_the_unit_test_root_defaults_to_aspice_swe4(tmp_path):
    """User decision 2026-12-19: the development workflow's unit verification and the 验证 board share it."""
    from orchestrator import projects
    assert projects.unit_test_root({}) == "aspice/swe.4" and vz.OUT["ut"] == "aspice/swe.4"
    assert projects.unit_test_root({"unit_test": {"root": "unit_test"}}) == "unit_test"   # set by hand: kept


def test_deliverables_carry_the_registered_project_name(env):
    """swit names its files <project>-...: the registered project's name, not the root folder's."""
    h, root, store, _ = env
    flow = vz.VerifyFlow(store, {**CFG, "projects": {"demo": {"repo": root.as_posix()}}}, runner=fake_verify_runner,
                         scripts=FakeVerifyScripts())
    t = it_task(store, root)
    flow.submit(t["id"])
    run_all(flow)
    t = store.load(t["id"])
    assert all(Path(p).name.startswith("demo-") for p in t["results"]["deliverables"].values())


def test_integration_templates_are_found_by_name_and_a_person_picks_between_versions(env):
    """User decision 2026-12-20: templates by their document names, not form numbers; several of a kind (two
    versions in the folder) are not guessed: the page asks, the choice goes to swit_project.json."""
    h, root, store, _ = env
    t = it_task(store, root)
    assert not any("模板" in p for p in vz.problems_before_start(t))     # every template due in full mode, by name
    old = root / "SWE5" / "软件集成测试报告-V1.1.xlsx"
    old.write_bytes(b"x")
    assert any("多份测试报告模板" in p for p in vz.problems_before_start(t))
    newer = (root / "SWE5" / "AU-QR-R&D-238-软件集成测试报告Software Integration Test Report-V1.2.xlsx").as_posix()
    t["inputs"]["template_files"] = {"report": newer}
    assert not any("模板" in p for p in vz.problems_before_start(t))
    cfg = vz.swit_project(t, {"templates": {"patterns": {"report": "AU-QR-R&D-238*"}}})
    assert cfg["templates"]["files"] == {"report": Path(newer).name} and "patterns" not in cfg["templates"]
    t["settings"]["mode"] = "execute"
    (root / "SWE5" / "软件集成测试指南.doc").unlink()
    assert not any("测试指南" in p for p in vz.problems_before_start(t))   # only what the mode needs
    t["settings"]["mode"] = "full"
    assert any("没有找到：测试指南模板" in p for p in vz.problems_before_start(t))


def test_components_named_by_hyphenated_ids_are_matched_through_the_sads_component_table(env, tmp_path):
    """Found in the demo-fw run (2026-12-20): a SAD names its components 「按键输入 C-BTN」 while the folder is
    button. swit keeps the hyphenated ID whole, and the SAD's own component table names the module of each one
    (code names first: the signal BUTTON in the same row is no module)."""
    h, root, _, _ = env
    sad = tmp_path / "SAD.md"
    sad.write_text("# SAD\n\n## 7.2.3 组件定义\n\n| 组件ID | 组件名/实现模块 | 职责 |\n|---|---|---|\n"
                   "| C-DIAG | 诊断 `diag` | 读 BUTTON |\n| C-PWR | 电源 `power` `tick_hal` | 供电 |\n"
                   "| C-NEW | 新模块 `not_yet` | 规划中 |\n\n"
                   "# 8 软件组件 Software Components\n\n## 8.1 应用层\n\n### 8.1.1 诊断 C-DIAG\n\n职责：诊断。\n\n"
                   "### 8.1.2 电源 C-PWR\n\n职责：电源。\n\n### 8.1.3 新模块 C-NEW\n\n职责：新。\n", encoding="utf-8")
    model = vz.sad_model(h, sad)
    assert [c["short"] for c in model["components"]] == ["C-DIAG", "C-PWR", "C-NEW"], model["error"]
    mods = [m for m in vz.find_modules(root)] + [(root / "Source" / "button").as_posix()]
    rows = {r["short"]: (Path(r["dir"]).name if r["dir"] else "", r["source"])
            for r in vz.match_components(model["components"], mods, sad=sad)}
    assert rows == {"C-DIAG": ("Diag", "脚本匹配"), "C-PWR": ("Power", "脚本匹配"), "C-NEW": ("", "")}


def test_a_component_gets_every_module_its_sad_names_and_no_supplier_code(tmp_path):
    """Found on a real project (user question 2026-12-31): components of several folders were 未匹配, a component LIB
    got a supplier's folder "lib", and folders of the same name in the boot loader were not told apart."""
    root = tmp_path / "fw"
    vendor_text = "/* Copyright (c) 2020 Vector Informatik GmbH. All rights reserved. */\nint x;\n"
    for rel in ("prog/Source/HAL/Store/store.c", "prog/Source/BSW/EepEmu/eep.c", "prog/Source/HAL/Volt/volt.h",
                "prog/Source/HAL/Volt/SRC/volt.c", "prog/Source/APP/E2E/e2e.c", "prog/Source/HAL/Crc/crc.c",
                "boot/Source/Crc/crc.c", "prog/Source/BSW/Stack/E2E/lib_e2e.c", "prog/Source/main.c"):
        write(root / rel, "int x;\n")
    for rel in ("prog/Source/BSW/Stack/Com/com.c", "prog/Source/BSW/Stack/Dcm/dcm.c", "prog/Source/chip/lib/sdk.c",
                "prog/Source/BSW/Config/cfg.c"):
        write(root / rel, vendor_text)
    found = vz.scan_it(Home(tmp_path / "home"), root)
    mods, vendor = found["modules"], found["vendor"]
    assert (root / "prog/Source/HAL").as_posix() in vz.find_modules(root)     # a module; its components are the folders below
    names = {Path(m).relative_to(root / "prog/Source").as_posix() for m in mods if "/prog/Source/" in m}
    assert "HAL/Volt" in names and "HAL/Volt/SRC" not in names            # one module, not a second one called SRC
    assert {Path(v).name for v in vendor} == {"Com", "Dcm", "lib", "Config"} and set(vendor.values()) == {"供应商代码"}
    sad = write(tmp_path / "SAD.md", "| 组件ID | 组件名 | 职责 |\n|---|---|---|\n| C-NVM | 存储 `Store` `EepEmu` | 读写 |\n"
                "| C-LIB | 公共库 `Crc` `Filter` | 算法 |\n| C-E2E | 端到端保护 `E2E` | 校验 |\n| C-COM | 协议栈 `Com` `Dcm` | 通信 |\n"
                "| C-IFC | 接口 `Volt` `Config` | 映射 |\n")
    comps = [{"short": s, "id": f"C-{s}", "name": ""} for s in ("NVM", "LIB", "E2E", "COM", "IFC")]
    rows = {r["short"]: r for r in vz.match_components(comps, mods, sad=sad, vendor=vendor)}
    src = (root / "prog/Source").as_posix()
    got = {k: [d.replace(src + "/", "") for d in vz.component_dirs(r)] for k, r in rows.items()}
    assert got == {"NVM": ["HAL/Store", "BSW/EepEmu"], "LIB": ["HAL/Crc"], "E2E": ["APP/E2E"],
                   "COM": ["BSW/Stack/Com", "BSW/Stack/Dcm"], "IFC": ["HAL/Volt"]}
    assert rows["LIB"]["missing"] == ["Filter"] and [Path(d).name for d in rows["IFC"]["vendor_dirs"]] == ["Config"]
    assert rows["COM"]["source"] == "不在范围" and rows["COM"]["why"] == "供应商代码：架构文档没写，按代码判断"
    # a person's choices: kept by a rescan; the automatic ones are judged again
    vz.set_scope(rows["COM"], True)
    vz.choose_dir(rows["LIB"], (root / "prog/Source/HAL/Store").as_posix(), add=True)
    vz.set_scope(rows["E2E"], False)
    again = {r["short"]: r for r in vz.match_components(comps, mods, list(rows.values()), sad, vendor)}
    assert again["COM"]["source"] == "手动选择" and len(vz.component_dirs(again["COM"])) == 2
    assert [Path(d).name for d in vz.component_dirs(again["LIB"])] == ["Crc", "Store"] and again["LIB"]["missing"] == ["Filter"]
    assert again["E2E"]["source"] == "不在范围" and again["NVM"]["source"] == "脚本匹配"
    vz.choose_dir(again["LIB"], (root / "boot/Source/Crc").as_posix())                      # 更换目录: only this one
    assert len(vz.component_dirs(again["LIB"])) == 1 and "missing" not in again["LIB"]
    # what swit gets: the SRC sub-folder too (it looks for .c files in the folder itself only)
    task = {"id": "IT-1", "kind": "it", "title": "t", "root": root.as_posix(), "out_dir": (root / "it").as_posix(),
            "inputs": {"components": list(rows.values())}, "settings": {}}
    cfg = vz.swit_project(task, {})
    assert cfg["sources"]["component_dirs"]["IFC"] == ["prog/Source/HAL/Volt", "prog/Source/HAL/Volt/SRC"]
    job = vz.build_it_job(task, tmp_path / "p.json", "")
    assert job["modules_without_folder"] == {"LIB": ["Filter"]} and list(job["vendor_dirs"]) == ["IFC"]


SCOPE_SAD = """# 软件架构设计

## 7.2.3 组件定义

| 组件ID | 组件名 | 层 | 类型 | 实现需求 |
|---|---|---|---|---|
| AB-SWAD-P1-APP-00001 | 应用 `app` | 应用层 | Dev | AB-SWRD-P1-APP-00001 |
| AB-SWAD-P1-OSA-00001 | 任务调度 `osa` | BSW层 | Reused | AB-SWRD-P1-OSA-00001 |
| AB-SWAD-P1-SPI-00001 | 总线驱动 `spi` | MCAL层 | Reused | AB-SWRD-P1-SPI-00001、AB-SWRD-P1-SPI-00002、AB-SWRD-P1-APP-00001 |
| AB-SWAD-P1-WDG-00001 | 看门狗驱动 `wdg` | MCAL层 | Reused | AB-SWRD-P1-WDG-00001 |
| AB-SWAD-P1-STK-00001 | 协议栈 `stk` | 服务层 | COTS | AB-SWRD-P1-STK-00001 |

## 8 软件组件 Software Components

### 8.1 应用层

#### 8.1.1 应用 AB-SWAD-P1-APP-00001

### 8.2 BSW层

#### 8.2.1 复用：任务调度 AB-SWAD-P1-OSA-00001

### 8.3 服务层

#### 8.3.1 COTS：协议栈 AB-SWAD-P1-STK-00001

### 8.4 MCAL层

#### 8.4.1 复用：总线驱动 AB-SWAD-P1-SPI-00001

#### 8.4.2 复用：看门狗驱动 AB-SWAD-P1-WDG-00001

##### 使用的APIs Used APIs

| 接口ID | 接口名 | 原型 | 说明 | 状态Status |
|---|---|---|---|---|
| AB-SWAD-P1-WDG-00002 | Wdg_Trigger | `void Wdg_Trigger(void)` | 喂狗 | 修改 |
| AB-SWAD-P1-WDG-00003 | Wdg_Reset | `void Wdg_Reset(void)` | 复位 | 未改变 |
"""


def scope_rows(h, tmp_path, old=None, vendor=None):
    sad = tmp_path / "SAD.md"
    if not sad.is_file():
        write(sad, SCOPE_SAD)
    model = vz.sad_model(h, sad)
    mods = [(tmp_path / "fw" / m).as_posix() for m in ("app", "osa", "spi", "wdg", "stk")]
    return model, vz.match_components(model["components"], mods, old, sad, vendor)


def test_the_architecture_decides_what_the_integration_test_covers(tmp_path):
    """User decision 2026-12-31: the integration test follows the architecture design, not the headers of the code."""
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    own = {(tmp_path / "fw/app").as_posix(): "供应商代码"}          # the header says otherwise: the architecture counts
    model, rows = scope_rows(h, tmp_path, vendor=own)
    by = {r["short"]: r for r in rows}
    assert {k: r.get("why", "") for k, r in by.items() if r["source"] == "不在范围"} == {"SPI": "只配置", "STK": "外购件"}
    assert by["OSA"]["source"] == by["APP"]["source"] == by["WDG"]["source"] == "脚本匹配"      # OSA: our own, in the BSW layer
    assert vz.architecture_scope(by["WDG"])[1] == "只测新增和修改的接口（1 个）"
    # a person's choice stays after a rescan, also for a component without a folder
    vz.set_scope(by["SPI"], True)
    by["STK"]["dir"] = ""
    vz.set_scope(by["STK"], True)
    vz.set_scope(by["OSA"], False)
    _, again = scope_rows(h, tmp_path, rows)
    again = {r["short"]: r for r in again}
    assert {k for k, r in again.items() if r["source"] == "不在范围"} == {"OSA"}
    task = {"id": "IT-1", "kind": "it", "title": "t", "root": (tmp_path / "fw").as_posix(), "out_dir": tmp_path.as_posix(),
            "inputs": {"components": list(again.values())}, "settings": {}}
    other = {"name": "Bootloader", "reason": "r"}
    cfg = vz.swit_project(task, {"scope": {"exclusions": [other, {"component": "GONE", "reason": "old"}]}})
    assert cfg["scope"]["exclusions"] == [other, {"component": "OSA", "name": again["OSA"]["name"], "reason": "人工排除",
                                                  "requirements": ["AB-SWRD-P1-OSA-00001"]}]
    assert "OSA" not in cfg["scope"]["components"] and vz.build_it_job(task, tmp_path / "p.json", "")["out_of_scope"] == ["OSA"]


def test_a_scan_by_older_rules_is_read_again_and_a_changed_scope_gets_its_cases(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    model, rows = scope_rows(h, tmp_path)
    path = Path(model["model"])
    full = json.loads(path.read_text(encoding="utf-8"))
    old = json.loads(json.dumps(full))
    old["meta"].pop("parser")
    old["components"] = old["components"][:1]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert len(vz.sad_model(h, tmp_path / "SAD.md")["components"]) == 5
    ws = tmp_path / "it" / "swit_ws"
    write(ws / "baseline" / "arch_model.json", json.dumps(full))
    key = next(i["key"] for i in full["interfaces"] if i["name"] == "Wdg_Trigger")
    write(ws / "cases" / "cases.json", json.dumps({"cases": [{"status": "Active", "category": "interface", "anchor_key": key}]}))
    mode = lambda: vz.detect_mode(tmp_path / "it", tmp_path / "SAD.md", model["model"], rows)[0]      # noqa: E731
    assert mode() == "execute"
    vz.set_scope(next(r for r in rows if r["short"] == "WDG"), False)
    assert mode() == "sad-change"


def test_requirements_nobody_would_test_are_pointed_out(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    _, rows = scope_rows(h, tmp_path)
    one = "| 需求ID | AB-SWRD-P1-{} |\n|---|---|\n| 标题 | t |\n| 测试 | {} |\n\n"
    srs = write(tmp_path / "SRS.md", one.format("SPI-00001", "SWE.5 集成测试") + one.format("STK-00001", "SWE.6 软件合格性测试")
                + one.format("APP-00001", "SWE.5 集成测试") + one.format("WDG-00001", "SWE.4 单元测试"))
    tests = vz.srs_tests(srs)
    assert tests["AB-SWRD-P1-SPI-00001"] == "SWE.5 集成测试" and len(tests) == 4
    # APP-00001 is implemented by APP too, WDG is tested (its changed part), STK has a qualification test
    assert vz.untested(rows, tests) == [{"id": "AB-SWRD-P1-SPI-00001", "components": ["SPI"], "test": "SWE.5 集成测试"},
                                        {"id": "AB-SWRD-P1-SPI-00002", "components": ["SPI"], "test": None}]
    listed = write(tmp_path / "list.md", "| 需求ID | 标题 | 测试方法 |\n|---|---|---|\n| AB-SWRD-P1-SPI-00001 | t | SWE.6 |\n")
    assert vz.srs_tests(listed) == {"AB-SWRD-P1-SPI-00001": "SWE.6"}
    assert vz.srs_tests("") is None and vz.untested(rows, None) == []                     # not compared, said on the page


def test_old_format_templates_are_converted_by_the_workbench_before_the_agent_runs(env):
    """demo-fw run (2026-12-20): the agent's sandbox cannot drive Word / Excel, so .doc / .xls templates were
    rebuilt from their columns and their cover and revision pages were lost. The workbench converts them first:
    the unit test job gets the .xlsx, swit finds the integration test templates in its conversion cache."""
    h, root, store, flow = env
    t = ut_task(h, store, root, modules=("Diag",))
    flow.submit(t["id"])
    run_all(flow)
    job = json.loads((h.runs / t["id"] / "ut_Diag_job.json").read_text(encoding="utf-8"))
    case = Path(job["templates"]["case"])
    assert case.suffix == ".xlsx" and case.parent == h.runs / t["id"] / "templates" and case.is_file()
    assert len(vz.scan_ut(h, root)["templates"]["case"]) == 1          # no converted copy in the project to find
    it = it_task(store, root)
    flow.submit(it["id"])
    run_all(flow)
    cache = root / "aspice/swe.5/swit_ws/templates"
    assert sorted(p.name for p in cache.iterdir()) == ["AU-QR-R&D-052-软件集成测试用例Software Integration Test Cases-V1.3.xlsx",
                                                      "软件集成和集成测试策略模版.docx", "软件集成测试指南.docx"]
    assert not store.load(it["id"]).get("prep_notes")

    class Broken(FakeVerifyScripts):
        def convert(self, src, out_dir):
            return "", "没有 Word"
    flow.scripts = Broken()
    t2 = ut_task(h, store, root, modules=("Power",))
    flow.submit(t2["id"])
    run_all(flow)
    t2 = store.load(t2["id"])
    assert t2["status"] == "done" and any("没有转换成功" in n for n in t2["prep_notes"])   # noted, the run goes on


def test_the_workbenchs_own_files_are_no_inputs(env, tmp_path):
    """demo-fw run (2026-12-20): with templates recognised by name, the workbench's deliverables looked like
    templates (<module>_软件单元测试用例.xlsx), an integration test deliverable like a communication matrix, the
    skills' converted template copies (.template/) like the 037 form; a SAD came twice (.md and the .docx made
    from it). Scans skip aspice/swe.N and caches; a design step's chained input keeps its Markdown source."""
    from orchestrator import design as dz
    h, root, _, _ = env
    for rel in ("aspice/swe.4/Diag/Diag_软件单元测试用例.xlsx", "aspice/swe.5/fw-Software Integration Test Cases.xlsx",
                "aspice/swe.5/fw-Software Integration Test Records_1.xlsx", "aspice/swe.5/fw-Software Integration Test Report_1.xlsx",
                "aspice/swe.2/fw_SAD.docx", "aspice/swe.2/fw_SAD.rendered.md"):
        write(root / rel)
    assert len(vz.scan_ut(h, root)["templates"]["case"]) == 1
    assert vz.scan_it(h, root)["templates_dir"] == [(root / "SWE5").as_posix()]
    assert [Path(p).name for p in vz.scan_it(h, root)["sad"]] == ["fw_SAD.md"]
    found = {"comm_matrix": [(root / "aspice/swe.5/fw-Trace the matrix-SWE.5.xlsx").as_posix(), "D:/x/CAN_Matrix.xlsx"],
             "sad_doc": [(root / f"aspice/swe.2/{n}").as_posix() for n in ("fw_SAD.md", "fw_SAD.rendered.md", "fw_SAD.docx")],
             "swdd_template": [(root / "aspice/swe.3/Diag/.template/037.docx").as_posix()]}
    kept = dz.drop_outputs(found)
    assert kept == {"comm_matrix": ["D:/x/CAN_Matrix.xlsx"], "sad_doc": [(root / "aspice/swe.2/fw_SAD.md").as_posix()],
                    "swdd_template": []}
