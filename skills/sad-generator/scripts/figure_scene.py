"""What the figures drawn by scripts share (build_interface_figure.py, build_hardware_figure.py of srs-generator,
build_context_figure.py, build_sad_figures.py of sad-generator; the file is the same in both skills): text that is measured and
wrapped, a scene of boxes, lines and texts, written as PNG and as an editable Visio drawing, and its place in the SRS.
The PNG carries a fingerprint of the data it was drawn from (`drawn_from`)."""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Callable
from xml.sax.saxutils import escape

BLUE, ORANGE, INK, FRAME = "#2F75B5", "#C55A11", "#000000", "#3B5B92"
GREY, DARK, LIGHT, GREEN, TEAL = "#7F7F7F", "#1F4E79", "#2F5597", "#E2F0D9", "#2E7D7A"
FS, LH = 16, 20                                  # font size and line height (px, 96 to the inch)
SCALE = 2


class Unable(Exception):
    pass


# ------------------------------------------------------------------ text
_FONTS: dict = {}


def font(size: int, bold: bool = False):
    from PIL import ImageFont
    if (size, bold) not in _FONTS:
        names = (["msyhbd.ttc", "simhei.ttf"] if bold else []) + ["msyh.ttc", "simhei.ttf", "simsun.ttc", "NotoSansCJK-Regular.ttc",
                 "NotoSansCJKsc-Regular.otf", "wqy-microhei.ttc", "wqy-zenhei.ttc", "PingFang.ttc"]
        roots = ["", "/usr/share/fonts/opentype/noto/", "/usr/share/fonts/noto-cjk/", "/usr/share/fonts/truetype/wqy/",
                 "/System/Library/Fonts/"]
        for f in (r + n for n in names for r in roots):
            try:
                _FONTS[size, bold] = ImageFont.truetype(f, size)
                break
            except OSError:
                continue
        else:
            raise Unable("没有找到中文字体（微软雅黑、黑体、Noto Sans CJK 或文泉驿），画不出图")
    return _FONTS[size, bold]


def width(s: str, bold: bool = False) -> float:
    return font(FS, bold).getlength(s)


def wrap(text: str, room: float, bold: bool = False) -> list[str]:
    """Lines no wider than `room`, broken after a separator or a CJK character, never inside a name or an ID."""
    out, line = [], ""
    for piece in re.findall(r"[A-Za-z0-9_./+\-]+[，、；）)]*|\s+|[^A-Za-z0-9_./+\-\s][，、；）)]*", text):
        if line and width(line + piece.rstrip(), bold) > room:
            out.append(line.rstrip())
            line = piece.lstrip()
        else:
            line += piece
    return [x for x in [*out, line.rstrip()] if x] or [""]


# ------------------------------------------------------------------ the drawing
class Scene:
    def __init__(self):
        self.boxes, self.lines, self.texts, self.double = [], [], [], set()
        self.dashed, self.plain = set(), {}          # boxes with a dashed frame; lines without arrows {number: width}
        self.dots = []

    def box(self, x, y, w, h, text="", fill="#FFFFFF", ink="#FFFFFF", bold=True, top=False, dashed=False):
        if dashed:
            self.dashed.add(len(self.boxes))
        self.boxes.append((x, y, w, h, text, fill, ink, bold, top))

    def line(self, pts, colour=BLUE, both=False):
        """An arrow at the last point; both: at the first one too."""
        clean = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
        self.lines.append((clean, colour))
        if both:
            self.double.add(len(self.lines) - 1)

    def link(self, pts, colour=INK, weight=1.5):
        """A line without arrows."""
        self.line(pts, colour)
        self.plain[len(self.lines) - 1] = weight

    def dot(self, x, y, r=6, fill="#FFFFFF"):
        """A circle around (x, y)."""
        self.dots.append((x, y, r, fill))

    def text(self, lines, x, bottom, align="left", colour=INK):
        self.texts.append((lines, x, bottom, align, colour))


