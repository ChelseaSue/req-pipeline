"""srs-generator follows the template it is given (user request 2026-12-28): the structure is read from the template,
the draft and the Word file adapt to it, and only what cannot be adapted to is reported; without a template the
skill's default structure is used. The templates here are synthetic."""
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from orchestrator.config import CODE_ROOT
from orchestrator.design import INPUTS

SCRIPTS = CODE_ROOT / "skills" / "srs-generator" / "scripts"
FIELDS = ("需求ID", "标题", "描述", "类型", "需求成熟度", "变体", "分配", "测试", "ASIL", "功能", "验证标准", "覆盖需求", "发布计划")


def run(name, *args):
    return subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / name), *map(str, args)], capture_output=True,
                          text=True, encoding="utf-8")


def template(path: Path, refs="参考文献References", extra="", id_label="需求ID Req ID:", drop=(), features="功能需求Functional Requirements",
             heads=True) -> Path:
    d = docx.Document()

    def h(text, level):
        d.add_paragraph(text, style=f"Heading {level}" if heads else None)

    d.add_paragraph("软件需求规格说明书模板")
    h("引言Introduction", 1)
    h("目标Purpose", 2)
    d.add_paragraph("写明本文档的目标")
    h(refs, 2)
    t = d.add_table(rows=2, cols=3)
    for c, x in zip(t.rows[0].cells, ("缩略词Acronym", "文档名称Document title", "版本Version")):
        c.text = x
    shade = OxmlElement("w:shd")
    shade.set(qn("w:fill"), "CCCCCC")
    t.rows[1].cells[0]._tc.get_or_add_tcPr().append(shade)
    t.rows[1].cells[0].text = "示例"
    if extra:
        h(extra, 2)
        d.add_paragraph("描述网络安全目标")
    h(features, 1)
    h("功能示例Feature Sample", 2)
    h("功能关联Feature Context", 3)
    h("功能输入输出描述Feature Inputs and Outputs description", 3)
    h("功能需求Feature Requirements", 3)
    rows = [[id_label, ""], ["标题Title:", ""], ["描述Description:", ""], ["类型Type", "", "需求成熟度Req Maturity", ""],
            ["变体Variant", "", "分配Assignation", ""], ["测试Test by", "", "ASIL", ""], ["功能Feature", ""],
            ["验证标准Verification Criteria", ""], ["覆盖需求Covered Req:", ""], ["发布计划Release Plan", ""]]
    rows = [r for r in rows if not any(r[0].startswith(x) for x in drop)]
    t = d.add_table(rows=len(rows), cols=4)
    for tr, r in zip(t.rows, rows):
        if len(r) == 2:
            tr.cells[1].merge(tr.cells[3])
        for k in range(0, len(r), 2):
            tr.cells[k].text = r[k]
    h("非功能需求Non Functional Requirements", 1)
    h("文件命名规则File Name Rule", 2)
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].merge(t.rows[0].cells[1]).text = "FILES DESCRIPTION"
    t.rows[1].cells[0].text, t.rows[1].cells[1].text = "XXX.c", "sample"
    d.save(path)
    return path


def req(n):
    vals = dict.fromkeys(FIELDS, "NA") | {"需求ID": f"P-SWRD-X-M-0000{n}", "标题": f"需求{n}", "描述": f"模块应做{n}", "覆盖需求": "SYS-0001"}
    rows = [f"| {k} | {v} |" for k, v in vals.items()]
    return "\n".join([rows[0], "|---|---|", *rows[1:]])


def draft(path: Path, extra_chapter="") -> Path:
    path.write_text(f"""# 项目 软件需求规格说明书

# 1 引言Introduction

## 1.1 目标Purpose

目标正文。

## 1.2 参考文献References

| 缩略词Acronym | 文档名称Document title | 版本Version |
|---|---|---|
| SYS | 系统需求 | V1 |

# 2 功能需求Functional Requirements

## 2.1 功能甲Feature A

### 2.1.1 功能关联Feature Context

见图。

### 2.1.2 功能输入输出描述Feature Inputs and Outputs description

见表。

### 2.1.3 功能需求Feature Requirements

{req(1)}

{req(2)}

# 3 非功能需求Non Functional Requirements

## 3.1 文件命名规则File Name Rule

| FILES DESCRIPTION |  |
|---|---|
| A_prg.c | 主模块 |
{extra_chapter}""", encoding="utf-8")
    return path


