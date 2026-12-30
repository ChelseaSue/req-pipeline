#!/usr/bin/env python3
"""The structure a SAD is written, checked and laid out against ("模板规格"), read from the template the user gave (user
request 2026-12-29); without one it is references/default-spec.json. Reading a template and writing its tables is shared
with srs-generator (template_spec.py); what is particular to an architecture document is here.

A draft that is not in the template's structure is adapted (`adapt`): chapters are matched by title, then by meaning, and
take the template's titles, order, levels and numbers; references to a section number follow. Chapters only the template
has get a TBD. Nothing of the draft is lost: the layer diagram, component table, component chapter, state machines and
sequences of a template without such a chapter go below the chapter they belong to (HOME), any other chapter stays at the
end, and every such change is named. SpecError only when the template has no heading levels, or no chapter an
architecture could be written in, or two that both claim the components.

    python sad_spec.py show [<template.docx|.doc>] [--json]            # the structure and what each chapter asks for
    python sad_spec.py adapt <sad.md> --template <t> --out <new.md>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import item_ids  # noqa: E402
import template_spec as ts  # noqa: E402
from template_spec import SpecError, norm  # noqa: E402

DEFAULT_SPEC = Path(__file__).resolve().parent.parent / "references" / "default-spec.json"
# meaning of a chapter title -> pattern (first match wins; the more specific ones come first)
CONCEPTS = [(k, re.compile(p, re.I)) for k, p in (
    ("trace", r"追溯|traceability"),
    ("appendix", r"^附录|^附[:：]|^appendix"),
    ("layers", r"分层|layered|layering"),
    ("comp_def", r"(组件|模块|构件)(的)?(定义|清单|列表|划分|分解|识别)|components? (definition|list|decomposition|identification)"),
    ("comm_mech", r"通信机制|communication mechanism"),
    ("ext_if", r"外部接口|external interface"),
    ("iface", r"(接口|模块间|组件间|内部接口)(设计|定义)|interfaces? (design|definition)"),
    ("devview", r"开发视图|用例视图|development view|use case view"),
    ("protect", r"资源保护|resources? protection"),
    ("shared", r"共享资源|shared resource"),
    ("rt_arch", r"实时架构|real[- ]?time architecture"),
    ("realtime", r"实时(性)?分析|real[- ]?time analysis"),
    ("process", r"(进程|任务)(识别|划分|定义)|process(es)? identification"),
    ("timebase", r"时基|timing base"),
    ("opmodes", r"运行模式|operating mode"),
    ("funcmodes", r"功能模式|functional mode"),
    ("seq_init", r"初始化时序|初始化序列|initiali[sz]ation sequence"),
    ("seq_sleep", r"休眠时序|sleep sequence"),
    ("seq_wake", r"唤醒时序|wake-?up sequence"),
    ("seq_list", r"^时序图$|^各?功能时序(图)?$|sequence diagrams?$"),
    ("sequences", r"时序|动态(行为|架构|视图|设计)|sequence|dynamic (behaviou?r|architecture|view|design)"),
    ("static", r"静态(架构|设计|视图|结构)|static (architecture|design|view)"),
    ("alternatives", r"备选|方案(论证|比较|对比)|alternative"),
    ("memory", r"内存(消耗|映射|分配)|存储(分配|资源)|memory (consumption|map)"),
    ("robust", r"鲁棒性|robustness"),
    ("limits", r"局限性|limitation"),
    ("workload", r"负载率?$|workload"),
    ("components", r"^(软件)?(组件|模块|构件|单元)(的)?(详细)?(描述|设计|说明|架构)?$|software components?$|components? (design|description)s?$"),
    ("arch", r"架构(设计|描述|概述)?$|总体设计|architectur(e|al)( design| description| overview)?$"),
    ("constraints", r"设计约束|design constraint"),
    ("deployment", r"部署|deployment"),
    ("context", r"上下文|context"),
    ("features", r"软件特性|software feature"),
    ("terms", r"术语|缩写|缩略|terms|abbreviation|glossary"),
    ("references", r"参考(文献|资料|文档|文件)|reference"),
    ("intro", r"^(引言|前言|概述|简介)|introduction"),
    ("overview", r"系统(描述|概述|简介)|system (description|overview)"),
)]
# chapters whose sections are named after the project's own subsystems, components and functions
OPEN = ("components", "comp_def", "sequences", "seq_list")
# where architecture content goes when the template has no chapter for it, first one there wins
HOME = {"layers": ("static", "arch", "components"), "comp_def": ("static", "components", "arch"),
        "components": ("comp_def", "static", "arch"), "comm_mech": ("iface", "static", "arch", "components"),
        "iface": ("static", "arch", "components"), "devview": ("static", "arch", "components"),
        "sequences": ("rt_arch", "arch", "components"), "static": ("arch", "components"),
        "rt_arch": ("realtime", "arch", "components"), "realtime": ("rt_arch", "arch", "components"),
        "memory": ("arch", "components"), "robust": ("arch", "components"), "limits": ("arch", "components"),
        "alternatives": ("arch",), "arch": ("static", "components")}
PLACEHOLDER = re.compile(r"[<＜].+[>＞]|#\s*\d|\bX{2,}|示例|例如|e\.g\.", re.I)
ITEM = re.compile(item_ids.pattern("SWAD") + "|" + item_ids.LEGACY_SWAD)
NOTE = re.compile(r"\s*(?:（[^（）]*）|【[^【】]*】)\s*$")
CJK = re.compile(r"[\u4e00-\u9fff]")


# ------------------------------------------------------------------ titles and column names
def bare(title: str) -> str:
    """The title without the item ID and the remarks (「（待评审）」「【已废弃】」) a SAD puts behind it."""
    t = re.sub(r"\s+", " ", ITEM.sub("", title)).strip()
    while NOTE.search(t) and NOTE.sub("", t).strip():
        t = NOTE.sub("", t).strip()
    return t.lstrip(".、 ")


def tail(title: str) -> str:
    """The item ID and remarks of a title: they stay when the title becomes the template's."""
    rest, notes = re.sub(r"\s+", " ", ITEM.sub("", title)).strip(), ""
    while NOTE.search(rest) and NOTE.sub("", rest).strip():
        notes, rest = NOTE.search(rest).group(0).strip() + notes, NOTE.sub("", rest).strip()
    return notes + "".join(" " + i for i in ITEM.findall(title))