# ------------------------------------------------------------------ the two files
def draw_png(s: Scene, w: float, h: float, path: Path, mark: str) -> None:
    from PIL import Image, ImageDraw, PngImagePlugin
    k = SCALE
    im = Image.new("RGB", (round(w * k), round(h * k)), "white")
    d = ImageDraw.Draw(im)

    def put(lines, x, bottom, align, colour, bold):
        for j, t in enumerate(reversed(lines)):
            f = font(FS * k, bold)
            tw = f.getlength(t)
            left = x * k - (tw / 2 if align == "center" else tw if align == "right" else 0)
            d.text((left, (bottom - LH * j - 4) * k), t, fill=colour, font=f, anchor="ls")
    for n, (x, y, bw, bh, text, fill, ink, bold, top) in enumerate(s.boxes):
        d.rectangle([x * k, y * k, (x + bw) * k, (y + bh) * k], fill=fill, outline=None if n in s.dashed else FRAME, width=k)
        if n in s.dashed:
            for a in range(0, round(bw), 12):
                for yy in (y, y + bh):
                    d.line([((x + a) * k, yy * k), (min(x + a + 7, x + bw) * k, yy * k)], fill=FRAME, width=k)
            for a in range(0, round(bh), 12):
                for xx in (x, x + bw):
                    d.line([(xx * k, (y + a) * k), (xx * k, min(y + a + 7, y + bh) * k)], fill=FRAME, width=k)
        lines = text.split("\n") if "\n" in text else wrap(text, bw - 8, bold)
        end = y + LH * len(lines) + 6 if top else y + bh / 2 + LH * len(lines) / 2 + 1
        if text:
            put(lines, x + bw / 2, end, "center", ink, bold)
    for n, (pts, colour) in enumerate(s.lines):
        d.line([(x * k, y * k) for x, y in pts], fill=colour, width=round(s.plain.get(n, 1.5) * k))
        if n in s.plain:
            continue
        for (x0, y0), (x1, y1) in [(pts[-2], pts[-1])] + ([(pts[1], pts[0])] if n in s.double else []):
            dx, dy = (x1 > x0) - (x1 < x0), (y1 > y0) - (y1 < y0)
            d.polygon([(x1 * k, y1 * k), ((x1 - 9 * dx - 4.5 * dy) * k, (y1 - 9 * dy - 4.5 * dx) * k),
                       ((x1 - 9 * dx + 4.5 * dy) * k, (y1 - 9 * dy + 4.5 * dx) * k)], fill=colour)
    for x, y, r, fill in s.dots:
        d.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=fill, outline=FRAME, width=round(1.5 * k))
    for lines, x, bottom, align, colour in s.texts:
        put(lines, x, bottom, align, colour, False)
    info = PngImagePlugin.PngInfo()
    info.add_text("srs-io-tables", mark)
    im.save(path, pnginfo=info, dpi=(96 * k, 96 * k))


def drawn_from(png: Path) -> str:
    """The fingerprint of the data in a PNG these scripts drew; "" for any other picture."""
    try:
        m = re.search(rb"tEXtsrs-io-tables\x00([0-9a-f]{40})", png.read_bytes()[:4096])
    except OSError:
        return ""
    return m.group(1).decode() if m else ""


_NS = "xmlns='http://schemas.microsoft.com/office/visio/2012/main' xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships' xml:space='preserve'"
_HEAD = "<?xml version='1.0' encoding='utf-8' ?>\n"
_REL = "http://schemas.microsoft.com/visio/2010/relationships/"


