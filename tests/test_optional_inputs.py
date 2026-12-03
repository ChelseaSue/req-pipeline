"""Optional build command and optional SRS / SAD; Word documents converted to Markdown on the 项目信息 page."""
import shutil
import zipfile
from pathlib import Path

import pytest

from orchestrator import docconv, gitops, projects
from orchestrator.web import Backend
from tests.test_gitops import BUILD, TARGET, repo, sh, write  # noqa: F401  (fixture reuse)
from tests.test_steps import DEV_RESULT, code_edit, env, to_approval, uv_edit  # noqa: F401
from tests.test_web_backend import detected, home  # noqa: F401


def no_placeholders(runner):
    for c in runner.calls:
        assert "{{" not in c["prompt"] and "{{" not in c["rules"], (c["step"], c["prompt"][:200])


def develop_with(build_command, text="int button(void) { return 2; }\n"):
    def edit(wd):
        code_edit(wd, text)
        return {**DEV_RESULT, "self_build": {"ran": False, "passed": False, "note": "未配置编译命令"},
                "build_command": build_command}
    return edit


# ------------------------------------------------------------------ no SRS / SAD, no build command
def test_no_documents_and_no_build_command_still_reach_done(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["docs"] = {"swdd_dir": "docs/swdd"}
    cfg["projects"]["demo"]["build"] = {}
    runner.results["develop"] = develop_with("")
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, deviation=["与方案原文不同：计数器放在 button 内"])
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "done", req["block_reason"]
    steps = [c["step"] for c in runner.calls]
    assert "doc_update" not in steps                                     # nothing to update, no agent call
    assert req["outputs"]["doc_update"]["skipped"] and req["outputs"]["build_check"]["skipped"]
    design = runner.calls[0]["prompt"]
    assert "本工程没有软件需求规范（SRS）、软件架构设计（SAD）" in design and "开发步骤会从工程文件识别" in design
    dev = next(c for c in runner.calls if c["step"] == "develop")
    assert "本工程没有 SRS / SAD" in dev["prompt"] and "build_command" in dev["prompt"]
    assert not any(t.startswith(("Bash", "PowerShell")) for t in dev["policy"].allowed_tools)   # nothing to run
    assert "不要运行任何命令" in dev["rules"]
    uv = next(c for c in runner.calls if c["step"] == "unit_verify")
    assert "本工程没有 SAD" in uv["prompt"] and "编译门禁已跳过" in uv["prompt"]
    out = req["outputs"]["unit_verify"]
    assert out["design_deviation"] == "" and any("无 SAD" in n for n in out["notes"])
    no_placeholders(runner)


def test_build_command_recognised_by_develop_is_used_by_the_gate(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"] = {"timeout_s": 30}
    runner.results["doc_update"] = lambda wd: __import__("tests.test_steps", fromlist=["doc_edit"]).doc_edit(wd)
    runner.results["develop"] = develop_with("exit 3")                     # wrong command first
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    for _ in range(3):                                                    # doc_update, develop, build_check
        wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["build_fail"] == 1
    assert "exit 3" in req["outputs"]["develop"]["warnings"][-1]
    runner.results["develop"] = develop_with(BUILD)                       # corrected after the feedback
    wf.tick()
    feedback = runner.calls[-1]["prompt"]
    assert "上一轮开发从工程文件识别" in feedback and "`exit 3`" in feedback
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "unit_verify", req["block_reason"]
    assert "开发步骤从工程文件识别" in req["history"][-1]["note"]
    no_placeholders(runner)


def test_missing_build_tool_blocks_instead_of_reworking_the_code(env, repo):
    """A tool that is not installed is an environment problem: three develop rounds cannot fix it."""
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"] = {"timeout_s": 30}
    runner.results["doc_update"] = lambda wd: __import__("tests.test_steps", fromlist=["doc_edit"]).doc_edit(wd)
    runner.results["develop"] = develop_with("no_such_build_tool_xyz app.ewp -build Debug")
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    for _ in range(3):
        wf.tick()
    req = store.load(rid)
    assert req["status"] == "blocked" and "编译工具不存在" in req["block_reason"]
    assert req["counters"]["build_fail"] == 0


def test_build_whose_tool_is_missing_is_offered_but_not_prefilled(tmp_path, home, monkeypatch):
    from tests.test_project_info import new_repo
    monkeypatch.setattr(projects, "_find_exe", lambda name, patterns: "")
    r = new_repo(tmp_path / "fw", {"ewarm/a.ewp": "<configuration><name>Debug</name></configuration>", "src/x/x.c": ""})
    info = projects.inspect_repo(r, home)
    assert info["builds"][0]["note"] and info["build"]["command"] == ""


def test_configured_build_command_wins_over_what_develop_reports(env, repo):
    h, cfg, store, wf, runner, rid = env
    runner.results["doc_update"] = lambda wd: __import__("tests.test_steps", fromlist=["doc_edit"]).doc_edit(wd)
    runner.results["develop"] = develop_with("rm -rf /")
    to_approval(wf)
    wf.approve(rid, "B", "同意")
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["outputs"]["develop"]["build_command"] == "echo ok"
    dev = next(c for c in runner.calls if c["step"] == "develop")
    assert "Bash(echo ok)" in dev["policy"].allowed_tools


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
    assert projects.effective_build({"build": {"command": "make", "clean_command": "make clean"}},
                                    {"outputs": {"develop": {"build_command": "x"}}}) == ("make", "make clean", "config")
    assert projects.effective_build({"build": {}}, {"outputs": {"develop": {"build_command": "IarBuild a.ewp"}}}) == \
        ("IarBuild a.ewp", "", "develop")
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
