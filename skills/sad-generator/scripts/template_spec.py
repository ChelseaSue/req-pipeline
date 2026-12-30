#!/usr/bin/env python3
"""The structure an SRS is written, checked and laid out against ("模板规格").

With a user template it is read from that template: the chapter tree with the template's own titles, what each chapter
asks for, and its tables (header rows, columns, widths). Without one it is references/default-spec.json, the skill's
default structure. Generation, the Word file and check_srs_structure.py all use the same specification, so the
document follows the template that was given and never a structure remembered by the skill.

A draft that is not in the template's structure yet is adapted (`adapt`): chapters are matched by title, then by
meaning, and take the template's titles, order and levels; chapters only the template has are kept with a TBD;
requirements of chapters the template does not have move into its functional-requirements chapter. Only when that is
impossible (no heading levels, no functional-requirements chapter, a requirement table without an ID or description
field, two chapters claiming the same content) SpecError says where and why.

    python template_spec.py show [<template.docx|.doc>] [--json]      # the structure and what each chapter asks for
    python template_spec.py adapt <srs.md> --template <t> --out <new.md>
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SPEC = HERE.parent / "references" / "default-spec.json"
FIELD_COL_CM = 3.1                                  # requirement table: width of the field-name column

# meaning of a chapter title -> pattern (first match wins; the more specific ones come first)
CONCEPTS = [(k, re.compile(p, re.I)) for k, p in (
    ("f_context", r"^功能(间)?关联|feature context"),
    ("f_io", r"输入(和|与|、)?输出.*(描述|说明)|inputs? and outputs?"),
    ("nonfunctional", r"非功能(性)?需求|non[- ]?functional"),
    ("requirements", r"^(软件)?功能(性)?需求(规格|规范)$|^functional requirements?"),
    ("f_req", r"^(软件)?功能(性)?需求$|^(具体)?需求(描述|明细|条目)$|feature requirements?"),
    ("purpose", r"目标|目的|\bpurpose\b"),
    ("scope", r"范围|\bscope\b"),
    ("reader", r"阅读|读者|target reader|audience"),
    ("terms", r"术语|缩写|缩略|terms|abbreviation|glossary"),
    ("references", r"参考(文献|资料|文档|文件)|reference"),
    ("applicable", r"适用(文件|文档)|引用(文件|标准)|applicable doc"),
    ("intro", r"^(引言|前言|概述|简介)|introduction"),
    ("hw_variants", r"硬件变体|hardware variant"),
    ("sw_variants", r"软件变体|software variant"),
    ("variant_mgmt", r"变体管理|variants? management"),
    ("variants", r"产品(变体|辩题|变型)|product variant"),
    ("identification", r"产品(定义|标识|信息)|product (identification|definition)"),
    ("functions", r"功能(列表|清单)|function list"),
    ("context", r"产品背景|系统背景|product context|system context"),
    ("sw_overview", r"软件产品(概览|总览|概述)|software product overview"),
    ("overview", r"产品(总览|概述|概览)$|product overview"),
    ("hwsw", r"软[/、和]?硬件(环境|关系)|hardware\s*/\s*software"),
    ("bootloader", r"引导程序|boot-?loader"),
    ("communication", r"通[讯信](管理)?|communication"),
    ("interfaces", r"外部接口|信号映射|external interface|signal mapping"),
    ("feature_list", r"功能(识别|分解)|features? identification"),
    ("modes", r"功能模式|适用性|applicability"),
    ("feature_if", r"功能间接口|interface between features"),
    ("features", r"软件功能|software features?"),
    ("software", r"软件(总体|概述|总览)|software overall"),
    ("version", r"软件版本|software version"),
    ("realtime", r"实时(性)?(约束|要求)?|real[- ]?time"),
    ("resources", r"资源(约束|限制)|resources? constraint"),
    ("filename", r"文件命名|file name"),
    ("naming", r"(代码)?命名(规范|规则)|naming rule"),
    ("coding", r"编码规范|coding (rule|guide)"),
    ("quality", r"质量(约束|要求)|quality"),
    ("design", r"设计(规范|规则)|design rule"),
    ("dependability", r"可靠性|dependability|reliability"),
    ("safety", r"安全性|功能安全|safe?te?r?y"),
    ("nvm_table", r"数据?(内存|闪存)内容|data ?flash content"),
    ("nvm", r"非易失|non[- ]?volatile"),
    ("industry", r"行业(要求|标准)|industry"),
)]
# meaning of a requirement field / a table column
FIELDS = [(k, re.compile(p, re.I)) for k, p in (
    ("id", r"需求\s*(ID|编号|标识)|req(uirement)?\.?\s*(ID|No)"),
    ("maturity", r"成熟度|maturity|^状态"),
    ("verification", r"验证(标准|准则|方法)|verification|acceptance"),
    ("covered", r"覆盖需求|上级需求|来源需求|covered|upstream"),
    ("release", r"发布计划|release"),
    ("test", r"^测试|test by"),
    ("assignation", r"分配|assignation|allocat"),
    ("variant", r"变体|variant"),
    ("asil", r"asil|安全等级"),
    ("title", r"标题|需求名称|^title"),
    ("description", r"描述|需求内容|description|^内容"),
    ("feature", r"功能|feature"),
    ("type", r"类型|^type"),
)]
CANON = {"id": "需求ID", "title": "标题", "description": "描述", "type": "类型", "maturity": "需求成熟度", "variant": "变体",
         "assignation": "分配", "test": "测试", "asil": "ASIL", "feature": "功能", "verification": "验证标准",
         "covered": "覆盖需求", "release": "发布计划"}
EXAMPLE = re.compile(r"^(以下为|下图为|following is|the following is|e\.?g\.?|图\s*\d|表\s*\d|figure\s*\d|table\s*\d)", re.I)


PARTS = ("f_context", "f_io", "f_req")               # what every feature is divided into


class SpecError(Exception):
    """The template (or the draft) cannot be brought into one structure; the message says where and why."""


# ------------------------------------------------------------------ text helpers
def norm(s: str) -> str:
    s = re.sub(r"\*\*|`|<br\s*/?>", "", s or "")
    s = s.replace("（", "(").replace("）", ")").replace("：", ":")
    return re.sub(r"[\s:]+", "", s).lower()


def zh_en(title: str) -> tuple[str, str]:
    """('引言', 'Introduction') from a bilingual title; either part may be empty."""
    title = title.strip()
    m = re.search(r"[A-Za-z][A-Za-z&/ ,\-]*$", title)
    if m and re.search(r"[\u4e00-\u9fff]", title[:m.start()]):
        # 'SWC按键模块SWC Switch Module': the English part starts after the last Chinese character
        k = max(i for i, c in enumerate(title) if "\u4e00" <= c <= "\u9fff" or c in "）)")
        return title[:k + 1].strip(), title[k + 1:].strip()
    return (title, "") if re.search(r"[\u4e00-\u9fff]", title) else ("", title)


def concept(title: str) -> str:
    zh, en = zh_en(title)
    for part in ((en, zh) if re.match(r"functional requirements?$", en, re.I) else (zh, en)):
        for key, rx in CONCEPTS:
            if part and rx.search(part):
                return key
    return ""


def assign_keys(secs: list[dict]) -> list[dict]:
    """The meaning of every section. 「功能需求」 names both the chapter and a feature's last part: the chapter is the
    uppermost one, a feature's part sits below it."""
    for s in secs:
        s["key"] = concept(s["title"])
    if not any(s["key"] == "requirements" for s in secs):
        inner = {s["level"] for s in secs if s["key"] in ("f_context", "f_io")}    # beside these it is a feature's part
        parts = [s for s in secs if s["key"] == "f_req" and s["level"] not in inner]
        if parts:
            top = min(s["level"] for s in parts)
            uppermost = [s for s in parts if s["level"] == top]
            if len(uppermost) == 1:
                uppermost[0]["key"] = "requirements"
    seen = None
    for s in secs:                                   # inside the chapter 「功能需求」 is always a feature's part
        if s["key"] == "requirements":
            if seen is not None and s["level"] > seen:
                s["key"] = "f_req"
            else:
                seen = s["level"]
        elif seen is not None and s["level"] <= seen:
            seen = None
    return secs


