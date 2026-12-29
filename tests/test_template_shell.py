"""Word output on a company template ("对齐定版模板 + 套壳", user decision 2026-12-19).

A chosen template is the shell: its cover, revision pages, contents and styles stay, its example body goes, the generated
body comes in with its heading styles. The SRS and the SAD adapt to the template's structure (tests/test_srs_template_spec.py,
tests/test_sad_template_spec.py); the SWDD keeps its own, aligned with 软件详细设计规格说明书 V1.4: a template without its
chapters is refused with exit code 3, what differs otherwise is named. The templates here are synthetic (the real ones are company documents and never go into the repository)."""
import subprocess
import sys
from pathlib import Path

import docx
import pytest
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from orchestrator.config import CODE_ROOT

SKILLS = CODE_ROOT / "skills"
SHELL_SKILLS = ("srs-generator", "sad-generator", "swdd-generator")
CHAPTERS = {
    "srs": ("引言", "产品总览", "软件总体描述", "功能需求", "非功能需求", "非易失性存储器", "行业要求"),
    "sad": ("引言", "术语和缩写", "系统描述", "设计约束", "实时分析", "备选方案", "架构设计", "软件组件", "时序管理"),
    "swdd": ("概述", "组件设计", "附录"),
}
TITLE = {"srs": "软件需求规格说明书模板", "sad": "软件架构设计规格说明书模板", "swdd": "软件详细设计规格说明书模板"}


def _outline(style, level):
    ppr = style.element.get_or_add_pPr()
    el = OxmlElement("w:outlineLvl")
    el.set(qn("w:val"), str(level))
    ppr.append(el)


def form(path: Path, kind: str, custom: bool = False) -> Path:
    """A minimal form of `kind`: cover title with 模板, a document revision table with an example row, an
    instructions page (说明页), the chapters with example text. `custom`: own heading styles (like 037's), not bold
    in the style but in the text."""
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "文件编号Document NO：【FORM-0001】"
    d.add_paragraph(TITLE[kind])
    d.add_paragraph("文档修订历史")
    t = d.add_table(rows=3, cols=4)
    for c, h in zip(t.rows[0].cells, ("版本", "修改内容", "作者", "日期")):
        c.text = h
    for c, v in zip(t.rows[1].cells, ("V9.9", "示例修改", "示例作者", "2001-01-01")):
        c.text = v
    if custom:
        h1 = d.styles.add_style("HR标题1", WD_STYLE_TYPE.PARAGRAPH)
        h2 = d.styles.add_style("HR标题2", WD_STYLE_TYPE.PARAGRAPH)
        _outline(h1, 0)
        _outline(h2, 1)
        h1.font.size, h2.font.size = Pt(14), Pt(12)
        styles = ("HR标题1", "HR标题2")
    else:
        styles = ("Heading 1", "Heading 2")
    d.add_paragraph("说明页", style=styles[0])
    d.add_paragraph("本页说明如何使用模板。")
    for ch in CHAPTERS[kind]:
        run = d.add_paragraph(style=styles[0]).add_run(ch)
        run.bold = True if custom else None
        sub = d.add_paragraph(style=styles[1]).add_run(f"{ch}示例小节")
        sub.bold = True if custom else None
        d.add_paragraph(f"示例正文：{ch}")
    d.save(path)
    return path


