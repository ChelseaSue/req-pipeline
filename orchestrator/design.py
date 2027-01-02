"""设计板块 (user request 2026-12-18): generate a software requirements specification (SRS) from system
requirements, a software architecture design (SAD) from an SRS, or both in a row, as tasks DS-xxx; since 2026-12-19
also the software detailed design (SWDD) of chosen modules from their source code (swdd-generator, one agent run per
module, default output <当前工程目录>/aspice/swe.3/<模块>/).

Rules the user set:
- the inputs are found by the skills' own scripts (discover_inputs.py), or chosen by hand; the model never searches
  for or swaps inputs. A person confirms the gaps (provided / TBD / not this time / a decision) before generating;
- generation runs without questions; gaps found on the way are written as 【TBD】 and listed in the result;
- a project's task works in its own worktree; the documents are committed to the project's branch and pushed only
  when a person accepts them (2026-12-25);
- design tasks share the one processing slot with development tasks (scheduler.Scheduler);
- Markdown always, Word on request (rendered with the skills' render_diagrams.py / build_*_docx.py);
- every task is accepted by a person (user request 2026-12-25): 验收通过 commits, pushes and closes it; feedback (text,
  files, pasted screenshots) has the agent change the documents it wrote as the feedback says (the skills' 工作台验收修改
  模式), then they are checked and output again and wait for acceptance once more;
- while they wait, the documents are in the project folder, not committed (user request 2026-12-29, placing.py).

States: draft (待确认) -> queued -> gen_srs / gen_sad / gen_swdd (agent; gen_swdd once per module) -> export
(scripts) -> review (待验收) -> done; review -> (feedback) queued -> revise (agent) -> export -> review;
failed (failed_step: a retry starts again there), cancelled.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from orchestrator import callgraph, code_origin, control, gitops, input_files, placing, projects, quota, review_items, srs_check, srs_update, task_inputs, tbds
from orchestrator.agents import fail_text
from orchestrator.config import CODE_ROOT, Home
from orchestrator.models import run_fields
from orchestrator.store import _atomic_write, _read, now_iso, safe_filename

SKILLS = CODE_ROOT / "skills"
# srs_trace: 只生成追溯矩阵 (user request 2026-12-24), an option of the 软件需求设计 tab: an SRS that exists already
# (written by hand, in Word), the system requirements and the system architecture -> the 056 matrix; only the links
# the documents write down, nothing inferred
# sad_trace / swdd_trace: the same for an existing SAD (044: requirements <-> components) and existing SWDDs (042:
# components <-> units), options of their tabs (user request 2026-12-25)
TRACE_ONLY = "srs_trace"
SAD_TRACE, SWDD_TRACE = "sad_trace", "swdd_trace"
TRACE_KINDS = {TRACE_ONLY: "srs", SAD_TRACE: "sad", SWDD_TRACE: "swdd"}      # kind -> the document it traces
KINDS = {"srs": "软件需求", "sad": "软件架构", "joint": "联合设计", "swdd": "软件详细设计", TRACE_ONLY: "需求追溯矩阵",
         SAD_TRACE: "架构追溯矩阵", SWDD_TRACE: "详设追溯矩阵"}
KIND_TITLE = {"srs": "软件需求设计", "sad": "软件架构设计", "joint": "需求与架构联合设计", "swdd": "软件详细设计",
              TRACE_ONLY: "软件需求追溯矩阵", SAD_TRACE: "软件架构追溯矩阵", SWDD_TRACE: "软件详细设计追溯矩阵"}
KIND_FLOW = {"srs": "系统需求 → SRS", "sad": "SRS → SAD", "joint": "系统需求 → SRS → SAD", "swdd": "模块源码 → SWDD",
             TRACE_ONLY: "系统需求 + 系统架构 + SRS → 追溯矩阵", SAD_TRACE: "SRS + SAD → 追溯矩阵",
             SWDD_TRACE: "SAD + SWDD → 追溯矩阵"}
KIND_SWE = {"srs": "SWE.1", "sad": "SWE.2", "joint": "SWE.1 + SWE.2", "swdd": "SWE.3", TRACE_ONLY: "SWE.1",
            SAD_TRACE: "SWE.2", SWDD_TRACE: "SWE.3"}
# process area of the configuration management guide's IDs written by each kind (joint: its first document)
ID_AREA = {"srs": "SWRD", "sad": "SWAD", "joint": "SWRD", "swdd": "SWDD", TRACE_ONLY: "SWRD", SAD_TRACE: "SWAD",
           SWDD_TRACE: "SWDD"}
DOCS_OF = {"srs": ("srs",), "sad": ("sad",), "joint": ("srs", "sad"), "swdd": ("swdd",),
           **{k: (d,) for k, d in TRACE_KINDS.items()}}
TRACE_INPUTS = {TRACE_ONLY: ("system_req", "sys_arch", "srs", "srs_trace_template"),
                SAD_TRACE: ("srs", "sad_doc", "sad_trace_template"),
                SWDD_TRACE: ("sad_doc", "swdd_docs", "swdd_trace_template")}
TRACE_REQUIRED = {TRACE_ONLY: ("system_req", "srs", "srs_trace_template"),    # the system architecture is optional
                  SAD_TRACE: ("srs", "sad_doc", "sad_trace_template"),
                  SWDD_TRACE: ("swdd_docs", "swdd_trace_template")}          # the SAD is optional, as for an SWDD
TRACE_SKILL_TEXT = {TRACE_ONLY: "三份文档", SAD_TRACE: " SRS 和 SAD ", SWDD_TRACE: " SAD 和各模块的 SWDD "}   # 只整理…里


def is_trace(kind: str) -> bool:
    """只生成追溯矩阵 of an existing SRS / SAD / SWDD."""
    return kind in TRACE_KINDS
# what the 设计 block offers; joint design is no longer offered (user decision 2026-12-19) but its old tasks still open,
# retry and take configuration changes
CREATABLE = ("srs", "sad", "swdd")
DOC_NAME = {"srs": "软件需求规范（SRS）", "sad": "软件架构设计（SAD）", "swdd": "软件详细设计（SWDD）"}
DOC_SKILL = {"srs": "srs-generator", "sad": "sad-generator", "swdd": "swdd-generator"}
GEN = {"srs": "gen_srs", "sad": "gen_sad", "swdd": "gen_swdd"}
AUTO = ("gen_srs", "gen_sad", "gen_swdd", "gen_trace", "revise", "export")
AGENT_STEPS = ("gen_srs", "gen_sad", "gen_swdd", "gen_trace", "revise")
TERMINAL = ("done", "cancelled")
STATUS_LABEL = {"draft": "待确认", "queued": "排队中", "gen_srs": "生成需求", "gen_sad": "生成架构", "gen_swdd": "生成详设", "gen_trace": "整理追溯",
                "revise": "按意见修改", "export": "校验与输出", "review": "待验收", "done": "已完成", "failed": "生成失败",
                "paused": "已暂停", "cancelled": "已取消"}
STATUS_TONE = {"draft": "amber", "queued": "grey", "gen_srs": "blue", "gen_sad": "blue", "gen_swdd": "blue", "gen_trace": "blue",
               "revise": "blue", "export": "blue", "review": "amber", "done": "green", "failed": "red", "paused": "purple", "cancelled": "grey"}
FEEDBACK_MAX_FILES, FEEDBACK_MAX_BYTES = 20, 20 * 1024 * 1024
DIAGRAM_RE = re.compile(r"^```(?:mermaid|plantuml|puml)\b", re.M)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
ID_RE = re.compile(r"^DS-(\d+)\.json$")
DEFAULT_TIMEOUT_S = 3600

# ------------------------------------------------------------------ inputs (files and folders)
# key -> label, which documents use it, required for which documents, file kind, discover_inputs categories
# (per skill), accepted extensions, several files allowed
INPUTS: dict[str, dict[str, Any]] = {
    # software requirements only: the architecture is derived from the SRS (user decision 2026-12-19)
    "system_req": {"label": "系统需求", "docs": ("srs",), "required": ("srs",), "cats": {"srs": "system_req"},
                   "exts": (".docx", ".doc", ".md", ".pdf", ".xlsx")},
    # missing_text: an optional row whose absence has one fixed consequence (no TBD / 本期不涉及 to choose)
    # labels name the document, not the company form number (user, 2026-12-20: the numbers mean nothing and change;
    # the company templates are recognised by their names too, doc_names.py)
    "srs": {"label": "软件需求规范 SRS", "docs": ("sad",), "required": ("sad",), "cats": {"sad": "srs"},
            "exts": (".md", ".docx"), "exclude": ("模板", "template")},
    # the main controller's datasheet / reference manual / safety manual (user requests: required for software
    # requirements 2026-12-25, for the architecture 2026-12-29): MCU, clock, Flash, RAM, memory map, interrupts,
    # peripheral limits, the safety manual's AoU
    "chip_spec": {"label": "芯片规格说明书", "docs": ("srs", "sad"), "required": ("srs", "sad"),
                  "cats": {"srs": "chip_spec", "sad": "chip_spec"},
                  "multi": True, "exts": (".pdf", ".docx", ".doc", ".md", ".xlsx", ".xls"),
                  "hint": "主控芯片的数据手册、参考手册、安全手册等"},
    # code in the project only fills in what no input document says, for the SRS (user decision 2026-12-28) and for the
    # SAD (2026-12-30). Where the inputs disagree is listed on the task page (`conflicts`), not in the documents; the
    # code is no such input: what it does differently is found by the tests (SWE.5, SWE.6; user decision 2026-12-30)
    "code_root": {"label": "已有源码目录", "docs": ("srs", "sad"), "required": (), "cats": {"sad": "code_root"},
                  "dir": True, "missing_text": "没有代码：按输入文档设计",
                  "hint": "项目里有代码时自动识别。SRS：以系统需求、TSR、安全机制表为准，代码只补充它们没写明的内容；SAD：以软件需求和其他输入文件为准，都没写明的才按代码补充。文档和代码不同的地方由测试发现，不列进冲突"},
    "product_req": {"label": "产品需求", "docs": ("srs", "sad"), "required": (), "cats": {"srs": "product_req", "sad": "product_req"},
                    "multi": True},
    # required for software requirements (user request 2026-12-29); for the architecture the communication matrix is
    # required too, the HSI optional (user requests 2026-12-29)
    "hsi": {"label": "软硬件接口 HSI", "docs": ("srs", "sad"), "required": ("srs",), "cats": {"srs": "hsi", "sad": "hsi"}, "multi": True},
    "comm_matrix": {"label": "通信矩阵", "docs": ("srs", "sad"), "required": ("srs", "sad"), "cats": {"srs": "comm_matrix", "sad": "comm_matrix"},
                    "multi": True, "hint": "支持 CAN、LIN 及 Excel 矩阵"},
    "peripheral": {"label": "外设参数", "docs": ("srs", "sad"), "required": (), "cats": {"srs": "peripheral", "sad": "peripheral"},
                   "multi": True},
    "hw_arch": {"label": "硬件架构框图", "docs": ("srs", "sad"), "required": (), "cats": {"srs": "hw_arch", "sad": "hw_arch"},
                "multi": True, "exts": (".vsdx", ".pdf", ".docx", ".doc", ".png", ".jpg", ".svg"),
                # the scripts file anything named "…架构…" here, software architecture documents included
                "exclude": ("软件架构", "software")},
    # 软件详细设计: the modules found under the module roots; a person picks them (never all by default: each module is
    # one agent run)
    "modules": {"label": "模块（源码目录）", "docs": ("swdd",), "required": ("swdd",), "cats": {}, "dir": True,
                "multi": True, "pick": True, "hint": "从识别出的模块里选择，可以选多个"},
    "sad_doc": {"label": "软件架构设计 SAD", "docs": ("swdd",), "required": (), "cats": {}, "exts": (".md", ".docx"),
                "missing_text": "不做设计偏差核对", "hint": "用于核对设计偏差，没有可以不选"},
    # 软件详细设计追溯矩阵 only: the existing SWDDs, one file per module (user request 2026-12-25)
    "swdd_docs": {"label": "软件详细设计 SWDD", "docs": ("swdd",), "required": (), "cats": {}, "multi": True,
                  "only": (SWDD_TRACE,), "exts": (".md", ".docx", ".doc", ".pdf"),
                  "hint": "各模块的详细设计文档，可以选多份"},
    # a catch-all picked by hand: nothing missing when none is picked, so no TBD for it
    "supplements": {"label": "补充资料", "docs": ("srs", "sad", "swdd"), "required": (), "cats": {}, "multi": True,
                    "missing_text": "不使用",
                    "hint": "硬件架构、外设参数、安全资料、参考样例等，手动选择"},
    # for projects with functional safety requirements (user request 2026-12-25): safety concept / FSR / TSR. The
    # 功能安全 HARA / ASIL decision is merged into this row (user decision 2026-12-25, "merged_into" below): without a
    # file the row itself offers 标 TBD / 本期不涉及, and the skill gets it as the `hara` decision
    # (for the architecture too since 2026-12-29)
    "safety_req": {"label": "功能安全设计要求", "docs": ("srs", "sad"), "required": (),
                   "cats": {"srs": "safety_req", "sad": "safety_req"},
                   "multi": True, "exts": (".docx", ".doc", ".md", ".pdf", ".xlsx", ".xls"),
                   "hint": "功能安全概念、功能 / 技术安全需求（FSR / TSR）；没有时：标 TBD 即 ASIL 待补充，"
                           "本期不涉及即 ASIL 填 NA"},
    "sys_arch": {"label": "系统架构", "docs": ("srs",), "required": (), "cats": {"srs": "sys_arch"},
                 "exts": (".docx", ".doc", ".md", ".pdf", ".xlsx"), "missing_text": "不写系统架构追溯，矩阵的系统架构两页注明不适用",
                 "hint": "用于软件需求和系统架构之间的追溯（写在需求表「覆盖需求」的第二行、追溯清单和矩阵里），没有可以不选"},
    # 追溯矩阵 templates: shown and required only when the matrix is asked for; never handed to the agent (the
    # workbench fills them from the Markdown afterwards)
    "srs_trace_template": {"label": "软件需求追溯矩阵模板", "docs": ("srs",), "required": (), "trace_only": True,
                           "cats": {"srs": "srs_trace_template"}, "exts": (".xlsx",)},
    "sad_trace_template": {"label": "软件架构追溯矩阵模板", "docs": ("sad",), "required": (), "trace_only": True,
                           "cats": {"sad": "sad_trace_template"}, "exts": (".xlsx",)},
    "swdd_trace_template": {"label": "软件详细设计追溯矩阵模板", "docs": ("swdd",), "required": (), "trace_only": True,
                            "cats": {}, "exts": (".xlsx",)},
    # the company forms the Word files are built on (user decision 2026-12-19): the SRS and the SAD take
    # the template's structure (`template` in the job, 2026-12-28 / -29), and so does the SWDD (2026-12-30); shown only when Word
    # is asked for, optional (none: the skill's built-in layout), never one of the agent's inputs
    "srs_template": {"label": "软件需求规格说明书模板", "docs": ("srs",), "required": (), "word_only": True,
                     "form": "srs", "cats": {"srs": "srs_template"}, "exts": (".docx", ".doc"),
                     "missing_text": "按内置版式生成", "hint": "章节、标题和表格都按所选模板；适配不了时会说明原因"},
    "sad_template": {"label": "软件架构设计规格说明书模板", "docs": ("sad",), "required": (), "word_only": True,
                     "form": "sad", "cats": {"sad": "sad_template"}, "exts": (".docx", ".doc"),
                     "missing_text": "按内置版式生成", "hint": "章节、标题和表头都按所选模板；适配不了时会说明原因"},
    "swdd_template": {"label": "软件详细设计规格说明书模板", "docs": ("swdd",), "required": (), "word_only": True,
                      "form": "swdd", "cats": {}, "exts": (".docx", ".doc"),
                      "missing_text": "按内置版式生成", "hint": "Word 的章节、标题和表头都按所选模板；对不上的地方会列在任务页"},
}
TEMPLATE_KEY = {"srs": "srs_template", "sad": "sad_template", "swdd": "swdd_template"}
FORM_SKILL = {"srs": "srs-generator", "sad": "sad-generator", "swdd": "swdd-generator"}
# ------------------------------------------------------------------ gaps that are decisions, not files
# (from the skills' references/input-checklist.md); default: what happens when nobody changes it
DECISIONS: dict[str, dict[str, Any]] = {
    # made in an input row (a file: provided; none: the row's 标 TBD / 本期不涉及), user decision 2026-12-25
    "hara": {"label": "功能安全 HARA / ASIL", "docs": ("srs", "sad"), "merged_into": "safety_req",
             "provided_text": "已提供功能安全设计要求，ASIL 和安全需求以它为准"},
}
# 范围决定 is gone (user decision 2026-12-29: nearly all of it was left at its default): the agent settles these from the
# inputs (the skills' 设计决定从输入确定), a person who wants something particular writes it in 补充说明 or adds a file.
# The names stay for tasks made before, whose choices are read as a 补充说明 (task_note).
OLD_DECISIONS = {"tara": "网络安全 TARA", "sw_arch": "软件架构 / SWC 分解", "nvm": "NVM 数据字典", "bootloader": "Bootloader",
                 "coding_std": "编码 / 设计规范", "autosar": "架构平台（是否采用 AUTOSAR）",
                 "product_line": "多项目产品线 / 可配置", "rtos": "RTOS / 调度选择", "resources": "CPU 负载 / 内存映射",
                 "watchdog": "看门狗 / 故障处理", "api": "组件 API 契约"}


def docs_of(kind: str) -> tuple[str, ...]:
    return DOCS_OF[kind]


def first_step(kind: str) -> str:
    """The first automatic step of a task of this kind."""
    return "gen_trace" if is_trace(kind) else GEN[docs_of(kind)[0]]


def missing_text(kind: str, key: str) -> str:
    """What happens without an optional input (shown in its row)."""
    if kind == TRACE_ONLY and key == "sys_arch":
        return "追溯矩阵的系统架构两页写「未提供系统架构」，只做系统需求的双向追溯"
    if kind == SWDD_TRACE and key == "sad_doc":
        return "组件取自各 SWDD 里写明的所属组件，还没有详设的组件不会列为未追溯"
    return INPUTS[key].get("missing_text", "")


DOC_OUT = {doc: projects.ASPICE_OUT[doc] for doc in ("srs", "sad", "swdd")}


def default_out(base: str | Path, doc: str) -> str:
    """Where a document goes by default: <当前工程目录>/aspice/swe.1 (SRS), …/swe.2 (SAD), …/swe.3 (SWDD)."""
    return (Path(base) / DOC_OUT[doc]).as_posix() if str(base).strip() else ""


def out_dir(task: dict[str, Any], doc: str) -> str:
    """The output folder of one document of the task (joint design writes the SRS and the SAD to different
    folders); tasks from before per-document folders have only output_dir."""
    return ((task.get("output_dirs") or {}).get(doc) or task.get("output_dir") or "").strip()


# the inputs a design task takes from 项目信息 (read-only on the page, user request 2026-12-23): key -> document
PROJECT_INPUTS = {"srs": "srs", "sad_doc": "sad"}


def bind_project(task: dict[str, Any], project: dict[str, Any] | None) -> dict[str, Any]:
    """Point a design task at its project's 项目信息 (user request 2026-12-23): the root is the repository; the SRS
    / SAD go into the registered file (updated in place, `targets`), else aspice/swe.1 / swe.2 (registered when
    done); the SWDD into the project's 软件详细设计 folder; the registered SRS (for a SAD) / SAD (for an SWDD) is the
    input. Done on the page and again when the task starts, so a later change in 项目信息 is followed. A task
    without a registered project (made before 2026-12-23 for any folder) keeps its own paths.
    Once the task has its worktree (task["work"], 2026-12-24) every path is in there, not in the repository folder."""
    repo = (project or {}).get("repo") or ""
    if not repo:
        return task
    root = (task.get("work") or {}).get("worktree") or repo
    here = {**project, "repo": root}                 # the registered relative paths, in the task's own checkout
    task["root"] = Path(root).as_posix()
    if root != repo:                                 # what the page chose in the repository folder: the same files there
        task["inputs"] = projects.into_worktree(task.get("inputs") or {}, repo, root)
    outs, targets = {}, {}
    for doc in docs_of(task["kind"]):
        if doc == "swdd":
            outs[doc] = projects.abs_dir(here, projects.swdd_dir(project, repo, project.get("target_branch") or ""))
            continue
        f = projects.doc_file(here, doc)
        if f:
            outs[doc], targets[doc] = Path(f).parent.as_posix(), Path(f).as_posix()
        else:
            outs[doc] = default_out(root, doc)
    trace_only = is_trace(task["kind"])
    task["output_dirs"], task["targets"] = outs, ({} if trace_only else targets)
    inputs = task.setdefault("inputs", {})
    for key, doc in PROJECT_INPUTS.items():
        if key in input_keys(task["kind"]):
            row = inputs.get(key) or {}
            if trace_only and row.get("source") == "手动选择" and row.get("paths"):
                continue                             # 只生成追溯矩阵: another SRS / SAD may be chosen (2026-12-24)
            f = projects.doc_file(here, doc)
            inputs[key] = {"paths": [f] if f else [], "candidates": [], "source": "项目信息" if f else ""}
    return task


def input_keys(kind: str) -> list[str]:
    """The input rows of a task of this kind, in display order. Joint: the SRS is passed on from the first step."""
    if is_trace(kind):
        return list(TRACE_INPUTS[kind])
    docs = docs_of(kind)
    keys = [k for k, v in INPUTS.items() if set(v["docs"]) & set(docs) and not v.get("only")]
    if kind == "joint":
        keys.remove("srs")
    return keys


def takes_note(kind: str) -> bool:
    """补充说明 on the page: the kinds whose documents are written from requirements."""
    return kind in ("srs", "sad", "joint")


def task_note(task: dict[str, Any]) -> str:
    """What the user asks of the document in words (补充说明). A task from before 2026-12-29 has scope decisions
    instead: what a person settled there, in words; 标 TBD said nothing."""
    if "note" in task or not takes_note(task["kind"]):
        return (task.get("note") or "").strip()
    lines = []
    for k, label in OLD_DECISIONS.items():
        dec = (task.get("decisions") or {}).get(k) or {}
        text = (dec.get("text") or "").strip() if dec.get("choice") == "decision" else ""
        if dec.get("choice") == "na":
            text = "不采用 AUTOSAR" if k == "autosar" else "本期不涉及"
        if text:
            lines.append(f"{label}：{text}")
    return "\n".join(lines)


def merged_decision(key: str) -> str:
    """The decision made in input row `key` ('' for none): 功能安全设计要求 → hara."""
    return next((k for k, v in DECISIONS.items() if v.get("merged_into") == key), "")


def input_choice(decisions: dict[str, Any], key: str) -> str:
    """标 TBD / 本期不涉及 of an input row without a file; a merged row falls back to the decision's earlier choice
    (tasks and remembered choices from before the merge)."""
    for k in (key, merged_decision(key)):
        c = (decisions.get(k) or {}).get("choice") if k else None
        if c in ("tbd", "na"):
            return c
    return "tbd"


def required_inputs(kind: str, word: bool, trace: bool = False) -> list[str]:
    """`word` adds nothing: the company forms are optional (none: the skill's built-in layout)."""
    if is_trace(kind):
        return list(TRACE_REQUIRED[kind])
    docs = set(docs_of(kind))
    out = [k for k in input_keys(kind) if set(INPUTS[k]["required"]) & docs]
    if trace:
        out += [k for k in input_keys(kind) if INPUTS[k].get("trace_only") and k not in out]
    return out


def shown_inputs(kind: str, trace: bool, word: bool = False) -> list[str]:
    """The input rows to show: the 追溯矩阵 templates only when the matrix is asked for, the company forms only when
    Word is."""
    if is_trace(kind):
        return input_keys(kind)
    keys = [k for k in input_keys(kind) if (trace or not INPUTS[k].get("trace_only"))
            and (word or not INPUTS[k].get("word_only"))]
    first = required_inputs(kind, word)              # what must be there comes first (templates keep their place)
    return sorted(keys, key=lambda k: k not in first)


def doc_names():
    """The skills' rules for recognising a company document by its name (doc_names.py, shared with the skills so the
    workbench and a skill used on its own find the same files). Form numbers are not used (user, 2026-12-20)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("doc_names", SKILLS / "srs-generator" / "scripts" / "doc_names.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FORM_WORD = re.compile(r"模板|模版|template", re.I)


def pick_forms(found: dict[str, list[str]]) -> dict[str, list[str]]:
    """Several files recognised as one company form: the ones called a template, when there are any (the others are the
    project's own documents of that name); of several left, those the skill can use; when that leaves one, it is
    chosen, else a person picks (user, 2026-12-20). Opening each file is what a scan took its time for (8 files, 6
    seconds, 2026-12-29): side by side, and a .doc not converted yet is left for the task to check."""
    from concurrent.futures import ThreadPoolExecutor
    for doc, key in TEMPLATE_KEY.items():
        paths = found.get(key) or []
        if len(paths) > 1:
            paths = found[key] = [p for p in paths if FORM_WORD.search(Path(p).name)] or paths
        if len(paths) > 1:
            with ThreadPoolExecutor(4) as pool:
                bad = list(pool.map(lambda p: unconverted(p) is False and check_template(doc, p), paths))
            usable = [p for p, b in zip(paths, bad) if not b]
            if usable:
                found[key] = usable
    return found


def remembered_templates(h: Home) -> dict[str, str]:
    """The company forms used last (they usually live outside the project, so a scan of the root misses them)."""
    try:
        data = json.loads(h.design_templates.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in TEMPLATE_KEY.values() and Path(v).is_file()}


def remember_templates(h: Home, inputs: dict[str, Any]) -> None:
    data = remembered_templates(h)
    for key in TEMPLATE_KEY.values():
        p = next(iter((inputs.get(key) or {}).get("paths") or []), "")
        if p:
            data[key] = p
    h.design_templates.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(h.design_templates, json.dumps(data, ensure_ascii=False, indent=2))


def _form_cache(path: str) -> Path:
    """Where a .doc form's .docx is kept: by content, the copy in a task's worktree is the file chosen on the page."""
    import hashlib
    import tempfile
    try:
        key = Path(path).read_bytes()
    except OSError:
        key = path.encode("utf-8")
    return Path(tempfile.gettempdir()) / "req_pipeline_templates" / hashlib.sha1(key).hexdigest()[:12]


def unconverted(path: str) -> bool:
    """A .doc that Word or LibreOffice would have to convert first (many seconds): done by the task, not the page."""
    return Path(path).suffix.lower() == ".doc" and not (_form_cache(path) / f"{Path(path).stem}.docx").is_file()


_CHECKED: dict[tuple, list[str]] = {}               # (form, path, time, size) -> check_template's answer


def check_template(form: str, path: str) -> list[str]:
    """`_check_template`, asked once per file and version of it."""
    try:
        st = Path(path).stat()
    except OSError:
        return _check_template(form, path)
    key = (form, path, st.st_mtime_ns, st.st_size)
    if key not in _CHECKED:
        found = _check_template(form, path)
        if any(x.startswith("检查模板") for x in found):         # timed out / failed: not an answer about the file
            return found
        _CHECKED[key] = found
    return _CHECKED[key]


def _check_template(form: str, path: str) -> list[str]:
    """Problems that keep `path` from being the shell of a `form` ("srs" / "sad" / "swdd") document: the skill's
    template_shell.py checks its chapters against the version the skill is aligned with."""
    script = SKILLS / FORM_SKILL[form] / "scripts" / "template_shell.py"
    cache = _form_cache(path)
    for done in cache.glob("*.docx"):            # same content: a newer date (a fresh checkout) is no reason to convert again
        os.utime(done)
    try:                                         # cache: a .doc is converted once, not on every scan and submit
        r = subprocess.run([sys.executable, "-X", "utf8", str(script), "--check", form, path, str(cache)],
                           capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except subprocess.TimeoutExpired:
        return [f"检查模板超时：{Path(path).name}"]
    data = _json_in(r.stdout)
    if "ok" not in data:
        return [f"检查模板失败：{(r.stderr or r.stdout).strip()[-300:]}"]
    return data.get("problems") or []


# ------------------------------------------------------------------ script discovery
def _run_discover(skill: str, root: Path) -> dict[str, Any]:
    script = SKILLS / skill / "scripts" / "discover_inputs.py"
    # -X utf8: the scripts print with the console encoding otherwise (GBK on Chinese Windows) and every Chinese
    # path comes back garbled, so each found file looked missing
    r = subprocess.run([sys.executable, "-X", "utf8", str(script), str(root), "--json"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:] or f"{script.name} 退出码 {r.returncode}")
    return json.loads(r.stdout)


SRC_EXTS = (".c", ".h")
SKIP_PARTS = {"unit_test", "build", "node_modules", "swdd", "aspice", "cmock", "unity"}


def _skipped(rel: str) -> bool:
    parts = [p.lower() for p in rel.split("/")[:-1]]
    return any(p in SKIP_PARTS or p.startswith((".", "debug", "release")) for p in parts)


CHAINED = ("srs", "sad_doc")        # a design step's input that an earlier design step writes into aspice/swe.N


def is_output(path: str | Path, root: str | Path | None = None) -> bool:
    """A file the workbench wrote (aspice/swe.N/..., the 集成 board's aspice/release/<版本>/...) or one of the
    skills' caches (.template/ ...). Their names look like inputs (a deliverable "...-Trace the matrix-SWE.5.xlsx" was
    taken for a communication matrix, the converted template copies under aspice/swe.3/<module>/.template/ for the 037
    form; demo-fw run, 2026-12-20; the integration test deliverables copied into aspice/release/V1.0.0/集成测试/ for
    the SWE.5 template folder, integration demo, 2026-12-21). A dot folder counts only below `root`: the project itself
    may lie in one (2026-12-29)."""
    p = Path(path).as_posix().lower()
    return bool(re.search(r"(^|/)aspice/(swe\.\d|release)(/|$)", p) or re.search(r"(^|/)\.[^/]+/", _below(p, root)))


def _below(path: str, root: str | Path | None) -> str:
    """The part of a path below `root` (the whole path when it is not in there)."""
    r = Path(root).as_posix().lower().rstrip("/") + "/" if root else ""
    return path[len(r):] if r and path.lower().startswith(r) else path


def drop_outputs(found: dict[str, list[str]], root: str | Path | None = None) -> dict[str, list[str]]:
    """The scan's candidates without the workbench's own files; the inputs one design step hands to the next (an SRS
    for the SAD, a SAD for the SWDD) keep their Markdown source, not the rendered copy or the Word file made
    from it."""
    out = {}
    for key, paths in found.items():
        keep = []
        for p in paths:
            if not is_output(p, root):
                keep.append(p)
            elif key in CHAINED and p.lower().endswith(".md") and not p.lower().endswith(".rendered.md") \
                    and "/." not in "/" + _below(Path(p).as_posix(), root):
                keep.append(p)
        out[key] = keep
    return out


def _files_in(root: Path) -> list[str]:
    """Paths (relative to `root`) of the files in the folder: git's list (tracked and untracked, not ignored) for a
    repository, else a walk that skips build and tool folders."""
    if (root / ".git").exists():
        try:
            return projects._working_files(root)
        except Exception:                           # not usable as a repository: walk it
            pass
    out: list[str] = []
    for dp, dns, fns in os.walk(root):
        rel = Path(dp).relative_to(root).as_posix()
        dns[:] = [d for d in dns if not _skipped(f"{d}/x")]
        out += [f if rel == "." else f"{rel}/{f}" for f in fns]
        if len(out) > 50_000:
            break
    return out


def source_files(root: str | Path) -> list[str]:
    """Absolute paths of the C sources and headers under `root` (for the cscope database of an SWDD run)."""
    root = Path(root)
    return [(root / f).as_posix() for f in _files_in(root) if f.lower().endswith(SRC_EXTS) and not _skipped(f)]


def find_modules(root: str | Path, roots: list[str] | None = None) -> list[str]:
    """The module folders under `root`: the direct sub-folders of the module roots (the project's setting, else the
    ones recognised like the project page does: src, Source, ...) that hold C sources; without module roots, every
    folder that holds C sources (its SRC / Inc sub-folders are part of it). Absolute paths."""
    return _modules_and_files(root, roots)[0]


# sub-folders that only sort a module's files: Volt/SRC/volt_prg.c belongs to the module Volt, not to a module "SRC"
LAYOUT = {"src", "source", "sources", "inc", "include", "includes"}


def _whole_modules(folders: set[str]) -> list[str]:
    """`folders` with a module's SRC / Inc sub-folders counted as the module; one that holds modules itself
    (App/Source/<module>/) and a top-level src stay."""
    out = set()
    for f in folders:
        up = f.rpartition("/")[0]
        sorting = f.rsplit("/", 1)[-1].lower() in LAYOUT and up
        out.add(up if sorting and not any(x.startswith(f + "/") for x in folders) else f)
    return sorted(out)


def _modules_and_files(root: str | Path, roots: list[str] | None = None) -> tuple[list[str], list[str]]:
    root = Path(root)
    src = [f for f in _files_in(root) if f.lower().endswith(SRC_EXTS) and not _skipped(f)]
    roots = [str(r).strip("/") for r in roots or [] if str(r).strip()] or projects.detect_module_roots(src)
    mods = projects.modules_in(src, roots) if roots else _whole_modules({f.rsplit("/", 1)[0] for f in src if "/" in f})
    return [(root / m).as_posix() for m in mods], src


def modules_by_origin(root: str | Path, roots: list[str] | None = None) -> tuple[list[str], dict[str, str]]:
    """(the module folders, {folder: 供应商代码 / 工具生成} for those that get no detailed design and no unit test)."""
    mods, src = _modules_and_files(root, roots)
    return mods, code_origin.of_folders(root, src, mods)


def code_folders(root: str | Path, roots: list[str] | None = None) -> tuple[list[str], dict[str, str]]:
    """Like `modules_by_origin`, with every other folder that holds C sources after the modules: a SAD names components
    below them too (module root Source, component folder Source/HAL/Volt)."""
    mods, src = _modules_and_files(root, roots)
    every = _whole_modules({f.rsplit("/", 1)[0] for f in src if "/" in f})
    out = list(dict.fromkeys(mods + [(Path(root) / m).as_posix() for m in every]))
    return out, code_origin.of_folders(root, src, out)


def _found(out: dict[str, list[str]], root: Path, autosar: str = "") -> dict[str, Any]:
    """The result of a scan: the workbench's own files dropped, one file per document content (input_files.py).
    "notes" says per row which copies, versions and check lists there were."""
    out, notes = drop_outputs(out, root), {}
    for key, paths in out.items():
        spec = INPUTS[key]
        if spec.get("dir") or len(paths) < 1:
            continue
        t = input_files.tidy(paths, checklists=not (spec.get("trace_only") or spec.get("word_only")))
        out[key] = t["keep"]
        notes[key] = {k: t[k] for k in ("copies", "left_out") + (("groups",) if spec.get("multi") else ()) if t[k]}
    return {"inputs": pick_forms(out), "notes": {k: v for k, v in notes.items() if v}, "autosar": autosar, "error": ""}


def _scan_swdd(root: Path, project: dict[str, Any] | None) -> dict[str, Any]:
    """软件详细设计: the modules and the SAD to check against. The module roots and the SAD of the project are used
    when the root is the project's own folder."""
    own = bool(project and project.get("repo") and projects.same_path(project["repo"], root))
    out: dict[str, list[str]] = {k: [] for k in input_keys("swdd")}
    try:
        mods, vendor = modules_by_origin(root, (project or {}).get("module_roots") if own else None)
        out["modules"] = [m for m in mods if m not in vendor]
    except OSError as e:
        return {"inputs": out, "autosar": "", "error": f"识别模块失败：{e}"}
    sads = []
    configured = ((project or {}).get("docs") or {}).get("sad") if own else ""
    if configured and (root / configured).is_file():
        sads.append((root / configured).as_posix())
    folder = root / DOC_OUT["sad"]
    if folder.is_dir():
        sads += sorted(p.as_posix() for p in folder.glob("*.md") if not p.name.endswith(".rendered.md"))
    out["sad_doc"] = list(dict.fromkeys(sads))
    try:
        dn = doc_names()
        files = _files_in(root)
        out["swdd_trace_template"] = [(root / f).as_posix() for f in files if dn.kind_of(f) == "swdd_trace"]
        out["swdd_template"] = [(root / f).as_posix() for f in files if dn.kind_of(f) == "swdd_form"]
    except OSError:
        pass
    return {**_found(out, root), "vendor": vendor}


def scan(kind: str, root: str | Path, project: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the skills' discover_inputs.py on `root` and turn the result into candidate files per input row.
    Returns {"inputs": {key: [absolute paths]}, "autosar": hints text, "error": ""}. Only scripts decide what
    matches (rule: no model in file discovery); a script failure is reported, never handed to a model.
    软件详细设计 lists the module folders instead (`project`: the 当前工程's settings, for its module roots)."""
    root = Path(root)
    out: dict[str, list[str]] = {k: [] for k in input_keys(kind)}
    autosar = ""
    if not root.is_dir():
        return {"inputs": out, "autosar": "", "error": f"目录不存在：{root}"}
    if kind == "swdd":
        return _scan_swdd(root, project)
    if kind == SWDD_TRACE:
        return _scan_swdd_trace(root, project)
    try:
        for doc in docs_of(kind):
            res = _run_discover(DOC_SKILL[doc], root)
            found = res.get("found") or {}
            for key in out:
                cat = INPUTS[key]["cats"].get(doc)
                if not cat:
                    continue
                for rel in found.get(cat) or []:
                    p = (root / rel)
                    if INPUTS[key].get("dir"):
                        p = p.parent
                    elif INPUTS[key].get("exts") and p.suffix.lower() not in INPUTS[key]["exts"]:
                        continue
                    if any(x in p.name.lower() for x in INPUTS[key].get("exclude", ())):
                        continue
                    s = p.as_posix()
                    if s not in out[key]:
                        out[key].append(s)
            h = res.get("autosar_hints") or {}
            if h.get("arxml_count") or h.get("rte_files") or len(h.get("bsw_module_dirs") or []) >= 3:
                autosar = ("ARXML %d 个；" % h.get("arxml_count", 0) if h.get("arxml_count") else "") + \
                          ("BSW 模块目录：" + "、".join(h.get("bsw_module_dirs") or []) if h.get("bsw_module_dirs") else "")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        return {"inputs": out, "autosar": autosar, "error": f"脚本识别失败：{e}"}
    if "code_root" in out:
        try:
            out["code_root"] = find_code_root(root, kind, out["code_root"])
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            return {"inputs": out, "autosar": autosar, "error": f"脚本识别失败：{e}"}
    for key in out:                       # a folder that contains another candidate folder: keep the outermost
        if INPUTS[key].get("dir"):
            dirs = sorted(out[key], key=len)
            out[key] = [d for d in dirs if not any(d != o and d.startswith(o.rstrip("/") + "/") for o in dirs)]
    return _found(out, root, autosar)


def find_code_root(root: Path, kind: str, found: list[str]) -> list[str]:
    """已有源码目录 (user decision 2026-12-25: with code in the project its logic and parameters are followed): the
    sad-generator script's code roots (build / entry markers such as main.c, a Makefile), for an SRS too; code
    without such a marker: the project root itself."""
    if not found and "sad" not in docs_of(kind):
        res = _run_discover("sad-generator", root)
        found = [(root / rel).parent.as_posix() for rel in (res.get("found") or {}).get("code_root") or []]
    if not found and any(f.lower().endswith(SRC_EXTS) and not _skipped(f) for f in _files_in(root)):
        found = [root.as_posix()]
    return found


SWDD_NAME = re.compile(r"software_detailed_design|详细设计", re.I)


def _scan_swdd_trace(root: Path, project: dict[str, Any] | None) -> dict[str, Any]:
    """软件详细设计追溯矩阵: the SAD and the 042 template as for an SWDD task, and the existing SWDDs (named like one,
    in any folder, the workbench's aspice/swe.3/<模块>/ included; no templates, no rendered copies)."""
    base = _scan_swdd(root, project)
    out = {k: list(base["inputs"].get(k) or []) for k in input_keys(SWDD_TRACE)}
    try:
        dn = doc_names()
        exts = INPUTS["swdd_docs"]["exts"]
        out["swdd_docs"] = [(root / f).as_posix() for f in _files_in(root)
                            if SWDD_NAME.search(Path(f).name) and Path(f).suffix.lower() in exts
                            and not f.lower().endswith(".rendered.md") and "模板" not in f and "template" not in f.lower()
                            and not dn.kinds_of(f) == ["swdd_trace"] and "/." not in f"/{f}"]
    except OSError as e:
        return {"inputs": out, "autosar": "", "error": f"识别详细设计文档失败：{e}"}
    if base.get("error"):
        return {"inputs": out, "autosar": "", "error": base["error"]}
    # the other rows were tidied in _scan_swdd; the workbench's own SWDDs (aspice/swe.3) stay: here they are the input
    t = input_files.tidy(out["swdd_docs"])
    out["swdd_docs"] = t["keep"]
    notes = {k: t[k] for k in ("copies", "left_out", "groups") if t[k]}
    return {"inputs": out, "notes": {**(base.get("notes") or {}), **({"swdd_docs": notes} if notes else {})},
            "autosar": "", "error": ""}


def merge_scan(old: dict[str, Any], found: dict[str, list[str]], notes: dict[str, Any] | None = None) -> dict[str, Any]:
    """New input rows from a scan, keeping hand-picked files (rule: a rescan keeps manual choices). A row with one
    candidate selects it; with several, a person picks (no guessing between versions). `notes`: the scan's copies,
    versions and check lists per row."""
    rows = {}
    for key, cands in found.items():
        prev = (old or {}).get(key) or {}
        removed = prev.get("removed") or []        # files a person took out: a rescan does not bring them back
        if prev.get("source") in ("手动选择", "工程引用") and prev.get("paths"):
            rows[key] = {**prev, "candidates": cands}
            continue
        extra = dict((notes or {}).get(key) or {})
        taken = [p for p in prev.get("taken") or [] if p in extra.get("left_out", [])]     # 仍要采用: still taken
        if taken:
            extra["left_out"] = [p for p in extra["left_out"] if p not in taken]
            extra["taken"] = taken
        if prev.get("both"):
            extra["both"] = prev["both"]
        none = {k: v for k, v in (prev.get("none") or {}).items()              # 都不用: until another file turns up
                if set(cands if not k else (extra.get("groups") or {}).get(k) or [""]) <= set(v)}
        if none:
            extra["none"] = none
            cands = [c for c in cands if not any(c in v for v in none.values())]
        multi = INPUTS[key].get("multi") and not INPUTS[key].get("pick")     # modules: one by default, never all
        left = [c for c in cands if c not in removed]
        paths = (list(left) if (multi and left) else (left[:1] if len(left) == 1 else [])) + taken
        rows[key] = {"paths": paths, "candidates": cands, "source": "脚本匹配" if paths else "", "removed": removed,
                     **extra}
    return rows


def remove_path(row: dict[str, Any], path: str) -> dict[str, Any]:
    """Take one file out of an input row (the × after it); remembered so that a rescan does not add it again."""
    paths = [p for p in row.get("paths") or [] if p != path]
    removed = list(dict.fromkeys((row.get("removed") or []) + [path]))
    return {**row, "paths": paths, "removed": removed, "source": row.get("source", "") if paths else ""}


# ------------------------------------------------------------------ gaps
def _stage(kind: str, docs: tuple[str, ...]) -> str:
    """适用阶段 of a row: the kind's own stage, or for joint design the stage(s) of the documents the row concerns."""
    if kind != "joint":
        return KIND_SWE[kind]
    mine = [d for d in ("srs", "sad") if d in docs]
    return "两阶段" if len(mine) == 2 else KIND_SWE[mine[0] if mine else "sad"]


def module_list(task: dict[str, Any]) -> list[tuple[str, str]]:
    """(module name, source folder) of a 软件详细设计 task, in the order chosen; the name is the folder's name."""
    paths = ((task.get("inputs") or {}).get("modules") or {}).get("paths") or []
    return [(Path(p).name, Path(p).as_posix()) for p in paths]


def doc_prefix(task: dict[str, Any]) -> str:
    """The SWDD file prefix: the one chosen, else the project's name, else the root folder's name."""
    return safe_filename(task.get("prefix") or task.get("project") or Path(task.get("root") or "").name) or "SWDD"


def swdd_md(task: dict[str, Any], module: str) -> Path:
    """<输出目录>/<模块>/<前缀>_<模块>_Software_Detailed_Design_Document_EN.md (swdd-generator's naming)."""
    return Path(out_dir(task, "swdd")) / module / f"{doc_prefix(task)}_{module}_Software_Detailed_Design_Document_EN.md"


def gap_rows(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Every input row of the task, with what was found and how it will be handled. state: found / passed (joint SRS) / missing / several / required (missing and needed)."""
    kind, inputs, decisions = task["kind"], task.get("inputs") or {}, task.get("decisions") or {}
    required = set(required_inputs(kind, task.get("word", False), task.get("trace", False)))
    rows = []
    if kind == "joint":
        rows.append({"key": "srs", "label": "软件需求规范 SRS", "stage": "SWE.2", "state": "passed",
                     "choice": "provided", "text": "使用本次生成的 SRS", "required": True, "kind": "input"})
    for key in shown_inputs(kind, task.get("trace", False), task.get("word", False)):
        spec, row = INPUTS[key], inputs.get(key) or {}
        paths = row.get("paths") or []
        stage = _stage(kind, spec["docs"])
        if paths:
            state = "found"
        elif len(row.get("candidates") or []) > 1:
            state = "several"
        else:
            state = "required" if key in required else "missing"
        choice = "provided" if paths else input_choice(decisions, key)
        if not paths and (missing_text(kind, key) or (kind == "swdd" and key not in required)):
            choice = "na"                               # optional, with a fixed consequence (SAD: no deviation check)
        rows.append({"key": key, "label": spec["label"], "stage": stage, "state": state, "paths": paths,
                     "candidates": row.get("candidates") or [], "source": row.get("source", ""),
                     "choice": choice, "text": "" if paths else (missing_text(kind, key) or ("不使用" if kind == "swdd" else "")),
                     "required": key in required, "kind": "input"})
    return rows


def input_rows(task: dict[str, Any]) -> list[dict[str, str]]:
    """Every file and folder chosen for the task (输入文件 on its page)."""
    return [task_inputs.row(r["label"], p, r.get("source", "")) for r in gap_rows(task) for p in r.get("paths") or []]


def updated_rows(task: dict[str, Any]) -> list[dict[str, str]]:
    """The documents that were there before and are updated by the task: the copies made when it started."""
    if is_trace(task["kind"]) or not task.get("backup"):
        return []
    old = [earlier_md(task, doc) for doc in docs_of(task["kind"]) if doc != "swdd"]
    if "swdd" in docs_of(task["kind"]):
        old += [f.as_posix() for name, _ in module_list(task)
                if (f := Path(task["backup"]) / "swdd" / name / swdd_md(task, name).name).is_file()]
    return [task_inputs.row("原来的文档（在它上面更新）", f) for f in old if f]


def missing_labels(task: dict[str, Any]) -> list[str]:
    """The input rows nothing was chosen for."""
    return [r["label"] for r in gap_rows(task) if not r.get("paths") and r["state"] != "passed"]


def row_decisions(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The decisions made in an input row, under the key the skills read (功能安全设计要求 → `hara`)."""
    if is_trace(task["kind"]):
        return []
    return [{"key": k, "label": DECISIONS[k]["label"], "choice": r["choice"],
             "text": DECISIONS[k]["provided_text"] if r.get("paths") else ""}
            for r in gap_rows(task) if (k := merged_decision(r["key"]))]


def problems_before_start(task: dict[str, Any]) -> list[str]:
    """Why the task cannot be queued yet (the 确认并生成 button stays disabled)."""
    out = []
    for doc in docs_of(task["kind"]):
        if not out_dir(task, doc):
            out.append(f"没有选{DOC_NAME[doc]}的输出目录")
    if task["kind"] == "swdd":
        seen: dict[str, list[str]] = {}
        for name, path in module_list(task):
            seen.setdefault(name.lower(), []).append(path)
        for paths in seen.values():                 # <输出目录>/<模块>/ would be written twice
            if len(paths) > 1:
                out.append(f"模块文件夹同名，SWDD 会写到同一个目录：{'、'.join(paths)}")
    for r in gap_rows(task):
        if r["kind"] == "input" and r["state"] == "required":
            out.append(f"缺少必需输入：{r['label']}")
        elif r["kind"] == "input" and r["state"] == "several" and r["key"] in required_inputs(
                task["kind"], task.get("word", False), task.get("trace", False)):
            out.append("请选择要生成详细设计的模块" if INPUTS[r["key"]].get("pick") else f"{r['label']} 有多个候选，请选定一个")
        if r["kind"] == "input":                       # which version: a person decides (2026-12-29)
            for files in input_files.open_groups((task.get("inputs") or {}).get(r["key"]) or {}).values():
                out.append(f"{r['label']}：{input_files.group_text(files)}（{Path(files[0]).name}）")
    for key, row in (task.get("inputs") or {}).items():
        for p in row.get("paths") or []:
            if not Path(p).exists():
                out.append(f"{INPUTS.get(key, {}).get('label', key)} 的文件已不存在，请重新选择：{p}")
    return out


def problems_before_resume(task: dict[str, Any], step: str) -> list[str]:
    """The same for a run that goes on at `step`. 按意见修改 and 校验与输出 work on a document already generated: an input
    that became required after it was generated does not stop them (HSI and 通信矩阵, 2026-12-29)."""
    out = problems_before_start(task)
    return [x for x in out if not x.startswith("缺少必需输入")] if step in ("revise", "export") else out


# ------------------------------------------------------------------ store
class DesignStore:
    def __init__(self, h: Home):
        self.h = h
        self.dir = h.designs
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def path(self, did: str) -> Path:
        return self.dir / f"{did}.json"

    def load(self, did: str) -> dict[str, Any]:
        with self._lock:
            p = self.path(did)
            if not p.exists():
                raise KeyError(f"没有这个设计任务：{did}")
            return _read(p)

    def save(self, task: dict[str, Any]) -> None:
        with self._lock:
            task["updated_at"] = now_iso()
            _atomic_write(self.path(task["id"]), json.dumps(task, ensure_ascii=False, indent=2))

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [_read(p) for p in self.dir.iterdir() if ID_RE.match(p.name)]
        return sorted(items, key=lambda t: int(t["id"][3:]))

    def create(self, *, kind: str, title: str, project: str, root: str, output_dir: str = "", word: bool,
               inputs: dict[str, Any], decisions: dict[str, Any] | None = None, actor: str = "human",
               output_dirs: dict[str, str] | None = None, prefix: str = "", trace: bool = False,
               ids: dict[str, str] | None = None, version: str = "V0.1", note: str = "") -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(kind)
        with self._lock:
            nums = [int(m.group(1)) for p in self.dir.iterdir() if (m := ID_RE.match(p.name))]
            did = f"DS-{(max(nums) + 1) if nums else 1:03d}"
            task = {"id": did, "kind": kind, "title": title.strip() or Path(root).name, "project": project,
                    "root": Path(root).as_posix() if root else "",
                    "output_dirs": {d: Path((output_dirs or {}).get(d) or output_dir).as_posix()
                                    for d in DOCS_OF[kind] if (output_dirs or {}).get(d) or output_dir},
                    "word": bool(word), "trace": bool(trace), "inputs": inputs, "decisions": decisions or {},
                    "status": "draft", **({"note": note.strip()} if note.strip() else {}),
                    **({"prefix": prefix.strip()} if kind == "swdd" else {}),
                    **({"ids": projects.id_scheme({"ids": ids})} if ids else {}),
                    "version": projects.doc_version(version) or "V0.1",
                    "history": [], "runs": [], "results": {}, "created_at": now_iso()}
            self.transition(task, "draft", actor, "新建")
            return task

    def transition(self, task: dict[str, Any], to: str, actor: str, note: str = "") -> None:
        with self._lock:
            frm = task.get("status") if task.get("history") else None
            task["status"] = to
            task["history"].append({"time": now_iso(), "actor": actor, "from": frm, "to": to, "note": note})
            self.save(task)


class ActionError(Exception):
    """A design task action that is not possible in its current state (shown to the user as is)."""


# ------------------------------------------------------------------ tools for Word output
def plantuml_shim(h: Home, cfg: dict[str, Any]) -> tuple[str | None, str]:
    """A folder to put first on PATH so that `plantuml` runs (render_diagrams.py calls it by name), and a problem
    text ("" when fine). Uses the plantuml command when there is one; else a jar (projects.yaml tools.plantuml_jar,
    $PLANTUML_JAR, or a .jar listed on PATH) run with java through a plantuml.cmd written into <home>/tools."""
    if shutil.which("plantuml"):
        return None, ""
    jar = (cfg.get("tools") or {}).get("plantuml_jar") or os.environ.get("PLANTUML_JAR", "")
    if not jar:
        jar = next((p for p in os.environ.get("PATH", "").split(os.pathsep)
                    if p.lower().endswith(".jar") and "plantuml" in Path(p).name.lower() and Path(p).is_file()), "")
    if not jar or not Path(jar).is_file():
        return None, "找不到 PlantUML（没有 plantuml 命令，也没有在 projects.yaml 的 tools.plantuml_jar 里配置 jar）"
    java = shutil.which("java")
    if not java:
        return None, "找到了 PlantUML 的 jar，但找不到 java"
    d = h.root / "tools" / "bin"
    d.mkdir(parents=True, exist_ok=True)
    (d / "plantuml.cmd").write_text(f'@"{java}" -jar "{jar}" %*\r\n', encoding="utf-8")
    return str(d), ""


def python_package(module: str) -> str:
    """"" when the workbench's Python can import `module`, else why not. The skills' Word scripts run with this
    interpreter; it once lacked python-docx, so Word output could only fail (cairosvg also needs the Cairo library)."""
    try:
        __import__(module)
        return ""
    except ImportError as e:
        return f"缺少 Python 包（{e.name or module}）"
    except OSError as e:                            # cairosvg: the package is there, libcairo is not
        return f"{module} 找不到运行库：{str(e)[:120]}"


PIP_NAME = {"docx": "python-docx", "PIL": "Pillow", "cairosvg": "cairosvg"}


def tools_status(h: Home, cfg: dict[str, Any], kind: str = "") -> list[tuple[str, bool, str]]:
    """(tool, usable, note) for Word output, for req doctor and the design pages. `kind` "" lists all of them."""
    _, puml = plantuml_shim(h, cfg)
    out = [("PlantUML", not puml, puml or "可以渲染 PlantUML 图（SAD、SWDD 的图）"),
           ("Mermaid（mmdc）", bool(shutil.which("mmdc")), "可以渲染 Mermaid 图" if shutil.which("mmdc")
            else "找不到 mmdc：npm install -g @mermaid-js/mermaid-cli")]
    mods = ("docx", "PIL") + (("cairosvg",) if kind in ("", "swdd") else ())
    for m in mods:
        why = python_package(m)
        out.append((PIP_NAME[m], not why, why + f"：重新运行安装脚本，或 pip install {PIP_NAME[m]}" if why
                    else "可以使用"))
    office = shutil.which("soffice") or shutil.which("libreoffice")
    out.append((".doc 模板转换", True, "LibreOffice" if office else "选了 .doc 模板时用 Word 转换（没装 Word 时请先另存为 .docx）"))
    return out


def gen_tools_status(kind: str) -> list[tuple[str, bool, str]]:
    """Tools the generation itself uses (not Word): cscope for 软件详细设计 (the skill finds callers with it)."""
    if kind not in ("", "swdd"):
        return []
    from orchestrator import cscope_tool
    ok, why = cscope_tool.check()
    then = ("任务开始时会自动安装，装不上时任务停下并说明原因" if os.name == "nt" else
            "请先用系统包管理器安装 cscope，没有时任务会停下")
    return [("cscope", ok, f"可以分析函数调用关系（{why}）" if ok else f"{why}。软件详细设计必须用它分析函数调用关系；{then}")]


# ------------------------------------------------------------------ the flow
# where the input documents disagree (user decisions 2026-12-25, 2026-12-29): which one goes first is in the prompt
# (SRS_FIRST, CODE_SUPPLEMENT); listed on the task page, not in the document, and confirmed one by one at acceptance.
# The code is no such input (2026-12-30): what it does differently is found by the tests. item: which one; document: what
# the documents say; adopted: what the document took and why. Tasks from before still have `code`: what the code does
CONFLICTS = {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                        "required": ["item", "document", "adopted"],
                                        "properties": {k: {"type": "string"} for k in ("item", "document", "adopted")}}}
# what the agent had to suggest because no input says it (user decision 2026-12-29): marked in the text with its number,
# confirmed one by one at acceptance
PROPOSALS = {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "item", "section", "proposal", "reason"],
    "properties": {k: {"type": "string"} for k in ("id", "item", "section", "proposal", "reason")}}}
RESULT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["md_path", "summary", "tbd_count", "new_gaps", "conflicts", "proposals", "gates", "notes"],
    "properties": {
        "md_path": {"type": "string"}, "summary": {"type": "string"}, "tbd_count": {"type": "integer"},
        "new_gaps": tbds.GAPS,
        "conflicts": CONFLICTS, "proposals": PROPOSALS, "gates": {"type": "string"}, "notes": {"type": "string"},
    },
}
# an architecture document also says what the SRS states: that one is followed (user decision 2026-12-29)
# and which platform it is built on, with the grounds: nobody chose it beforehand (2026-12-29)
SAD_RESULT_SCHEMA = {**RESULT_SCHEMA, "required": [*RESULT_SCHEMA["required"], "platform"], "properties": {
    **RESULT_SCHEMA["properties"], "platform": {"type": "string"}, "conflicts": {
    "type": "array", "items": {**CONFLICTS["items"], "required": ["item", "srs", "document", "adopted"],
                               "properties": {k: {"type": "string"} for k in ("item", "srs", "document", "adopted")}}}}}
SWDD_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["md_path", "summary", "units", "tbd_count", "deviations", "new_gaps", "notes"],
    "properties": {
        "md_path": {"type": "string"}, "summary": {"type": "string"}, "units": {"type": "integer"},
        "tbd_count": {"type": "integer"}, "deviations": {"type": "array", "items": {"type": "string"}},
        "new_gaps": RESULT_SCHEMA["properties"]["new_gaps"], "notes": {"type": "string"},
    },
}


