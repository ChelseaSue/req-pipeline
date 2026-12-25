"""追溯矩阵 (AU-QR-R&D-056 / 044 / 042) built from the SRS / SAD / SWDD Markdown by the skills' scripts (lesson 72).

The company templates are not shipped; `template()` builds one with their layout: cover, revision history (header in
row 4), data sheets with the title in row 2, the header in row 3, an example row 4 and statistics in I3:J7."""
import json
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from openpyxl.styles import Border, Font, Side

from orchestrator.config import CODE_ROOT

SKILLS = CODE_ROOT / "skills"


def template(path: Path, sheets: list[str]) -> Path:
    wb = openpyxl.Workbook()
    wb.active.title = "封面Cover"
    wb.active["A11"] = "追溯矩阵"
    rv = wb.create_sheet("修订履历Revision History")
    for c, v in zip("BCDEF", ("日期\nDate", "版本\nVersion", "作者", "变更履历", "文档状态")):
        rv[f"{c}4"] = v
    thin = Side(style="thin")
    for name in sheets:
        ws = wb.create_sheet(name)
        ws["B2"] = "标题"
        ws.merge_cells("B2:G2")
        for c, v in zip("BCDEFG", ("序号", "左 ID", "左名称", "右 ID", "右名称", "备注")):
            ws[f"{c}3"] = v
        ws["I3"] = "数据统计"
        ws.merge_cells("I3:J3")
        for c, v in zip("BCDEF", (1, "EX-1", "示例", "EX-2", "示例")):
            ws[f"{c}4"] = v
            ws[f"{c}4"].border = Border(left=thin, right=thin, top=thin, bottom=thin)
            ws[f"{c}4"].font = Font(name="Arial", size=9)
        ws["E5"], ws["E6"] = "EX-3", "EX-4"
        ws.merge_cells("C4:C6")
        for r, label in enumerate(("数量 A", "数量 B", "追溯的数量", "覆盖率"), 4):
            ws[f"I{r}"] = label
        ws["J4"], ws["J7"] = 9, "=J6/J4"
    wb.save(path)
    return path


def run(skill: str, *args) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / skill / "scripts" / "build_trace_matrix.py"),
                        *map(str, args), "--json"], capture_output=True, text=True, encoding="utf-8")
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip().startswith("{") else {"raw": p.stdout + p.stderr})


def rows(ws, last_col=7):
    out, r = [], 4
    while any(ws.cell(r, c).value not in (None, "") for c in range(2, last_col + 1)):
        out.append([ws.cell(r, c).value for c in range(2, last_col + 1)])
        r += 1
    return out


SRS = """# SRS

| 字段 | 值 |
|---|---|
| 需求ID | P_SRS_PWR_001 |
| 标题 | 休眠 |
| 覆盖需求 | SR-01-001, SR-01-002（FR-01-001~003） |
| 覆盖系统架构 | SA-01 |

| 字段 | 值 |
|---|---|
| 需求ID | P_SRS_PWR_002 |
| 标题 | 唤醒 |
| 覆盖需求 | SR-01-002, SR-09-999 |
| 覆盖系统架构 | NA |

| 字段 | 值 |
|---|---|
| 需求ID | P_SRS_NFR_001 |
| 标题 | 响应时间 |
| 覆盖需求 | 【TBD-待补充】 |

| 序号 | 功能 | 系统需求ID |
|---|---|---|
| 1 | 休眠 | SR-01-001 |

| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |
|---|---|---|---|
| SR-01-001 | 电源管理 | P_SRS_PWR_001 | ✅ |
| SR-01-002 | 唤醒 | P_SRS_PWR_001, P_SRS_PWR_002 | ✅ |
| SR-01-003 | 实时性 | — | 🟡 |
| SR-07-011 | 尺寸 | — | 🔩 软件不适用：机械尺寸 |

| 系统架构 ID | 系统架构名称 | 软件需求 | 状态 |
|---|---|---|---|
| SA-01 | 电源模块 | P_SRS_PWR_001 | ✅ |
| SA-02 | 通信模块 | — | 🟡 |
"""