def run(script: Path, *args):
    return subprocess.run([sys.executable, "-X", "utf8", str(script), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8")


def test_the_three_skills_share_one_shell():
    texts = {s: (SKILLS / s / "scripts" / "template_shell.py").read_bytes() for s in SHELL_SKILLS}
    assert len(set(texts.values())) == 1, "template_shell.py differs between the skills: copy one over the others"


def test_the_check_accepts_the_aligned_form_and_refuses_another(tmp_path):
    shell = SKILLS / "srs-generator" / "scripts" / "template_shell.py"
    for kind in CHAPTERS:
        r = run(shell, "--check", kind, form(tmp_path / f"{kind}.docx", kind))
        assert r.returncode == 0 and '"ok": true' in r.stdout, r.stdout + r.stderr
    r = run(shell, "--check", "swdd", tmp_path / "srs.docx")
    assert r.returncode == 3 and "软件详细设计规格说明书 V1.4" in r.stdout and "概述" in r.stdout


@pytest.mark.parametrize("skill,kind", [("srs-generator", "srs"), ("sad-generator", "sad")])
def test_srs_and_sad_on_the_template_keep_its_front_matter_and_replace_its_body(tmp_path, skill, kind):
    md = tmp_path / "doc.md"
    md.write_text("# 诊断服务 软件需求规范\n\n# 1 引言 Introduction\n\n## 1.1 目标 Purpose\n\n本文档的正文。\n\n---\n\n"
                  "| 需求ID | 标题 |\n|---|---|\n| X_001 | 读故障码 |\n", encoding="utf-8")
    out = tmp_path / "doc.docx"
    r = run(SKILLS / skill / "scripts" / f"build_{kind}_docx.py", md, "--out", out, "--template",
            form(tmp_path / "tpl.docx", kind), "--date", "2026-12-20")
    assert r.returncode == 0, r.stderr
    d = docx.Document(out)
    texts = [p.text for p in d.paragraphs]
    assert TITLE[kind].removesuffix("模板") in texts and "诊断服务 软件需求规范" in texts   # cover: no 模板, the project
    assert not any("示例正文" in t for t in texts if "TBD" not in t) and "说明页" not in texts   # example body and instructions gone
    assert [c.text for c in d.tables[0].rows[1].cells] == ["V0.1", "初稿 Initial draft", "", "2026-12-20"]
    heads = [(p.style.name, p.text) for p in d.paragraphs if p.style.name.startswith("Heading")]
    if kind == "sad":
        # the template's chapters and titles; a section below one it does not divide stays
        assert [t for s, t in heads if s == "Heading 1"] == [f"{n} {t}" for n, t in enumerate(CHAPTERS["sad"], 1)]
        assert ("Heading 2", "1.1 目标 Purpose") in heads
    else:
        assert [t.split(" ", 1)[1] for s, t in heads if s == "Heading 1"] == list(CHAPTERS["srs"])
    first = next(p for p in d.paragraphs if p.text.startswith("1 引言"))
    assert first._p.pPr.find(qn("w:numPr")).find(qn("w:numId")).get(qn("w:val")) == "0"   # no second number
    if kind == "sad":
        assert "---" not in texts and d.tables[1].rows[1].cells[1].text == "读故障码"
    assert d.settings.element.find(qn("w:updateFields")) is not None
    # the SRS keeps the form's 文件编号, the other documents leave it to whoever releases them (user, 2026-12-25)
    number = d.sections[0].header.paragraphs[0].text
    assert number == ("文件编号Document NO：【FORM-0001】" if kind == "srs" else "文件编号Document NO：【】")


def test_a_template_the_srs_cannot_adapt_to_is_refused_with_exit_code_3(tmp_path):
    md = tmp_path / "doc.md"
    md.write_text("# T\n\n# 1 引言\n", encoding="utf-8")
    r = run(SKILLS / "srs-generator" / "scripts" / "build_srs_docx.py", md, "--out", tmp_path / "x.docx",
            "--template", form(tmp_path / "sad.docx", "sad"))
    assert r.returncode == 3 and "功能需求" in r.stderr and not (tmp_path / "x.docx").exists()


def test_swdd_on_the_template_keeps_its_structure_and_takes_the_forms_own_heading_styles(tmp_path):
    mod = tmp_path / "swdd" / "SWC_X"
    (mod / "img").mkdir(parents=True)
    (mod / "SWC_X_Software_Detailed_Design.md").write_text(
        "# SWC_X 软件详细设计\n\n## 1 概述\n\n### 1.1 目的\n\n正文。\n\n#### 1.1.1 更深一层\n\n更深的正文。\n",
        encoding="utf-8")
    r = run(SKILLS / "swdd-generator" / "scripts" / "md_to_docx.py", "--swdd-root", tmp_path / "swdd",
            "--template", form(tmp_path / "037.docx", "swdd", custom=True), "SWC_X")
    assert r.returncode == 0, r.stdout + r.stderr
    d = docx.Document(mod / "SWC_X_Software_Detailed_Design.docx")
    texts = [p.text for p in d.paragraphs]
    assert "软件详细设计规格说明书" in texts and "SWC_X 软件详细设计" in texts
    styles = {p.text.strip(): p.style.name for p in d.paragraphs if p.style.name.startswith("HR")}
    assert any(t.endswith("概述") for t in styles) and set(styles.values()) == {"HR标题1", "HR标题2"}
    deeper = next(p for p in d.paragraphs if p.text.strip().endswith("更深一层"))
    assert deeper.style.name == "HR标题2"                   # not the built-in Heading 3, bigger than the chapters
    chapter = next(p for p in d.paragraphs if p.style.name == "HR标题1")
    assert all(r.bold for r in chapter.runs if r.text.strip())   # the form's direct bold, not in its style
    assert not any("示例" in t for t in texts)
    notes = [x for x in r.stdout.splitlines() if x.startswith("  - ")]
    assert any("比 V1.4 多出小节「概述示例小节」" in x for x in notes) and any("没有小节「目的」" in x for x in notes)
    r = run(SKILLS / "swdd-generator" / "scripts" / "md_to_docx.py", "--swdd-root", tmp_path / "swdd",
            "--template", form(tmp_path / "srs.docx", "srs"), "SWC_X")
    assert r.returncode == 3 and "软件详细设计规格说明书 V1.4" in r.stderr
