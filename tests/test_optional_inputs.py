"""Optional build command and optional SRS / SAD; Word documents converted to Markdown on the 项目信息 page.

Build commands: the workflow knows no build system. Without a command, or after a build failure that is the
environment's fault, the 编译适配 step (an agent) works out from the reference script / notes a person gave how to
build the worktree and writes .req-build/build.cmd; after one automatic try a person decides (user decision).
"""
import shutil
import zipfile
from pathlib import Path

import pytest

from orchestrator import docconv, gitops, projects
from orchestrator.web import Backend
from tests.test_gitops import BUILD, TARGET, repo, sh, write  # noqa: F401  (fixture reuse)
from tests.test_steps import DEV_RESULT, code_edit, env, to_approval, uv_edit  # noqa: F401
from tests.test_web_backend import detected, home  # noqa: F401

PASS = "@echo off\r\necho build ok\r\nexit /b 0\r\n"
MISSING_TOOL = "@echo off\r\nno_such_tool_abc app.ewp -build Debug\r\n"


def no_placeholders(runner):
    for c in runner.calls:
        assert "{{" not in c["prompt"] and "{{" not in c["rules"], (c["step"], c["prompt"][:200])


def develop_with(env_problem=False, reason="", text="int button(void) { return 2; }\n"):
    def edit(wd):
        code_edit(wd, text)
        return {**DEV_RESULT, "self_build": {"ran": False, "passed": False, "note": ""},
                "build_env_problem": {"is_env_problem": env_problem, "reason": reason}}
    return edit


def build_setup_with(script=PASS, needs_human="", touch=None, passed=True):
    def adapt(wd):
        if script is not None:
            (wd / ".req-build").mkdir(exist_ok=True)
            (wd / ".req-build" / "build.cmd").write_bytes(script.encode("utf-8"))
        if touch:
            (wd / touch).write_text("changed by build_setup\n", encoding="utf-8")
        return {"summary": "用 build.cmd 编译", "how": "调用编译工具编译工程", "needs_human": needs_human,
                "self_test": {"ran": script is not None, "passed": passed, "note": "0 errors"}}
    return adapt


def doc_edit(wd):
    from tests.test_steps import doc_edit as edit
    return edit(wd)


def until(wf, store, rid, status, limit=20):
    for _ in range(limit):
        if store.load(rid)["status"] == status:
            return
        wf.tick()
    assert store.load(rid)["status"] == status, store.load(rid)["block_reason"]


# ------------------------------------------------------------------ no SRS / SAD, no build command
def test_no_documents_and_no_build_command_still_reach_done(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["docs"] = {"swdd_dir": "docs/swdd"}
    cfg["projects"]["demo"]["build"] = {}
    runner.results["develop"] = develop_with()
    runner.results["build_setup"] = build_setup_with(PASS)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, deviation=["与方案原文不同：计数器放在 button 内"])
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    steps = [c["step"] for c in runner.calls]
    assert "doc_update" not in steps and steps.index("develop") < steps.index("build_setup")
    assert req["outputs"]["doc_update"]["skipped"] and req["outputs"]["build_check"]["exit_code"] == 0
    design = runner.calls[0]["prompt"]
    assert "本工程没有软件需求规范（SRS）、软件架构设计（SAD）" in design and "由编译适配步骤确定" in design
    dev = next(c for c in runner.calls if c["step"] == "develop")
    assert "本工程没有 SRS / SAD" in dev["prompt"] and "还没有编译命令" in dev["prompt"]
    assert not any(t.startswith(("Bash", "PowerShell")) for t in dev["policy"].allowed_tools)   # nothing to run
    bs = next(c for c in runner.calls if c["step"] == "build_setup")
    assert "工程还没有编译命令" in bs["prompt"] and "没有提供" in bs["prompt"] and "%CD%" in bs["prompt"]
    assert "Bash(.req-build/build.cmd *)" in bs["policy"].allowed_tools and "Edit" in bs["policy"].allowed_tools
    assert str(Path(repo).parent) in bs["policy"].add_dirs and ".req-build/" in bs["rules"]
    out = req["outputs"]["build_setup"]
    assert out["command"].endswith('build.cmd"') and out["saved_to_project"] is False   # projects.yaml: not rewritten
    assert (Path(cfg["projects"]["demo"]["worktree_root"]) / "_build" / "build.cmd").read_bytes() == PASS.encode()
    assert not any(f.startswith(".req-build") for f in gitops.tracked_files(repo, TARGET))   # never committed
    no_placeholders(runner)