def zh_en(s: str) -> tuple[str, str]:
    """(Chinese part, English part) of a bilingual title, normalised and without what stands in brackets; either may be
    empty."""
    s = re.sub(r"（[^（）]*）|\([^()]*\)", "", s).strip() or s
    hits = [m.end() for m in CJK.finditer(s)]
    if not hits:
        return "", norm(s)
    k = hits[-1]
    while k < len(s) and s[k] in "）)":
        k += 1
    return norm(s[:k]), norm(s[k:])


def same(a: str, b: str) -> bool:
    """The same title, also when one of the two leaves out a language."""
    (za, ea), (zb, eb) = zh_en(a), zh_en(b)
    return norm(a) == norm(b) or bool(za and za == zb) or bool(len(ea) > 3 and ea == eb and not (za and zb))


def close(a: str, b: str) -> bool:
    (za, ea), (zb, eb) = zh_en(a), zh_en(b)
    return ts.similar(za, zb) >= 0.8 if za and zb else bool(ea and eb) and ts.similar(ea, eb) >= 0.92


def shortened(a: str, b: str) -> bool:
    """「选择和依据」 for 「设计方案的选择和依据」."""
    za, zb = zh_en(a)[0], zh_en(b)[0]
    return min(len(za), len(zb)) >= 4 and (za in zb or zb in za)


def slip(a: str, b: str) -> bool:
    """One of the two is the other with a slip of the pen; 「编写目的 Purpose」 is another title than 「目的 Purpose」."""
    x, y = zh_en(a)[0], zh_en(b)[0]
    return ts.similar(a, b) >= 0.9 and len(x) == len(y) and sum(p != q for p, q in zip(x, y)) <= 1


def concept(title: str) -> str:
    t = bare(title)
    k = max((m.end() for m in CJK.finditer(t)), default=0)
    for part in (t[:k].strip(), t[k:].strip("）) ")):
        for key, rx in CONCEPTS:
            if part and rx.search(part):
                return key
    return ""


