"""sad-generator follows the template it is given (user request 2026-12-29), as srs-generator does: the structure is read
from the template, the draft and the Word file adapt to it, nothing of the architecture is lost, and only what cannot be
adapted to is reported. swdd-generator keeps its body and names what its template has otherwise. The templates here are
synthetic."""
import json
import re
import subprocess
import sys
from pathlib import Path

import docx
import pytest

from orchestrator.config import CODE_ROOT

SKILLS = CODE_ROOT / "skills"
SCRIPTS = SKILLS / "sad-generator" / "scripts"
COMP = ["组件ID", "组件名/实现模块", "所属层", "描述", "依赖", "实现需求"]


def run(name, *args, skill="sad-generator"):
    return subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / skill / "scripts" / name), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8")


def template(path: Path, chapters, heads=True) -> Path:
    """`chapters`: (level, title, heading row of a table or None, text)."""
    d = docx.Document()
    d.add_paragraph("软件架构设计规格说明书模板")
    for level, title, *rest in chapters:
        d.add_paragraph(title, style=f"Heading {level}" if heads else None)
        table, text = (rest + [None, None])[:2]
        if text:
            d.add_paragraph(text)
        if table:
            t = d.add_table(rows=3, cols=len(table))
            for c, x in zip(t.rows[0].cells, table):
                c.text = x
            t.rows[1].cells[0].text = "示例"
            t.rows[2].cells[0].merge(t.rows[2].cells[-1]).text = "合并的备注行"
    d.save(path)
    return path


# another order, other titles, a chapter more, no chapter for sequences and layers
OTHER = [(1, "概述Overview"), (2, "编写目的Purpose", None, "说明编写目的"), (2, "术语Terms", ["缩写Abbreviation", "描述Description"]),
         (1, "网络安全设计Cybersecurity Design", None, "描述网络安全机制"),
         (1, "总体架构设计Architectural Design"), (2, "静态架构Static Architecture"), (2, "运行模式Operating Modes"),
         (2, "内存分配Memory Consumption", ["区域Section", "大小Size"]),
         (1, "模块设计Component Design"), (2, "<组件名 #1><Component Name #1>"), (3, "资源约束Resources")]


def draft(path: Path, more="") -> Path:
    path.write_text(f"""# 项目 软件架构设计

# 1 引言 Introduction

## 1.1 目的 Purpose

目的正文，组件见 4.1 节，时序见 5.1，需求见 SRS 4.1 节。

## 1.2 术语 Terms

| 缩写 | 定义 |
|---|---|
| BTN | 按键 |

# 2 架构设计 Architectural Design

## 2.1 静态架构 Static Architecture

静态说明。

### 2.1.1 分层架构 Layered Architecture

分层图。

### 2.1.2 组件定义 Components Definition

| {' | '.join(COMP)} |
|{'---|' * len(COMP)}
| C-BTN | `Btn` | APP | 按键 | C-IO | X_SRS_BTN_001 |
| C-IO | `Io` | HAL | 端口 | — | X_SRS_BTN_002 |

## 2.2 内存消耗 Memory Consumption

| 区域 | 大小 |
|---|---|
| Flash | 10 KB |

# 3 实时分析 Real Time Analysis

## 3.1 软件运行模式 Software Operating Modes DB-001

状态机。

# 4 软件组件 Software Components

## 4.1 应用层 APP

### 4.1.1 按键 C-BTN

#### 4.1.1.1 设计约束

组件自己的约束。

#### 4.1.1.2 外部接口（依赖关系）

- 依赖：C-IO。

### 4.1.3 端口 C-IO

无。

# 5 时序管理 Sequence Management

## 5.1 初始化时序 Initialization Sequence

时序图。

# 附：需求追溯矩阵

| 需求 ID | 实现组件ID | SAD 章节 |
|---|---|---|
| X_SRS_BTN_001 | C-BTN | 2.1.2、4.1.1 |
{more}""", encoding="utf-8")
    return path


def headings(path: Path) -> list[str]:
    return re.findall(r"^#+ .*$", path.read_text(encoding="utf-8"), re.M)


