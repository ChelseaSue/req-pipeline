#!/usr/bin/env python3
"""Where a 软件详细设计规格说明书 template differs from V1.4, the version the body of the SWDD follows (user request
2026-12-29). The body does not adapt: the template lends its cover, revision pages, contents and styles. So whoever uses
another version is told which of its chapters, sections and table columns the document does not follow.

Chapters and sections only the template has are written all the same, by the instructions it gives (user request
2026-12-30): a section at the end of its V1.4 chapter, a chapter behind the last one, so that the numbers of V1.4, by
which the other scripts and skills read the document, stay.

    python template_diff.py <template.doc|.docx> [<cache dir for a converted .doc>]        # one difference per line
    python template_diff.py <template> --added                 # what has to be written besides V1.4, as JSON
    python template_diff.py <template> --check <swdd.md>       # is it written? {"errors": [...]}; exit code 1 when not
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_shell import (FORMS, ShellError, _is_chapter, asks, beside, lacking, outline_level, remarks, to_docx,  # noqa: E402
                            unwritten)

# V1.4: chapter -> section -> heading rows of its tables
FORM = {
    "概述": {"目的": [], "范围": [], "读者对象": [], "参考资料": [("序号", "参考文档", "版本")],
           "术语和缩写": [("序号", "术语", "定义"), ("缩写", "全称", "备注")]},
    "组件设计": {"组件功能简述": [], "组件源码文件": [("编号", "文件名称", "描述")],
             "静态框图": [("组件ID", "单元ID", "单元名称", "外部函数/内部函数", "软件单元描述", "ASIL等级")],
             "单元接口": [("序号", "接口", "数据类型", "初始值", "精度", "单位", "最小值", "最大值", "分辨率", "描述", "内外部")],
             "动态行为": [], "变量定义": [("数据定义", "数据类型", "初始值", "范围值", "数据项描述")],
             "配置项设计": [("No", "名称", "描述", "类型", "范围", "定义", "配置方式", "ASIL")], "单元设计": []},
    "附录": {"设计方法": [], "设计指南": [], "命名规则": [], "追溯性及一致性要求": [], "其他": []},
}


def zh(s: str) -> str:
    """The Chinese part of a bilingual title or heading cell, its Latin one when it has none."""
    s = re.sub(r"\s+", "", s)
    han = [m.start() for m in re.finditer(r"[\u4e00-\u9fff]", s)]
    if not han:
        return s.lower()
    m = re.search(r"[A-Za-z0-9_/]*[\u4e00-\u9fff].*[\u4e00-\u9fff](ID)?|[\u4e00-\u9fff]", s)
    return re.sub(r"^(Name|Description|Range|Definition|Appendix)(?=[\u4e00-\u9fff])", "", m.group(0)).lower()


def like(a: str, b: str) -> bool:
    """`a`, a title or heading cell of the template, is `b` of V1.4 (「XX组件设计」 is 组件设计)."""
    a, b = zh(a), b.lower()
    return a == b or a.endswith(b) or a.startswith(b) or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def outline(doc) -> list[dict]:
    """The template's chapters: {"title", "guide", "tables" (their first rows), "parts": sections of the same kind}, two
    levels deep; a deeper heading is part of what its section asks for."""
    out: list[dict] = []
    comments = remarks(doc)

    def here() -> dict:
        return (out[-1]["parts"] or [out[-1]])[-1]
    for el in doc.element.body:
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            lv, text = outline_level(p), re.sub(r"\s+", " ", p.text).strip()
            if p.style.name.lower().startswith("toc") or not (out or _is_chapter(p)):
                continue
            if text and lv == 0:
                out.append({"title": text, "guide": [], "tables": [], "parts": []})
            elif text and lv == 1:
                out[-1]["parts"].append({"title": text, "guide": [], "tables": []})
            elif text:
                here()["guide"].append(text if lv is None else f"小节「{text}」")
            here()["guide"] += beside(el, comments)
        elif el.tag == qn("w:tbl") and out:
            first = next(iter(docx.table.Table(el, doc).rows), None)
            row = list(dict.fromkeys(re.sub(r"\s+", " ", c.text).strip() for c in first.cells)) if first is not None else []
            here()["guide"] += beside(el, comments)
            here()["tables"].append({"rows": [[c for c in row if c]]})
    return out


def pair(found: list[dict], want: list[str]) -> tuple[dict[str, dict], list[dict], list[str]]:
    """({V1.4 title: the template's section}, sections only the template has, titles it does not have)."""
    got: dict[str, dict] = {}
    rest = list(found)
    for w in want:
        hit = next((f for f in rest if like(f["title"], w)), None)
        if hit:
            got[w] = hit
            rest.remove(hit)
    return got, rest, [w for w in want if w not in got]


def only_here(extra: list[dict], want: list[str]) -> list[dict]:
    """The sections V1.4 does not have; a second one of its own kind (「YY组件设计」) is an example, not a new section."""
    return [f for f in extra if not any(like(f["title"], w) for w in want)]


def renamed(extra: list[dict], lost: list[str]) -> dict[str, dict]:
    """{V1.4 title: the template's section}: one gone and one like it added."""
    got: dict[str, dict] = {}
    for f in extra:
        w = next((x for x in lost if x not in got and difflib.SequenceMatcher(None, zh(f["title"]), x).ratio() >= 0.5), None)
        if w:
            got[w] = f
    return got


def additions(chapters: list[dict]) -> list[dict]:
    """What the template has besides V1.4: {"chapter": the V1.4 chapter it belongs to ("" for a chapter of its own),
    "title", "asks", "guide", "tables", "parts"}, in the template's order."""
    known, more, _ = pair(chapters, list(FORM))
    out = []
    for name, chapter in known.items():
        got, extra, lost = pair(chapter["parts"], list(FORM[name]))
        moved = [id(f) for f in renamed(extra, lost).values()]
        out += [{"parts": [], **f, "chapter": name} for f in only_here(extra, list(FORM[name])) if id(f) not in moved]
    out += [{**c, "chapter": ""} for c in only_here(more, list(FORM))]
    return [{**a, "asks": asks(a)} for a in out]


def headings(md: str) -> list[dict]:
    """The sections of a SWDD: {"level", "number", "title", "lines"}."""
    out, fence = [], False
    for line in md.splitlines():
        fence ^= line.lstrip().startswith("```")
        m = None if fence else re.match(r"^(#{2,6})\s+(\d+(?:\.\d+)*)?[.、]?\s*(.+?)\s*$", line)
        if m:
            out.append({"level": len(m[1]), "number": m[2] or "", "title": m[3], "lines": []})
        elif out:
            out[-1]["lines"].append(line)
    return out


def is_it(title: str, want: str) -> bool:
    def near(a: str, b: str) -> bool:
        return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8
    return near(zh(title), zh(want)) or near(re.sub(r"\s+", "", title).lower(), re.sub(r"\s+", "", want).lower())


def written(add: dict, heads: list[dict], level: int) -> tuple[str, str]:
    """(where the SWDD has this section, "" when it does not; why it is not written yet, "" when it is)."""
    k = next((k for k, h in enumerate(heads) if h["level"] == level and is_it(h["title"], add["title"])), None)
    if k is None:
        return "", "没有写"
    end = next((n for n in range(k + 1, len(heads)) if heads[n]["level"] <= level), len(heads))
    inner = heads[k + 1:end]
    why = unwritten(add, heads[k]["lines"], [x for h in inner for x in (h["title"], *h["lines"])], bool(add["parts"]))
    for part in [] if why else add["parts"]:         # a chapter of its own: every section the template gives it
        there, lack = written({**part, "parts": []}, inner, level + 1)
        if lack:
            why = "里" + lacking(part, lack if there else "")
            break
    return heads[k]["number"] or heads[k]["title"], why


def unwritten_in(chapters: list[dict], md: str) -> list[str]:
    """The findings about what the template has besides V1.4 and the SWDD does not have, or not by its instructions."""
    out, heads = [], headings(md)
    for a in additions(chapters):
        there, why = written(a, heads, 3 if a["chapter"] else 2)
        if there and why:
            out.append(lacking(a, why))
        elif why:
            out.append(lacking(a, "") + "".join(f"；小节「{p['title']}」" + (f"：{asks(p)}" if asks(p) else "") for p in a["parts"])
                       + (f"。写在「{a['chapter']}」一章的最后" if a["chapter"] else "。写在文末，单独一章") + "，V1.4 的编号不变")
    return out


def differences(template: str | Path, workdir: str | Path | None = None, md: str | None = None) -> list[str]:
    """`md`: the SWDD as written: what the template has besides V1.4 is then named by where it stands."""
    tail = "，SWDD 正文仍按 V1.4 写"
    found = outline(docx.Document(str(to_docx(template, workdir))))
    chapters, more, _ = pair(found, list(FORM))
    out = []
    for a in additions(found):
        name = f"模板比 V1.4 多出章节「{a['title']}」" if not a["chapter"] else \
            f"模板的「{chapters[a['chapter']]['title']}」比 V1.4 多出小节「{a['title']}」"
        there, why = written(a, headings(md), 3 if a["chapter"] else 2) if md is not None else ("", "")
        out.append(name + ("，SWDD 要按它的编写说明补写" if md is None else
                           "，SWDD 里没有写" if not there else f"，SWDD 写在 {there}" + (f"，但{why}" if why else "")))
    for name, chapter in chapters.items():
        got, extra, lost = pair(chapter["parts"], list(FORM[name]))
        for w, f in renamed(extra, lost).items():
            got[w] = f
            lost.remove(w)
        out += [f"「{chapter['title']}」的小节「{w}」在模板里改为「{f['title']}」{tail}" for w, f in got.items()
                if zh(f["title"]) != w.lower() and not zh(f["title"]).endswith(w.lower()) and not zh(f["title"]).startswith(w.lower())]
        out += [f"模板的「{chapter['title']}」没有小节「{w}」{tail}" for w in lost]
        for w, part in got.items():
            for want in FORM[name][w]:
                rows = [r for t in part["tables"] for r in t["rows"] if len(r) > 2]
                if not rows:
                    out.append(f"「{part['title']}」在模板里没有 V1.4 的表（{' | '.join(want)}）{tail}")
                    continue
                row = max(rows, key=lambda r: sum(any(like(c, x) for c in r) for x in want))
                added = [c for c in row if not any(like(c, x) for x in want)]
                gone = [x for x in want if not any(like(c, x) for c in row)]
                if added or gone:
                    out.append(f"「{part['title']}」的表头与 V1.4 不同：" + "，".join(
                        ([f"多了 {'、'.join(added)}"] if added else []) + ([f"没有 {'、'.join(gone)}"] if gone else [])) + tail)
    return out


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("template")
    ap.add_argument("workdir", nargs="?", help="放 .doc 转换结果的目录")
    ap.add_argument("--added", action="store_true", help="模板比 V1.4 多出的章节和小节（JSON）")
    ap.add_argument("--check", type=Path, metavar="SWDD.md", help="多出的章节写了没有（JSON）")
    args = ap.parse_args()
    if not (args.added or args.check):
        for line in differences(args.template, args.workdir) or [f"与 {FORMS['swdd']['form']} 一致"]:
            print(line)
        sys.exit(0)
    try:
        found = outline(docx.Document(str(to_docx(args.template, args.workdir))))
    except ShellError as e:
        print(f"不能对照：{e}", file=sys.stderr)
        sys.exit(3)
    if args.added:
        print(json.dumps({"added": [{"chapter": a["chapter"], "title": a["title"], "asks": a["asks"],
                                     "parts": [{"title": p["title"], "asks": asks(p)} for p in a["parts"]]}
                                    for a in additions(found)]}, ensure_ascii=False, indent=1))
        sys.exit(0)
    errors = unwritten_in(found, args.check.read_text(encoding="utf-8"))
    print(json.dumps({"errors": errors}, ensure_ascii=False, indent=1))
    sys.exit(1 if errors else 0)