def hsi_paths(task: dict[str, Any]) -> list[str]:
    """The HSI files (or folders) chosen for the task: 硬件环境图 is drawn from them."""
    return [p for p in ((task.get("inputs") or {}).get("hsi") or {}).get("paths") or [] if Path(p).exists()]


def out_names(task: dict[str, Any], doc: str) -> dict[str, str]:
    """File names of a document: the registered SRS / SAD's own (updated in place, its Word file next to it is
    overwritten), else <名称>_SRS.md and so on."""
    target = (task.get("targets") or {}).get(doc)
    if task.get("kind") in (TRACE_ONLY, SAD_TRACE):  # named after the SRS / SAD it traces
        key = "srs" if task["kind"] == TRACE_ONLY else "sad_doc"
        target = next(iter(((task.get("inputs") or {}).get(key) or {}).get("paths") or []), "") or target
    stem = Path(target).stem if target else (safe_filename(f"{task['title']}_{doc.upper()}") or doc.upper())
    return {"md": Path(target).name if target else f"{stem}.md", "docx": f"{stem}.docx", "images_dir": f"{doc}_images",
            "stem": stem, "trace": f"{stem}_追溯矩阵.xlsx"}


def trace_path(task: dict[str, Any], doc: str) -> Path:
    """Where the 追溯矩阵 of a document goes: next to it; SWDD: one for all modules, in the SWDD output root."""
    if doc == "swdd":
        return Path(out_dir(task, "swdd")) / f"{doc_prefix(task)}_SWDD_追溯矩阵.xlsx"
    return Path(out_dir(task, doc)) / out_names(task, doc)["trace"]


