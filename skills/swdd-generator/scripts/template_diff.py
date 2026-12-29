#!/usr/bin/env python3
"""Where a 软件详细设计规格说明书 template differs from V1.4, the version the body of the SWDD follows (user request
2026-12-29). The body does not adapt: the template lends its cover, revision pages, contents and styles. So whoever uses
another version is told which of its chapters, sections and table columns the document does not follow.

    python template_diff.py <template.doc|.docx> [<cache dir for a converted .doc>]        # one difference per line
"""
from __future__ import annotations

import difflib
import re
import sys
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_shell import FORMS, _is_chapter, outline_level, to_docx  # noqa: E402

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
    """The template's chapters: {"title", "tables", "parts": sections of the same kind}, two levels deep."""
    out: list[dict] = []
    for el in doc.element.body:
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            lv, text = outline_level(p), re.sub(r"\s+", " ", p.text).strip()
            if not text or p.style.name.lower().startswith("toc") or not (out or _is_chapter(p)):
                continue
            if lv == 0:
                out.append({"title": text, "tables": [], "parts": []})
            elif lv == 1:
                out[-1]["parts"].append({"title": text, "tables": []})
        elif el.tag == qn("w:tbl") and out:
            first = next(iter(docx.table.Table(el, doc).rows), None)
            row = list(dict.fromkeys(re.sub(r"\s+", " ", c.text).strip() for c in first.cells)) if first is not None else []
            (out[-1]["parts"] or [out[-1]])[-1]["tables"].append([c for c in row if c])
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


def differences(template: str | Path, workdir: str | Path | None = None) -> list[str]:
    tail = "，SWDD 正文仍按 V1.4 写"
    chapters, more, _ = pair(outline(docx.Document(str(to_docx(template, workdir)))), list(FORM))
    out = [f"模板比 V1.4 多出章节「{c['title']}」，SWDD 没有这一章，需要时请补写" for c in more]
    for name, chapter in chapters.items():
        got, extra, lost = pair(chapter["parts"], list(FORM[name]))
        for f in list(extra):                        # one gone and one like it added: renamed
            w = next((x for x in lost if difflib.SequenceMatcher(None, zh(f["title"]), x).ratio() >= 0.5), None)
            if w:
                got[w] = f
                extra.remove(f)
                lost.remove(w)
        out += [f"「{chapter['title']}」的小节「{w}」在模板里改为「{f['title']}」{tail}" for w, f in got.items()
                if zh(f["title"]) != w.lower() and not zh(f["title"]).endswith(w.lower()) and not zh(f["title"]).startswith(w.lower())]
        out += [f"模板的「{chapter['title']}」比 V1.4 多出小节「{f['title']}」，SWDD 没有这一节，需要时请补写" for f in extra]
        out += [f"模板的「{chapter['title']}」没有小节「{w}」{tail}" for w in lost]
        for w, part in got.items():
            for want in FORM[name][w]:
                rows = [r for r in part["tables"] if len(r) > 2]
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
    if len(sys.argv) not in (2, 3):
        print(__doc__)
        sys.exit(2)
    for line in differences(*sys.argv[1:]) or [f"与 {FORMS['swdd']['form']} 一致"]:
        print(line)