def columns(header: list[str], target: list[str]) -> list[int | None]:
    """For every template column the Markdown column that fills it."""
    out: list[int | None] = [None] * len(target)
    used: set[int] = set()

    def inside(a, b):
        x, y = zh_en(a)[0], zh_en(b)[0]
        return min(len(x), len(y)) >= 2 and (x in y or y in x)

    def describes(a, b):
        return all(re.fullmatch(r"(描述|说明|定义|释义|职责)(描述|说明)?", zh_en(x)[0]) for x in (a, b))

    def ends(a, b):                              # 「来源」 is 「约束来源」, 「约束」 is not
        x, y = zh_en(a)[0], zh_en(b)[0]
        return min(len(x), len(y)) >= 2 and (x.endswith(y) or y.endswith(x))

    def number(s):                               # 组件ID is not 组件名
        return bool(re.search(r"ID$|编号|标识|序号|^#$", s.strip(), re.I))
    tests = (same, describes, ends, inside,
             lambda a, b: bool(zh_en(a)[0] and zh_en(b)[0]) and ts.similar(zh_en(a)[0], zh_en(b)[0]) >= 0.6)
    for test in tests:
        for i, t in enumerate(target):
            if out[i] is None and t.strip():
                out[i] = next((j for j, h in enumerate(header) if j not in used and h.strip() and test(h, t)
                               and (test is same or number(h) == number(t))), None)
                used |= {out[i]} - {None}
    return out


# ------------------------------------------------------------------ the template
def _parents(secs: list[dict]) -> list[int]:
    return ts._parents(secs)


def _finish(sections: list[dict], name: str) -> dict:
    """Mark what a template's sections are: `sample` (a placeholder such as 「<组件名 #1>」 and all below it: it shows how the
    project's own sections look) and `open` (its sections are the project's own)."""
    up = _parents(sections)
    for i, s in enumerate(sections):
        s["key"] = concept(s["title"])
        s["sample"] = bool(PLACEHOLDER.search(s["title"])) or (up[i] >= 0 and sections[up[i]]["sample"])
    for i, s in enumerate(sections):
        kids = [k for k in range(len(sections)) if up[k] == i]
        s["open"] = s["key"] in OPEN or any(sections[k]["sample"] for k in kids)
        if not s["sample"] and not s["key"] and any(
                sections[k]["sample"] and re.search(r"组件|模块|component", sections[k]["title"], re.I) for k in kids):
            s["key"] = "components"
    # a heading cell in one language only is known by the template's own bilingual one (「Constraint Origin」 in 4.3,
    # 「约束来源 Constraint Origin」 in 4.2)
    full = {zh_en(c)[1]: c for s in sections for t, r in headed(s) for c in t["rows"][r] if all(zh_en(c))}
    for s in sections:
        for t, r in headed(s):
            t["rows"][r] = [c if zh_en(c)[0] else full.get(zh_en(c)[1], c) for c in t["rows"][r]]
    return {"source": name, "sections": sections}


def from_document(doc, name: str = "") -> dict:
    spec = _finish(ts.read_sections(doc), name)
    why = problems(spec)
    if why:
        raise SpecError("；".join(why))
    ts.mark_new(spec["sections"], load()["sections"], lambda a, b: same(a, b) or close(a, b) or shortened(a, b))
    for s in spec["sections"]:
        s["new"] = s["new"] and not s["sample"]
    return spec


def problems(spec: dict) -> list[str]:
    """Why no SAD can be laid out on this structure (empty: it can be adapted to)."""
    secs = [s for s in spec["sections"] if not s["sample"]]
    if not secs:
        return ["模板里没有识别到标题层级（没有带大纲级别的章节标题），不能判断章节结构。可选做法：在模板里给章节标题套用标题样式后再给一次"]
    if not any(s["key"] in ("components", "comp_def", "arch", "static") for s in secs):
        return ["模板里没有找到写架构设计或软件组件的章节。模板的一级章节：" + "、".join(s["title"][:20] for s in secs if s["level"] == 1)
                + "。可选做法：确认选的是软件架构设计的模板，或指明架构内容写在哪一章"]
    ch = [s for s in secs if s["key"] == "components"]
    top = [s["title"] for s in ch if s["level"] == min(c["level"] for c in ch)]
    if len(top) > 1:
        return ["模板里有多个章节都像写软件组件的章节，无法判断写在哪一个：" + "、".join(top)]
    return []


