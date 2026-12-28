"""软件需求设计 → 只生成追溯矩阵 (user request 2026-12-24): an SRS that exists already, the system requirements and
(optionally) the system architecture -> the 056 matrix, from the links the documents write down only; and the task
page's progress (step clock, actions in words)."""
import os
import time
from pathlib import Path

import openpyxl
import yaml

from orchestrator import design as dz
from orchestrator import gitops, webdata
from orchestrator.design import DesignFlow, bind_project, merge_scan, scan
from orchestrator.fake import fake_design_runner
from orchestrator.progress import command_text, tool_text
from orchestrator.web_design import duration_text, step_clock
from tests.test_design import run_all
from tests.test_design_project import git, setup
from tests.test_trace_matrix import template

TPL = "软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx"      # found by its name, no form number


def trace_repo(tmp_path, srs_text="# SRS\n| 需求ID | FAKE_SRS_APP_001 |\n覆盖需求：SR-01-001\n"):
    repo, h, cfg, store, _, _ = setup(tmp_path, {"srs": "docs/SRS.md"})
    (repo / "docs/SRS.md").write_text(srs_text, encoding="utf-8")
    (repo / "系统需求").mkdir(exist_ok=True)
    (repo / "系统需求/系统需求说明.md").write_text("# 系统需求\nSR-01-001 假系统需求\n", encoding="utf-8")
    (repo / "templates").mkdir()
    template(repo / "templates" / TPL, ["与系统需求正向", "与系统需求反向", "与系统架构正向", "与系统架构反向"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "docs")
    git(repo, "branch", "-f", "develop", "main")
    calls = []

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        return fake_design_runner(agent, spec, prompt, **kw)
    return repo, h, cfg, store, DesignFlow(store, cfg, runner=runner), calls     # the real matrix script


def new_trace_task(store, cfg, srs=None):
    p = cfg["projects"]["fw"]
    rows = merge_scan({}, scan(dz.TRACE_ONLY, p["repo"], p)["inputs"])
    rows["system_req"] = {"paths": [(Path(p["repo"]) / "系统需求/系统需求说明.md").as_posix()], "candidates": [],
                          "source": "手动选择"}
    if srs:
        rows["srs"] = {"paths": [srs], "candidates": [], "source": "手动选择"}
    t = store.create(kind=dz.TRACE_ONLY, title="诊断服务", project="fw", root=p["repo"], word=False, trace=True,
                     inputs=rows)
    bind_project(t, p)
    store.save(t)
    return t


def test_only_the_matrix_is_made_from_the_written_links_and_committed_without_touching_the_srs(tmp_path):
    repo, h, cfg, store, flow, calls = trace_repo(tmp_path)
    before = yaml.safe_load((h.projects_dir / "fw.yaml").read_text(encoding="utf-8"))["docs"]
    t = new_trace_task(store, cfg)
    assert t["inputs"]["srs"]["paths"] == [(repo / "docs/SRS.md").as_posix()] and t["inputs"]["srs"]["source"] == "项目信息"
    assert t["inputs"]["srs_trace_template"]["paths"][0].endswith(TPL) and not t["targets"]
    assert dz.problems_before_start(t) == [] and dz.decision_keys(dz.TRACE_ONLY) == []
    flow.confirm(t["id"], {})
    assert store.load(t["id"])["status"] == "queued"
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    assert [r["step"] for r in t["runs"]] == ["gen_trace"]
    assert "追溯整理模式" in calls[0] and "不要根据内容推断" in calls[0] and "中文" in calls[0]
    r = t["results"]["srs"]
    assert r["source_warnings"] == [] and Path(r["trace_source"]).parent == h.runs / t["id"]
    assert r["trace"]["gap_count"] == 0 and "覆盖率 100.0%" in r["trace"]["lines"][0]
    pub = t["results"]["published"]
    assert pub["files"] == ["docs/SRS_追溯矩阵.xlsx"] and pub["registered"] == []        # named after the SRS
    assert gitops.exists_in(repo, "develop", "docs/SRS_追溯矩阵.xlsx")
    assert git(repo, "show", "develop:docs/SRS.md").startswith("# SRS")                    # the SRS stays as it was
    after = yaml.safe_load((h.projects_dir / "fw.yaml").read_text(encoding="utf-8"))["docs"]
    assert after == before            # no new fingerprint: development items in progress do not start over
    wb = openpyxl.load_workbook(Path(r["trace"]["xlsx"]))
    fwd = [[c.value for c in row] for row in wb["与系统需求正向"].iter_rows(min_row=4, max_row=4, min_col=2, max_col=6)]
    assert fwd[0][1] == "SR-01-001" and fwd[0][3] == "FAKE_SRS_APP_001"
    assert "追溯矩阵到" in t["history"][-2]["note"] and t["history"][-2]["to"] == "review"


def test_the_trace_list_beside_the_srs_is_handed_to_the_agent(tmp_path):
    """The links to the system architecture are only there since 2026-12-28, not in the SRS."""
    repo, h, cfg, store, flow, calls = trace_repo(tmp_path)
    t = new_trace_task(store, cfg)
    keys = [i["key"] for i in dz.build_trace_job(t, tmp_path)["inputs"]]
    assert "srs_trace_list" not in keys
    side = repo / "docs/SRS_追溯清单.md"
    side.write_text("| 需求ID |\n", encoding="utf-8")
    row = next(i for i in dz.build_trace_job(t, tmp_path)["inputs"] if i["key"] == "srs_trace_list")
    assert row["path"] == side.as_posix()
    assert "srs_trace_list" in dz.trace_prompt(t, tmp_path / "j.json", tmp_path / "o.md")


def test_another_srs_may_be_picked_and_ids_its_documents_do_not_have_are_reported(tmp_path):
    repo, h, cfg, store, flow, _ = trace_repo(tmp_path)
    other = repo / "需求" / "客户软件需求.md"
    other.parent.mkdir()
    other.write_text("# 客户的 SRS\n没有那条需求\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "other")
    git(repo, "branch", "-f", "develop", "main")
    t = new_trace_task(store, cfg, srs=other.as_posix())
    assert t["inputs"]["srs"]["paths"] == [other.as_posix()]                 # bind_project keeps a hand-picked SRS
    flow.confirm(t["id"], {})
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    warn = t["results"]["srs"]["trace"]["warnings"]
    assert any("软件需求编号在软件需求规范 SRS里找不到原文" in x and "FAKE_SRS_APP_001" in x for x in warn)
    assert t["results"]["published"]["files"] == ["docs/客户软件需求_追溯矩阵.xlsx"]


def test_inputs_of_a_trace_only_task(tmp_path):
    t = {"kind": dz.TRACE_ONLY, "inputs": {}, "output_dirs": {"srs": tmp_path.as_posix()}}
    assert dz.input_keys(dz.TRACE_ONLY) == ["system_req", "sys_arch", "srs", "srs_trace_template"]
    assert set(dz.problems_before_start(t)) == {"缺少必需输入：系统需求", "缺少必需输入：软件需求规范 SRS",
                                                "缺少必需输入：软件需求追溯矩阵模板"}
    arch = next(r for r in dz.gap_rows(t) if r["key"] == "sys_arch")
    assert not arch["required"] and arch["choice"] == "na" and "未提供系统架构" in arch["text"]
    assert dz.first_step(dz.TRACE_ONLY) == "gen_trace" and dz.first_step("srs") == "gen_srs"


def test_actions_are_told_in_words():
    assert command_text('python -X utf8 "C:/u/.claude/skills/srs-generator/scripts/extract_docx.py" "C:/a b/x.docx"') \
        == "运行脚本 extract_docx.py"
    assert command_text('python -X utf8 -W ignore -c "\nimport openpyxl\n"') == "运行 Python 代码片段"
    assert command_text("git status") == "git status"
    assert tool_text("Write", {"file_path": "C:/w/_gen_srs.py", "content": "x" * 104925}) == \
        "Write C:/w/_gen_srs.py（约 10.5 万字）"
    rows = webdata.parse_activity(["    21:05:01 agent1 Bash 运行脚本 extract_docx.py；Write C:/w/a.md（约 300 字）",
                                   "    21:06:00 agent1 Skill srs-generator"], {"agent1": "Claude Code"}, keep=8)
    assert [(r["verb"], r["target"]) for r in rows] == [("运行脚本", "extract_docx.py"), ("写入", "C:/w/a.md（约 300 字）"),
                                                        ("加载技能", "srs-generator")]


def test_the_step_clock_says_how_long_and_whether_the_agent_is_there(tmp_path):
    began = time.time() - 20 * 60
    t = {"id": "DS-009", "history": [{"time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(began))}]}
    d = tmp_path / "DS-009"
    d.mkdir()
    old = d / "gen_srs.1.jsonl"                      # an earlier step's log does not count
    old.write_text("{}\n", encoding="utf-8")
    os.utime(old, (began - 600, began - 600))
    c = step_clock(tmp_path, t)
    assert 19 * 60 < c["elapsed"] < 21 * 60 and c["idle"] is None and not c["running"]
    log = d / "gen_srs.2.jsonl"
    log.write_text("{}\n", encoding="utf-8")
    os.utime(log, (time.time() - 9 * 60, time.time() - 9 * 60))
    (d / "gen_srs.2.pid").write_text("1", encoding="utf-8")
    c = step_clock(tmp_path, t)
    assert 8 * 60 < c["idle"] < 10 * 60 and c["running"]
    assert duration_text(30) == "不到 1 分钟" and duration_text(9 * 60 + 5) == "9 分钟" and duration_text(65 * 60) == "1 小时 5 分"
