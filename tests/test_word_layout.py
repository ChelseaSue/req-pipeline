"""SRS / SAD Word files in the skills' own layout when no company template is chosen (user decision 2026-12-19;
with one, see test_template_shell.py).

The layout of AU-QR-R&D-027 / 032 (page, margins, fonts, heading sizes) lives in docx_builder.py, shared by
srs-generator and sad-generator; the document gets a generic cover (no company name or logo), the document revision
history, a table of contents and page numbers."""
import subprocess
import sys
from pathlib import Path

import docx
import pytest
from docx.oxml.ns import qn

from orchestrator.config import CODE_ROOT

SKILLS = CODE_ROOT / "skills"
MD = """# 诊断服务 软件需求规范

## 1 引言 Introduction

### 1.1 目标 Purpose

本文档描述诊断服务的软件需求。

| 需求ID | 标题 |
|---|---|
| X_SRS_DIAG_001 | **读故障码** |

- 第一条
- 第二条

![系统框图](img/a.png)

![diagram_01](img/a.png)
"""


def test_the_two_skills_share_one_builder():
    texts = {s: (SKILLS / s / "scripts" / "docx_builder.py").read_bytes() for s in ("srs-generator", "sad-generator")}
    assert len(set(texts.values())) == 1, "docx_builder.py differs between the skills: copy one over the other"


@pytest.mark.parametrize("skill,kind,size,left", [("srs-generator", "srs", 14, 2.5), ("sad-generator", "sad", 16, 1.5)])
def test_word_output_has_cover_revision_history_contents_and_the_forms_layout(tmp_path, skill, kind, size, left):
    md = tmp_path / "doc.md"
    md.write_text(MD, encoding="utf-8")
    img = tmp_path / "img" / "a.png"
    img.parent.mkdir()
    from PIL import Image
    Image.new("RGB", (40, 20), "white").save(img)
    out = tmp_path / "doc.docx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / skill / "scripts" / f"build_{kind}_docx.py"), str(md), "--out", str(out),
                        "--version", "V0.2", "--date", "2026-12-19", "--author", "张工"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    d = docx.Document(out)
    texts = [p.text for p in d.paragraphs]
    name = {"srs": "软件需求规格说明书", "sad": "软件架构设计规格说明书"}[kind]
    assert name in texts and "诊断服务 软件需求规范" in texts            # the cover: document type and the title
    cover = {row.cells[0].text: row.cells[1].text for row in d.tables[0].rows}
    assert cover["文档版本 Version"] == "V0.2" and cover["日期 Date"] == "2026-12-19" and cover["编制 Prepared by"] == "张工"
    assert "V0.2" in [c.text for c in d.tables[1].rows[1].cells]         # the revision history's first row
    xml = d.element.xml
    footer = d.sections[0].footer._element.xml
    assert 'TOC \\o "1-3"' in xml and " PAGE " in footer and " NUMPAGES " in footer
    assert d.settings.element.find(qn("w:updateFields")) is not None    # Word fills in the contents when opened
    heads = [(p.style.name, p.text) for p in d.paragraphs if p.style.name.startswith("Heading")]
    assert heads == [("Heading 2", "1 引言 Introduction"), ("Heading 3", "1.1 目标 Purpose")]   # the title went to the cover
    assert d.styles["Heading 1"].font.size.pt == size and round(d.sections[0].left_margin.cm, 2) == left
    assert d.tables[2].rows[1].cells[1].text == "读故障码"                # body table, inline markers stripped
    captions = [p.text for p in d.paragraphs if p.style.name == "Caption"]
    assert captions == ["系统框图"]                                      # a generated name (diagram_01) is not a caption
    assert len(d.inline_shapes) == 2
    assert not any(w in xml for w in ("Ownership", "所有权", "有限公司"))   # no company identity in the output


@pytest.mark.parametrize("skill", ["srs-generator", "sad-generator"])
def test_a_picture_with_a_caption_line_gets_one_caption(tmp_path, skill):
    import base64
    import subprocess
    import sys
    import docx
    from orchestrator.config import CODE_ROOT
    (tmp_path / "a.png").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="))
    md = tmp_path / "a.md"
    md.write_text("# 文档\n\n# 1 引言\n\n![甲说明](a.png)\n\nFigure: 甲图 / Picture A\n\n![乙说明](a.png)\n\n正文。\n\n"
                  "![丙说明](a.png)\n\nTable: 丙表 / Table C\n\n![丁说明](a.png)\n", encoding="utf-8")
    script = next((CODE_ROOT / "skills" / skill / "scripts").glob("build_s*_docx.py"))
    subprocess.run([sys.executable, str(script), str(md), "--out", str(tmp_path / "a.docx")], check=True, capture_output=True)
    doc = docx.Document(str(tmp_path / "a.docx"))
    said = [p.text for p in doc.paragraphs if p.style.name == "Caption"]
    assert "甲说明" not in said and any("甲图" in x for x in said)
    assert [x for x in said if "说明" in x] == ["乙说明", "丙说明", "丁说明"]      # no `Figure:` line under them: still their caption
    assert len(doc.inline_shapes) == 4


def builder():
    sys.path.insert(0, str(SKILLS / "sad-generator" / "scripts"))
    try:
        import docx_builder
        return docx_builder
    finally:
        sys.path.pop(0)


def test_tables_stay_within_the_page_and_keep_escaped_characters():
    b = builder()
    doc = docx.Document()
    ident = "MODULE_enuGetVeryLongInterfaceNameOfTheComponent"
    b.render_markdown(doc, f"""| 接口ID | 接口名 | 原型 | 说明 | 使用者 | 类型 | 状态 |
|---|---|---|---|---|---|---|
| X-SWAD-P-APP-00002 | {ident} | void {ident}(void) | 启动时基并开始调度，由主循环反复调用 | 启动编排 | 函数 | 未改变 |
| X | A \\| B | \\* 号 | 甲<br>乙 | | | |

\\* 数值越大优先级越低
""", "", "")
    t = doc.tables[0]
    widths = [int(g.get(qn("w:w"))) for g in t._tbl.tblGrid]
    assert sum(widths) == int(b.usable_width(doc) / 635)
    assert widths[3] >= 700                                              # the Chinese column is not one character wide
    assert [c.text for c in t.rows[2].cells][:4] == ["X", "A | B", "* 号", "甲\n乙"]
    assert t.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    fmt = t.rows[1].cells[3].paragraphs[0].paragraph_format
    assert fmt.first_line_indent == 0 and fmt.alignment == 0
    assert "* 数值越大优先级越低" in [p.text for p in doc.paragraphs]


def test_a_template_table_wider_than_the_page_is_scaled():
    b = builder()
    doc = docx.Document()
    t = doc.add_table(rows=1, cols=2)
    b.set_widths(t, [9000, 6000])
    b.keep_on_page(doc, t)
    widths = [int(g.get(qn("w:w"))) for g in t._tbl.tblGrid]
    assert sum(widths) <= int(b.usable_width(doc) / 635) and widths[0] > widths[1]