def field_concept(label: str) -> str:
    return next((k for k, rx in FIELDS if rx.search(label.strip())), "")


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


# ------------------------------------------------------------------ reading a template
def _cells(row) -> list[str]:
    """Texts of a row's distinct cells (a merged cell once)."""
    out, seen = [], []
    for c in row.cells:
        if not any(c._tc is x for x in seen):
            seen.append(c._tc)
            out.append(re.sub(r"\s+", " ", c.text).strip())
    return out


def _table_spec(t) -> dict:
    from docx.oxml.ns import qn
    from template_shell import sample_rows
    rows = [_cells(r) for r in t.rows]
    grid = [int(c.get(qn("w:w")) or 0) for c in t._tbl.tblGrid]
    flat = [c for r in rows for c in r if c]
    labels = [c for c in flat if field_concept(c)]
    kinds = {field_concept(c) for c in labels}
    if "id" in kinds and field_concept(rows[0][0]) == "id" and len(kinds) >= 4 and len(rows) > 3:
        fields = []
        for r in rows:
            fields += [r[k] for k in range(0, len(r), 2) if r[k]]
        return {"kind": "requirement", "fields": fields, "widths": grid, "rows": rows}
    return {"kind": "table", "rows": rows[:3], "samples": sample_rows(rows)[:12], "columns": max(len(r) for r in rows), "widths": grid,
            "labels": [r[0] for r in rows if len(r) == 2 and r[0]] if len(grid) == 2 else []}


