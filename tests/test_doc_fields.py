"""Header and cover fields of a company form filled for the document made from it (user decisions 2026-12-20):
版本 given with the task, 编制日期 the day of generation, 文件编号 and the 发布 / 实施 dates left blank, the word
模板 / 模版 / Template removed from the cover title."""
from __future__ import annotations

import datetime as dt
import sys

import docx

from orchestrator import projects, verify as vz
from orchestrator.config import CODE_ROOT, Home

sys.path.insert(0, str(CODE_ROOT / "skills" / "srs-generator" / "scripts"))
import doc_fields  # noqa: E402


def runs(paragraph, *parts: str) -> None:
    """Word splits text over runs at arbitrary places: build the paragraph the same way."""
    for part in parts:
        paragraph.add_run(part)


def test_header_fields_are_this_documents_even_when_split_over_runs(tmp_path):
    d = docx.Document()
    h = d.sections[0].header
    runs(h.paragraphs[0], "文件编号Document NO：  【AU-QR", "-R&D-027】")
    runs(h.add_paragraph(), "版本/修订Version/Revision： 【", "3/", "1】")
    runs(h.add_paragraph(), "编制日期Compilation date：  【20", "2", "6-10】")
    runs(h.add_paragraph(), "日期Date：【2026/2】")
    runs(h.add_paragraph(), "版本Version：【V3.1】")
    runs(h.add_paragraph(), "文件页数Page count:：  【 22 】")
    assert doc_fields.fill_headers(d, "V0.2", dt.date(2026, 12, 20)) == 5
    text = [p.text for p in d.sections[0].header.paragraphs]
    assert text == ["文件编号Document NO：  【】", "版本/修订Version/Revision： 【0/2】", "编制日期Compilation date：  【2026-12-20】",
                    "日期Date：【2026/12/20】", "版本Version：【V0.2】", "文件页数Page count:：  【 22 】"]
    assert h.paragraphs[2].runs[0].text == "编制日期Compilation date：  【2026-12-20"     # the runs are kept


def test_the_number_can_be_kept_as_the_form_has_it():
    """The SRS keeps the form's 文件编号 (user request 2026-12-25); 版本 and 编制日期 are still this document's."""
    d = docx.Document()
    h = d.sections[0].header
    runs(h.paragraphs[0], "文件编号Document NO：  【FORM", "-0001】")
    runs(h.add_paragraph(), "版本Version：【V3.1】")
    assert doc_fields.fill_headers(d, "V0.2", dt.date(2026, 12, 25), keep_number=True) == 2
    assert [p.text for p in h.paragraphs] == ["文件编号Document NO：  【FORM-0001】", "版本Version：【V0.2】"]


def test_cover_title_loses_the_template_word_and_the_dates_are_left_blank():
    d = docx.Document()
    runs(d.add_paragraph(), "软件集成和集成测试策略模版", "Software integration and integration testing strategies template")
    runs(d.add_paragraph(), "软件需求规范模板")
    runs(d.add_paragraph(), "2026/10/", "28发布        2026/10/28实施")
    runs(d.add_paragraph(), "  2026/10/28 Release       2026/10/28 Implement")
    runs(d.add_paragraph(), "Released on April 10, 2026    Implemented on April 10, 2026")
    runs(d.add_paragraph(), "所 有 权 声 明 Ownership Claim")
    runs(d.add_paragraph(), "模板修订状态Template revision status")         # after the cover: left alone
    doc_fields.clean_cover(doc_fields.cover_elements(d))
    assert [p.text for p in d.paragraphs] == [
        "软件集成和集成测试策略Software integration and integration testing strategies", "软件需求规范",
        "XXXX-XX-XX发布        XXXX-XX-XX实施", "  XXXX-XX-XX Release       XXXX-XX-XX Implement",
        "Released on XXXX-XX-XX    Implemented on XXXX-XX-XX", "所 有 权 声 明 Ownership Claim",
        "模板修订状态Template revision status"]


def test_the_document_version_is_typed_with_the_task_and_reaches_the_documents(tmp_path):
    from orchestrator import design as dz
    assert projects.doc_version("0.1") == projects.doc_version("v0.1") == "V0.1"
    assert projects.doc_version("V1.03") == "V1.3" and projects.doc_version("草稿") == ""
    t = dz.DesignStore(Home(tmp_path / "home")).create(
        kind="srs", title="demo", project="", root=str(tmp_path), word=True, inputs={}, version="0.2")
    assert t["version"] == "V0.2"
    it = {"id": "IT-001", "kind": "it", "title": "d", "root": str(tmp_path), "out_dir": "", "inputs": {},
          "settings": {"doc_version": "0.3"}}
    assert vz.swit_project(it)["project"]["doc_version"] == "V0.3"
    assert "--version" in (CODE_ROOT / "orchestrator" / "design.py").read_text(encoding="utf-8")
