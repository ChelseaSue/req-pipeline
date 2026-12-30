#!/usr/bin/env python3
"""Verify traceability between the SRS, the SAD, and (optionally) the code that implements them.

Why: the hard requirement is that the architecture be fully traceable to the SRS. But "traceable"
has three directions, and checking only one of them lets real holes ship:

  forward  (--srs --sad, always on)
      Every SRS requirement must be realized somewhere in the SAD. Catches: requirements the
      architecture forgot.

  reverse  (--reverse)
      Every component the SAD defines should realize at least one requirement. Catches: components
      that exist for no stated reason, and components whose "实现需求" cell is still 【TBD】 — i.e.
      the requirement side was never written. A component nobody asked for is as much a defect as a
      requirement nobody implemented; forward-only checking reports 100% coverage either way.

  drift    (--code-root)
      Only when the user asks for a reconciliation with existing code (workflow step 4.5).
      Every component in the SAD should exist in the code, and every module in the code should
      appear in the SAD. Catches: the brownfield case where a SAD is written from the SRS alone and
      never reconciled against a codebase that already exists, so the document is wrong the day it
      ships.

By default requirement IDs match the configuration management guide's `<product>-SWRD-<project>-<module>-00001`
and the older `<PREFIX>_SRS_<MODULE>_<NNN>` (`HOD_SRS_O2_001`, `OXY_SRS_O2_001`, ...). Override with
--pattern only if the SRS uses a wholly different scheme.

  numbering (always on)
      The items the traceability matrices point at carry IDs by the configuration management guide
      (<product>-SWAD-<project>-<component or SYS>-00001, item_ids.py; no CodeBeamer): components, interfaces
      (接口ID column), dynamic behaviour, resources, performance (end of the heading). A missing ID is a warning
      (an older SAD may have none); the same ID on two items fails.

Usage:
  python3 trace_check.py --srs <srs.md> --sad <sad.md>
  python3 trace_check.py --srs <srs.md> --sad <sad.md> --reverse
  python3 trace_check.py --srs <srs.md> --sad <sad.md> --reverse --code-root <src/>
  python3 trace_check.py --srs <srs.md> --sad <sad.md> --json
"""
import argparse
import json
import os
import re
import sys
from pathlib import PurePath

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_trace_matrix import allocation, parse_trace_table
from trace_common import parse_components, parse_requirements
import item_ids  # noqa: E402  the configuration management guide's ID scheme

REQ_DEFAULT = item_ids.pattern("SWRD") + r"|[A-Z0-9]+_SRS_[A-Z0-9]+_[0-9]+"
ITEM_ID = re.compile(item_ids.pattern("SWAD") + "|" + item_ids.LEGACY_SWAD)  # an older SAD keeps its IDs
# headings that must carry an ID (the anchors the integration test traces to): dynamic behaviour, resources,
# performance
NUMBERED = [("动态行为", re.compile(r"软件运行模式|软件功能模式|software (operating|functional) modes?", re.I)),
            ("资源消耗", re.compile(r"^共享资源|共享资源保护|^内存消耗|shared resources?|memory consumption", re.I)),
            ("性能需求", re.compile(r"进程识别|时基识别|^中断$|^循环任务|最坏.*负载|预估负载|^内存大小|processes identification|"
                                r"timing bases|^interrupts$|cyclic tasks|worst case cpu load|memory size", re.I))]


SEQUENCES = re.compile(r"^(软件)?(时序(管理|设计|描述)|动态(行为|架构|视图|设计))|^sequence management|^dynamic (behaviou?r|architecture|view)", re.I)