def test_build_setup_gets_the_reference_script_and_the_notes(env, repo, tmp_path):
    h, cfg, store, wf, runner, rid = env
    ref = tmp_path / "super" / "build_all.bat"
    write(ref, "@echo off\r\nrem builds the bootloader and the application, then merges\r\n")
    cfg["projects"]["demo"]["build"] = {"reference": str(ref), "notes": "只编 APP，Debug 配置"}
    runner.results["doc_update"] = doc_edit
    runner.results["develop"] = develop_with()
    runner.results["build_setup"] = build_setup_with(PASS)
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    until(wf, store, rid, "unit_verify")
    bs = next(c for c in runner.calls if c["step"] == "build_setup")
    assert str(ref) in bs["prompt"] and "builds the bootloader and the application" in bs["prompt"]
    assert "只编 APP，Debug 配置" in bs["prompt"] and str(ref.parent) in bs["policy"].add_dirs


def test_environment_failure_gets_one_build_setup_then_a_person_then_works_after_resume(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"] = {"command": "no_such_build_tool_xyz app.ewp", "timeout_s": 30}
    runner.results["doc_update"] = doc_edit
    runner.results["develop"] = develop_with()
    runner.results["build_setup"] = build_setup_with(MISSING_TOOL)
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    until(wf, store, rid, "blocked")
    req = store.load(rid)
    assert [r["step"] for r in req["runs"]][-5:] == ["develop", "code_review", "build_check", "build_setup", "build_check"]
    assert "编译适配后仍未解决" in req["block_reason"] and "恢复到「编译适配」" in req["block_reason"]
    assert req["counters"]["build_fail"] == 0                              # not the code's fault
    bs = next(c for c in runner.calls if c["step"] == "build_setup")
    assert "no_such_build_tool_xyz" in bs["prompt"]                       # it sees the failing command and its output
    assert "不是内部或外部命令" in bs["prompt"] or "not recognized" in bs["prompt"]

    runner.results["build_setup"] = build_setup_with(PASS)
    wf.resume(rid, "build_setup", "参考脚本在 D:/super/build_all.bat，只编 APP")
    until(wf, store, rid, "unit_verify")
    last = [c for c in runner.calls if c["step"] == "build_setup"][-1]
    assert "参考脚本在 D:/super/build_all.bat，只编 APP" in last["prompt"]          # the resume note reaches it
    assert "（已有上次适配生成的版本" in last["prompt"]                          # improves the previous script


def test_develop_can_say_a_build_failure_is_not_a_code_problem(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"] = {"command": "exit 3", "timeout_s": 30}
    runner.results["doc_update"] = doc_edit
    runner.results["develop"] = develop_with()
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    until(wf, store, rid, "develop", 3)
    until(wf, store, rid, "build_check", 3)
    wf.tick()                                                              # exit 3: counted, back to develop
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["build_fail"] == 1
    runner.results["develop"] = develop_with(True, "日志显示编译脚本找不到依赖文件夹，代码没有错误")
    wf.tick()
    rework = [c for c in runner.calls if c["step"] == "develop"][-1]
    assert "build_env_problem" in rework["prompt"] and "不要修改代码" in rework["prompt"]
    req = store.load(rid)
    assert req["status"] == "build_setup" and req["counters"]["build_fail"] == 0
    assert "代码没有错误" in req["history"][-1]["note"]


def test_build_setup_may_not_touch_the_repository_and_says_what_a_person_must_provide(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"] = {}
    runner.results["doc_update"] = doc_edit
    runner.results["develop"] = develop_with()
    runner.results["build_setup"] = build_setup_with(None, needs_human="本机没有安装 IAR，请安装或提供编译服务器",
                                                     touch="src/button/button.c")
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    until(wf, store, rid, "blocked")
    req = store.load(rid)
    assert "本机没有安装 IAR" in req["block_reason"] and "恢复到「编译适配」" in req["block_reason"]
    assert req["runs"][-1]["repo_changes_discarded"] == ["src/button/button.c"]
    assert "changed by build_setup" not in (Path(req["worktree"]) / "src" / "button" / "button.c").read_text()


def test_adapted_command_is_saved_for_a_page_registered_project_only(tmp_path):
    from orchestrator.config import Home
    h = Home(tmp_path / "home")
    projects.save_project(h, "demo", {"repo": "D:/r", "target_branch": "main", "build": {"command": "", "notes": "只编 APP"}})
    assert projects.save_build(h, "demo", {"command": '"C:/wt/_build/build.cmd"', "adapted": {"by": "BUG-001"}})
    import yaml
    text = (h.projects_dir / "demo.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["build"] == {"command": '"C:/wt/_build/build.cmd"', "notes": "只编 APP", "adapted": {"by": "BUG-001"}}
    assert text.startswith("# Registered from the web page")
    assert projects.save_build(h, "written-by-hand", {"command": "x"}) is False


def test_every_cmd_message_for_a_bad_tool_path_counts_as_an_environment_problem():
    from orchestrator.executor import NOT_FOUND_MARKERS
    for msg in ("'x' 不是内部或外部命令，也不是可运行的程序", "系统找不到指定的路径。", "The system cannot find the path specified.",
                "文件名、目录名或卷标语法不正确。", "The filename, directory name, or volume label syntax is incorrect."):
        assert any(m in msg for m in NOT_FOUND_MARKERS), msg


def test_build_whose_tool_is_missing_is_offered_but_not_prefilled(tmp_path, home, monkeypatch):
    from tests.test_project_info import new_repo
    monkeypatch.setattr(projects, "_find_exe", lambda name, patterns: "")
    r = new_repo(tmp_path / "fw", {"ewarm/a.ewp": "<configuration><name>Debug</name></configuration>", "src/x/x.c": ""})
    info = projects.inspect_repo(r, home)
    assert info["builds"][0]["note"] and info["build"]["command"] == ""


def test_configured_build_command_may_be_run_by_develop(env, repo):
    h, cfg, store, wf, runner, rid = env
    runner.results["doc_update"] = doc_edit
    runner.results["develop"] = develop_with()
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    wf.tick(); wf.tick(); wf.tick()
    assert store.load(rid)["status"] == "build_check"                     # a command exists: no 编译适配
    dev = next(c for c in runner.calls if c["step"] == "develop")
    assert "Bash(echo ok)" in dev["policy"].allowed_tools and "不要为了让编译通过去修改工程配置" in dev["prompt"]


def test_only_sad_is_updated_when_the_project_has_no_srs(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["docs"] = {"sad": "docs/SAD.md", "swdd_dir": "docs/swdd"}

    def sad_only(wd):
        (wd / "docs").mkdir(exist_ok=True)
        (wd / "docs" / "SAD.md").write_text("# SAD v2\n", encoding="utf-8")
        (wd / "docs" / "SRS.md").write_text("# must not be created\n", encoding="utf-8")
        from tests.test_steps import DOC_RESULT
        return {**DOC_RESULT, "srs": {"added": [], "modified": [], "deprecated": [], "sections": []}}
    runner.results["doc_update"] = sad_only
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop", req["block_reason"]
    c = next(c for c in runner.calls if c["step"] == "doc_update")
    assert "sad-generator" in c["prompt"] and "srs-generator" not in c["prompt"] and "本工程没有 SRS" in c["prompt"]
    assert "`docs/SAD.md`" in c["rules"] and "SRS.md" not in c["rules"]
    assert req["outputs"]["doc_update"]["updated_docs"] == ["docs/SAD.md"]
    assert req["runs"][-1]["stray_files_discarded"] == ["docs/SRS.md"]
    no_placeholders(runner)


def test_validate_accepts_a_project_without_documents_or_build(repo, home):
    d = detected(repo, home)
    d["docs"] = {"swdd_dir": "docs/swdd"}
    d["build"] = {}
    assert projects.validate_project(d) == []


# ------------------------------------------------------------------ build systems
def test_detect_iar_keil_cmake_from_the_development_branch(tmp_path):
    from tests.test_project_info import new_repo
    ewp = ("<project><configuration><name>Debug</name></configuration>"
           "<configuration><name>Release</name></configuration></project>")
    r = new_repo(tmp_path / "fw", {"ewarm/app.ewp": ewp, "mdk/app.uvprojx": "<x/>", "CMakeLists.txt": "",
                                   "src/a/a.c": ""})
    builds = projects.detect_builds(r, "main")
    labels = [b["label"] for b in builds]
    assert labels == ["IAR ewarm/app.ewp [Debug]", "IAR ewarm/app.ewp [Release]", "Keil mdk/app.uvprojx", "CMake"]
    iar = builds[0]["command"]
    assert "IarBuild" in iar and "ewarm/app.ewp -build Debug" in iar and builds[0]["clean_command"] == ""
    assert projects.detect_builds(new_repo(tmp_path / "none", {"a.c": ""}), "main") == []


def test_effective_build_order():
    cfg = {"build": {"command": "make", "clean_command": "make clean"}}
    assert projects.effective_build(cfg, {"outputs": {}}) == ("make", "make clean", "config")
    own = {"outputs": {"build_setup": {"command": '"C:/wt/_build/build.cmd"', "saved_to_project": False}}}
    assert projects.effective_build(cfg, own) == ('"C:/wt/_build/build.cmd"', "", "build_setup")   # hand-written project
    saved = {"outputs": {"build_setup": {"command": "old", "saved_to_project": True}}}
    assert projects.effective_build(cfg, saved) == ("make", "make clean", "config")        # the page setting wins
    assert projects.effective_build({}, {"outputs": {}}) == ("", "", "")


# ------------------------------------------------------------------ Word documents
def make_docx(path: Path, heading: str, with_table: bool = True, merged: bool = False) -> bytes:
    """A minimal valid .docx (heading, paragraph, optional table) without python-docx."""
    body = (f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>SWR-001 长按 2 秒熄灭 LED。</w:t></w:r></w:p>')
    if with_table:
        cell = lambda t: f"<w:tc><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:tc>"
        body += f"<w:tbl><w:tr>{cell('编号')}{cell('描述')}</w:tr><w:tr>{cell('SWR-001')}{cell('长按')}</w:tr></w:tbl>"
    if merged:
        span = '<w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>合并的标题</w:t></w:r></w:p></w:tc>'
        cell = lambda t: f"<w:tc><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:tc>"
        body += f"<w:tbl><w:tr>{span}</w:tr><w:tr>{cell('a')}{cell('b')}</w:tr></w:tbl>"
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body}</w:body></w:document>")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/document.xml", doc)
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        z.writestr("word/styles.xml",
                   '<?xml version="1.0" encoding="UTF-8"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>')
    return path.read_bytes()


def test_docx_to_markdown(tmp_path):
    data = make_docx(tmp_path / "SRS.docx", "软件需求规范")
    files = docconv.docx_to_md(data, "docs/SRS.md", "SRS.docx")
    text = files["docs/SRS.md"].decode("utf-8")
    assert text.startswith("<!-- 由 Word 文档 SRS.docx 转换而来") and "# 软件需求规范" in text
    assert "SWR-001 长按 2 秒熄灭 LED" in text and "| 编号" in text
    assert docconv.md_path_for("spec/系统 SAD v2.docx") == "spec/系统 SAD v2.md"


def test_merged_cell_tables_stay_html_and_bad_files_are_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(docconv, "pandoc_path", lambda: None)              # the built-in converter
    text = docconv.docx_to_md(make_docx(tmp_path / "a.docx", "SAD", merged=True), "SAD.md", "a.docx")["SAD.md"]
    text = text.decode("utf-8")
    assert "<table>" in text and 'colspan="2"' in text and "| 编号" in text and "KEEPHTMLTABLE" not in text
    with pytest.raises(docconv.ConversionError, match="Word 转 Markdown 失败（bad.docx）"):
        docconv.docx_to_md(b"not a zip", "x.md", "bad.docx")


def test_word_documents_are_converted_and_committed_on_save(repo, home, tmp_path):
    b = Backend(home)
    make_docx(repo / "spec" / "SAD_v3.docx", "软件架构设计")              # in the working copy, not committed
    d = detected(repo, home)
    d["docs"] = {"srs": "docs/SRS.md", "sad": "spec/SAD_v3.docx", "swdd_dir": "docs/swdd"}
    dropped = {"docs/SRS_v2.docx": make_docx(tmp_path / "x.docx", "软件需求规范")}
    d["docs"]["srs"] = "docs/SRS_v2.docx"
    name, problems, sha = b.save_project_info(d, dropped)
    assert (name, problems) == ("demo", []) and sha
    assert gitops.exists_in(repo, TARGET, "spec/SAD_v3.md") and gitops.exists_in(repo, TARGET, "docs/SRS_v2.md")
    assert not gitops.exists_in(repo, TARGET, "docs/SRS_v2.docx")          # only the Markdown goes in
    saved = b.cfg()["projects"]["demo"]["docs"]
    assert saved["sad"] == "spec/SAD_v3.md" and saved["sad_source"] == "spec/SAD_v3.docx"
    assert saved["srs"] == "docs/SRS_v2.md" and saved["srs_source"] == "docs/SRS_v2.docx"
    assert projects.validate_project(b.cfg()["projects"]["demo"]) == []


def test_document_status_text_for_every_state_and_empty_path():
    """Lesson 21: the page built every status text at once; the Word text crashed on an empty path."""
    from orchestrator.web import doc_status_text
    for state in ("none", "branch", "commit", "convert", "missing", "bad_ext"):
        for path in ("", "docs/SAD.docx", "docs/SAD.md"):
            text, color = doc_status_text(state, path)
            assert text and color.startswith("text-")
    assert "docs/SAD.md" in doc_status_text("convert", "docs/SAD.docx")[0]
    assert docconv.md_path_for("") == ""


def test_conversion_failure_is_reported_not_raised(repo, home, monkeypatch):
    def boom(*a, **k):
        raise docconv.ConversionError("Word 转 Markdown 失败（坏文件）")
    monkeypatch.setattr(docconv, "docx_to_md", boom)
    d = detected(repo, home)
    d["docs"] = {**d["docs"], "sad": "docs/bad.docx"}
    name, problems, _ = Backend(home).save_project_info(d, {"docs/bad.docx": b"not a zip"})
    assert name is None and "转 Markdown 失败" in problems[0]


def test_tool_output_in_the_system_code_page_is_decoded():
    from orchestrator.gitops import decode_output
    assert decode_output("编译通过".encode("utf-8")) == "编译通过"
    gbk = "'x' 不是内部或外部命令".encode("gbk")
    import locale
    if (locale.getpreferredencoding(False) or "").lower() in ("cp936", "gbk", "mbcs"):
        assert "不是内部或外部命令" in decode_output(gbk)
    else:
        assert decode_output(gbk)                                       # never raises