def word_text(path):
    d = docx.Document(path)
    return d, "\n".join([p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells])


def test_a_draft_in_the_templates_structure_has_no_differences_and_its_tables_are_the_templates(tmp_path):
    tpl, md, out = template(tmp_path / "t.docx"), draft(tmp_path / "a.md"), tmp_path / "a.docx"
    r = run("check_srs_structure.py", md, "--template", tpl)
    assert r.returncode == 0 and "需求表 2 张" in r.stdout, r.stdout + r.stderr
    assert run("build_srs_docx.py", md, "--out", out, "--template", tpl).returncode == 0
    d, _ = word_text(out)
    reqs = [t for t in d.tables if t.rows[0].cells[0].text.startswith("需求ID")]
    assert len(reqs) == 2 and len(reqs[0].rows) == 10 and reqs[0].rows[3].cells[2].text == "需求成熟度Req Maturity"
    refs = next(t for t in d.tables if t.rows[0].cells[0].text.startswith("缩略词"))
    assert [c.text for c in refs.rows[1].cells] == ["SYS", "系统需求", "V1"] and len(refs.rows) == 2
    assert not refs.rows[1]._tr.xpath(".//w:shd")            # the sample row's shading is not ours
    files = next(t for t in d.tables if t.rows[0].cells[0].text == "FILES DESCRIPTION")
    assert [c.text for c in files.rows[1].cells] == ["A_prg.c", "主模块"]    # a column under a merged heading


def test_the_check_names_every_kind_of_difference(tmp_path):
    md = draft(tmp_path / "a.md", "\n## 3.2 法规要求Regulation\n\n正文\n")
    s = md.read_text(encoding="utf-8")
    s = s.replace("## 1.1 目标Purpose", "## 1.1 目标").replace("| 版本Version |\n|---|---|---|\n| SYS | 系统需求 | V1 |",
                                                         "| 版本Version | 备注 |\n|---|---|---|---|\n| SYS | 系统需求 | V1 | |")
    s = s.replace("| 发布计划 | NA |", "| 发布计划 | NA |\n| 变更ID | NA |", 1) + "\n```mermaid\ngraph LR\n```\n"
    md.write_text(s, encoding="utf-8")
    r = run("check_srs_structure.py", md, "--template", template(tmp_path / "t.docx"))
    assert r.returncode == 1
    for x in ("法规要求", "目标Purpose", "表头与模板不同", "变更ID", "mermaid"):
        assert x in r.stdout, x + "\n" + r.stdout


def test_the_check_names_safety_ids_in_the_covered_field_and_remarks_about_the_code(tmp_path):
    md, tpl = draft(tmp_path / "a.md"), template(tmp_path / "t.docx")
    clean = md.read_text(encoding="utf-8")
    md.write_text(clean.replace("| 覆盖需求 | SYS-0001 |", "| 覆盖需求 | SYS-0001, TSR-013 |", 1)
                  .replace("模块应做2", "模块应做2（代码未实现，待决策）"), encoding="utf-8")
    r = run("check_srs_structure.py", md, "--template", tpl)
    assert r.returncode == 1 and "差异 2 处" in r.stdout, r.stdout
    cover, state = (next(x for x in r.stdout.splitlines() if k in x) for k in ("覆盖需求", "实现状态"))
    assert "M-00001" in cover and "M-00002" not in cover and "M-00002" in state and "M-00001" not in state
    # naming the document to explain a missing source is allowed
    md.write_text(clean.replace("| 覆盖需求 | SYS-0001 |", "| 覆盖需求 | NA（源自 TSR-013） |", 1), encoding="utf-8")
    assert run("check_srs_structure.py", md, "--template", tpl).returncode == 0