def test_a_draft_takes_another_templates_chapters_and_loses_nothing(tmp_path):
    tpl, md, new = template(tmp_path / "t.docx", OTHER), draft(tmp_path / "a.md"), tmp_path / "b.md"
    r = run("sad_spec.py", "adapt", md, "--template", tpl, "--out", new)
    assert r.returncode == 0, r.stderr
    assert headings(new) == [
        "# 项目 软件架构设计", "# 1 概述Overview", "## 1.1 编写目的Purpose", "## 1.2 术语Terms", "# 2 网络安全设计Cybersecurity Design",
        "# 3 总体架构设计Architectural Design", "## 3.1 静态架构Static Architecture", "### 3.1.1 分层架构 Layered Architecture",
        "### 3.1.2 组件定义 Components Definition", "## 3.2 运行模式Operating Modes DB-001", "## 3.3 内存分配Memory Consumption",
        "## 3.4 时序管理 Sequence Management", "### 3.4.1 初始化时序 Initialization Sequence", "# 4 模块设计Component Design",
        "## 4.1 应用层 APP", "### 4.1.1 按键 C-BTN", "#### 4.1.1.1 设计约束", "#### 4.1.1.2 外部接口（依赖关系）",
        "### 4.1.3 端口 C-IO", "# 附：需求追溯矩阵"]                    # 4.1.2 was retired: its number stays free
    text = new.read_text(encoding="utf-8")
    assert "【TBD-待补充：描述网络安全机制】" in text and "模板没有章节「时序管理 Sequence Management」，放在「总体架构设计Architectural Design」下" in r.stdout
    assert "组件见 4.1 节，时序见 3.4.1，需求见 SRS 4.1 节" in text and "| C-BTN | 3.1.2、4.1.1 |" in text   # references follow
    body = lambda p: [x for x in p.read_text(encoding="utf-8").splitlines() if x.strip() and not re.match(r"#|.*(见 |、4)|【TBD", x)]  # noqa: E731
    assert body(new) == [x for x in body(md)] or sorted(body(new)) == sorted(body(md))
    again = tmp_path / "c.md"
    run("sad_spec.py", "adapt", new, "--template", tpl, "--out", again)
    assert again.read_text(encoding="utf-8") == text                      # already in the structure: unchanged


def test_the_check_names_the_differences_and_an_adapted_draft_has_only_those_a_person_must_fill(tmp_path):
    tpl, md, new = template(tmp_path / "t.docx", OTHER), draft(tmp_path / "a.md", "\n# 6 法规要求\n\n正文\n"), tmp_path / "b.md"
    r = run("check_sad_structure.py", md, "--template", tpl, "--json")
    errors = json.loads(r.stdout)["errors"]
    assert r.returncode == 1
    for x in ("缺少模板章节「网络安全设计Cybersecurity Design」", "模板没有的章节「5 时序管理 Sequence Management」", "模板没有的章节「6 法规要求」",
              "位置与模板不同，应在「总体架构设计Architectural Design」下", "标题与模板不同：模板「编写目的Purpose」"):
        assert any(x in e for e in errors), (x, errors)
    assert not any("追溯" in e or "按键" in e or "大小" in e for e in errors)      # the trace list and the components are the project's own
    r = run("sad_spec.py", "adapt", md, "--template", tpl, "--out", new)
    assert "模板没有章节「法规要求」，也没有对应的位置，保留在文末" in r.stdout and "# 5 法规要求" in headings(new)
    left = json.loads(run("check_sad_structure.py", new, "--template", tpl, "--json").stdout)["errors"]
    assert left == ["模板没有的章节「3.4 时序管理 Sequence Management」（在「3 总体架构设计Architectural Design」下）", "模板没有的章节「5 法规要求」"]
    r = run("check_sad_structure.py", new, "--template", tpl, "--baseline", new)
    assert r.returncode == 0 and "差异 0 处" in r.stdout


def test_missing_columns_and_combined_sections_are_differences(tmp_path):
    chapters = [(1, "引言Introduction"), (1, "架构设计Architectural Design"), (2, "组件定义Components Definition"),
                (3, "<子系统 #1>", ["组件名Component Name", "描述Description", "ASIL等级 ASIL level"]),
                (2, "内存消耗Memory Consumption"), (3, "内存大小Memory Size"), (3, "内存映射Memory Map"), (1, "软件组件Software Components")]
    r = run("check_sad_structure.py", draft(tmp_path / "a.md"), "--template", template(tmp_path / "t.docx", chapters), "--json")
    errors = json.loads(r.stdout)["errors"]
    assert any("组件定义" in e and "缺少列 ASIL等级 ASIL level" in e for e in errors), errors
    assert any("「2.2 内存消耗 Memory Consumption」合在一起写了，模板分为 2 个小节" in e for e in errors)


def test_the_word_file_has_the_templates_tables_and_drops_no_column(tmp_path):
    chapters = OTHER[:]
    chapters[5] = (2, "组件定义Components Definition", ["组件名Component Name", "描述Description"])
    tpl, out = template(tmp_path / "t.docx", chapters), tmp_path / "a.docx"
    r = run("build_sad_docx.py", draft(tmp_path / "a.md"), "--out", out, "--template", tpl)
    assert r.returncode == 0, r.stderr
    notes = [x for x in r.stdout.splitlines() if x.startswith("  - ")]
    d = docx.Document(out)
    tables = {t.rows[0].cells[0].text: [[c.text for c in row.cells] for row in t.rows] for t in d.tables}
    assert tables["缩写Abbreviation"] == [["缩写Abbreviation", "描述Description"], ["BTN", "按键"]]      # the template's own, filled
    assert tables["区域Section"][1:] == [["Flash", "10 KB"]]
    assert tables["组件ID"][0] == COMP and tables["组件ID"][1][0] == "C-BTN"      # 组件ID, 依赖 ... are not in the template
    assert any("「组件定义Components Definition」的表比模板多了列 组件ID" in x for x in notes)
    assert "合并的备注行" not in str(tables)


