#!/usr/bin/env python3
"""Does the SRS follow the structure it has to follow — the template the user gave, or the skill's default?

Compared: chapters (missing, extra, renamed, order, level), the three parts of every feature, table headers,
requirement fields, and diagrams (PlantUML only). Also reported: safety-document IDs (TSR / FSR …) in the covered
field, which traces to system requirements only, and remarks about the code's state in a requirement. Feature names inside the functional-requirements chapter are the
project's own and are not compared. A chapter title that only corrects a slip of the template (「产品辩题」→「产品变体」)
is reported as a note. A chapter the default structure does not have is also looked into: empty, its instructions copied or the table
they ask for missing (user request 2026-12-30); the finding carries the instructions.
A requirement says what can be judged from outside the software (user decision 2026-12-30): hinted at are those with neither
SWE.6 nor another way of verification, and those naming functions, interrupt priorities or storage addresses.

    python check_srs_structure.py <srs.md> [--template <模板.docx|.doc>] [--baseline <改动前的 srs.md>] [--earlier <原来的 srs.md>] [--json]
--baseline: only what a change of an existing SRS brought in; without --template its chapters are not compared (the
template it was written on is not known).
--earlier: the version the SRS was written on: its requirements stay as they are, the last check above skips them.
Exit code 0: follows it; 1: differences; 3: the template cannot be adapted to (the reason is printed).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figure_scene import drawn_from  # noqa: E402
from docx_builder import parse_table_block, split_history, split_title  # noqa: E402
import hsi_pins  # noqa: E402
import visio_figure  # noqa: E402
from trace_common import html_tables, split_cover, two_columns  # noqa: E402
from template_shell import copied, copied_note, lacking, unwritten  # noqa: E402
from template_spec import (PARTS, SpecError, _md_features, _norm_row, feature_parts, feature_range,  # noqa: E402
                           feature_titles, field_concept, find_table, is_requirement, load, norm, parse_md,
                           requirement_table, similar)

# IDs of the safety documents; "NA（…）" values explain a missing source and may name them
SAFETY_ID = re.compile(r"(?<![A-Za-z])(?:TSR|FSR|TSC|SM)(?:[-_][A-Za-z]+)*[-_]?\d+", re.I)
CODE_STATE = re.compile(r"代码(?:中)?(?:尚|还|暂)?(?:未|没有)实现|待决策")
# how a requirement is verified: 软件合格性测试, or what is named instead where a black-box test cannot tell
QUALIFIED = re.compile(r"SWE\.?\s*6|合格性|qualification", re.I)
OTHERWISE = re.compile(r"测量|实测|分析|评审|审查|检查|注入|measure|analy|review|inspect|inject", re.I)
UNDECIDED = re.compile(r"\s*(?:$|NA\b|TBD|【TBD)", re.I)
INSIDE = re.compile(r"[A-Za-z_]\w+\(\)|(?:中断|任务)优先级|存储地址")


def tables_of(lines: list[str]):
    """Pipe tables, then the HTML ones an SRS converted from Word still has (a requirement table as 字段 | 值)."""
    i, fence, rest = 0, False, []
    while i < len(lines):
        if lines[i].lstrip().startswith("```"):
            fence = not fence
        if not fence and lines[i].lstrip().startswith("|"):
            header, rows, i = parse_table_block(lines, i)
            yield two_columns(header, rows)
            continue
        rest += [] if fence else [lines[i]]
        i += 1
    for _, header, rows in html_tables("\n".join(rest)):
        yield two_columns(header, rows)


class Listed(str):
    """「<what>：A、B」, keeping its items: against an earlier version only the new ones count."""

    def __new__(cls, head: str, items):
        s = super().__new__(cls, head + "：" + "、".join(items))
        s.head, s.items = head, list(items)
        return s


def new_since(now: list[str], before: list[str]) -> list[str]:
    """The findings the earlier version did not have. A count of requirements that grew is no new finding (another
    requirement in the document's own format), a new item of a list is."""
    plain_ = lambda x: re.sub(r"（\d+ 条需求）$", "", x)  # noqa: E731
    seen, listed, out = {plain_(x) for x in before}, {}, []
    for x in before:
        if isinstance(x, Listed):
            listed.setdefault(x.head, set()).update(x.items)
    for x in now:
        if isinstance(x, Listed):
            items = [i for i in x.items if i not in listed.get(x.head, ())]
            out += [Listed(x.head, items)] if items else []
        elif plain_(x) not in seen:
            out.append(x)
    return out


def interface_figure(sec: dict, folder: Path | None, names: list[str]):
    """(texts, {(from, to)} or None when its lines cannot be read, features drawn as a frame around other boxes) of the
    interface figure: a PlantUML block, or the .vsdx beside the PNG shown. None: no readable figure."""
    body = "\n".join(sec["lines"])
    m = re.search(r"```\s*plantuml(.*?)```", body, re.S)
    if m:
        src = m.group(1)
        names = {a: re.sub(r"\\n|\s+", "", t) for t, a in re.findall(r'"([^"]+)"\s+as\s+(\w+)', src)}
        pairs = set()
        for a, arrow, b in re.findall(r"^\s*(\w+)\s+(<?-[\w\[\]#,-]*->?|<-[\w\[\]#,-]*-)\s+(\w+)", src, re.M):
            x, y = names.get(a, a), names.get(b, b)
            pairs |= ({(x, y)} if arrow.endswith(">") else set()) | ({(y, x)} if arrow.startswith("<") else set())
        return src.replace("\\n", " "), pairs, set()
    for link in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", body):
        f = (folder / link).with_suffix(".vsdx") if folder else None
        if f and f.is_file():
            try:
                text, boxes, lines = visio_figure.read(f)
            except visio_figure.UNREADABLE:
                continue
            flat = re.sub(r"\s+", "", text)
            pairs, frames = visio_figure.connections(boxes, lines, [n for n in names if n in flat]) or (None, set())
            return text, pairs, frames
    return None


def figure_hints(secs: list[dict], feats: dict, links: dict, folder: Path | None) -> list[str]:
    """The interface figure against the input / output tables: features, pins, message IDs, and the lines."""
    sec = next((s for s in secs if s["key"] == "feature_if"), None)
    rows = [r for f in feats.values() for r in f["rows"]]
    if not sec or not rows:
        return []
    for link in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", "\n".join(sec["lines"])) if folder else []:
        seen = drawn_from(folder / link)
        if seen:                                     # drawn from the tables: right as long as they are the same
            return [] if seen == fingerprint(feats) else \
                ["功能间接口图不是按现在的输入输出表生成的，运行 build_interface_figure.py 重新生成"]
    fig = interface_figure(sec, folder, list(feats))
    if fig is None:
        return ["功能间接口图没有可读的图源（PlantUML 代码块，或与 PNG 同名、同目录的 .vsdx），不能和输入输出表比对"]
    text, pairs, frames = fig
    flat, hints = re.sub(r"\s+", "", text), []
    word = lambda x, t: re.search(rf"(?<![A-Za-z0-9_]){re.escape(x)}(?![A-Za-z0-9_])", t)  # noqa: E731
    pins = {r[0].strip() for r in rows if any(re.match(r"HW\b", c.strip()) for c in r[-2:])}
    ids = {x.upper() for r in rows for c in r[-2:] if re.match(r"\s*(CAN|LIN|UART)\b", c) for x in re.findall(r"0x[0-9A-Fa-f]+", c)}

    def shown(pin):
        parts = re.findall(r"[A-Za-z]\w*_\w+", pin)
        return all(word(p, text) for p in parts) if parts else re.sub(r"\s+|（.*?）", "", pin) in flat

    lost = {"功能": sorted(n for n in feats if n not in flat), "引脚 / 通道": sorted(p for p in pins if not shown(p)),
            "报文": sorted(i for i in ids if not word(i, text.upper()))}
    for k, v in lost.items():
        if v:
            hints.append(Listed(f"输入输出表里有、功能间接口图上没有的{k}", v))
    cells = "\n".join(" ".join(r) for r in rows)
    extra = sorted({x for x in re.findall(r"(?<!\w)[A-Z][A-Za-z0-9]*_\w+", text) if not word(x, cells)}
                   | {x for x in re.findall(r"(?<!\w)0x[0-9A-Fa-f]{2,3}(?!\w)", text) if x.upper() not in ids})
    if extra:
        hints.append(Listed("功能间接口图上有、输入输出表里没有的引脚、信号或报文", extra))
    want = {(a, b) for a, b, _ in links}
    if pairs is None:
        if want:
            hints.append(f"功能间接口图（Visio）的连线没有读出来，{len(want)} 对功能间接口的连线和方向没有比对")
    else:
        drawn = {(re.sub("^功能", "", a), re.sub("^功能", "", b)) for a, b in pairs}
        # 「各功能的初始化完成标志由 MCU管理 提供」: what one feature gives all the others may be a note, not lines
        noted = {n for n in feats if re.search(rf"各功能[^；。]*由(功能)?{re.escape(n)}提供", flat)}
        miss = sorted(p for p in want - drawn if p[0] not in noted)
        more = sorted(p for p in drawn - want if p[0] in feats and p[1] in feats and want and not frames & set(p)
                      and not any("通信" in x for x in p))
        if miss:
            hints.append(Listed("输入输出表里有、功能间接口图上没有的连线", [f"{a} → {b}" for a, b in miss]))
        if more:
            hints.append(Listed("功能间接口图上有、输入输出表里没有的连线", [f"{a} → {b}" for a, b in more]))
    return hints


def feature_tables(secs: list[dict]) -> dict[str, dict]:
    """{feature: {"rows": its input / output rows, "text": its requirements' descriptions}}, in document order."""
    feats, name = {}, None
    for s in secs:
        if s["key"] == "f_context":
            name = None
        idx = secs.index(s)
        if s["key"] in PARTS and name is None:
            up = next((p for p in reversed(secs[:idx]) if p["level"] == s["level"] - 1), None)
            name = re.sub(r"^功能|Feature.*$|\s+", "", up["title"]) if up else None
        if s["key"] not in PARTS or not name:
            continue
        f = feats.setdefault(name, {"rows": [], "text": ""})
        for header, rows in tables_of(s["lines"]):
            if s["key"] == "f_io" and len(header) >= 4 and re.search(r"源|source|from", header[-2], re.I) \
                    and re.search(r"目标|目的|去向|dest|target|sink", header[-1], re.I):
                f["rows"] += rows
            elif s["key"] == "f_req" and is_requirement(header, rows):
                f["text"] += "\n".join(r[1] for r in rows if len(r) > 1 and field_concept(r[0]) == "description") + "\n"
    return feats


def parties(cell: str, feats) -> list[str]:
    """The names in a source / destination cell, 「甲 / 乙」 or 「甲、乙」; a feature without a leading 功能."""
    cell = re.sub(r"\s+", " ", cell).strip()
    parts = [cell] if cell in feats else [p.strip() for p in re.split(r"\s+/\s+|、", cell)]
    return [re.sub("^功能", "", p) if re.sub("^功能", "", p) in feats else p for p in parts if p]


def interfaces(feats: dict[str, dict]) -> dict[tuple[str, str, str], set[str]]:
    """{(from, to, name): the features whose table lists it}."""
    links: dict[tuple[str, str, str], set[str]] = {}
    for n, f in feats.items():
        for r in f["rows"]:
            for src in parties(r[-2], feats):
                for d in parties(r[-1], feats):
                    if src in feats and d in feats and src != d:
                        links.setdefault((src, d, r[0].strip()), set()).add(n)
    return links


def fingerprint(feats: dict[str, dict]) -> str:
    """Of what the interface figure shows of the input / output tables: name, type, source, destination of every row.
    build_interface_figure.py leaves it in the PNG."""
    rows = [[n, *(re.sub(r"\s+", " ", x).strip() for x in (r[0], r[1], r[-2], r[-1]))] for n, f in feats.items() for r in f["rows"]]
    return hashlib.sha1(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def io_hints(secs: list[dict], folder: Path | None = None) -> list[str]:
    """What the input / output tables may lack: an interface only one of its two features lists, and a signal the
    requirements of a feature name that only other features list. For the agent to settle, one by one, before the
    document is handed over: put right, or a reason given why it stands."""
    feats, hints = feature_tables(secs), []
    links = interfaces(feats)
    listed = {n: {x for r in f["rows"] if "signal" in r[1].lower()
                  for x in re.findall(r"[A-Za-z]\w*[A-Za-z0-9](?!\w)", r[0]) if len(x) > 6} for n, f in feats.items()}
    for (a, b, x), sides in links.items():
        if len(sides) == 1:
            hints.append(f"功能间接口「{x}」（{a} → {b}）只在「{next(iter(sides))}」的输入输出表里，另一侧没有")
    known = set().union(*listed.values()) if listed else set()
    for n, f in feats.items():
        cells = "\n".join(" ".join(r) for r in f["rows"])
        wild = [w[:-1] for w in re.findall(r"\w+_\*", cells)]
        lost = sorted(x for x in known if re.search(rf"(?<!\w){re.escape(x)}(?!\w)", f["text"])
                      and not re.search(rf"(?<!\w){re.escape(x)}(?!\w)", cells) and not any(x.startswith(w) for w in wild))
        if lost and f["rows"]:
            hints.append(Listed(f"「{n}」的需求提到、输入输出表没有列的信号", lost))
    return hints + figure_hints(secs, feats, links, folder)


def hardware_hints(secs: list[dict], srs: Path, hsi: list[str]) -> tuple[list[str], list[str]]:
    """(what 硬件环境图 and the pins of chapter 4 do not have right by the HSI, contradictions inside the HSI: those are
    for the people who own it)."""
    data = hsi_pins.load(srs, hsi)
    rows, hints = data["rows"], []
    if data["unread"] and not any(not r["peer"] for r in rows):
        return ["HSI 里没有识别出引脚表（" + "、".join(data["unread"]) + "）：把 HSI 的引脚按固定格式写进追溯清单的「硬件接口」一节"], data["bad"]
    sec = next((s for s in secs if s["key"] == "hwsw"), None)
    if sec and rows:
        marks = [drawn_from(srs.parent / x) for x in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", "\n".join(sec["lines"]))]
        if hsi_pins.fingerprint(rows) not in marks:
            hints.append("「软/硬件环境」的图不是按现在的 HSI 生成的，运行 build_hardware_figure.py 重新生成")
    out = hsi_pins.compare(rows, feature_tables(secs))
    for x in out:                                    # one finding a kind, its pins listed (compared one by one by --baseline)
        head, _, items = x.partition("：")
        hints.append(Listed(head, items.split("、")) if items else x)
    return hints, data["bad"]


def whole(secs: list[dict], k: int) -> list[str]:
    """The lines below a section's own: its subsections with their titles."""
    out = []
    for s in secs[k + 1:]:
        if s["level"] <= secs[k]["level"]:
            break
        out += [s["title"], *s["lines"]]
    return out


def check(text: str, spec: dict, folder: Path | None = None, srs: Path | None = None, hsi: list[str] | None = None,
          earlier: str = "") -> dict:
    """{"errors": [...], "content": [those that hold for any template], "notes": [...], "hints": [...],
    "requirements": number of requirement tables}"""
    errors, notes = [], []
    _, body = split_history(split_title(text)[1])
    _, secs = parse_md(body)
    tpl = spec["sections"]
    fa, fb = feature_range(spec)
    ma, mb = _md_features(secs)

    # chapters outside the features, in order
    want = [s for i, s in enumerate(tpl) if not fa < i < fb]
    have = [s for j, s in enumerate(secs) if not ma < j < mb]
    used, last = set(), -1
    for s in want:
        exact = next((k for k, m in enumerate(have) if k not in used and norm(m["title"]) == norm(s["title"])
                      and m["level"] == s["level"]), None)
        k = exact
        if k is None:
            k = next((k for k, m in enumerate(have) if k not in used and m["level"] == s["level"]
                      and similar(m["title"], s["title"]) >= 0.75), None)
            if k is not None:
                notes.append(f"标题笔误更正：模板「{s['title']}」→「{have[k]['title']}」")
        if k is None:
            k = next((k for k, m in enumerate(have) if k not in used and s["key"] and m["key"] == s["key"]), None)
            if k is not None:
                errors.append(f"标题与模板不同：模板「{s['title']}」，SRS「{have[k]['title']}」")
                if have[k]["level"] != s["level"]:
                    errors.append(f"层级与模板不同：「{s['title']}」模板为 {s['level']} 级，SRS 为 {have[k]['level']} 级")
        if k is None:
            errors.append(lacking(s, "") if s.get("new") else f"缺少模板章节「{s['title']}」")
            continue
        used.add(k)
        found = copied(s, have[k]["lines"])
        if found:
            notes.append(copied_note(f"{have[k]['number']} {have[k]['title']}".strip(), found))
        if s.get("new"):
            at = next(n for n, x in enumerate(tpl) if x is s)
            why = unwritten(s, have[k]["lines"], whole(have, k), at + 1 < len(tpl) and tpl[at + 1]["level"] > s["level"])
            if why:
                errors.append(lacking(s, why))
        if k < last:
            errors.append(f"章节顺序与模板不同：「{have[k]['title']}」")
        last = max(last, k)
    for k, m in enumerate(have):
        if k not in used:
            errors.append(f"模板没有的章节「{(m['number'] + ' ' + m['title']).strip()}」")

    # inside the features: every feature ends in the template's three parts, nothing else below
    names = feature_titles(spec)
    parts = feature_parts(spec) or [{"key": p, "title": names[p]} for p in PARTS if p in names]

    def part(s: dict) -> dict | None:
        """The part of a feature, as the template has it, that a section is."""
        return next((p for p in parts if p["key"] == s["key"] if s["key"] in PARTS), None) or next(
            (p for p in parts if p["key"] not in PARTS and similar(p["title"], s["title"]) >= 0.75), None)
    if names and ma < len(secs):
        inner = secs[ma + 1:mb]
        base = secs[ma]["level"]
        if not inner:
            errors.append("功能需求章里没有任何功能")
        i = 0
        while i < len(inner):
            s = inner[i]
            if s["key"] in PARTS or part(s):
                errors.append(f"「{s['number']} {s['title']}」不在任何功能下面")
                i += 1
                continue
            nxt = inner[i + 1] if i + 1 < len(inner) else None
            if nxt is not None and nxt["level"] == s["level"] + 1 and nxt["key"] not in PARTS \
                    and not part(nxt):
                i += 1                               # a grouping level (功能 → 模块 → 子功能), as in the template
                continue
            group, j = [], i + 1
            while j < len(inner) and inner[j]["level"] > s["level"]:
                group.append(inner[j])
                j += 1
            got = [part(g) for g in group if g["level"] == s["level"] + 1]
            if [id(p) for p in got] != [id(p) for p in parts]:
                errors.append(f"功能「{s['number']} {s['title']}」的小节应为 " + "、".join(p["title"] for p in parts)
                              + f"，现为 {'、'.join(g['title'] for g in group) or '（无）'}")
            for n, g in enumerate(group):
                p = part(g) if g["level"] == s["level"] + 1 else None
                why = unwritten(p, g["lines"], whole(group, n)) if p and p.get("new") else ""
                if why:
                    errors.append(f"功能「{s['number']} {s['title']}」：" + lacking(p, why))
            for g in group:
                if g["key"] in names and norm(g["title"]) != norm(names[g["key"]]) \
                        and similar(g["title"], names[g["key"]]) < 0.9:
                    errors.append(f"小节标题与模板不同：模板「{names[g['key']]}」，SRS「{g['number']} {g['title']}」")
                if g["level"] > s["level"] + 1:
                    errors.append(f"模板没有的小节「{g['number']} {g['title']}」")
            i = j
        bilingual = all(re.search(r"[A-Za-z]{3}", s["title"]) and re.search(r"[\u4e00-\u9fff]", s["title"])
                        for s in tpl if s["level"] <= base + 1)
        if bilingual:
            for s in inner:
                if s["key"] not in PARTS and not (re.search(r"[A-Za-z]{3}", s["title"])
                                                  and re.search(r"[\u4e00-\u9fff]", s["title"])):
                    errors.append(f"模板标题为中英双语，「{s['number']} {s['title']}」不是")

    # tables
    req = requirement_table(spec)
    allowed = {field_concept(f) for f in req["fields"]} if req else set()
    bad_fields: dict[str, int] = {}
    lost_fields: dict[str, int] = {}
    n_req = 0
    title_of = {norm(s["title"]): s for s in tpl}
    wrong_cover, code_state, with_arch, without_arch, unproven, inside = [], [], [], [], [], []
    known = requirement_ids(earlier) if earlier else set()
    for s in secs:
        for header, rows in tables_of(s["lines"]):
            if is_requirement(header, rows):
                n_req += 1
                pairs = [r for r in [header] + rows if len(r) > 1]
                rid = next((r[1].strip() for r in pairs if field_concept(r[0]) == "id"), f"第 {n_req} 条")
                covers = [split_cover(r[1]) for r in pairs if field_concept(r[0]) == "covered" and "架构" not in r[0]]
                if any(not system.upper().startswith("NA") and SAFETY_ID.search(system) for system, _ in covers):
                    wrong_cover.append(rid)
                if covers:
                    (with_arch if any(arch for _, arch in covers) else without_arch).append(rid)
                if any(CODE_STATE.search(r[1]) for r in pairs):
                    code_state.append(rid)
                if rid not in known:
                    said = " ".join(r[1] for r in pairs if field_concept(r[0]) == "test")
                    if not (UNDECIDED.match(said) or QUALIFIED.search(said) or OTHERWISE.search(said)):
                        unproven.append(rid)
                    text_of = " ".join(r[1] for r in pairs if field_concept(r[0]) in ("title", "description", "verification"))
                    inside += [f"{rid}（{x}）" for x in dict.fromkeys(INSIDE.findall(text_of))]
                if req:
                    labels = [r[0] for r in ([] if norm(header[0]) in ("字段", "field") else [header]) + rows]
                    got = {field_concept(x) for x in labels}
                    for x in labels:
                        if field_concept(x) not in allowed or (field_concept(x) == "covered" and "架构" in x) \
                                or re.search(r"需求版本|变更\s*ID|FDTI", x):
                            bad_fields[x] = bad_fields.get(x, 0) + 1
                    for k in allowed - got:
                        name = next(f for f in req["fields"] if field_concept(f) == k)
                        lost_fields[name] = lost_fields.get(name, 0) + 1
                continue
            ref = title_of.get(norm(s["title"])) or next(
                (t for t in tpl if s["key"] and t["key"] == s["key"]), None)
            own = [t for t in (ref or {}).get("tables", []) if t["kind"] == "table"]
            if not own:
                continue                             # the template gives this chapter no table to follow
            found = find_table({"sections": [ref]}, ref["title"], header)
            if found is None:
                if s["key"] in PARTS:                # rule tables and the like may follow the input / output table
                    continue
                want_row = max(own[0]["rows"][:2], key=lambda r: len({norm(x) for x in r if x.strip()}), default=[])
                errors.append(f"「{s['number']} {s['title']}」的表头与模板不同：模板 {' | '.join(want_row)}；"
                              f"SRS {' | '.join(header)}")
            elif found[1] >= 0 and _norm_row(header) != _norm_row(found[0]["rows"][found[1]]):
                errors.append(f"「{s['number']} {s['title']}」的表头与模板不同：模板 {' | '.join(found[0]['rows'][found[1]])}；"
                              f"SRS {' | '.join(header)}")
            elif found[1] < 0:
                labels = [header[0]] + [r[0] for r in rows]
                if [norm(x) for x in labels] != [norm(x) for x in found[0]["labels"]]:
                    errors.append(f"「{s['number']} {s['title']}」的表格项目与模板不同：模板 {'、'.join(found[0]['labels'])}；"
                                  f"SRS {'、'.join(labels)}")
    for x, n in bad_fields.items():
        errors.append(f"需求表多了模板没有的字段「{x}」（{n} 条需求）")
    for x, n in lost_fields.items():
        errors.append(f"需求表缺少模板字段「{x}」（{n} 条需求）")
    n = sum(1 for s in secs for _ in html_tables("\n".join(s["lines"])))
    if n:
        errors.append(f"有 {n} 张表还是 HTML 格式（从 Word 转来的），生成 Word 时不会成为表格，应改成 Markdown 表格")
    content: list[str] = []
    if wrong_cover:
        content.append(Listed("「覆盖需求」只写系统需求，不写 TSR / FSR / 安全机制编号", wrong_cover))
    if with_arch and without_arch:
        content.append(Listed("「覆盖需求」有的写了系统架构、有的没写，应统一补上「系统架构：」一行", without_arch))
    if code_state:
        content.append(Listed("需求里写了代码实现状态（代码未实现 / 待决策），应只写需求本身", code_state))
    n = len(re.findall(r"^```\s*mermaid", text, re.M))
    if n:
        content.append(f"有 {n} 张图用 mermaid，应改用 plantuml")
    more, source = hardware_hints(secs, srs, hsi) if srs and hsi else ([], [])
    if unproven:
        more.append(Listed("「测试」没有软件合格性测试（SWE.6），也没有写明测量、分析、评审或故障注入：从软件边界能判定的补 SWE.6，"
                           "测不出来的写明验证方式，只讲内部实现的改写或移到架构", unproven))
    if inside:
        more.append(Listed("需求里写了内部实现，应改写成从软件边界能判定的行为，或移到架构、详细设计", inside))
    return {"errors": errors + content, "content": content, "notes": notes, "hints": io_hints(secs, folder) + more,
            "requirements": n_req, "source": source}


def requirement_ids(text: str) -> set[str]:
    """The IDs of the requirement tables of an SRS."""
    _, secs = parse_md(split_history(split_title(text)[1])[1])
    return {r[1].strip() for s in secs for header, rows in tables_of(s["lines"]) if is_requirement(header, rows)
            for r in [header] + rows if len(r) > 1 and field_concept(r[0]) == "id"}


def check_change(text: str, before: str, spec: dict, folder: Path | None = None, structure: bool = True,
                 srs: Path | None = None, hsi: list[str] | None = None) -> dict:
    """What a change of the SRS brought in: the findings the version `before` it did not have. structure=False: the
    document's template is not known, so only what holds for any template."""
    now, old = check(text, spec, folder, srs, hsi), check(before, spec, folder, srs, hsi)
    kind = "errors" if structure else "content"
    return {"errors": new_since(now[kind], old[kind]), "notes": [], "hints": new_since(now["hints"], old["hints"]),
            "requirements": now["requirements"], "source": now["source"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("srs", type=Path)
    ap.add_argument("--template", help="用户模板；不给时按默认结构检查")
    ap.add_argument("--baseline", type=Path, help="改动前的 SRS：只列这次改动新增的差异和待确认（没给 --template 时不比章节结构）")
    ap.add_argument("--earlier", type=Path, help="在原有 SRS 上重写时给出原来的文件：原有需求不按「写到哪一层」检查")
    ap.add_argument("--hsi", action="append", default=[], help="HSI 文件或目录，可多次：核对硬件环境图和第 4 章的引脚")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        spec = load(a.template)
        text = a.srs.read_text(encoding="utf-8")
        res = check_change(text, a.baseline.read_text(encoding="utf-8"), spec, a.srs.parent, bool(a.template), a.srs, a.hsi) \
            if a.baseline else check(text, spec, a.srs.parent, a.srs, a.hsi,
                                     a.earlier.read_text(encoding="utf-8") if a.earlier else "")
    except SpecError as e:
        print(f"不能对照：{e}", file=sys.stderr)
        return 3
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(f"对照 {spec.get('source') or '默认结构'}：需求表 {res['requirements']} 张，"
              f"{'这次改动新增的' if a.baseline else ''}差异 {len(res['errors'])} 处"
              + ("（没有读到需求表，需求字段没有核对）" if not res["requirements"] else ""))
        for e in res["errors"]:
            print(f"  ✗ {e}")
        for x in res["notes"]:
            print(f"  · {x}")
        for x in res["hints"]:
            print(f"  ? 待处理：{x}")
        for x in res["source"]:
            print(f"  ! HSI 自身矛盾，需要硬件确认：{x}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