def check_numbering(text):
    """(missing, duplicated): items without their number, numbers used for two different items."""
    missing, seen, dup = [], {}, []
    seq_level, table = 0, None                       # inside 时序管理, whatever number the template gives it
    lines = text.splitlines()
    for k, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(\d+(?:\.\d+)*)?\s*(.*)$", line.strip())
        if m:
            level, num, title = len(m.group(1)), m.group(2) or "", m.group(3).strip()
            if seq_level and level <= seq_level:
                seq_level = 0
            ids = ITEM_ID.findall(title)
            plain = ITEM_ID.sub("", title).strip()
            for i in ids:
                if i in seen and seen[i] != plain:
                    dup.append(f"{i}（{seen[i]} / {plain}）")
                seen.setdefault(i, plain)
            want = next((kind for kind, rx in NUMBERED if rx.search(plain)), None)
            if seq_level and num and not re.search(r"^时序图|sequence diagrams?$", plain, re.I):
                want = "动态行为"                     # every sequence (not the 时序图 container)
            if not seq_level and SEQUENCES.search(plain):
                seq_level = level
            if want and not ids:
                missing.append(f"{num} {plain}（{want}，缺 SWAD 编号）")
            continue
        nxt = lines[k + 1].strip() if k + 1 < len(lines) else ""
        is_header = line.strip().startswith("|") and re.match(r"^\|[\s\-:|]+\|$", nxt)
        if is_header:
            head = [c.strip() for c in line.strip().strip("|").split("|")]
            id_col = next((i for i, h in enumerate(head) if re.match(r"(?i)^(接口\s*ID|interface\s*id)$", h)), None)
            name_col = next((i for i, h in enumerate(head) if i != id_col and re.search(r"服务名|接口名|^接口$|service|name", h, re.I)), None)
            table = (id_col, name_col) if id_col is not None else None
            if re.search(r"原型|签名|prototype|signature", line, re.I) and id_col is None:
                missing.append("接口表缺「接口ID」列：" + line.strip()[:60])
            continue
        if table and line.strip().startswith("|") and not re.match(r"^\|[\s\-:|]+\|$", line.strip()):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            iid = cells[table[0]] if table[0] < len(cells) else ""
            if ITEM_ID.fullmatch(iid):               # the same interface may be listed in 接口设计 and its component's section
                name = re.sub(r"[`*\s]|\(.*", "", cells[table[1]]) if table[1] is not None and table[1] < len(cells) else ""
                if iid in seen and name and seen[iid] and seen[iid] != name:
                    dup.append(f"{iid}（{seen[iid]} / {name}）")
                seen.setdefault(iid, name)
        elif not line.strip().startswith("|"):
            table = None
    return missing, dup
SYSREQ = r"SR-[0-9]{2}-[0-9]{3}"
SRC_EXT = (".c", ".h", ".cpp", ".hpp", ".cc", ".py", ".rs", ".java")

TBD = re.compile(r"TBD|待补充|待定|预留", re.I)
NONE_TOKENS = {"—", "-", "–", "无", "none", "n/a", "na", ""}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def ids(text, pattern):
    seen, out = set(), []
    for m in re.findall(pattern, text):
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


# ---------------------------------------------------------------- code drift
def module_tokens(comp):
    """Identifiers that could name this component's directory in the codebase.

    Takes backtick-quoted names from the component-name cell — that is where a SAD names its
    implementing module (e.g. `APP_O2`) — plus the component ID with any `C-` style prefix removed.
    """
    toks = set(re.findall(r"`([^`]+)`", comp["name"]))
    cid = comp["id"]
    toks.add(cid)
    if "-" in cid:
        toks.add(cid.split("-", 1)[1])
    return {t.strip().lower() for t in toks if t.strip()}


