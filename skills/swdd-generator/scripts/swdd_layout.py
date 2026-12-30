#!/usr/bin/env python3
"""Lay a SWDD out in the structure of the template the user gives (user request 2026-12-30: where a template and the
skill's own chapters differ, the template decides). It replaces the rule of 2026-12-19 that the body keeps its structure.

The Markdown keeps its own numbers: the trace matrix, the call graph check and the unit verification read 2.4.2, 2.7,
2.8 and 3.3. The Word file takes chapters, order, titles and table columns from the template: md_to_docx.py --template
calls `lay_out`. Nothing of the SWDD is lost: what the template has no place for stays at the end of its chapter.
"""
from __future__ import annotations

import re

# What the sections mean: key -> (chapter, a title in the SWDD or in a template). More special ones first.
KEYS = [(k, c, re.compile(p, re.I)) for k, c, p in (
    ("purpose", "overview", r"^目的|目的$|purpose"), ("scope", "overview", r"范围|^scope"), ("reader", "overview", r"读者|阅读|reader"),
    ("reference", "overview", r"参考(资料|文档|文献)|reference"), ("terms", "overview", r"术语|缩写|terminolog|abbreviation"),
    ("function", "component", r"主要功能|main function"),
    ("intro", "component", r"功能简述|组件(简介|概述)|component (introduction|overview$)"),
    ("files", "component", r"源码文件|源文件|组件文件|component files?|source files?"),
    ("static", "component", r"静态|static"), ("dynamic", "component", r"动态|dynamic"),
    ("interface", "component", r"单元接口|接口设计|unit interface"),
    ("config", "component", r"配置项|configuration item"),
    ("data", "component", r"变量定义|数据(设计|定义|结构)|variable definition|data design"),
    ("external", "component", r"外部函数|external function"), ("internal", "component", r"内部函数|internal function"),
    ("unit", "component", r"单元(详细)?设计|函数(详细)?设计|unit (detailed )?design"),
    ("method", "appendix", r"设计方法|design method"), ("guide", "appendix", r"设计指南|design guid"),
    ("naming", "appendix", r"命名|naming"), ("trace", "appendix", r"追溯|traceab"),
    ("criteria", "appendix", r"验证准则|验证标准|verification criteria"), ("others", "appendix", r"^其[他它]|^others?$"))]
CHAPTERS = {"overview": re.compile(r"概述|引言|overview|introduction", re.I),
            "component": re.compile(r"组件(详细)?设计|component (detailed )?design", re.I),
            "appendix": re.compile(r"附录|appendix", re.I)}
# The sections every SWDD has by the skill's own rules (SWDD_Mandatory_Requirements.md); a template's others are added
OWN = {"purpose", "scope", "reader", "reference", "terms", "function", "intro", "files", "static", "dynamic", "data",
       "external", "internal", "unit", "method", "guide", "trace", "criteria"}
# Table columns that mean the same: the template's heading is written, the SWDD's cells stay
COLUMNS = [re.compile(p, re.I) for p in (
    r"^(序号|编号|no\.?)$|^(序号|编号)", r"组件\s*ID|component id", r"单元\s*ID|unit id", r"单元名|unit name", r"外部函数|external.*internal",
    r"ASIL", r"文件名|file\s?name", r"参考文档|^references?", r"版本|version", r"^术语|^terms?", r"^定义|^definition",
    r"^缩写|abbreviation", r"全称|full spelling", r"备注|notes?$", r"数据类型|^data\s?type|^类型|^type", r"初始值|init", r"范围|range",
    r"精度|accuracy|^dim", r"单位|^units?$", r"最小|^min", r"最大|^max", r"分辨率|resolution", r"内外部|^ex/inter",
    r"配置方式", r"数据定义|^名称|^name|^接口|^interfaces?", r"描述|description")]
# The rows of the table every function has: the template's label -> the SWDD's one
FIELDS = [(re.compile(t, re.I), re.compile(o, re.I)) for t, o in (
    (r"service name|函数名|单元名", r"^$"), (r"原型|prototype", r"^prototype|原型"), (r"参数|para", r"^param|参数"), (r"返回|return", r"^return|返回"),
    (r"功能|functional", r"^function description|功能描述"), (r"位置|location", r"^location|位置"),
    (r"注意|note|caveat", r"^constraint|约束|限制"))]
MARK = "\x00"                                        # a line that stands for a picture or code block (md_to_docx.py)


def key_of(title: str) -> str:
    title = re.sub(r"^\d+(\.\d+)*\s*", "", title).strip()
    return next((k for k, _, p in KEYS if p.search(title)), "")


def chapter_of(title: str) -> str:
    return next((c for c, p in CHAPTERS.items() if p.search(title)), "")


def column_key(cell: str) -> int:
    return next((n for n, p in enumerate(COLUMNS) if p.search(cell.strip().strip("*").strip())), -1)