def from_docx(path: str | Path, workdir: str | Path | None = None) -> dict:
    """The specification of a template. Raises SpecError when an SRS cannot be written on it."""
    import docx
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph
    from template_shell import ShellError, outline_level, to_docx, _is_chapter
    try:
        doc = docx.Document(str(to_docx(path, workdir)))
    except ShellError as e:
        raise SpecError(str(e))
    except Exception as e:                       # broken or password-protected
        raise SpecError(f"打不开模板 {Path(path).name}：{e}")
    return from_document(doc, Path(path).name)


def from_document(doc, name: str = "") -> dict:
    spec = {"source": name, "sections": assign_keys(read_sections(doc))}
    why = problems(spec)
    if why:
        raise SpecError("；".join(why))
    mark_new(spec["sections"], load()["sections"],
             lambda a, b: similar(a, b) >= 0.75 or bool(zh_en(a)[0]) and norm(zh_en(a)[0]) == norm(zh_en(b)[0]))
    a, b = feature_range(spec)                       # there the features are the project's own, only their parts are given
    parts = [id(s) for s in feature_parts(spec) if s["key"] not in PARTS]
    for s in spec["sections"][a + 1:b]:
        s["new"] = id(s) in parts
    return spec


def read_sections(doc) -> list[dict]:
    """The chapter tree of a template with what each chapter asks for and its tables; the meaning (`key`) is left empty.
    Also used by sad-generator (sad_spec.py), whose copy of this file must stay identical."""
    import docx
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph
    from template_shell import _is_chapter, beside, outline_level, remarks
    sections: list[dict] = []
    started, comments = False, remarks(doc)
    for i, el in enumerate(doc.element.body):
        drawn = sum(1 for tag in ("w:drawing", "w:pict", "w:object") for _ in el.iter(qn(tag)))
        if drawn and sections:
            sections[-1]["pictures"] = sections[-1].get("pictures", 0) + drawn
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            lv = outline_level(p)
            text = re.sub(r"\s+", " ", p.text).strip()
            started = started or _is_chapter(p)
            if not started or p.style.name.lower().startswith("toc"):
                continue
            if not text:
                if sections:
                    sections[-1]["guide"] += beside(el, comments)
                continue
            if lv is not None and lv < 6:
                sections.append({"level": lv + 1, "title": text, "key": "", "guide": [], "tables": [],
                                 "captions": []})
            elif sections:
                m = re.match(r"^(表|图|Table|Figure)\s*[\d\-.]+\s*(.*)$", text)
                (sections[-1]["captions"] if m else sections[-1]["guide"]).append(text)
            if sections:
                sections[-1]["guide"] += beside(el, comments)
        elif el.tag == qn("w:tbl") and started and sections:
            t = docx.table.Table(el, doc)
            sections[-1]["guide"] += beside(el, comments)
            spec = _table_spec(t)
            spec["body_index"] = i
            prev = sections[-1]["tables"][-1] if sections[-1]["tables"] else None
            if prev and prev["kind"] == "table" and len(prev["rows"]) == 1 and prev["columns"] == spec.get("columns") \
                    and prev["body_index"] >= i - 2:
                prev["body_from"] = i                # a header drawn as a table of its own, then the rows
                prev["samples"] = [r for r in [spec["rows"][0], *spec["samples"]] if sum(bool(c) for c in r) > 1]
                continue
            sections[-1]["tables"].append(spec)
    return sections


def mark_new(sections: list[dict], default: list[dict], same) -> None:
    """`new` on the sections the default structure does not have (user request 2026-12-30: their instructions are followed, not
    skipped): no section of the default structure has the title (`same`) or, unless another one is it by its title, the
    meaning. What stands below a new section is new too."""
    titled = [any(same(s["title"], d["title"]) for d in default) for s in sections]
    left = {d["key"] for d in default if d["key"]} - {s["key"] for s, t in zip(sections, titled) if t}
    up = _parents(sections)
    for i, s in enumerate(sections):
        s["new"] = up[i] >= 0 and sections[up[i]]["new"]
        if not s["new"] and not titled[i]:
            s["new"] = s["key"] not in left
            left.discard(s["key"])


def feature_parts(spec: dict) -> list[dict]:
    """The sections the template puts below every feature, in its order."""
    a, b = feature_range(spec)
    secs, up = spec["sections"], _parents(spec["sections"])
    at = next((up[i] for i in range(a + 1, b) if secs[i]["key"] in PARTS), -1)
    return [secs[i] for i in range(a + 1, b) if up[i] == at] if at > a else []


