#!/usr/bin/env python3
"""SRS -> 软件需求追溯矩阵 (AU-QR-R&D-056 template, .xlsx).

Reads the SRS Markdown and the 追溯清单 kept beside it (<SRS>_追溯清单.md), never the system requirement document again:
- each software requirement (需求ID, 标题) and its 覆盖需求 field from the SRS: system requirement IDs and, on a second
  line of the same cell, system architecture IDs (「系统需求：…<br>系统架构：…」); an SRS without that second line gets its
  覆盖系统架构 from the 追溯清单;
- the 追溯清单's tables that list every system requirement / system architecture element (an older SRS has them in an
  appendix, which is read when it is there):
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
from trace_common import (TBD, Row, add_revision, clear_revisions, col, coverage, field_of, fill_cover,  # noqa: E402
                          fill_sheet, find_ids, find_sheet, first_id, iter_tables, parse_requirements, plain, split_cover)

NA = re.compile(r"🔩|不适用|not applicable", re.I)
NO_SOURCE = re.compile(r"^NA\s*[（(]", re.I)          # 「NA（<为什么没有上游来源>）」 in a cover field


def parse_list(text: str, kind: str) -> list[dict]:
    """[{id, name, na, reason, listed}] from the appendix table whose first column is 「<kind> ID」 (kind: 系统需求 / 系统架构);
    listed is the raw 「软件需求」 cell (None when the table has no such column).
    Older SRS drafts put the name into the ID cell ("SR-01-001 制氧"): taken apart."""
    best: list[dict] = []
    for header, rows in iter_tables(text):
        if not header or not re.match(rf"^{kind}\s*ID", plain(header[0]), re.I):
            continue                                   # the first column only: other tables quote IDs in a column too
        k = 0
        nm = col(header, r"名称|name|标题|title")
        desc = col(header, r"内容|描述|description")
        st = col(header, r"状态|status")
        sw = col(header, r"软件需求|software")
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
            listed = plain(r[sw]) if sw is not None and sw < len(r) and sw != k else None
            out.append({"id": rid, "name": name or rest, "na": bool(NA.search(status)), "reason": status,
                        "listed": listed})
        if len(out) > len(best):
            best = out
    return best


def shape(ids: list[str]) -> re.Pattern | None:
    """A pattern for IDs that look like the listed ones (digits generalised): finds IDs the list is missing."""
    forms = {re.sub(r"\d+", lambda m: rf"\d{{{len(m.group(0))}}}", re.escape(i)) for i in ids}
    return re.compile(r"(?<![A-Za-z0-9_\-])(" + "|".join(sorted(forms)) + r")(?![A-Za-z0-9_\-])") if forms else None


def doc_identity(text: str) -> tuple[str, str]:
    """(title, latest version) of the SRS: the leading `# ` title and the last row of its 文档修订历史 table."""
    m = re.search(r"^#\s+(?!\d)(.+)$", text, flags=re.M)
    title = plain(m.group(1)) if m else ""
    version = ""
    for header, rows in iter_tables(text):
        k = col(header, r"^(版本|revision|version)")
        if k is not None and col(header, r"变更|说明|change") is not None and rows:
            version = plain(rows[-1][k]) if k < len(rows[-1]) else ""
            break
    return title, version


def pending_of(reqs) -> set[str]:
    """Requirements whose description or verification criteria still hold a TBD."""
    return {r.id for r in reqs if TBD.search(field_of(r, r"^(描述|description)") + field_of(r, r"^(验证标准|verification)"))}


def trace_list_of(srs: Path) -> Path | None:
    """The 追溯清单 kept next to an SRS (<SRS>_追溯清单.md): what the matrix needs and the document does not show."""
    p = srs.with_name(srs.stem + "_追溯清单.md")
    return p if p.is_file() else None


def split_cover_fields(reqs) -> None:
    """「覆盖需求」 may hold 系统需求 and 系统架构 on two lines: give each its own field."""
    for r in reqs:
        key = next((k for k in r.fields if re.match(r"覆盖需求|covered\s*req", k, re.I)), None)
        if key is None:
            continue
        system, arch = split_cover(r.fields[key])
        if arch:
            r.fields[key] = system
            r.fields.setdefault("覆盖系统架构", arch)


def merge_trace_list(reqs, text: str) -> list[str]:
    """Complete the SRS's requirements from the 追溯清单 (覆盖系统架构 when the document does not show it); returns
    what the two files disagree on."""
    split_cover_fields(reqs)
    listed = {r.id: r for r in parse_requirements(text)}
    split_cover_fields(listed.values())
    shows_arch = any(plain(field_of(r, r"系统架构")) for r in reqs)
    out = []
    for r in reqs:
        o = listed.pop(r.id, None)
        if o is None:
            out.append(f"{r.id} 不在追溯清单里")
            continue
        for key, val in o.fields.items():
            if re.match(r"覆盖需求", key):
                mine = field_of(r, r"^(覆盖需求|covered)")
                if plain(mine) and re.sub(r"\W", "", plain(mine)) != re.sub(r"\W", "", plain(val)):
                    out.append(f"{r.id} 的「覆盖需求」与追溯清单不一致：SRS 为 {plain(mine)}，清单为 {plain(val)}")
            if shows_arch and re.match(r"覆盖系统架构", key):
                mine = plain(field_of(r, r"系统架构"))
                if re.sub(r"\W", "", mine) != re.sub(r"\W", "", plain(val)):
                    out.append(f"{r.id} 的系统架构与追溯清单不一致：SRS 为 {mine or '空'}，清单为 {plain(val) or '空'}")
            if not any(k == key or k.startswith(key) for k in r.fields):
                r.fields[key] = val
    out += [f"追溯清单里的 {i} 在 SRS 里没有" for i in listed]
    return out


def build(srs: Path, template: Path, out: Path, project: str = "", version: str = "", subtitle: str = "",
          reset_history: bool = False) -> dict:
    import openpyxl
    text = srs.read_text(encoding="utf-8")
    reqs = parse_requirements(text)
    title, doc_version = doc_identity(text)
    pending = pending_of(reqs)
    split_cover_fields(reqs)
    side, side_notes = trace_list_of(srs), []
    if side and not parse_list(text, "系统需求"):     # the lists live beside the document, not in an appendix
        side_text = side.read_text(encoding="utf-8")
        side_notes = merge_trace_list(reqs, side_text)
        text = side_text
    sys_list, arch_list = parse_list(text, "系统需求"), parse_list(text, "系统架构")
    result = {"xlsx": out.as_posix(), "software_requirements": len(reqs), "warnings": side_notes}
    if not reqs:
        result["error"] = "SRS 里没有找到需求表（需要「需求ID」字段）"
        return result
    if not sys_list:
        result["error"] = ("没有系统需求清单（表头第一列为「系统需求 ID」）：应在 SRS 旁边的 "
                           f"{srs.stem}_追溯清单.md 里（旧文档在附录里）")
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
        req_ids = {r.id for r in reqs}
        fwd_rows, traced_left = [], 0
        for i in items:
            rights = [(r.id, r.title) for r in reqs if i["id"] in links[r.id]]
            if i["na"]:
                remark = f"{i['reason'] or '软件不适用'}（不计入统计）"
            else:
                open_ = [rid for rid, _ in rights if rid in pending]
                remark = (f"关联需求含待确认项：{'、'.join(open_)}" if open_ else "") if rights else "未追溯到软件需求"
                traced_left += bool(rights)
                if open_ and i["reason"].startswith("✅"):
                    shown = "、".join(open_[:5]) + (f" 等 {len(open_)} 条" if len(open_) > 5 else "")
                    result["warnings"].append(f"{i['id']} 在附录中标为 ✅，但关联需求含待确认项：{shown}")
            if not i["na"] and i.get("listed") is not None:   # the appendix column must mirror the cover fields
                listed = {x for x in re.split(r"[,，、;；\s]+", i["listed"]) if x in req_ids}
                linked = {rid for rid, _ in rights}
                if listed != linked:
                    diff = "；".join(s for s in (
                        "附录多列 " + "、".join(sorted(listed - linked)) if listed - linked else "",
                        "附录漏列 " + "、".join(sorted(linked - listed)) if linked - listed else "") if s)
                    result["warnings"].append(f"{i['id']} 附录「软件需求」列与各需求的「{field_name}」字段不一致：{diff}")
            fwd_rows.append(Row(i["id"], i["name"], rights, remark))
        # a requirement whose cover field says why it has no source (「NA（公司开发过程要求）」) is listed with that
        # reason and left out of the count, like the 🔩 items of the list
        no_src = {r.id: plain(field_of(r, cover_field)) for r in reqs
                  if not links[r.id] and NO_SOURCE.match(plain(field_of(r, cover_field)))}
        bwd_rows = [Row(r.id, r.title, [(s, names[s]) for s in links[r.id]],
                        "" if links[r.id] else (f"{no_src[r.id]}（不计入统计）" if r.id in no_src else f"未追溯到{what}"))
                    for r in reqs]
        traced_sw = sum(1 for r in reqs if links[r.id])
        counted_sw = len(reqs) - len(no_src)
        fwd, bwd = find_sheet(wb, *fwd_keys), find_sheet(wb, *bwd_keys)
        if fwd is None or bwd is None:
            result["warnings"].append(f"模板里没有找到{what}的正向 / 反向工作表")
            return None
        fill_sheet(fwd, fwd_rows, len(counted), counted_sw, traced_left)
        fill_sheet(bwd, bwd_rows, counted_sw, len(counted), traced_sw)
        return {"total": len(counted), "not_applicable": len(items) - len(counted), "traced": traced_left,
                "coverage": coverage(traced_left, len(counted)),
                "untraced": [i["id"] for i in counted if not any(i["id"] in links[r.id] for r in reqs)],
                "software_traced": traced_sw, "software_coverage": coverage(traced_sw, counted_sw),
                "software_no_source": sorted(no_src),
                "software_untraced": [r.id for r in reqs if not links[r.id] and r.id not in no_src]}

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
    found = fill_cover(wb, project or title, subtitle)
    if found:
        result["warnings"].append("模板封面 / 履历标题原写：" + "；".join(found) + "（已改为本项目）")
    if reset_history:
        result["history_cleared"] = clear_revisions(wb)
    add_revision(wb, version or doc_version or "V0.1")
    result["pending_requirements"] = len(pending)
    wb.save(out)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("srs", type=Path)
    ap.add_argument("--template", type=Path, required=True, help="AU-QR-R&D-056 软件需求追溯矩阵模板（.xlsx）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--project", default="", help="封面与履历上的项目 / 文档名（默认取 SRS 标题）")
    ap.add_argument("--version", default="", help="本次矩阵对应的文档版本（默认取 SRS 文档修订历史的最后一行）")
    ap.add_argument("--subtitle", default="", help="封面副标题，如「SRS V0.3 / 系统需求 V0.2 / 系统架构 V1.0」")
    ap.add_argument("--reset-history", action="store_true",
                    help="清空模板里已有的修订履历行（模板来自其他项目的矩阵时用）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    res = build(a.srs, a.template, a.out, a.project, a.version, a.subtitle, a.reset_history)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("error"):
        print(f"✖ {res['error']}")
    else:
        s = res["system_requirements"]
        print(f"追溯矩阵：{res['xlsx']}")
        print(f"系统需求 {s['total']} 条（另有软件不适用 {s['not_applicable']} 条），已追溯 {s['traced']}，覆盖率 {s['coverage']}%")
        print(f"软件需求 {res['software_requirements']} 条，追溯到系统需求 {s['software_traced']}，覆盖率 {s['software_coverage']}%"
              + (f"（另有无上游来源 {len(s['software_no_source'])} 条，不计入）" if s["software_no_source"] else ""))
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