def load(template: str | Path | None = None, workdir: str | Path | None = None) -> dict:
    if not template:
        data = json.loads(DEFAULT_SPEC.read_text(encoding="utf-8"))
        return _finish([{"guide": [], "tables": [], "captions": [], **s} for s in data["sections"]], "")
    import docx
    from template_shell import ShellError, to_docx
    try:
        doc = docx.Document(str(to_docx(template, workdir)))
    except ShellError as e:
        raise SpecError(str(e))
    except Exception as e:                       # broken or password-protected
        raise SpecError(f"打不开模板 {Path(template).name}：{e}")
    return from_document(doc, Path(template).name)


def headed(section: dict) -> list[tuple[dict, int]]:
    """(table, index of its heading row) of a section's tables that have one: a remark table (「<clear then add …>」) or a
    single column has none."""
    out = []
    for t in section["tables"]:
        for r, row in enumerate(t["rows"][:2]):
            cells = [c for c in row if c.strip()]
            if len(cells) >= 2 and len(row) >= t.get("columns", len(row)) and not any(c.lstrip()[0] in "<＜{□" for c in cells):
                out.append((t, r))
                break
    return out


# ------------------------------------------------------------------ the draft
def parse(body: str) -> tuple[list[str], list[dict]]:
    """(lines before the first chapter, sections). Headings before the first numbered one belong to the front."""
    head, secs = ts.parse_md(body)
    first = next((k for k, s in enumerate(secs) if s["number"]), 0)
    for s in secs[:first]:
        head += ["#" * s["level"] + " " + s["title"], *s["lines"]]
    secs = secs[first:]
    for s in secs:
        s["title"] = s["title"].lstrip(".、 ")
        s["key"] = concept(s["title"])
    return head, secs


class Match:
    """Which section of the draft is which of the template's (`got`: template index -> draft index)."""

    def __init__(self, spec: dict, secs: list[dict]):
        self.tpl, self.secs = spec["sections"], secs
        self.tp, self.mp = _parents(self.tpl), _parents(secs)
        self.fixed = [i for i, s in enumerate(self.tpl) if not s["sample"]]
        self.got: dict[int, int] = {}
        self.back: dict[int, int] = {}
        self._below(-1, -1)
        for test in (self._title, self._meaning):
            for i in self.fixed:
                if i not in self.got:
                    j = test(i)
                    if j is not None:
                        self._claim(i, j)
                        self._below(i, j)

    def kids(self, i: int) -> list[int]:
        return [k for k in self.fixed if self.tp[k] == i]

    def parts(self, j: int) -> list[int]:
        return [k for k in range(len(self.secs)) if self.mp[k] == j]

    def _claim(self, i: int, j: int) -> None:
        self.got[i], self.back[j] = j, i

    def _below(self, i: int, j: int) -> None:
        kids, parts = self.kids(i), self.parts(j)
        # the last one: a renamed section in the same place (「选择标准」 for 「设计标准」)
        for test in (same, close, shortened, None):
            for n, k in enumerate(kids):
                if k not in self.got:
                    t = self.tpl[k]["title"]
                    hit = next((x for x in parts if x not in self.back and test(bare(self.secs[x]["title"]), t)), None) if test \
                        else next((x for x in parts[n:n + 1] if x not in self.back
                                   and ts.similar(zh_en(bare(self.secs[x]["title"]))[0], zh_en(t)[0]) >= 0.5), None)
                    if hit is not None:
                        self._claim(k, hit)
        for k in self.kids(i):
            if k in self.got:
                self._below(k, self.got[k])

    def _free(self) -> list[int]:
        """Draft sections that may still stand for one of the template's: not below a chapter of components or
        sequences, whose sections (外部接口, 设计约束 ...) are the component's own."""
        out = []
        for j in range(len(self.secs)):
            up = self.mp[j]
            while up >= 0 and self.secs[up]["key"] not in OPEN and not (
                    up in self.back and self.tpl[self.back[up]]["open"]):
                up = self.mp[up]
            if up < 0 and j not in self.back:
                out.append(j)
        return out

    def _title(self, i: int) -> int | None:
        t = self.tpl[i]["title"]
        if sum(same(self.tpl[k]["title"], t) for k in self.fixed) > 1:
            return None
        hits = [j for j in self._free() if same(bare(self.secs[j]["title"]), t)]
        return hits[0] if len(hits) == 1 else None

    def _meaning(self, i: int) -> int | None:
        key = self.tpl[i]["key"]
        hits = [j for j in self._free() if key and self.secs[j]["key"] == key]
        return min(hits, key=lambda j: (self.secs[j]["level"], j)) if hits else None

    def covered(self, i: int) -> bool:
        """The draft has this section of the template, or one below it."""
        return i in self.got or any(self.covered(k) for k in self.kids(i))

    def combined(self, i: int) -> bool:
        """The draft writes this section as a whole where the template divides it further."""
        j = self.got.get(i)
        return j is not None and bool(self.kids(i)) and not any(self.covered(k) for k in self.kids(i)) and self.text(j)

    def text(self, j: int) -> bool:
        """Any content in this section or below it that is not one of the template's sections by itself."""
        return any(x.strip() for x in self.secs[j]["lines"]) or any(self.text(k) for k in self.parts(j) if k not in self.back)