ADAPTED = {"srs": "check_srs_structure.py", "sad": "check_sad_structure.py"}


def doc_template(task: dict[str, Any], doc: str) -> str:
    """The chosen template of an SRS / SAD: the document is written, changed and checked in its structure (user
    requests 2026-12-28 and 2026-12-29)."""
    return next(iter(((task.get("inputs") or {}).get(TEMPLATE_KEY[doc]) or {}).get("paths") or []), "")


def trace_list_row(srs: str) -> list[dict[str, str]]:
    """The job input for the 追溯清单 beside an SRS, when there is one: it holds what the document itself no longer
    says (系统需求 / 系统架构 lists, 覆盖系统架构)."""
    side = projects.trace_list_of(srs)
    return [{"key": "srs_trace_list", "label": "SRS 的追溯清单", "path": side, "source": "SRS 同目录"}] \
        if side and Path(side).is_file() else []


def build_job(task: dict[str, Any], doc: str, facts: str = "") -> dict[str, Any]:
    """design_job.json for one document: the confirmed inputs and decisions that concern it. `facts`: the versions
    source_facts.py read."""
    inputs = task.get("inputs") or {}
    job_inputs = []
    for key in input_keys(task["kind"]):
        if doc not in INPUTS[key]["docs"] or INPUTS[key].get("trace_only") or INPUTS[key].get("word_only"):
            continue
        for p in (inputs.get(key) or {}).get("paths") or []:
            job_inputs.append({"key": key, "label": INPUTS[key]["label"], "path": p,
                               "source": (inputs.get(key) or {}).get("source") or "手动选择"})
    if doc == "sad" and task["kind"] == "joint":
        srs_md = ((task.get("results") or {}).get("srs") or {}).get("md", "")
        job_inputs.insert(0, {"key": "srs", "label": INPUTS["srs"]["label"], "path": srs_md, "source": "步骤传递"})
    if doc == "sad":
        job_inputs += [r for i in job_inputs if i["key"] == "srs" for r in trace_list_row(i["path"])]
    job_decisions = [d for d in row_decisions(task) if doc in DECISIONS[d["key"]]["docs"]]
    for r in gap_rows(task):
        if r["key"] in INPUTS and doc in INPUTS[r["key"]]["docs"] and not r.get("paths") and not merged_decision(r["key"]) \
                and not INPUTS[r["key"]].get("trace_only") and not INPUTS[r["key"]].get("word_only"):
            fixed = missing_text(task["kind"], r["key"])
            job_decisions.append({"key": r["key"], "label": r["label"], "choice": r["choice"],
                                  "text": f"没有这份输入：{fixed}" if fixed else "没有这份输入"})
    names = out_names(task, doc)
    # not an input: the template says how the document is laid out, nothing about the product
    tpl = doc_template(task, doc) if doc in ADAPTED else ""
    note = task_note(task)
    return {"task": task["id"], "doc": doc, "title": task["title"], "inputs": job_inputs, "decisions": job_decisions,
            **({"note": note} if note else {}),
            **({"template": tpl} if tpl else {}), **({"facts": facts} if facts else {}),
            "output": {"dir": out_dir(task, doc), "md": names["md"], "images_dir": names["images_dir"]},
            # the configuration management guide's ID rule (user decision 2026-12-20); the skill writes the old
            # format when the task has none
            **({"ids": projects.id_scheme(task)} if projects.id_ready(task) else {})}


PROGRESS_NOTE = ("- 过程中的简短进度说明用中文写（例如「正在读取系统需求」「开始写第 3 章 功能需求」），"
                 "工作台会把它们显示在任务页上。")


def code_roots(task: dict[str, Any]) -> list[str]:
    """已有源码目录 of an SRS / SAD task (none: no code in the project, or a person removed it)."""
    return list(((task.get("inputs") or {}).get("code_root") or {}).get("paths") or [])


SRS_FIRST = ("- 各输入说法不一致时**以软件需求（任务文件 inputs 里 key 为 `srs` 的文件）为准**：HSI、通信矩阵、功能安全设计要求、芯片规格"
             "说明书、产品需求等和它不同的，正文都按软件需求写。软件需求没写到的，其他输入照常采用（例如 HSI 比软件需求多列了引脚，"
             "这不算冲突）。\n")
# SWE.2 designs from its input documents (user decision 2026-12-30, before that the code came right after the SRS)
SAD_CODE = ("- 工程里有代码（任务文件 inputs 里 key 为 `code_root` 的目录，只读）：**代码只作补充，不是设计依据**。软件需求和其他输入文件写明的照写，"
            "不管代码怎么实现；它们都没写明的内容（组件划分、任务和调度、调用关系、内部参数等）才按代码当前的实现写。"
            "设计和代码不同的地方由后面的测试发现，这里不找、不列、不写。按代码补充了哪些内容，在返回的 `notes` 里按章节各写一句，供评审时核对。\n")
# An SRS states what is required: the code only fills in what no document specifies.
CODE_SUPPLEMENT = ("- 工程里有代码（任务文件 inputs 里 key 为 `code_root` 的目录，只读）：**代码只作补充**。需求内容按系统需求（含它引用的规范和"
                   "通信矩阵）、TSR、安全机制表的顺序取，这些文档写明的照写，代码与它不同也不改需求；文档都没写明的参数和判据"
                   "才按代码补充。代码没有实现的需求照输入文档写，正文不写代码是否实现。"
                   "需求和代码不同的地方由后面的测试发现，这里不找、不列、不写。按代码补充了哪些内容，在返回的 `notes` 里按章节各写一句，供评审时核对。\n")
CONFLICT_RULE = ("- 输入之间有冲突时（输入文件之间说法不一致，或一份文件自己前后矛盾；代码不算输入文件），正文里只写采用的那一种，不写冲突、不写「与某文档不一致」"
                 "这类话；每一处冲突写进返回的 `conflicts`，验收时由人逐条确认：`item` 哪一项（带需求或组件编号）；"
                 "`document` 各输入文件在哪里怎么写（带文件名）；"
                 "`adopted` 文档采用了哪一种、为什么（按系统需求、TSR、安全机制表的先后；同一级互相矛盾时采用更具体、和其他输入更一致的一种）。\n")
SAD_CONFLICT_RULE = ("- 输入之间有冲突时，正文里只写采用的那一种，不写冲突、不写「与某文档不一致」这类话；**每一处冲突都写进返回的 `conflicts`**，"
                     "工作台据此输出冲突清单，验收时由人逐条确认。冲突只指输入文件之间的，代码不算输入文件；只有一种例外：BSW / MCAL 有手工改过的代码、"
                     "却没有需求要求这个改动，按配置件设计并列一条（`document` 写改动在哪个文件、改了什么）。"
                     "`item` 哪一项（带需求或组件编号）；`srs` 软件需求在哪里怎么写（带编号，软件需求没写到时写空字符串）；`document` 其他文档在哪里怎么写"
                     "（带文件名，不涉及时写空字符串）；`adopted` 文档采用了哪一种、为什么。软件需求自己前后矛盾、或软件需求没写而其他文档之间"
                     "矛盾时，采用更具体、和其他输入更一致的一种，同样列出。\n")


# what 范围决定 asked before 2026-12-29; the details are in the skills (设计决定从输入确定)
SETTLE_RULE = {
    # an SRS is verified by black-box tests (SWE.6): the split into components is the SAD's (user decision 2026-12-30)
    "srs": "- 需求只写从软件边界能判定的行为、规则和约束，按 skill 的「写到哪一层」写，写完逐条自查：黑盒测不出来但必须写的，"
           "写明用测量、分析、评审还是故障注入验证和通过标准；功能章节按功能划分，软件组件划分、任务划分、中断优先级、存储地址归软件架构，不写进需求。"
           "原有 SRS 里已有的需求不因此改写。\n"
           "- 网络安全、NVM、Bootloader、编码规范这些内容没有单独让用户指定：按 skill 的「设计决定从输入确定」从输入里找，"
           "找到的照写；没有依据的，软件自己能定的给建议值，别人才能定的写 TBD。\n",
    "sad": "- 架构平台、产品线复用、调度方式、NVM、资源、看门狗和故障处理、组件接口没有单独让用户指定：按 skill 的「设计决定从输入确定」"
           "从软件需求、芯片规格说明书等输入文件里确定，都没写明的看代码，都没有依据的给出建议方案或目标值，写明依据。**架构平台默认不采用 AUTOSAR**，"
           "输入里有依据才采用；结论和依据写进返回的 `platform`。\n"}
PROPOSAL_RULE = ("- 没有依据、由你提出的建议方案，验收时由人逐条确认：正文直接写成设计结论，不写「建议方案」「待评审」这类话，在这一处的句末加标记"
                 "`【待评审-01】`（编号每条不同，同一条建议出现在几处就用同一个编号；不要加在标题、图、编号列、组件名列和依赖列里）；"
                 "每一条写进返回的 `proposals`：`id` 标记里的编号，`item` 是哪一项设计（组件接口按组件合成一条），`section` 在哪一节，"
                 "`proposal` 建议怎么做，`reason` 理由。输入文档里已有的这类标记不要照抄。\n")
