#!/usr/bin/env python3
"""Scan a project root for the documents an SRS needs, and report what's found vs missing.

Why: step 2 of the workflow ("gap prompt") must tell the user, concretely, which supplementary
inputs exist in the project and which are missing. This classifies files by directory and filename
keywords so the model can produce that prompt without re-deriving the project layout each time.

It does NOT read file contents — just locates and buckets them. Output is human-readable plus a JSON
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
# OR its filename contains any keyword. Categories are checked in order; first match wins.
CATEGORIES = [
    # first: "功能安全需求" / "技术安全需求" would otherwise go by their folder (系统需求/…)
    ("safety_req",  (["功能安全"], ["功能安全", "安全概念", "安全需求", "functional safety", "safety concept",
                                  "safety requirement"])),
    # the main controller's documents; before system_req / hsi ("pin" in a datasheet name)
    ("chip_spec",   (["芯片"], ["芯片", "datasheet", "data sheet", "data_sheet", "reference manual", "reference_manual",
                              "参考手册", "数据手册", "safety manual", "safety_manual", "安全手册"])),
    ("system_req",  (["系统需求"], ["系统需求", "system requirement", "system_req"])),
    ("sys_arch",    (["系统架构"], ["系统架构", "system architecture"])),      # before hw_arch ("架构")
    ("product_req", (["产品需求"], ["产品需求", "product requirement"])),
    ("hsi",         (["hsi", "HSI"], ["hsi", "端口定义", "管脚", "pin", "接口定义"])),
    ("comm_matrix", (["通信矩阵", "通讯矩阵"], ["通信矩阵", "通讯矩阵", "can_matrix", "canmatrix", "matrix", "dbc", "ldf"])),
    ("peripheral",  (["外设"], ["外设", "负载", "硬件需求规格", "peripheral", "load"])),
    ("hw_arch",     (["硬件架构"], ["框图", "架构", "architecture", "block"])),
    ("schematic",   (["原理图"], ["原理图", "schematic"])),
    ("plan",        (["计划"], ["计划", "plan"])),
]

# what the SRS workflow expects, and whether absence blocks/just-TBDs
EXPECTED = {
    "system_req":  ("系统需求文档", "必需：SRS 的主输入"),
    "chip_spec":   ("芯片规格说明书", "必需：主控芯片的数据手册 / 参考手册 / 安全手册，补 3.1 软件产品概览（MCU、主频、Flash、RAM）、外设能力与限制、5.7.1 的 MCU 安全机制（AoU）"),
    "srs_template":("软件需求规格说明书模板", "可选：给了就按它的章节、标题和表头写，出 Word 时用它的封面和样式；不给按默认结构和内置版式"),
    "sys_arch":    ("系统架构文档", "可选：填各需求「覆盖需求」里的系统架构和追溯矩阵的系统架构两页"),
    "safety_req":  ("功能安全设计要求", "可选：有功能安全要求的项目提供（安全概念、FSR / TSR）；给了就按它填 ASIL 和 5.7.1 安全需求"),
    "srs_trace_template": ("软件需求追溯矩阵模板", "可选：输出追溯矩阵 xlsx 时需要"),
    "product_req": ("产品需求文档", "可选：补 2.1/2.2 产品定义与功能列表"),
    "hsi":         ("HSI 端口/管脚定义", "可选：补 3.2 HSI 与 3.6 信号映射"),
    "comm_matrix": ("通信矩阵 (CAN/LIN)", "可选：补 3.5 通讯管理、3.6 逐信号映射、COM 模块 I/O"),
    "peripheral":  ("外设参数/硬件需求规格", "可选：补各 I/O 的范围/单位/来源目标"),
    "hw_arch":     ("硬件架构框图", "可选：嵌入系统/硬件框图（vsdx 自动转 PNG）"),
    "schematic":   ("原理图", "可选：核对引脚和信号名；HSI 借用自其他项目时必须有"),
}

DOC_EXTS = {".docx", ".doc", ".xlsx", ".xls", ".pdf", ".vsdx", ".md"}

# Company documents are recognised by their name first (doc_names.py: 软件需求规格说明书 / 软件需求追溯矩阵 ...):
# the two this skill uses get their categories, every other company document (other templates, guides, process
# specifications) is left alone, so a 软件需求分析指南 is not taken for the template.
OWN = {"srs_form": "srs_template", "srs_trace": "srs_trace_template"}

# FSR / TSR / TSC / HARA as words of a file name ("甲_TSR&TSC_V1.docx"): too short for a keyword inside other words
SAFETY_WORD = re.compile(r"(?<![a-z])(fsr|tsr|tsc|hara)(?![a-z])")


def classify(path):
    d = os.path.dirname(path).lower()
    name = os.path.basename(path).lower()
    kind = kind_of(path)
    if kind:
        return OWN.get(kind)
    if SAFETY_WORD.search(name):
        return "safety_req"
    for cat, (dir_kw, name_kw) in CATEGORIES:
        if any(k.lower() in d for k in dir_kw) or any(k.lower() in name for k in name_kw):
            return cat
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--json", action="store_true", help="print JSON only")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"ERROR: not a directory: {root}", file=sys.stderr)
        sys.exit(1)

    found = {cat: [] for cat, _ in CATEGORIES}
    found["srs_template"] = []
    found["srs_trace_template"] = []
    for dirpath, dirs, files in os.walk(root):
        # only the folders inside the project say what a file is, not the ones the project lies in
        # .git and the like are not entered at all: walking through them took longer than the rest
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if f.startswith("~$") or f.endswith("_追溯清单.md") or os.path.splitext(f)[1].lower() not in DOC_EXTS:
                continue
            full = os.path.join(dirpath, f)
            cat = classify(os.path.relpath(full, root))
            if cat:
                found[cat].append(os.path.relpath(full, root))

    result = {"root": root, "found": found,
              "missing": [c for c in EXPECTED if not found.get(c)]}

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
    print("\n=== 缺失的输入 ===")
    any_missing = False
    for cat, (label, note) in EXPECTED.items():
        if not found.get(cat):
            any_missing = True
            print(f"  ❌ {label} —— {note}")
    if not any_missing:
        print("  （预期输入均已找到）")
    # other categories (plan etc.) just listed for awareness
    extras = {c: found[c] for c in found if c not in EXPECTED and found[c]}
    if extras:
        print("\n=== 其它发现（参考）===")
        for c, fl in extras.items():
            for fp in fl:
                print(f"  · {fp}")

    print("\n--- JSON ---")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    main()