def draw_vsdx(s: Scene, w: float, h: float, path: Path, name: str) -> None:
    """The same drawing as shapes, lines and texts that can be moved and edited in Visio."""
    inch = lambda v: round(v / 96, 5)  # noqa: E731
    up = lambda y: h - y  # noqa: E731
    cell = lambda **k: "".join(f"<Cell N='{n}' V='{v}'/>" for n, v in k.items())  # noqa: E731
    shapes = []

    def add(body: str) -> None:
        shapes.append(f"<Shape ID='{len(shapes) + 1}' Type='Shape' LineStyle='0' FillStyle='0' TextStyle='0'>{body}</Shape>")

    def words(lines, colour, bold, align) -> str:
        return (f"<Section N='Character'><Row IX='0'><Cell N='Font' V='Microsoft YaHei'/><Cell N='AsianFont' V='Microsoft YaHei'/>"
                f"<Cell N='Color' V='{colour}'/><Cell N='Style' V='{int(bold)}'/><Cell N='Size' V='{inch(FS)}' U='PT'/></Row></Section>"
                f"<Section N='Paragraph'><Row IX='0'><Cell N='HorzAlign' V='{align}'/></Row></Section>"), \
            "<Text>" + escape("\n".join(lines)) + "</Text>"

    def frame(x, y, bw, bh) -> str:
        return cell(PinX=inch(x + bw / 2), PinY=inch(up(y + bh / 2)), Width=inch(bw), Height=inch(bh), LocPinX=inch(bw / 2),
                    LocPinY=inch(bh / 2), Angle=0, LeftMargin=0, RightMargin=0, TopMargin=0, BottomMargin=0)

    for n, (x, y, bw, bh, text, fill, ink, bold, top) in enumerate(s.boxes):
        W, H = inch(bw), inch(bh)
        look, t = words(text.split("\n") if "\n" in text else wrap(text, bw - 8, bold), ink, bold, 1)
        rows = "".join(f"<Row T='{'MoveTo' if i == 0 else 'LineTo'}' IX='{i + 1}'><Cell N='X' V='{a * W}' F='Width*{a}'/>"
                       f"<Cell N='Y' V='{b * H}' F='Height*{b}'/></Row>" for i, (a, b) in enumerate([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]))
        add(frame(x, y, bw, bh) + cell(FillForegnd=fill, FillPattern=1, LineColor=FRAME, LinePattern=2 if n in s.dashed else 1, LineWeight=inch(1),
                                      VerticalAlign=0 if top else 1) + look
            + f"<Section N='Geometry' IX='0'><Cell N='NoFill' V='0'/><Cell N='NoLine' V='0'/>{rows}</Section>" + t)
    for n, (pts, colour) in enumerate(s.lines):
        (ax, ay), (bx, by) = pts[0], pts[-1]
        rows = "".join(f"<Row T='{'MoveTo' if i == 0 else 'LineTo'}' IX='{i + 1}'>{cell(X=inch(x - ax), Y=inch(ay - y))}</Row>"
                       for i, (x, y) in enumerate(pts))
        add(cell(PinX=inch(ax), PinY=inch(up(ay)), Width=inch(bx - ax), Height=inch(ay - by), LocPinX=0, LocPinY=0, Angle=0,
                 BeginX=inch(ax), BeginY=inch(up(ay)), EndX=inch(bx), EndY=inch(up(by)), LineColor=colour, LinePattern=1,
                 LineWeight=inch(s.plain.get(n, 1.5)), BeginArrow=4 if n in s.double else 0, BeginArrowSize=1,
                 EndArrow=0 if n in s.plain else 4, EndArrowSize=1, FillPattern=0)
            + f"<Section N='Geometry' IX='0'><Cell N='NoFill' V='1'/><Cell N='NoLine' V='0'/>{rows}</Section>")
    for x, y, r, fill in s.dots:
        D = inch(2 * r)
        add(frame(x - r, y - r, 2 * r, 2 * r) + cell(FillForegnd=fill, FillPattern=1, LineColor=FRAME, LinePattern=1, LineWeight=inch(1.5))
            + "<Section N='Geometry' IX='0'><Cell N='NoFill' V='0'/><Cell N='NoLine' V='0'/><Row T='Ellipse' IX='1'>"
            + cell(X=D / 2, Y=D / 2, A=D, B=D / 2, C=D / 2, D=D) + "</Row></Section>")
    for lines, x, bottom, align, colour in s.texts:
        tw, th = max(width(t) for t in lines) + 6, LH * len(lines)
        left = x - (tw / 2 if align == "center" else tw - 3 if align == "right" else 3)
        look, t = words(lines, colour, False, {"left": 0, "center": 1, "right": 2}[align])
        add(frame(left, bottom - th, tw, th) + cell(FillPattern=0, LinePattern=0, VerticalAlign=1) + look + t)

    ct = "application/vnd.ms-visio."
    rels = lambda kind, target: (_HEAD + "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"  # noqa: E731
                                 f"<Relationship Id='rId1' Type='{_REL}{kind}' Target='{target}'/></Relationships>")
    files = {
        "[Content_Types].xml": _HEAD + "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
        "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
        "<Default Extension='xml' ContentType='application/xml'/>"
        + "".join(f"<Override PartName='/visio/{p}' ContentType='{ct}{t}+xml'/>" for p, t in (
            ("document.xml", "drawing.main"), ("windows.xml", "windows"), ("pages/pages.xml", "pages"), ("pages/page1.xml", "page"))) + "</Types>",
        "_rels/.rels": rels("document", "visio/document.xml"),
        "visio/document.xml": f"{_HEAD}<VisioDocument {_NS}><DocumentSettings TopPage='0' DefaultTextStyle='0' DefaultLineStyle='0' DefaultFillStyle='0'/>"
        "<StyleSheets><StyleSheet ID='0' NameU='No Style' IsCustomNameU='1'/></StyleSheets></VisioDocument>",
        "visio/_rels/document.xml.rels": rels("pages", "pages/pages.xml").replace(
            "</Relationships>", f"<Relationship Id='rId2' Type='{_REL}windows' Target='windows.xml'/></Relationships>"),
        # Visio does not open a drawing without it ("某些部分丢失或无效")
        "visio/windows.xml": f"{_HEAD}<Windows {_NS}><Window ID='0' WindowType='Drawing' ContainerType='Page' Page='0' ViewScale='-1' "
        f"ViewCenterX='{inch(w / 2)}' ViewCenterY='{inch(h / 2)}'/></Windows>",
        "visio/pages/pages.xml": f"{_HEAD}<Pages {_NS}><Page ID='0' NameU='{name}' Name='{name}'><PageSheet LineStyle='0' FillStyle='0' TextStyle='0'>"
        f"{cell(PageWidth=inch(w), PageHeight=inch(h), PageScale=1, DrawingScale=1)}</PageSheet><Rel r:id='rId1'/></Page></Pages>",
        "visio/pages/_rels/pages.xml.rels": rels("page", "page1.xml"),
        "visio/pages/page1.xml": f"{_HEAD}<PageContents {_NS}><Shapes>{''.join(shapes)}</Shapes></PageContents>",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, t in files.items():
            z.writestr(n, t)


# ------------------------------------------------------------------ into the document
def section_of(lines: list[str], section: re.Pattern) -> tuple[int, int] | None:
    """(first line after the heading `section` matches, line of the next heading)"""
    fence, start = False, None
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"#{1,6}\s+(.*)", ln)
        if m and start is not None:
            return start, i
        if m and section.search(m.group(1)):
            start = i + 1
    return (start, len(lines)) if start is not None else None