def adapt(body: str, spec: dict) -> tuple[str, list[str]]:
    """(the draft in the template's structure, notes on what was changed). A draft that already follows the structure
    comes back unchanged."""
    head, secs = parse(body)
    m, notes, out = Match(spec, secs), [], []
    tpl, any_number = m.tpl, any(s["number"] for s in secs)
    counters: list[int] = []
    renumbered: dict[str, str] = {}
    bilingual = 0

    def gap(j: int) -> bool:
        """The draft skips numbers before this section: those of retired components, which are not given again."""
        before = [k for k in m.parts(m.mp[j]) if k < j and secs[k]["number"]]
        n = int(secs[j]["number"].split(".")[-1]) if secs[j]["number"] else 0
        return m.mp[j] >= 0 and n > (int(secs[before[-1]]["number"].split(".")[-1]) if before else 0) + 1

    def emit(level: int, title: str, lines: list[str], old: str = "", number: str | None = None, frozen: bool = False) -> None:
        level = min(level, 6)
        if number is None:
            del counters[level:]
            while len(counters) < level:
                counters.append(0)
            counters[level - 1] += 1
            part = old.split(".")
            if frozen and len(part) == level and part[:-1] == [str(c) for c in counters[:level - 1]] and int(part[-1]) > counters[level - 1]:
                counters[level - 1] = int(part[-1])
            number = ".".join(map(str, counters[:level]))
            if old:
                renumbered[old] = number
        out.append((level, number, title, lines))

    def own(j: int, level: int, verbatim: bool = False) -> None:
        """A section of the draft the template does not name, with what is below it."""
        s = secs[j]
        kids = [k for k in m.parts(j) if k not in m.back]
        if not m.text(j) and len(kids) < len(m.parts(j)):
            return                                   # only held sections that are in their template's place now
        verbatim = verbatim or (any_number and not s["number"])
        emit(level, s["title"], s["lines"], s["number"], s["number"] if verbatim else None, gap(j))
        for k in kids:
            own(k, level + 1, verbatim)

    moved: dict[int, list[int]] = {}
    last: list[int] = []
    keys = {}
    for i in m.fixed:
        keys.setdefault(tpl[i]["key"], i)
    for j in m.parts(-1):
        if j in m.back:
            continue
        home = next((keys[k] for k in HOME.get(secs[j]["key"], ()) if k in keys), None)
        if home is not None and m.text(j):
            moved.setdefault(home, []).append(j)
            notes.append(f"模板没有章节「{bare(secs[j]['title'])}」，放在「{tpl[home]['title']}」下")
        else:
            last.append(j)

    def put(i: int) -> None:
        nonlocal bilingual
        s, j = tpl[i], m.got.get(i)
        title, lines, kids = s["title"], [], m.kids(i)
        if j is not None:
            d = secs[j]
            lines, mine = d["lines"], bare(d["title"])
            if norm(mine) != norm(title):
                if same(mine, title):
                    bilingual += 1
                elif slip(mine, title):
                    title = mine                     # a corrected slip of the template's title
                else:
                    notes.append(f"章节「{(d['number'] + ' ' + mine).strip()}」按模板改为「{title}」")
            title += tail(d["title"])
            if m.got.get(m.tp[i], -1) != m.mp[j] and m.tp[i] >= 0:
                notes.append(f"章节「{s['title']}」按模板移到「{tpl[m.tp[i]]['title']}」下")
        elif not kids and not moved.get(i):
            ask = next((g for g in s["guide"] if CJK.search(g) and not ts.EXAMPLE.match(g)), s["title"])
            lines = ["", "NA" if [norm(g) for g in s["guide"]] == ["na"] else f"【TBD-待补充：{ask[:80]}】", ""]
            notes.append(f"模板章节「{title}」文档里没有内容，已按模板补上待填内容")
        emit(s["level"], title, lines, secs[j]["number"] if j is not None else "")
        order: list[tuple[str, int]] = [] if m.combined(i) else [("t", k) for k in kids]
        if kids and m.combined(i):
            notes.append(f"「{s['title']}」模板分为 {len(kids)} 个小节，文档合在一起写，保留文档的写法")
        at = None
        for k in m.parts(j) if j is not None else []:
            if k in m.back:                          # a section of its own keeps its place behind its neighbour
                at = ("t", m.back[k]) if ("t", m.back[k]) in order else at
                continue
            order.insert(order.index(at) + 1 if at else len(order), ("d", k))
            at = ("d", k) if at else None
        for kind, k in order + [("d", k) for k in moved.get(i, [])]:
            put(k) if kind == "t" else own(k, s["level"] + 1)

    for i in m.kids(-1):
        put(i)
    for j in last:
        before = len(out)
        own(j, 1)
        if len(out) > before and secs[j]["key"] not in ("trace", "appendix"):
            notes.append(f"模板没有章节「{bare(secs[j]['title'])}」，也没有对应的位置，保留在文末")
    if bilingual:
        notes.append(f"{bilingual} 个章节标题按模板补全为模板的写法")
    lines = head + [x for lv, n, t, ls in out for x in (f"{'#' * lv} {n} {t}" if n else f"{'#' * lv} {t}", *ls)]
    return "\n".join(_references(lines, renumbered)), notes