def test_the_check_hints_at_what_the_input_output_tables_lack(tmp_path):
    md, tpl = draft(tmp_path / "a.md"), template(tmp_path / "t.docx")
    head = "| 名称Name | 类型Type | 范围Range | 单位Unit | 描述Description | 来源Source | 目标Destination |\n|---|---|---|---|---|---|---|\n"
    volt = "| 供电电压 | 内部接口 | [0 - 40] | V | 换算值 | 功能甲 | 功能乙 |\n"
    fault = "| Fault_Sts | CAN_signal | [0 - 1] | / | 故障 | 功能乙 | CAN 0x1 |\n"
    s = md.read_text(encoding="utf-8").replace("模块应做1", "模块应置 Fault_Sts=1")
    a = s[s.index("## 2.1 "):s.index("# 3 ")]
    b = a.replace("2.1", "2.2").replace("功能甲Feature A", "功能乙Feature B").replace("M-0000", "N-0000").replace("模块应置 Fault_Sts=1", "无")

    def write(first, second):
        md.write_text(s.replace(a, a.replace("见表。", head + first) + b.replace("见表。", head + second)), encoding="utf-8")
        r = run("check_srs_structure.py", md, "--template", tpl)
        assert r.returncode == 0, r.stdout           # hints to confirm, not differences
        return [x for x in r.stdout.splitlines() if "待处理" in x]

    hints = write(volt, fault)
    assert len(hints) == 2 and "供电电压" in hints[0] and "Fault_Sts" in hints[1] and "甲" in hints[1], hints
    assert write(volt + fault.replace("功能乙", "功能甲"), volt + fault) == []


@pytest.mark.parametrize("visio", [False, True])
def test_the_interface_figure_is_compared_with_the_input_output_tables(tmp_path, visio):
    sys.path.insert(0, str(SCRIPTS))
    try:
        from check_srs_structure import figure_hints
    finally:
        sys.path.remove(str(SCRIPTS))
    feats = {"甲": {"rows": [["PIN_A", "ADC", "", "", "", "HW", "甲"], ["感应通道", "TOUCH", "", "", "", "HW", "甲"]]},
             "乙": {"rows": [["Sig_X", "CAN_signal", "", "", "", "乙", "CAN 0x12A"]]}}
    links = {("甲", "乙", "电压"): {"甲", "乙"}}

    def hints(pin, msg, arrow):
        if visio:
            (tmp_path / "p").mkdir(exist_ok=True)
            with zipfile.ZipFile(tmp_path / "p" / "f.vsdx", "w") as z:
                z.writestr("visio/pages/page1.xml", "<P>" + "".join(f"<Text><cp IX='0'/>{x}</Text>" for x in ("甲", "乙", pin, "感应\n通道", msg)) + "</P>")
            lines = ["![](p/f.png)"]
        else:
            lines = ["```plantuml", 'rectangle "甲" as A', 'rectangle "乙" as B', f"HW --> A : {pin}，感应通道", f"A {arrow} B : 电压",
                     f"B --> BUS : {msg}", "```"]
        return "\n".join(figure_hints([{"key": "feature_if", "lines": lines}], feats, links, tmp_path))

    if visio:
        (tmp_path / "p").mkdir()
        (tmp_path / "p" / "f.vsdx").write_bytes(b"broken")
        broken = figure_hints([{"key": "feature_if", "lines": ["![](p/f.png)"]}], feats, links, tmp_path)
        assert len(broken) == 1 and "没有可读的图源" in broken[0]
    good = hints("PIN_A", "0x12A", "-->")
    assert (good == "") if not visio else ("连线没有读出来" in good and "没有的" not in good), good
    bad = hints("PIN_B", "0x12B", "<--")
    for x in ("没有的引脚 / 通道：PIN_A", "没有的报文：0X12A", "0x12B、PIN_B") + (() if visio else ("甲 → 乙", "乙 → 甲")):
        assert x in bad, bad


