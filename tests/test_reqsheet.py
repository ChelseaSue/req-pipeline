"""Requirement fields, validation and uploaded-sheet parsing (需求工作台)."""
import io

import openpyxl

from orchestrator import reqsheet

FIELDS = reqsheet.load_fields()
HEADER = ["Req ID\n需求ID", "Type\n类型", "Non-functional Category\n(to be filled in only for non-functional requirements)非功能类别",
          "Function Module\n(Fill in only for functional requirements)功能模块", "Description\n描述", "Status\n需求状态",
          "ASIL\n等级", "CAL信息安全等级", "Requirement Priority\n需求优先级", "Source of requirement\n需求来源",
          "Verification Method\n验证方式", "Verification Criteria\n验证准则",
          "Development and Implementation Classification开发实施分类"]


def xlsx(rows, header=HEADER, title_rows=0) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for _ in range(title_rows):
        ws.append(["需求清单"])
    ws.append(header)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def row(rid="OXY-SW-K1-LongPress-F-00012", typ="功能需求", desc="长按按键 2 秒熄灭 LED。保持短按不变", crit="1. 长按 2 秒熄灭\n2. 短按不变",
        asil="QM", cal="CAL1", module="app-common", nfr=None):
    return [rid, typ, nfr, module, desc, "1.Draft", asil, cal, "高High", "4.系统需求 System Requirement", "5.review", crit, "new"]


def test_default_fields_cover_the_template_columns():
    assert [f["key"] for f in FIELDS][:5] == ["source_req_id", "type", "nfr_category", "function_module", "description"]
    assert {f["key"] for f in FIELDS if f.get("required")} == {"type", "description", "verification_criteria"}


def test_validate_and_map():
    v = {"source_req_id": "OXY-SW-K1-LongPress-F-00012", "type": "功能需求", "function_module": "app-common",
         "nfr_category": "Performance Requirement", "description": "长按 2 秒熄灭。其余不变", "asil": "QM",
         "verification_criteria": "1. 长按熄灭\n- 短按不变\n\n"}
    c = reqsheet.validate(v, FIELDS)
    assert c.errors == [] and any("非功能类别只在" in w for w in c.warnings)
    req = reqsheet.to_requirement(v, FIELDS)
    assert req["title"] == "长按 2 秒熄灭" and req["acceptance_criteria"] == ["长按熄灭", "短按不变"]
    assert req["source_req_id"] == "OXY-SW-K1-LongPress-F-00012"
    assert req["attributes"] == {"type": "功能需求", "function_module": "app-common", "asil": "QM"}   # hidden nfr dropped


def test_validate_errors_and_warnings():
    c = reqsheet.validate({"type": "功能需求", "description": "", "verification_criteria": "",
                           "asil": "ASIL Z", "status": "9.Whatever", "source_req_id": "bad id"}, FIELDS, {"x"})
    assert "描述必填" in c.errors and "验证准则必填" in c.errors
    assert any("ASIL 等级「ASIL Z」" in e for e in c.errors)                     # strict options
    assert any("9.Whatever" in w and "待按模板校正" in w for w in c.warnings)     # draft options only warn
    assert any("需求ID格式" in w for w in c.warnings)
    dup = reqsheet.validate({"type": "功能需求", "description": "d", "verification_criteria": "c", "source_req_id": "x"}, FIELDS, {"x"})
    assert dup.errors == ["需求ID x 已经录入过"]


def test_parse_sheet_maps_columns_by_keyword():
    data = xlsx([row(), row(rid="OXY-SW-K1-Selftest-F-00013", desc="上电自检", crit="LED 亮 200 ms", cal="CAL2")], title_rows=1)
    rows, problems = reqsheet.parse_sheet(data, "reqs.xlsx", FIELDS)
    assert problems == [] and [r.row for r in rows] == [3, 4]
    v = rows[0].values
    assert v["asil"] == "QM" and v["cal"] == "CAL1"                            # "CAL信息安全等级" not taken by ASIL's "等级"
    assert v["dev_classification"] == "new" and v["verification_criteria"].startswith("1. 长按")
    assert rows[1].values["cal"] == "CAL2" and all(not r.check.errors for r in rows)


def test_parse_sheet_example_row_duplicates_and_empty_rows():
    data = xlsx([row(rid="产品英文名缩写-学科-平台/客户+项目名称-需求名-功能/非功能-5位数编号"),
                 [None] * 13,
                 row(), row(desc="重复的需求 ID"),
                 row(rid="OXY-old-00001")])
    rows, _ = reqsheet.parse_sheet(data, "r.xlsx", FIELDS, existing_ids={"OXY-old-00001"})
    assert len(rows) == 4                                                       # empty row skipped
    assert rows[0].example and "模板示例行" in rows[0].check.warnings[0]
    assert rows[1].check.errors == []
    assert any("已经录入过" in e for e in rows[2].check.errors)                # duplicate inside the sheet
    assert any("已经录入过" in e for e in rows[3].check.errors)                # already in the pipeline


def test_parse_sheet_rejects_xls_and_unknown_layout():
    assert "另存为 .xlsx" in reqsheet.parse_sheet(b"", "old.xls", FIELDS)[1][0]
    rows, problems = reqsheet.parse_sheet(xlsx([["a", "b"]], header=["foo", "bar"]), "x.xlsx", FIELDS)
    assert rows == [] and "没有找到表头" in problems[0]
    assert "无法读取表格" in reqsheet.parse_sheet(b"not a zip", "x.xlsx", FIELDS)[1][0]


def test_missing_required_column_reported():
    header = [h for h in HEADER if "Verification Criteria" not in h]
    rows, problems = reqsheet.parse_sheet(xlsx([row()[:11] + row()[12:]], header=header), "x.xlsx", FIELDS)
    assert any("验证准则" in p for p in problems) and any("验证准则必填" in e for e in rows[0].check.errors)


def test_home_override_of_fields(tmp_path):
    from orchestrator.config import Home
    (tmp_path / "req_fields.yaml").write_text("fields:\n  - {key: description, label: 说明, headers: [Desc], type: textarea, required: true}\n",
                                              encoding="utf-8")
    assert [f["label"] for f in reqsheet.load_fields(Home(tmp_path))] == ["说明"]
