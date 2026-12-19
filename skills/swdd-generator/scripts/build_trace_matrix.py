#!/usr/bin/env python3
"""SWDD -> 软件详细设计追溯矩阵 (AU-QR-R&D-042 template, .xlsx): architecture components <-> detailed design units.

One matrix for every module under the SWDD root (each module folder holds one
`*_Software_Detailed_Design_Document*.md`); rebuild it whenever a module's SWDD changes.
- units: §2.4.2 Component Overview Table (Unit ID | Unit name) of every SWDD;
- which SAD component each unit belongs to: the §3.3 table
    | SAD Component ID | SAD Component Name | Unit ID | Unit Name |
  (one row per unit; a 【TBD】 component means not traced);
- all architecture components: the SAD component table (--sad, Markdown). A component without any unit shows up
  as untraced (its detailed design has not been written yet). Without a SAD Markdown, the components named in the
  §3.3 tables are used.

Usage:
  python3 build_trace_matrix.py --swdd-root <swdd 根目录> [--sad <sad.md>] --template <042.xlsx> --out <矩阵.xlsx> [--json]
Exit code 2 when no SWDD with units was found.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_common import (TBD, Row, add_revision, col, coverage, find_sheet, fill_sheet, iter_tables,  # noqa: E402
                          parse_components, plain)


def swdd_files(root: Path) -> list[Path]:
    return sorted(p for p in root.glob("*/*.md")
                  if "software_detailed_design" in p.name.lower() and not p.name.lower().endswith(".rendered.md"))


def parse_units(text: str) -> list[tuple[str, str]]:
    """(Unit ID, unit name) from the §2.4.2 table (the first one with Unit ID and Unit name, not the §3.3 table)."""
    for header, rows in iter_tables(text):
        ui, ni = col(header, r"^unit\s*id"), col(header, r"^unit\s*name")
        if ui is None or ni is None or col(header, r"sad\s*component") is not None:
            continue
        return [(plain(r[ui]), plain(r[ni])) for r in rows if max(ui, ni) < len(r) and plain(r[ui])]
    return []


def parse_mapping(text: str) -> list[tuple[str, str, str]]:
    """(SAD component ID, component name, Unit ID) from the §3.3 table."""
    for header, rows in iter_tables(text):
        ci, ui = col(header, r"sad\s*component\s*id|架构组件\s*ID"), col(header, r"^unit\s*id")
        if ci is None or ui is None:
            continue
        cn = col(header, r"sad\s*component\s*name|架构组件名")
        return [(plain(r[ci]), plain(r[cn]) if cn is not None and cn < len(r) else "", plain(r[ui]))
                for r in rows if max(ci, ui) < len(r)]
    return []


def build(root: Path, sad: Path | None, template: Path, out: Path) -> dict:
    import openpyxl
    result = {"xlsx": out.as_posix(), "warnings": [], "modules": []}
    units: list[tuple[str, str, str]] = []                 # (unit id, name, module)
    unit_comp: dict[str, tuple[str, str]] = {}             # unit id -> (component id, name)
    for md in swdd_files(root):
        text = md.read_text(encoding="utf-8", errors="replace")
        us = parse_units(text)
        if not us:
            result["warnings"].append(f"{md.name}：没有找到 §2.4.2 单元表")
            continue
        result["modules"].append(md.parent.name)
        units += [(u, n, md.parent.name) for u, n in us]
        mapping = parse_mapping(text)
        if not mapping:
            result["warnings"].append(f"{md.parent.name}：§3.3 没有 SAD 组件对应表")
        for cid, cname, uid in mapping:
            if cid and not TBD.search(cid) and uid:
                unit_comp[uid] = (cid, cname)
    if not units:
        result["error"] = f"{root.as_posix()} 下没有找到带单元表的 SWDD"
        return result

    comps: list[tuple[str, str]] = []
    if sad and sad.suffix.lower() == ".md" and sad.is_file():
        comps = [(c["id"], c["name"]) for c in parse_components(sad.read_text(encoding="utf-8"))]
        if not comps:
            result["warnings"].append("SAD 里没有找到组件定义表，架构组件取自各 SWDD 的 §3.3")
    known = {c for c, _ in comps}
    for cid, cname in unit_comp.values():
        if cid not in known:
            if comps:
                result["warnings"].append(f"§3.3 引用的组件 {cid} 不在 SAD 组件定义表中")
            comps.append((cid, cname))
            known.add(cid)
    cname = dict(comps)

    fwd_rows, traced_comp = [], 0
    for cid, name in comps:
        rights = [(u, n) for u, n, _ in units if unit_comp.get(u, ("",))[0] == cid]
        traced_comp += bool(rights)
        fwd_rows.append(Row(cid, name, rights, "" if rights else "尚无详细设计单元"))
    bwd_rows, traced_unit = [], 0
    for u, n, mod in units:
        c = unit_comp.get(u)
        traced_unit += bool(c)
        bwd_rows.append(Row(u, n, [(c[0], cname.get(c[0]) or c[1])] if c else [],
                            "" if c else f"未对应到 SAD 组件（模块 {mod}）"))

    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(template, out)
    wb = openpyxl.load_workbook(out)
    fwd, bwd = find_sheet(wb, "正向"), find_sheet(wb, "反向")
    if fwd is None or bwd is None:
        result["error"] = "模板里没有「正向」/「反向」工作表"
        return result
    fill_sheet(fwd, fwd_rows, len(comps), len(units), traced_comp)
    fill_sheet(bwd, bwd_rows, len(units), len(comps), traced_unit)
    add_revision(wb)
    wb.save(out)
    result.update({"components": len(comps), "components_traced": traced_comp,
                   "component_coverage": coverage(traced_comp, len(comps)),
                   "components_untraced": [c for c, _ in comps if not any(unit_comp.get(u, ("",))[0] == c for u, _, _ in units)],
                   "units": len(units), "units_traced": traced_unit, "unit_coverage": coverage(traced_unit, len(units)),
                   "units_untraced": [u for u, _, _ in units if u not in unit_comp]})
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--swdd-root", type=Path, required=True, help="SWDD 根目录：每个模块一个子目录")
    ap.add_argument("--sad", type=Path, default=None, help="SAD Markdown：全部架构组件（可选）")
    ap.add_argument("--template", type=Path, required=True, help="AU-QR-R&D-042 软件详细设计追溯矩阵模板（.xlsx）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    res = build(a.swdd_root, a.sad, a.template, a.out)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("error"):
        print(f"✖ {res['error']}")
    else:
        print(f"追溯矩阵：{res['xlsx']}（模块：{'、'.join(res['modules'])}）")
        print(f"架构组件 {res['components']} 个，已有详设 {res['components_traced']}，覆盖率 {res['component_coverage']}%")
        print(f"详设单元 {res['units']} 个，已对应组件 {res['units_traced']}，覆盖率 {res['unit_coverage']}%")
        for k, label in (("components_untraced", "尚无详设的组件"), ("units_untraced", "未对应到组件的单元")):
            if res[k]:
                print(f"⚠ {label}：{'、'.join(res[k][:40])}{' …' if len(res[k]) > 40 else ''}")
        for w in res["warnings"]:
            print(f"⚠ {w}")
    return 2 if res.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
