#!/usr/bin/env python3
"""Compare a SAD (Markdown) with the structure it has to follow: the user's template, or without one the skill's default
structure (sad_spec.py). Run after writing, before the Word file.

With a template every difference is named: chapters missing, added, renamed, moved or out of order, chapters written as a
whole where the template divides them, table columns of the template that are not there. Not differences: sections the
template leaves to the project (components, subsystems, sequences), subsections of a chapter the template does not divide,
further columns (组件ID, 依赖, 实现需求 carry the traceability), a traceability list or appendix at the end. Without a template
only what is missing from the default structure. A chapter the default structure does not have is also looked into: empty, its instructions
copied or the table they ask for missing (user request 2026-12-30); the finding carries the instructions.

    python check_sad_structure.py <sad.md> [--template <t>] [--baseline <earlier.md>] [--json]
Exit code: 0 no differences, 1 differences, 3 the template cannot be used.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from docx_builder import parse_table_block, split_history, split_title  # noqa: E402
from sad_spec import Match, SpecError, bare, columns, headed, load, parse, same, slip  # noqa: E402
from template_shell import asks, copied, copied_note, lacking, unwritten  # noqa: E402
from template_spec import norm  # noqa: E402


def tables(lines: list[str]):
    """(header, rows) of the Markdown tables outside code blocks."""
    i, fence = 0, False
    while i < len(lines):
        fence ^= lines[i].lstrip().startswith("```")
        if not fence and lines[i].lstrip().startswith("|"):
            header, rows, i = parse_table_block(lines, i)
            yield header, rows
        else:
            i += 1


def check(text: str, spec: dict, strict: bool) -> dict:
    """{"errors": [...], "notes": [...], "sections": number of the template's sections compared}"""
    _, secs = parse(split_history(split_title(text)[1])[1])
    m, errors, notes = Match(spec, secs), [], []
    tpl = m.tpl

    def named(j):
        return f"{secs[j]['number']} {bare(secs[j]['title'])}".strip()

    def walk(i: int) -> None:
        s, kids = tpl[i], m.kids(i)
        if not m.covered(i):
            if s.get("new"):
                errors.append(lacking(s, "") + "".join(
                    f"；小节「{tpl[k]['title']}」" + (f"：{asks(tpl[k])}" if asks(tpl[k]) else "") for k in under(i)))
            else:
                errors.append(f"缺少模板章节「{s['title']}」" + (f"（含 {len(kids)} 个小节）" if kids else ""))
            return
        j = m.got.get(i)
        if j is not None:
            mine = bare(secs[j]["title"])
            if norm(mine) != norm(s["title"]) and (strict or not same(mine, s["title"])):
                if slip(mine, s["title"]):
                    notes.append(f"标题笔误更正：模板「{s['title']}」→「{mine}」")
                else:
                    (errors if strict else notes).append(f"标题与模板不同：模板「{s['title']}」，SAD「{named(j)}」")
            above = m.tp[i]
            if m.got.get(above, -1) != m.mp[j]:
                errors.append(f"章节「{named(j)}」的位置与模板不同，应在" + (f"「{tpl[above]['title']}」下" if above >= 0 else "一级章节"))
            if strict:
                compare(i, j)
                found = copied(s, secs[j]["lines"])
                if found:
                    notes.append(copied_note(named(j), found))
            if s.get("new"):
                lines = [x for k in range(len(secs)) if k != j and inside(k, j) for x in (secs[k]["title"], *secs[k]["lines"])]
                why = unwritten(s, secs[j]["lines"], lines, bool(kids))
                if why:
                    errors.append(lacking(s, why))
        else:
            errors.append(f"缺少模板章节「{s['title']}」，它的小节写在了别处")
        if m.combined(i):
            if strict:
                errors.append(f"「{named(j)}」合在一起写了，模板分为 {len(kids)} 个小节：" + "、".join(tpl[k]["title"] for k in kids))
            return
        for k in kids:
            walk(k)
        order([m.got[k] for k in kids if k in m.got])
        if j is not None and kids and not s["open"]:
            for k in m.parts(j):
                if k not in m.back:
                    (errors if strict else notes).append(f"模板没有的章节「{named(k)}」（在「{named(j)}」下）")

    def under(i: int) -> list[int]:
        return [x for k in m.kids(i) for x in (k, *under(k))]

    def inside(k: int, j: int) -> bool:
        while k >= 0 and k != j:
            k = m.mp[k]
        return k == j

    def order(js: list[int]) -> None:
        last = -1
        for j in js:
            if j < last:
                errors.append(f"章节顺序与模板不同：「{named(j)}」")
            last = max(last, j)

    def compare(i: int, j: int) -> None:
        """The heading rows of the template's tables in this section. In 组件定义 they stand under the sample subsystems."""
        def below(k, up, n):
            while k >= 0 and k != n:
                k = up[k]
            return k == n
        deep = tpl[i]["key"] == "comp_def"
        want = [t["rows"][r] for k, s in enumerate(tpl) if k == i or (deep and s["sample"] and below(k, m.tp, i)) for t, r in headed(s)]
        have = [h for k, s in enumerate(secs) if k == j or (deep and below(k, m.mp, j)) for h, _ in tables(s["lines"])]
        seen = []
        for row in want if have else []:
            if [norm(c) for c in row] in seen:       # the same table for every sample subsystem
                continue
            seen.append([norm(c) for c in row])
            names = [c for c in row if c.strip()]
            lost = min(([c for c, x in zip(row, columns(h, row)) if c.strip() and x is None] for h in have), key=len)
            if lost:
                errors.append(f"「{named(j)}」的表头与模板不同，缺少列 {'、'.join(lost)}（模板：{' | '.join(names)}）")

    tops = m.kids(-1)
    for i in tops:
        walk(i)
    order([m.got[i] for i in tops if i in m.got])
    for j in m.parts(-1):
        if j not in m.back and secs[j]["key"] not in ("trace", "appendix") and m.text(j):
            (errors if strict else notes).append(f"模板没有的章节「{named(j)}」")
    n = len(re.findall(r"<table\b", text, re.I))
    if n:
        errors.append(f"有 {n} 张表还是 HTML 格式（从 Word 转来的），生成 Word 时不会成为表格，应改成 Markdown 表格")
    return {"errors": errors, "notes": notes, "sections": len(m.fixed)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("sad", type=Path)
    ap.add_argument("--template", help="用户模板；不给时按默认结构检查")
    ap.add_argument("--baseline", type=Path, help="改动前的 SAD：只列这次改动新增的差异")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        spec = load(a.template)
    except SpecError as e:
        print(f"不能对照：{e}", file=sys.stderr)
        return 3
    res = check(a.sad.read_text(encoding="utf-8"), spec, bool(a.template))
    if a.baseline:
        old = {re.sub(r"「\d+(\.\d+)* ", "「", x) for x in check(a.baseline.read_text(encoding="utf-8"), spec, bool(a.template))["errors"]}
        res["errors"] = [x for x in res["errors"] if re.sub(r"「\d+(\.\d+)* ", "「", x) not in old]
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(f"对照 {spec['source'] or '默认结构'}（{res['sections']} 个章节）：{'这次改动新增的' if a.baseline else ''}差异 {len(res['errors'])} 处")
        for x in res["errors"]:
            print(f"  ✗ {x}")
        for x in res["notes"]:
            print(f"  · {x}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