def test_what_a_visio_figure_connects_is_read_from_its_coordinates(tmp_path):
    """The lines and directions of a Visio figure had to be compared by hand (user request 2026-12-28: they need not).
    A bus branches to two features, an elbow line, a line that ends at a box inside a feature's frame."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        import visio_figure as v
    finally:
        sys.path.remove(str(SCRIPTS))
    cell = lambda **k: "".join(f"<Cell N='{n}' V='{x}'/>" for n, x in k.items())  # noqa: E731

    def box(text, x, y, w=2, h=1):
        return f"<Shape>{cell(PinX=x + w / 2, PinY=y + h / 2, Width=w, Height=h, LocPinX=w / 2, LocPinY=h / 2)}<Text><cp IX='0'/>{text}</Text></Shape>"

    def line(*pts, begin=0, end=4, colour="#1"):
        (x0, y0), (x1, y1) = pts[0], pts[-1]
        rows = "".join(f"<Row>{cell(X=x - x0, Y=y - y0)}</Row>" for x, y in pts)
        return (f"<Shape>{cell(PinX=x0, PinY=y0, LocPinX=0, LocPinY=0, BeginX=x0, BeginY=y0, EndX=x1, EndY=y1, BeginArrow=begin, EndArrow=end, LineColor=colour)}"
                f"<Section N='Geometry'>{rows}</Section></Shape>")
    shapes = [box("甲", 0, 0), box("乙", 6, 0), box("丙", 6, 3), box("功能丁", 0, 6, 4, 2), box("驱动", 0.5, 6.5, 1, 1),
              line((2, 0.5), (6, 0.5)), line((4, 0.5), (4, 3.5), (6, 3.5)),          # 甲 to 乙, a branch of it to 丙
              line((7, 4), (7, 7), (1.5, 7)),                                         # 丙 to the driver inside 丁
              line((1, 1), (1, 6), begin=4),                                          # 甲 and 丁, both ways
              line((3, 0.2), (3, 5), colour="#2")]                                    # crosses the first, another colour
    with zipfile.ZipFile(tmp_path / "f.vsdx", "w") as z:
        z.writestr("visio/pages/page1.xml", f"<PageContents xmlns='urn:x'><Shapes>{''.join(shapes)}</Shapes></PageContents>")
    text, boxes, lines = v.read(tmp_path / "f.vsdx")
    pairs, frames = v.connections(boxes, lines, ["甲", "乙", "丙", "丁"])
    assert pairs == {("甲", "乙"), ("甲", "丙"), ("丙", "丁"), ("甲", "丁"), ("丁", "甲")} and frames == {"丁"}
    assert v.connections(boxes, lines, ["甲", "戊"]) is None and "驱动" in text


def test_another_template_is_adapted_to_without_losing_requirements(tmp_path):
    """Renamed chapter, a chapter more, other field names, a field less; the draft's own extra chapter holds a
    requirement."""
    tpl = template(tmp_path / "t.docx", refs="参考资料Reference documents", extra="网络安全Cybersecurity",
                   id_label="需求编号 Requirement ID", drop=("发布计划",))
    md = draft(tmp_path / "a.md", f"\n## 3.2 法规要求Regulation\n\n{req(3)}\n")
    new, out = tmp_path / "b.md", tmp_path / "b.docx"
    r = run("template_spec.py", "adapt", md, "--template", tpl, "--out", new)
    assert r.returncode == 0, r.stderr
    text = new.read_text(encoding="utf-8")
    assert "参考资料Reference documents" in text and "网络安全Cybersecurity" in text and "TBD-待补充：描述网络安全目标" in text
    assert all(f"P-SWRD-X-M-0000{n}" in text for n in (1, 2, 3))
    assert text.index("P-SWRD-X-M-00003") < text.index("非功能需求Non") and "法规要求" in r.stdout
    r = run("build_srs_docx.py", md, "--out", out, "--template", tpl)
    assert r.returncode == 0 and "发布计划" in r.stdout, r.stdout + r.stderr
    d, words = word_text(out)
    tables = [t for t in d.tables if t.rows[0].cells[0].text.startswith("需求编号")]
    assert [t.rows[0].cells[1].text for t in tables] == [f"P-SWRD-X-M-0000{n}" for n in (1, 2, 3)]
    assert "发布计划" not in words


@pytest.mark.parametrize("kw,why", [({"heads": False}, "标题层级"), ({"features": "附加内容Annex"}, "功能需求"),
                                    ({"drop": ("描述",)}, "描述字段")])
def test_a_template_that_cannot_be_adapted_to_is_reported(tmp_path, kw, why):
    tpl, out = template(tmp_path / "t.docx", **kw), tmp_path / "a.docx"
    r = run("build_srs_docx.py", draft(tmp_path / "a.md"), "--out", out, "--template", tpl)
    assert r.returncode == 3 and why in r.stderr and not out.exists(), r.stdout + r.stderr


def test_without_a_template_the_default_structure_is_used(tmp_path):
    r = run("template_spec.py", "show")
    assert r.returncode == 0 and "功能输入输出描述" in r.stdout and "发布计划" in r.stdout
    md, out = draft(tmp_path / "a.md"), tmp_path / "a.docx"
    r = run("check_srs_structure.py", md)
    assert r.returncode == 1 and "缺少模板章节" in r.stdout
    assert run("build_srs_docx.py", md, "--out", out).returncode == 0       # the draft's own chapters, as written
    d, words = word_text(out)
    assert "1.1 目标Purpose" in words and "待补充" not in words
    assert sum(t.rows[0].cells[0].text.startswith("需求ID") for t in d.tables) == 2


def test_the_trace_list_beside_the_srs_feeds_the_matrix_and_is_no_second_srs(tmp_path):
    sys.path.insert(0, str(SCRIPTS))
    try:
        import build_trace_matrix as m
        srs = draft(tmp_path / "X_SRS.md")
        side = tmp_path / "X_SRS_追溯清单.md"
        side.write_text("| 需求ID | 标题 | 覆盖需求 | 覆盖系统架构 | 出处 |\n|---|---|---|---|---|\n"
                        "| P-SWRD-X-M-00001 | 需求1 | SYS-0001 | SA-01 | 2.1.3 |\n| P-SWRD-X-M-00002 | 需求2 | SYS-0002 |  | 2.1.3 |\n\n"
                        "| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |\n|---|---|---|---|\n| SYS-0001 | 甲 | P-SWRD-X-M-00001 | ✅ |\n",
                        encoding="utf-8")
        assert m.trace_list_of(srs) == side
        reqs = m.parse_requirements(srs.read_text(encoding="utf-8"))
        notes = m.merge_trace_list(reqs, side.read_text(encoding="utf-8"))
        assert reqs[0].fields["覆盖系统架构"] == "SA-01"
        assert len(notes) == 1 and "P-SWRD-X-M-00002" in notes[0]
    finally:
        sys.path.remove(str(SCRIPTS))
        for k in ("build_trace_matrix", "trace_common"):
            sys.modules.pop(k, None)
    disc = CODE_ROOT / "skills" / "sad-generator" / "scripts" / "discover_inputs.py"
    r = subprocess.run([sys.executable, "-X", "utf8", str(disc), str(tmp_path), "--json"], capture_output=True, text=True, encoding="utf-8")
    assert json.loads(r.stdout)["found"]["srs"] == ["X_SRS.md"]


def test_the_cover_field_holds_system_requirements_and_architecture_on_two_lines(tmp_path):
    two = "系统需求：SYS-0001<br>系统架构：FB01, SYS_INT_06"
    one = "| 覆盖需求 | SYS-0001 |"
    md = draft(tmp_path / "Y_SRS.md")
    text = md.read_text(encoding="utf-8")
    assert text.count(one) == 2
    md.write_text(text.replace(one, f"| 覆盖需求 | {two} |", 1), encoding="utf-8")
    assert "有的没写" in run("check_srs_structure.py", md).stdout
    both = text.replace(one, f"| 覆盖需求 | {two} |", 1).replace(one, "| 覆盖需求 | 系统需求：NA（源自 TSR-013）<br>系统架构：FB01 |")
    md.write_text(both, encoding="utf-8")
    out = run("check_srs_structure.py", md).stdout
    assert "有的没写" not in out and "不写 TSR" not in out
    docx_file = tmp_path / "y.docx"
    assert run("build_srs_docx.py", md, "--out", docx_file).returncode == 0
    _, words = word_text(docx_file)
    assert "<br>" not in words and "系统架构：FB01, SYS_INT_06" in words
    sys.path.insert(0, str(SCRIPTS))
    try:
        import build_trace_matrix as m
        side = ("| 需求ID | 标题 | 覆盖需求 | 覆盖系统架构 | 出处 |\n|---|---|---|---|---|\n"
                "| P-SWRD-X-M-00001 | 需求1 | SYS-0001 | FB01, SYS_INT_06 | 2 |\n"
                "| P-SWRD-X-M-00002 | 需求2 | NA（源自 TSR-013） | {} | 2 |\n")
        reqs = m.parse_requirements(both)
        assert m.merge_trace_list(reqs, side.format("FB01")) == []
        assert m.field_of(reqs[0], "^覆盖需求") == "SYS-0001" and reqs[0].fields["覆盖系统架构"] == "FB01, SYS_INT_06"
        assert m.NO_SOURCE.match(m.field_of(reqs[1], "^覆盖需求"))
        notes = m.merge_trace_list(m.parse_requirements(both), side.format("FB02"))
        assert len(notes) == 1 and "系统架构与追溯清单不一致" in notes[0]
        assert m.split_cover("SYS-0001, SYS-0002") == ("SYS-0001, SYS-0002", "")
    finally:
        sys.path.remove(str(SCRIPTS))
        for k in ("build_trace_matrix", "trace_common"):
            sys.modules.pop(k, None)


def test_an_srs_converted_from_word_keeps_its_requirements(tmp_path):
    """The template's requirement table has four columns (「类型 | A | 需求成熟度 | B」), HTML after the conversion: not one
    requirement was read, the structure check said 0 tables and 0 differences, the SAD's trace gate failed."""
    from orchestrator import docconv
    tpl, md, out = template(tmp_path / "t.docx"), draft(tmp_path / "a.md"), tmp_path / "a.docx"
    text = md.read_text(encoding="utf-8").replace("| 覆盖需求 | SYS-0001 |", "| 覆盖需求 | 系统需求：SYS-0001, SYS-0002<br>系统架构：FB01 |")
    md.write_text(text, encoding="utf-8")
    assert run("build_srs_docx.py", md, "--out", out, "--template", tpl).returncode == 0
    back = tmp_path / "back.md"
    back.write_bytes(docconv.docx_to_md(out.read_bytes(), "back.md", "a.docx")["back.md"])
    sys.path.insert(0, str(SCRIPTS))
    try:
        import build_trace_matrix as m
        reqs = m.parse_requirements(back.read_text(encoding="utf-8"))
        m.split_cover_fields(reqs)
        assert [(r.id, r.title) for r in reqs] == [("P-SWRD-X-M-00001", "需求1"), ("P-SWRD-X-M-00002", "需求2")]
        assert m.field_of(reqs[0], "^覆盖需求") == "SYS-0001, SYS-0002" and reqs[0].fields["覆盖系统架构"] == "FB01"
        # a list with a requirement per row stays a list
        listed = "| 需求ID | 标题 | 覆盖需求 | 出处 |\n|---|---|---|---|\n| A-1 | 甲 | S-1 | 2 |\n| A-2 | 乙 | S-2 | 3 |\n"
        assert [r.title for r in m.parse_requirements(listed)] == ["甲", "乙"]
    finally:
        sys.path.remove(str(SCRIPTS))
        for k in ("build_trace_matrix", "trace_common"):
            sys.modules.pop(k, None)
    r = run("check_srs_structure.py", back, "--template", tpl)
    assert "需求表 2 张" in r.stdout and "HTML 格式" in r.stdout, r.stdout