def test_srs_matrix_traces_both_ways_and_leaves_out_what_software_does_not_cover(tmp_path):
    tpl = template(tmp_path / "056.xlsx", ["与系统需求正向Fwd", "与系统需求反向Bwd", "与系统架构正向Fwd", "与系统架构反向Bwd"])
    (tmp_path / "srs.md").write_text(SRS, encoding="utf-8")
    code, res = run("srs-generator", tmp_path / "srs.md", "--template", tpl, "--out", tmp_path / "out.xlsx")
    assert code == 0, res
    s = res["system_requirements"]
    assert (s["total"], s["not_applicable"], s["traced"], s["untraced"]) == (3, 1, 2, ["SR-01-003"])
    assert s["software_untraced"] == ["P_SRS_NFR_001"]
    assert any("SR-09-999" in w for w in res["warnings"])              # an ID the appendix list does not have
    wb = openpyxl.load_workbook(tmp_path / "out.xlsx")
    fwd = wb["与系统需求正向Fwd"]
    assert rows(fwd) == [[1, "SR-01-001", "电源管理", "P_SRS_PWR_001", "休眠", None],
                         [2, "SR-01-002", "唤醒", "P_SRS_PWR_001", "休眠", None],
                         [None, None, None, "P_SRS_PWR_002", "唤醒", None],
                         [3, "SR-01-003", "实时性", None, None, "未追溯到软件需求"],
                         [4, "SR-07-011", "尺寸", None, None, "🔩 软件不适用：机械尺寸（不计入统计）"]]
    assert "C5:C6" in {str(m) for m in fwd.merged_cells.ranges} and "C4:C6" not in {str(m) for m in fwd.merged_cells.ranges}
    assert (fwd["J4"].value, fwd["J5"].value, fwd["J6"].value, fwd["J7"].value) == (3, 3, 2, "=IF(J4=0,0,J6/J4)")
    assert fwd["D4"].font.name == "Arial" and fwd["B3"].value == "序号" and fwd["I4"].value == "数量 A"   # template kept
    assert rows(wb["与系统需求反向Bwd"])[3] == [3, "P_SRS_NFR_001", "响应时间", None, None, "未追溯到系统需求"]
    arch = wb["与系统架构正向Fwd"]
    assert rows(arch)[1] == [2, "SA-02", "通信模块", None, None, "未追溯到软件需求"] and arch["J6"].value == 1
    rv = wb["修订履历Revision History"]
    assert rv["C5"].value == "V0.1" and rv["F5"].value == "草稿"


def test_srs_matrix_without_system_architecture_says_so_and_without_a_list_refuses(tmp_path):
    tpl = template(tmp_path / "056.xlsx", ["与系统需求正向", "与系统需求反向", "与系统架构正向", "与系统架构反向"])
    (tmp_path / "srs.md").write_text(SRS.split("| 系统架构 ID")[0], encoding="utf-8")
    code, res = run("srs-generator", tmp_path / "srs.md", "--template", tpl, "--out", tmp_path / "out.xlsx")
    assert code == 0 and res["system_architecture"] is None
    wb = openpyxl.load_workbook(tmp_path / "out.xlsx")
    ws, bwd = wb["与系统架构正向"], wb["与系统架构反向"]
    assert ws["G4"].value == "未提供系统架构，本页不适用" and ws["J4"].value == 0
    n = wb["与系统需求反向"]["J4"].value                                   # the software requirements
    assert (ws["J4"].value, ws["J5"].value) == (0, n)                     # forward: architecture elements, then SW
    assert (bwd["J4"].value, bwd["J5"].value) == (n, 0)                   # backward: SW first (was swapped)
    (tmp_path / "bare.md").write_text(SRS.split("| 序号 |")[0], encoding="utf-8")
    code, res = run("srs-generator", tmp_path / "bare.md", "--template", tpl, "--out", tmp_path / "x.xlsx")
    assert code == 2 and "系统需求清单" in res["error"] and not (tmp_path / "x.xlsx").exists()


