"""Work item fields (config/req_fields.yaml for requirements, config/bug_fields.yaml for bugs), validation,
and parsing of uploaded requirement sheets."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from orchestrator.config import CODE_ROOT, Home

FIELD_FILES = {"requirement": "req_fields.yaml", "bug": "bug_fields.yaml"}
DEFAULT_FIELDS = CODE_ROOT / "config" / FIELD_FILES["requirement"]
ID_LABEL = {"requirement": "需求ID", "bug": "问题ID"}
OWN_KEYS = ("source_req_id", "description", "verification_criteria")    # mapped to the requirement's own fields
TEMPLATE_EXAMPLE_MARKERS = ("产品英文名缩写", "5位数编号", "示例行")      # example rows (company / generated template)


def load_fields(home: Home | None = None, kind: str = "requirement") -> list[dict[str, Any]]:
    """Field definitions of a work item kind; a file of the same name in the working directory overrides them."""
    name = FIELD_FILES[kind]
    path = home.root / name if home and (home.root / name).exists() else CODE_ROOT / "config" / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))["fields"]


def _norm(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def visible(f: dict[str, Any], values: dict[str, str]) -> bool:
    cond = f.get("show_if") or {}
    return all(values.get(k, "") in allowed for k, allowed in cond.items())


def criteria_lines(text: str) -> list[str]:
    """One criterion per line; leading numbering like '1.' / '1、' / '-' is dropped."""
    out = []
    for line in str(text or "").splitlines():
        line = re.sub(r"^\s*(?:\d+[.、)）]|[-*•])\s*", "", line).strip()
        if line:
            out.append(line)
    return out


@dataclass
class Check:
    errors: list[str] = field(default_factory=list)       # block submission
    warnings: list[str] = field(default_factory=list)     # shown, do not block


def validate(values: dict[str, str], fields: list[dict[str, Any]], existing_ids: set[str] = frozenset(),
             kind: str = "requirement") -> Check:
    c = Check()
    for f in fields:
        if f["type"] == "attachments":                  # files: checked by Store.check_attachments
            continue
        v = str(values.get(f["key"], "") or "").strip()
        shown = visible(f, values)
        if f.get("required") and shown and not v:
            c.errors.append(f"{f['label']}必填")
        if not v:
            continue
        if f["type"] == "select" and v not in f.get("options", []):
            msg = f"{f['label']}「{v}」不在可选值中"
            (c.warnings if f.get("options_draft") else c.errors).append(msg + ("（选项待按模板校正）" if f.get("options_draft") else ""))
        if f.get("pattern") and not re.match(f["pattern"], v):
            c.warnings.append(f"{f['label']}格式与模板约定不符：{f.get('hint', '')}")
        if not shown:
            c.warnings.append(f"{f['label']}只在{'/'.join(sum((list(a) for a in f['show_if'].values()), []))}时填写，已忽略")
    if "verification_criteria" in {f["key"] for f in fields} and values.get("verification_criteria") \
            and not criteria_lines(values["verification_criteria"]):
        c.errors.append("验证准则至少一条")
    rid = str(values.get("source_req_id", "") or "").strip()
    if rid and rid in existing_ids:
        c.errors.append(f"{ID_LABEL[kind]} {rid} 已经录入过")
    return c


def title_from(description: str, limit: int = 40) -> str:
    first = re.split(r"[。；;\n]|\.\s", description.strip(), maxsplit=1)[0].strip()
    return first if len(first) <= limit else first[: limit - 1] + "…"


def to_requirement(values: dict[str, str], fields: list[dict[str, Any]], title: str = "",
                   kind: str = "requirement") -> dict[str, Any]:
    """Keyword arguments for Store.create (project and attachments are added by the caller).

    A bug without explicit verification criteria gets them from its reproduction steps and expected result.
    """
    desc = str(values.get("description", "")).strip()
    attrs = {f["key"]: str(values.get(f["key"], "")).strip() for f in fields
             if f["key"] not in OWN_KEYS and f["type"] != "attachments" and visible(f, values)
             and str(values.get(f["key"], "")).strip()}
    criteria = criteria_lines(values.get("verification_criteria", ""))
    if kind == "bug" and not criteria:
        criteria = ["按复现步骤操作，问题不再出现" if attrs.get("steps") else "问题现象不再出现"]
        if attrs.get("expected"):
            criteria.append("结果符合期望：" + " ".join(attrs["expected"].split()))
    return {"title": title.strip() or title_from(desc), "description": desc, "acceptance_criteria": criteria,
            "source_req_id": str(values.get("source_req_id", "")).strip(), "attributes": attrs, "kind": kind}


def attribute_labels(fields: list[dict[str, Any]]) -> dict[str, str]:
    return {f["key"]: f["label"] for f in fields}


# ------------------------------------------------------------------ uploaded sheets

@dataclass
class SheetRow:
    row: int                                   # 1-based row number in the sheet
    values: dict[str, str]
    check: Check
    example: bool = False                      # the template's example row: skipped by default


def _match_columns(header: list[Any], fields: list[dict[str, Any]]) -> dict[int, str]:
    """Column index -> field key. Each column goes to the field whose keyword match is longest; each field once."""
    scored = []
    for col, text in enumerate(header):
        h = _norm(text)
        if not h:
            continue
        for f in fields:
            best = max((len(_norm(k)) for k in f.get("headers", []) if _norm(k) and _norm(k) in h), default=0)
            if best:
                scored.append((best, col, f["key"]))
    mapping: dict[int, str] = {}
    used: set[str] = set()
    for _, col, key in sorted(scored, reverse=True):
        if col not in mapping and key not in used:
            mapping[col] = key
            used.add(key)
    return mapping


def parse_sheet(data: bytes, filename: str, fields: list[dict[str, Any]],
                existing_ids: set[str] = frozenset(), kind: str = "requirement") -> tuple[list[SheetRow], list[str]]:
    """Rows of the first sheet that has a recognisable header row, plus sheet-level problems."""
    if filename.lower().endswith(".xls"):
        return [], ["不支持旧版 .xls 格式，请在 Excel 里另存为 .xlsx 后再上传"]
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:                     # not an xlsx, corrupt file, ...
        return [], [f"无法读取表格：{type(e).__name__}: {e}"]
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        for hi, header in enumerate(rows[:15]):
            mapping = _match_columns(list(header), fields)
            if len(mapping) >= 3 and "description" in mapping.values():
                return _rows(rows, hi, mapping, fields, existing_ids, kind), _missing(mapping, fields)
    desc = next((f["label"] for f in fields if f["key"] == "description"), "描述")
    return [], [f"没有找到表头（至少要能识别出“{desc}”和另外两列）"]


def header_match(data: bytes, fields: list[dict[str, Any]]) -> int:
    """How many columns of the best header row match these fields (used to tell a requirement sheet from a bug
    sheet when the user picked the wrong kind)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        return 0
    best = 0
    for ws in wb.worksheets:
        for header in list(ws.iter_rows(values_only=True))[:15]:
            best = max(best, len(_match_columns(list(header), fields)))
    return best


