#!/usr/bin/env python3
"""SAD -> 软件架构设计追溯矩阵 (AU-QR-R&D-044 template, .xlsx): software requirements <-> architecture components.

Reads:
- the SAD component table (7.2.3: 组件ID | 组件名/实现模块 | … | 实现需求 | …) — the components, their names, and the
  requirements each one implements (ranges such as `X_001~007` are expanded);
- the SAD's closing trace table (需求 ID | 标题 | 实现组件ID | …) — the requirement side, every requirement listed;
- optionally the SRS Markdown (--srs): the full requirement list and titles; a requirement the SAD never mentions
  shows up as untraced instead of being missed.
A requirement is linked to a component when either table says so.

Components whose 实现需求 cell gives a reason instead of IDs (enabling components: facades, OS adaptation, buses)
are listed with that reason and not counted; a 【TBD】 cell counts as not traced.

Usage:
  python3 build_trace_matrix.py --sad <sad.md> [--srs <srs.md>] --template <044.xlsx> --out <矩阵.xlsx> [--json]
Exit code 2 when the SAD has no component table or no requirement could be found.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_common import (NONE_TOKENS, TBD, Row, add_revision, col, coverage, find_ids, find_sheet,  # noqa: E402
                          fill_sheet, iter_tables, parse_components, parse_requirements, plain)


def parse_trace_table(text: str) -> list[dict]:
    """[{id, title, comps}] from the closing trace table (a 需求 ID column and a 实现组件 column)."""
    for header, rows in iter_tables(text):
        ri, ci = col(header, r"需求\s*ID|req"), col(header, r"实现组件|组件\s*ID|component")
        if ri is None or ci is None or ri == ci:
            continue
        ti = col(header, r"标题|名称|title")
        out = []
        for r in rows:
            if max(ri, ci) >= len(r):
                continue
            rid = plain(r[ri])
            if rid and re.search(r"\d", rid):
                out.append({"id": rid, "title": plain(r[ti]) if ti is not None and ti < len(r) else "", "comps": r[ci]})
        if out:
            return out
    return []


def allocation(comps, trace, req_ids):
    """Only explicit component allocations contribute to coverage in 044 and the gate."""
    comp_ids = [c["id"] for c in comps]
    links: dict[str, set[str]] = {c: set() for c in comp_ids}       # component -> requirements
    for c in comps:
        links[c["id"]] |= set(find_ids(c["impl"], req_ids))
    unknown = set()
    for t in trace:
        if t["id"] not in req_ids:
            continue
        for c in find_ids(t["comps"], comp_ids):
            links[c].add(t["id"])
        tokens = re.findall(r"(?<![A-Za-z0-9_.-])[A-Z][A-Za-z0-9_.]*(?:-[A-Za-z0-9_.]+)+", plain(t["comps"]))
        unknown.update(tok for tok in tokens if tok not in comp_ids)
    return links, sorted(unknown)


def build(sad: Path, srs: Path | None, template: Path, out: Path) -> dict:
    import openpyxl
    text = sad.read_text(encoding="utf-8")
    comps = parse_components(text)
    trace = parse_trace_table(text)
    result = {"xlsx": out.as_posix(), "warnings": []}
    if not comps:
        result["error"] = "SAD 里没有找到组件定义表（表头要有「组件ID」和「实现需求」两列）"
        return result
    reqs: list[tuple[str, str]] = []
    if srs and srs.suffix.lower() == ".md" and srs.is_file():
        reqs = [(r.id, r.title) for r in parse_requirements(srs.read_text(encoding="utf-8"))]
        if not reqs:
            result["error"] = "提供的 SRS 未解析出需求，不能用 SAD 代替分母"
            return result
    titles = {t["id"]: t["title"] for t in trace}
    if reqs:
        reqs = [(i, t or titles.get(i, "")) for i, t in reqs]
        known = {i for i, _ in reqs}
        extra = [t["id"] for t in trace if t["id"] not in known]
        if extra:
            result["warnings"].append(f"SAD 追溯表里有 SRS 没有的需求：{'、'.join(extra)}")
    else:
        reqs = [(t["id"], t["title"]) for t in trace]
    if not reqs:
        result["error"] = "没有找到软件需求：SAD 缺少文末追溯表，也没有给出 SRS Markdown（--srs）"
        return result

    req_ids = [i for i, _ in reqs]
    comp_ids = [c["id"] for c in comps]
    links, unknown = allocation(comps, trace, req_ids)
    if unknown:
        result["warnings"].append(f"追溯表里的组件不在组件定义表中：{'、'.join(unknown)}")
    enabling, tbd = {}, []
    for c in comps:
        if links[c["id"]]:
            continue
        raw = plain(c["impl"])
        if TBD.search(raw):
            tbd.append(c["id"])
        elif raw and raw.lower() not in NONE_TOKENS:
            enabling[c["id"]] = raw.strip("（）()")
    counted = [c for c in comps if c["id"] not in enabling]
    names = {c["id"]: c["name"] for c in comps}
    title = dict(reqs)

    fwd_rows, traced_req = [], 0
    for rid, rt in reqs:
        rights = [(c, names[c]) for c in comp_ids if rid in links[c]]
        traced_req += bool(rights)
        fwd_rows.append(Row(rid, rt, rights, "" if rights else "未分配到组件"))
    bwd_rows, traced_comp = [], 0
    for c in comps:
        rights = [(r, title[r]) for r in req_ids if r in links[c["id"]]]
        if c["id"] in enabling:
            remark = f"使能组件，不直接实现需求：{enabling[c['id']]}（不计入统计）"
        elif rights:
            remark, traced_comp = "", traced_comp + 1
        else:
            remark = "实现需求待补充" if c["id"] in tbd else "未追溯到软件需求"
        bwd_rows.append(Row(c["id"], c["name"], rights, remark))

    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(template, out)
    wb = openpyxl.load_workbook(out)
    fwd, bwd = find_sheet(wb, "正向"), find_sheet(wb, "反向")
    if fwd is None or bwd is None:
        result["error"] = "模板里没有「正向」/「反向」工作表"
        return result
    fill_sheet(fwd, fwd_rows, len(reqs), len(counted), traced_req)
    fill_sheet(bwd, bwd_rows, len(counted), len(reqs), traced_comp)
    add_revision(wb)
    wb.save(out)
    result.update({
        "software_requirements": len(reqs), "requirements_traced": traced_req,
        "requirement_coverage": coverage(traced_req, len(reqs)),
        "requirements_untraced": [r for r in req_ids if not any(r in links[c] for c in comp_ids)],
        "components": len(counted), "enabling_components": sorted(enabling), "components_traced": traced_comp,
        "component_coverage": coverage(traced_comp, len(counted)),
        "components_untraced": [c["id"] for c in counted if not links[c["id"]]]})
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sad", type=Path, required=True)
    ap.add_argument("--srs", type=Path, default=None, help="SRS Markdown：完整的需求清单（可选）")
    ap.add_argument("--template", type=Path, required=True, help="AU-QR-R&D-044 软件架构设计追溯矩阵模板（.xlsx）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    res = build(a.sad, a.srs, a.template, a.out)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("error"):
        print(f"✖ {res['error']}")
    else:
        print(f"追溯矩阵：{res['xlsx']}")
        print(f"软件需求 {res['software_requirements']} 条，已分配到组件 {res['requirements_traced']}，"
              f"覆盖率 {res['requirement_coverage']}%")
        print(f"组件 {res['components']} 个（另有使能组件 {len(res['enabling_components'])} 个），"
              f"已追溯 {res['components_traced']}，覆盖率 {res['component_coverage']}%")
        for k, label in (("requirements_untraced", "未分配到组件的需求"), ("components_untraced", "未追溯到需求的组件")):
            if res[k]:
                print(f"⚠ {label}：{'、'.join(res[k])}")
        for w in res["warnings"]:
            print(f"⚠ {w}")
    return 2 if res.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