SAD = """| 组件ID | 组件名 / 实现模块 | 层 | 依赖 | 实现需求 |
|---|---|---|---|---|
| C-PWR | 电源管理 `SVC_PWR` | SVC | C-OS | P_SRS_PWR_001~002 |
| C-OS | OS 适配 `OSIF` | SVC | — | （服务于全部组件） |
| C-NEW | 新组件 | APP | C-OS | 【TBD-待补充 SRS 条目】 |

| 需求 ID | 标题 | 实现组件ID | 相关时序 | 状态 |
|---|---|---|---|---|
| P_SRS_PWR_001 | 休眠 | C-PWR、C-GHOST | 9.2 | ✅ |
"""


def test_sad_matrix_expands_ranges_and_lists_enabling_components_apart(tmp_path):
    tpl = template(tmp_path / "044.xlsx", ["正向Forward", "反向Backward"])
    (tmp_path / "sad.md").write_text(SAD, encoding="utf-8")
    (tmp_path / "srs.md").write_text(SRS, encoding="utf-8")
    code, res = run("sad-generator", "--sad", tmp_path / "sad.md", "--srs", tmp_path / "srs.md",
                    "--template", tpl, "--out", tmp_path / "out.xlsx")
    assert code == 0, res
    assert res["requirements_untraced"] == ["P_SRS_NFR_001"]               # from the SRS, though the SAD never names it
    assert res["enabling_components"] == ["C-OS"] and res["components_untraced"] == ["C-NEW"]
    assert any("C-GHOST" in w for w in res["warnings"])
    wb = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert rows(wb["正向Forward"])[1] == [2, "P_SRS_PWR_002", "唤醒", "C-PWR", "电源管理 SVC_PWR", None]   # 001~002
    bwd = rows(wb["反向Backward"])
    assert bwd[2] == [2, "C-OS", "OS 适配 OSIF", None, None, "使能组件，不直接实现需求：服务于全部组件（不计入统计）"]
    assert bwd[3][-1] == "实现需求待补充" and wb["反向Backward"]["J4"].value == 2