REF = re.compile(r"(?P<pre>(?:第|§|见|参见|详见|章节)\s*)(?P<n>\d+(?:\.\d+)*)(?![\d.]*\d)(?P<post>\s*(?:章|节|小节)?)"
                 r"|(?<![\d.A-Za-z_\-])(?P<m>\d+(?:\.\d+)+)(?=\s*(?:节|小节|章节))")
OTHER_DOC = re.compile(r"(SRS|HSI|SWDD|手册|需求|规范|矩阵|》|datasheet|manual)\s*$", re.I)


def _references(lines: list[str], renumbered: dict[str, str]) -> list[str]:
    """References to a section of this document (「见 7.2.3」「第 8 章」, a 「章节」 column) follow its new number."""
    changed = {a: b for a, b in renumbered.items() if a != b}
    if not changed:
        return lines

    def ref(mt):
        n = mt.group("n") or mt.group("m")
        if n not in changed or OTHER_DOC.search(mt.string[:mt.start()]) \
                or ("." not in n and "章" not in (mt.group("post") or "")):
            return mt.group(0)
        return changed[n] if mt.group("m") else mt.group("pre") + changed[n] + mt.group("post")
    out, fence, col = [], False, None
    for k, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            fence = not fence
        if fence or re.match(r"#{1,6}\s", ln):
            out.append(ln)
            continue
        if ln.lstrip().startswith("|"):
            cells = ln.split("|")
            if col is None:
                col = next((c for c, x in enumerate(cells) if re.search(r"(SAD|架构|本文|对应)?\s*章节", x)), -1)
            elif 0 <= col < len(cells):
                cells[col] = re.sub(r"(?<![\d.])\d+(?:\.\d+)+", lambda x: changed.get(x.group(0), x.group(0)), cells[col])
                out.append("|".join(c if n == col else REF.sub(ref, c) for n, c in enumerate(cells)))
                continue
        else:
            col = None
        out.append(REF.sub(ref, ln))
    return out