def code_modules(root, exclude=()):
    """Directory name -> relative path, for every directory that actually contains source files."""
    mods = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        rel = os.path.relpath(dirpath, root)
        # match exclusions against whole path segments — a substring test would let "OS" swallow
        # "Service/OSIF", which is exactly the kind of silent over-exclusion that hides drift.
        # Split with PurePath, not by normalising backslashes: on POSIX a backslash is a legal
        # filename character, so a directory named "weird\name" must stay ONE segment there while
        # "Service\OSIF" must be TWO on Windows. PurePath applies the right rule per platform.
        segs = {s.lower() for s in PurePath(rel).parts}
        if rel == "." or any(x.lower() in segs for x in exclude):
            continue
        if any(f.lower().endswith(SRC_EXT) for f in filenames):
            mods.setdefault(os.path.basename(dirpath).lower(), rel)
    return mods


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srs", required=True, help="SRS markdown (source of requirement IDs)")
    ap.add_argument("--sad", required=True, help="SAD markdown (must reference every SRS req)")
    ap.add_argument("--pattern", default=REQ_DEFAULT, help=f"requirement-ID regex (default: {REQ_DEFAULT})")
    ap.add_argument("--reverse", action="store_true",
                    help="also flag SAD components that realize no requirement (orphan components)")
    ap.add_argument("--code-root", help="also compare the SAD's component list against this code tree")
    ap.add_argument("--code-exclude", default="",
                    help="逗号分隔的路径片段：从漂移比对中排除厂商/生成代码目录"
                         "（如 StaticCode,generate,third_party）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    srs_text, sad_text = read(args.srs), read(args.sad)
    from collections import Counter
    parsed = parse_requirements(srs_text, keep_duplicates=True)
    defined = [r.id for r in parsed]
    if not defined and args.pattern != REQ_DEFAULT:
        defined = ids(srs_text, args.pattern)
    duplicates = [rid for rid, count in Counter(defined).items() if count > 1]
    srs_reqs = list(dict.fromkeys(defined))
    comps = parse_components(sad_text)
    trace = parse_trace_table(sad_text)
    links, unknown = allocation(comps, trace, srs_reqs)
    sad_refs = set().union(*links.values())
    extra = {t["id"] for t in trace} - set(srs_reqs)
    for c in comps:
        extra.update(set(ids(c["impl"], args.pattern)) - set(srs_reqs))
        c.update(implements=links[c["id"]], raw_impl=c["impl"])
    errors = []
    if not srs_reqs:
        errors.append("SRS 未解析到需求定义，覆盖率不可评估")
    if not comps:
        errors.append("未找到组件定义表，无法核实分配")
    if duplicates:
        errors.append(f"需求 ID 重复：{duplicates}")
    if extra or unknown:
        errors.append(f"未知需求 {sorted(extra)}，未知组件 {unknown}")
    uncovered = [r for r in srs_reqs if r not in sad_refs]

    srs_sys = ids(srs_text, SYSREQ)
    sad_sys = set(ids(sad_text, SYSREQ))
    sys_missing = [s for s in srs_sys if s not in sad_sys]

    total = len(srs_reqs)
    covered = total - len(uncovered)
    rate = (covered / total * 100) if total else 0.0

    result = {
        "srs_requirements": total,
        "covered": covered,
        "uncovered": uncovered,
        "coverage_rate": round(rate, 1) if total else None,
        "errors": errors,
        "system_req_in_srs": len(srs_sys),
        "system_req_missing_from_sad": sys_missing,
    }
    failed = bool(uncovered or errors)

    if args.reverse and comps:
        # Three ways a component can lack requirement IDs, and they are NOT the same defect:
        #   - cell is TBD/预留      -> an acknowledged hole; warn, do not fail
        #   - cell has prose        -> an enabling component with a stated rationale
        #                              ("serves every App component"); infrastructure legitimately
        #                              implements no requirement directly. Report as info.
        #   - cell is empty / "—"   -> nobody said why this component exists. That is the real orphan.
        orphans, tbd, rationale = [], [], []
        for c in comps:
            if c["implements"]:
                continue
            raw = (c["raw_impl"] or "").strip()
            if TBD.search(raw):
                tbd.append(c["id"])
            elif raw and raw.lower() not in NONE_TOKENS:
                rationale.append(c["id"])
            else:
                orphans.append(c["id"])
        result["components"] = len(comps)
        result["components_without_requirement"] = orphans
        result["components_with_tbd_requirement"] = tbd
        result["components_with_rationale_only"] = rationale
        failed = failed or bool(orphans)

    if args.code_root and comps:
        mods = code_modules(args.code_root,
                            [s.strip() for s in args.code_exclude.split(",") if s.strip()])
        matched_dirs, doc_only = set(), []
        for c in comps:
            hit = module_tokens(c) & set(mods)
            if hit:
                matched_dirs |= hit
            else:
                doc_only.append(c["id"])
        result["code_root"] = args.code_root
        result["components_not_found_in_code"] = doc_only
        result["code_modules_not_in_sad"] = sorted(mods[m] for m in set(mods) - matched_dirs)

    missing_ids, dup_ids = check_numbering(sad_text)
    result["items_without_number"] = missing_ids
    result["duplicated_numbers"] = dup_ids
    failed = failed or bool(dup_ids)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(1 if failed else 0)

    print(f"SRS 软件需求总数：{total}")
    for error in errors:
        print("ERROR:", error)
    if total:
        print(f"SAD 已分配：{covered}  → 覆盖率 {rate:.1f}%")
    if uncovered:
        print(f"\n❌ 未被 SAD 覆盖的 SRS 需求（{len(uncovered)} 条，请核实组件表或追溯表）：")
        for r in uncovered:
            print(f"   - {r}")
    elif not errors:
        print("\n✅ 全部 SRS 软件需求都已分配到 SAD 组件（正向追溯 100%）。")

    if args.reverse and comps:
        print(f"\n组件总数：{result['components']}")
        if result["components_without_requirement"]:
            print(f"❌ {len(result['components_without_requirement'])} 个组件没有任何实现需求"
                  f"（反向追溯断裂，需补需求或说明其存在理由）：")
            for c in result["components_without_requirement"]:
                print(f"   - {c}")
        else:
            print("✅ 没有来历不明的组件——每个组件要么实现需求，要么写明了存在理由或 TBD。")
        if result.get("components_with_rationale_only"):
            print(f"ℹ️  {len(result['components_with_rationale_only'])} 个使能型组件不直接实现需求，"
                  f"但已写明服务对象：{'、'.join(result['components_with_rationale_only'])}")
        if result["components_with_tbd_requirement"]:
            print(f"⚠️  {len(result['components_with_tbd_requirement'])} 个组件的实现需求标为 TBD/预留"
                  f"（已知缺口，需求侧待补齐）：{'、'.join(result['components_with_tbd_requirement'])}")

    if args.code_root and comps:
        print(f"\n与代码比对：{args.code_root}")
        if result["components_not_found_in_code"]:
            print(f"⚠️  文档有、代码无（{len(result['components_not_found_in_code'])}）："
                  f"{'、'.join(result['components_not_found_in_code'])}")
        if result["code_modules_not_in_sad"]:
            print(f"⚠️  代码有、文档无（{len(result['code_modules_not_in_sad'])}）："
                  f"{'、'.join(result['code_modules_not_in_sad'][:30])}")
        if not result["components_not_found_in_code"] and not result["code_modules_not_in_sad"]:
            print("✅ 文档组件与代码模块一一对应，无架构漂移。")

    print("\n条目编号（追溯矩阵用，格式 <产品缩写>-SWAD-<项目>-<组件或 SYS>-00001）：")
    if dup_ids:
        print(f"❌ 同一个编号用在了不同条目上（{len(dup_ids)}）：{'、'.join(dup_ids)}")
    if missing_ids:
        print(f"⚠️  {len(missing_ids)} 处缺编号（022 / 044 / 042 追溯矩阵里会是 NO-ID）：")
        for x in missing_ids[:30]:
            print(f"   - {x}")
    if not dup_ids and not missing_ids:
        print("✅ 需要编号的条目都有编号，没有重复。")

    if sys_missing:
        print(f"\n⚠️  提示：{len(sys_missing)} 个上游系统需求 SR-xx-xxx 出现在 SRS 但未在 SAD 中出现"
              f"（次要检查，非硬性）：{', '.join(sys_missing)}")

    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