def template_xlsx(fields: list[dict[str, Any]], kind: str = "requirement") -> bytes:
    """An empty sheet for this kind: one column per field (header "English / 中文" on two lines, recognised by
    parse_sheet),
    drop-down lists for select fields, and one example row that is not imported."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "问题" if kind == "bug" else "需求"
    lists = wb.create_sheet("选项")
    cols = [f for f in fields if f["type"] != "attachments"]
    example = EXAMPLE_ROWS.get(kind, {})
    for i, f in enumerate(cols, start=1):
        eng = next((h for h in f.get("headers", []) if h.isascii()), "")
        c = ws.cell(row=1, column=i, value=(f"{eng}\n{f['label']}" if eng else f["label"])
                    + (" *" if f.get("required") else ""))
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = 40 if f["type"] == "textarea" else 18
        ws.cell(row=2, column=i, value=example.get(f["key"], "")).alignment = Alignment(wrap_text=True, vertical="top")
        if f["type"] == "select" and f.get("options"):
            for r, opt in enumerate(f["options"], start=1):
                lists.cell(row=r, column=i, value=opt)
            letter = get_column_letter(i)
            dv = DataValidation(type="list", formula1=f"=选项!${letter}$1:${letter}${len(f['options'])}",
                                allow_blank=True, showErrorMessage=not f.get("options_draft"))
            dv.add(f"{letter}3:{letter}1000")
            ws.add_data_validation(dv)
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = "A2"
    lists.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


EXAMPLE_ROWS = {
    "bug": {"source_req_id": "JIRA-1234（示例行，不导入）", "severity": "一般 Major", "priority": "中Medium",
            "found_phase": "系统测试", "reproducibility": "必现", "found_version": "V1.2.0",
            "description": "长按按键 3 秒后 LED 不熄灭", "steps": "1. 上电\n2. 长按按键 3 秒", "expected": "LED 熄灭",
            "asil": "QM"},
    "requirement": {"source_req_id": "XXX-SW-K1-Demo-F-00001（示例行，不导入）", "type": "功能需求",
                    "description": "长按按键 2 秒熄灭 LED", "asil": "QM", "verification_criteria": "长按 2 秒熄灭\n短按不变"},
}


def _missing(mapping: dict[int, str], fields: list[dict[str, Any]]) -> list[str]:
    found = set(mapping.values())
    return [f"表格里没有“{f['label']}”列" for f in fields if f.get("required") and f["key"] not in found]


def _rows(rows, hi, mapping, fields, existing_ids, kind="requirement") -> list[SheetRow]:
    out, seen = [], set(existing_ids)
    for i, raw in enumerate(rows[hi + 1:], start=hi + 2):
        values = {key: ("" if raw[col] is None else str(raw[col]).strip()) for col, key in mapping.items() if col < len(raw)}
        if not any(values.values()):
            continue
        example = any(m in values.get("source_req_id", "") for m in TEMPLATE_EXAMPLE_MARKERS)
        check = validate(values, fields, seen, kind)
        if example:
            check.warnings.insert(0, "模板示例行，默认不导入")
        rid = values.get("source_req_id", "")
        if rid and not example:
            seen.add(rid)                      # duplicates inside the same sheet
        out.append(SheetRow(i, values, check, example))
    return out