def new_ones(spec: dict) -> str:
    """What `show` says at its end about the sections the default structure does not have."""
    new = [s["title"] for s in spec["sections"] if s.get("new")]
    some = "、".join(new[:12]) + (" 等" if len(new) > 12 else "")
    return (f"［默认结构没有］的章节 {len(new)} 个：{some}。它们怎么写只有模板说了：先看每章的要求，按要求从输入里找内容写，"
            "要表给表、要图给图；没有依据的写【TBD-待补充：具体缺什么】，不照抄要求，不留空。") if new else ""


def problems(spec: dict) -> list[str]:
    """Why no SRS can be laid out on this structure (empty: it can be adapted to)."""
    secs = spec["sections"]
    if not secs:
        return ["模板里没有识别到标题层级（没有带大纲级别的章节标题），不能判断章节结构。可选做法：在模板里给章节标题套用标题样式后再给一次"]
    ch = [s for s in secs if s["key"] == "requirements"]
    if not ch:
        return ["模板里没有找到放功能需求的章节（如「功能需求 / Functional Requirements」）。模板的一级章节："
                + "、".join(s["title"][:20] for s in secs if s["level"] == 1)
                + "。可选做法：指明功能需求写在哪一章"]
    if len([s for s in ch if s["level"] == min(c["level"] for c in ch)]) > 1:
        return ["模板里有多个章节都像功能需求章，无法判断写在哪一个：" + "、".join(s["title"] for s in ch)]
    for s in secs:
        for t in s["tables"]:
            if t["kind"] == "requirement":
                have = {field_concept(f) for f in t["fields"]}
                if "description" not in have:
                    return [f"「{s['title']}」的需求表里没有认出需求描述字段：{'、'.join(t['fields'])}"]
    return []


def load(template: str | Path | None = None, workdir: str | Path | None = None) -> dict:
    if template:
        return from_docx(template, workdir)
    return json.loads(DEFAULT_SPEC.read_text(encoding="utf-8"))


def feature_range(spec: dict) -> tuple[int, int]:
    """[start, end) of the functional-requirements chapter in spec['sections'] (start is the chapter itself)."""
    secs = spec["sections"]
    a = next(i for i, s in enumerate(secs) if s["key"] == "requirements")
    b = next((i for i in range(a + 1, len(secs)) if secs[i]["level"] <= secs[a]["level"]), len(secs))
    return a, b


def requirement_table(spec: dict) -> dict | None:
    a, b = feature_range(spec)
    secs = spec["sections"]
    return next((t for s in secs[a:b] + secs for t in s["tables"] if t["kind"] == "requirement"), None)


def feature_titles(spec: dict) -> dict[str, str]:
    """The template's titles of the three parts of a feature: {'f_context': '功能关联Feature Context', ...}."""
    a, b = feature_range(spec)
    out = {}
    for s in spec["sections"][a + 1:b]:
        if s["key"] in PARTS:
            out.setdefault(s["key"], s["title"])
    return out


# ------------------------------------------------------------------ the draft
def parse_md(body: str) -> tuple[list[str], list[dict]]:
    """(lines before the first numbered heading, sections [{level, number, title, lines}])."""
    head, secs, fence = [], [], False
    for ln in body.splitlines():
        if ln.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"^(#{1,6})\s+(\d+(?:\.\d+)*)?\s*(.*?)\s*$", ln)
        if m:
            secs.append({"level": len(m.group(1)), "number": m.group(2) or "", "title": m.group(3), "lines": []})
        else:
            (secs[-1]["lines"] if secs else head).append(ln)
    return head, assign_keys(secs)


def _parents(secs: list[dict]) -> list[int]:
    out, stack = [], []
    for i, s in enumerate(secs):
        while stack and secs[stack[-1]]["level"] >= s["level"]:
            stack.pop()
        out.append(stack[-1] if stack else -1)
        stack.append(i)
    return out


def _md_features(secs: list[dict]) -> tuple[int, int]:
    a = next((i for i, s in enumerate(secs) if s["key"] == "requirements"), -1)
    if a < 0:                                        # an unfinished draft: an empty range, the chapter is added
        return len(secs), len(secs)
    return a, next((i for i in range(a + 1, len(secs)) if secs[i]["level"] <= secs[a]["level"]), len(secs))