def swdd(root: Path, module: str, units: list[str], mapping: list[tuple[str, str]] | None) -> None:
    lines = [f"# {module} SWDD", "#### 2.4.2 Component Overview Table", "",
             "| Component ID | Unit ID | Unit name | External/Internal Function |", "|---|---|---|---|"]
    lines += [f"| {module} | {module}_unit_{i:02d} | {u} | External |" for i, u in enumerate(units, 1)]
    if mapping is not None:
        lines += ["", "### 3.3 Traceability", "", "| SAD Component ID | SAD Component Name | Unit ID | Unit Name |",
                  "|---|---|---|---|"]
        lines += [f"| {c} | | {module}_unit_{i:02d} | {u} |" for i, (u, c) in enumerate(mapping, 1)]
    d = root / module
    d.mkdir(parents=True)
    (d / f"P_{module}_Software_Detailed_Design_Document_EN.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_swdd_matrix_covers_every_module_of_the_folder_against_every_sad_component(tmp_path):
    tpl = template(tmp_path / "042.xlsx", ["正向Forward", "反向Backward"])
    root = tmp_path / "swe.3"
    swdd(root, "Pwr", ["Pwr_Main", "Pwr_Sleep"], [("Pwr_Main", "C-PWR"), ("Pwr_Sleep", "【TBD-待补充：SAD 组件】")])
    swdd(root, "Com", ["Com_Rx"], None)                                       # no 3.3 table yet
    (tmp_path / "sad.md").write_text(SAD, encoding="utf-8")
    code, res = run("swdd-generator", "--swdd-root", root, "--sad", tmp_path / "sad.md", "--template", tpl,
                    "--out", tmp_path / "out.xlsx")
    assert code == 0, res
    assert res["modules"] == ["Com", "Pwr"] and (res["components"], res["components_traced"]) == (3, 1)
    assert res["units_untraced"] == ["Com_unit_01", "Pwr_unit_02"] and any("Com" in w for w in res["warnings"])
    wb = openpyxl.load_workbook(tmp_path / "out.xlsx")
    assert rows(wb["正向Forward"])[0] == [1, "C-PWR", "电源管理 SVC_PWR", "Pwr_unit_01", "Pwr_Main", None]
    assert rows(wb["正向Forward"])[1][-1] == "尚无详细设计单元"
    code, res = run("swdd-generator", "--swdd-root", tmp_path / "empty", "--template", tpl, "--out", tmp_path / "x.xlsx")
    assert code == 2


def test_the_shared_module_is_the_same_in_the_three_skills_and_templates_are_told_apart():
    texts = {s: (SKILLS / s / "scripts" / "trace_common.py").read_bytes()
             for s in ("srs-generator", "sad-generator", "swdd-generator")}
    assert len(set(texts.values())) == 1, "trace_common.py differs between the skills: copy one over the others"
    sys.path.insert(0, str(SKILLS / "srs-generator" / "scripts"))
    try:
        import trace_common
        assert trace_common.expand_ranges("X_SRS_O2_001~003、SR-01-009～SR-01-010") == \
            "X_SRS_O2_001, X_SRS_O2_002, X_SRS_O2_003、SR-01-009, SR-01-010"
        assert trace_common.expand_ranges("流量 1~8L/min，N=1~4") == "流量 1~8L/min，N=1~4"
    finally:
        sys.path.remove(str(SKILLS / "srs-generator" / "scripts"))
    from orchestrator.design import doc_names
    names = {"AU-QR-R&D-056-软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx": "srs_trace",
             "AU-QR-R&D-044-软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx": "sad_trace",
             "AU-QR-R&D-042-软件详细设计追溯矩阵Software Detailed Design Traceability Matrix.xlsx": "swdd_trace",
             "AU-QR-R&D-027-软件需求规格说明书模板.docx": "srs_form"}
    assert {n: doc_names().kind_of(n) for n in names} == names


@pytest.mark.parametrize("skill,cat", [("srs-generator", "srs_trace_template"), ("sad-generator", "sad_trace_template")])
def test_discover_scripts_file_the_matrix_templates_apart_from_the_document_templates(tmp_path, skill, cat):
    for n in ("AU-QR-R&D-056-软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx",
              "AU-QR-R&D-044-软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx",
              "系统架构设计说明.docx"):
        (tmp_path / n).write_bytes(b"x")
    p = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / skill / "scripts" / "discover_inputs.py"), str(tmp_path),
                        "--json"], capture_output=True, text=True, encoding="utf-8")
    found = json.loads(p.stdout)["found"]
    want = "软件需求追溯矩阵" if skill.startswith("srs") else "软件架构设计追溯矩阵"
    assert [want in Path(x).name for x in found[cat]] == [True]
    assert not any("追溯矩阵" in x for k, v in found.items() if k != cat for x in v)
    if skill.startswith("srs"):
        assert found["sys_arch"] == ["系统架构设计说明.docx"]


PISCES_LIKE = """# P 软件需求规格说明书

## 文档修订历史

| 版本 | 变更说明 | 作者 | 日期 |
|---|---|---|---|
| V0.1 | 初稿 |  | 2026-12-24 |
| V0.2 | 修改：P-SWRD-X-PWR-00001 |  | 2026-12-25 |

# 1 引言

| 字段 | 值 |
|---|---|
| 需求ID | P-SWRD-X-PWR-00001 |
| 标题 | 休眠 |
| 描述 | 休眠条件【TBD-待补充：休眠电流】。 |
| 验证标准 | 测量电流。 |
| 覆盖需求 | SR-01-001 |

| 字段 | 值 |
|---|---|
| 需求ID | P-SWRD-X-SYS-00001 |
| 标题 | 编码规范 |
| 描述 | 遵循编码规范。 |
| 验证标准 | 代码评审。 |
| 覆盖需求 | NA（公司软件开发过程要求，非系统需求派生） |

# 附录 A 系统需求覆盖清单

| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |
|---|---|---|---|
| SR-01-001 | 休眠 | P-SWRD-X-PWR-00001 | ✅ |
"""