NOTE_RULE = ("- 任务文件的 `note` 是用户对这份文档的补充说明：照它写，它优先于各输入；和某个输入说法不一致时仍照它写，"
             "并把这一处写进 `conflicts`。\n")


# chapters only the user's template has (user request 2026-12-30): only the template says what goes into them
TEMPLATE_RULE = ("- 用户选了模板（任务文件的 `template`）。动笔前先读出它的章节和每章的编写说明；skill 默认结构没有的章节"
                 "（`show` 标了［默认结构没有］）也要写：按该章的编写说明从输入里找内容，要表给表、要图给图，"
                 "没有依据的写【TBD-待补充：具体缺什么】，不照抄说明文字，不留空。\n")


def earlier_md(task: dict[str, Any], doc: str) -> str:
    """The version of the SRS / SAD that was there before this task, in the task's backup; "" when there was none."""
    f = Path(task["backup"]) / doc / out_names(task, doc)["md"] if task.get("backup") else None
    return f.as_posix() if f and f.is_file() else ""


def gen_prompt(task: dict[str, Any], doc: str, job_path: Path) -> str:
    names = out_names(task, doc)
    out_md = Path(out_dir(task, doc)) / names["md"]
    extra = ("SAD 必须在结束前跑 trace_check.py --reverse、layer_check.py 和 check_sad_structure.py"
             + ("（带 `--template`，模板是任务文件的 `template`）" if doc_template(task, doc) else "")
             + "，`gates` 写三项各自的结果（通过，或未通过的原因）。" if doc == "sad" else "`gates` 写空字符串。")
    return (f"你在软件研发工作台的设计任务 {task['id']}（{task['title']}）里生成{DOC_NAME[doc]}。\n\n"
            f"使用 `{DOC_SKILL[doc]}` skill，按其中的「工作台调用模式（非交互，从零生成）」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：只用里面列出的输入，按 decisions 处理缺口，不要提问，"
            "不要另找或替换输入文件。\n"
            f"- 输出：{out_md.as_posix()}；从源文档抽出的图放在 {(Path(out_dir(task, doc)) / names['images_dir']).as_posix()}。\n"
            + (f"- 追溯清单写到 {projects.trace_list_of(out_md)}（工作台用它和 SRS 生成追溯矩阵），已经存在时一起更新。\n"
               if doc == "srs" else "")
            # a document already there -- registered or not, Markdown or converted from its Word file -- is
            # updated, not written anew (user request 2026-12-26)
            + (f"- 输出文件已经存在，是这份{DOC_NAME[doc]}的上一版（工作台改前已备份）：在它的基础上更新，"
               "已有条目沿用原来的编号，不要无故重新编号或删除仍然成立的内容。"
               + (f"跑 check_srs_structure.py 时加 `--earlier {earlier_md(task, doc)}`（上一版）。" if doc == "srs" and earlier_md(task, doc) else "")
               + "\n" if out_md.is_file() else "")
            + (f"- 这份 Markdown 是工作台刚从已有的 Word 文档 {(task.get('seeded') or {}).get(doc)} 转换来的，格式可能不规整"
               "（表格、标题层级、图片位置）：按 skill 的章节结构和需求表格式整理，原有内容和编号保留；"
               f"转换出的图片在同目录的 {out_names(task, doc)['stem']}_media/，需要的继续引用。\n"
               if (task.get("seeded") or {}).get(doc) and out_md.is_file() else "")
            + ((CODE_SUPPLEMENT if code_roots(task) else "") + CONFLICT_RULE if doc == "srs" else
               SRS_FIRST + (SAD_CODE if code_roots(task) else "") + SAD_CONFLICT_RULE)
            + (TEMPLATE_RULE if doc_template(task, doc) else "") + SETTLE_RULE[doc] + tbds.RULE + PROPOSAL_RULE + (NOTE_RULE if task_note(task) else "")
            + "- 不要修改输入文件，不要改输出目录以外的文件；不渲染图、不生成 Word（工作台随后完成）。\n"
            + PROGRESS_NOTE + "\n\n"
            "完成后按要求的 JSON 返回：`md_path` 写出的 Markdown 绝对路径；`summary` 一两句说明生成了什么；"
            "`tbd_count` 正文里【TBD】的条数；`new_gaps` 缺口，正文里每一处 TBD 都要有一行（"
            f"{tbds.GAP_TEXT}），没有就给空数组；"
            "`conflicts` 输入之间的冲突，没有就给空数组；`proposals` 由你提出的建议方案，没有就给空数组；"
            + ("`platform` 采用的架构平台和依据，一两句（例如「不采用 AUTOSAR：软件需求没有要求，代码里没有 RTE 和 BSW」）；"
               if doc == "sad" else "")
            + f"{extra}`notes` 其他需要人知道的事，没有就写空字符串。")


def _schema(*counts: str) -> dict[str, Any]:
    keys = ["md_path", "summary", *counts, "notes"]
    return {"type": "object", "additionalProperties": False, "required": keys,
            "properties": {k: {"type": "integer"} if k in counts else {"type": "string"} for k in keys}}


TRACE_SCHEMAS = {TRACE_ONLY: _schema("software_requirements", "system_requirements", "system_architecture", "linked"),
                 SAD_TRACE: _schema("software_requirements", "components", "linked"),
                 SWDD_TRACE: _schema("modules", "units", "components", "linked")}
TRACE_SCHEMA = TRACE_SCHEMAS[TRACE_ONLY]
TRACE_COUNTS = {k: [x for x in s["required"] if x not in ("md_path", "summary", "notes")] for k, s in TRACE_SCHEMAS.items()}


def trace_source_path(task: dict[str, Any], run_dir: Path) -> Path:
    """Where the agent writes the 追溯整理: one file (SRS, SAD), a folder with one file per module (SWDD)."""
    return run_dir / ("trace_source" if task["kind"] == SWDD_TRACE else "trace_source.md")


def build_trace_job(task: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    """trace_job.json of an 只生成追溯矩阵 task: the documents and where the 追溯整理 goes."""
    inputs, kind = task.get("inputs") or {}, task["kind"]
    rows = [{"key": key, "label": INPUTS[key]["label"], "path": p}
            for key in TRACE_INPUTS[kind] if not key.endswith("_trace_template")
            for p in (inputs.get(key) or {}).get("paths") or []]
    if kind == TRACE_ONLY:
        rows += [{k: r[k] for k in ("key", "label", "path")} for i in rows if i["key"] == "srs"
                 for r in trace_list_row(i["path"])]
    src = trace_source_path(task, run_dir)
    return {"task": task["id"], "doc": kind, "title": task["title"], "inputs": rows,
            "output": {"dir": src.as_posix()} if kind == SWDD_TRACE else {"md": src.as_posix()}}


TRACE_PROMPT = {
    TRACE_ONLY: ("软件需求文档", "srs-generator",
                 "软件需求文档没写覆盖关系的需求就留空",
                 "`software_requirements` / `system_requirements` / `system_architecture` 三类条目各自的数量"
                 "（没有系统架构时为 0）；`linked` 写了覆盖关系的软件需求条数",
                 "例如软件需求文档里没有追溯字段、某些编号在系统需求文档里找不到"),
    SAD_TRACE: ("软件架构文档", "sad-generator",
                "SAD 没写分配关系的需求、没写实现需求的组件就留空",
                "`software_requirements` SRS 里的软件需求条数；`components` SAD 里的组件个数；"
                "`linked` 分配到了组件的软件需求条数",
                "例如 SAD 里没有组件表或分配表、某些需求编号在 SRS 里找不到"),
    SWDD_TRACE: ("软件详细设计文档", "swdd-generator",
                 "SWDD 没写所属组件的单元，组件就留空",
                 "`modules` 整理了几个模块；`units` 单元总数；`components` SAD 里的组件个数（没有 SAD 时为 0）；"
                 "`linked` 写明了所属组件的单元个数",
                 "例如某份 SWDD 没有单元总览表、写的组件编号在 SAD 里找不到"),
}


def trace_prompt(task: dict[str, Any], job_path: Path, md: Path) -> str:
    what, skill, empty, counts, notes = TRACE_PROMPT[task["kind"]]
    out = (f"- 输出目录：{md.as_posix()}，每个模块一个文件，SAD 组件清单一个文件，按 skill 里规定的格式写。\n"
           if task["kind"] == SWDD_TRACE else f"- 输出：{md.as_posix()}，按 skill 里规定的格式写。\n")
    return (f"你在软件研发工作台的设计任务 {task['id']}（{task['title']}）里为已有的{what}整理追溯关系。\n\n"
            f"使用 `{skill}` skill，按其中的「工作台追溯整理模式（只生成追溯矩阵）」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：只用里面列出的文档，不要提问，不要另找文件。\n"
            + out +
            f"- 只照抄文档里已经写明的追溯关系，不要根据内容推断或补充；{empty}。\n"
            + ("- 任务文件 inputs 里有 key 为 `srs_trace_list` 的追溯清单时，它是 SRS 的一部分：系统架构的覆盖关系、"
               "系统需求的「软件不适用」等写在它里面，同样照抄。它和 SRS 不一致的以 SRS 为准，并写进 `notes`。\n"
               if task["kind"] == TRACE_ONLY else "")
            + "- 不要修改任何输入文档，只写输出；不生成追溯矩阵（工作台随后按模板生成）。\n"
            f"{PROGRESS_NOTE}\n\n"
            "完成后按要求的 JSON 返回：`md_path` 写出的追溯整理文件（SWDD 为输出目录）的绝对路径；`summary` 一两句说明；"
            f"{counts}；`notes` 需要人知道的事（{notes}），没有就写空字符串。")


def build_swdd_job(task: dict[str, Any], module: str, source: str, run_dir: Path,
                   path_map: dict[str, str] | None = None, left_out: list[str] | None = None,
                   added: list[dict[str, Any]] | None = None, call_graph: str = "") -> dict[str, Any]:
    """design_job.json of one module of a 软件详细设计 task. `path_map`: links without spaces that stand for source
    folders with spaces in cscope.files ({link: real folder}); `left_out`: sources cscope could not take; `added`: what the chosen template
    has besides the skill's own sections (template_diff.py --added); `call_graph`: the module's call table (callgraph.py)."""
    inputs = task.get("inputs") or {}
    sad = next(iter((inputs.get("sad_doc") or {}).get("paths") or []), "")
    md = swdd_md(task, module)
    job_inputs = [{"key": "modules", "label": "模块源码", "path": source, "source": (inputs.get("modules") or {}).get("source") or "手动选择"}]
    if sad:
        job_inputs.append({"key": "sad_doc", "label": INPUTS["sad_doc"]["label"], "path": sad,
                           "source": (inputs.get("sad_doc") or {}).get("source") or "手动选择"})
    for p in (inputs.get("supplements") or {}).get("paths") or []:
        job_inputs.append({"key": "supplements", "label": INPUTS["supplements"]["label"], "path": p, "source": "手动选择"})
    return {"task": task["id"], "doc": "swdd", "title": task["title"], "project_root": task.get("root", ""),
            "module": {"name": module, "path": source}, "prefix": doc_prefix(task),
            "ids": {**projects.id_scheme(task), "prefix": projects.id_prefix(task, "SWDD", module)},
            "sad": sad, "existing": md.is_file(), "inputs": job_inputs, "decisions": [],
            **({"template": doc_template(task, "swdd")} if doc_template(task, "swdd") else {}), **({"added": added} if added else {}),
            **({"call_graph": call_graph} if call_graph else {}),
            "cscope": {"files": (run_dir / "cscope.files").as_posix(), "db": (run_dir / "cscope.out").as_posix(),
                       "path_map": path_map or {}, "left_out": left_out or []},
            "output": {"dir": md.parent.as_posix(), "md": md.name, "images_dir": "img"}}


def swdd_fix_prompt(md: str, found: list[str], template: str, context: str) -> str:
    return (f"{context}\n\n软件详细设计 `{md}` 刚写完，和用户选的模板 `{template}` 对照，有下面 {len(found)} 处没有写好。"
            "使用 `swdd-generator` skill 的规则（references/export.md 的「模板优先」）逐条补好：\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(found, 1))
            + "\n\n要求：\n"
            "- 按编写说明从源码、SAD 和补充资料里找内容写，要表给表、要图给图；没有依据的写【TBD-待补充：具体缺什么】，"
            "不照抄说明文字和示例，不编造。表里缺的列补在原来的表里。\n"
            "- 补写的小节写在所属章的最后，补写的章写在文末；已有章节的内容和编号、Unit ID、分支编号都不变。\n"
            f"- 只改这一个文件（新画的图源放在同目录的 img/）。改完运行 `template_diff.py {template} --check {md}` 确认。\n"
            "- 不要提问。缺少依据写不了的，写进 `not_done` 并说明理由。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一句话说明；`changes` 逐条列出改动；`not_done` 没有改的问题和理由，没有就给空数组。")


def swdd_graph_fix_prompt(md: str, found: list[str], graph: str, context: str) -> str:
    return (f"{context}\n\n软件详细设计 `{md}` 和源码的函数调用关系对照，有下面 {len(found)} 处不一致。调用关系表 `{graph}` 是脚本从源码"
            "分析出来的。使用 `swdd-generator` skill 的规则逐条改好：\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(found, 1))
            + "\n\n要求：\n"
            "- 先读所列位置的源码确认，再改文档：单元总览表、2.4 静态图、函数说明和相关的动态图一起改，前后一致。\n"
            "- 已有单元的 Unit ID、分支编号不变；补写的函数接在最大号之后，按 skill 写完整。\n"
            f"- 只改这一个文件，不改源码。改完运行 `call_graph.py --check {md} --graph {graph}` 确认。\n"
            "- 不要提问。看过源码后认为文档没有错的，写进 `not_done` 并说明依据。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一句话说明；`changes` 逐条列出改动；`not_done` 没有改的问题和理由，没有就给空数组。")


def swdd_prompt(task: dict[str, Any], module: str, job_path: Path, added: list[dict[str, Any]] | None = None) -> str:
    md = swdd_md(task, module)
    return (f"你在软件研发工作台的设计任务 {task['id']}（{task['title']}）里生成模块 {module} 的软件详细设计（SWDD）。\n\n"
            "使用 `swdd-generator` skill，按其中的「工作台调用模式（设计任务，按模块生成）」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：模块、源码目录、文档前缀、SAD、函数调用关系表都在里面；"
            "不要提问，不要另找模块或输入文件。\n"
            "- 函数的上下游、External / Internal 按任务文件 `call_graph` 指定的调用关系表写（工作台用脚本从源码分析好的），"
            "只对表里标了 `review` 和 `dead` 的函数读源码确认，结论写进 `notes`。\n"
            f"- 输出：{md.as_posix()}；图源放在同目录的 img/。这份文档已经存在时原地更新，未改动函数的编号不变。\n"
            "- 只读源码：不要修改工程里的任何文件，只写输出目录；cscope 索引已经建好，不要重建，也不要往工程目录里写。"
            "cscope 结果里的路径如果以任务文件 `cscope.path_map` 的某个键开头，它就是对应的真实目录"
            "（cscope 读不了带空格的路径，工作台换成了不带空格的链接），写进文档时用真实路径。\n"
            + (f"- 用户选了模板 `{doc_template(task, 'swdd')}`，以它为准：先运行 `template_diff.py <模板> --show` 看每章的要求、表头和示例，"
               "按 skill references/export.md 的「模板优先」写。示例只说明写哪些方面、用什么格式，内容写本模块自己的，不照搬。\n"
               if doc_template(task, "swdd") else "")
            + (f"- 模板有、skill 的结构没有的章节或小节 {len(added)} 个（{'、'.join(a['title'] for a in added)}），任务文件的 `added` "
               "列了每个的位置和编写说明：按说明逐个补写，没有依据的写【TBD-待补充：具体缺什么】，不照抄说明，已有章节的编号不变。\n"
               if added else "")
            + "- 不渲染图、不生成 Word（工作台随后完成）。\n"
            f"{PROGRESS_NOTE}\n\n"
            "完成后按要求的 JSON 返回：`md_path` 写出的 Markdown 绝对路径；`summary` 一两句说明生成或更新了什么；"
            "`units` 文档里的单元数（External + Internal 函数）；`tbd_count` 正文里【TBD】的条数；"
            "`deviations` 与 SAD 不一致的地方，每项写明 SAD 怎么说、代码实际怎样（没有 SAD 或没有偏差时给空数组）；"
            f"`new_gaps` 缺口，正文里每一处 TBD 都要有一行（{tbds.GAP_TEXT}），没有就给空数组；"
            "`notes` 其他需要人知道的事（如按默认值处理的地方），没有就写空字符串。")


REVISE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "changes", "not_done", "notes"],
    "properties": {
        "summary": {"type": "string"}, "changes": {"type": "array", "items": {"type": "string"}},
        "not_done": {"type": "array", "items": {"type": "string"}}, "notes": {"type": "string"},
    },
}

def written_docs(task: dict[str, Any]) -> list[dict[str, str]]:
    """The documents the task wrote, which feedback may change: {doc, label, md} (SWDD: one per module; 只生成追溯
    矩阵: its 追溯整理, the matrix is built from it)."""
    res, out = task.get("results") or {}, []
    if is_trace(task["kind"]):
        src = (res.get(TRACE_KINDS[task["kind"]]) or {}).get("trace_source")
        if not src:
            return []
        if Path(src).is_dir():                       # SWDD: one file per module, and the SAD's components
            return [{"doc": task["kind"], "label": f"追溯整理 · {p.stem}", "md": p.as_posix()}
                    for p in sorted(Path(src).rglob("*.md"))]
        return [{"doc": task["kind"], "label": "追溯整理（追溯矩阵由它生成）", "md": src}]
    for doc in docs_of(task["kind"]):
        if doc == "swdd":
            for name, m in ((res.get("swdd") or {}).get("modules") or {}).items():
                out.append({"doc": "swdd", "label": f"SWDD · {name}", "md": m.get("md", "")})
        elif (res.get(doc) or {}).get("md"):
            out.append({"doc": doc, "label": DOC_NAME[doc], "md": res[doc]["md"]})
    return [d for d in out if d["md"]]


def conflict_items(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The conflicts between the inputs a person confirms at acceptance (user request 2026-12-25): those the SRS / SAD
    steps reported and the SWDD's deviations from the SAD (the SWDD follows the code). Each with its
    confirmation: choice "" (not yet) / "ok" (kept as written) / "change" (text: what it should say; applied: the
    feedback round that asked for it)."""
    res, review, out = task.get("results") or {}, task.get("conflict_review") or {}, []

    def add(key: str, label: str, c: dict[str, Any]) -> None:
        r = review.get(key) or {}
        out.append({"key": key, "label": label, "item": c.get("item", ""), "srs": c.get("srs", ""),
                    "document": c.get("document", ""), "adopted": c.get("adopted", ""),
                    "choice": r.get("choice", ""), "text": r.get("text", ""), "applied": r.get("applied", 0)})
    for doc in ("srs", "sad"):
        for i, c in enumerate((res.get(doc) or {}).get("conflicts") or []):
            if not review_items.code_only(c):                    # the key stays the position in the whole list
                add(f"{doc}:{i}", DOC_NAME[doc], c)
    for name, m in ((res.get("swdd") or {}).get("modules") or {}).items():
        for i, x in enumerate(m.get("deviations") or []):
            add(f"swdd:{name}:{i}", f"SWDD · {name}", {"item": x, "document": "与 SAD 不一致",
                                                      "adopted": "SWDD 按代码现状写"})
    return out


MARK_RE = re.compile(r"[ \t]*【待评审-0*(\d+)】")


def proposal_items(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The agent's own suggestions a person confirms at acceptance (user decision 2026-12-29), with the confirmation:
    choice "" / "ok" (adopted) / "change" (text: what instead; applied: the round) / "hold" (undecided: a TBD in the
    text, text: what is missing); written: the document says so already."""
    res, review, out = task.get("results") or {}, task.get("conflict_review") or {}, []
    for doc in ("srs", "sad"):
        for i, p in enumerate((res.get(doc) or {}).get("proposals") or []):
            key = f"{doc}:p{i}"
            r = review.get(key) or {}
            out.append({"key": key, "label": DOC_NAME[doc], "doc": doc, **{k: p.get(k, "") for k in PROPOSALS["items"]["required"]},
                        "marked": bool(p.get("marked")), "choice": r.get("choice", ""), "text": r.get("text", ""),
                        "applied": r.get("applied", 0), "written": bool(r.get("written"))})
    return out


def how_many(items: list[dict[str, Any]]) -> str:
    """「2 处输入冲突、1 条设计建议」"""
    n = sum(1 for c in items if "proposal" in c)
    return "、".join(x for x in (f"{len(items) - n} 处输入冲突" if len(items) > n else "", f"{n} 条设计建议" if n else "") if x)


def _mark(p: dict[str, Any]) -> int:
    """The number of a proposal's 【待评审-01】 mark, 0 for none."""
    return int(m.group()) if (m := re.search(r"\d+", str(p.get("id") or ""))) else 0


def settle_proposals(task: dict[str, Any], doc: str, text: str) -> str:
    """The document's 【待评审-01】 marks against the list and what the person decided: adopted -- the mark goes; undecided
    -- a TBD in its place; changed by the agent -- a mark left behind goes. A mark the agent did not list is added
    to the list, so nothing is accepted unseen. Run at every export. Returns the text as it should be."""
    props = task["results"][doc].setdefault("proposals", [])
    review = task.setdefault("conflict_review", {})
    there = {int(n) for n in MARK_RE.findall(text)}
    rounds = len(task.get("feedback") or [])
    for n in sorted(there - {_mark(p) for p in props}):
        at = next(m.start() for m in MARK_RE.finditer(text) if int(m.group(1)) == n)
        heads = re.findall(r"^#+[ \t]+(.+?)[ \t]*$", text[:at], re.M)
        line = text[text.rfind("\n", 0, at) + 1:].split("\n", 1)[0]
        props.append({"id": f"{n:02d}", "item": "正文里标了待评审的内容", "section": heads[-1].strip() if heads else "",
                      "proposal": MARK_RE.sub("", line).strip()[:300], "reason": ""})
    for i, p in enumerate(props):
        n, key = _mark(p), f"{doc}:p{i}"
        r = review.get(key) or {}
        if p.get("marked") and n not in there and not r.get("choice") and rounds:      # a round of feedback dealt with it
            review[key] = {"choice": "change", "text": "已按反馈意见处理", "applied": rounds}
            continue
        p["marked"] = n in there or bool(p.get("marked") and r.get("written"))
        if n not in there:                            # no mark (any more): adopted as it stands; a TBD the agent writes
            if r.get("choice") == "ok":
                review[key] = {**r, "written": True}
            continue
        if r.get("choice") == "ok" or (r.get("choice") == "change" and r.get("applied")):
            new = ""
        elif r.get("choice") == "hold":
            why = re.sub(r"[【】\s]+", " ", r.get("text") or "").strip()
            new = f"【TBD-待评审：{re.sub(r'[【】]', '', p.get('item') or '')}{f'（{why}）' if why else ''}】"
        else:
            continue
        text = MARK_RE.sub(lambda m, n=n, new=new: new if int(m.group(1)) == n else m.group(), text)
        if r["choice"] != "change":
            review[key] = {**r, "written": True}
    return text


def conflict_list_path(task: dict[str, Any]) -> str:
    """<SAD 文件名>_冲突清单.xlsx beside the architecture document ('' for a task that writes none)."""
    if is_trace(task["kind"]) or "sad" not in docs_of(task["kind"]):
        return ""
    return (Path(out_dir(task, "sad")) / f"{out_names(task, 'sad')['stem']}_冲突清单.xlsx").as_posix()


def write_conflict_list(task: dict[str, Any], path: str | Path) -> None:
    """The conflicts between the inputs of an architecture task as a workbook (user request 2026-12-29), with what the
    person decided once that is done. No conflicts is said too: a missing list would look forgotten."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "冲突清单"
    items = conflict_items(task)
    ws.append([f"{task['title']} 输入冲突清单"])
    ws.append([f"任务 {task['id']}　共 {len(items)} 处　采用规则：以软件需求为准；软件需求没写到的按其他输入文件"])
    head = (("序号", 6), ("文档", 20), ("冲突项", 28), ("软件需求的写法", 36), ("其他文档的写法", 36),
            ("文档采用", 36), ("人工确认", 14), ("修改意见", 32))
    ws.append([h for h, _ in head])
    for n, c in enumerate(items, 1):
        said = {"ok": "保持", "change": f"修改（第 {c['applied']} 轮）" if c["applied"] else "需要修改"}.get(c["choice"], "待确认")
        ws.append([n, c["label"], c["item"], c["srs"], c["document"], c["adopted"], said, c["text"]])
    if not items:
        ws.append(["", "", "没有发现输入之间的冲突"])
    # the same list is not written again: a workbook has the time in it, so it would count as a changed file
    def cells(sheet: Any) -> list[list[Any]]:
        return [["" if v is None else v for v in row] for row in sheet.iter_rows(values_only=True)]
    try:
        old = openpyxl.load_workbook(path)
        if old.sheetnames == ["冲突清单"] and cells(old.active) == cells(ws):
            return
    except Exception:                                # not there yet, or not a workbook: written
        pass
    line = Border(*[Side(style="thin", color="BFC5D2")] * 4)
    for row in ws.iter_rows(min_row=3, max_row=ws.max_row, max_col=len(head)):
        for cell in row:
            if isinstance(cell.value, str):          # text quoted from a document is never a formula
                cell.data_type = "s"
            cell.border, cell.alignment = line, Alignment(wrap_text=True, vertical="top")
            if cell.row == 3:
                cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="E8EDFB")
    ws["A1"].font = Font(bold=True, size=14)
    for i, (_, width) in enumerate(head):
        ws.column_dimensions[chr(65 + i)].width = width
    ws.freeze_panes = "A4"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def build_revise_job(task: dict[str, Any], facts: str = "") -> dict[str, Any]:
    """revise_job.json: the documents to change, this round's feedback with its files, the earlier rounds (already
    done, for context), and the task's inputs and decisions (still the rules the documents follow)."""
    rounds = task.get("feedback") or []
    fb = rounds[-1]
    inputs = [{"key": k, "label": INPUTS[k]["label"], "path": p}
              for k in input_keys(task["kind"]) if k in INPUTS
              for p in ((task.get("inputs") or {}).get(k) or {}).get("paths") or []]
    # as in design_job.json: fields of their own (`sad_template` beside an SRS, in a joint task)
    forms = {("template" if n == 0 else f"{doc}_template"): doc_template(task, doc)
             for n, doc in enumerate([d["doc"] for d in written_docs(task) if d["doc"] in ADAPTED])}
    inputs = [i for i in inputs if not INPUTS[i["key"]].get("word_only")]
    note = task_note(task)
    return {"task": task["id"], "mode": "revise", "title": task["title"], "round": fb["round"],
            "documents": written_docs(task),
            "feedback": {"text": fb["text"], "files": fb.get("files") or []},
            "earlier_rounds": [{"round": r["round"], "text": r["text"],
                                "reply": (r.get("reply") or {}).get("summary", "")} for r in rounds[:-1]],
            "inputs": inputs, "decisions": row_decisions(task), **({"note": note} if note else {}), **({"facts": facts} if facts else {}),
            **{k: v for k, v in forms.items() if v},
            **({"srs_update": {k: fb["srs_update"][k] for k in ("old", "new", "srs", "old_srs", "changes")}} if fb.get("srs_update") else {}),
            **({"review_items": review_items.job(fb["before"])} if fb.get("before") else {}),
            **({"ids": projects.id_scheme(task)} if projects.id_ready(task) else {})}


