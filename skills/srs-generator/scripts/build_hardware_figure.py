#!/usr/bin/env python3
"""Draw 硬件环境图 (chapter 软/硬件环境) from the pin table of the HSI: the MCU and the hardware around it.

    python build_hardware_figure.py <srs.md> --hsi <HSI.xlsx or folder> [--hsi …] [--images <dir>] [--baseline <old srs>]
    python build_hardware_figure.py <srs.md> --hsi <HSI.xlsx> --list        # what was read, nothing is drawn

Writes 硬件环境图.png and an editable .vsdx and shows the PNG in the chapter. The MCU stands in the middle, the hardware of
the controller around it, what lies outside the controller at the edges; a line per pin with its net name, MCU pin,
peripheral and direction, the ECU pin where it leaves the controller. No software in it: that is 功能间接口图.
Names to use and connections the HSI does not have come from the chapter 硬件接口 of the trace list beside the SRS (hsi_pins.py).
A figure this script did not draw is never overwritten; with --baseline the SRS keeps showing it.
Exit code 0: drawn, up to date, or nothing to draw; 1: could not draw (the reason is printed).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hsi_pins  # noqa: E402
from figure_scene import (DARK, FS, GREEN, GREY, LH, LIGHT, Scene, Unable, place, read_lines, section_of, width,  # noqa: E402
                          wrap)

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

NAME = "硬件环境图"
SECTION = re.compile(r"软\s*/?\s*硬件环境|硬\s*/?\s*软件环境|hardware\s*/\s*software context", re.I)
ROW, GAP, MARGIN = 27, 16, 16
KINDS = ("ADC", "GPIO", "PWM", "UART", "LIN", "CAN", "SPI", "I2C", "SENT", "TOUCH", "DAC", "ETH", "ICU", "OCU")


def kind(r: dict) -> str:
    """The peripheral's kind; "" when the HSI only repeats the pin or the net."""
    per = re.sub(re.escape(r["net"]), "", r["per"], flags=re.I) if r["net"] else r["per"]
    return next((k for k in KINDS if re.search(rf"(?<![A-Z]){k}", per, re.I)), "")


def pin_label(r: dict, room: float) -> list[str]:
    more = " ".join(x for x in (r["pin"] if r["net"] else "", kind(r)) if x and x != r["net"])
    name = r["net"] or r["pin"]
    more = f"（{more}）" if more else ""
    return [name + more] if width(name + more) <= room else [*wrap(name, room), *(wrap(more, room) if more else [])]


def blocks(rows: list[dict]) -> tuple[list[list[dict]], list[str]]:
    """([the blocks that belong together], what is said in words). A block: {"name", "inner": in the controller,
    "pins": [to the MCU], "links": [(outside object, connection, way seen from the block)]}."""
    order = list(dict.fromkeys(x for r in rows for x in (r["hw"], r["peer"]) if x))
    mine = {h: [r for r in rows if r["hw"] == h and not r["peer"]] for h in order}
    inner = {h for h in order if any(not r["ecu"] for r in mine[h])}
    outer = {h for h in order if mine[h]} - inner
    links: dict[str, list] = {}
    notes = []
    for r in (r for r in rows if r["peer"]):
        a, b = r["hw"], r["peer"]                    # a -> b
        if a not in inner and b not in inner and r["ecu"]:       # neither has a pin of the MCU: the first one is outside
            (inner.add(a) if a in outer or b not in outer and mine[a] else inner.add(b))
        if (a in inner) == (b in inner) or not r["ecu"]:         # only what has an ECU pin leaves the controller
            what = r["net"] or r["ecu"]
            notes.append(f"{a} {'↔' if r['way'] == 'both' else '→'} {b}" + (f"（{what}）" if what else ""))
        elif a in inner:
            links.setdefault(a, []).append((b, r, "both" if r["way"] == "both" else "out"))
        else:
            links.setdefault(b, []).append((a, r, "both" if r["way"] == "both" else "in"))
    for h, v in links.items():
        names = list(dict.fromkeys(x[0] for x in v))
        v.sort(key=lambda x: names.index(x[0]))
    out = [{"name": h, "inner": h in inner, "pins": mine[h], "links": links.get(h, [])} for h in order if mine[h] or h in links]
    groups: list[list[dict]] = []                    # hardware with the same object outside next to each other
    for b in out:
        near = [g for g in groups if {x[0] for q in g for x in q["links"]} & {x[0] for x in b["links"]}]
        for g in near[1:]:
            near[0].extend(g)
            groups.remove(g)
        near[0].append(b) if near else groups.append([b])
    return groups, notes


