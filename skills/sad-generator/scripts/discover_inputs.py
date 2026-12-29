#!/usr/bin/env python3
"""Scan a project root for the documents a software ARCHITECTURE document (SAD) needs, and report
what's found vs missing.

Why: step 2 of the workflow ("gap prompt") must tell the user, concretely, which inputs exist in the
project and which are missing. For a SAD the primary input is the SRS (software requirements), plus
the AU-QR-R&D-032 architecture template, plus the CAN matrix (so sequence diagrams can cite real
signals). Most of what the *template* additionally demands — RTOS/scheduling choice, CPU-load budget,
memory map, NVM data dictionary, interrupt/task partitioning, watchdog strategy, component API
contracts, deployment view — are design DECISIONS that usually live in no file yet; those are not
detectable by a directory scan, so they're surfaced by references/input-checklist.md, not here.

A `code_root` hit matters more than the other optional categories: it means the project already has
code, so the SAD must be reconciled against it (workflow step 4.5) rather than derived from the SRS
alone. A SAD written without that reconciliation is wrong the day it ships, and wrong invisibly —
every chapter present, traceability 100%, and none of it matching the codebase.

This only locates and buckets files (it does NOT read contents). Output is human-readable plus a JSON
block (after the marker line) so the caller can parse it if useful.

Usage:
  python3 discover_inputs.py <project_root>
  python3 discover_inputs.py <project_root> --json     # JSON only
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from doc_names import kind_of  # noqa: E402  company documents by their name, not their form number

# category -> (dir-name keywords, filename keywords). A file matches a category if its directory
# OR its filename contains any keyword. Categories are checked in order; first match wins. The company templates
# are recognised by name before the categories (doc_names.py), so they are not in this list.
CATEGORIES = [
    # first, as in srs-generator: "功能安全需求" / "技术安全需求" would otherwise go by their folder
    ("safety_req",   (["功能安全"], ["功能安全", "安全概念", "安全需求", "functional safety", "safety concept",
                                   "safety requirement"])),
    ("srs",          (["软件需求"], ["软件需求规范", "srs", "software requirement", "软件需求"])),
    # the main controller's documents (as in srs-generator); before hsi ("pin" in a datasheet name)
    ("chip_spec",    (["芯片"], ["芯片", "datasheet", "data sheet", "data_sheet", "reference manual", "reference_manual",
                               "参考手册", "数据手册", "safety manual", "safety_manual", "安全手册"])),
    ("comm_matrix",  (["通信矩阵", "通讯矩阵"], ["通信矩阵", "通讯矩阵", "can_matrix", "canmatrix", "matrix", "dbc", "ldf"])),
    ("system_req",   (["系统需求"], ["系统需求", "system requirement"])),
    ("product_req",  (["产品需求"], ["产品需求", "product requirement"])),
    # Identified by build/entry markers only — a directory merely NAMED "code" proves nothing, while a
    # main.c or a project file pins down where the source tree actually starts.
    ("code_root",    ([], ["main.c", "main.cpp", "cmakelists.txt", "makefile",
                           ".ewp", ".uvprojx", ".ioc", "platformio.ini"])),
    ("hsi",          (["hsi", "HSI"], ["hsi", "端口定义", "管脚", "pin", "接口定义"])),
    ("peripheral",   (["外设"], ["外设", "负载", "硬件需求规格", "peripheral", "load"])),
    ("hw_arch",      (["硬件架构"], ["框图", "架构", "block"])),
    ("schematic",    (["原理图"], ["原理图", "schematic"])),
    ("plan",         (["计划"], ["计划", "plan"])),
]

# what the SAD workflow expects from files on disk, and what absence means.
EXPECTED = {
    "srs":          ("软件需求规范 SRS（主输入）", "必需：SAD 的主输入，逐条软件需求由此派生架构并追溯"),
    "code_root":    ("已有代码根（棕地项目）",
                     "找到即说明这是棕地项目：第 4.5 步架构对账必做，否则文档从第一版起就与代码漂移；"
                     "找不到则按绿地项目从 SRS 正向推导"),
    "chip_spec":    ("芯片规格说明书", "必需：主控芯片的数据手册 / 参考手册 / 安全手册，补主频、Flash / RAM 容量与地址、内存映射、中断与看门狗、外设能力与限制"),
    "sad_template": ("软件架构设计规格说明书模板", "可选：给了就按它的章节、标题和表头写，出 Word 时用它的封面和样式（.doc 会自动转 .docx）；不给按默认结构和内置版式"),
    "sad_trace_template": ("软件架构追溯矩阵模板", "可选：输出追溯矩阵 xlsx 时需要"),
    "comm_matrix":  ("通信矩阵 (CAN/LIN)", "必需：时序图标注真实信号名/报文ID/收发方向（时序管理一章）"),
    "safety_req":   ("功能安全设计要求", "可选：有功能安全要求的项目提供（安全概念、FSR / TSR）；组件的 ASIL、安全机制和免于干扰按它写"),
    "system_req":   ("系统需求文档", "可选：追溯链上游参考、术语/参考文献核对"),
    "product_req":  ("产品需求文档", "可选：系统简介、软件特性核对"),
    "hsi":          ("HSI 端口/管脚定义", "可选：软件外部接口、硬件约束/IO 约束（缺了按 SRS 写，SRS 也没有的标 TBD）"),
    "peripheral":   ("外设参数/硬件需求规格", "可选：IO 约束、负载与驱动约束"),
    "hw_arch":      ("硬件架构框图", "可选：部署视图/软件上下文图参考（vsdx 可转 PNG）"),
}


# Company documents are recognised by their name first (doc_names.py: 软件架构设计规格说明书 / 软件架构追溯矩阵 ...):
# the two this skill uses get their categories, every other company template (the SRS form, the other matrices) is
# left alone, so it is not taken for the SRS.
OWN = {"sad_form": "sad_template", "sad_trace": "sad_trace_template"}

# FSR / TSR / TSC / HARA as words of a file name ("甲_TSR&TSC_V1.docx"): too short for a keyword inside other words
SAFETY_WORD = re.compile(r"(?<![a-z])(fsr|tsr|tsc|hara)(?![a-z])")


def classify(path):
    d = os.path.dirname(path).lower()
    name = os.path.basename(path).lower()
    kind = kind_of(path)
    if kind:
        return OWN.get(kind)
    if "软件需求规" in name:                       # the SRS, also of a project called 功能安全…
        return "srs"
    if SAFETY_WORD.search(name):
        return "safety_req"
    for cat, (dir_kw, name_kw) in CATEGORIES:
        if any(k.lower() in name for k in name_kw) or any(k.lower() in d for k in dir_kw):
            return cat
    return None


DOC_EXTS = {".docx", ".doc", ".xlsx", ".xls", ".pdf", ".vsdx", ".md"}

# Code-root markers are not documents, so they would never survive the DOC_EXTS filter. They get an
# explicit bypass: their whole job is to answer "does this project already have code?", which decides
# whether the architecture must be reconciled against it.
CODE_MARKERS = {"main.c", "main.cpp", "cmakelists.txt", "makefile", "platformio.ini"}
CODE_MARKER_EXTS = {".ewp", ".uvprojx", ".ioc"}


def is_code_marker(fname):
    f = fname.lower()
    return f in CODE_MARKERS or os.path.splitext(f)[1] in CODE_MARKER_EXTS


AUTOSAR_DIRS = {"ecum", "bswm", "comm", "com", "pdur", "dcm", "dem", "nvm", "memif", "linif", "canif", "rte"}


def autosar_hints(root):
    """Evidence that the project uses AUTOSAR: ARXML files, RTE sources, BSW module directories.

    This feeds the step-2 scope decision "does the project have an AUTOSAR requirement?", which decides
    whether 7.2 uses the AUTOSAR layer model (references/autosar-layering.md) or the generic one.
    """
    arxml, rte, bsw_dirs = [], [], set()
    for dirpath, dirs, files in os.walk(root):
        # only the folders inside the project say what a file is, not the ones the project lies in
        # .git and the like are not entered at all: walking through them took longer than the rest
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for d in dirs:
            if d.lower() in AUTOSAR_DIRS:
                bsw_dirs.add(d)
        for f in files:
            fl = f.lower()
            if fl.endswith(".arxml"):
                arxml.append(os.path.relpath(os.path.join(dirpath, f), root))
            elif fl.startswith("rte") and fl.endswith((".c", ".h")):
                rte.append(os.path.relpath(os.path.join(dirpath, f), root))
    return {"arxml": arxml[:10], "arxml_count": len(arxml), "rte_files": rte[:10],
            "bsw_module_dirs": sorted(bsw_dirs)}


def main():
    try:  # Windows consoles default to GBK and cannot print the status emoji
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--json", action="store_true", help="print JSON only")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"ERROR: not a directory: {root}", file=sys.stderr)
        sys.exit(1)

    found = {cat: [] for cat, _ in CATEGORIES}
    found["sad_template"] = []
    found["sad_trace_template"] = []
    for dirpath, dirs, files in os.walk(root):
        # only the folders inside the project say what a file is, not the ones the project lies in
        # .git and the like are not entered at all: walking through them took longer than the rest
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if f.startswith("~$") or f.endswith("_追溯清单.md"):   # an SRS's 追溯清单 is not a second SRS
                continue
            if os.path.splitext(f)[1].lower() not in DOC_EXTS and not is_code_marker(f):
                continue
            full = os.path.join(dirpath, f)
            cat = classify(os.path.relpath(full, root))
            if cat:
                found[cat].append(os.path.relpath(full, root))

    hints = autosar_hints(root)
    result = {"root": root, "found": found,
              "missing": [c for c in EXPECTED if not found.get(c)],
              "autosar_hints": hints}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    print(f"项目根目录：{root}\n")
    print("=== 已找到的输入 ===")
    for cat, (label, note) in EXPECTED.items():
        files = found.get(cat, [])
        if files:
            print(f"  ✅ {label}（{note}）")
            for fp in files:
                print(f"       - {fp}")
    print("\n=== 缺失的文件级输入 ===")
    any_missing = False
    for cat, (label, note) in EXPECTED.items():
        if not found.get(cat):
            any_missing = True
            print(f"  ❌ {label} —— {note}")
    if not any_missing:
        print("  （预期文件级输入均已找到）")

    if hints["arxml_count"] or hints["rte_files"] or len(hints["bsw_module_dirs"]) >= 3:
        print("\n=== AUTOSAR 迹象（第 2 步范围决定“是否有 AUTOSAR 需求”的证据）===")
        if hints["arxml_count"]:
            print(f"  · ARXML {hints['arxml_count']} 个，例：{', '.join(hints['arxml'][:3])}")
        if hints["rte_files"]:
            print(f"  · RTE 源文件，例：{', '.join(hints['rte_files'][:3])}")
        if hints["bsw_module_dirs"]:
            print(f"  · BSW 模块目录：{', '.join(hints['bsw_module_dirs'])}")
        print("  → 若确认采用 AUTOSAR，7.2 分层架构按 references/autosar-layering.md 设计")

    print("\n=== 注意：以下是 SAD 模板要求、但通常无文件可扫的“设计决策类”输入 ===")
    print("  （这些不会被目录扫描发现，需在缺口提示里向用户点出，详见 references/input-checklist.md）")
    for item in [
        "RTOS / 调度原则选择与依据（第 6 章备选论证、7.1 实时架构）",
        "CPU 负载预估与最坏情况计算（5.6 / 7.1）",
        "内存大小与内存映射（7.3）",
        "NVM 数据字典：地址/长度/默认值/掉电策略（6 章备选 + 7.4 NVM）",
        "中断/循环任务划分与时基（5.1/5.2/7.1）",
        "看门狗与故障处理策略（7.4 鲁棒性）",
        "各组件 API/服务契约（第 8 章软件组件）",
        "部署视图、内存/工具链约束（3.2 / 4 设计约束）",
    ]:
        print(f"  ⚠️ {item}")

    extras = {c: found[c] for c in found if c not in EXPECTED and found[c]}
    if extras:
        print("\n=== 其它发现（参考）===")
        for c, fl in extras.items():
            for fp in fl:
                print(f"  · {fp}")

    print("\n--- JSON ---")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
