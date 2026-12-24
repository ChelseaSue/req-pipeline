"""需求工作台 backend: project detection/registration, submit and import (pipeline start stubbed)."""
from pathlib import Path

import pytest
import yaml

from orchestrator import gitops, projects
from orchestrator.config import Home, load_config
from orchestrator.web import Backend
from tests.test_gitops import TARGET, repo, sh, write  # noqa: F401  (fixture reuse)

FORM = {"source_req_id": "OXY-SW-K1-LongPress-F-00012", "type": "功能需求", "function_module": "app-common",
        "description": "长按按键 2 秒熄灭 LED。短按不变", "asil": "ASIL B",
        "verification_criteria": "长按 2 秒熄灭\n短按不变"}


@pytest.fixture
def home(tmp_path, repo):
    write(repo / "docs" / "SRS.md", "# SRS\n"); write(repo / "docs" / "SAD.md", "# SAD\n"); write(repo / "Makefile", "all:\n")
    sh(repo, "add", "-A"); sh(repo, "commit", "-q", "-m", "docs"); sh(repo, "branch", "-f", TARGET, "main")
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {}, "agents": {"agent1": {"cli": "claude"}}}), encoding="utf-8")
    return h


def detected(repo, home):
    d = projects.detect_project(repo, home)
    return {**d, "name": "demo"}


# ------------------------------------------------------------------ projects
def test_detect_project_suggests_settings(repo, home):
    d = projects.detect_project(str(repo), home)
    assert d["problems"] == [] and d["target_branch"] == TARGET and TARGET in d["branches"]
    assert d["build"]["command"] == "mingw32-make" and d["build"]["clean_command"] == "mingw32-make clean"
    assert d["docs"]["srs"] == "docs/SRS.md" and d["docs"]["sad"] == "docs/SAD.md"
    assert d["module_roots"] == ["src"] and d["worktree_root"].endswith("worktrees/repo-develop-v0.1") and d["name"] == "repo-develop-v0.1"


def test_detect_project_problems(tmp_path, home):
    assert "目录不存在" in projects.detect_project(tmp_path / "nope", home)["problems"][0]
    (tmp_path / "plain").mkdir()
    assert "不是 git 仓库" in projects.detect_project(tmp_path / "plain", home)["problems"][0]


def test_register_project_merges_into_config_without_touching_projects_yaml(repo, home):
    b = Backend(home, kick=lambda h: "kicked")
    before = home.config.read_text(encoding="utf-8")
    name, problems = b.register_project(detected(repo, home))
    assert (name, problems) == ("demo", [])
    assert home.config.read_text(encoding="utf-8") == before                 # hand-written file untouched
    cfg = load_config(home.config)
    assert cfg["projects"]["demo"]["repo"] == Path(repo).as_posix() and cfg["projects"]["demo"]["target_branch"] == TARGET
    assert "demo" in b.project_choices()


def test_projects_yaml_wins_over_registered_file(repo, home):
    projects.save_project(home, "demo", {**detected(repo, home), "target_branch": "from-file"})
    home.config.write_text(yaml.safe_dump({"projects": {"demo": {"repo": "X", "target_branch": "hand"}}}), encoding="utf-8")
    assert load_config(home.config)["projects"]["demo"]["target_branch"] == "hand"


def test_register_rejects_broken_project(repo, home):
    d = {**detected(repo, home), "target_branch": "no-such-branch"}
    name, problems = Backend(home).register_project(d)
    assert name is None and any("no-such-branch" in p for p in problems)
    d = detected(repo, home)
    d["docs"] = {**d["docs"], "sad": "docs/missing.md"}
    name, problems = Backend(home).register_project(d)
    assert name is None and any("软件架构设计文件不存在" in p for p in problems)


# ------------------------------------------------------------------ submit / import
def test_submit_creates_requirement_with_company_fields_and_kicks(repo, home):
    kicks = []
    b = Backend(home, kick=lambda h: kicks.append(h) or "已在后台启动")
    b.register_project(detected(repo, home))
    rid, check = b.submit(FORM, "demo")
    assert rid == "REQ-001" and check.errors == [] and len(kicks) == 1
    r = b.store().load(rid)
    assert r["source_req_id"] == "OXY-SW-K1-LongPress-F-00012" and r["title"] == "长按按键 2 秒熄灭 LED"
    assert r["acceptance_criteria"] == ["长按 2 秒熄灭", "短按不变"]
    assert r["attributes"] == {"type": "功能需求", "function_module": "app-common", "asil": "ASIL B"}
    assert "OXY-SW-K1-LongPress-F-00012" in r["history"][0]["note"]
    rid2, check2 = b.submit(FORM, "demo")                                     # same company ID again
    assert rid2 is None and any("需求ID OXY-SW-K1-LongPress-F-00012 已经录入过" in e for e in check2.errors) and len(kicks) == 1


def test_submit_blocked_without_valid_project(home):
    rid, check = Backend(home, kick=lambda h: "x").submit(FORM, "unknown")
    assert rid is None and check.errors[0] == "请选择或登记一个工程"


def test_import_rows_in_order_and_kicks_once(repo, home):
    kicks = []
    b = Backend(home, kick=lambda h: kicks.append(1) or "kicked")
    b.register_project(detected(repo, home))
    rows = [{**FORM, "source_req_id": "A-00001"}, {**FORM, "source_req_id": "A-00002", "description": ""},
            {**FORM, "source_req_id": "A-00003"}, {**FORM, "source_req_id": "A-00001"}]
    created, messages = b.import_rows(rows, "demo")
    assert created == ["REQ-001", "REQ-002"] and len(kicks) == 1
    assert any("A-00002" in m and "描述必填" in m for m in messages) and any("A-00001" in m for m in messages[1:])
    assert [r["id"] for r in b.requirements()] == ["REQ-002", "REQ-001"]      # newest first on the list page


# ------------------------------------------------------------------ traceability in prompts and merges
def test_context_shows_company_id_and_attributes(tmp_path):
    from orchestrator.steps import AgentSteps
    h = Home(tmp_path)
    steps = AgentSteps({"projects": {"p": {"target_branch": "dev", "docs": {}, "module_roots": ["src"]}}}, h)
    req = {"id": "REQ-004", "title": "t", "description": "d", "acceptance_criteria": ["c"], "project": "p",
           "design": {"base_commit": "abc123def456"}, "source_req_id": "OXY-00012",
           "attributes": {"type": "功能需求", "asil": "ASIL B"}}
    ctx = steps._context(req)
    assert "- 需求ID：OXY-00012" in ctx and "- 类型：功能需求" in ctx and "- ASIL 等级：ASIL B" in ctx
    old = {**req, "source_req_id": "", "attributes": {}}
    assert "需求ID" not in steps._context(old)