def test_against_the_version_before_only_what_the_change_brought_in_is_listed(tmp_path):
    old = draft(tmp_path / "old.md", "\n## 3.2 另一章Other\n\n内容\n")
    text = old.read_text(encoding="utf-8").replace("模块应做1", "模块应做1，代码未实现")
    old.write_text(text, encoding="utf-8")
    new = tmp_path / "new.md"
    new.write_text(text, encoding="utf-8")
    assert run("check_srs_structure.py", new).returncode == 1
    r = run("check_srs_structure.py", new, "--baseline", old)
    assert r.returncode == 0 and "新增的差异 0 处" in r.stdout, r.stdout
    new.write_text(text.replace("模块应做2", "模块应做2，待决策") + "\n## 3.3 又一章More\n\n内容\n", encoding="utf-8")
    r = run("check_srs_structure.py", new, "--baseline", old)
    assert r.returncode == 1 and "00002" in r.stdout and "00001" not in r.stdout and "又一章" not in r.stdout, r.stdout
    assert "又一章" in run("check_srs_structure.py", new, "--baseline", old, "--template", template(tmp_path / "t.docx")).stdout


def test_a_requirement_is_one_that_can_be_judged_from_outside_the_software(tmp_path):
    """SWE.6 is a black-box test (user decision 2026-12-30): new requirements only, those already there stay."""
    old = draft(tmp_path / "old.md")
    base = old.read_text(encoding="utf-8")
    assert "软件边界" not in run("check_srs_structure.py", old).stdout           # 「测试」 NA or TBD: not decided yet
    test = lambda text, n, how: re.sub(rf"(M-0000{n} \|.*?\| 测试 \| )NA", rf"\g<1>{how}", text, flags=re.S)  # noqa: E731
    text = test(test(base, 1, "SWE.4 单元测试"), 2, "SWE.4 单元测试；SWE.6 软件合格性测试")
    new = tmp_path / "new.md"
    new.write_text(text.replace("模块应做2", "模块应调用 Btn_Scan()，中断优先级为 3"), encoding="utf-8")
    out = run("check_srs_structure.py", new).stdout
    lines = [x for x in out.splitlines() if "软件边界" in x]
    assert len(lines) == 2 and "M-00001" in lines[0] and "M-00002" not in lines[0], out
    assert "M-00002（Btn_Scan()）、P-SWRD-X-M-00002（中断优先级）" in lines[1] and "00001" not in lines[1], out
    for how in ("测量（最坏工况 CPU 负载）", "代码评审", "SWE.5 集成测试（故障注入）", "【TBD-待补充：测试方式】"):
        new.write_text(test(base, 1, how), encoding="utf-8")
        assert "软件边界" not in run("check_srs_structure.py", new).stdout, how
    new.write_text(text, encoding="utf-8")
    assert "软件边界" not in run("check_srs_structure.py", new, "--earlier", old).stdout      # written on an SRS that was there
    assert "软件边界" not in run("check_srs_structure.py", new, "--baseline", new).stdout
    new.write_text(text.replace("M-00001", "M-00003"), encoding="utf-8")
    out = run("check_srs_structure.py", new, "--earlier", old).stdout
    assert "M-00003" in next(x for x in out.splitlines() if "软件边界" in x)