def srs_update_prompt(up: dict[str, Any]) -> str:
    return (f"- **这一轮是软件需求换了新版本（{srs_update.names(up)}）**：按 skill「工作台验收修改模式」里的「按新版软件需求更新」执行，"
            f"新版 {up['srs']}，原版 {up['old_srs']}，变化清单 {up['changes']}（先读它）。\n"
            "  - 只改受变化影响的地方：涉及的组件、接口、数据、状态机、时序、资源、需求分配和追溯表，以及引用的软件需求版本。没有受影响的内容、章节结构不动，"
            "组件 ID 和条目编号不变；新增的组件和条目用没有用过的新编号。\n"
            "  - 新增的需求都要分配到组件；去掉的需求从组件表、追溯表和正文引用里拿掉；修改的需求逐条核对现有设计是否仍然满足，不满足的改。\n"
            "  - 其他输入和新版软件需求有新的冲突，仍以软件需求为准。\n")


def revise_prompt(task: dict[str, Any], job_path: Path) -> str:
    skills = list(dict.fromkeys(DOC_SKILL[d] for d in docs_of(task["kind"])))
    fb = (task.get("feedback") or [{}])[-1]
    docs = "\n".join(f"  - {d['label']}：{d['md']}" for d in written_docs(task))
    srs = next((d["md"] for d in written_docs(task) if d["doc"] == "srs"), "")
    side = next((r["path"] for r in trace_list_row(srs)), "") if srs else ""
    check = (("- SRS 的章节、标题、表头和需求字段仍按"
              + ("任务文件 `template` 指定的模板" if doc_template(task, "srs") else " skill 的默认结构")
              + "；改完用 `check_srs_structure.py`" + ("（带 `--template`）" if doc_template(task, "srs") else "")
              + "核对，这一轮的修改不能带来新的差异，原有的差异不顺手改。\n") if srs else "")
    if any(d["doc"] == "sad" for d in written_docs(task)) and doc_template(task, "sad"):
        check += (f"- SAD 的章节、标题和表头仍按任务文件 `{'sad_template' if srs else 'template'}` 指定的模板；改完用 "
                  "`check_sad_structure.py --template` 核对，这一轮的修改不能带来新的差异，原有的差异不顺手改。\n")
    return (f"你在软件研发工作台的设计任务 {task['id']}（{task['title']}）里，按人工验收的第 {fb.get('round', 1)} 轮反馈意见"
            "修改已经生成的文档。\n\n"
            + f"使用 {'、'.join(f'`{s}`' for s in skills)} skill，按其中的「工作台验收修改模式」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：`feedback` 是这一轮的意见和附件（附件只读，图片可以直接查看），"
            "`earlier_rounds` 是之前几轮已经处理过的意见，`inputs` / `decisions` / `note`（有时才出现）是生成时用的输入、缺口处理和用户的补充说明，仍然有效。\n"
            f"- 要修改的文档（原地修改）：\n{docs}\n"
            + (srs_update_prompt(fb["srs_update"]) if fb.get("srs_update") else "")
            + "- 只改意见涉及的地方，其余内容、章节结构和编号保持不变；意见要求删除的条目按 skill 的规则处理。"
            "正文里的 `【待评审-编号】` 是等人确认的设计建议：意见没有提到的不要动；意见改了这一处的，按意见写成设计结论并去掉标记。"
            "意见和输入文档或补充说明矛盾、或信息不够时，不要猜：写进 `not_done` 说明原因。\n"
            + ("- 软件架构文档仍以软件需求为准：其他输入和它不同的按软件需求写，它没写到的按其他输入文件写，都没写明的才按代码补充。"
               "意见明确要求写成和软件需求不一样时照意见改，并在 `changes` 里注明「与软件需求不一致」。\n"
               if task["kind"] in ("sad", "joint") else "")
            + ("- 工程里有代码（inputs 里的 `code_root`）：SRS 仍按系统需求、TSR、安全机制表的顺序取值，代码只补充这些文档没写明的内容，"
               "和代码不同不用注明。\n" if code_roots(task) and "srs" in docs_of(task["kind"]) else "")
            + ("- 任务文件的 `call_graph` 是各模块的函数调用关系表（按现在的源码分析）：改到单元划分、静态图、上下游关系时按它写，"
               "改完用 `call_graph.py --check` 核对，这一轮的修改不能带来新的差异。\n" if task["kind"] == "swdd" else "")
            + (tbds.RULE if fb.get("before") and task["kind"] != "swdd" else "")
            + check + (review_items.RULE + (review_items.CODE_RULE if task["kind"] != "swdd" else "") if fb.get("before") else "")
            + (f"- SRS 的追溯清单 {side} 随 SRS 同步更新：涉及的需求编号、标题、覆盖关系、状态和 SRS 保持一致。\n" if side else "")
            + f"- 不要修改输入文件和附件，不改上面这些文档以外的文件（文档引用的图片目录{'、上面的追溯清单' if side else ''}除外）；"
            "不渲染图、不生成 Word 和追溯矩阵（工作台随后重新生成）。\n"
            + PROGRESS_NOTE + "\n\n"
            "完成后按要求的 JSON 返回：`summary` 一两句说明这一轮改了什么；`changes` 逐条列出改动"
            "（哪份文档、哪一节或哪个编号、改成了什么）；`not_done` 没有照做的意见及原因，全部照做就给空数组；"
            "`notes` 其他需要人知道的事，没有就写空字符串。"
            + (review_items.RETURNS if fb.get("before") else ""))


def difference_text(head: str, errors: list[str], tail: str = "") -> str:
    """The outcome of a structure check for the task page: how many differences, the first 20 of them."""
    return "\n".join([f"{head}差异 {len(errors)} 处{tail}", *(f"  ✗ {x}" for x in errors[:20]),
                      *([f"  … 还有 {len(errors) - 20} 处"] if len(errors) > 20 else [])])


def _notes_in(out: str) -> list[str]:
    """What a build script says about the Word file it wrote (its 「  - …」 lines)."""
    return [x.strip()[2:] for x in out.splitlines() if x.startswith("  - ")]


def sad_structure_applies(task: dict[str, Any]) -> bool:
    """An architecture document that existed before and was updated without a template keeps the structure it has."""
    return bool(doc_template(task, "sad") or not ((task.get("results") or {}).get("sad") or {}).get("updated_from"))


def fix_context(task: dict[str, Any], job_path: Path) -> str:
    return (f"你在软件研发工作台的设计任务 {task['id']}（{task['title']}）里。任务文件：{job_path.as_posix()}。"
            "里面的 inputs 是依据，只读。")


def sad_fix_prompt(sad: str, found: list[str], template: str, context: str) -> str:
    return (f"{context}\n\n软件架构设计 `{sad}` 刚写完，和{f'模板 `{template}`' if template else ' skill 的默认结构'}对照有下面 "
            f"{len(found)} 处差异（含需求追溯）。使用 `sad-generator` skill 的规则逐条改好：\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(found, 1))
            + "\n\n要求：\n"
            "- 需求追溯的问题：按软件需求把需求分配到真正实现它的组件，设计里没有对应内容的先补设计；不能只在表里填一个组件。\n"
            "- 结构的差异：只调整章节、标题、顺序和表格的列，已有内容不丢：合在一起写的按模板的小节分开；位置不对的整节移过去；"
            "表缺列就补上并按输入填写，没有依据的写【TBD-待补充：…】，原来多出的列（组件ID、依赖、实现需求等）保留。\n"
            f"- {srs_check.BY_THE_TEMPLATE}\n"
            "- 组件ID 和条目编号不变；章节号变了，正文和追溯矩阵里引用的章节号一起改。\n"
            f"- 只改这一个文件。改完运行 `check_sad_structure.py`{f'（带 `--template {template}`）' if template else ''}，"
            "并重跑 `trace_check.py --reverse` 和 `layer_check.py`，确认没有带来新的问题。\n"
            "- 不要提问。确实不该改或缺少依据改不了的，写进 `not_done` 并说明理由。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一句话说明；`changes` 逐条列出改动；`not_done` 没有改的问题和理由，没有就给空数组。")


def _json_in(text: str) -> dict[str, Any]:
    """The JSON object a script printed (with --json), {} when there is none."""
    i = (text or "").find("{")
    try:
        return json.JSONDecoder().raw_decode(text[i:])[0] if i >= 0 else {}
    except ValueError:
        return {}


def trace_summary(doc: str, d: dict[str, Any]) -> dict[str, Any]:
    """What the result page shows of a 追溯矩阵: the coverage lines, the untraced items and the warnings."""
    lines, gaps = [], []
    if doc == "srs":
        s = d.get("system_requirements") or {}
        lines.append(f"系统需求 {s.get('total', 0)} 条（软件不适用 {s.get('not_applicable', 0)} 条不计），"
                     f"已追溯 {s.get('traced', 0)}，覆盖率 {s.get('coverage', 0)}%")
        lines.append(f"软件需求 {d.get('software_requirements', 0)} 条，追溯到系统需求 {s.get('software_traced', 0)}，"
                     f"覆盖率 {s.get('software_coverage', 0)}%")
        a = d.get("system_architecture")
        lines.append("系统架构：未提供" if not a else
                     f"系统架构 {a.get('total', 0)} 项，已追溯 {a.get('traced', 0)}，覆盖率 {a.get('coverage', 0)}%")
        gaps += [f"系统需求 {x} 未追溯到软件需求" for x in s.get("untraced", [])]
        gaps += [f"软件需求 {x} 未追溯到系统需求" for x in s.get("software_untraced", [])]
        if a:
            gaps += [f"系统架构 {x} 未追溯到软件需求" for x in a.get("untraced", [])]
    elif doc == "sad":
        lines.append(f"软件需求 {d.get('software_requirements', 0)} 条，已分配到组件 {d.get('requirements_traced', 0)}，"
                     f"覆盖率 {d.get('requirement_coverage', 0)}%")
        lines.append(f"组件 {d.get('components', 0)} 个（使能组件 {len(d.get('enabling_components') or [])} 个不计），"
                     f"已追溯 {d.get('components_traced', 0)}，覆盖率 {d.get('component_coverage', 0)}%")
        gaps += [f"需求 {x} 未分配到组件" for x in d.get("requirements_untraced", [])]
        gaps += [f"组件 {x} 未追溯到需求" for x in d.get("components_untraced", [])]
    else:
        lines.append(f"架构组件 {d.get('components', 0)} 个，已有详设 {d.get('components_traced', 0)}，"
                     f"覆盖率 {d.get('component_coverage', 0)}%（模块：{'、'.join(d.get('modules') or [])}）")
        lines.append(f"详设单元 {d.get('units', 0)} 个，已对应组件 {d.get('units_traced', 0)}，覆盖率 {d.get('unit_coverage', 0)}%")
        gaps += [f"组件 {x} 尚无详设单元" for x in d.get("components_untraced", [])]
        gaps += [f"单元 {x} 未对应到 SAD 组件" for x in d.get("units_untraced", [])]
    return {"lines": lines, "gaps": gaps[:60], "gap_count": len(gaps), "warnings": (d.get("warnings") or [])[:20]}


def _doc_text(path: str) -> str | None:
    """A document's text, to look IDs up in: Markdown / text as they are, Word and Excel from their XML with the runs
    joined (an ID split over runs is still found); None when it cannot be read here (PDF, .doc)."""
    import zipfile
    p = Path(path)
    try:
        if p.suffix.lower() in (".md", ".txt", ".csv"):
            return p.read_text(encoding="utf-8", errors="replace")
        if p.suffix.lower() in (".docx", ".xlsx"):
            with zipfile.ZipFile(p) as z:
                return "".join(re.sub(r"<[^>]+>", "", z.read(n).decode("utf-8", "replace")) for n in z.namelist()
                               if n.startswith(("word/", "xl/")) and n.endswith(".xml"))
    except (OSError, ValueError, zipfile.BadZipFile):
        return None
    return None


def _trace_script(skill: str):
    """A skill's build_trace_matrix.py as a module (its parsers)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"{skill.split('-')[0]}_build_trace_matrix",
                                                  SKILLS / skill / "scripts" / "build_trace_matrix.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_trace_source(md: Path, inputs: dict[str, Any], kind: str = TRACE_ONLY) -> list[str]:
    """The IDs of an 只生成追溯矩阵 task's 追溯整理 that their own document does not have (the agent copies, it must
    not invent). SRS: software requirements in the SRS, system requirements / architecture in theirs; SAD:
    requirements in the SRS, components in the SAD; SWDD: units in the SWDDs, components in the SAD. Warnings only."""
    if kind == SWDD_TRACE:
        btm = _trace_script("swdd-generator")
        files = sorted(md.rglob("*.md")) if md.is_dir() else []
        units = [u for f in files for u, _ in btm.parse_units(f.read_text(encoding="utf-8", errors="replace"))]
        comps = [c["id"] for f in files for c in btm.parse_components(f.read_text(encoding="utf-8", errors="replace"))]
        comps += [c for f in files for c, _, _ in btm.parse_mapping(f.read_text(encoding="utf-8", errors="replace"))]
        checks = (("详设单元", list(dict.fromkeys(units)), "swdd_docs"),
                  ("架构组件", [c for c in dict.fromkeys(comps) if "TBD" not in c], "sad_doc"))
    elif kind == SAD_TRACE:
        btm = _trace_script("sad-generator")
        text = md.read_text(encoding="utf-8", errors="replace")
        checks = (("软件需求", [r["id"] for r in btm.parse_trace_table(text)], "srs"),
                  ("架构组件", [c["id"] for c in btm.parse_components(text)], "sad_doc"))
    else:
        btm = _trace_script("srs-generator")
        text = md.read_text(encoding="utf-8", errors="replace")
        checks = (("软件需求", [r.id for r in btm.parse_requirements(text)], "srs"),
                  ("系统需求", [i["id"] for i in btm.parse_list(text, "系统需求")], "system_req"),
                  ("系统架构", [i["id"] for i in btm.parse_list(text, "系统架构")], "sys_arch"))
    out = []
    for what, ids, key in checks:
        paths = (inputs.get(key) or {}).get("paths") or []
        if not ids or not paths:
            continue
        texts = [_doc_text(p) for p in paths]
        if any(t is None for t in texts):
            odd = next(p for p, t in zip(paths, texts) if t is None)
            out.append(f"{INPUTS[key]['label']}有 {Path(odd).suffix} 文件，工作台没有核对其中的{what}编号，请人工核对")
            continue
        flat = re.sub(r"\s+", "", "".join(texts))
        missing = [i for i in ids if re.sub(r"\s+", "", i) not in flat]
        if missing:
            out.append(f"追溯整理里有 {len(missing)} 个{what}编号在{INPUTS[key]['label']}里找不到原文（Word 自动编号的除外，"
                       "请核对）：" + "、".join(missing[:10]) + ("等" if len(missing) > 10 else ""))
    return out


def fix_failure(task: dict[str, Any]) -> dict[str, str]:
    """{"stopped": why} when the last round of correcting a document ended without an answer (e.g. the account's limit)."""
    why = (task["runs"] or [{}])[-1].get("why")
    return {"stopped": why} if why else {}


class ScriptRunner:
    """Runs the skills' scripts (render, Word, gates); replaced by a fake in tests."""

    def __init__(self, h: Home, cfg: dict[str, Any]):
        self.h, self.cfg = h, cfg

    def run(self, skill: str, script: str, args: list[str], path_first: str | None = None,
            timeout: int = 900) -> tuple[int, str]:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        if path_first:
            env["PATH"] = path_first + os.pathsep + env.get("PATH", "")
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / skill / "scripts" / script), *args],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                               timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, f"{script} 超过 {timeout} 秒没有结束"
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()

    def plantuml(self) -> tuple[str | None, str]:
        return plantuml_shim(self.h, self.cfg)

    def check_form(self, doc: str, path: str) -> list[str]:
        return check_template(doc, path)



