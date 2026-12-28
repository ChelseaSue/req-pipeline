"""The interface figure drawn in Visio: its texts, and which boxes its lines connect, read from the coordinates in the
.vsdx (a line drawn by a script is seldom glued to the boxes, so <Connects> says nothing).

A line that starts on another line of the same colour belongs to it (a branch of a bus); a line end with an arrow is
where the data goes. A box inside a feature's box (「Flash 驱动」 inside 「MCU管理」) stands for that feature.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

UNREADABLE = (OSError, ValueError, zipfile.BadZipFile, ET.ParseError)      # a damaged .vsdx
NEAR = 0.03                                      # inches: what counts as touching


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1]


def _kids(e, name):
    return [x for x in e if _tag(x) == name]


def _num(cells: dict, key: str) -> float:
    try:
        return float(cells.get(key) or 0)
    except ValueError:
        return 0.0


def _path(shape, c: dict, dx: float, dy: float) -> list[tuple[float, float]]:
    """The points of a line on the page: its geometry, with the ends taken from BeginX … EndY."""
    a, pts = _num(c, "Angle"), []
    for sec in _kids(shape, "Section"):
        if sec.get("N") != "Geometry":
            continue
        for row in _kids(sec, "Row"):
            v = {x.get("N"): x.get("V") or "" for x in _kids(row, "Cell")}
            local = []
            m = re.match(r"POLYLINE\((.*)\)", v.get("A", ""))
            if m:                                # xType, yType, x1, y1 …; type 0: a fraction of the width / height
                k = [float(x) for x in m.group(1).split(",")]
                local = [(x * (1 if k[0] else _num(c, "Width")), y * (1 if k[1] else _num(c, "Height")))
                         for x, y in zip(k[2::2], k[3::2])]
            for x, y in [*local, (_num(v, "X"), _num(v, "Y"))]:
                x, y = x - _num(c, "LocPinX"), y - _num(c, "LocPinY")
                pts.append((dx + _num(c, "PinX") + x * math.cos(a) - y * math.sin(a),
                            dy + _num(c, "PinY") + x * math.sin(a) + y * math.cos(a)))
    ends = [(dx + _num(c, "BeginX"), dy + _num(c, "BeginY")), (dx + _num(c, "EndX"), dy + _num(c, "EndY"))]
    return [ends[0], *pts[1:-1], ends[1]]


def _walk(e, dx: float, dy: float, boxes: list, lines: list) -> None:
    for s in _kids(e, "Shape"):
        c = {x.get("N"): x.get("V") for x in _kids(s, "Cell")}
        if c.get("BeginX") is not None:
            lines.append((_path(s, c, dx, dy), (c.get("BeginArrow") or "0") != "0", (c.get("EndArrow") or "0") != "0",
                          c.get("LineColor")))
            continue
        x, y = dx + _num(c, "PinX") - _num(c, "LocPinX"), dy + _num(c, "PinY") - _num(c, "LocPinY")
        text = re.sub(r"\s+", "", "".join("".join(t.itertext()) for t in _kids(s, "Text")))
        if _num(c, "Width") and _num(c, "Height"):
            boxes.append((text, x, y, x + _num(c, "Width"), y + _num(c, "Height")))
        for sub in _kids(s, "Shapes"):           # a group: its shapes are placed in its own coordinates
            _walk(sub, x, y, boxes, lines)


def read(path: Path) -> tuple[str, list, list]:
    """(texts one per line, boxes [(text, left, bottom, right, top)], lines [(points, arrow at start, at end, colour)])"""
    texts, boxes, lines = [], [], []
    with zipfile.ZipFile(path) as z:
        for n in sorted(n for n in z.namelist() if re.fullmatch(r"visio/pages/page\d+\.xml", n)):
            root = ET.fromstring(z.read(n))
            texts += ["".join(e.itertext()) for e in root.iter() if _tag(e) == "Text"]
            for shapes in [root] if _tag(root) == "Shapes" else _kids(root, "Shapes"):
                _walk(shapes, 0.0, 0.0, boxes, lines)
    return "\n".join(texts), boxes, lines


def _on(p, pts) -> bool:
    return any(min(a[0], b[0]) - NEAR <= p[0] <= max(a[0], b[0]) + NEAR
               and min(a[1], b[1]) - NEAR <= p[1] <= max(a[1], b[1]) + NEAR for a, b in zip(pts, pts[1:]))


def connections(boxes: list, lines: list, names: list[str]) -> tuple[set, set] | None:
    """({(from, to)} between the features `names`, features whose box holds other boxes); None when the drawing has no
    lines or not a box for every feature."""
    label = lambda t: next((n for n in sorted(names, key=len, reverse=True)  # noqa: E731
                            if re.sub("^功能", "", t).startswith(n)), None)
    rects = [(n, *b[1:]) for b in boxes for n in [label(b[0])] if n]
    if not lines or {r[0] for r in rects} != set(names):
        return None

    def at(p):
        hit = [((r[3] - r[1]) * (r[4] - r[2]), r[0]) for r in rects
               if r[1] - NEAR <= p[0] <= r[3] + NEAR and r[2] - NEAR <= p[1] <= r[4] + NEAR]
        return min(hit)[1] if hit else None

    group = list(range(len(lines)))

    def find(i):
        while group[i] != i:
            i = group[i]
        return i
    for i, (pts, a0, a1, colour) in enumerate(lines):
        for p, arrow in ((pts[0], a0), (pts[-1], a1)):
            if arrow or at(p):                   # an end at a box is a connection, not a branch
                continue
            for j, other in enumerate(lines):
                if i != j and other[3] == colour and _on(p, other[0]):
                    group[find(i)] = find(j)
    nets: dict[int, tuple[set, set]] = {}
    for i, (pts, a0, a1, _) in enumerate(lines):
        src, dst = nets.setdefault(find(i), (set(), set()))
        for p, arrow, other in ((pts[0], a0, a1), (pts[-1], a1, a0)):
            n = at(p)
            if n:
                (dst if arrow else src).add(n)
                if arrow and other:              # arrows at both ends: both ways
                    src.add(n)
    holds = {r[0] for r in rects for b in boxes
             if b[0] and label(b[0]) != r[0] and r[1] - NEAR <= b[1] and b[3] <= r[3] + NEAR
             and r[2] - NEAR <= b[2] and b[4] <= r[4] + NEAR}
    return {(a, b) for src, dst in nets.values() for a in src for b in dst if a != b}, holds