def test_the_trace_list_is_no_srs_candidate_of_a_project():
    from orchestrator import projects
    side = projects.trace_list_of("docs/X_SRS.md")
    assert side == "docs/X_SRS_追溯清单.md" and projects.trace_list_of("") == ""
    assert projects._matches([side, "docs/X_SRS.md"], projects.DOC_KINDS["srs"]["keywords"], ".md") == ["docs/X_SRS.md"]


def test_the_workbench_hint_says_the_template_is_followed():
    assert "按所选模板" in INPUTS["srs_template"]["hint"]


def test_a_chapter_and_a_part_of_every_feature_only_the_template_has_are_written(tmp_path):
    """User request 2026-12-30: also a part the template adds below every feature."""
    tpl = template(tmp_path / "t.docx", extra="网络安全Cybersecurity")
    d = docx.Document(tpl)
    at = next(p for p in d.paragraphs if p.text.startswith("非功能需求Non"))
    at.insert_paragraph_before("功能降级Feature Degradation", style="Heading 3")
    at.insert_paragraph_before("说明故障时本功能如何降级")
    d.save(tpl)
    shown = run("template_spec.py", "show", tpl).stdout
    assert shown.count("  ［默认结构没有］\n") == 2 and "［默认结构没有］的章节 2 个：网络安全Cybersecurity、功能降级Feature Degradation" in shown
    md, new = draft(tmp_path / "a.md"), tmp_path / "b.md"
    assert run("template_spec.py", "adapt", md, "--template", tpl, "--out", new).returncode == 0
    errors = json.loads(run("check_srs_structure.py", new, "--template", tpl, "--json").stdout)["errors"]
    assert any("模板章节「网络安全Cybersecurity」照抄了模板的编写说明；编写说明：描述网络安全目标" in e for e in errors), errors
    assert any("的小节应为" in e and "功能降级Feature Degradation" in e for e in errors), errors
    text = new.read_text(encoding="utf-8").replace("【TBD-待补充：描述网络安全目标】", "本软件只接受经过认证的诊断请求。")
    start = text.index("非功能需求Non")
    cut = text.rindex("\n", 0, start)
    for body, left in (("", 1), ("故障时关闭加热，保持显示。", 0)):
        new.write_text(text[:cut] + f"\n### 9.9.9 功能降级Feature Degradation\n\n{body}\n" + text[cut:], encoding="utf-8")
        errors = json.loads(run("check_srs_structure.py", new, "--template", tpl, "--json").stdout)["errors"]
        assert not any("网络安全" in e for e in errors)
        last = [e for e in errors if "功能降级" in e and "还没有内容" in e]
        assert len(last) == left, errors