class DesignFlow(quota.Pausable):
    """The design board's state machine. One processing slot with the development workflow: `others` tells
    whether a development item holds it (set by scheduler.Scheduler / the web backend)."""

    LABELS = STATUS_LABEL

    def __init__(self, store: DesignStore, cfg: dict[str, Any], *, runner: Callable | None = None,
                 scripts: ScriptRunner | None = None, on_event: Callable | None = None):
        self.store, self.cfg, self.h = store, cfg, store.h
        self.runs = self.h.runs
        self.runner = runner
        self.scripts = scripts or ScriptRunner(self.h, cfg)
        self.on_event = on_event
        self.others: Callable[[], dict[str, Any] | None] | None = None

    # ---------------------------------------------------------- queue
    def active(self) -> dict[str, Any] | None:
        busy = [t for t in self.store.all() if t["status"] in AUTO]
        return busy[0] if busy else None

    @staticmethod
    def queue_key(task: dict[str, Any]) -> tuple:
        return (0 if task.get("resume_to") else 1), task.get("queued_at", ""), int(task["id"][3:])

    def next_queued(self, ready: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any] | None:
        q = sorted((t for t in self.store.all() if t["status"] == "queued" and (not ready or ready(t))), key=self.queue_key)
        return q[0] if q else None

    def project(self, task: dict[str, Any]) -> dict[str, Any] | None:
        """The registered project of the task (项目信息), None for an older task made for any folder."""
        p = (self.cfg.get("projects") or {}).get(task.get("project") or "")
        return p if p and p.get("repo") else None

    def start(self, task: dict[str, Any]) -> str:
        resume = task.pop("resume_to", None)
        on = self._starting(task)
        to = resume or first_step(task["kind"])
        p = self.project(task)
        if p:                                       # 项目信息 as it is now (user request 2026-12-23)
            problem = projects.task_workspace(task, p, fresh=not resume)
            if problem:
                self._fail(task, to, problem)
                return f"{task['id']}: queued -> failed"
            bind_project(task, p)
            problems = [x for x in problems_before_resume(task, to) if "多个候选" not in x]
            if problems:
                self._fail(task, to, f"项目信息不满足这个设计任务（以分支 {p.get('target_branch')} 的内容为准）："
                           + "；".join(problems))
                return f"{task['id']}: queued -> failed"
        if not resume:
            task["backup"] = self._backup(task)
        self.store.transition(task, to, "orchestrator", f"轮到该设计任务，{'接着做' if on else '开始'}{STATUS_LABEL[to]}")
        return f"{task['id']}: queued -> {to}"

    def _backup(self, task: dict[str, Any]) -> str:
        """Copy what this run overwrites -- the registered SRS / SAD with its Word file, pictures and 追溯矩阵, the
        SWDD folders of the chosen modules -- to runs/<编号>/backup/<时间>/ (user decision 2026-12-23). "" when
        there is nothing yet."""
        import datetime as dt
        dest = self.runs / task["id"] / "backup" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        copied = False
        for doc in docs_of(task["kind"]):
            folder = Path(out_dir(task, doc))
            if doc == "swdd":
                srcs = [folder / name for name, _ in module_list(task)]
                files = [trace_path(task, "swdd")]
            elif is_trace(task["kind"]):
                srcs, files = [], [trace_path(task, doc)]
            else:
                names = out_names(task, doc)
                srcs = [folder / names["images_dir"]]
                files = [folder / names["md"], folder / names["docx"], folder / names["trace"],
                         Path(projects.trace_list_of(folder / names["md"]))]
                files += [Path(conflict_list_path(task))] if doc == "sad" else []
            for s in srcs:
                if s.is_dir():
                    shutil.copytree(s, dest / doc / s.name, dirs_exist_ok=True)
                    copied = True
            for f in files:
                if f.is_file():
                    (dest / doc).mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dest / doc / f.name)
                    copied = True
        return dest.as_posix() if copied else ""

    def tick(self) -> str | None:
        task = self.active()
        if task is None:
            if self.others and self.others():
                return None
            nxt = self.next_queued()
            return self.start(nxt) if nxt else None
        before = task["status"]
        self.step(task["id"])
        return f"{task['id']}: {before} -> {self.store.load(task['id'])['status']}"

    def _go(self, task: dict[str, Any], to: str, note: str) -> None:
        """Into the queue; it starts when the slot is free (never next to a running development item)."""
        if to != first_step(task["kind"]):
            task["resume_to"] = to
        else:
            task.pop("resume_to", None)
        task["queued_at"] = now_iso()
        self.store.transition(task, "queued", "human", note)

    # ---------------------------------------------------------- one step
    def step(self, did: str) -> None:
        task = self.store.load(did)
        step = task["status"]
        if step not in AUTO:
            raise ActionError(f"{did} 当前是「{STATUS_LABEL.get(step, step)}」，不是自动执行的步骤")
        if self._stopped(task, step):
            return
        quota.begin(self.runs, did, step)
        if step == "export":
            self._export(task)
            return
        if step in GEN.values() and not self._check_forms(task, step):
            return
        if step == "gen_swdd":
            self._step_swdd(task)
            return
        if step == "gen_trace":
            self._step_trace(task)
            return
        if step == "revise":
            self._step_revise(task)
            return
        doc = "srs" if step == "gen_srs" else "sad"
        d = self.runs / did
        d.mkdir(parents=True, exist_ok=True)
        try:
            Path(out_dir(task, doc)).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._fail(task, step, f"不能创建输出目录 {out_dir(task, doc)}：{e}")
            return
        try:                                           # only a Word file there: its Markdown first (2026-12-26)
            self._seed_from_word(task, doc)
        except Exception as e:                         # docconv.ConversionError, an unreadable file
            self._fail(task, step, f"输出位置已有 Word 文档，但转换成 Markdown 失败：{e}")
            return
        srs_update.keep(task, d)
        self.store.save(task)
        md_before = quota.state(self.runs, did, "md_before",
                                (Path(out_dir(task, doc)) / out_names(task, doc)["md"]).is_file())
        job_path = d / f"{doc}_job.json"
        self._write_job(did, job_path, build_job(task, doc, self._facts(task, doc)))
        n = sum(1 for r in task["runs"] if r.get("step") == step) + 1
        started = now_iso()
        res = self._call(task, step, doc, job_path, d / f"{step}.{n}")
        task = self.store.load(did)                    # a person may have asked to stop meanwhile
        self._ran(task, res, {"step": step, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"{DOC_NAME[doc]}生成失败：{fail_text(res)}")
            return
        data = res.data or {}
        md = Path(data.get("md_path") or (Path(out_dir(task, doc)) / out_names(task, doc)["md"]))
        if not md.is_file():
            self._fail(task, step, f"agent 报告完成，但没有找到输出文件 {md.as_posix()}")
            return
        task.setdefault("results", {})[doc] = {
            "md": md.as_posix(), "summary": data.get("summary", ""), "tbd": data.get("tbd_count", 0),
            "new_gaps": data.get("new_gaps") or [], "conflicts": data.get("conflicts") or [],
            "proposals": data.get("proposals") or [], "agent_gates": data.get("gates", ""), "notes": data.get("notes", ""),
            **({"platform": data["platform"]} if data.get("platform") else {})}
        if md_before:
            task["results"][doc]["updated_from"] = (task.get("seeded") or {}).get(doc) or md.name
        self.store.save(task)
        task = (self._settle_srs if doc == "srs" else self._settle_sad)(task, step, job_path)
        task = task and self._settle_tbds(task, step, doc, job_path)
        if task is None:
            return
        docs = docs_of(task["kind"])
        nxt = GEN[docs[docs.index(doc) + 1]] if doc != docs[-1] else "export"
        how = (f"（在已有 Word 文档 {task['seeded'][doc]} 的基础上更新）" if (task.get("seeded") or {}).get(doc)
               else "（在已有文档的基础上更新）" if md_before else "")
        self.store.transition(task, nxt, "orchestrator", f"{DOC_NAME[doc]}已生成：{md.name}{how}")

    def _write_job(self, did: str, path: Path, job: dict[str, Any]) -> None:
        """The job file as it was when the step started: after a pause the half-written document would make it say
        that there had been one before."""
        if not (quota.going_on(self.runs, did) and path.is_file()):
            path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")

    def _check_forms(self, task: dict[str, Any], step: str) -> bool:
        """The chosen company forms, before the agent starts: a .doc is converted with Word first (41 s for the tasks of
        2026-12-29, which the submit button waited for; user request 2026-12-30: in the task). False when it stopped."""
        for doc in docs_of(task["kind"]) if task.get("word") else ():
            for tpl in ((task.get("inputs") or {}).get(TEMPLATE_KEY[doc]) or {}).get("paths") or []:
                self._say(f"检查{DOC_NAME[doc]}模板 {Path(tpl).name}"
                          + ("：先用 Word 转换成 .docx，可能要一分钟左右" if unconverted(tpl) else ""))
                bad = self.scripts.check_form(doc, tpl)
                if self._stopped(self.store.load(task["id"]), step):
                    return False
                if bad:
                    self._fail(task, step, f"{DOC_NAME[doc]}的模板 {Path(tpl).name} 不能用，还没有开始生成："
                               + "；".join(bad) + "。换模板点「修改配置」")
                    return False
        return True

    def _seed_from_word(self, task: dict[str, Any], doc: str) -> str:
        """The output place has the document as Word only (<名称>.docx, no <名称>.md): convert it, as 项目信息 does, so
        the run updates it instead of writing a new one (user decision 2026-12-26). The Word file is in the backup
        and is built again from the Markdown at export. Returns the Word file's name, "" when nothing was done."""
        names = out_names(task, doc)
        folder = Path(out_dir(task, doc))
        md, word = folder / names["md"], folder / names["docx"]
        if md.is_file() or not word.is_file():
            return ""
        from orchestrator import docconv
        for rel, data in docconv.docx_to_md(word.read_bytes(), names["md"], word.name).items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(data)
        if task.get("backup"):                       # what the document said before, for earlier_md
            shutil.copy2(md, Path(task["backup"]) / doc / md.name)
        task.setdefault("seeded", {})[doc] = word.name
        self.store.save(task)
        return word.name

    def _step_swdd(self, task: dict[str, Any]) -> None:
        """One module per tick (each is one agent run, so a cancel or a failure stops between modules, and a retry
        goes on with the modules that are not done)."""
        did, step = task["id"], "gen_swdd"
        mods = module_list(task)
        done = ((task.get("results") or {}).get("swdd") or {}).get("modules") or {}
        todo = [(n, p) for n, p in mods if n not in done]
        if not todo:
            self.store.transition(task, "export", "orchestrator", f"{len(mods)} 个模块的 SWDD 已生成")
            return
        name, source = todo[0]
        d = self.runs / did
        d.mkdir(parents=True, exist_ok=True)
        md = swdd_md(task, name)
        try:
            md.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._fail(task, step, f"不能创建输出目录 {md.parent.as_posix()}：{e}")
            return
        try:                                          # no cscope, no SWDD: said before an agent is started
            tables = self._call_tables(task, {name: source})
        except callgraph.CallGraphError as e:
            self._fail(task, step, str(e))
            return
        graph = tables.paths[name]
        job_path = d / f"swdd_{safe_filename(name) or 'module'}_job.json"
        added = self._swdd_added(task)
        self._write_job(did, job_path, build_swdd_job(task, name, source, d, tables.path_map, tables.left_out, added, graph))
        n = sum(1 for r in task["runs"] if r.get("step") == step and r.get("module") == name) + 1
        started = now_iso()
        try:
            res = self._call(task, step, "swdd", job_path, d / f"{step}.{safe_filename(name) or 'module'}.{n}",
                             prompt=swdd_prompt(task, name, job_path, added), schema=SWDD_SCHEMA, workdir=md.parent)
        finally:
            tables.unlink()                       # the links only; never left behind for a later clean-up to follow
        task = self.store.load(did)
        self._ran(task, res, {"step": step, "module": name, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"模块 {name} 的 SWDD 生成失败：{fail_text(res)}")
            return
        data = res.data or {}
        got = Path(data.get("md_path") or md)
        if not got.is_file():
            self._fail(task, step, f"模块 {name}：agent 报告完成，但没有找到输出文件 {got.as_posix()}")
            return
        autofix: dict[str, Any] = {}
        if doc_template(task, "swdd"):
            stopped = False

            def fix(found: list[str], k: int) -> dict[str, Any] | None:
                nonlocal task, stopped
                task, stopped, out = self._fix(task, step, "swdd", job_path, k, swdd_fix_prompt(
                    got.as_posix(), found, doc_template(task, "swdd"), fix_context(task, job_path)))
                return out
            autofix = srs_check.settle(lambda: self._swdd_unwritten(task, got), fix)
            if stopped:
                return
            autofix.update(fix_failure(task))
        task, fixed = self._settle_graph(task, step, job_path, got, graph)
        if task is None:
            return
        for k, v in fixed.items():
            autofix[k] = autofix[k] + v if k in autofix and k != "stopped" else v
        task.setdefault("results", {}).setdefault("swdd", {}).setdefault("modules", {})[name] = {
            "md": got.as_posix(), "source": source, "call_graph": graph, "summary": data.get("summary", ""), "units": data.get("units", 0),
            "tbd": data.get("tbd_count", 0), "deviations": data.get("deviations") or [],
            "new_gaps": data.get("new_gaps") or [], "notes": data.get("notes", ""), **({"autofix": autofix} if autofix else {})}
        left = len(todo) - 1
        if left:
            self.store.transition(task, step, "orchestrator", f"模块 {name} 的 SWDD 已生成（{len(mods) - left}/{len(mods)}）")
        else:
            self.store.transition(task, "export", "orchestrator", f"模块 {name} 的 SWDD 已生成，{len(mods)} 个模块全部完成")

    def _call_tables(self, task: dict[str, Any], modules: dict[str, str]) -> callgraph.Tables:
        root = task.get("root") or ""
        return callgraph.prepare(root if root and Path(root).is_dir() else next(iter(modules.values())), modules,
                                 self.runs / task["id"], self._say)

    def _settle_graph(self, task: dict[str, Any], step: str, job_path: Path, md: Path, graph: str,
                      before: list[str] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """The SWDD just written against the module's call table, what differs given back to the agent (user request
        2026-12-30); after a revision only what it brought in (`before`). (task, what was done); task None: stopped.
        What is left is shown with the checks of the document (_graph_gate)."""
        stopped = False

        def found() -> list[str] | None:
            errors = callgraph.compare(md, graph)["errors"]
            return errors and [x for x in errors if x not in (before or [])]

        def fix(items: list[str], k: int) -> dict[str, Any] | None:
            nonlocal task, stopped
            task, stopped, out = self._fix(task, step, "swdd", job_path, k, swdd_graph_fix_prompt(
                md.as_posix(), items, graph, fix_context(task, job_path)))
            return out
        done = srs_check.settle(found, fix)
        if stopped:
            return None, {}
        return task, {**done, **fix_failure(task)} if done["rounds"] else {}

    def _graph_gate(self, res: dict[str, Any], md: Path) -> dict[str, Any] | None:
        """调用关系 among the checks of a module's SWDD; None for one written before the tables existed."""
        if not res.get("call_graph"):
            return None
        r = callgraph.compare(md, res["call_graph"])
        if r["errors"] is None:
            return {"name": "调用关系", "ok": None, "output": f"没有核对：{r['why']}"}
        return {"name": "调用关系", "ok": not r["errors"], "full": True,
                "text": ("未通过" if r["errors"] else "通过") + (f"；另有 {r['review']} 个函数由 agent 读源码确认，见 agent 的说明" if r["review"] else ""),
                "output": difference_text("SWDD 和源码的函数调用关系", r["errors"]) if r["errors"] else ""}

    def _swdd_added(self, task: dict[str, Any]) -> list[dict[str, Any]]:
        """What the chosen template has besides the skill's own sections, with its instructions."""
        tpl = doc_template(task, "swdd")
        if not tpl:
            return []
        code, out = self.scripts.run("swdd-generator", "template_diff.py", [tpl, "--added"])
        return (_json_in(out).get("added") or []) if code == 0 else []

    def _swdd_unwritten(self, task: dict[str, Any], md: Path) -> list[str] | None:
        """What the template asks for and the SWDD does not have (sections, columns); None when the script did not run."""
        code, out = self.scripts.run("swdd-generator", "template_diff.py", [doc_template(task, "swdd"), "--check", str(md)])
        return _json_in(out).get("errors") if code in (0, 1) else None

    def _step_trace(self, task: dict[str, Any]) -> None:
        """只生成追溯矩阵: the agent writes down the links the documents have (runs/<编号>/trace_source.md); every ID in
        it is then looked up in its document, so an ID the documents do not have is reported, not trusted."""
        did, step, kind = task["id"], "gen_trace", task["kind"]
        doc = TRACE_KINDS[kind]
        d = self.runs / did
        d.mkdir(parents=True, exist_ok=True)
        try:
            Path(out_dir(task, doc)).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._fail(task, step, f"不能创建输出目录 {out_dir(task, doc)}：{e}")
            return
        md = trace_source_path(task, d)
        if not quota.going_on(self.runs, did):        # never a result of an earlier run
            if md.is_dir():
                shutil.rmtree(md)
            md.unlink(missing_ok=True)
        if kind == SWDD_TRACE:
            md.mkdir(parents=True, exist_ok=True)
        job_path = d / "trace_job.json"
        job_path.write_text(json.dumps(build_trace_job(task, d), ensure_ascii=False, indent=2), encoding="utf-8")
        n = sum(1 for r in task["runs"] if r.get("step") == step) + 1
        started = now_iso()
        res = self._call(task, step, doc, job_path, d / f"{step}.{n}", prompt=trace_prompt(task, job_path, md),
                         schema=TRACE_SCHEMAS[kind], workdir=d)
        task = self.store.load(did)
        self._ran(task, res, {"step": step, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"整理追溯关系失败：{fail_text(res)}")
            return
        if not (md.is_file() or (md.is_dir() and any(md.rglob("*.md")))):
            self._fail(task, step, f"agent 报告完成，但没有找到追溯整理文件 {md.as_posix()}")
            return
        data = res.data or {}
        task.setdefault("results", {})[doc] = {
            "trace_source": md.as_posix(), "summary": data.get("summary", ""), "notes": data.get("notes", ""),
            "counts": {k: data.get(k, 0) for k in TRACE_COUNTS[kind]},
            "source_warnings": check_trace_source(md, task.get("inputs") or {}, kind)}
        done = {TRACE_ONLY: f"软件需求 {data.get('software_requirements', 0)} 条，"
                            f"其中写了覆盖关系的 {data.get('linked', 0)} 条",
                SAD_TRACE: f"软件需求 {data.get('software_requirements', 0)} 条，分配到组件的 {data.get('linked', 0)} 条；"
                           f"组件 {data.get('components', 0)} 个",
                SWDD_TRACE: f"{data.get('modules', 0)} 个模块，单元 {data.get('units', 0)} 个，"
                            f"写明所属组件的 {data.get('linked', 0)} 个"}[kind]
        self.store.transition(task, "export", "orchestrator", f"追溯关系已整理：{done}")

    def _step_revise(self, task: dict[str, Any]) -> None:
        """验收不通过: the agent changes the documents it wrote as the latest feedback says; then export checks and
        outputs them again and the task waits for acceptance once more."""
        did, step = task["id"], "revise"
        fb = (task.get("feedback") or [None])[-1]
        docs = written_docs(task)
        if not fb or not docs:
            self._fail(task, step, "没有反馈意见或没有可修改的文档")
            return
        missing = [d["md"] for d in docs if not Path(d["md"]).is_file()]
        if missing:
            self._fail(task, step, "要修改的文档不见了：" + "、".join(missing))
            return
        srs = next((Path(x["md"]) for x in docs if x["doc"] == "srs"), None)
        text = lambda key, p: quota.state(self.runs, did, key, p.read_text(encoding="utf-8", errors="replace") if p else "")
        srs_before = text("srs_before", srs)
        sad = next((Path(x["md"]) for x in docs if x["doc"] == "sad"), None)
        sad_before = text("sad_before", sad)
        d = self.runs / did
        if not is_trace(task["kind"]) and "before" not in fb:      # once per round: a retry starts from the same lists
            fb["before"] = review_items.snapshot(task)
            self.store.save(task)
        mods = {x["label"].removeprefix("SWDD · "): x["md"] for x in docs if x["doc"] == "swdd"}
        tables, graph_before = None, {}
        if mods:
            made = task["results"]["swdd"]["modules"]
            try:
                tables = self._call_tables(task, {m: made[m]["source"] for m in mods})
            except callgraph.CallGraphError as e:
                self._fail(task, step, str(e))
                return
            tables.unlink()                           # the tables have the real paths
            graph_before = quota.state(self.runs, did, "graph_before", {
                m: callgraph.compare(md, tables.paths[m])["errors"] or [] for m, md in mods.items()})
        job_path = d / f"revise_job.{fb['round']}.json"
        job_path.write_text(json.dumps({**build_revise_job(task, self._facts(task, docs[0]["doc"])), **({"call_graph": tables.paths} if tables else {})},
                                       ensure_ascii=False, indent=2), encoding="utf-8")
        n = sum(1 for r in task["runs"] if r.get("step") == step) + 1
        started = now_iso()
        workdir = d if is_trace(task["kind"]) else Path(out_dir(task, docs_of(task["kind"])[0]))
        images = [f for f in fb.get("files") or [] if Path(f).suffix.lower() in IMAGE_EXTS and Path(f).is_file()]
        res = self._call(task, step, docs[0]["doc"] if docs[0]["doc"] in DOC_SKILL else "srs", job_path,
                         d / f"{step}.{n}", prompt=revise_prompt(task, job_path),
                         schema=review_items.schema(REVISE_SCHEMA, fb["before"]) if fb.get("before") else REVISE_SCHEMA,
                         workdir=workdir, images=images)
        task = self.store.load(did)
        self._ran(task, res, {"step": step, "round": fb["round"], "agent": res.agent, "started_at": started,
                             "ended_at": now_iso(), "ok": res.ok, "error": res.error or "",
                             "duration_s": res.duration_s, "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"按意见修改失败：{fail_text(res)}")
            return
        data = res.data or {}
        task["feedback"][-1]["reply"] = {k: data.get(k) or ([] if k in ("changes", "not_done") else "")
                                         for k in ("summary", "changes", "not_done", "notes")}
        update = fb.get("srs_update")
        if fb.get("before"):
            task["feedback"][-1]["reply"]["items"] = review_items.merge(task, fb["before"], data, fb["round"])
        if srs_before:
            self.store.save(task)
            task = self._settle_srs(task, step, job_path, srs_before)
            task = task and self._settle_tbds(task, step, "srs", job_path, srs_before)
            if task is None:
                return
        if sad_before:
            self.store.save(task)
            task = self._settle_sad(task, step, job_path, sad_before, update["srs"] if update else "")
            task = task and self._settle_tbds(task, step, "sad", job_path, sad_before)
            if task is None:
                return
        for m, md in mods.items():
            self.store.save(task)
            task, fixed = self._settle_graph(task, step, job_path, Path(md), tables.paths[m], graph_before.get(m))
            if task is None:
                return
            mod = task["results"]["swdd"]["modules"][m]
            mod["call_graph"] = tables.paths[m]
            mod.pop("autofix", None)                  # of the round before
            if fixed:
                mod["autofix"] = fixed
        if update:                                    # only now: a round that failed or was stopped changes nothing here
            task["srs_used"] = {"file": update["new_srs"], "version": update["new"]}
        if is_trace(task["kind"]):                    # the IDs are looked up in their documents again
            src = task["results"][TRACE_KINDS[task["kind"]]]
            src["source_warnings"] = check_trace_source(Path(src["trace_source"]), task.get("inputs") or {},
                                                        task["kind"])
        task["feedback"][-1].pop("before", None)      # taken over: only a round that starts again needs it
        self.store.transition(task, "export", "orchestrator",
                              f"已按{'新版软件需求' if update else '第 ' + str(fb['round']) + ' 轮意见'}修改：{data.get('summary', '')}".rstrip("："))

    def _call(self, task: dict[str, Any], step: str, doc: str, job_path: Path, log_base: Path, *,
              prompt: str = "", schema: dict[str, Any] | None = None, workdir: Path | None = None,
              images: list[str] | None = None, fix: bool = False):
        from orchestrator import models
        from orchestrator.agents import StepPolicy, run_agent, spec_from_config
        runner = self.runner or run_agent
        agent = models.agent_for(self.cfg, f"design.{step}")
        dirs = {Path(out_dir(task, d)).as_posix() for d in docs_of(task["kind"])} | {job_path.parent.as_posix()}
        if doc == "swdd" and task.get("root"):        # callers of a module's functions are found in the whole project
            dirs.add(Path(task["root"]).as_posix())
        for row in (task.get("inputs") or {}).values():
            for p in row.get("paths") or []:
                dirs.add((Path(p) if Path(p).is_dir() else Path(p).parent).as_posix())
        srs_md = ((task.get("results") or {}).get("srs") or {}).get("md")
        if srs_md:
            dirs.add(Path(srs_md).parent.as_posix())
        policy = StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Edit", "Write", "Skill",
                                           "Bash(python *)", "Bash(python3 *)", "Bash(py *)"]
                            + (["Bash(cscope *)"] if doc == "swdd" else []),
                            disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"],
                            codex_sandbox="workspace-write", add_dirs=sorted(dirs), images=list(images or []))
        timeout = (self.cfg.get("timeouts") or {}).get(step, DEFAULT_TIMEOUT_S)
        return quota.call(self.runs, task["id"], f"{step}.{doc}.{job_path.stem}{'.fix' if fix else ''}", runner, agent,
                      spec_from_config(self.cfg, agent, f"design.{step}"), prompt or gen_prompt(task, doc, job_path),
                      once=not fix,
                      workdir=workdir or Path(out_dir(task, doc)), timeout_s=timeout, schema=schema or (SAD_RESULT_SCHEMA if doc == "sad" else RESULT_SCHEMA),
                      log_base=log_base,
                      policy=policy, rules=None, retries=self.cfg.get("agent_retry", 1), on_event=self.on_event,
                      stop_requested=lambda: control.pending(self.runs, task["id"]) is not None)

    def _say(self, text: str) -> None:
        """One line of 执行动态 for what the workbench's own scripts are doing."""
        if self.on_event:
            self.on_event("工作台", {"type": "workbench", "text": text})

    def _export(self, task: dict[str, Any]) -> None:
        """Check the documents (TBD count, SAD gates) and write the Word versions."""
        results = task.setdefault("results", {})
        problems = []
        path_first, puml_problem = (None, "")
        if task.get("word"):
            path_first, puml_problem = self.scripts.plantuml()
        for doc in docs_of(task["kind"]):
            if is_trace(task["kind"]):                # no document of its own: the matrix only
                continue
            if doc == "swdd":
                problems += self._export_swdd(task, path_first, puml_problem)
                continue
            res = results.get(doc) or {}
            md = Path(res.get("md", ""))
            if not md.is_file():
                problems.append(f"{DOC_NAME[doc]}的 Markdown 不见了：{md.as_posix()}")
                continue
            raw = md.read_bytes().decode("utf-8", errors="replace")
            text = settle_proposals(task, doc, raw)
            if text != raw:
                md.write_bytes(text.encode("utf-8"))
            res["tbds"] = tbds.listing(text, res.get("new_gaps") or [])
            res["tbd"] = res["tbds"]["count"]
            res.pop("docx_notes", None)
            self._say(f"检查{DOC_NAME[doc]}：" + ("章节、接口表和图" if doc == "srs" else "双向追溯、分层自洽和章节结构"))
            if doc == "srs":
                res["gates"] = [self._structure_gate(task, md)]
            if doc == "sad":
                srs = (results.get("srs") or {}).get("md") or next(iter((task["inputs"].get("srs") or {}).get("paths") or []), "")
                gates = []
                if srs and Path(srs).suffix.lower() == ".md":
                    code, out = self.scripts.run("sad-generator", "trace_check.py", ["--srs", srs, "--sad", str(md), "--reverse"])
                    gates.append({"name": "双向追溯", "ok": code == 0, "output": out[-1500:]})
                else:
                    gates.append({"name": "双向追溯", "ok": None, "output": "SRS 不是 Markdown，没有运行追溯门禁"})
                code, out = self.scripts.run("sad-generator", "layer_check.py", ["--sad", str(md)])
                gates.append({"name": "分层自洽", "ok": code == 0, "output": out[-1500:]})
                if sad_structure_applies(task):
                    gates.append(self._sad_gate(task, md))
                res["gates"] = gates
            if not task.get("word"):
                continue
            names = out_names(task, doc)
            folder = Path(out_dir(task, doc))
            img = folder / names["images_dir"]
            rendered = folder / f"{names['stem']}.rendered.md"
            self._say(f"渲染图（{len(DIAGRAM_RE.findall(text))} 个），图多时要几分钟")
            code, out = self.scripts.run(DOC_SKILL[doc], "render_diagrams.py",
                                         [str(md), "--outdir", str(img), "--rendered-md", str(rendered)],
                                         path_first=path_first)
            warn = [x for x in out.splitlines() if "WARN" in x or "跳过" in x]
            if puml_problem:
                warn.insert(0, puml_problem)
            # exit 1 with the rendered Markdown written: some diagrams were not rendered (the skills since the WSL2
            # support, 2026-12-22). They stay as code in the Word file, listed first -- as for the SWDD; only a run
            # that wrote no rendered Markdown fails the export (user decision 2026-12-22)
            if code == 1 and rendered.is_file():
                n = re.search(r"(\d+) 个图未渲染", out)
                warn = [x for x in warn if not x.startswith("ERROR")]
                warn.insert(0, f"{n.group(1) if n else '有'} 个图未渲染：Word 里这些图保留为代码，请检查图的写法或出图工具")
            elif code != 0 or not rendered.is_file():
                problems.append(f"{DOC_NAME[doc]}渲染图失败：{out[-400:]}")
                continue
            # on the chosen company form (套壳), else the skill's built-in layout (user decisions 2026-12-19)
            docx = folder / names["docx"]
            self._say(f"生成 Word：{docx.name}")
            tpl = next(iter((task["inputs"].get(TEMPLATE_KEY[doc]) or {}).get("paths") or []), "")
            code, out = self.scripts.run(DOC_SKILL[doc], f"build_{doc}_docx.py",
                                         [str(rendered), "--out", str(docx), "--version", task.get("version") or "V0.1"]
                                         + (["--template", tpl] if tpl else []))
            if code != 0 or not docx.is_file():
                problems.append(f"{DOC_NAME[doc]}生成 Word 失败：{out[-400:]}")
                continue
            res["docx"], res["render_warnings"] = docx.as_posix(), warn[:20]
            res["docx_notes"] = _notes_in(out)        # what adapting to the template changed or left out of the Word file
        if (task.get("trace") or is_trace(task["kind"])) and not problems:
            self._say("生成追溯矩阵")
            problems += self._export_trace(task)
        if not problems:
            self._list_conflicts(task)
        self.store.save(task)
        if problems:
            self._fail(task, "export", "；".join(problems))
            return
        task.pop("accept_error", None)
        self._place(task)
        shown = placing.view(task)
        where = ("；".join(f"{DOC_NAME[d]}到 {out_dir(shown, d)}" for d in docs_of(task["kind"]))
                 if not is_trace(task["kind"]) else f"追溯矩阵到 {out_dir(shown, docs_of(task['kind'])[0])}")
        rounds = len(task.get("feedback") or [])
        self.store.transition(task, "review", "orchestrator",
                              (f"第 {rounds} 轮修改已输出" if rounds else "已输出") + f"{where}；等待人工验收")

    def _place(self, task: dict[str, Any]) -> list[str]:
        """The documents into the project folder (placing.py); the reasons when they stay in the worktree."""
        if placing.worktree(task) is None:
            return []
        self._say("把文档放进项目文件夹")
        try:
            return placing.place(task, self.project(task), self._outputs(task))
        except (OSError, gitops.GitError) as e:       # e.g. opened in Word between the check and the writing
            old = task.get("placed") or {}
            task["placed"] = {"at": old.get("at", ""), "files": old.get("files") or {}, "problems": [f"没有写成：{e}"]}
            return task["placed"]["problems"]

    def place_again(self, did: str) -> str:
        """放到项目文件夹: once more, after the reason it did not work is gone (or for a task from before 2026-12-29)."""
        task = self.store.load(did)
        if task["status"] != "review":
            raise ActionError(f"{did} 不在待验收状态")
        problems = self._place(task)
        self.store.save(task)
        if problems:
            raise ActionError("；".join(problems))
        return f"文档已放到项目文件夹 {(task.get('placed') or {}).get('at', '')}，还没有提交"

    def _take_edits(self, task: dict[str, Any]) -> tuple[list[str], list[Path]]:
        """What the person changed by hand in the project folder: into the worktree. (Names, the Word / Excel files
        among them: those are built from the Markdown, so the agent has to carry such changes over.)"""
        changed = placing.pull(task)
        wt = placing.worktree(task)
        return changed, [wt / r for r in changed if Path(r).suffix.lower() in (".docx", ".xlsx")]

    def _list_conflicts(self, task: dict[str, Any]) -> None:
        """Write 冲突清单 of an architecture task as things stand: at export, and again with the person's decisions."""
        path, res = conflict_list_path(task), (task.get("results") or {}).get("sad") or {}
        if not path or not res.get("md"):
            return
        res.pop("conflict_list_error", None)
        try:
            write_conflict_list(task, path)
            res["conflict_list"] = path
        except OSError as e:                          # open in Excel: the page has the conflicts all the same
            res["conflict_list_error"] = f"冲突清单没有写成（文件可能正在 Excel 里打开）：{e}"

    def accept(self, did: str, note: str = "", push: bool = False) -> str:
        """验收通过 (user request 2026-12-25): commit the documents to the project's branch, register a new SRS / SAD in
        项目信息, then the task is done. Pushed only when the person chose so (`push`, user request 2026-12-30). When the
        commit cannot be made the task stays 待验收 with the reason."""
        task = self.store.load(did)
        if task["status"] != "review":
            raise ActionError(f"{did} 不在待验收状态")
        items, props = conflict_items(task), proposal_items(task)
        open_ = [c for c in items + props if not c["choice"]]
        if open_:
            raise ActionError(f"还有 {how_many(open_)}没有确认：请在「需要确认」里逐条确认，再验收通过")
        change = [c for c in items + props if c["choice"] == "change" and not c["applied"]]
        if change:
            raise ActionError(f"有 {how_many(change)}选了「需要修改」：请点「提交确认」让 agent 修改，改完再验收")
        if any(c["choice"] in ("ok", "hold") and not c["written"] for c in props):
            raise ActionError("设计建议的确认结果还没有写进文档：请点「提交确认」，重新输出后再验收")
        edited, _ = self._take_edits(task)
        newer = self.srs_news(task)
        newer = newer if newer and newer["changes"] else None
        self._list_conflicts(task)
        problems = self._place(task) if placing.folder(task, self.project(task)) else []
        problems = problems or self._publish(task, push)
        if problems:
            task["accept_error"] = "；".join(problems)
            self.store.save(task)
            raise ActionError(task["accept_error"])
        task.pop("accept_error", None)
        pub = (task.get("results") or {}).get("published") or {}
        rounds = len(task.get("feedback") or [])
        done = "验收通过" + (f"（修改 {rounds} 轮）" if rounds else "") + (f"：{note}" if note else "")
        if edited:
            done += "；含你在项目文件夹里手动改过的文件：" + "、".join(edited)
        if items:
            kept = sum(1 for c in items if c["choice"] == "ok")
            done += f"；输入冲突 {len(items)} 处已确认（保持 {kept} 处，修改 {len(items) - kept} 处）"
        if props:
            n = {k: sum(1 for c in props if c["choice"] == k) for k in ("ok", "change", "hold")}
            done += f"；设计建议 {len(props)} 条已确认（采用 {n['ok']} 条，修改 {n['change']} 条，待定 {n['hold']} 条）"
        if pub.get("commit"):
            done += f"；已提交到开发分支 {pub['branch']}（{pub['commit'][:10]}）" + (pub.get("push_note") or "")
        elif pub.get("files"):
            done += "；内容和开发分支里的一样，没有新提交" + (pub.get("push_note") or "")
        if newer:
            done += f"；软件需求已有新版本（{srs_update.names(newer)}），文档仍按原来的版本"
        done += "".join("；" + n for n in (task.get("work") or {}).get("sync") or [])
        if pub.get("registered"):
            done += "；已登记到项目信息：" + "、".join(pub["registered"])
        self.store.transition(task, "done", "human", done)
        return done

    def confirm_conflicts(self, did: str, choices: dict[str, dict[str, str]]) -> str:
        """需要确认的冲突 (user request 2026-12-25): each conflict between the inputs is kept as written ("ok") or
        changed ("change", with what it should say). The agent's design suggestions (2026-12-29) likewise, or left
        undecided ("hold"). The changes become one round of feedback for the agent; suggestions adopted or left
        undecided only need the documents written again. The task waits for acceptance again afterwards."""
        task = self.store.load(did)
        if task["status"] != "review":
            raise ActionError(f"{did} 不在待验收状态")
        every = lambda: conflict_items(task) + proposal_items(task)                # noqa: E731
        items = {c["key"]: c for c in every()}
        review = task.setdefault("conflict_review", {})
        for key, ch in (choices or {}).items():
            if key not in items or items[key]["applied"] or items[key].get("written"):
                continue
            choice, text = (ch or {}).get("choice") or "", ((ch or {}).get("text") or "").strip()
            if choice == "change" and not text:
                raise ActionError(f"「{items[key]['item']}」选了需要修改：请写明要改成什么")
            if choice in ("ok", "change") or (choice == "hold" and "proposal" in items[key]):
                review[key] = {"choice": choice, "text": text if choice != "ok" else "",
                               # nothing in the text to take away
                               **({"written": True} if choice == "ok" and items[key].get("marked") is False else {})}
        self._list_conflicts(task)
        self.store.save(task)
        open_ = [c for c in every() if not c["choice"]]
        # changes, and an undecided suggestion the agent did not mark in the text: only the agent can write those
        change = [c for c in every() if not c["applied"] and (
            c["choice"] == "change" or (c["choice"] == "hold" and not c["marked"] and not c["written"]))]
        write = [c for c in proposal_items(task) if c["choice"] in ("ok", "hold") and not c["written"]]
        if open_:
            if change:
                raise ActionError(f"已保存；还有 {how_many(open_)}没有确认：全部确认后再提交，agent 才会按确认结果修改")
            return f"已保存确认，还有 {how_many(open_)}没有确认"
        if not change and write:
            word = self._take_edits(task)[1]          # hand-made changes in Word: only the agent can carry them over
            self.store.save(task)
            if word:
                return self.feedback(did, "设计建议已全部确认，正文里的【待评审】标记由工作台处理，不用改。", word=word)
            self._go(task, "export", f"设计建议已全部确认（{len(write)} 条写进文档）")
            return "已全部确认，排队把结果写进文档并重新输出，完成后再请你验收"
        if not change:
            return "已保存确认，已全部确认，可以验收通过"
        bad, prop = [c for c in change if "proposal" not in c], [c for c in change if "proposal" in c]
        text = "\n".join((["以下输入冲突，验收人确认要修改（其余冲突保持文档现在的写法）："] if bad else []) + [
            f"- {c['label']} · {c['item']}：改为 {c['text']}" for c in bad]
            + (["以下设计建议，验收人的决定（其余建议不动，正文里的【待评审-编号】标记由工作台处理）："] if prop else []) + [
            f"- {c['label']} · {c['section']} {c['item']}" + (f"（标记【待评审-{c['id']}】）" if c["marked"] else "") + "："
            + (f"改为 {c['text']}，写成正式的设计结论并去掉标记" if c["choice"] == "change" else
               f"暂时定不了，正文改标【TBD-待评审：{c['text'] or c['item']}】") for c in prop])
        n = len(task.get("feedback") or []) + 1
        for c in change:
            review[c["key"]].update({"applied": n} if c["choice"] == "change" else {"written": True})
        self.store.save(task)
        return self.feedback(did, text)

    def srs_news(self, task: dict[str, Any]) -> dict[str, Any] | None:
        """软件需求已有新版本 (srs_update.state); None too when git cannot say."""
        try:
            return srs_update.state(task, self.project(task))
        except (OSError, gitops.GitError):
            return None

    def update_srs(self, did: str, note: str = "") -> str:
        """按新版更新 (user request 2026-12-30): the SRS now on the development branch replaces the one in the task's
        worktree, and a round of changes takes the document on from it, only where the SRS changed."""
        task = self.store.load(did)
        if task["status"] != "review":
            raise ActionError(f"{did} 不在待验收状态")
        news = self.srs_news(task)
        if not news or not news["changes"]:
            raise ActionError("软件需求没有新版本：开发分支上的内容和这份架构文档用的一样"
                              + ("（项目文件夹里的修改还没有提交）" if news else ""))
        try:
            srs_update.bring_in(task, news)
        except gitops.GitError as e:
            raise ActionError(f"新版软件需求没有取到临时工作目录：{e}") from e
        self.store.save(task)
        update = {"old": news["old"], "new": news["new"], "srs": task["inputs"]["srs"]["paths"][0]}
        text = (f"软件需求已更新（{srs_update.names(news)}）：{srs_update.summary(news['changes'])}。"
                "按新版软件需求更新软件架构文档，只改受影响的部分。" + (f"\n{note.strip()}" if note.strip() else ""))
        files = [(srs_update.CHANGES, srs_update.report(news)), (srs_update.OLD, news["old_text"]), (srs_update.NEW, news["new_text"])]
        self.feedback(did, text, [(n, t.encode("utf-8")) for n, t in files], update=update)
        return f"已提交按新版软件需求更新（{srs_update.names(news)}），排队修改"

    def feedback(self, did: str, text: str, files: list[tuple[str, bytes]] | None = None,
                 word: list[Path] | None = None, update: dict[str, Any] | None = None) -> str:
        """验收不通过 with feedback (user request 2026-12-25): the text and its files (runs/<编号>/feedback/<轮>/) go to
        the agent, which changes the documents in place; the task goes back into the queue for that. What the person
        changed by hand in the project folder is the text the agent starts from; a changed Word file (`word`: already
        taken over) goes along as a file, for the agent to carry its changes into the Markdown."""
        task = self.store.load(did)
        if task["status"] != "review":
            raise ActionError(f"{did} 不在待验收状态")
        text, files = (text or "").strip(), list(files or [])
        if not text:
            raise ActionError("请填写反馈意见：哪里有问题、希望怎么改")
        if len(files) > FEEDBACK_MAX_FILES:
            raise ActionError(f"附件最多 {FEEDBACK_MAX_FILES} 个")
        big = [n for n, b in files if len(b) > FEEDBACK_MAX_BYTES]
        if big:
            raise ActionError(f"附件超过 {FEEDBACK_MAX_BYTES // 1024 // 1024} MB：" + "、".join(big))
        word = list(word or []) + self._take_edits(task)[1]
        if word:
            files += [(f"{task_inputs.HAND_CHANGED}{f.name}", f.read_bytes()) for f in word]
            text += ("\n另外，验收人在项目文件夹里直接改过这些文件（见附件 " + "、".join(f"{task_inputs.HAND_CHANGED}{f.name}" for f in word)
                     + "）：和 Markdown 对照，把其中手动改的内容同步到 Markdown，它们会由 Markdown 重新生成。")
        rounds = task.setdefault("feedback", [])
        n = len(rounds) + 1
        folder = self.runs / did / "feedback" / str(n)
        saved: list[str] = []
        for name, data in files:
            base = safe_filename(Path(name).name) or "附件"
            p, i = folder / base, 1
            while p.exists():
                p, i = folder / f"{Path(base).stem}-{i}{Path(base).suffix}", i + 1
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            saved.append(p.as_posix())
        if update:
            at = {Path(p).name: p for p in saved}
            update = {**update, "changes": at[srs_update.CHANGES], "old_srs": at[srs_update.OLD], "new_srs": at[srs_update.NEW]}
        rounds.append({"round": n, "text": text, "files": saved, "time": now_iso(), **({"srs_update": update} if update else {})})
        task.pop("accept_error", None)
        self._go(task, "revise", (f"按新版软件需求更新，第 {n} 轮" if update else f"验收不通过，第 {n} 轮意见") + (f"（附件 {len(saved)} 个）" if saved else "")
                 + f"：{text[:80]}")
        return f"已提交第 {n} 轮意见，排队按意见修改"

    def _outputs(self, task: dict[str, Any]) -> list[Path]:
        """Every file this run wrote: the Markdown, its Word file and pictures, the 追溯矩阵; the SWDD folders."""
        results, out = task.get("results") or {}, []
        for doc in docs_of(task["kind"]):
            if doc == "swdd":
                for name, _ in module_list(task):
                    folder = Path(out_dir(task, "swdd")) / name
                    out += [f for f in folder.rglob("*") if f.is_file()] if folder.is_dir() else []
                tr = ((results.get("swdd") or {}).get("trace") or {}).get("xlsx")
                out += [Path(tr)] if tr else []
                continue
            res = results.get(doc) or {}
            for k in ("md", "docx"):
                if res.get(k):
                    out.append(Path(res[k]))
            if doc == "srs" and res.get("md"):            # the 追溯清单 beside it: the matrix is built from it
                out.append(Path(projects.trace_list_of(res["md"])))
            if (res.get("trace") or {}).get("xlsx"):
                out.append(Path(res["trace"]["xlsx"]))
            if res.get("conflict_list"):
                out.append(Path(res["conflict_list"]))
            if is_trace(task["kind"]):                    # the SRS's / SAD's pictures are not this task's
                continue
            names = out_names(task, doc)
            for img in (Path(out_dir(task, doc)) / names["images_dir"], Path(out_dir(task, doc)) / f"{names['stem']}_media"):
                out += [f for f in img.rglob("*") if f.is_file()] if img.is_dir() else []   # _media: from a Word file
        return [p for p in out if p.is_file()]

    def _publish(self, task: dict[str, Any], push: bool = False) -> list[str]:
        """The documents into the project's development branch (pushed too with `push`), and a new SRS / SAD registered in
        项目信息 (user decisions 2026-12-23). docs.commit changes with the SRS / SAD, so development items in
        progress start over by the existing rule. A project written in projects.yaml is not changed here."""
        name, p = task.get("project") or "", self.project(task)
        if not p:
            return []
        repo, branch = Path(p["repo"]), (task.get("work") or {}).get("branch") or p.get("target_branch") or ""
        root = Path(task.get("root") or repo)          # the task's worktree (2026-12-24), else the repository
        files = {}
        for f in self._outputs(task):
            rel = projects.relative_in(root, f)
            if placing.deliverable(rel):
                files[rel] = f.read_bytes()
        pub: dict[str, Any] = {"branch": branch, "commit": "", "files": sorted(files), "registered": [],
                               "backup": task.get("backup") or "", "note": ""}
        task.setdefault("results", {})["published"] = pub
        if not files or not branch:
            return []
        message = f"[req-pipeline] {task['id']} 更新" + (KIND_TITLE[task["kind"]] if is_trace(task["kind"])
                                                          else "、".join(DOC_NAME[d] for d in docs_of(task["kind"])))
        try:
            before = gitops.rev(repo, branch)
            if task.get("work"):
                sha, problems = gitops.commit_onto(repo, branch, files, message, task["work"].get("base") or "")
                if problems:
                    return [f"文档已生成，没有提交到开发分支 {branch}：{problems[0]}。生成的文档在临时工作目录 "
                            f"{task['work']['worktree']}：可以对照后手动合并，处理后再点「验收通过」；或点「按最新内容重新生成」"]
            else:
                sha = gitops.commit_files(repo, branch, files, message)
        except gitops.GitError as e:
            return [f"文档已生成，但提交到开发分支 {branch} 失败：{e}"]
        pub["commit"] = sha if sha != before else ""
        docs = dict(p.get("docs") or {})
        # 只生成追溯矩阵 changes no SRS: nothing to register, and the project's fingerprint (docs.commit) stays, so
        # development items in progress do not start over
        writes_docs = not is_trace(task["kind"])
        for doc in ("srs", "sad"):
            if writes_docs and doc in docs_of(task["kind"]) and not docs.get(doc):
                rel = projects.relative_in(root, (task["results"].get(doc) or {}).get("md") or "")
                if rel:
                    docs[doc] = rel
                    pub["registered"].append(rel)
        if pub["commit"] and writes_docs and {"srs", "sad"} & set(docs_of(task["kind"])):
            docs["commit"] = pub["commit"][:12]          # new SRS / SAD content: part of the project's fingerprint
        if docs != (p.get("docs") or {}):
            if (self.h.projects_dir / f"{projects.safe_name(name)}.yaml").is_file():
                projects.save_project(self.h, name, {**p, "docs": docs})
                p["docs"] = docs
            else:
                pub["registered"] = []
                pub["note"] = f"工程 {name} 写在 projects.yaml 里：文档已提交，但没有改它的登记，请手动更新 docs"
        # pushed first (2026-12-24), the worktree removed after it: a push takes up to minutes, and a workbench closed
        # meanwhile leaves a task that can still be accepted again (2026-12-30)
        pub["push_note"] = projects.push_task_branch(task, p) if push else projects.keep_local(task, p)
        if task.get("work"):
            self._keep_outputs(task, p)
        return []

    def repush(self, did: str) -> str:
        """Push a finished task's commit: the push failed then (重新推送), or the person chose not to (推送到远程)."""
        task = self.store.load(did)
        pub = (task.get("results") or {}).get("published") or {}
        if task["status"] != "done" or not (task.get("push_pending") or pub.get("push_declined")):
            raise ActionError(f"{did} 没有待推送的内容")
        if not projects.project_remote(self.project(task)):
            raise ActionError("工程没有远程仓库，或设置了不推送")
        task["push_pending"] = True                       # asked for now: pushed, or shown as 未推送
        pub.pop("push_declined", None)
        projects.push_task_branch(task, self.project(task))
        self.store.save(task)
        return f"仍未推送：{pub.get('push_error', '')}" if task.get("push_pending") else f"已推送到 {pub.get('pushed', '')}"

    def _keep_outputs(self, task: dict[str, Any], p: dict[str, Any]) -> None:
        """Committed: copy what this run wrote out of the worktree to runs/<编号>/output/ (the task page opens these
        copies), point the results there, and remove the worktree (user decision 2026-12-24)."""
        wt = Path(task["work"]["worktree"])
        dest = self.runs / task["id"] / "output"
        for f in self._outputs(task):
            rel = projects.relative_in(wt, f)
            if rel:
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest / rel)
        projects.relocate(task, wt, dest, ("results", "output_dirs", "targets"))
        task["root"] = Path(p["repo"]).as_posix()
        task["work"]["kept"] = dest.as_posix()
        projects.drop_task_workspace(task, p)

    def _export_trace(self, task: dict[str, Any]) -> list[str]:
        """追溯矩阵 (.xlsx) of every document, from the Markdown, with the skills' build_trace_matrix.py and the chosen
        template (056 / 044 / 042). Untraced items do not fail the task: they are listed with the result."""
        problems, results, inputs = [], task.setdefault("results", {}), task.get("inputs") or {}
        for doc in docs_of(task["kind"]):
            key = f"{doc}_trace_template"
            tpl = next(iter((inputs.get(key) or {}).get("paths") or []), "")
            if not tpl:
                problems.append(f"没有选{INPUTS[key]['label']}，不能生成追溯矩阵")
                continue
            xlsx = trace_path(task, doc)
            trace_only = is_trace(task["kind"])
            if doc == "swdd":
                res = results.setdefault("swdd", {})
                src = res.get("trace_source") if trace_only else ""
                args = ["--swdd-root", src or out_dir(task, "swdd")]
                sad = next(iter((inputs.get("sad_doc") or {}).get("paths") or []), "")
                if trace_only:                            # the SAD's components as the agent copied them
                    comps = Path(src or "") / "sad_components.md"
                    sad = comps.as_posix() if comps.is_file() else ""
                if sad.lower().endswith(".md"):
                    args += ["--sad", sad]
            else:
                res = results.get(doc) or {}
                src = res.get("trace_source") if trace_only else res.get("md", "")
                args = [src or ""] if doc == "srs" else ["--sad", src or ""]
                if doc == "sad":
                    srs = (results.get("srs") or {}).get("md") or next(iter((inputs.get("srs") or {}).get("paths") or []), "")
                    if srs.lower().endswith(".md"):
                        args += ["--srs", srs]
            code, out = self.scripts.run(DOC_SKILL[doc], "build_trace_matrix.py",
                                         args + ["--template", tpl, "--out", str(xlsx), "--json"])
            data = _json_in(out)
            if code != 0 or not xlsx.is_file():
                problems.append(f"{DOC_NAME[doc]}的追溯矩阵生成失败：{data.get('error') or out[-300:]}")
                continue
            res["trace"] = {"xlsx": xlsx.as_posix(), **trace_summary(doc, data)}
            if res.get("source_warnings"):               # IDs of the 追溯整理 that their document does not have
                res["trace"]["warnings"] = res["source_warnings"] + res["trace"]["warnings"]
        return problems

    def _settle_srs(self, task: dict[str, Any], step: str, job_path: Path, before: str = "") -> dict[str, Any] | None:
        """The SRS just written, checked and what is wrong given back to the agent (srs_check.settle, user request
        2026-12-28: figure and tables are compared by the workbench, not by the person who accepts). After a revision only
        what it brought in (`before`: the text it started from). Returns the task, None when it was stopped."""
        did, md = task["id"], Path(((task.get("results") or {}).get("srs") or {}).get("md") or "")
        if not md.is_file():
            return task
        images, hsi = out_names(task, "srs")["images_dir"], hsi_paths(task)
        if before and md.read_text(encoding="utf-8", errors="replace") == before:
            srs_check.draw(md, before, images, hsi)  # the trace list may have changed, with the names in 硬件环境图
            return task
        tpl, d, stopped, undrawn = doc_template(task, "srs"), self.runs / did, False, ""
        wrong: list[str] = []

        def source(res: dict[str, Any] | None) -> None:
            wrong[:] = (res or {}).get("source") or []

        def check() -> list[str] | None:
            nonlocal undrawn
            undrawn = srs_check.draw(md, before, images, hsi)
            if not before:
                gate = self._structure_gate(task, md)
                source(gate)
                return [*gate.get("errors", []), *gate["hints"]] if "errors" in gate else None
            old = d / "srs_before.md"
            old.write_text(before, encoding="utf-8")
            res = srs_check.result_in(*self.scripts.run("srs-generator", "check_srs_structure.py", [
                str(md), *(["--template", tpl] if tpl else []), "--baseline", str(old), *srs_check.hsi_args(hsi), "--json"]))
            source(res)
            return None if res is None else [*res["errors"], *(res.get("hints") or [])]

        def fix(found: list[str], k: int) -> dict[str, Any] | None:
            nonlocal task, stopped
            task, stopped, data = self._fix(task, step, "srs", job_path, k, srs_check.fix_prompt(
                md.as_posix(), srs_check.companions(md), found, template=tpl, context=fix_context(task, job_path),
                earlier=earlier_md(task, "srs")))
            return data
        done = srs_check.settle(check, fix)
        if stopped:
            return None
        res = task["results"]["srs"]                 # what is wrong inside the HSI: confirmed by a person, once
        rest = [c for c in res.get("conflicts") or [] if not str(c.get("item", "")).startswith(srs_check.HSI_ITEM)]
        if wrong and len(rest) == len(res.get("conflicts") or []):
            res["conflicts"] = [*rest, srs_check.hsi_conflict(wrong)]
        task["results"]["srs"]["autofix"] = {**done, **fix_failure(task), **({"figure": undrawn} if undrawn else {})}
        self.store.save(task)
        return task

    def _fix(self, task: dict[str, Any], step: str, doc: str, job_path: Path, k: int | str,
             prompt: str, schema: dict[str, Any] = srs_check.FIX_SCHEMA) -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
        """One round of giving the findings of a check back to the agent: (task, stopped, its answer or None)."""
        did = task["id"]
        n = sum(1 for r in task["runs"] if r.get("step") == step)
        started = now_iso()
        res = self._call(task, step, doc, job_path, self.runs / did / f"{step}.{n}.fix{k}", schema=schema,
                         prompt=prompt, fix=True)
        task = self.store.load(did)
        self._ran(task, res, {"step": step, "fix": k, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs,
                             **({} if res.ok else {"why": fail_text(res, "用「继续修改」让 agent 接着改")})})
        self.store.save(task)
        stopped = self._stopped(task, step, discard=True) or self._out_of_quota(task, step, res)
        return task, stopped, dict(res.data or {}) if res.ok and not stopped else None

    def _settle_sad(self, task: dict[str, Any], step: str, job_path: Path, before: str = "", srs: str = "") -> dict[str, Any] | None:
        """The structure of the SAD just written, compared with the template and what differs given back to the agent
        (user request 2026-12-29); after a revision only what it brought in. After an update to a new SRS (`srs`) also
        what the traceability to it lacks: all of it, a new requirement nobody took up is not an old problem.
        Returns the task, None when it was stopped."""
        did, md = task["id"], Path(((task.get("results") or {}).get("sad") or {}).get("md") or "")
        shape = sad_structure_applies(task) and not (before and (
            not doc_template(task, "sad") or md.read_text(encoding="utf-8", errors="replace") == before))
        if not md.is_file() or not (shape or srs):
            return task
        old = self.runs / did / "sad_before.md"
        if before:
            old.write_text(before, encoding="utf-8")
        stopped = False

        def fix(found: list[str], k: int) -> dict[str, Any] | None:
            nonlocal task, stopped
            task, stopped, data = self._fix(task, step, "sad", job_path, k, sad_fix_prompt(
                md.as_posix(), found, doc_template(task, "sad"), fix_context(task, job_path)))
            return data

        def check() -> list[str] | None:
            found = self._sad_gate(task, md, old if before else None).get("errors") if shape else []
            if srs:
                found = (found or []) + srs_update.trace_errors(*self.scripts.run(
                    "sad-generator", "trace_check.py", ["--srs", srs, "--sad", str(md), "--reverse", "--json"]))
            return found
        done = srs_check.settle(check, fix)
        if stopped:
            return None
        task["results"]["sad"]["autofix"] = {**done, **fix_failure(task)}
        self.store.save(task)
        return task

    def _facts(self, task: dict[str, Any], doc: str) -> str:
        """The versions of the compiler, the libraries and the input documents, read by a script before the agent starts:
        the file for the job, "" when there is nothing to read or it could not be (the agent then looks itself)."""
        if doc not in ADAPTED:
            return ""
        code = [p for p in code_roots(task) if Path(p).is_dir()]
        # the working copy of a task has no build output: the project folder has
        repo = (self.project(task) or {}).get("repo") or task.get("root") or ""
        build = [repo] if code and repo and Path(repo).is_dir() and (
            task.get("work") or any(Path(repo) in Path(c).parents for c in code)) else []
        papers = [p for k in input_keys(task["kind"]) if k in INPUTS and k != "code_root"
                  and not INPUTS[k].get("word_only") and not INPUTS[k].get("trace_only") and k not in TEMPLATE_KEY.values()
                  for p in ((task.get("inputs") or {}).get(k) or {}).get("paths") or [] if Path(p).exists()]
        if not (code or papers):
            return ""
        out = self.runs / task["id"] / "facts.json"
        new = out.with_suffix(".new")                # replaced only by a good one: a job written before a pause names it
        new.unlink(missing_ok=True)
        self._say("读取工程的编译器、库和各输入文档的版本")
        self.scripts.run("sad-generator", "source_facts.py", [
            *(x for flag, some in (("--code", code), ("--build", build), ("--doc", papers)) for p in some for x in (flag, str(p))),
            "--out", str(new)], timeout=180)
        if tbds.read_facts(new):
            new.replace(out)
        return out.as_posix() if tbds.read_facts(out) else ""

    def _settle_tbds(self, task: dict[str, Any], step: str, doc: str, job_path: Path, before: str = "") -> dict[str, Any] | None:
        """What must not be a TBD, or has nobody named to answer it, goes back to the agent (user request 2026-12-31);
        after a revision only what it brought in. What it proposed in place of a TBD is confirmed at acceptance like
        its other proposals. Returns the task, None when it was stopped."""
        did, md = task["id"], Path(((task.get("results") or {}).get(doc) or {}).get("md") or "")
        text = lambda: md.read_text(encoding="utf-8", errors="replace")      # noqa: E731
        if not md.is_file() or (before and text() == before):
            return task
        facts, stopped = tbds.read_facts(self.runs / did / "facts.json"), False

        def check() -> list[str]:
            return tbds.wrong(text(), task["results"][doc].get("new_gaps") or [], facts, before)

        def fix(found: list[str], k: int) -> dict[str, Any] | None:
            nonlocal task, stopped
            props = task["results"][doc].get("proposals") or []
            used = {int(n) for n in MARK_RE.findall(text())} | {_mark(p) for p in props}
            task, stopped, data = self._fix(task, step, doc, job_path, f"tbd{k}", tbds.fix_prompt(
                md.as_posix(), DOC_SKILL[doc], found, max(used, default=0) + 1, fix_context(task, job_path)),
                tbds.fix_schema(srs_check.FIX_SCHEMA, PROPOSALS))
            if data:
                res = task["results"][doc]
                res["new_gaps"] = tbds.take(res.get("new_gaps") or [], data.get("tbds") or [])
                # a number that is taken already: the entry is listed without one, still to be confirmed
                res["proposals"] = (res.get("proposals") or []) + [
                    {**p, "id": "" if _mark(p) in used else p.get("id", "")} for p in data.get("proposals") or []]
                self.store.save(task)
            return data
        done = srs_check.settle(check, fix)
        if stopped:
            return None
        if done["rounds"]:
            res = task["results"][doc]
            was = res.get("autofix") or {}
            res["autofix"] = {**was, "rounds": was.get("rounds", 0) + done["rounds"],
                              **{k: (was.get(k) or []) + done[k] for k in ("changes", "not_done", "left")}, **fix_failure(task)}
            self.store.save(task)
        return task

    def _sad_gate(self, task: dict[str, Any], md: Path, baseline: Path | None = None) -> dict[str, Any]:
        """The SAD against the chosen template, or the skill's default structure: chapters, their order and places, table
        headers (sad-generator's check_sad_structure.py). Shown to the person who accepts it; it does not fail the task."""
        tpl = doc_template(task, "sad")
        code, out = self.scripts.run("sad-generator", ADAPTED["sad"], [str(md)] + (["--template", tpl] if tpl else [])
                                     + (["--baseline", str(baseline)] if baseline else []) + ["--json"])
        gate = {"name": "SAD 结构（" + ("所选模板" if tpl else "默认结构") + "）", "full": True}
        res = srs_check.result_in(code, out)
        if res is None:                              # the script failed, not the document
            return {**gate, "ok": None, "output": out[-1500:]}
        return {**gate, "ok": not res["errors"], "errors": res["errors"],
                "output": difference_text(f"核对 {res.get('sections', 0)} 个章节，", res["errors"])}

    def _structure_gate(self, task: dict[str, Any], md: Path) -> dict[str, Any]:
        """结构检查 (2026-12-28): the SRS against the chosen template, or the skill's default structure -- chapters,
        table headers, requirement fields, safety IDs in 覆盖需求 -- with srs-generator's check_srs_structure.py. The
        agent runs it too; this is the result the person who accepts the document sees. It does not fail the task.
        `hints`: requirements (new ones only) that cannot be judged from outside the software, and what does not match
        between the input / output tables, the interface figure and the HSI; `source`: what
        the HSI contradicts itself in."""
        tpl, old = doc_template(task, "srs"), earlier_md(task, "srs")
        code, out = self.scripts.run("srs-generator", "check_srs_structure.py",
                                     [str(md)] + (["--template", tpl] if tpl else []) + (["--earlier", old] if old else [])
                                     + srs_check.hsi_args(hsi_paths(task)) + ["--json"])
        gate = {"name": "SRS 结构（" + ("所选模板" if tpl else "默认结构") + "）", "full": True, "hints": []}
        res = srs_check.result_in(code, out)
        if res is None:                              # the script failed, not the document
            return {**gate, "ok": None, "output": out[-1500:]}
        errors, n = res["errors"], res.get("requirements")
        text = difference_text(f"需求表 {n} 张，", errors, "" if n else "；没有读到需求表，需求字段没有核对")
        return {**gate, "ok": False if errors else True if n else None, "output": text, "errors": errors,
                "hints": res.get("hints") or [], "source": res.get("source") or []}

    def _unit_id_gate(self, task: dict[str, Any], md: Path) -> dict[str, Any] | None:
        """编号冻结 (2026-12-26): a module's SWDD that existed before this task is checked against the backup made
        when the task started, with swdd-generator's check_units.py -- surviving units keep their Unit ID, removed
        ones are retired for good (recorded in the document), new ones continue after the highest number ever
        used. Shown with the module for the person who accepts it, not failing the task: a renamed function keeps
        its ID by the rule, which the script only knows when told (--rename). None for a module that is new."""
        base = Path(task.get("backup") or "") / "swdd" / md.parent.name / md.name if task.get("backup") else None
        if not base or not base.is_file():
            return None
        try:
            units = _trace_script("swdd-generator").parse_units(base.read_text(encoding="utf-8", errors="replace"))
        except Exception:                            # noqa: BLE001 - a broken backup is reported, not fatal
            units = []
        names = [n for _, n in units]
        if not units or len(set(names)) != len(names) or len({u for u, _ in units}) != len(units):
            return {"name": "编号冻结", "ok": None,
                    "output": "上一版的单元总览表为空或有重复，没有核对 Unit ID；请人工核对"}
        code, out = self.scripts.run("swdd-generator", "check_units.py", [str(base), str(md), "--record"])
        if code == 0:
            return {"name": "编号冻结", "ok": True, "output": out[-300:]}
        return {"name": "编号冻结", "ok": False,
                "output": "Unit ID 和上一版对不上（已发布的编号要保持不变，删除的不复用，新增的接在最大号之后；"
                          "函数改名时沿用原编号）：" + out[-500:]}

    def _export_swdd(self, task: dict[str, Any], path_first: str | None, puml_problem: str) -> list[str]:
        """Per module: count the TBDs; for Word render the diagrams (extract_diagrams.py) and convert
        (md_to_docx.py), both from swdd-generator. Returns the problems."""
        problems, told = [], []
        mods = ((task.get("results") or {}).get("swdd") or {}).get("modules") or {}
        for name, _ in module_list(task):
            res = mods.get(name) or {}
            md = Path(res.get("md", ""))
            if not res or not md.is_file():
                problems.append(f"模块 {name} 的 SWDD 不见了：{md.as_posix() if res else '没有生成'}")
                continue
            res["tbds"] = tbds.listing(md.read_text(encoding="utf-8", errors="replace"), res.get("new_gaps") or [])
            res["tbd"] = res["tbds"]["count"]
            res["gates"] = [g for g in (self._unit_id_gate(task, md), self._graph_gate(res, md)) if g]
            if not task.get("word"):
                continue
            swdd_root = md.parent.parent
            code, out = self.scripts.run("swdd-generator", "extract_diagrams.py",
                                         ["--swdd-root", str(swdd_root), "--module", md.parent.name], path_first=path_first)
            warn = [x.strip() for x in out.splitlines() if "warning" in x.lower() or "skipped" in x.lower()]
            if puml_problem:
                warn.insert(0, puml_problem)
            if code != 0:                           # without pictures the diagrams stay as code: still worth a Word file
                warn.insert(0, f"出图失败：{out[-300:]}")
            docx = md.with_suffix(".docx")
            tpl = next(iter((task["inputs"].get("swdd_template") or {}).get("paths") or []), "")
            code, out = self.scripts.run("swdd-generator", "md_to_docx.py", ["--swdd-root", str(swdd_root),
                                                                             "--version", task.get("version") or "V0.1"]
                                         + (["--template", tpl] if tpl else []) + [md.parent.name])
            if code != 0 or not docx.is_file():
                problems.append(f"模块 {name} 生成 Word 失败：{out[-400:]}")
                continue
            res["docx"], res["render_warnings"] = docx.as_posix(), warn[:20]
            # where the template differs from the version the body follows: the same for every module, listed once
            res["docx_notes"] = [x for x in _notes_in(out) if x not in told]
            told += res["docx_notes"]
        return problems

    # ---------------------------------------------------------- endings
    def _fail(self, task: dict[str, Any], step: str, reason: str) -> None:
        task["failed_step"], task["fail_reason"] = step, reason
        self._say("任务停止：" + " ".join(reason.split())[:300])
        self.store.transition(task, "failed", "orchestrator", reason)

    def _stopped(self, task: dict[str, Any], step: str, discard: bool = False) -> bool:
        ctl = control.pending(self.runs, task["id"])
        if not ctl:
            return False
        control.clear(self.runs, task["id"])
        note = (ctl.get("note") or "") + ("；丢弃本步结果" if discard else "")
        placing.take_back(task)
        projects.drop_task_workspace(task, self.project(task))
        self.store.transition(task, "cancelled", "human", f"取消（在{STATUS_LABEL.get(step, step)}）{note}".rstrip("；"))
        return True

    # ---------------------------------------------------------- what a person does
    def confirm(self, did: str, decisions: dict[str, Any]) -> None:
        task = self.store.load(did)
        if task["status"] != "draft":
            raise ActionError(f"{did} 不在待确认状态")
        task["decisions"] = decisions
        problems = problems_before_start(task)
        if problems:
            raise ActionError("；".join(problems))
        task["results"] = {}                          # a new run (a done SWDD module would otherwise be skipped)
        task["feedback"] = []                         # earlier feedback was about the documents of the earlier run
        task["conflict_review"] = {}                  # and so were the confirmed conflicts
        task["seeded"] = {}                           # a Word file converted by the earlier run
        task.pop("accept_error", None)
        task_inputs.note(task, input_rows(task), self.project(task))
        self._go(task, first_step(task["kind"]), "提交并入队")

    def retry(self, did: str) -> None:
        task = self.store.load(did)
        if task["status"] != "failed":
            raise ActionError(f"{did} 不是生成失败状态")
        step = task.get("failed_step") or first_step(task["kind"])
        problems = problems_before_resume(task, step)
        if problems:
            raise ActionError("；".join(problems))
        self._go(task, step, f"重试：从「{STATUS_LABEL.get(step, step)}」开始")

    def cancel(self, did: str, note: str = "") -> str:
        task = self.store.load(did)
        if task["status"] in TERMINAL:
            raise ActionError(f"{did} 已经结束")
        if task["status"] in AUTO:
            control.request(self.runs, did, "cancel", note)
            control.kill_running(self.runs, did)
            return "正在停止当前步骤，停下后任务取消"
        kept = placing.take_back(task)
        projects.drop_task_workspace(task, self.project(task))
        left = f"；项目文件夹里你手动改过的文件保留：{'、'.join(kept)}" if kept else ""
        self.store.transition(task, "cancelled", "human", ("取消；" + note).rstrip("；") + left)
        return "已取消" + left

    def update_draft(self, did: str, **changes: Any) -> dict[str, Any]:
        task = self.store.load(did)
        if task["status"] not in ("draft", "failed", "paused", "cancelled", "done", "review"):
            raise ActionError(f"{did} 正在排队或执行，不能修改配置")
        task_inputs.before_change(task, input_rows(task), self.project(task))
        task.update(changes)
        if task["status"] != "draft":
            self.store.transition(task, "draft", "human", "修改配置")
        else:
            self.store.save(task)
        return task