def layout(rows: list[dict]) -> tuple[Scene, float, float]:
    s, (groups, notes) = Scene(), blocks(rows)
    room = 17 * FS
    for g in groups:
        for b in g:
            b["texts"] = [pin_label(r, room) for r in b["pins"]]
            b["heights"] = [ROW + LH * (len(t) - 1) for t in b["texts"]]
            b["ltexts"] = [wrap(" ".join(x for x in (r["ecu"], r["net"]) if x), 6 * FS) for _, r, _ in b["links"]]
            b["lheights"] = [ROW + LH * (len(t) - 1) for t in b["ltexts"]]
    names = [b["name"] for g in groups for b in g] + [x[0] for g in groups for b in g for x in b["links"]]
    box_w = max([96] + [min(width(n, True) + 16, 150) for n in names])
    title = lambda n: "\n".join(wrap(n, box_w - 12, True))  # noqa: E731
    tall = lambda n: LH * len(wrap(n, box_w - 12, True)) + 10  # noqa: E731
    for g in groups:
        for b in g:
            for k, (o, _, _) in enumerate(b["links"]):           # an object outside is as high as its name
                same = [i for i, x in enumerate(b["links"]) if x[0] == o]
                if k == same[0]:
                    b["lheights"][k] += max(0, tall(o) + 6 - sum(b["lheights"][i] for i in same))
            b["h"] = max(sum(b["heights"]) + 6, sum(b["lheights"]) + 6, tall(b["name"]))
    sides: list[list[dict]] = [[], []]
    size = [0.0, 0.0]
    for g in groups:                                 # in the HSI's order, each to the shorter side
        k = 0 if size[0] <= size[1] else 1
        sides[k] += g
        size[k] += sum(b["h"] + GAP for b in g)
    body = max(*size, 120) - GAP
    any_out = any(not b["inner"] or b["links"] for v in sides for b in v)
    inner_w = box_w if any(b["inner"] for v in sides for b in v) else 0
    pin_w = max([120] + [width(t) + 28 for v in sides for b in v for ts in b["texts"] for t in ts])
    ecu_w = max([64] + [width(t) + 24 for v in sides for b in v for ts in b["ltexts"] for t in ts]
                + [width(r["ecu"]) + 24 for v in sides for b in v if not b["inner"] for r in b["pins"]]) if any_out else 0
    mcu_w, pad, top = 96, 14, 78
    # distances from the outer edge of one side
    x_ecu = box_w if any_out else 0                  # where the outside objects end
    x_in = x_ecu + ecu_w + pad                       # the hardware in the controller
    x_pin = x_in + inner_w                           # the lines to the MCU
    reach = x_pin + pin_w
    use = [bool(sides[0]), bool(sides[1])]
    mcu_x = MARGIN + (reach if use[0] else pad)
    total = mcu_x + mcu_w + (reach if use[1] else pad) + MARGIN
    left_edge = MARGIN + (x_ecu + ecu_w if use[0] else 0)
    right_edge = total - MARGIN - (x_ecu + ecu_w if use[1] else 0)
    s.box(left_edge, 8, right_edge - left_edge, top + body + 16 - 8, "控制器", GREEN, "#1F3864", top=True)
    s.box(mcu_x, top - 26, mcu_w, body + 32, "MCU", DARK)
    for k, side in enumerate(sides):
        at = (lambda d: MARGIN + d) if k == 0 else (lambda d: total - MARGIN - d)  # noqa: E731

        def box(d, y, w, h, text, fill):
            s.box(min(at(d), at(d + w)), y, w, h, text, fill)

        def row(d0, d1, y, way, lines):              # `way` seen from d0: "out" = towards d1
            pts = [(at(d0), y), (at(d1), y)]
            s.line(pts if way != "in" else pts[::-1], both=way == "both")
            s.text(lines, (at(d0) + at(d1)) / 2, y - 2, "center")
        extra = (body - (sum(b["h"] + GAP for b in side) - GAP)) / max(1, len(side))
        y = top + max(0, extra) / 2
        for b in side:
            free = (b["h"] - 6 - sum(b["heights"])) / 2
            if b["inner"]:
                box(x_in, y, box_w, b["h"], title(b["name"]), LIGHT)
            else:
                box(0, y, box_w, b["h"], title(b["name"]), GREY)
            yy = y + free
            for r, t, rh in zip(b["pins"], b["texts"], b["heights"]):
                yy += rh
                way = {"in": "out", "out": "in"}.get(r["way"], "both")          # from the hardware to the MCU
                if b["inner"]:
                    row(x_pin, reach, yy, way, t)
                else:
                    pts = [(at(x_ecu), yy), (at(reach), yy)]
                    s.line(pts if way != "in" else pts[::-1], both=way == "both")
                    s.text([r["ecu"]], (at(x_ecu) + at(x_ecu + ecu_w)) / 2, yy - 2, "center")
                    s.text(t, (at(x_pin) + at(reach)) / 2, yy - 2, "center")
            free = (b["h"] - 6 - sum(b["lheights"])) / 2
            yy, first = y + free, 0
            for i, ((o, r, way), t, rh) in enumerate(zip(b["links"], b["ltexts"], b["lheights"])):
                if i == 0 or b["links"][i - 1][0] != o:
                    first = yy
                yy += rh
                row(x_in, x_ecu, yy, way, t)
                if i + 1 == len(b["links"]) or b["links"][i + 1][0] != o:
                    box(0, first + 4, box_w, yy - first, title(o), GREY)
            y += b["h"] + GAP + max(0, extra)
    y = top + body + 16 + 12
    if notes:
        lines = wrap("板内硬件之间：" + "；".join(dict.fromkeys(notes)), total - 2 * MARGIN)
        y += LH * len(lines) + 4
        s.text(lines, MARGIN, y)
    return s, total, y + MARGIN / 2