def figure_in(lines: list[str], span: tuple[int, int]) -> tuple[int, int, str] | None:
    """(first line, line after it, link) of the figure the section shows; link "" for a PlantUML block."""
    a, b = span
    for i in range(a, b):
        if re.match(r"\s*```\s*(plantuml|mermaid)", lines[i]):
            end = next((j for j in range(i + 1, b) if lines[j].strip().startswith("```")), b - 1)
            return i, end + 1, ""
        m = re.search(r"!\[[^\]]*\]\(([^)]+)\)", lines[i])
        if m:
            return i, i + 1, m.group(1)
    return None


def read_lines(path: Path) -> tuple[list[str], str]:
    """(the lines of a text file, its line ending)"""
    raw = path.read_bytes().decode("utf-8")
    return raw.replace("\r\n", "\n").split("\n"), "\r\n" if "\r\n" in raw else "\n"


CAPTION_LINE = re.compile(r"\s*(Figure|图)\b")


def picture_link(lines: list[str], after: int, end: int, name: str, path: str) -> str:
    """The Markdown of the picture. Its alt text stays empty when a caption line follows: Word prints both, so the
    figure would have two captions; without a caption line the name is the caption."""
    following = next((x for x in lines[after:end] if x.strip()), "")
    alt = "" if CAPTION_LINE.match(following) else name
    return f"![{alt}]({path})"