# ------------------------------------------------------------------ tables of the Word file
def table_for(spec: dict, title: str, header: list[str]) -> tuple[dict, int] | None:
    """The template's table a table of the draft belongs to: one of the same section filling at least half of its
    columns, else one anywhere whose columns are all there."""
    key, best = concept(title), None
    for s in spec["sections"]:
        near = 2 if same(bare(title), s["title"]) else 1 if key and s["key"] == key else 0
        for t, r in headed(s):
            target = t["rows"][r]
            hits = sum(1 for x in columns(header, target) if x is not None) / len([c for c in target if c.strip()])
            if hits >= (0.5 if near else 1) and (near or len(target) > 2) and (best is None or (near, hits) > best[0]):
                best = ((near, hits), t, r)
    return best[1:] if best else None


class TableWriter(ts.TableWriter):
    """The template's own tables, filled. A table with columns the template does not have (组件ID, 依赖, 实现需求 ... which
    the traceability rests on) is written as it stands instead: no column is dropped."""

    def requirement_form(self):
        return None

    def find(self, title, header):
        return table_for(self.spec, title, header)

    def columns(self, header, target):
        return columns(header, target)

    def refuse(self, title, lost, blank):
        name = bare(title)
        note = (f"「{name}」的表比模板多了列 {'、'.join(lost)}" + (f"，没有模板的列 {'、'.join(blank)}" if blank else "") + "，按文档的列写入") \
            if lost else f"「{name}」的表没有模板的列 {'、'.join(blank)}，留空" if blank else ""
        if note and note not in self.notes:
            self.notes.append(note)
        return bool(lost)


def adapter(template: str | Path, workdir: str | Path | None = None):
    """For docx_builder.build: f(body) -> (body in the template's structure, table writer, False: the headings carry their
    own numbers, notes)."""
    def run(body: str):
        import docx
        from template_shell import to_docx
        spec = load(template, workdir)
        new, notes = adapt(body, spec)
        return new, TableWriter(spec, list(docx.Document(str(to_docx(template, workdir))).element.body)), False, notes
    return run


# ------------------------------------------------------------------ command line
def show(spec: dict) -> str:
    from template_shell import HOW_TO_READ, explain, shown_examples
    out, n = [f"模板规格：{spec['source'] or '默认结构'}"] + ([HOW_TO_READ] if spec["source"] else []), []
    for s in spec["sections"]:
        lv = s["level"]
        del n[lv:]
        n += [0] * (lv - len(n))
        n[lv - 1] += 1
        pad = "  " * lv
        out.append(f"{pad[2:]}{'.'.join(map(str, n))} {s['title']}" + ("  ［默认结构没有］" if s.get("new") else "")
                   + ("（示例标题：换成本项目的名称，按需要重复）" if PLACEHOLDER.search(s["title"]) else ""))
        guide = [(k, g) for k, g in explain(s) if CJK.search(g)] or explain(s)  # a bilingual template asks everything twice
        out += [f"{pad}{k}：{g}" for k, g in guide]
        for t, r in headed(s):
            out.append(f"{pad}表头：" + " | ".join(t["rows"][r]))
        out += [pad + x for x in shown_examples(s)] + [f"{pad}题注：{c}" for c in s["captions"]]
    return "\n".join(out + [x for x in [ts.new_ones(spec)] if x])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="章节树、每章编写要求和表头")
    s.add_argument("template", nargs="?")
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("adapt", help="把已有 SAD 改排成模板的结构")
    a.add_argument("sad", type=Path)
    a.add_argument("--template", required=True)
    a.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        spec = load(args.template)
        if args.cmd == "show":
            print(json.dumps(spec, ensure_ascii=False, indent=1) if args.json else show(spec))
            return 0
        from docx_builder import split_history, split_title
        raw = args.sad.read_text(encoding="utf-8")
        _, body = split_history(split_title(raw)[1])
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
