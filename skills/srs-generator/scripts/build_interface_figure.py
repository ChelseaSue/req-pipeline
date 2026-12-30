#!/usr/bin/env python3
"""Draw 功能间接口图 from the input / output tables of an SRS: figure and tables cannot differ.

    python build_interface_figure.py <srs.md> [--images <dir>] [--baseline <the SRS before the change>]

Reads every feature's 功能输入输出描述 (name, type, source, destination), writes 功能间接口图.png and an editable .vsdx into
the picture folder and shows the PNG in the 功能间接口 section. Left to right: external hardware, drivers, the features
that read and write pins, the other features, communication, the other side of the bus; right-angled lines, faults in
their own colour. Every line has its own lane and every label its own row, so nothing is written over.
A change goes into the tables, then the figure is drawn again: what was changed in the drawing by hand is lost.
A figure this script did not draw is never overwritten (the new one gets another name). With --baseline the SRS keeps such
a figure as long as its tables did not change.
Exit code 0: drawn, up to date, or nothing to draw (no such section, no tables); 1: could not draw (the reason is printed).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_srs_structure import feature_tables, fingerprint, interfaces, parties  # noqa: E402
from docx_builder import split_history, split_title  # noqa: E402
from figure_scene import (BLUE, FS, GREEN, GREY, INK, LH, LIGHT, ORANGE, TEAL, Scene, Unable, place,  # noqa: E402
                          read_lines, section_of, width, wrap)
from template_spec import parse_md  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

NAME = "功能间接口图"
SECTION = re.compile(r"功能间接口|interface between features", re.I)
FAULT = re.compile(r"故障|错误|异常|DTC|fault|error", re.I)
PIN_FEATURE = re.compile(r"(输入|输出|I/?O|MCU|端口|采集|驱动)\s*(管理|处理|采集|输出|输入)|^MCU", re.I)
COMM = re.compile(r"通信|通讯")
BUS = re.compile(r"\s*(CAN\s?FD|CANFD|CAN|LIN|UART|SENT|ETH)\b\s*(.*)", re.I)
PIN_ROW, PORT, LANE, GAP = 27, 16, 11, 26
MANY = 5                                         # an interface sent to this many features is a note, not lines


# ------------------------------------------------------------------ what the tables say
def ends(cell: str, feats) -> list[tuple[str, str]]:
    """[("feature", name) | ("bus", "CAN 0x237") | ("hw", name)] of a source / destination cell."""
    out, bus = [], ""
    for p in parties(cell, feats):
        if re.fullmatch(r"/|-|NA|N/A|无", p, re.I):
            continue
        m = BUS.match(p)
        if p in feats:
            out.append(("feature", p))
        elif m or (bus and re.match(r"0x", p, re.I)):
            bus = m.group(1).upper().replace(" ", "") if m else bus
            out.append(("bus", f"{bus} {(m.group(2) if m else p).strip()}".strip()))
        else:
            out.append(("hw", re.sub(r"^HW\b\s*[:：]?\s*", "", p) or "外部硬件"))
    return out


def model(feats: dict[str, dict]) -> dict:
    """{"pins": [(feature, pin, driver, "in"|"out", hardware)], "bus": {(feature, "in"|"out"): [message]},
    "links": {(from, to): [name]}, "notes": [(from, name, [to])]}"""
    pins, bus = [], {}
    for n, f in feats.items():
        for r in f["rows"]:
            src, dst = ends(r[-2], feats), ends(r[-1], feats)
            kind = re.sub(r"[_\s]*(input|output)$", "", r[1].strip(), flags=re.I)
            for way, far in (("in", src), ("out", dst)):
                for what, name in far:
                    if what == "hw" and (n, r[0].strip(), kind, way, name) not in pins:
                        pins.append((n, r[0].strip(), kind, way, name))
                    elif what == "bus":
                        ids = bus.setdefault((n, way), [])
                        ids += [] if name in ids else [name]
    by_name: dict[tuple[str, str], list[str]] = {}
    for a, b, x in interfaces(feats):
        by_name.setdefault((a, x), []).append(b)
    links, notes = {}, []
    for (a, x), to in by_name.items():
        if len(to) >= MANY:
            notes.append((a, x, to))
            continue
        for b in to:
            links.setdefault((a, b), []).append(x)
    return {"pins": pins, "bus": bus, "links": links, "notes": notes}


def messages(ids: list[str]) -> str:
    """「CAN 0x237、0x29F，UART 0x10」"""
    by: dict[str, list[str]] = {}
    for x in ids:
        kind, _, rest = x.partition(" ")
        by.setdefault(kind, []).append(rest)
    return "，".join(f"{k} {'、'.join(r for r in v if r)}".strip() for k, v in by.items())


def label(names: list[str], ids: list[str], room: float) -> list[str]:
    """What a line carries: message IDs all of them, interface names as many as fit in three lines."""
    head = wrap(messages(ids), room) if ids else []
    names = list(dict.fromkeys(names))
    for k in range(len(names), -1, -1):
        text = "，".join(names[:k]) + (f"{' ' if k else ''}等 {len(names)} 项" if k < len(names) else "")
        lines = wrap(text, room) if text else []
        if len(lines) <= 3 or k == 0:
            return head + lines
    return head


# ------------------------------------------------------------------ the drawing
def lanes(spans: list[tuple[float, float]]) -> list[int]:
    """A lane number for every vertical span; spans in one lane do not touch."""
    out, ends_ = [0] * len(spans), []
    for i in sorted(range(len(spans)), key=lambda k: (min(spans[k]), max(spans[k]))):
        lo, hi = min(spans[i]), max(spans[i])
        for k, e in enumerate(ends_):
            if lo > e + 8:
                break
        else:
            k = len(ends_)
            ends_.append(0)
        ends_[k], out[i] = hi, k
    return out


def layout(feats: dict[str, dict]) -> tuple[Scene, float, float]:
    m, s = model(feats), Scene()
    comm = max((n for n in feats if COMM.search(n)), key=lambda n: len(feats[n]["rows"]), default=None)
    with_pins = {p[0] for p in m["pins"]} - {comm}
    left = [n for n in feats if n != comm and n in with_pins and (PIN_FEATURE.search(n) or 2 * sum(
        1 for p in m["pins"] if p[0] == n) >= len(feats[n]["rows"]))]
    mid = [n for n in feats if n != comm and n not in left]
    bar = comm or ("总线" if m["bus"] else None)
    groups: dict[tuple, list] = {}               # (feature, driver, way) -> pins, one driver box each
    for p in m["pins"]:
        groups.setdefault((p[0], p[2], p[3]), []).append(p)
    for g, v in groups.items():                  # the pins of one piece of hardware next to each other
        order = list(dict.fromkeys(p[4] for p in v))
        groups[g] = sorted(v, key=lambda p: order.index(p[4]))

    # every line between two columns: (from, to, names, ids, colour)
    nets = []
    for (a, b), names in m["links"].items():
        for bad in (False, True):
            part = [x for x in names if bool(FAULT.search(x)) == bad]
            if part:
                nets.append([a, b, part, [], ORANGE if bad else BLUE])
    for (n, way), ids in m["bus"].items():
        if n == comm:
            continue
        a, b = (bar, n) if way == "in" else (n, bar)
        old = next((x for x in nets if x[:2] == [a, b] and x[4] == BLUE), None)
        if old:
            old[3] = ids
        else:
            nets.append([a, b, [], ids, BLUE])

    a_w, b_w, c_w, room = 88, 118, 60, 9.5 * FS     # narrow and tall: a page is
    driver = lambda g: f"{g[1]} {'输入' if g[2] == 'in' else '输出'}".strip()  # noqa: E731
    drv_w = max([84] + [width(driver(g), True) + 14 for g in groups])
    hw_w = max([80] + [min(width(p[4], True) + 14, 116) for p in m["pins"]])
    hw_text = lambda t: wrap(t, hw_w - 12, True)  # noqa: E731
    pin_text = lambda p: wrap(p[1], 10 * FS)  # noqa: E731
    pin_w = {far: max([90] + [width(t) + 30 for p in m["pins"] if (p[0] == comm) == far for t in pin_text(p)]) for far in (False, True)}
    row_h: dict[tuple, list[float]] = {}         # a row per pin, as high as its name and its hardware need
    for g, v in groups.items():
        row_h[g] = [PIN_ROW + LH * (len(pin_text(p)) - 1) for p in v]
        for name in dict.fromkeys(p[4] for p in v):
            at = [k for k, p in enumerate(v) if p[4] == name]
            row_h[g][at[0]] += max(0, LH * len(hw_text(name)) + 8 - sum(row_h[g][k] for k in at))
    tall_g = lambda g: sum(row_h[g])  # noqa: E731

    # rows: the ports of each box, top to bottom -- {box: [[height, net index, which end], …]}
    side: dict[tuple[str, str], list] = {}
    names_of = {i: label(x[2], x[3], room) for i, x in enumerate(nets)}
    tall = lambda i: LH * len(names_of[i]) + 9  # noqa: E731
    top_rows, ch1, ch2, straight = [], [], [], []
    for i, (a, b, *_rest) in enumerate(nets):
        if a in left and b in left:
            side.setdefault((a, "r"), []).append([PORT, i, 0])
            side.setdefault((b, "r"), []).append([tall(i), i, 1])
            ch1.append(i)
        elif bar in (a, b) and (a in left or b in left):
            side.setdefault((a if a in left else b, "r"), []).append([PORT, i, 0 if a in left else 1])
            top_rows.append(i)
            ch1.append(i)
        elif bar in (a, b):
            side.setdefault((b if a == bar else a, "r"), []).append([tall(i), i, 1 if a == bar else 0])
            straight.append(i)
        elif a in mid and b in mid:
            side.setdefault((a, "r"), []).append([PORT, i, 0])
            side.setdefault((b, "r"), []).append([tall(i), i, 1])
            ch2.append(i)
        else:                                    # between the pin features and the others: named at the other one
            for n, e in ((a, 0), (b, 1)):
                side.setdefault((n, "l" if n in mid else "r"), []).append([tall(i) if n in mid else PORT, i, e])
            ch1.append(i)
    low = [g for g in groups if g[0] in mid]     # pins of the other features: rows below the pin features
    for g in low:
        i = len(nets)
        nets.append([g[0], "", [], [], ORANGE if FAULT.search(g[1]) else BLUE])
        names_of[i] = wrap(f"{g[1]} {'输入' if g[2] == 'in' else '输出'}", room)
        side.setdefault((g[0], "l"), []).append([tall(i), i, ("low", g)])
        ch1.append(i)

    # heights
    pad = 10
    pins_h = lambda n: sum(tall_g(g) + 8 for g in groups if g[0] == n)  # noqa: E731
    ports_h = lambda n, w: sum(r[0] for r in side.get((n, w), []))  # noqa: E731
    h = {n: max(64, pins_h(n) + 6, ports_h(n, "l") + 2 * pad, ports_h(n, "r") + 2 * pad) for n in left + mid}
    top = 74 + sum(tall(i) for i in top_rows) + (12 if top_rows else 0)
    low_h = sum(tall_g(g) + 10 for g in low)
    right_h = sum(tall_g(g) + 14 for g in groups if g[0] == comm)
    left_h = sum(h[n] + GAP for n in left) + low_h
    mid_h = sum(h[n] + GAP for n in mid)
    body = max(left_h, mid_h, right_h, 200)
    gap_a = GAP + max(0, body - left_h) / max(1, len(left))
    gap_b = GAP + max(0, body - mid_h) / max(1, len(mid))
    y0: dict[str, float] = {}
    y = top
    for n in left:
        y0[n] = y
        y += h[n] + gap_a
    low_y = body + top - low_h
    y = top
    for n in mid:
        y0[n] = y
        y += h[n] + gap_b
    bottom = top + body

    # the ports, in the order of where their lines go (fewer crossings)
    port: dict[tuple[int, int], float] = {}
    centre = lambda n: y0[n] + h[n] / 2 if n in y0 else top - 1  # noqa: E731
    taken = []
    for (n, w), rows in sorted(side.items(), key=lambda t: t[0][0] in left):    # `mid` first, then `left` around it
        far = lambda r: bottom + 1 if isinstance(r[2], tuple) else centre(nets[r[1]][1 - r[2]])  # noqa: E731
        rows.sort(key=far)
        free = (h[n] - 2 * pad - sum(r[0] for r in rows)) / (len(rows) + 1)
        at = y0[n] + pad + free
        for size, i, e in rows:
            at += size
            yy = at - 3
            if n in left:
                while any(abs(yy - t) < 4 for t in taken):
                    yy -= 4
            elif w == "l":
                taken.append(yy)
            port[i, 0 if isinstance(e, tuple) else e] = yy
            at += free

    # columns
    margin = 16
    spans = []
    tops: dict[int, float] = {}
    y = 74.0
    for i in top_rows:
        y += tall(i)
        tops[i] = y - 3
    lows: dict[tuple, float] = {}
    y = low_y
    for g in low:
        mid_y = y + tall_g(g) / 2                # anywhere on the driver box, but not at the height of a port
        lows[g] = next((mid_y + k for k in (0, 5, -5, 9, -9) if all(abs(mid_y + k - t) >= 4 for t in taken)), mid_y)
        y += tall_g(g) + 10
    low_of = {i: e[1] for rows in side.values() for _, i, e in rows if isinstance(e, tuple)}
    for i in ch1:
        if i in low_of:
            spans.append((lows[low_of[i]], port[i, 0]))
        elif i in tops:
            spans.append((tops[i], port[i, 0] if (i, 0) in port else port[i, 1]))
        else:
            spans.append((port[i, 0], port[i, 1]))
    lane1, lane2 = lanes(spans), lanes([(port[i, 0], port[i, 1]) for i in ch2])
    need = lambda idx: max([0] + [width(t) + 16 for i in idx for t in names_of[i]])  # noqa: E731
    both_left = [i for i in ch1 if i not in low_of and nets[i][0] in left and nets[i][1] in left]
    x_drv = margin + hw_w + pin_w[False] if set(groups) - {g for g in groups if g[0] == comm} else margin + 12
    x_a = x_drv + (drv_w + 30 if x_drv > margin + 12 else 0)
    x_l1 = x_a + (a_w if left else 0) + need(both_left) + 14
    x_b = x_l1 + LANE * (max(lane1, default=0) + 1) + need(i for i in ch1 if i not in both_left and i not in tops)
    x_l2 = x_b + max((b_w if mid else 0) + need(ch2 + straight) + 14, need(top_rows))
    x_c = x_l2 + LANE * (max(lane2, default=0) + 1) + 10
    comm_groups = [g for g in groups if g[0] == comm]
    x_d2 = x_c + (c_w if bar else 0) + 34
    x_end = x_d2 + (drv_w + pin_w[True] + hw_w if comm_groups else -22)
    mcu_r = (x_d2 + drv_w + 12) if comm_groups else x_c + (c_w + 12 if comm else -4)
    if bar and not comm:
        x_end = max(x_end, x_c + c_w)

    # frame, headings, boxes
    s.box(x_drv - 12, 8, mcu_r - x_drv + 12, bottom - 8 + 14, "MCU", GREEN, "#1F3864", top=True)
    if left:
        for n in left:
            s.box(x_a, y0[n], a_w, h[n], n, LIGHT)
    for n in mid:
        s.box(x_b, y0[n], b_w, h[n], n, LIGHT)
    if bar:
        s.box(x_c, 60, c_w, bottom - 60, bar, LIGHT if comm else GREY)

    def pin_group(g, y, x_driver, x_pin, x_hw, flip) -> float:
        """The pins of one driver: hardware boxes, a line per pin, the driver box. Returns the driver's middle."""
        rows, hs, k = groups[g], row_h[g], 0
        s.box(x_driver, y + 3, drv_w, sum(hs) - 2, driver(g), TEAL)
        while k < len(rows):
            j = k
            while j < len(rows) and rows[j][4] == rows[k][4]:
                j += 1
            s.box(x_hw, y + sum(hs[:k]) + 3, hw_w, sum(hs[k:j]) - 2, "\n".join(hw_text(rows[k][4])), GREY)
            k = j
        a, b = x_pin, x_pin + pin_w[flip]
        for k, p in enumerate(rows):
            yy = y + sum(hs[:k + 1]) - 4
            to_driver = (g[2] == "in")
            pts = [(a, yy), (b, yy)] if to_driver != flip else [(b, yy), (a, yy)]
            s.line(pts)
            s.text(pin_text(p), (a + b) / 2, yy - 2, "center")
        return y + sum(hs) / 2

    for n in left:
        y = y0[n] + max(3, (h[n] - pins_h(n)) / 2)
        for g in [g for g in groups if g[0] == n]:
            c = pin_group(g, y, x_drv, margin + hw_w, margin, False)
            pts = [(x_drv + drv_w, c), (x_a, c)]
            s.line(pts if g[2] == "in" else pts[::-1])
            y += tall_g(g) + 8
    y = low_y
    for g in low:
        pin_group(g, y, x_drv, margin + hw_w, margin, False)
        y += tall_g(g) + 10
    y = 74
    for g in comm_groups:
        c = pin_group(g, y, x_d2, x_d2 + drv_w, x_d2 + drv_w + pin_w[True], True)
        pts = [(x_d2, c), (x_c + c_w, c)]
        s.line(pts if g[2] == "in" else pts[::-1])
        y += tall_g(g) + 14

    # lines between the columns
    for i, k in zip(ch1, lane1):
        a, b, _, _, colour = nets[i]
        x = x_l1 + LANE * k
        if i in low_of:
            g = low_of[i]
            pts = [(x_drv + drv_w, lows[g]), (x, lows[g]), (x, port[i, 0]), (x_b, port[i, 0])]
            s.line(pts if g[2] == "in" else pts[::-1], colour)
            s.text(names_of[i], x_b - 7, port[i, 0] - 2, "right", colour if colour == ORANGE else INK)
            continue
        if i in tops:
            e = 0 if (i, 0) in port else 1
            pts = [(x_a + a_w, port[i, e]), (x, port[i, e]), (x, tops[i]), (x_c, tops[i])]
            s.line(pts if e == 0 else pts[::-1], colour)
            s.text(names_of[i], x_b, tops[i] - 2, "left", colour if colour == ORANGE else INK)
            continue
        xa, xb = (x_a + a_w if a in left else x_b), (x_a + a_w if b in left else x_b)
        s.line([(xa, port[i, 0]), (x, port[i, 0]), (x, port[i, 1]), (xb, port[i, 1])], colour)
        ink = colour if colour == ORANGE else INK
        if i in both_left:
            s.text(names_of[i], x_a + a_w + 7, port[i, 1] - 2, "left", ink)
        else:
            s.text(names_of[i], x_b - 7, port[i, 0 if a in mid else 1] - 2, "right", ink)
    for i, k in zip(ch2, lane2):
        x, r = x_l2 + LANE * k, x_b + b_w
        s.line([(r, port[i, 0]), (x, port[i, 0]), (x, port[i, 1]), (r, port[i, 1])], nets[i][4])
        s.text(names_of[i], r + 7, port[i, 1] - 2, "left", ORANGE if nets[i][4] == ORANGE else INK)
    for i in straight:
        e = 1 if nets[i][0] == bar else 0
        pts = [(x_b + b_w, port[i, e]), (x_c, port[i, e])]
        s.line(pts if e == 0 else pts[::-1], nets[i][4])
        s.text(names_of[i], x_b + b_w + 7, port[i, e] - 2, "left", ORANGE if nets[i][4] == ORANGE else INK)

    # what is said in words
    total_w = x_end + margin
    y = bottom + 14 + LH + 12
    x = margin
    outside = ["外部硬件"] if any("flash" not in p[4].lower() for p in m["pins"]) else []
    outside += ["片内 Flash"] if any("flash" in p[4].lower() for p in m["pins"]) else []
    outside += ["总线"] if bar and not comm else []
    fills, inks = {b[5] for b in s.boxes}, {ln[1] for ln in s.lines}
    for colour, what, wide in ((GREY, " / ".join(outside), 30), (TEAL, "引脚 / 外设类型", 30), (LIGHT, "功能模块", 30),
                               (BLUE, "数据 / 控制", 60), (ORANGE, "故障信息", 60)):
        if colour not in (fills if wide == 30 else inks):
            continue
        if x > margin and x + wide + 8 + width(what) > total_w - margin:
            x, y = margin, y + LH + 4
        if wide == 30:
            s.box(x, y - 14, wide, 14, "", colour)
        else:
            s.line([(x, y - 7), (x + wide, y - 7)], colour)
        s.text([what], x + wide + 8, y)
        x += wide + 8 + width(what) + 32
    used = {i for (n, _), ids in m["bus"].items() if n != comm for i in ids}
    notes = [f"{a} 发给 {'、'.join(to)}：{x}" for a, x, to in m["notes"]]
    for way, what in (("in", "接收"), ("out", "发送")):
        rest = [i for i in m["bus"].get((comm, way), []) if i not in used]
        if rest:
            notes.append(f"{comm} 另{what}：{messages(rest)}")
    for n in notes:
        lines = wrap(n, total_w - 2 * margin)
        y += LH * len(lines) + 4
        s.text(lines, margin, y)
    return s, total_w, y + margin