def match(spec: dict, secs: list[dict]) -> dict[int, int]:
    """{spec section index: draft section index} outside the functional-requirements chapter's inside."""
    fa, fb = feature_range(spec)
    ma, mb = _md_features(secs)
    tpl = spec["sections"]
    tp, mp = _parents(tpl), _parents(secs)
    got: dict[int, int] = {fa: ma} if ma < len(secs) else {}
    used = set(got.values())
    todo = [i for i in range(len(tpl)) if not fa < i < fb and i != fa]
    free = [j for j in range(len(secs)) if not ma < j < mb and j != ma]

    def same_parent(i, j):
        return (tp[i] < 0) == (mp[j] < 0) and (tp[i] < 0 or got.get(tp[i]) == mp[j])

    tests = (lambda i, j: norm(tpl[i]["title"]) == norm(secs[j]["title"]) and same_parent(i, j),
             lambda i, j: tpl[i]["level"] == secs[j]["level"] and same_parent(i, j)
             and similar(tpl[i]["title"], secs[j]["title"]) >= 0.75,
             lambda i, j: bool(tpl[i]["key"]) and tpl[i]["key"] == secs[j]["key"])
    for test in tests:
        for i in todo:
            if i in got:
                continue
            hits = [j for j in free if j not in used and test(i, j)]
            if test is tests[2] and len(hits) > 1:
                raise SpecError(f"模板章节「{tpl[i]['title']}」可以对应草稿里的多个章节，无法判断："
                                + "、".join(secs[j]["title"] for j in hits))
            if hits:
                got[i] = hits[0]
                used.add(hits[0])
    return got


REQ_HEAD = re.compile(r"^\|\s*(需求\s*ID|Req)", re.I)


def is_requirement(header: list[str], rows: list[list[str]]) -> bool:
    """One requirement (field | value), not a list of them (「需求ID | 标题」 with a requirement per row)."""
    return len(header) == 2 and not (field_concept(header[0]) == "id" and field_concept(header[1])) and any(
        REQ_HEAD.match(f"| {r[0]}") for r in [header] + rows[:2])


def has_requirements(lines: list[str]) -> bool:
    return any(REQ_HEAD.match(x) for x in lines)


def adapt(body: str, spec: dict) -> tuple[str, list[str]]:
    """(the draft in the specification's structure, notes on what was changed). A draft that already follows the
    structure comes back unchanged."""
    head, secs = parse_md(body)
    got = match(spec, secs)
    tpl = spec["sections"]
    fa, fb = feature_range(spec)
    ma, mb = _md_features(secs)
    notes, out = [], []
    counters: list[int] = []

    def emit(level: int, title: str, lines: list[str]):
        del counters[level:]
        while len(counters) < level:
            counters.append(0)
        counters[level - 1] += 1
        out.append({"level": level, "number": ".".join(map(str, counters[:level])), "title": title, "lines": lines})

    placed = set(got.values()) | set(range(ma, mb))
    orphans = [j for j in range(len(secs)) if j not in placed]
    names = feature_titles(spec)
    for i, s in enumerate(tpl):
        if fa < i < fb:
            continue
        j = got.get(i)
        lines = list(secs[j]["lines"]) if j is not None else []
        title = s["title"]
        if j is not None and norm(title) != norm(secs[j]["title"]):
            if similar(title, secs[j]["title"]) >= 0.75 and s["level"] == secs[j]["level"]:
                title = secs[j]["title"]             # a corrected slip of the template's title
            else:
                notes.append(f"章节「{secs[j]['title']}」按模板改为「{title}」")
        if j is None:
            sub = i + 1 < len(tpl) and tpl[i + 1]["level"] > s["level"]
            if not sub:
                ask = next((g for g in s["guide"] if re.search(r"[\u4e00-\u9fff]", g) and not EXAMPLE.match(g)), s["title"])
                lines = ["", "NA" if [norm(g) for g in s["guide"]] == ["na"] else f"【TBD-待补充：{ask}】", ""]
                notes.append(f"模板章节「{title}」草稿里没有内容，已按模板补上待填内容")
        emit(s["level"], title, lines)
        if i == fa:
            if ma >= len(secs) and not any(has_requirements(secs[j2]["lines"]) for j2 in orphans):
                out[-1]["lines"] = ["", "【TBD-待补充：功能需求】", ""]
                notes.append(f"模板章节「{title}」草稿里没有内容，已按模板补上待填内容")
            for k in range(ma + 1, mb):
                key = secs[k]["key"]
                t = names.get(key, secs[k]["title"]) if key in names else secs[k]["title"]
                emit(secs[k]["level"] - secs[ma]["level"] + s["level"], t, secs[k]["lines"])
            for j2 in orphans:                       # requirements never get lost with a chapter the template lacks
                if has_requirements(secs[j2]["lines"]):
                    emit(s["level"] + 1, secs[j2]["title"], [])
                    emit(s["level"] + 2, names.get("f_req", "功能需求"), secs[j2]["lines"])
                    notes.append(f"模板没有章节「{secs[j2]['title']}」，其中的需求移到「{s['title']}」下")
    for j in orphans:
        if not has_requirements(secs[j]["lines"]):
            notes.append(f"模板没有章节「{secs[j]['title']}」，没有写入" + ("（含正文）" if any(x.strip() for x in secs[j]["lines"]) else ""))
    text = head + [x for s in out for x in ("#" * s["level"] + f" {s['number']} {s['title']}", *s["lines"])]
    return "\n".join(text), notes


