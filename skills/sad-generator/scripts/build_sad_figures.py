"""Draw the figures of the SAD whose content is already in its tables, as PNG and editable .vsdx:

  layers      分层架构图：层和组件按组件类型（COTS / STD / Dev / Reused）上色
  rules       层间接口图：允许、需要理由的越层、拒绝的接口
  components  每个组件一张外部服务图：对外提供的服务，使用其他组件的服务
  memory      内存映射图：各内存段的地址和大小
  timing      故障检测和反应时间图

The tables stay the only source: change a table, run the script again. A picture somebody else drew is not overwritten.

  build_sad_figures.py <sad.md> [--images <dir>] [--only layers,memory] [--redraw]
Exit code: 0 done, 1 nothing could be drawn, 2 some figures were not drawn (the table is missing or incomplete).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import figure_scene as fs
from figure_scene import DARK, FRAME, GREY, INK, LH, Scene, Unable, width
from layer_check import clean_token, col_index, iter_tables, parse_components, parse_legal_edges, split_list

KINDS = ("layers", "rules", "components", "memory", "timing")
OK, CARE, NO = "#2E8B57", "#E0A100", "#C00000"
TYPES = [("COTS", "#FFF2A8", r"cots|外购"), ("STD", "#CDEFCD", r"\bstd\b|standard|标准"),
         ("Dev", "#FBDCC4", r"\bdev|开发"), ("Reused", "#CFE0F5", r"reuse|复用")]
UNKNOWN = "#FFFFFF"
PALE = ["#E2F0D9", "#DDEBF7", "#FCE4D6", "#FFF2CC", "#E4DFEC"]
CROSS = re.compile(r"横切|cross[-\s]?cut", re.I)
FENCE = re.compile(r"^\s*```")


def rx(p: str) -> re.Pattern:
    return re.compile(p, re.I)


def table(text: str, *cols: str) -> tuple[list[int], list[list[str]]] | None:
    """(column numbers, rows) of the first table that has a column for every pattern"""
    for header, rows in iter_tables(text):
        at = [col_index(header, rx(c)) for c in cols]
        if None not in at and len(set(at)) == len(at):
            return at, [r for r in rows if len(r) > max(at)]
    return None


# ------------------------------------------------------------------ what the tables say
def types_of(text: str) -> dict[str, str]:
    """{component name: COTS / STD / Dev / Reused}, from the component tables of the subsystems"""
    out = {}
    for header, rows in iter_tables(text):
        n, t = col_index(header, rx(r"组件名|component name")), col_index(header, rx(r"^类型|^type"))
        if n is None or t is None or col_index(header, rx("开发方法|development method|ASIL")) is None:
            continue
        for r in rows:
            if len(r) > max(n, t):
                kind = next((k for k, _, p in TYPES if re.search(p, r[t], re.I)), "")
                if kind:
                    out[plain_name(r[n])] = kind
    return out


def plain_name(cell: str) -> str:
    return re.sub(r"`[^`]*`", "", cell).strip()


def model(text: str) -> dict:
    comps = parse_components(text)
    if not comps:
        raise Unable("没有组件表（组件ID、层、依赖）")
    at = table(text, r"组件\s*ID|component\s*id", r"组件名|component name", r"^(所属)?层|layer")
    names = {clean_token(r[at[0][0]]): plain_name(r[at[0][1]]) for r in at[1]} if at else {c: v["name"] for c, v in comps.items()}
    kinds = types_of(text)
    layers: dict[str, list[tuple[str, str]]] = {}
    for cid, c in comps.items():
        layers.setdefault(c["layer"], []).append((names.get(cid, cid), kinds.get(names.get(cid, ""), "")))
    edges = parse_legal_edges(text)
    into = {b for _, b in edges}
    main = [x for x in layers if not CROSS.search(x)]
    # a layer nothing uses, below the first one, is another program on the same MCU (a bootloader)
    side = [x for x in main[1:] if edges and x not in into]
    return {"comps": comps, "names": names, "layers": layers, "edges": edges, "denied": denied(text, list(layers)),
            "main": [x for x in main if x not in side], "side": side, "cross": [x for x in layers if CROSS.search(x)]}


def denied(text: str, layers: list[str]) -> list[tuple[str, str]]:
    """The pairs of the second table with 源层 / 目标层: the first one is the legal structural edges."""
    seen = 0
    for header, rows in iter_tables(text):
        a, b = col_index(header, rx(r"源层|^from")), col_index(header, rx(r"目标层|^to\b"))
        if a is None or b is None or a == b:
            continue
        seen += 1
        if seen == 2:
            return [(x, y) for r in rows if len(r) > max(a, b) for x in split_list(r[a]) for y in split_list(r[b])
                    if x in layers and y in layers]
    return []


# ------------------------------------------------------------------ the figures
def legend(s: Scene, items: list[tuple[str, str]], x: float, y: float) -> None:
    for fill, words in items:
        s.box(x, y, 22, 14, "", fill)
        s.text([words], x + 28, y + 18)
        x += 28 + width(words) + 26


def draw_layers(m: dict) -> tuple[Scene, float, float]:
    s, colour = Scene(), {k: c for k, c, _ in TYPES}
    bw, gap, per = 172, 10, 4
    side = 150 if m["side"] else 0
    x0, y = 10 + side + (12 if side else 0), 10
    inner = per * bw + (per + 1) * gap
    top = y
    used = set()

    def comp(x, yy, w, h, name, kind):
        used.add(kind)
        lines = fs.wrap(name, w - 10, True) + ([kind] if kind else [])
        s.box(x, yy, w, h, "\n".join(lines) if len(lines) > 1 else name, colour.get(kind, UNKNOWN), INK, False)

    for layer in m["main"]:
        items = m["layers"][layer]
        rows = [items[i:i + per] for i in range(0, len(items), per)]
        bh = LH * max(len(fs.wrap(n, bw - 10, True)) + bool(k) for n, k in items) + 10
        h = 30 + len(rows) * (bh + gap)
        s.box(x0, y, inner, h, layer, "#F7F7F7", INK, True, True)
        for j, row in enumerate(rows):
            off = (inner - len(row) * bw - (len(row) - 1) * gap) / 2
            for i, (name, kind) in enumerate(row):
                comp(x0 + off + i * (bw + gap), y + 30 + j * (bh + gap), bw, bh, name, kind)
        y += h + 14
    bottom = y - 14

    def column(x, w, layers):
        each = (bottom - top - 14 * (len(layers) - 1)) / len(layers)
        for i, layer in enumerate(layers):
            y1 = top + i * (each + 14)
            s.box(x, y1, w, each, layer, "#F7F7F7", INK, True, True)
            for j, (name, kind) in enumerate(m["layers"][layer]):
                comp(x + 8, y1 + 34 + j * 76, w - 16, 66, name, kind)
    if m["side"]:
        column(10, side, m["side"])
    right = x0 + inner
    if m["cross"]:
        column(right + 12, 160, m["cross"])
        right += 172
    s.box(10, y, right - 10, 30, "微控制器 Microcontroller（µC）", "#000000")
    names = {"COTS": "COTS 外购", "STD": "STD 标准组件", "Dev": "Dev 本项目开发", "Reused": "Reused 复用后修改"}
    items = [(colour[k], names[k]) for k, _, _ in TYPES if k in used] + ([(UNKNOWN, "未标类型")] if "" in used else [])
    legend(s, items, 10, y + 42)
    return s, right + 10, y + 72


def draw_rules(m: dict) -> tuple[Scene, float, float]:
    """Bars for the layers; a green arrow to the next layer, amber across a layer, red for a denied interface."""
    if not m["edges"]:
        raise Unable("没有允许的结构边表（源层、目标层）")
    s, rank = Scene(), {x: i for i, x in enumerate(m["main"])}
    down = [(a, b) for a, b in m["edges"] if a in rank and b in rank]
    no = [(a, b) for a, b in m["denied"] if a in rank and b in rank]
    down.sort(key=lambda e: (rank[e[1]] - rank[e[0]] > 1, rank[e[0]], rank[e[1]]))
    lane, bar, gap, head = 34, 40, 46, 150
    side = 130 if m["side"] else 0
    x0 = 10 + side + (70 if side else 0)
    inner = head + lane * (len(down) + len(no)) + 26
    at = {x: 10 + i * (bar + gap) for x, i in rank.items()}
    end = 10 + len(rank) * (bar + gap)
    for x, y in at.items():
        s.box(x0, y, inner, bar, "", "#EEF3FA")
        s.text([x], x0 + 10, y + 32)
    for n, (a, b) in enumerate(down + no):
        x = x0 + head + lane * n + lane / 2 + (10 if n >= len(down) else 0)
        up = rank[a] > rank[b]
        y1, y2 = (at[a], at[b] + bar) if up else (at[a] + bar, at[b])
        far = abs(rank[a] - rank[b]) > 1
        s.dot(x, at[a] + bar / 2, 4, NO if n >= len(down) else CARE if far else OK)
        s.link([(x, at[a] + bar / 2), (x, y1)], NO if n >= len(down) else CARE if far else OK, 2)
        s.line([(x, y1), (x, y2)], NO if n >= len(down) else CARE if far else OK)
        if n >= len(down):
            s.text(["×"], x + 10, (at[a] + bar + gap / 2 if not up else at[a] - gap / 2) + 10, "center", NO)
    right = x0 + inner
    if m["cross"]:
        s.box(right + 60, 10, 130, end - gap - 10, "\n".join(m["cross"]), "#EEF3FA", INK)
        for y in at.values():
            s.line([(right, y + bar / 2), (right + 60, y + bar / 2)], OK)
        right += 190
    for layer in m["side"]:
        s.box(10, 10, side, end - gap - 10, layer, "#EEF3FA", INK)
        for a, b in m["edges"]:
            if a == layer and b in at:
                s.line([(10 + side, at[b] + bar / 2), (x0, at[b] + bar / 2)], OK)
        for a, b in m["denied"]:
            if b == layer and a in at:
                s.line([(x0, at[a] + bar / 2), (10 + side, at[a] + bar / 2)], NO)
                s.text(["×"], x0 - 35, at[a] + bar / 2 - 1, "center", NO)
    y = end - gap + 12
    s.box(10, y, right - 10, 30, "微控制器 Microcontroller（µC）", "#000000")
    legend(s, [(OK, "允许"), (CARE, "允许的越层访问，理由见表"), (NO, "拒绝")], 10, y + 42)
    return s, max(right + 10, 560), y + 72


def services(text: str) -> list[tuple[str, str, list[str]]]:
    """[(service, providing component, [users])] from the interface list"""
    got = table(text, r"接口名|服务名|service", r"提供组件|provided by|provider", r"使用者|used by|user")
    if not got:
        raise Unable("没有接口清单（接口名、提供组件、使用者）")
    (a, b, c), rows = got
    return [(clean_code(r[a]), r[b].strip(), [u.strip() for u in re.split(r"[、,，;；]|\s及", r[c]) if u.strip()]) for r in rows]


def clean_code(cell: str) -> str:
    return cell.replace("`", "").replace("\\_", "_").strip()


def component_data(m: dict, svc: list, cid: str, body: str) -> dict:
    name = m["names"].get(cid, cid)
    known = sorted(m["names"].values(), key=len, reverse=True)
    users = lambda us: [next((k for k in known if u == k or k in u or u.startswith(k)), u) for u in us]  # noqa: E731
    needs: dict[str, list[str]] = {}
    for s, p, us in svc:
        if name in users(us) and p != name:
            needs.setdefault(p, []).append(s)
    # what the section says beyond the function list: 公共函数和类型, a database, a callback
    for header, rows in iter_tables(body):
        p, u = col_index(header, rx(r"提供组件|provider")), col_index(header, rx(r"使用的接口|服务|service"))
        if p is None or u is None:
            continue
        for r in rows:
            who = r[p].strip()
            if who != name and who not in needs and who in known:
                needs[who] = [clean_code(x) for x in split_list(r[u])] if "`" in r[u] else [r[u].strip()]
    for d in m["comps"][cid]["deps"]:
        who = m["names"].get(d)
        if who and who not in needs:
            needs[who] = ["公共类型和函数" if CROSS.search(m["comps"][d]["layer"]) else "驱动和库函数"]
    gives = [(s, us) for s, p, us in svc if p == name]
    if not gives:
        gives = [("按需调用的函数库" if any(cid in c["deps"] for c in m["comps"].values()) else "没有函数接口",
                  [m["names"][k] for k, c in m["comps"].items() if cid in c["deps"]])]
    return {"name": name, "needs": sorted(needs.items(), key=lambda kv: known_order(m, kv[0])), "gives": gives}


def known_order(m: dict, name: str) -> int:
    order = list(m["names"].values())
    return order.index(name) if name in order else len(order)


def draw_component(d: dict) -> tuple[Scene, float, float]:
    s = Scene()
    wide = 330                                       # room for the users under a service name
    left = max([width(x) for _, xs in d["needs"] for x in xs] + [width(n, True) for n, _ in d["needs"]] + [0]) + 20
    hl = sum(30 + LH * len(xs) + 12 for _, xs in d["needs"])
    rows = [(n, fs.wrap("使用者：" + "、".join(us), wide)) for n, us in d["gives"]]
    hr = sum(LH * (1 + len(u)) + 12 for _, u in rows)
    h = max(hl, hr, 60)
    cx = 10 + (left + 56 if d["needs"] else 0)
    y = 10 + (h - hl) / 2
    for name, xs in d["needs"]:
        bh = 30 + LH * len(xs)
        s.box(10, y, left, 24, name, GREY)
        s.box(10, y + 24, left, bh - 24, "\n".join(xs) if len(xs) > 1 else xs[0], "#FFFFFF", INK, False)
        s.line([(cx, y + bh / 2), (10 + left, y + bh / 2)], FRAME)
        y += bh + 12
    s.box(cx, 10, 130, h, d["name"], "#2F5597")
    x, y = cx + 130, 10 + (h - hr) / 2
    for name, us in rows:
        s.link([(x, y + 12), (x + 34, y + 12)], FRAME)
        s.dot(x + 40, y + 12)
        s.text([name], x + 54, y + LH + 1)
        s.text(us, x + 54, y + LH * (1 + len(us)) + 1, colour=GREY)
        y += LH * (1 + len(us)) + 12
    right = x + 54 + max(width(t) for n, u in rows for t in [n, *u])
    y = 10 + h + 14
    s.dot(18, y + 8)
    s.text(["对外提供的服务"], 32, y + 17)
    if d["needs"]:
        s.line([(180, y + 8), (220, y + 8)], FRAME)
        s.text(["使用其他组件的服务"], 228, y + 17)
        right = max(right, 228 + width("使用其他组件的服务"))
    return s, max(right, 32 + width("对外提供的服务")) + 12, y + 30


def size_of(cell: str) -> int | None:
    m = re.search(r"(0x[0-9A-Fa-f]+|\d[\d,]*(?:\.\d+)?)\s*(KB|K|MB|B|字节|bytes?)?", cell.replace("`", ""), re.I)
    if not m:
        return None
    n = int(m[1], 16) if m[1].lower().startswith("0x") else float(m[1].replace(",", ""))
    return int(n * {"K": 1024, "M": 1048576}.get((m[2] or "B")[0].upper(), 1))


def amount(n: int) -> str:
    return f"{n // 1024} KB" if n and n % 1024 == 0 else f"{n} B"


def segments(text: str) -> dict[str, list]:
    got = table(text, r"内存段|memory segment|^区域", r"类型|type", r"起始地址|start address", r"长度|length|大小")
    if not got:
        raise Unable("没有内存段表（内存段、类型、起始地址、长度）")
    out: dict[str, list] = {}
    for r in got[1]:
        name, kind, start, size = (r[i] for i in got[0])
        a, n = re.search(r"0x[0-9A-Fa-f]+", start), size_of(size)
        if a and n:
            out.setdefault(kind, []).append((int(a[0], 16), n, re.sub(r"[（(].*", "", clean_code(name))))
    if not out:
        raise Unable("内存段表里没有起始地址和长度")
    return out


def draw_memory(kinds: dict[str, list]) -> tuple[Scene, float, float]:
    s, x, foot = Scene(), 10, 0
    for c, (kind, segs) in enumerate(kinds.items()):
        tree: list = []                              # [(start, length, name, [inside])]
        for a, n, name in sorted(segs, key=lambda t: (t[0], -t[1])):
            host = next((t for t in tree if t[0] <= a and a + n <= t[0] + t[1]), None)
            (host[3] if host else tree).append((a, n, name, []))
        tag = width("0x00000000") + 10
        w = max(150, *(width(f"{n}　{amount(k)}") + (34 if any((a, k, n, []) in t[3] for t in tree) else 14)
                       for a, k, n in segs))
        s.text([kind], x + tag + w / 2, 30, "center", DARK)
        y, at = 38, None
        for a, n, name, inside in tree:
            if at is not None and a > at:
                s.box(x + tag, y, w, 28, f"未分配　{amount(a - at)}", "#F2F2F2", GREY, False)
                y += 28
            h = max(34 + 34 * len(inside), 48)
            s.box(x + tag, y, w, h, f"{name}　{amount(n)}", PALE[c % len(PALE)], INK, False, bool(inside))
            s.text([f"0x{a:08X}"], x + tag - 6, y + 18, "right")
            for i, (b, k, inner, _) in enumerate(inside):
                s.box(x + tag + 10, y + 30 + 34 * i, w - 20, 28, f"{inner}　{amount(k)}", "#FFFFFF", INK, False)
                s.text([f"0x{b:08X}"], x + tag - 6, y + 30 + 34 * i + 22, "right")
            y, at = y + h, a + n
        s.text([f"0x{at - 1:08X}"], x + tag - 6, y + 4, "right")
        foot = max(foot, y)
        x += tag + w + 22
    return s, x, foot + 16


def timing(text: str) -> list[list[str]]:
    got = table(text, r"反应路径|安全机制|path", r"FDTI|检测时间", r"FRTI|反应时间", r"分配|组成|allocation")
    if not got:
        raise Unable("没有时间表（反应路径、FDTI、FRTI、分配）")
    return [[r[i] for i in got[0]] for r in got[1]]


def draw_timing(rows: list[list[str]]) -> tuple[Scene, float, float]:
    s = Scene()
    x0, det, rea, y = 190, 230, 330, 44
    end = x0 + det + rea
    stop = end + 130
    s.text(["故障容错时间间隔 FTTI"], (x0 + stop) / 2, 26, "center", DARK)
    s.line([(x0, 34), (stop, 34)], DARK, True)
    for path, fdti, frti, parts in rows:
        name, body = fs.wrap(path, 160, True), fs.wrap(parts, rea - 12)
        h = max(LH * len(body) + 12, LH * len(name) + 8, 44)
        s.text([f"检测 FDTI {fdti}"], x0 + det / 2, y + 26, "center", DARK)
        s.line([(x0, y + 32), (x0 + det, y + 32)], DARK, True)
        s.text([f"反应 FRTI {frti}"], x0 + det + rea / 2, y + 26, "center", DARK)
        s.line([(x0 + det, y + 32), (end, y + 32)], DARK, True)
        s.text(name, 10, y + 42 + h / 2 + LH * len(name) / 2)
        s.box(x0, y + 40, det, h, "检测和确认故障", "#CFE0F5", INK, False)
        s.box(x0 + det, y + 40, rea, h, "\n".join(body), "#FBDCC4", INK, False)
        s.box(end, y + 40, 100, h, "安全状态", "#CDEFCD", INK)
        y += 40 + h + 16
    s.link([(x0, 34), (x0, y)], NO, 1.5)
    s.link([(stop, 34), (stop, y)], NO, 1.5)
    s.text(["故障发生"], x0, y + 22, "center", NO)
    s.text(["不安全状态"], stop, y + 22, "center", NO)
    return s, stop + 60, y + 34


# ------------------------------------------------------------------ into the document
def body_of(lines: list[str], head: int) -> int:
    """The line after the text directly under the heading in line `head` (up to the next heading)."""
    fence = False
    for i in range(head + 1, len(lines)):
        fence ^= bool(FENCE.match(lines[i]))
        if not fence and re.match(r"#{1,6}\s", lines[i]):
            return i
    return len(lines)


def heading(lines: list[str], pattern: str, start: int = 0) -> int | None:
    fence = False
    for i, ln in enumerate(lines):
        fence ^= bool(FENCE.match(ln))
        if i >= start and not fence and re.match(r"#{1,6}\s", ln) and re.search(pattern, ln, re.I):
            return i
    return None


def show(sad: Path, name: str, head: int, folder: str, data, layout, redraw: bool, before: str = "") -> str:
    """Draw `name` and show it under the heading in line `head`: in the place of the PlantUML drawing there, before the
    table whose header matches `before`, or after the first paragraph."""
    lines, eol = fs.read_lines(sad)
    end, link = body_of(lines, head), f"{folder}/{name}.png"
    png = sad.parent / link
    mark = hashlib.sha1(json.dumps([name, data], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    shown = next((i for i in range(head, end) if f"]({link})" in lines[i]), None)
    if png.exists() and not fs.drawn_from(png):
        return f"{name}：同名的图不是脚本画的，保留"
    same = fs.drawn_from(png) == mark and png.with_suffix(".vsdx").is_file()
    if not same or redraw:
        scene, w, h = layout(data)
        png.parent.mkdir(parents=True, exist_ok=True)
        fs.draw_vsdx(scene, w, h, png.with_suffix(".vsdx"), name)
        fs.draw_png(scene, w, h, png, mark)
    if shown is None:
        block = None if before else fs.figure_in(lines, (head + 1, end))
        if block and not block[2]:
            lines[block[0]:block[1]] = [f"![{name}]({link})"]
        else:
            i = next((i for i in range(head + 1, end) if before and lines[i].startswith("|") and re.search(before, lines[i], re.I)), None)
            while i is not None and i > head + 1 and lines[i - 1].strip() == "":
                i -= 1
            if i is None:
                i = next((i for i in range(head + 1, end) if lines[i].strip()), head + 1)
                while i < end and lines[i].strip():
                    i += 1
            lines[i:i] = ["", f"![{name}]({link})"]
        sad.write_bytes("\n".join(lines).replace("\n", eol).encode("utf-8"))
    return f"{name}：{'没有变化' if same and not redraw else '已生成'}"


def run(sad: Path, kinds: list[str], images: str, redraw: bool) -> tuple[list[str], list[str]]:
    text = "\n".join(fs.read_lines(sad)[0])
    links = re.findall(r"!\[[^\]]*\]\(([^)]+)/[^)/]+\)", text)
    folder = images or (links[0] if links and "://" not in links[0] else "sad_images")
    done, failed = [], []

    def one(what, pattern, name, data, layout, before="", head=None):
        try:
            d = data()
            at = head() if head else heading(fs.read_lines(sad)[0], pattern)
            if at is None:
                raise Unable(f"没有「{what}」章节")
            done.append(show(sad, name, at, folder, d, layout, redraw, before))
        except Unable as e:
            failed.append(f"{name}：{e}")
    arch = r"分层架构|layered architecture"
    if "layers" in kinds:
        one("分层架构", arch, "软件分层架构图", lambda: model(text), draw_layers)
    if "rules" in kinds:
        one("分层架构", arch, "层间接口图", lambda: model(text), draw_rules, r"源层|\bfrom\b")
    if "memory" in kinds:
        one("内存映射", r"内存映射|memory map", "内存映射图", lambda: segments(text), draw_memory)
    if "timing" in kinds:
        one("故障处理", r"故障处理|failure handling", "故障检测和反应时间图", lambda: timing(text), draw_timing, r"FDTI")
    if "components" in kinds:
        try:
            m, svc = model(text), services(text)
        except Unable as e:
            return done, [*failed, f"组件外部服务图：{e}"]
        for cid in m["comps"]:
            def find(cid=cid):
                ls = fs.read_lines(sad)[0]
                return heading(ls, re.escape(cid) + r"\s*$", heading(ls, r"^#\s.*(软件组件|software components)") or 0)
            ls = text.split("\n")
            at = find()
            if at is None:
                failed.append(f"{m['names'].get(cid, cid)}：第 8 章没有这个组件的小节")
                continue
            at = heading(ls, re.escape(cid) + r"\s*$", heading(ls, r"^#\s.*(软件组件|software components)") or 0)
            level = len(ls[at]) - len(ls[at].lstrip("#"))
            stop = next((i for i in range(at + 1, len(ls)) if re.match(r"#{1,%d}\s" % level, ls[i])), len(ls))
            d = component_data(m, svc, cid, "\n".join(ls[at:stop]))
            one("软件组件", "", "组件_" + re.sub(r"[\\/:*?\"<>|\s]+", "_", d["name"]), lambda d=d: d, draw_component, head=find)
    return done, failed


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="按架构文档的表画分层图、层间接口图、组件外部服务图、内存映射图、故障时间图")
    ap.add_argument("sad", type=Path)
    ap.add_argument("--images", default="", help="图片目录（相对架构文档），默认用文档里已有的图片目录或 sad_images")
    ap.add_argument("--only", default=",".join(KINDS), help="只画其中几种：" + "、".join(KINDS))
    ap.add_argument("--redraw", action="store_true", help="数据没有变化也重画")
    a = ap.parse_args()
    kinds = [k.strip() for k in a.only.split(",") if k.strip()]
    if not a.sad.is_file() or set(kinds) - set(KINDS):
        print("找不到架构文档，或 --only 写错", file=sys.stderr)
        return 1
    try:
        done, failed = run(a.sad, kinds, a.images.strip("/"), a.redraw)
    except Unable as e:
        print(f"画不出图：{e}", file=sys.stderr)
        return 1
    new = [d for d in done if not d.endswith("没有变化")]
    print("\n".join(new or ["图和表一致，不用重画"]))
    for f in failed:
        print("没有画：" + f)
    return 0 if not failed else 2 if done else 1


if __name__ == "__main__":
    raise SystemExit(main())
