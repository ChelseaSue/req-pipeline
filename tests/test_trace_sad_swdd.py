"""软件架构设计 / 软件详细设计 → 只生成追溯矩阵 (user request 2026-12-25): an existing SAD (044: requirements <->
components) or existing SWDDs (042: components <-> units), from the links the documents write down only; and the
design documents follow the code of the project (user decision 2026-12-25)."""
from pathlib import Path

from orchestrator import design as dz
from orchestrator import gitops
from orchestrator.agents import AgentResult
from orchestrator.design import DesignFlow, bind_project, merge_scan, scan
from orchestrator.fake import fake_design_runner
from tests.test_design import project_dir, run_all
from tests.test_design_project import git, setup
from tests.test_trace_matrix import template

SAD_TPL = "软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx"
SWDD_TPL = "软件详细设计追溯矩阵Software Detailed Design Traceability Matrix.xlsx"
SWDD = "docs/swdd/ModA/fw_ModA_Software_Detailed_Design_Document_EN.md"


def repo_with(tmp_path, files: dict[str, str], tpl: str):
    repo, h, cfg, store, _, _ = setup(tmp_path, {"srs": "docs/SRS.md", "sad": "docs/SAD.md"})
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    (repo / "templates").mkdir()
    template(repo / "templates" / tpl, ["正向Forward", "反向Backward"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "docs")
    git(repo, "branch", "-f", "develop", "main")
    calls = []

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        return fake_design_runner(agent, spec, prompt, **kw)
    return repo, h, cfg, store, DesignFlow(store, cfg, runner=runner), calls     # the real matrix scripts


def new_task(store, cfg, kind):
    p = cfg["projects"]["fw"]
    t = store.create(kind=kind, title="诊断服务", project="fw", root=p["repo"], word=False, trace=True,
                     inputs=merge_scan({}, scan(kind, p["repo"], p)["inputs"]))
    bind_project(t, p)
    store.save(t)
    return t


DOCS = {"docs/SRS.md": "# SRS\n| 需求ID | FAKE_SRS_APP_001 |\n", "docs/SAD.md": "# SAD\n组件 FAKE_SWC_APP\n"}


def test_the_architecture_matrix_is_made_from_the_written_allocation_and_the_sad_stays(tmp_path):
    repo, h, cfg, store, flow, calls = repo_with(tmp_path, DOCS, SAD_TPL)
    t = new_task(store, cfg, dz.SAD_TRACE)
    assert dz.input_keys(dz.SAD_TRACE) == ["srs", "sad_doc", "sad_trace_template"]
    assert t["inputs"]["sad_doc"]["paths"] == [(repo / "docs/SAD.md").as_posix()]          # 项目信息's
    assert t["inputs"]["sad_trace_template"]["paths"][0].endswith(SAD_TPL) and not t["targets"]
    assert dz.problems_before_start(t) == [] and dz.row_decisions(t) == []
    flow.confirm(t["id"], {})
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert [r["step"] for r in t["runs"]] == ["gen_trace"]
    assert "`sad-generator`" in calls[0] and "追溯整理模式" in calls[0] and "不要根据内容推断" in calls[0]
    r = t["results"]["sad"]
    assert r["source_warnings"] == [] and r["counts"] == {"software_requirements": 1, "components": 1, "linked": 1}
    assert r["trace"]["gap_count"] == 0 and "覆盖率 100.0%" in r["trace"]["lines"][0]
    assert t["results"]["published"]["files"] == ["docs/SAD_追溯矩阵.xlsx"]            # named after the SAD
    assert gitops.exists_in(repo, "develop", "docs/SAD_追溯矩阵.xlsx")
    assert git(repo, "show", "develop:docs/SAD.md").startswith("# SAD")
    assert "追溯矩阵到" in t["history"][-2]["note"]


def test_ids_the_sad_does_not_have_are_reported(tmp_path):
    repo, h, cfg, store, flow, _ = repo_with(tmp_path, {**DOCS, "docs/SAD.md": "# SAD\n没有组件\n"}, SAD_TPL)
    t = new_task(store, cfg, dz.SAD_TRACE)
    flow.confirm(t["id"], {})
    run_all(flow)
    warn = store.load(t["id"])["results"]["sad"]["trace"]["warnings"]
    assert any("架构组件编号在软件架构设计 SAD里找不到原文" in x and "FAKE_SWC_APP" in x for x in warn)


def test_the_detailed_design_matrix_is_made_from_every_module_swdd(tmp_path):
    files = {**DOCS, SWDD: "# ModA SWDD\nFAKE_SWDD_ModA_001 ModA_Init\n"}
    repo, h, cfg, store, flow, calls = repo_with(tmp_path, files, SWDD_TPL)
    t = new_task(store, cfg, dz.SWDD_TRACE)
    assert t["inputs"]["swdd_docs"]["paths"] == [(repo / SWDD).as_posix()]
    assert "swdd_docs" not in dz.input_keys("swdd")                    # an input of the matrix only
    assert dz.problems_before_start(t) == []
    flow.confirm(t["id"], {})
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert "`swdd-generator`" in calls[0] and "每个模块一个文件" in calls[0]
    r = t["results"]["swdd"]
    assert Path(r["trace_source"]).is_dir() and r["source_warnings"] == []
    assert len(dz.written_docs(t)) == 2                               # the module's 追溯整理 and the SAD components
    assert r["trace"]["gap_count"] == 0 and "已有详设 1" in r["trace"]["lines"][0]
    assert any(f.endswith("_SWDD_追溯矩阵.xlsx") for f in t["results"]["published"]["files"])
    assert git(repo, "show", f"develop:{SWDD}").startswith("# ModA SWDD")


def test_without_a_sad_the_detailed_design_matrix_takes_the_components_the_swdds_name():
    t = {"kind": dz.SWDD_TRACE, "inputs": {}, "output_dirs": {"swdd": "x"}}
    assert set(dz.problems_before_start(t)) == {"缺少必需输入：软件详细设计 SWDD", "缺少必需输入：软件详细设计追溯矩阵模板"}
    sad = next(r for r in dz.gap_rows(t) if r["key"] == "sad_doc")
    assert not sad["required"] and "所属组件" in sad["text"]


# ------------------------------------------------------------------ code and the other inputs (user decisions 2026-12-25 ... 29)
def test_with_code_in_the_project_the_documents_follow_it_and_the_conflicts_are_listed(tmp_path):
    root = project_dir(tmp_path)                                       # src/main.c
    for kind in ("srs", "sad"):
        assert scan(kind, root)["inputs"]["code_root"] == [(root / "src").as_posix()]
    from orchestrator.config import Home
    store = dz.DesignStore(Home(tmp_path / "home"))
    t = store.create(kind="srs", title="诊断服务", project="", root=str(root), output_dir=str(root / "design"),
                     word=False, inputs=merge_scan({}, scan("srs", root)["inputs"]))
    job = dz.build_job(t, "srs")
    assert {"key": "code_root", "label": "已有源码目录", "path": (root / "src").as_posix(), "source": "脚本匹配"} \
        in job["inputs"]
    prompt = dz.gen_prompt(t, "srs", tmp_path / "job.json")
    # the requirement documents decide what an SRS says; the code only fills in what they leave open
    assert "代码只作补充" in prompt and "以代码当前的实现为准" not in prompt
    assert "`conflicts`" in prompt and "验收时由人逐条确认" in prompt
    assert "代码不算输入文件" in prompt and "`code`" not in prompt and "按代码补充了哪些内容" in prompt        # 2026-12-30
    # an architecture follows its input documents, with or without code; the code only fills in what none of them says, and
    # a design the code does not follow is for the tests to find, not a conflict (user decision 2026-12-30)
    sad = dz.gen_prompt(t, "sad", tmp_path / "job.json")
    assert "以软件需求" in sad and "按代码当前的实现写" in sad and "以代码当前的实现为准" not in sad and "`srs` 软件需求" in sad
    assert "代码只作补充，不是设计依据" in sad and "代码不算输入文件" in sad and "`code`" not in sad and "其他文档和代码不同时也按代码" not in sad
    for s in (dz.SAD_RESULT_SCHEMA, dz.RESULT_SCHEMA):
        assert "code" not in s["properties"]["conflicts"]["items"]["properties"]
    t["inputs"]["code_root"] = {"paths": [], "candidates": [], "source": ""}     # a person removed it
    assert "代码只作补充" not in dz.gen_prompt(t, "srs", tmp_path / "job.json")
    sad = dz.gen_prompt(t, "sad", tmp_path / "job.json")
    assert "以软件需求" in sad and "按代码当前的实现写" not in sad
    row = next(r for r in dz.gap_rows(t) if r["key"] == "code_root")
    assert row["choice"] == "na" and row["text"] == "没有代码：按输入文档设计"

    conflict = {"item": "SWR-001 超时", "document": "系统需求 SR-01-001 写 300 ms，系统架构 SA-2 写 500 ms", "adopted": "300 ms，按系统需求"}

    def runner(agent, spec, prompt, **kw):
        res = fake_design_runner(agent, spec, prompt, **kw)
        return AgentResult(ok=True, data={**res.data, "conflicts": [conflict]}, attempts=1, duration_s=1.0, logs=[])
    t = store.create(kind="srs", title="诊断服务", project="", root=str(root), output_dir=str(root / "design"),
                     word=False, inputs=merge_scan({}, scan("srs", root)["inputs"]))
    flow = DesignFlow(store, {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}}, runner=runner)
    flow.confirm(t["id"], {"safety_req": {"choice": "na"}})
    run_all(flow, accept=False)
    assert store.load(t["id"])["results"]["srs"]["conflicts"] == [conflict]


def test_code_without_a_build_marker_makes_the_project_root_the_code_root(tmp_path):
    root = tmp_path / "lib"
    (root / "drivers").mkdir(parents=True)
    (root / "drivers" / "adc.c").write_text("int adc;\n", encoding="utf-8")
    assert scan("srs", root)["inputs"]["code_root"] == [root.as_posix()]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert scan("sad", empty)["inputs"]["code_root"] == []