def sections(md: str) -> tuple[list[str], list[dict]]:
    """(lines before the first chapter, the tree of headings from ## on: level, number, title, lines, parts)"""
    front, flat, fence = [], [], False
    for line in md.splitlines():
        fence ^= line.lstrip().startswith("```")
        m = None if fence else re.match(r"^(#{2,6})\s+(\d+(?:\.\d+)*)?[.、]?\s*(.+?)\s*$", line)
        if m:
            flat.append({"level": len(m[1]), "number": m[2] or "", "title": m[3].replace("**", ""), "lines": [], "parts": []})
        else:
            (flat[-1]["lines"] if flat else front).append(line)
    top, stack = [], []
    for s in flat:
        while stack and stack[-1]["level"] >= s["level"]:
            stack.pop()
        (stack[-1]["parts"] if stack else top).append(s)
        stack.append(s)
    return front, top


def row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def split(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def tables(lines: list[str]) -> list[tuple[int, int]]:
    """(first line, line behind the last) of the tables"""
    out, i = [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith("|"):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def heads_of(section: dict) -> list[list[str]]:
    """The heading rows of a template section's tables."""
    return [r for t in section["tables"] for r in t["rows"][:1] if len(r) > 2]


def lost_columns(head: list[str], want: list[str]) -> list[str]:
    have = [column_key(c) for c in head]
    return [w for w in want if column_key(w) >= 0 and column_key(w) not in have
            or column_key(w) < 0 and w.strip().lower() not in [h.strip().lower() for h in head]]


def missing_columns(section: dict, lines: list[str]) -> list[str]:
    """The template's columns no table of the SWDD section has, "" tables aside."""
    found, out = [split(lines[a]) for a, _ in tables(lines)], []
    for want in heads_of(section) if found else []:
        lost = min((lost_columns(h, want) for h in found), key=len)
        out += [x for x in lost if x not in out]
    return out


def fit_tables(lines: list[str], wants: list[list[str]]) -> list[str]:
    """Tables with all columns of one of the template's: its headings in its order, the SWDD's further columns behind."""
    out, last = [], 0
    for a, b in tables(lines):
        out += lines[last:a]
        last = b
        head = split(lines[a])
        want = next((w for w in wants if not lost_columns(head, w)), None)
        if want is None:
            out += lines[a:b]
            continue
        order, left = [], list(range(len(head)))
        for w in want:
            k = next((n for n in left if (column_key(head[n]) == column_key(w) if column_key(w) >= 0
                                          else head[n].strip().lower() == w.strip().lower())), None)
            if k is None:
                break
            left.remove(k)
            order.append(k)
        if len(order) < len(want):                   # two of its columns mean the same one
            out += lines[a:b]
            continue
        order += left
        out.append(row(want + [head[k] for k in left]))
        for line in lines[a + 1:b]:
            cells = split(line)
            cells += [""] * (len(head) - len(cells))
            out.append(row([cells[k] for k in order]))
    return out + lines[last:]


def function_table(name: str, lines: list[str], labels: list[str], lost: dict[str, list[str]]) -> list[str]:
    """The table of a function with the template's rows first, by its labels; the SWDD's other rows stay behind them. `lost`: {label: functions that say
    nothing about it}, added to."""
    spans = tables(lines)
    if not spans or not labels:
        return lines
    a, b = spans[0]
    rows = [split(x) for x in lines[a:b] if not re.fullmatch(r"[|\s:\-]+", x)]
    if not any(re.search("prototype|原型", r[0], re.I) for r in rows):
        return lines
    if re.search("attribute|属性|项目", rows[0][0], re.I):
        rows = rows[1:]
    rest = "\n".join(lines[b:])
    values = next((r[1] for r in rows if re.search("prototype|原型", r[0], re.I) and len(r) > 1), "")
    done, out = set(), []
    for label in labels:
        own = next((o for t, o in FIELDS if t.search(label)), None)
        k = next((n for n, r in enumerate(rows) if own and n not in done and own.search(r[0].strip("* "))), None)
        if k is not None:
            done.add(k)
            value = " \\| ".join(rows[k][1:])
        elif re.search(r"service name|函数名|单元名", label, re.I):
            value = name
        elif re.search(r"参数|para", label, re.I):
            value = "无" if re.search(r"\(\s*(void)?\s*\)", values) else "见下面的参数表" if "|" in rest else ""
        elif re.search(r"返回|return", label, re.I):
            got = re.match(r"\s*`?\s*(?:(?:static|inline|extern)\s+)*(.+?)\s*\b\w+\s*\(", values)
            value = got[1].strip() if got else ""
        else:
            value = ""
        if not value.strip():
            lost.setdefault(label.strip(" :："), []).append(name)
            value = f"【TBD-待补充：{label.strip(' :：')}】"
        out.append(row([label.strip(" :："), value]))
    out += [row([r[0], " \\| ".join(r[1:])]) for n, r in enumerate(rows) if n not in done]
    return lines[:a] + [out[0], "|---|---|", *out[1:]] + lines[b:]


def lay_out(md: str, module: str, chapters: list[dict], same) -> tuple[str, list[str]]:
    """(the SWDD in the template's structure, notes). `chapters`: template_diff.outline; `same(a, b)`: two titles are one."""
    front, own = sections(md)
    notes: list[str] = []
    number: dict[str, str] = {}                      # old section number -> new one, for the references in the text
    out = list(front)
    used: set[int] = set()

    def put(s: dict, level: int, num: str, title: str | None = None, lines: list[str] | None = None) -> None:
        used.add(id(s))
        if s["number"]:
            number.setdefault(s["number"], num)
        out.extend([f"{'#' * level} {num} {title or s['title']}", *(s["lines"] if lines is None else lines)])
        for n, p in enumerate(s["parts"], 1):
            put(p, min(level + 1, 6), f"{num}.{n}")

    def gap(section: dict) -> str:
        ask = next((g for g in section["guide"] if re.search(r"[\u4e00-\u9fff]", g)), section["title"])
        return f"【TBD-待补充：{ask[:60]}】"

    kinds = {id(c): chapter_of(c["title"]) or key_of(c["title"]) for c in own}
    components = [c for c in chapters if chapter_of(c["title"]) == "component"]
    chapters = [c for c in chapters if c not in components[1:]]          # 「YY组件设计」 is a second example
    for i, c in enumerate(chapters, 1):
        kind = chapter_of(c["title"])
        mine = next((s for s in own if id(s) not in used and (same(s["title"], c["title"]) or kind and kinds[id(s)] == kind)), None)
        title = f"{module}组件设计 {module} Component Design" if kind == "component" else c["title"]
        if mine is None:
            out += ["", f"## {i} {title}", "", gap(c)]
            notes.append(f"模板的章节「{c['title']}」SWDD 里没有，写了待补充")
            continue
        used.add(id(mine))
        if mine["number"]:
            number.setdefault(mine["number"], str(i))
        out += [f"## {i} {title}", *mine["lines"]]
        n, unit_done, silent = 0, False, {}

        def nth() -> str:
            nonlocal n
            n += 1
            return f"{i}.{n}"
        left = lambda: [p for p in mine["parts"] if id(p) not in used]   # noqa: E731
        wanted = {key_of(p["title"]) for p in c["parts"]}
        for p in c["parts"]:
            key = key_of(p["title"])
            if key == "unit":
                if unit_done:                        # further functions of the example
                    continue
                unit_done = True
                labels = next(([r[0] for r in t.get("all") or t["rows"]] for t in p["tables"]
                               if any(re.search("prototype|原型", r[0], re.I) for r in t.get("all") or [])), [])
                for group in [x for x in left() if key_of(x["title"]) in ("external", "internal")]:
                    used.add(id(group))
                    where = f"{i}.{n + 1}"
                    for f in group["parts"]:
                        name = f["title"].strip("` ")
                        put(f, 3, nth(), f"{name}()单元设计 {name}() Unit Design", function_table(name, f["lines"], labels, silent))
                    if group["number"]:
                        number.setdefault(group["number"], where)
                    if any(x.strip() for x in group["lines"]) and not group["parts"]:
                        out += group["lines"]
                notes += [f"函数的表缺少模板的行「{x}」：{'、'.join(fs[:5])}" + (f" 等 {len(fs)} 个函数" if len(fs) > 5 else "")
                          for x, fs in silent.items()]
                continue
            src = next((x for x in left() if same(x["title"], p["title"])), None) or \
                next((x for x in left() if key and key_of(x["title"]) == key), None)
            if src is None:
                out += [f"### {nth()} {p['title']}", "", gap(p), ""]
                notes.append(f"模板的小节「{p['title']}」SWDD 里没有，写了待补充")
                continue
            wants = heads_of(p)
            lost = missing_columns(p, [x for y in (src, *src["parts"]) for x in y["lines"]])
            if lost:
                notes.append(f"「{p['title']}」的表缺少模板的列 {'、'.join(lost)}")
            for part in src["parts"]:
                part["lines"] = fit_tables(part["lines"], wants)
            here = nth()
            put(src, 3, here, p["title"], fit_tables(src["lines"], wants))
            if key == "intro" and "function" not in wanted:
                more = next((x for x in left() if key_of(x["title"]) == "function"), None)
                if more:
                    put(more, 4, f"{here}.{len(src['parts']) + 1}")
        for p in left():                             # the template has no place for it: kept, the trace and the tests need it
            here = nth()
            notes.append(f"模板没有小节「{p['title']}」，保留在「{title}」的最后（{here}）")
            put(p, 3, here)
    for s in own:
        if id(s) not in used:
            notes.append(f"模板没有章节「{s['title']}」，保留在文末")
            put(s, 2, str(len(chapters) + 1 + sum(x.startswith("模板没有章节") for x in notes) - 1))

    def refer(m: re.Match) -> str:
        return m[1] + number.get(m[2], m[2])
    refs = re.compile(r"(§\s*|见\s*|第\s*|章节\s*|[Ss]ections?\s+|[Ss]ee\s+)(\d+(?:\.\d+)+)(?![\d.]*\d)")
    return "\n".join(x if x.startswith(("#", MARK)) else refs.sub(refer, x) for x in out) + "\n", notes
