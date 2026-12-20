#!/usr/bin/env python3
"""SRS -> 软件需求追溯矩阵 (AU-QR-R&D-056 template, .xlsx).

Reads the SRS Markdown only (never the system requirement document again: the SRS already records every link):
- each software requirement (需求ID, 标题), its 覆盖需求 field (system requirement IDs) and its 覆盖系统架构 field;
- the appendix tables that list every system requirement / system architecture element:
    | 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |      (状态 🔩 / 软件不适用: listed, not counted)
    | 系统架构 ID | 系统架构名称 | 软件需求 | 状态 |      (only when a system architecture was given)
  Those tables are the full list; an ID in a 覆盖需求 field that the list does not have is reported.

Fills the four data sheets of the template: system requirements forward / backward, system architecture forward /
backward (with no system architecture list, those two say so and count 0). Keeps the cover, the template history
and the header rows; adds a line to the revision history.

Usage:
  python3 build_trace_matrix.py <srs.md> --template <056.xlsx> --out <矩阵.xlsx> [--json]
Exit code 2 when the SRS has no requirement tables or no system requirement list (the matrix would be empty).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_common import (Row, add_revision, col, coverage, field_of, fill_sheet, find_ids, find_sheet,  # noqa: E402
                          first_id, iter_tables, parse_requirements, plain)

NA = re.compile(r"🔩|不适用|not applicable", re.I)


def parse_list(text: str, kind: str) -> list[dict]:
    """[{id, name, na, reason}] from the appendix table whose first column is 「<kind> ID」 (kind: 系统需求 / 系统架构).
    Older SRS drafts put the name into the ID cell ("SR-01-001 制氧"): taken apart."""
    best: list[dict] = []
    for header, rows in iter_tables(text):
        if not header or not re.match(rf"^{kind}\s*ID", plain(header[0]), re.I):
            continue                                   # the first column only: other tables quote IDs in a column too
        k = 0
        nm = col(header, r"名称|name|标题|title")
        desc = col(header, r"内容|描述|description")
        st = col(header, r"状态|status")
        out, seen = [], set()
        for r in rows:
            if k >= len(r):
                continue
            rid, rest = first_id(r[k])
            if not rid or rid in seen or not re.search(r"\d", rid):
                continue
            seen.add(rid)
            name = (plain(r[nm]) if nm is not None and nm < len(r) and nm != k else "") or rest \
                or (plain(r[desc]) if desc is not None and desc < len(r) else "")
            status = plain(r[st]) if st is not None and st < len(r) else ""
            out.append({"id": rid, "name": name or rest, "na": bool(NA.search(status)), "reason": status})
        if len(out) > len(best):
            best = out
    return best


def shape(ids: list[str]) -> re.Pattern | None:
    """A pattern for IDs that look like the listed ones (digits generalised): finds IDs the list is missing."""
    forms = {re.sub(r"\d+", lambda m: rf"\d{{{len(m.group(0))}}}", re.escape(i)) for i in ids}
    return re.compile(r"(?<![A-Za-z0-9_\-])(" + "|".join(sorted(forms)) + r")(?![A-Za-z0-9_\-])") if forms else None


def build(srs: Path, template: Path, out: Path) -> dict:
    import openpyxl
    text = srs.read_text(encoding="utf-8")
    reqs = parse_requirements(text)
    sys_list, arch_list = parse_list(text, "系统需求"), parse_list(text, "系统架构")
    result = {"xlsx": out.as_posix(), "software_requirements": len(reqs), "warnings": []}
    if not reqs:
        result["error"] = "SRS 里没有找到需求表（需要「需求ID」字段）"
        return result
    if not sys_list:
        result["error"] = "SRS 附录没有系统需求清单（表头第一列为「系统需求 ID」）"
        return result
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(template, out)
    wb = openpyxl.load_workbook(out)

    def pair(items: list[dict], cover_field: str, fwd_keys: tuple[str, ...], bwd_keys: tuple[str, ...], what: str,
             field_name: str):
        ids = [i["id"] for i in items]
        names = {i["id"]: i["name"] for i in items}
        links = {r.id: find_ids(field_of(r, cover_field), ids) for r in reqs}
        rx = shape(ids)
        for r in reqs:                                   # IDs of this kind that the list does not have
            for m in (rx.findall(field_of(r, cover_field)) if rx else []):
                if m not in names:
                    result["warnings"].append(f"{r.id} 的「{field_name}」引用了附录清单里没有的{what} {m}")
        counted = [i for i in items if not i["na"]]
        fwd_rows, traced_left = [], 0
        for i in items:
            rights = [(r.id, r.title) for r in reqs if i["id"] in links[r.id]]
            if i["na"]:
                remark = f"{i['reason'] or '软件不适用'}（不计入统计）"
            else:
                remark = "" if rights else "未追溯到软件需求"
                traced_left += bool(rights)
            fwd_rows.append(Row(i["id"], i["name"], rights, remark))
        bwd_rows = [Row(r.id, r.title, [(s, names[s]) for s in links[r.id]],
                        "" if links[r.id] else f"未追溯到{what}") for r in reqs]
        traced_sw = sum(1 for r in reqs if links[r.id])
        fwd, bwd = find_sheet(wb, *fwd_keys), find_sheet(wb, *bwd_keys)
        if fwd is None or bwd is None:
            result["warnings"].append(f"模板里没有找到{what}的正向 / 反向工作表")
            return None
        fill_sheet(fwd, fwd_rows, len(counted), len(reqs), traced_left)
        fill_sheet(bwd, bwd_rows, len(reqs), len(counted), traced_sw)
        return {"total": len(counted), "not_applicable": len(items) - len(counted), "traced": traced_left,
                "coverage": coverage(traced_left, len(counted)),
                "untraced": [i["id"] for i in counted if not any(i["id"] in links[r.id] for r in reqs)],
                "software_traced": traced_sw, "software_coverage": coverage(traced_sw, len(reqs)),
                "software_untraced": [r.id for r in reqs if not links[r.id]]}

    result["system_requirements"] = pair(sys_list, r"覆盖需求|covered\s*req", ("系统需求正向",), ("系统需求反向",), "系统需求",
                                         "覆盖需求")
    if arch_list:
        result["system_architecture"] = pair(arch_list, r"覆盖系统架构|系统架构", ("系统架构正向",), ("系统架构反向",), "系统架构",
                                           "覆盖系统架构")
    else:
        # forward: system architecture elements (none) -> software requirements; backward: the other way round
        # (the backward page once said 软件需求数量 0 / 系统架构数量 26: demo-fw run, 2026-12-20)
        for keys, left, right in ((("系统架构正向",), 0, len(reqs)), (("系统架构反向",), len(reqs), 0)):
            ws = find_sheet(wb, *keys)
            if ws is not None:
                fill_sheet(ws, [Row("", "", [], "未提供系统架构，本页不适用")], left, right, 0)
        result["system_architecture"] = None
    add_revision(wb)
    wb.save(out)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("srs", type=Path)
    ap.add_argument("--template", type=Path, required=True, help="AU-QR-R&D-056 软件需求追溯矩阵模板（.xlsx）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    res = build(a.srs, a.template, a.out)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("error"):
        print(f"✖ {res['error']}")
    else:
        s = res["system_requirements"]
        print(f"追溯矩阵：{res['xlsx']}")
        print(f"系统需求 {s['total']} 条（另有软件不适用 {s['not_applicable']} 条），已追溯 {s['traced']}，覆盖率 {s['coverage']}%")
        print(f"软件需求 {res['software_requirements']} 条，追溯到系统需求 {s['software_traced']}，覆盖率 {s['software_coverage']}%")
        for k, label in (("untraced", "未追溯的系统需求"), ("software_untraced", "未追溯到系统需求的软件需求")):
            if s[k]:
                print(f"⚠ {label}：{'、'.join(s[k])}")
        a_ = res["system_architecture"]
        print("系统架构：未提供" if a_ is None else f"系统架构 {a_['total']} 项，已追溯 {a_['traced']}，覆盖率 {a_['coverage']}%")
        for w in res["warnings"]:
            print(f"⚠ {w}")
    return 2 if res.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