def place(srs: Path, name: str, section: re.Pattern, caption: str, suffix: str, source: str, mark: str,
          layout: Callable[[], tuple[Scene, float, float]], images: str = "", keep: bool = False,
          redraw: bool = False) -> str:
    """Draw the figure `name` (PNG and .vsdx) unless the SRS shows the one of this very data (`mark`), and show it in the
    chapter; what was done, in one line. A picture these scripts did not draw is not overwritten, the new one is
    called `name`_`suffix`; with `keep` the SRS goes on showing it. `redraw`: also when the
    data is the same (the look of the figures changed). `source`: what the data is, for the messages."""
    lines, eol = read_lines(srs)
    span = section_of(lines, section)
    shown = figure_in(lines, span)
    old = srs.parent / shown[2] if shown and shown[2] else None
    ours = drawn_from(old) if old else ""
    if ours == mark and not redraw and old.with_suffix(".vsdx").is_file():
        link = picture_link(lines, shown[1], span[1], name, shown[2])
        if lines[shown[0]].strip() == f"![{name}]({shown[2]})" != link:      # written before the alt text was left out
            lines[shown[0]] = link
            srs.write_bytes("\n".join(lines).replace("\n", eol).encode("utf-8"))
            return f"{name}和{source}一致，不用重画；去掉了图片上和题注重复的文字"
        return f"{name}和{source}一致，不用重画"
    if not ours and shown and keep:
        return f"{source}没有变化，保留原来的{name}"
    if ours:
        png = old
    else:
        links = re.findall(r"!\[[^\]]*\]\(([^)]+)/[^)/]+\)", "\n".join(lines))
        folder = srs.parent / (images or (links[0] if links and "://" not in links[0] else "srs_images"))
        png = folder / f"{name}.png"
        if any(f.exists() for f in (png, png.with_suffix(".vsdx"))) and not drawn_from(png):
            png = folder / f"{name}_{suffix}.png"        # somebody's own drawing stays
    scene, w, h = layout()
    png.parent.mkdir(parents=True, exist_ok=True)
    draw_vsdx(scene, w, h, png.with_suffix(".vsdx"), name)
    draw_png(scene, w, h, png, mark)
    path = png.relative_to(srs.parent).as_posix()
    if shown:
        lines[shown[0]:shown[1]] = [picture_link(lines, shown[1], span[1], name, path)]
    else:
        a, b = span
        cap = next((i for i in range(a, b) if CAPTION_LINE.match(lines[i])), None)
        while cap is None and b > a and not lines[b - 1].strip():
            b -= 1
        at = b if cap is None else cap
        link = f"![]({path})"
        lines[at:at] = [link, ""] if cap is not None else ["", link, "", f"Figure: {caption}"]
    srs.write_bytes("\n".join(lines).replace("\n", eol).encode("utf-8"))
    return f"已按{source}生成{name}：{png.as_posix()}（可编辑：{png.with_suffix('.vsdx').name}）"
