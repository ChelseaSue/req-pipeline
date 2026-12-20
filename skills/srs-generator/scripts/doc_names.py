#!/usr/bin/env python3
"""Which company document a file is, by the document's NAME (user decision 2026-12-20): the form numbers
(AU-QR-R&D-027, -046, -236 ...) are not used, they change between releases of the process documents and mean nothing
to the reader. A rule names the document type in Chinese or English ("软件需求规格说明书" / "Software Requirements
Specification"); the words of related documents that are no templates (guides, process specifications, checklists,
outlines, flow charts) rule a file out.

Several files of one kind (two versions side by side) are not decided here: the caller checks the content where it
can (template_shell.py for the Word forms) and otherwise lets a person choose.

Shared by srs-generator, sad-generator and swit, and used by the workbench; the copies must stay identical (a test
checks it).

    python doc_names.py <folder>            # every file under the folder with the kind it is recognised as
"""
from __future__ import annotations

import os
import re
import sys

WORD = (".doc", ".docx")
EXCEL = (".xls", ".xlsx")
# documents about the process, not templates to fill in
NOT_TEMPLATES = ("指南", "guide", "流程", "procedure", "过程规范", "process specification", "检查单", "checklist",
                 "评审", "review", "大纲", "outline", "flow chart")
TRACE = ("追溯", "traceability")

# kind: (what it is, file types, groups of words that must all be there (one word of each group), words ruling it out)
KINDS: dict[str, tuple[str, tuple[str, ...], tuple[tuple[str, ...], ...], tuple[str, ...]]] = {
    # design (SWE.1 - SWE.3)
    "srs_form": ("软件需求规格说明书模板", WORD,
                 (("软件需求规格说明书", "软件需求规范", "software requirements specification",
                   "software requirement specification"),), TRACE),
    "sad_form": ("软件架构设计规格说明书模板", WORD,
                 (("软件架构设计规格说明书", "软件架构设计说明书", "software architecture design specification"),), TRACE),
    "swdd_form": ("软件详细设计规格说明书模板", WORD,
                  (("软件详细设计规格说明书", "软件详细设计说明书", "software detailed design specification",
                    "detailed software design specification"),), TRACE),
    "srs_trace": ("软件需求追溯矩阵模板", EXCEL, (TRACE, ("软件需求", "software requirement")), ()),
    "sad_trace": ("软件架构追溯矩阵模板", EXCEL, (TRACE, ("软件架构", "software architecture")), ()),
    "swdd_trace": ("软件详细设计追溯矩阵模板", EXCEL, (TRACE, ("详细设计", "detailed design")), ()),
    # unit verification (SWE.4)
    "ut_cases": ("软件单元测试用例模板", EXCEL, (("单元测试用例", "unit test case"),), TRACE),
    "ut_report": ("软件单元测试报告模板", EXCEL, (("单元测试报告", "unit test report"),), TRACE),
    "ut_trace": ("软件单元测试追溯矩阵模板", EXCEL, (TRACE, ("单元测试", "unit test")), ()),
    "ut_strategy": ("软件单元验证策略", WORD,
                    (("单元验证策略", "单元测试策略", "unit validation strateg", "unit verification strateg",
                      "unit test strateg"),), ()),
    # integration test (SWE.5)
    "it_strategy": ("软件集成测试策略模板", WORD,
                    (("集成测试策略", "integration testing strateg", "integration test strateg"),), ()),
    "it_guide": ("软件集成测试指南模板", WORD, (("集成测试指南", "integration test guide"),), ()),
    "it_cases": ("软件集成测试用例模板", EXCEL, (("集成测试用例", "integration test case"),), TRACE),
    "it_record": ("软件集成测试记录模板", EXCEL, (("集成测试记录", "integration test record"),),
                  ("回归", "regression") + TRACE),
    "it_regression": ("软件集成回归测试记录模板", EXCEL,
                      (("回归测试记录", "regression test record"), ("集成", "integration")), TRACE),
    "it_report": ("软件集成测试报告模板", EXCEL, (("集成测试报告", "integration test report"),), TRACE),
    "it_trace": ("软件集成测试追溯矩阵模板", EXCEL, (TRACE, ("集成测试", "integration test")), ()),
    "it_integration_record": ("软件集成记录模板", EXCEL, (("集成记录", "integration record"),), ("测试", "test")),
}
# the guides are templates of their own for swit (it fills the integration test guide), so they are not ruled out
GUIDES = ("it_guide",)


def normalize(name: str) -> str:
    """Lower case, separators as single spaces: "Software_Unit_Test_Case" reads like "software unit test case"."""
    return re.sub(r"\s+", " ", re.sub(r"[_\-.]+", " ", name.lower())).strip()


def kinds_of(name: str) -> list[str]:
    """Every kind whose rule a file name meets (normally one, or none)."""
    base = os.path.basename(name)
    if base.startswith("~$"):                    # Office's lock file of an open document
        return []
    ext = os.path.splitext(base)[1].lower()
    n = normalize(os.path.splitext(base)[0])
    out = []
    for kind, (_, exts, groups, never) in KINDS.items():
        if ext not in exts:
            continue
        if any(w in n for w in never) or (kind not in GUIDES and any(w in n for w in NOT_TEMPLATES)):
            continue
        if all(any(w in n for w in group) for group in groups):
            out.append(kind)
    return out


def kind_of(name: str) -> str:
    """The kind of a file name, "" when it is none or ambiguous."""
    ks = kinds_of(name)
    return ks[0] if len(ks) == 1 else ""


def title(kind: str) -> str:
    return KINDS[kind][0]


def find(roots, kinds, limit: int = 20_000) -> dict[str, list[str]]:
    """{kind: [files]} under these folders (sorted, '/' separators)."""
    want = set(kinds)
    out: dict[str, list[str]] = {k: [] for k in kinds}
    seen = 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith(".") and d.lower() not in ("node_modules", "__pycache__")]
            for f in fns:
                k = kind_of(f)
                if k in want:
                    p = os.path.join(dp, f).replace("\\", "/")
                    if p not in out[k]:
                        out[k].append(p)
            seen += len(fns)
            if seen > limit:
                break
    return {k: sorted(v) for k, v in out.items()}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    for dp, _, fns in os.walk(sys.argv[1]):
        for f in sorted(fns):
            print(f"{', '.join(kinds_of(f)) or '-':22s} {os.path.join(dp, f)}")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
