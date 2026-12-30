#!/usr/bin/env python3
"""Draw 软件上下文图 (chapter 软件上下文图) from a JSON file and compare it with the chapter 软件外部接口.

    python build_context_figure.py --example                     # an example of the JSON file
    python build_context_figure.py <sad.md> --data <软件上下文图.json> [--images <dir>] [--redraw]
    python build_context_figure.py <sad.md> --data <软件上下文图.json> --check       # compare only, nothing is drawn

Writes 软件上下文图.png and an editable .vsdx and shows the PNG in the chapter. The software stands in the middle of the
MCU (dashed), other software of the MCU above it, the on-chip peripherals with their pins at the MCU's edges, the units
outside with every signal, below them the buses with the nodes and the messages each way.
A figure this script did not draw is never overwritten.
Exit code 0: drawn or up to date, and the same signals and pins as the interface tables; 1: could not draw;
2: figure and tables differ (listed under 待处理).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figure_scene import (BLUE, DARK, GREY, LH, LIGHT, TEAL, Scene, Unable, place, read_lines, section_of, width,  # noqa: E402
                          wrap)

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

NAME = "软件上下文图"
SECTION = re.compile(r"软件上下文|software context", re.I)
TABLES = re.compile(r"软件外部接口|software external interface", re.I)
MARGIN, INNER, ROW, WIRE, SHADE = 14, 56, 32, "#404040", "#EDEDED"

EXAMPLE = {
    "mcu": "MCU  <型号>",
    "software": {"name": "应用程序", "notes": ["<大小> KB", "<起始地址>～", "<结束地址>"]},
    "others": [{"name": "引导程序", "notes": ["<大小> KB", "<起始地址>～<结束地址>"],
                "in": ["重编程标志"], "out": ["跳转"]}],
    "pins": [
        {"unit": "电源输入电路", "peripheral": "ADC", "pin": "PA1", "signal": "POWER_AD", "dir": "in"},
        {"unit": "外部看门狗", "peripheral": "GPIO", "pin": "PA2", "signal": "WDT_SCK", "dir": "out"},
        {"unit": "开关模块", "peripheral": "UART1", "pin": "PB6", "signal": "TX1", "dir": "out", "frames": ["0x10、0x1E"]},
        {"unit": "开关模块", "peripheral": "UART1", "pin": "PB7", "signal": "RX1", "dir": "in", "frames": ["0x11 应答"]},
        {"unit": "CAN 收发器", "peripheral": "CAN", "pin": "PA3", "signal": "CAN_TX", "dir": "out"},
        {"unit": "CAN 收发器", "peripheral": "CAN", "pin": "PA4", "signal": "CAN_RX", "dir": "in"},
    ],
    "buses": [{"name": "整车 CAN FD 总线：仲裁段 500 kbit/s，数据段 2 Mbit/s", "via": "CAN 收发器", "wires": "CAN_H、CAN_L",
               "nodes": [{"name": "网关", "out": ["0x100 STATUS"], "in": ["0x200 COMMAND"]},
                         {"name": "诊断仪", "out": ["0x7A8"], "in": ["0x7A0"]}]}],
}


# ------------------------------------------------------------------ the data
def load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise Unable(f"{path.name} 不是有效的 JSON（{e}）")
    if not isinstance(d, dict) or not (d.get("software") or {}).get("name") or not d.get("pins"):
        raise Unable(f"{path.name} 缺少 software.name 或 pins（格式见 --example）")
    for n, r in enumerate(d["pins"], 1):
        lost = [k for k in ("unit", "peripheral", "signal") if not r.get(k)]
        if lost or r.get("dir") not in ("in", "out", "both"):
            raise Unable(f"pins 第 {n} 条缺少 {'、'.join(lost) or 'dir'}（dir 以软件为准：in / out / both）")
    units = {r["unit"] for r in d["pins"]}
    buses = d.setdefault("buses", [])
    if len(buses) > 2 or len({b.get("via") for b in buses}) < len(buses):
        raise Unable("最多画两条总线，每条经各自的收发器；其余的总线写进 pins 的 frames")
    for b in buses:
        if b.get("via") not in units:
            raise Unable(f"总线「{b.get('name', '')}」的 via 不是 pins 里的单元：{b.get('via')}")
        if not b.get("nodes"):
            raise Unable(f"总线「{b.get('name', '')}」没有 nodes")
    if len(d.setdefault("others", [])) > 2:
        raise Unable("others 最多两个")
    return d


def texts(d: dict) -> str:
    """Everything the figure says about interfaces."""
    out = [x for r in d["pins"] for x in (r["signal"], r.get("pin", ""), *r.get("frames", []))]
    return "\n".join(out + [x for b in d["buses"] for n in b["nodes"] for x in (*n.get("out", []), *n.get("in", []))])


NAME_IN = re.compile(r"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|[A-Z][A-Z0-9]{2,}|0x[0-9A-Fa-f]+")
PIN_IN = re.compile(r"\b(?:P|PT)[A-Z]\d+\b")


def _has(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) is not None


def compare(d: dict, lines: list[str]) -> list[str]:
    """What the figure and the interface tables do not have in common."""
    span = section_of(lines, TABLES)
    if span is None:
        return ["没有「软件外部接口」章节，图中的信号没有描述"]
    a, b = span
    level = next((len(m.group(1)) for m in [re.match(r"(#+)\s", lines[a - 1])] if m), 1)
    end = next((i for i in range(a, len(lines)) if (m := re.match(r"(#+)\s", lines[i])) and len(m.group(1)) <= level), len(lines))
    names, pins, cols = [], [], None
    for ln in lines[a:end]:
        if not ln.lstrip().startswith("|"):
            cols = None
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if cols is None:
            head = [x.lower() for x in c]
            cols = (next((i for i, x in enumerate(head) if re.search(r"信号|signal|接口|interface|报文|message", x)), 0),
                    next((i for i, x in enumerate(head) if re.search(r"引脚|管脚|\bpin\b", x)), None))
        elif not set("".join(c)) <= set("-: ") and not re.search(r"预留|不使用|未使用", ln):
            names += NAME_IN.findall(c[cols[0]]) if cols[0] < len(c) else []
            pins += PIN_IN.findall(c[cols[1]]) if cols[1] is not None and cols[1] < len(c) else []
    shown, said = texts(d), "\n".join(lines[a:end])
    if not names:
        return ["「软件外部接口」没有接口表，图中的信号没有描述"]
    lost = [x for x in dict.fromkeys(names + pins) if not _has(x, shown)]
    more = [x for x in dict.fromkeys(NAME_IN.findall(shown) + PIN_IN.findall(shown)) if not _has(x, said)]
    return ([f"「软件外部接口」有、图上没有：{'、'.join(lost)}"] if lost else []) + \
        ([f"图上有、「软件外部接口」没有：{'、'.join(more)}"] if more else [])


# ------------------------------------------------------------------ the layout
def title(name: str, room: float) -> list[str]:
    return [t for part in name.split("\n") for t in wrap(part, room, True)]


def runs(rows: list[dict], key: str) -> list[list[int]]:
    out: list[list[int]] = []
    for i, r in enumerate(rows):
        if out and rows[out[-1][-1]][key] == r[key]:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def sides(d: dict) -> list[list[dict]]:
    """The pins left and right, unit by unit in the order given: each unit to the shorter side unless it names one
    ("side"). The units the buses go through come last: the first at the right, the second at the left."""
    via = [b["via"] for b in d["buses"]]
    units = list(dict.fromkeys(r["unit"] for r in d["pins"]))
    out: list[list[dict]] = [[], []]
    tall = lambda v: sum(ROW + LH * len(r.get("frames", [])) for r in v)  # noqa: E731
    mine = {u: [r for r in d["pins"] if r["unit"] == u] for u in units}
    rest = {0: sum(tall(mine[u]) for u in via[1:]), 1: sum(tall(mine[u]) for u in via[:1])}
    for u in units:
        if u not in via:
            want = next((r["side"] for r in mine[u] if r.get("side") in ("left", "right")), "")
            k = {"left": 0, "right": 1}.get(want, 0 if tall(out[0]) + rest[0] <= tall(out[1]) + rest[1] else 1)
            out[k] += mine[u]
    for u, k in zip(via, (1, 0)):
        out[k] += mine[u]
    return out


def node_sizes(n: dict) -> tuple[float, float, float]:
    ow = max([width(t) for t in n.get("out", [])] or [0])
    iw = max([width(t) for t in n.get("in", [])] or [0])
    return ow, iw, max(ow + iw + 62, width(n["name"], True) + 34)


def layout(d: dict) -> tuple[Scene, float, float]:
    s, both = Scene(), sides(d)
    label = lambda r: [r["signal"], *r.get("frames", [])]  # noqa: E731
    allr = both[0] + both[1]
    unit_w = min(150, max(120, *(width(t, True) + 14 for r in allr for t in r["unit"].split("\n"))))
    wire_w = max(width(t) for r in allr for t in label(r)) + 26
    per_w = max(width(r.get("pin", "")) + width(r["peripheral"]) for r in allr) + 30
    soft = d["software"]
    core = [soft["name"], "", *soft.get("notes", [])]
    soft_w = max([140] + [width(t, True) + 18 for t in core])
    tops = [[o["name"], *o.get("notes", [])] for o in d["others"]]
    top_w = [max(width(t, True) for t in o) + 20 for o in tops]
    says_w = lambda o: max([0] + [width(t) for t in (*o.get("in", []), *o.get("out", []))])  # noqa: E731
    top_room = max([0] + [max(w, 2 * says_w(o) + 76) for o, w in zip(d["others"], top_w)]) + 16
    soft_w = max(soft_w, top_room * len(tops) - (2 * (per_w + INNER) - 24 if len(tops) == 1 else 0))
    total = 2 * (MARGIN + unit_w + wire_w + per_w + INNER) + soft_w
    need = [sum(node_sizes(n)[2] for n in b["nodes"]) for b in d["buses"]]
    shift = unit_w / 2 + 24 if len(need) == 2 else 0             # the second bus is reached past the first one
    if need:
        wide = max(v + (shift if i == 0 else 0) for i, v in enumerate(need)) + 2 * MARGIN
        wire_w += max(0, wide - total) / 2
        total = max(total, wide)
    edge, mid = MARGIN + unit_w + wire_w, total / 2
    says = max([0] + [max(len(o.get("in", [])), len(o.get("out", []))) for o in d["others"]])
    top_h = max([0] + [LH * len(o) + 10 for o in tops])
    start = 44 + (top_h + max(says * LH + 24, 40) if tops else 0)

    heights, gaps = [], []
    for side in both:
        h = [ROW + LH * len(r.get("frames", [])) for r in side]
        for q in runs(side, "unit"):                 # a unit is as high as its name
            h[q[0]] += max(0, LH * len(title(side[q[0]]["unit"], unit_w - 8)) + 8 - sum(h[i] for i in q))
        heights.append(h)
        gaps.append([0 if i == 0 or (r["unit"], r["peripheral"]) == (side[i - 1]["unit"], side[i - 1]["peripheral"]) else 14
                     for i, r in enumerate(side)])
    body = max([LH * len(core) + 20] + [sum(h) + sum(g) for h, g in zip(heights, gaps)])
    end = start + body + 18
    s.box(edge, 8, total - 2 * edge, end - 8, d.get("mcu", "MCU"), SHADE, "#000000", top=True, dashed=True)
    s.box(mid - soft_w / 2, start - 6, soft_w, body + 12, "\n".join(core), LIGHT)
    for n, (o, t, w) in enumerate(zip(d["others"], tops, top_w)):
        c = at = mid + (n - (len(tops) - 1) / 2) * soft_w / len(tops)
        s.box(c - w / 2, 38, w, top_h, "\n".join(t), DARK)
        for x, words, align, down in ((at - 22, o.get("in", []), "right", False), (at + 22, o.get("out", []), "left", True)):
            if words:                                # in: what the software gives to it, out: what comes back
                pts = [(x, 38 + top_h), (x, start - 6)]
                s.line(pts if down else pts[::-1], BLUE)
                s.text(words, x - 8 if align == "right" else x + 8, (38 + top_h + start - 6) / 2 + LH * len(words) / 2, align)
    bottom = {}
    for k, (side, h, g) in enumerate(zip(both, heights, gaps)):
        at = (lambda v: v) if k == 0 else (lambda v: total - v)  # noqa: E731
        near, far = ("left", "right") if k == 0 else ("right", "left")

        def box(v, y, w, hh, text, fill):
            s.box(min(at(v), at(v + w)), y, w, hh, text, fill)

        more = (body - sum(h) - sum(g)) / max(1, sum(1 for x in g if x))
        y, pos = start, []
        for hh, gg in zip(h, g):
            y += gg + (more if gg else 0)
            pos.append((y, y + hh))
            y += hh
        for q in runs(side, "unit"):
            a, b = pos[q[0]][0], pos[q[-1]][1]
            box(MARGIN, a + 2, unit_w, b - a, "\n".join(title(side[q[0]]["unit"], unit_w - 8)), GREY)
            bottom[side[q[0]]["unit"]] = (at(MARGIN + unit_w / 2), b + 2)
        for q in runs(side, "peripheral"):
            a, b = pos[q[0]][0], pos[q[-1]][1]
            box(edge, a + 2, per_w, b - a, "", TEAL)
            m = (a + b) / 2 + 2
            s.text([side[q[0]]["peripheral"]], at(edge + per_w - 8), m + LH / 2, far, "#FFFFFF")
            s.link([(at(edge + per_w), m), (at(mid - soft_w / 2), m)], WIRE)
        for r, (a, b) in zip(side, pos):
            y = b - 5
            pts = [(at(MARGIN + unit_w), y), (at(edge), y)]
            s.line(pts if r["dir"] != "out" else pts[::-1], BLUE, both=r["dir"] == "both")
            s.text(label(r), (pts[0][0] + pts[1][0]) / 2, y - 1, "center")
            if r.get("pin"):
                s.text([r["pin"]], at(edge + 6), y + 7, near, "#FFFFFF")
    y = end
    for i, (b, v) in enumerate(zip(d["buses"], need)):
        bus = y + 44
        left, right = MARGIN + (shift if i == 0 else 0), total - MARGIN
        x, low = bottom[b["via"]]
        s.link([(x, low), (x, bus)], WIRE)
        s.link([(left, bus), (right, bus)], WIRE, 4)
        s.text([b.get("name", "总线")], x + 8 if i else left + 4, bus - 4)
        if b.get("wires"):
            s.text([b["wires"]], x + (8 if i else -8), bus - (26 if i else 8), "left" if i else "right")
        deep = LH * max(len(n.get(w, [])) for n in b["nodes"] for w in ("out", "in")) + 16
        spare = (right - left - v) / len(b["nodes"])
        at_x = left
        for n in b["nodes"]:
            ow, iw, w = node_sizes(n)
            w += spare
            s.box(at_x + 6, bus + deep, w - 12, 36, n["name"], GREY)
            c = at_x + (w - ow - iw) / 2 + ow        # the lines between the two columns of messages
            for words, xx, align, up in ((n.get("out", []), c - 9, "right", False), (n.get("in", []), c + 9, "left", True)):
                if words:
                    pts = [(xx, bus), (xx, bus + deep)]
                    s.line(pts[::-1] if up else pts, BLUE)
                    s.text(words, xx + (6 if up else -6), bus + deep / 2 + LH * len(words) / 2, align)
            at_x += w
        y = bus + deep + 36
    y, x = y + 32, MARGIN
    for t, c in (("软件", LIGHT), ("片上外设与引脚", TEAL), ("外部单元", GREY)):
        s.box(x, y - 15, 22, 15, "", c)
        s.text([t], x + 28, y + 3)
        x += 58 + width(t)
    s.text(["箭头为信号方向；虚线框为 MCU"], x, y + 3)
    return s, total, y + 14


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("sad", type=Path, nargs="?")
    ap.add_argument("--data", type=Path, help="接口数据（JSON，格式见 --example）")
    ap.add_argument("--images", default="", help="图片目录（相对 SAD 所在目录）；默认用 SAD 里已有图片的目录，没有时 sad_images")
    ap.add_argument("--check", action="store_true", help="只和「软件外部接口」的表核对，不画图")
    ap.add_argument("--redraw", action="store_true", help="数据没有变化也重画")
    ap.add_argument("--example", action="store_true", help="输出接口数据的示例")
    a = ap.parse_args(argv)
    if a.example:
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=2))
        return 0
    if not a.sad or not a.data:
        ap.error("需要 <sad.md> 和 --data")
    try:
        d = load(a.data)
        lines = read_lines(a.sad)[0]
        if not a.check:
            if section_of(lines, SECTION) is None:
                raise Unable("SAD 里没有「软件上下文图」章节")
            images = a.images or ("" if re.search(r"!\[[^\]]*\]\((?!\w+://)[^)]+/[^)/]+\)", "\n".join(lines)) else "sad_images")
            mark = hashlib.sha1(json.dumps(d, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            print(place(a.sad, NAME, SECTION, "软件上下文图 / Software Context Diagram", "按接口数据生成", "接口数据", mark,
                        lambda: layout(d), images, redraw=a.redraw))
        todo = compare(d, lines)
    except ImportError as e:
        print(f"没有画{NAME}：缺少依赖（{e}），运行 python -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    except (Unable, OSError, UnicodeDecodeError) as e:
        print(f"没有画{NAME}：{e}", file=sys.stderr)
        return 1
    if todo:
        print("待处理：\n" + "\n".join(f"  - {x}" for x in todo))
        return 2
    print("图和「软件外部接口」的信号、引脚一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