def test_srs_matrix_names_this_project_and_tells_linked_from_acceptable(tmp_path):
    """Review of HOD Phoenix SRS V0.2 (2026-12-25): the matrix had been generated from another project's matrix and
    kept its cover (HOD_Pisces, SRS V1.3) and history; an appendix ✅ hid requirements still holding TBDs; a
    requirement with no system-level source (coding rules) was reported as untraced."""
    tpl = template(tmp_path / "t.xlsx", ["与系统需求正向Fwd", "与系统需求反向Bwd"])
    wb = openpyxl.load_workbook(tpl)
    wb["封面Cover"]["A11"] = "HOD_Pisces\n软件需求追溯矩阵\nSoftware Requirement Traceability Matrix\nSRS V1.3"
    rv = wb["修订履历Revision History"]
    rv["B1"], rv["B2"] = "HOD_Pisces 软件需求追溯矩阵", "SRS V1.3 / Sys V1.1"
    rv["B5"], rv["C5"], rv["E5"] = "2026-11-02", "V1.0", "其他项目的记录"
    wb.save(tpl)
    srs = tmp_path / "srs.md"
    srs.write_text(PISCES_LIKE, encoding="utf-8")
    args = (srs, "--template", tpl, "--out", tmp_path / "o.xlsx", "--project", "HOD P", "--subtitle", "SRS V0.2",
            "--reset-history")
    code, res = run("srs-generator", *args)
    assert code == 0, res
    assert any("HOD_Pisces" in w for w in res["warnings"])
    assert any("SR-01-001" in w and "✅" in w for w in res["warnings"])
    s = res["system_requirements"]
    assert s["software_no_source"] == ["P-SWRD-X-SYS-00001"] and s["software_untraced"] == []
    out = openpyxl.load_workbook(tmp_path / "o.xlsx")
    assert out["封面Cover"]["A11"].value.split("\n")[0] == "HOD P"
    assert "HOD_Pisces" not in out["封面Cover"]["A11"].value and out["封面Cover"]["A11"].value.endswith("SRS V0.2")
    h = out["修订履历Revision History"]
    assert (h["B1"].value, h["B2"].value) == ("HOD P 软件需求追溯矩阵", "SRS V0.2")
    assert h["C5"].value == "V0.2" and h["B6"].value in (None, "")        # history cleared, version from the SRS
    assert "关联需求含待确认项：P-SWRD-X-PWR-00001" in rows(out["与系统需求正向Fwd"])[0][-1]
    assert "不计入统计" in rows(out["与系统需求反向Bwd"])[1][-1]
    # generated again for the same version: the line is updated, not repeated
    # (a project name with a space, only the subtitle changed: no warning, the title is not cut — 2026-12-25)
    code, res2 = run("srs-generator", srs, "--template", tmp_path / "o.xlsx", "--out", tmp_path / "o2.xlsx",
                     "--project", "HOD P", "--subtitle", "SRS V0.2b")
    assert code == 0 and not any("模板封面" in w for w in res2["warnings"])
    h2 = openpyxl.load_workbook(tmp_path / "o2.xlsx")["修订履历Revision History"]
    assert h2["C5"].value == "V0.2" and h2["B6"].value in (None, "")
    assert (h2["B1"].value, h2["B2"].value) == ("HOD P 软件需求追溯矩阵", "SRS V0.2b")


def test_srs_word_file_takes_the_revision_history_from_the_markdown(tmp_path):
    """Phoenix SRS V0.2: the Word revision table only got the current version, so V0.1 was lost on each new version."""
    import docx
    sys.path.insert(0, str(SKILLS / "srs-generator" / "scripts"))
    try:
        import docx_builder
        md = tmp_path / "srs.md"
        md.write_text(PISCES_LIKE, encoding="utf-8")
        out = docx_builder.build("srs", str(md), str(tmp_path / "srs.docx"), version="V0.2")
    finally:
        sys.path.remove(str(SKILLS / "srs-generator" / "scripts"))
    d = docx.Document(out)
    table = next(t for t in d.tables if any("Revision" in c.text or "版本" in c.text for c in t.rows[0].cells))
    versions = [r.cells[1].text for r in table.rows[1:] if r.cells[1].text]
    assert versions == ["V0.1", "V0.2"] and "P-SWRD-X-PWR-00001" in table.rows[2].cells[2].text
    assert not any(p.text.strip() == "文档修订历史" for p in d.paragraphs)    # not repeated in the body