# ------------------------------------------------------------------ tables of the Word file
def _norm_row(cells: list[str]) -> list[str]:
    return [norm(c) for c in cells if norm(c)]


def find_table(spec: dict, title: str, header: list[str]) -> tuple[dict, int] | None:
    """(the template table a Markdown table belongs to, its header-row index; -1 for a label | value table).
    The table of the same chapter is preferred; feature tables are looked for in every feature."""
    want = _norm_row(header)
    key = concept(title)
    cands = []
    for s in spec["sections"]:
        for t in s["tables"]:
            if t["kind"] != "table":
                continue
            near = 2 if norm(s["title"]) == norm(title) else 1 if key and s["key"] == key else 0
            for r, row in enumerate(t["rows"]):
                if _norm_row(row) == want:
                    cands.append((near + 2, t, r))
            if near and len(header) == 2 and norm(header[0]) in {norm(x) for x in t["labels"]}:
                cands.append((near + 1.5, t, -1))
            if near and len(header) == t["columns"] and len(header) > 2 and len(t["rows"]) > 1:
                hits = sum(1 for a, b in zip(header, t["rows"][0]) if similar(a, b) > 0.6
                           or (field_concept(a) and field_concept(a) == field_concept(b)))
                if hits * 2 >= len(header):
                    cands.append((near + hits / len(header) / 2, t, 0))
    if not cands:
        return None
    best = max(cands, key=lambda c: c[0])
    return best[1], best[2]


def column_map(header: list[str], target: list[str]) -> list[int | None]:
    """For every template column the Markdown column that fills it (by name, else by meaning)."""
    used, out = set(), []
    for t in target:
        hit = next((j for j, h in enumerate(header) if j not in used and norm(h) == norm(t)), None)
        if hit is None:
            hit = next((j for j, h in enumerate(header) if j not in used and
                        (similar(h, t) > 0.6 or (field_concept(h) and field_concept(h) == field_concept(t)))), None)
        if hit is not None:
            used.add(hit)
        out.append(hit)
    for k, hit in enumerate(out):                    # a column without a heading: by position
        if hit is None and k < len(header) and k not in used and not header[k].strip():
            out[k] = k
            used.add(k)
    return out