# ------------------------------------------------------------------ into the document
def tables(text: str) -> dict[str, dict]:
    return feature_tables(parse_md(split_history(split_title(text)[1])[1])[1])


def update(srs: Path, images: str = "", baseline: Path | None = None, redraw: bool = False) -> str:
    """Draw the figure if it has to be drawn; what was done, in one line."""
    lines, _ = read_lines(srs)
    feats = {n: f for n, f in tables("\n".join(lines)).items() if f["rows"]}
    if section_of(lines, SECTION) is None or not feats:
        return f"没有画{NAME}：" + ("没有读到输入输出表" if section_of(lines, SECTION) else "SRS 里没有「功能间接口」章节")
    mark = fingerprint(feats)
    same = baseline is not None and fingerprint(
        {n: f for n, f in tables("\n".join(read_lines(baseline)[0])).items() if f["rows"]}) == mark
    return place(srs, NAME, SECTION, "功能间接口 / Interface between features", "按表生成", "输入输出表", mark,
                 lambda: layout(feats), images, keep=same, redraw=redraw)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("srs", type=Path)
    ap.add_argument("--images", default="", help="图片目录（相对 SRS 所在目录）；默认用 SRS 里已有图片的目录，没有时 srs_images")
    ap.add_argument("--baseline", type=Path, help="改动前的 SRS：输入输出表没变时保留手工画的图")
    ap.add_argument("--redraw", action="store_true", help="表没变也重画（换成脚本现在的画法）；不影响手工画的图")
    a = ap.parse_args(argv)
    try:
        print(update(a.srs, a.images, a.baseline, a.redraw))
    except ImportError as e:
        print(f"没有画功能间接口图：缺少 Pillow（{e}），运行 python -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    except (Unable, OSError, UnicodeDecodeError) as e:
        print(f"没有画功能间接口图：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
