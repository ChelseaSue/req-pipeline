#!/usr/bin/env python3
"""What a 软件详细设计规格说明书 template asks for, and whether the SWDD does it (user request 2026-12-30: the template decides
where it differs from the skill's own chapters; its examples show what to write about and in what form).

The Markdown keeps the skill's sections and numbers, by which the other scripts and skills read it; the Word file takes
the structure of the template (swdd_layout.py). So the writer has to know: what each section asks for (--show), which
sections the skill's own structure does not have (--added), and afterwards what is still missing (--check). Such sections
are written at the end of their chapter, a chapter of its own behind the last one; Word puts them where the template has them.

    python template_diff.py <template.doc|.docx> --show                  # instructions, examples and tables, section by section
    python template_diff.py <template> --added                 # the sections to write besides the skill's own, as JSON
    python template_diff.py <template> --check <swdd.md>       # {"errors": [...], "notes": [...]}; exit code 1 with errors
    python template_diff.py <template>                         # what is different from the skill's own structure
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
from swdd_layout import OWN, chapter_of, key_of, lay_out, missing_columns, sections  # noqa: E402
from template_shell import (HOW_TO_READ, ShellError, _is_chapter, asks, beside, copied, copied_note, explain, lacking,  # noqa: E402
                            outline_level, remarks, sample_rows, shown_examples, to_docx, unwritten)

NAMES = {"overview": "概述", "component": "组件设计", "appendix": "附录"}


def zh(s: str) -> str:
    """The Chinese part of a bilingual title or heading cell, its Latin one when it has none."""
    s = re.sub(r"\s+", "", s)
    han = [m.start() for m in re.finditer(r"[\u4e00-\u9fff]", s)]
    if not han:
        return s.lower()
    m = re.search(r"[A-Za-z0-9_/]*[\u4e00-\u9fff].*[\u4e00-\u9fff](ID)?|[\u4e00-\u9fff]", s)
    return re.sub(r"^(Name|Description|Range|Definition|Appendix)(?=[\u4e00-\u9fff])", "", m.group(0)).lower()


def outline(doc) -> list[dict]:
    """The template's chapters: {"title", "guide", "tables", "pictures", "parts": sections of the same kind}, two levels
    deep; a deeper heading is part of what its section asks for. A table: its heading row (`rows`), the filled-in rows
    below it (`samples`) and every row (`all`)."""
    out: list[dict] = []
    comments = remarks(doc)

    def here() -> dict:
        return (out[-1]["parts"] or [out[-1]])[-1]
    for el in doc.element.body:
        drawn = sum(1 for tag in ("w:drawing", "w:pict", "w:object") for _ in el.iter(qn(tag)))
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            lv, text = outline_level(p), re.sub(r"\s+", " ", p.text).strip()
            if p.style.name.lower().startswith("toc") or not (out or _is_chapter(p)):
                continue
            if text and lv == 0:
                out.append({"title": text, "guide": [], "tables": [], "pictures": 0, "parts": []})
            elif text and lv == 1:
                out[-1]["parts"].append({"title": text, "guide": [], "tables": [], "pictures": 0})
            elif text and not re.match(r"[-—=*]{4,}", text):
                here()["guide"].append(text if lv is None else f"小节「{text}」")
            here()["guide"] += beside(el, comments)
        elif el.tag == qn("w:tbl") and out:
            rows = [list(dict.fromkeys(re.sub(r"\s+", " ", c.text).strip() for c in r.cells)) for r in docx.table.Table(el, doc).rows]
            here()["guide"] += beside(el, comments)
            here()["tables"].append({"rows": [[c for c in rows[0] if c]] if rows else [[]], "all": rows, "samples": sample_rows(rows)[:12]})
        if out:
            here()["pictures"] += drawn
    return out


def additions(chapters: list[dict]) -> list[dict]:
    """What the template has besides the skill's own sections: {"chapter": the chapter it belongs to ("" for a chapter of
    its own), "title", "asks", "guide", "tables", "parts"}, in the template's order. A second example of a component or
    a function (「YY组件设计」) is not a new one."""
    out, seen = [], set()
    for c in chapters:
        kind = chapter_of(c["title"])
        if not kind:
            out.append({**c, "chapter": ""})
        elif kind not in seen:
            seen.add(kind)
            out += [{"parts": [], **p, "chapter": NAMES[kind]} for p in c["parts"] if key_of(p["title"]) not in OWN]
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
                       + (f"。写在「{a['chapter']}」一章的最后" if a["chapter"] else "。写在文末，单独一章") + "，已有章节的编号不变")
    return out


def flat(tree: list[dict]):
    for s in tree:
        yield s
        yield from flat(s["parts"])


def compared(chapters: list[dict], md: str) -> tuple[list[str], list[str]]:
    """(columns and rows of the template the tables of the SWDD lack, what it copied from the template's examples)"""
    errors, notes, own = [], [], list(flat(sections(md)[1]))
    for p in [p for c in chapters for p in (c, *c["parts"])]:
        key = key_of(p["title"])
        s = next((x for x in own if is_it(x["title"], p["title"])), None) or next(
            (x for x in own if key and key != "unit" and key_of(x["title"]) == key), None)
        if s is None:
            continue
        lines = [x for y in (s, *flat(s["parts"])) for x in y["lines"]]
        lost = missing_columns(p, lines)
        name = f"{s['number']} {s['title']}".strip()
        if lost:
            want = " | ".join(next(t["rows"][0] for t in p["tables"] if any(x in t["rows"][0] for x in lost)))
            errors.append(f"「{name}」的表缺少模板的列 {'、'.join(lost)}（模板「{p['title']}」：{want}）")
        found = copied(p, lines)
        if found:
            notes.append(copied_note(name, found))
    errors += [x for x in lay_out(md, "", chapters, is_it)[1] if x.startswith("函数的表")]
    return errors, notes


def differences(template: str | Path, workdir: str | Path | None = None, md: str | None = None) -> list[str]:
    """`md`: the SWDD as written: what the template has besides the skill's own sections is then named by where it stands."""
    chapters = outline(docx.Document(str(to_docx(template, workdir))))
    out = []
    for a in additions(chapters):
        name = f"模板有章节「{a['title']}」" if not a["chapter"] else f"模板的「{a['chapter']}」有小节「{a['title']}」"
        there, why = written(a, headings(md), 3 if a["chapter"] else 2) if md is not None else ("", "")
        out.append(name + ("，SWDD 要按它的编写说明补写" if md is None else
                           "，SWDD 里没有写" if not there else f"，SWDD 写在 {there}" + (f"，但{why}" if why else "")))
    return out + (compared(chapters, md)[0] if md is not None else [])


def show(chapters: list[dict]) -> str:
    out = [HOW_TO_READ]
    for i, c in enumerate(chapters, 1):
        for n, p in enumerate([c, *c["parts"]]):
            pad = "  " if n else ""
            added = not (chapter_of(p["title"]) if not n else key_of(p["title"]) in OWN)
            out.append(f"{pad}{i}{f'.{n}' if n else ''} {p['title']}" + ("  ［skill 的结构没有，要补写］" if added else ""))
            out += [f"{pad}  {kind}：{g}" for kind, g in explain(p)]
            out += [f"{pad}  表头：" + " | ".join(t["rows"][0]) for t in p["tables"] if len(t["rows"][0]) > 2]
            out += [f"{pad}  表的行：" + "、".join(r[0] for r in t["all"] if r) for t in p["tables"] if len(t["rows"][0]) == 2]
            out += [f"{pad}  {x}" for x in shown_examples(p)]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("template")
    ap.add_argument("workdir", nargs="?", help="转换 .doc 的缓存目录")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--show", action="store_true", help="逐章列出编写要求、示例和表")
    mode.add_argument("--added", action="store_true", help="skill 的结构没有、要补写的章节（JSON）")
    mode.add_argument("--check", type=Path, metavar="SWDD", help="核对 SWDD 是否按模板写了")
    a = ap.parse_args(argv)
    try:
        chapters = outline(docx.Document(str(to_docx(a.template, a.workdir))))
    except ShellError as e:
        print(f"不能对照：{e}", file=sys.stderr)
        return 3
    if a.show:
        print(show(chapters))
    elif a.added:
        brief = [{**{k: x[k] for k in ("chapter", "title", "asks")},
                  "parts": [{"title": p["title"], "asks": asks(p)} for p in x["parts"]]} for x in additions(chapters)]
        print(json.dumps({"added": brief}, ensure_ascii=False, indent=1))
    elif a.check:
        md = a.check.read_text(encoding="utf-8")
        errors, notes = compared(chapters, md)
        errors = unwritten_in(chapters, md) + errors
        print(json.dumps({"errors": errors, "notes": notes}, ensure_ascii=False, indent=1))
        return 1 if errors else 0
    else:
        print("\n".join(differences(a.template, a.workdir)) or "模板的章节 skill 的结构都有；编写要求和示例用 --show 看")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