class TableWriter:
    """Writes the Markdown tables into the Word file: as copies of the template's tables when a template is given
    (`body`: the template's body elements by index), else as plain tables with the specification's widths."""

    def __init__(self, spec: dict, body: list | None = None):
        self.spec, self.body, self.notes = spec, body, []
        self.req = self.requirement_form()

    def requirement_form(self) -> dict | None:
        return requirement_table(self.spec)

    def find(self, title: str, header: list[str]) -> tuple[dict, int] | None:
        return find_table(self.spec, title, header)

    def columns(self, header: list[str], target: list[str]) -> list[int | None]:
        return column_map(header, target)

    def refuse(self, title: str, lost: list[str], blank: list[str]) -> bool:
        """Told before a table is written which of its columns the template lacks (`lost`) and which columns of the
        template it does not fill (`blank`); True leaves the table to the default writer."""
        if lost:
            self.notes.append(f"「{title}」的表：模板没有列 {'、'.join(lost)}，没有写入 Word")
        return False

    # -- helpers
    @staticmethod
    def _fill(cell, text: str, sample: bool = True) -> None:
        from docx.oxml.ns import qn
        parts = [re.sub(r"\*\*(.+?)\*\*|`(.+?)`", lambda m: m.group(1) or m.group(2),
                        re.sub(r"\\([*|_<>])", r"\1", x)).strip()
                 for x in re.split(r"<br\s*/?>", text or "")]
        first = cell.paragraphs[0]
        for p in cell.paragraphs[1:]:
            p._p.getparent().remove(p._p)
        ppr = first._p.pPr
        if (text or "").strip() and ppr is not None:  # a cell the template numbers itself: not in front of our number
            for el in ppr.findall(qn("w:numPr")):
                ppr.remove(el)
        look = next((copy.deepcopy(r._r.rPr) for r in first.runs if r._r.rPr is not None), None)
        if look is not None and sample:              # the template marks its sample text (blue, shaded): not ours
            for tag in ("w:color", "w:highlight", "w:shd"):
                for el in look.findall(qn(tag)):
                    look.remove(el)
        for el in list(first._p):
            if el.tag != qn("w:pPr"):
                first._p.remove(el)
        for k, part in enumerate(parts):
            p = first
            if k:
                new = copy.deepcopy(first._p)
                for el in list(new):
                    if el.tag != qn("w:pPr"):
                        new.remove(el)
                cell._tc.append(new)
                p = cell.paragraphs[-1]
            run = p.add_run(part)
            if look is not None:
                if run._r.rPr is not None:
                    run._r.remove(run._r.rPr)
                run._r.insert(0, copy.deepcopy(look))

    @staticmethod
    def _distinct(row):
        out = []
        for c in row.cells:
            if not any(c._tc is x._tc for x in out):
                out.append(c)
        return out

    @staticmethod
    def _clean_row(tr) -> None:
        """A prototype row: no vertical merges, no fixed height that would clip longer text."""
        from docx.oxml.ns import qn
        for el in list(tr.iter(qn("w:vMerge"))):
            el.getparent().remove(el)
        for el in list(tr.iter(qn("w:trHeight"))):
            if el.get(qn("w:hRule")) == "exact":
                el.set(qn("w:hRule"), "atLeast")

    @staticmethod
    def _set_widths(t, widths: list[int]) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        for g, w in zip(t._tbl.tblGrid, widths):
            g.set(qn("w:w"), str(w))
        pr = t._tbl.tblPr
        lay = pr.find(qn("w:tblLayout"))
        if lay is None:
            lay = OxmlElement("w:tblLayout")
            pr.append(lay)
        lay.set(qn("w:type"), "fixed")
        for tr in t._tbl.tr_lst:
            k = 0
            for tc in tr.tc_lst:
                span = tc.grid_span
                tcw = tc.get_or_add_tcPr().get_or_add_tcW()
                tcw.set(qn("w:type"), "dxa")
                tcw.set(qn("w:w"), str(sum(widths[k:k + span])))
                k += span

    def _place(self, doc, tbl):
        import docx
        doc.element.body.insert(len(doc.element.body) - 1, tbl)      # before the final sectPr
        return docx.table.Table(tbl, doc)

    # -- the three shapes
    def requirement(self, doc, values: dict[str, str]) -> None:
        """One requirement. `values` by field label; labels the template does not have are noted, not written."""
        import docx
        from docx.oxml.ns import qn
        got = {field_concept(k) or norm(k): v for k, v in values.items()}
        rows = self.req["rows"]
        if self.body is not None:
            t = self._place(doc, copy.deepcopy(self.body[self.req["body_index"]]))
        else:
            t = doc.add_table(rows=0, cols=4)
            t.style = doc.styles["Table Grid"]
            for r in rows:
                cells = t.add_row().cells
                if len(r) < 4:
                    cells[1].merge(cells[3])
                for k, c in zip((0, 2), r[::2]):
                    cells[k].text = c
        used = set()
        for tr in list(t.rows):
            cells = self._distinct(tr)
            for k in range(0, len(cells) - 1, 2):
                key = field_concept(cells[k].text) or norm(cells[k].text)
                used.add(key)
                self._fill(cells[k + 1], got.get(key, ""), sample=False)
            self._clean_row(tr._tr)
        extra = [k for k in values if (field_concept(k) or norm(k)) not in used]
        for k in extra:
            note = f"需求字段「{k}」模板没有，没有写入 Word"
            if note not in self.notes:
                self.notes.append(note)
        w = list(self.req["widths"]) if self.req.get("widths") else [2865, 2694, 2693, 1843]
        if len(w) == 4 and len(t._tbl.tblGrid) == 4:
            total, first = sum(w), int(FIELD_COL_CM / 2.54 * 1440)
            third = min(w[2], 2150)
            rest = total - first - third
            self._set_widths(t, [first, rest // 2 + rest % 2, third, rest // 2])
        doc.add_paragraph("")

    def __call__(self, doc, title: str, header: list[str], rows: list[list[str]]) -> bool:
        """Write the table; False leaves it to the default writer."""
        if self.req and is_requirement(header, rows):
            pairs = ([] if norm(header[0]) in ("字段", "field") else [header]) + rows
            self.requirement(doc, {r[0]: (r[1] if len(r) > 1 else "") for r in pairs})
            return True
        found = self.find(title, header)
        if not found:
            return False
        spec, at = found
        if self.body is None:
            return False
        target = spec["rows"][at] if at >= 0 else header
        cmap = self.columns(header, target) if at >= 0 else list(range(len(header)))
        if self.refuse(title, [h for j, h in enumerate(header) if h.strip() and j not in cmap],
                       [t for t, j in zip(target, cmap) if t.strip() and j is None]):
            return False
        tbl = copy.deepcopy(self.body[spec["body_index"]])
        t = self._place(doc, tbl)
        trs = list(t._tbl.tr_lst)
        if spec.get("body_from"):                    # the rows come from the table that follows the header table
            extra = copy.deepcopy(self.body[spec["body_from"]]).tr_lst[0]
            t._tbl.append(extra)
            trs.append(extra)
        data = ([header] + rows) if at < 0 else rows
        first = at + 1
        # the sample row to copy: the fullest one (a template may have merged remark rows under the heading)
        proto = copy.deepcopy(max(trs[first:], key=lambda tr: len(tr.tc_lst)) if first < len(trs) else trs[-1])
        for tr in trs[first:]:
            t._tbl.remove(tr)
        self._clean_row(proto)
        if at >= 0:                                  # sample rows are shaded; label columns (at < 0) stay as they are
            from docx.oxml.ns import qn
            for el in list(proto.iter(qn("w:tcPr"))):
                for shd in el.findall(qn("w:shd")):
                    if (shd.get(qn("w:fill")) or "").upper() != "FFFFFF":   # white hides a shaded table: keep it
                        el.remove(shd)
        for r in data:
            t._tbl.append(copy.deepcopy(proto))
            cells = self._distinct(t.rows[-1])
            for k in range(len(cmap), len(cells)):   # columns under a merged heading: by position
                cmap.append(k if k < len(header) and k not in cmap else None)
            for k, cell in enumerate(cells):
                j = cmap[k] if k < len(cmap) else None
                self._fill(cell, r[j] if j is not None and j < len(r) else "")
        doc.add_paragraph("")
        return True


def auto_numbered(doc) -> bool:
    """Whether the template numbers its headings itself (then the numbers of the Markdown are not typed in)."""
    from docx.oxml.ns import qn
    for s in doc.styles:
        try:
            if s.name == "Heading 1":
                ppr = s.element.find(qn("w:pPr"))
                return ppr is not None and ppr.find(qn("w:numPr")) is not None
        except Exception:
            pass
    return False


def adapter(template: str | Path | None, workdir: str | Path | None = None):
    """For docx_builder.build: f(body) -> (body in the template's structure, table writer, headings number
    themselves, notes). Without a template the draft keeps its chapters as written (check_srs_structure.py reports
    what differs from the default structure)."""
    def run(body: str):
        spec = load(template, workdir)
        if not template:
            return body, TableWriter(spec), False, []
        import docx
        from template_shell import to_docx
        doc = docx.Document(str(to_docx(template, workdir)))
        elements, auto = list(doc.element.body), auto_numbered(doc)
        new, notes = adapt(body, spec)
        return new, TableWriter(spec, elements), auto, notes
    return run


# ------------------------------------------------------------------ command line
def show(spec: dict) -> str:
    from template_shell import HOW_TO_READ, explain, shown_examples
    out = [f"模板规格：{spec.get('source') or '默认结构'}"] + ([HOW_TO_READ] if spec.get("source") else [])
    n: list[int] = []
    for s in spec["sections"]:
        lv = s["level"]
        del n[lv:]
        while len(n) < lv:
            n.append(0)
        n[lv - 1] += 1
        out.append(f"{'  ' * (lv - 1)}{'.'.join(map(str, n))} {s['title']}" + ("  ［默认结构没有］" if s.get("new") else ""))
        for kind, g in explain(s):
            out.append(f"{'  ' * lv}{kind}：{g}")
        for t in s["tables"]:
            if t["kind"] == "requirement":
                out.append(f"{'  ' * lv}需求表字段：{' | '.join(t['fields'])}")
            else:
                out.append(f"{'  ' * lv}表：" + " / ".join(" | ".join(r) for r in t["rows"][:3 if not t.get("samples") else 1]))
        out += ["  " * lv + x for x in shown_examples(s)]
        for c in s["captions"]:
            out.append(f"{'  ' * lv}题注：{c}")
    return "\n".join(out + [x for x in [new_ones(spec)] if x])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="章节树、每章编写要求和表格")
    s.add_argument("template", nargs="?")
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("adapt", help="把已有 SRS 草稿改排成模板的结构")
    a.add_argument("srs", type=Path)
    a.add_argument("--template")
    a.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        spec = load(args.template)
        if args.cmd == "show":
            print(json.dumps(spec, ensure_ascii=False, indent=1) if args.json else show(spec))
            return 0
        from docx_builder import split_history, split_title
        raw = args.srs.read_text(encoding="utf-8")
        title, rest = split_title(raw)
        _, body = split_history(rest)
        front = raw[:raw.index(body.lstrip("\n")[:60])] if body.strip() else ""
        new, notes = adapt(body, spec)
        args.out.write_text(front + new.lstrip("\n"), encoding="utf-8", newline="\n")
    except SpecError as e:
        print(f"不能适配：{e}", file=sys.stderr)
        return 3
    print(f"已生成：{args.out}")
    for x in notes:
        print(f"  - {x}")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
