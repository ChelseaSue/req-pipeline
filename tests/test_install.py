"""Packaging, after-install setup and the environment self-check (step 8)."""
import os
import zipfile
from pathlib import Path

import pytest
import yaml

from orchestrator import doctor, package, setup
from orchestrator.config import CODE_ROOT, Home
from tests.test_gitops import sh, write


# ------------------------------------------------------------------ package
@pytest.fixture
def program(tmp_path):
    """A small program folder under git, with the workflow documents committed in docs/workflow/."""
    root = tmp_path / "src" / "req-pipeline"
    root.mkdir(parents=True)
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.name", "t"); sh(root, "config", "user.email", "t@example.invalid")
    write(root / "SKILL.md", "# skill\n"); write(root / "req.py", "print('x')\n")
    write(root / "install.cmd", "@echo off\n"); write(root / "docs" / "安装与使用说明.md", "# 安装\n")
    write(root / ".gitignore", ".venv/\n"); write(root / ".venv" / "python.exe", "binary")
    for name in package.WORKFLOW_DOCS:
        write(root / "docs" / "workflow" / name, "# doc\n")
    sh(root, "add", "-A"); sh(root, "commit", "-q", "-m", "v1")
    return root


def test_package_contains_committed_files_version_and_workflow_docs(program, tmp_path):
    write(program / "draft.txt", "not committed")
    write(program / "SKILL.md", "# skill (edited)\n")                           # " M SKILL.md", listed first
    path, notes = package.build(tmp_path / "release", repo=program, markers=[])
    assert any("：SKILL.md、draft.txt" in n for n in notes), notes                # names intact (was "KILL.md")
    names = set(zipfile.ZipFile(path).namelist())
    assert {"req-pipeline/SKILL.md", "req-pipeline/req.py", "req-pipeline/install.cmd", "req-pipeline/VERSION",
            "req-pipeline/docs/安装与使用说明.md", "req-pipeline/docs/workflow/需求自动化工作流_v1.0.drawio",
            "req-pipeline/docs/workflow/落地实施步骤_v1.0.md"} <= names
    assert not any("没有这些工作流文档" in n for n in notes)
    assert not any(".venv" in n or "draft.txt" in n for n in names)
    assert any("draft.txt" in n for n in notes)                                   # uncommitted work is pointed out
    assert path.name.startswith("req-pipeline-v1.0.0-") and path.with_name(path.name + ".sha256").exists()
    assert "req-pipeline 1.0.0" in zipfile.ZipFile(path).read("req-pipeline/VERSION").decode()


def test_package_refuses_personal_data(program, tmp_path):
    write(program / "config" / "x.yaml", "HTTPS_PROXY: http://10.1.2.3:3128\n")
    sh(program, "add", "-A"); sh(program, "commit", "-q", "-m", "oops")
    with pytest.raises(package.PackageError, match="config/x.yaml"):
        package.build(tmp_path / "release", repo=program, markers=["10.1.2.3:3128"])


# ------------------------------------------------------------------ doctor
def test_doctor_reports_missing_tools_and_broken_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "user"))
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {"p": {"repo": str(tmp_path / "missing")}},
                                        "agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}}),
                        encoding="utf-8")
    present = {"claude"}
    which = lambda name: f"C:/bin/{name}.exe" if name in present else None
    monkeypatch.setattr(doctor, "_version", lambda cmd, which_: "1.0" if which_(cmd[0]) else None)

    def imp(name):
        if name == "mammoth":
            raise ImportError(name)
    items = {i.name: i for i in doctor.check(h, which=which, import_module=imp)}
    assert items["git"].state == doctor.FAIL and "git-scm" in items["git"].fix
    assert items["gcc"].state == doctor.WARN and items["ceedling"].state == doctor.WARN
    assert items["Python 依赖"].state == doctor.FAIL and "mammoth" in items["Python 依赖"].detail
    assert items["claude CLI"].state == doctor.OK and items["codex CLI"].state == doctor.FAIL
    assert items["工程 p"].state == doctor.FAIL and "不存在" in items["工程 p"].detail
    assert items["req-pipeline skill 入口"].state == doctor.FAIL
    text, code = doctor.report(list(items.values()))
    assert code == 1 and "✖ git" in text and "必需条件不满足" in text


# ------------------------------------------------------------------ setup
def test_setup_installs_skills_entry_and_working_directory(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("HOME", str(user))
    h = Home(tmp_path / "home")
    entry = user / ".claude" / "skills" / "req-pipeline"
    try:
        h.root.mkdir()
        h.config.write_text(yaml.safe_dump({"projects": {}, "agents": {"agent1": {"cli": "claude"},
                                                                       "agent2": {"cli": "claude"}}}), encoding="utf-8")
        lines = setup.run(h, shortcut=False, cscope=False)
        assert h.config.exists() and "已存在，未改动" in lines[0] and "只安装 Claude 的 skills" in lines[1]
        for skill in ("srs-generator", "sad-generator", "swdd-generator", "swuv"):
            assert (user / ".claude" / "skills" / skill / "SKILL.md").exists()
        assert not (user / ".codex").exists()                                     # Codex not used, not installed
        assert entry.resolve() == CODE_ROOT.resolve() and (entry / "SKILL.md").exists()
        again = setup.run(h, shortcut=False, cscope=False)
        assert "已存在，未改动" in again[0] and any("skill 入口已就绪" in x for x in again)
        assert all("已一致" in x for x in again if x.startswith("skills"))
    finally:
        if os.path.lexists(entry):
            os.rmdir(entry) if os.name == "nt" else os.unlink(entry)            # the link only, never its target


def test_skill_entry_pointing_elsewhere_is_kept_as_backup(tmp_path):
    entry = tmp_path / "skills" / "req-pipeline"
    write(entry / "SKILL.md", "# an older copy\n")
    target = tmp_path / "program"
    write(target / "SKILL.md", "# new\n")
    try:
        msg = setup.link_skill_entry(entry, target)
        assert "已改名为 req-pipeline.bak-" in msg and entry.resolve() == target.resolve()
        backups = [p for p in entry.parent.iterdir() if p.name.startswith("req-pipeline.bak-")]
        assert len(backups) == 1 and (backups[0] / "SKILL.md").read_text(encoding="utf-8") == "# an older copy\n"
    finally:
        if os.path.lexists(entry):
            os.rmdir(entry) if os.name == "nt" else os.unlink(entry)


def test_markers_include_commented_proxies_but_not_shipped_placeholders(tmp_path, monkeypatch):
    """Lesson 26: a proxy that was only commented out in projects.yaml slipped into the package."""
    h = tmp_path / "home"
    write(h / "projects.yaml", "agents:\n  agent2:\n    cli: claude\n    # env: {HTTPS_PROXY: http://10.9.8.7:3128}\n"
                               "    # placeholder: http://127.0.0.1:7890\n")
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(h))
    marks = package.personal_markers(tmp_path)
    assert "http://10.9.8.7:3128" in marks and "http://127.0.0.1:7890" not in marks


def test_requirements_file_is_ascii():
    """Lesson 27: pip reads requirements.txt in the system code page (GBK on Chinese Windows); a Chinese comment
    made `pip install -r` fail on a fresh machine."""
    assert (CODE_ROOT / "requirements.txt").read_bytes().isascii()