@pytest.mark.parametrize("chapters,heads,why", [
    (OTHER, False, "没有识别到标题层级"),
    ([(1, "引言Introduction"), (1, "测试策略")], True, "没有找到写架构设计或软件组件的章节"),
    ([(1, "引言"), (1, "架构设计"), (1, "软件组件"), (1, "组件设计")], True, "多个章节都像写软件组件的章节")])
def test_only_a_template_that_cannot_be_adapted_to_is_refused(tmp_path, chapters, heads, why):
    tpl, md = template(tmp_path / "t.docx", chapters, heads), draft(tmp_path / "a.md")
    r = run("build_sad_docx.py", md, "--out", tmp_path / "x.docx", "--template", tpl)
    assert r.returncode == 3 and why in r.stderr and not (tmp_path / "x.docx").exists()
    r = run("template_shell.py", "--check", "sad", tpl)                  # the same before the task starts
    assert r.returncode == 3 and why in r.stdout


def test_without_a_template_the_default_structure_is_compared_and_word_keeps_the_draft(tmp_path):
    md, out = draft(tmp_path / "a.md"), tmp_path / "a.docx"
    errors = json.loads(run("check_sad_structure.py", md, "--json").stdout)["errors"]
    assert any("通信机制" in e for e in errors) and not any("标题与模板不同" in e for e in errors)
    r = run("build_sad_docx.py", md, "--out", out)
    assert r.returncode == 0 and "  - " not in r.stdout
    assert [p.text for p in docx.Document(out).paragraphs if p.style.name == "Heading 1"] == [
        "1 引言 Introduction", "2 架构设计 Architectural Design", "3 实时分析 Real Time Analysis", "4 软件组件 Software Components",
        "5 时序管理 Sequence Management", "附：需求追溯矩阵"]


def test_the_gates_do_not_depend_on_the_chapter_numbers(tmp_path):
    """Sequences are chapter 5 here; a component's dependencies stand in a subsection of its section."""
    from orchestrator.design import _json_in
    md = draft(tmp_path / "a.md")
    layers = _json_in(run("layer_check.py", "--sad", md, "--json").stdout)
    assert layers["table_vs_chapter8_mismatch"] == [] and layers["components_without_chapter8_section"] == []
    md.write_text(md.read_text(encoding="utf-8").replace("- 依赖：C-IO。", "- 依赖：C-BTN。"), encoding="utf-8")
    assert _json_in(run("layer_check.py", "--sad", md, "--json").stdout)["table_vs_chapter8_mismatch"][0]["component"] == "C-BTN"
    srs = tmp_path / "s.md"
    srs.write_text("| 需求ID | X_SRS_BTN_001 |\n|---|---|\n| 标题 | a |\n", encoding="utf-8")
    missing = _json_in(run("trace_check.py", "--srs", srs, "--sad", md, "--json").stdout)["items_without_number"]
    assert any("初始化时序" in x and "动态行为" in x for x in missing)


def test_the_files_the_skills_share_are_the_same():
    texts = {(SKILLS / s / "scripts" / "template_spec.py").read_bytes() for s in ("srs-generator", "sad-generator")}
    assert len(texts) == 1


def test_the_swdd_names_what_its_template_has_otherwise(tmp_path):
    parts = {"概述": ["目的", "范围", "读者对象"], "Btn组件设计": ["组件功能简述", "静态结构框图", "动态行为"], "附录": []}
    d = docx.Document()
    for ch, subs in parts.items():
        d.add_paragraph(ch, style="Heading 1")
        for x in subs:
            d.add_paragraph(x, style="Heading 2")
            if x == "静态结构框图":
                t = d.add_table(rows=1, cols=4)
                for c, h in zip(t.rows[0].cells, ("组件ID Component ID", "单元ID Unit ID", "单元名称", "圈复杂度")):
                    c.text = h
    d.add_paragraph("配置说明", style="Heading 1")
    d.save(tmp_path / "t.docx")
    out = run("template_diff.py", tmp_path / "t.docx", skill="swdd-generator").stdout
    for x in ("多出章节「配置说明」", "小节「静态框图」在模板里改为「静态结构框图」", "没有小节「单元接口」", "表头与 V1.4 不同：多了 圈复杂度，没有 外部函数/内部函数"):
        assert x in out, (x, out)