def update(srs: Path, hsi: list[str], images: str = "", keep: bool = False) -> str:
    if section_of(read_lines(srs)[0], SECTION) is None:
        return f"没有画{NAME}：SRS 里没有「软/硬件环境」章节"
    rows = hsi_pins.load(srs, hsi)["rows"]
    if not any(not r["peer"] for r in rows):
        return f"没有画{NAME}：" + ("HSI 里没有识别出引脚表，追溯清单里也没有「硬件接口」表" if hsi else "没有给 HSI")
    return place(srs, NAME, SECTION, "软/硬件环境 / Hardware and software context", "按HSI生成", "HSI", hsi_pins.fingerprint(rows),
                 lambda: layout(rows), images, keep)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("srs", type=Path)
    ap.add_argument("--hsi", action="append", default=[], help="HSI 文件（xlsx）或目录，可多次")
    ap.add_argument("--images", default="", help="图片目录（相对 SRS 所在目录）；默认用 SRS 里已有图片的目录，没有时 srs_images")
    ap.add_argument("--baseline", type=Path, help="修改已有的 SRS 时给：保留手工画的图")
    ap.add_argument("--list", action="store_true", help="只列出读到的连接和 HSI 里的矛盾，不画图")
    a = ap.parse_args(argv)
    try:
        if a.list:
            res = hsi_pins.load(a.srs, a.hsi)
            sign = {"in": "→", "out": "←", "both": "↔"}
            for r in res["rows"]:
                print(f"{r['hw']} {sign[r['way']]} {r['peer'] or 'MCU'} | {r['net']} | {r['pin']} | {r['per']} | {r['ecu']}")
            for x in res["unread"]:
                print(f"没有识别出引脚表：{x}")
            for x in res["bad"]:
                print(f"HSI 自身矛盾：{x}")
            return 0
        print(update(a.srs, a.hsi, a.images, a.baseline is not None))
    except ImportError as e:
        print(f"没有画{NAME}：缺少依赖（{e}），运行 python -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    except (Unable, OSError, UnicodeDecodeError) as e:
        print(f"没有画{NAME}：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
