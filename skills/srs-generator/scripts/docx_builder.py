#!/usr/bin/env python3
"""Word output of an SRS / SAD without a company template (user decision 2026-12-19): the layout is written down
here — page, fonts, heading sizes and spacing as in the company forms (AU-QR-R&D-027 for the SRS, AU-QR-R&D-032 for
the SAD) — and the document is built from scratch with python-docx.

Front matter: a generic cover (document type, project, version, date, prepared / checked / approved by), the
document revision history and a table of contents (a TOC field: Word asks to update the fields when the file is
opened). The company's name, ownership statement and logo are not part of it (the skills are published).

With a company template (`template=`, user decision 2026-12-19: "对齐定版模板 + 套壳") the template's cover, revision
pages, contents and styles are used instead (template_shell.py), and the body goes in with the template's styles.

Shared by srs-generator and sad-generator; the two copies must stay identical (a test checks it).

An SRS passes an `adapter` (srs-generator's template_spec.py): it brings the draft into the structure of the template
that was given and writes the tables as copies of the template's own.

Captions: a line `Table: 中文 / English` or `Figure: 中文 / English` under a table or picture becomes the two caption
lines of the company forms (表N … / Table N …, the English one numbered by Word for the lists of figures and tables).

Markdown supported: ATX headings (#..######), GFM pipe tables, '- '/'* ' bullets, blockquotes, images ![alt](path),
plain paragraphs. Inline **bold** / `code` markers are stripped. A first '# ' heading without a section number is the
document's title: it goes on the cover, not into the body.
"""
from __future__ import annotations

import datetime as dt
import os
import re

import docx
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor, Twips
from docx.table import _Cell

# ------------------------------------------------------------------ the layout of each document (from the forms)
# spacing in twips (1 pt = 20 twips), indents in twips, sizes in pt; None = not set (Word's default)
LAYOUTS = {
    "srs": {                                  # AU-QR-R&D-027 软件需求规格说明书 V3.1
        "name_zh": "软件需求规格说明书", "name_en": "Software Requirements Specification",
        # the form's top margin (0.91 cm) made room for its logo in the header; without a logo 2.5 cm
        "margins_cm": {"top": 2.5, "bottom": 2.5, "left": 2.5, "right": 3.22},
        "header_cm": 0.93, "footer_cm": 0.6,
        "normal": {"size": 10, "before": 120, "after": 0, "justify": False},
        "headings": {1: {"size": 14, "bold": True, "before": 240, "after": 120},
                     2: {"size": 10, "bold": True, "before": 360, "after": 120, "left": 567},
                     3: {"size": 10, "bold": True, "before": 240, "after": 120},
                     4: {"size": 10, "bold": False, "before": 120, "after": 60, "left": 708},
                     5: {"size": 10, "bold": False, "before": 120, "after": 60},
                     6: {"size": 10, "bold": False, "before": 120, "after": 60}},
        "caption": {"size": 10, "bold": True},
        "revision_cols": ("No.", "Revision", "Change description", "Author", "Date"),
    },
    "sad": {                                  # AU-QR-R&D-032 软件架构设计规格说明书 V2.1
        "name_zh": "软件架构设计规格说明书", "name_en": "Software Architecture Design Specification",
        "margins_cm": {"top": 2.54, "bottom": 2.54, "left": 1.5, "right": 2.54},
        "header_cm": 1.27, "footer_cm": 1.27,
        "normal": {"size": 10, "before": 60, "after": 60, "justify": True},
        "headings": {1: {"size": 16, "bold": True, "before": 240, "after": 120},
                     2: {"size": 14, "bold": True, "before": 240, "after": 120},
                     3: {"size": 12, "bold": True, "before": 240, "after": 120},
                     4: {"size": 12, "bold": False, "before": 240, "after": 120},
                     5: {"size": 11, "bold": False, "before": 120, "after": 120},
                     6: {"size": 10, "bold": False, "before": 120, "after": 120}},
        "caption": {"size": 11, "bold": False},
        "revision_cols": ("序号 No.", "版本号 Revision", "修改内容 Change description", "作者 Author", "日期 Date"),
    },
}
FONT_LATIN, FONT_EAST_ASIA = "Arial", "宋体"


# ------------------------------------------------------------------ styles
def _fonts(style, latin=FONT_LATIN, east=FONT_EAST_ASIA) -> None:
    """Latin and East Asian fonts of a style (python-docx sets only the Latin one)."""
    style.font.name = latin
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    for k in ("w:ascii", "w:hAnsi", "w:cs"):
        fonts.set(qn(k), latin)
    fonts.set(qn("w:eastAsia"), east)


def _spacing(fmt, before: int | None, after: int | None) -> None:
    if before is not None:
        fmt.space_before = Twips(before)
    if after is not None:
        fmt.space_after = Twips(after)


def apply_layout(doc: docx.Document, layout: dict) -> None:
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    m = layout["margins_cm"]
    sec.top_margin, sec.bottom_margin = Cm(m["top"]), Cm(m["bottom"])
    sec.left_margin, sec.right_margin = Cm(m["left"]), Cm(m["right"])
    sec.header_distance, sec.footer_distance = Cm(layout["header_cm"]), Cm(layout["footer_cm"])
    normal = doc.styles["Normal"]
    _fonts(normal)
    n = layout["normal"]
    normal.font.size = Pt(n["size"])
    normal.font.color.rgb = RGBColor(0, 0, 0)
    _spacing(normal.paragraph_format, n["before"], n["after"])
    if n["justify"]:
        normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    for level, h in layout["headings"].items():
        st = doc.styles[f"Heading {level}"]
        _fonts(st)
        st.font.size, st.font.bold, st.font.italic = Pt(h["size"]), h["bold"], False
        st.font.color.rgb = RGBColor(0, 0, 0)          # the default template paints headings blue
        _spacing(st.paragraph_format, h["before"], h["after"])
        st.paragraph_format.left_indent = Twips(h.get("left", 0))
        st.paragraph_format.keep_with_next = True
    cap = doc.styles["Caption"]
    _fonts(cap)
    cap.font.size, cap.font.bold, cap.font.italic = Pt(layout["caption"]["size"]), layout["caption"]["bold"], False
    cap.font.color.rgb = RGBColor(0, 0, 0)
    cap.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for name in ("Header", "Footer"):
        st = doc.styles[name]
        _fonts(st)
        st.font.size = Pt(9)
    for name in ("Title", "List Bullet", "TOC Heading"):
        if name in [s.name for s in doc.styles]:
            _fonts(doc.styles[name])


def _field(paragraph, instr: str, placeholder: str = "") -> None:
    """A Word field (PAGE, NUMPAGES, TOC ...) in a paragraph; Word computes it when the fields are updated."""
    def run_with(el):
        r = OxmlElement("w:r")
        r.append(el)
        paragraph._p.append(r)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    run_with(begin)
    text = OxmlElement("w:instrText")
    text.set(qn("xml:space"), "preserve")
    text.text = f" {instr} "
    run_with(text)
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    run_with(sep)
    if placeholder:
        paragraph.add_run(placeholder)
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run_with(end)


def _update_fields_on_open(doc: docx.Document) -> None:
    """Ask Word to update the fields (the table of contents, page counts) when the document is opened."""
    settings = doc.settings.element
    el = settings.find(qn("w:updateFields"))
    if el is None:
        el = OxmlElement("w:updateFields")
        settings.append(el)
    el.set(qn("w:val"), "true")


def _cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def _page_break(doc: docx.Document) -> None:
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


# ------------------------------------------------------------------ front matter
def front_matter(doc: docx.Document, layout: dict, meta: dict) -> None:
    """Cover, document revision history, table of contents; header and footer."""
    for _ in range(6):
        doc.add_paragraph()
    for text, size in ((layout["name_zh"], 22), (layout["name_en"], 16)):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(text)
        r.bold, r.font.size = True, Pt(size)
    if meta.get("project"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(24)
        r = p.add_run(meta["project"])
        r.bold, r.font.size = True, Pt(16)
    for _ in range(4):
        doc.add_paragraph()
    rows = (("项目 Project", meta.get("project", "")), ("文档版本 Version", meta.get("version", "")),
            ("日期 Date", meta.get("date", "")), ("编制 Prepared by", meta.get("author", "")),
            ("审核 Checked by", ""), ("批准 Approved by", ""))
    t = doc.add_table(rows=0, cols=2)
    t.style = doc.styles["Table Grid"]
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for k, v in rows:
        cells = t.add_row().cells
        cells[0].text, cells[1].text = k, v
        cells[0].width, cells[1].width = Cm(4.5), Cm(8.0)
        for c in cells:                       # the SAD's body text is justified: it would spread a long title
            c.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.LEFT
        _cell_shading(cells[0], "F2F2F2")
        for para in cells[0].paragraphs:
            for run in para.runs:
                run.bold = True
    _page_break(doc)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("文档修订历史 Doc Revision History")
    r.bold, r.font.size = True, Pt(10)
    cols = layout["revision_cols"]
    t = doc.add_table(rows=1, cols=len(cols))
    t.style = doc.styles["Table Grid"]
    for j, h in enumerate(cols):
        c = t.rows[0].cells[j]
        c.text = h
        _cell_shading(c, "D9D9D9")
        for run in c.paragraphs[0].runs:
            run.bold = True
    history = meta.get("history") or [{"version": meta.get("version", ""),
                                       "change": meta.get("change", "初稿 Initial draft"),
                                       "author": meta.get("author", ""), "date": meta.get("date", "")}]
    filled = tuple((str(n), h.get("version", ""), h.get("change", ""), h.get("author", ""), h.get("date", ""))
                   for n, h in enumerate(history, 1))
    for row in filled + (("", "", "", "", ""),) * max(0, 4 - len(filled)):
        cells = t.add_row().cells
        for j, v in enumerate(row[:len(cols)]):
            cells[j].text = v
    _page_break(doc)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("目录 Contents")
    r.bold, r.font.size = True, Pt(14)
    _field(doc.add_paragraph(), 'TOC \\o "1-3" \\h \\z \\u', "（打开文档时按提示更新域，或右键「更新域」生成目录）")
    _page_break(doc)
    sec = doc.sections[0]
    hp = sec.header.paragraphs[0]
    project = meta.get("project", "")
    hp.text = project if layout["name_zh"] in project else f"{project} {layout['name_zh']}".strip()
    hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp.add_run("第 ")
    _field(fp, "PAGE", "1")
    fp.add_run(" 页 / 共 ")
    _field(fp, "NUMPAGES", "1")
    fp.add_run(" 页")
    _update_fields_on_open(doc)


# ------------------------------------------------------------------ the body
ESCAPED = "*|_<>"                             # `\\*` in the Markdown is a plain asterisk, not a mark


def strip_inline(s: str) -> str:
    s = re.sub(r"`[^`]+`", lambda m: m.group().replace("*", chr(0xe000)), s)     # `u8 *p, u8 *q`: pointers, not italics
    s = re.sub(r"\\([*|_<>])", lambda m: chr(0xe000 + ESCAPED.index(m.group(1))), s)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"(?<![A-Za-z0-9_*])\*(?=\S)([^*]+?)(?<=\S)\*(?![A-Za-z0-9_*])", r"\1", s)
    s = re.sub(r"`(.+?)`", r"\1", s)
    return re.sub(r"[\ue000-\ue004]", lambda m: ESCAPED[ord(m.group()) - 0xe000], s).strip()


def parse_table_block(lines: list[str], start: int) -> tuple[list[str], list[list[str]], int]:
    """A GFM pipe table starting at lines[start]: (header, rows, next index)."""
    def split_row(line: str) -> list[str]:
        line = line.strip()
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|") and not line.endswith("\\|"):
            line = line[:-1]
        return [c.strip() for c in re.split(r"(?<!\\)\|", line)]
    header = split_row(lines[start])
    i = start + 1
    if i < len(lines) and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i]) and "-" in lines[i]:
        i += 1
    rows = []
    while i < len(lines) and lines[i].strip().startswith("|"):
        rows.append(split_row(lines[i]))
        i += 1
    return header, rows, i


def _named(doc: docx.Document, name: str, fallback: str = "Normal"):
    """A style by its display name; a template may lack some (python-docx indexes by name only for built-ins)."""
    for s in doc.styles:
        try:
            if s.name == name:
                return s
        except Exception:
            pass
    return doc.styles[fallback] if fallback else None


def _text_width(s: str, pt: float = 10) -> int:
    """About how wide a text is, in twips: a CJK character is a full em, a Latin one a bit over half."""
    return int(sum(20 if ord(c) > 0x2e7f else 11.6 for c in s) * pt)


def _least_width(s: str, pt: float, cjk: int) -> int:
    """The longest piece Word does not break (identifiers, numbers); for CJK text, room for `cjk` characters a line."""
    words = [_text_width(w, pt) for w in re.findall(r"[^\s\-\u2e80-\uffff]+-?", s)]
    return max(words + [min(_text_width(s, pt), int(20 * cjk * pt)) if re.search(r"[\u2e80-\uffff]", s) else 0])


def column_widths(texts: list[list[str]], full: int, pt: float = 10) -> list[int]:
    """Column widths that add up to `full`: each column first gets what its text needs at least, the rest goes by amount
    of text. When even that is too much, only the widest columns give way (their identifiers break)."""
    pad = 240                                                        # the cell's left and right margins
    columns = list(zip(*texts))
    for cjk in (6, 4, 3):                                            # the heading is bold: a little wider
        least = [max([_least_width(c, pt, cjk) for c in col[1:]] + [int(_least_width(col[0], pt, cjk) * 1.12)]) + pad
                 for col in columns]
        if sum(least) <= full:
            break
    if sum(least) > full:
        low, high = 0, full
        while high - low > 1:
            cap = (low + high) // 2
            low, high = (cap, high) if sum(min(w, cap) for w in least) <= full else (low, cap)
        widths = [min(w, low) for w in least]
    else:
        want = [max(_text_width(line, pt) for c in col for line in c.split("\n")) + pad for col in columns]
        extra = [max(w - m, 0) ** 0.7 for w, m in zip(want, least)]
        room, total = full - sum(least), sum(extra)
        widths = [m + (int(room * e / total) if total else room // len(least)) for m, e in zip(least, extra)]
    widths[-1] += full - sum(widths)
    return widths


def set_widths(t, widths: list[int]) -> None:
    """Fixed column widths: Word otherwise widens a table for its longest word, beyond the page."""
    for g, w in zip(t._tbl.tblGrid, widths):
        g.set(qn("w:w"), str(w))
    t.autofit = False
    for el in t._tbl.tblPr.findall(qn("w:tblW")):
        el.set(qn("w:type"), "dxa")
        el.set(qn("w:w"), str(sum(widths)))
    for tr in t._tbl.tr_lst:
        k = 0
        for tc in tr.tc_lst:
            span = tc.grid_span
            tcw = tc.get_or_add_tcPr().get_or_add_tcW()
            tcw.set(qn("w:type"), "dxa")
            tcw.set(qn("w:w"), str(sum(widths[k:k + span])))
            k += span


def keep_on_page(doc: docx.Document, t) -> None:
    """A table copied from the template keeps its widths unless it is wider than the page: then all shrink alike."""
    full = int(usable_width(doc) / 635)
    grid = [int(g.get(qn("w:w")) or 0) for g in t._tbl.tblGrid]
    if grid and all(grid) and sum(grid) > full + 250:                # a table may stand out by its cell margins
        set_widths(t, [w * full // sum(grid) for w in grid])


def add_table(doc: docx.Document, header: list[str], rows: list[list[str]]) -> None:
    n = len(header)
    texts = [[re.sub(r"<br\s*/?>", "\n", strip_inline(r[j])) if j < len(r) else "" for j in range(n)]
             for r in [header] + rows]
    t = doc.add_table(rows=len(texts), cols=n)
    grid = _named(doc, "Table Grid", "")
    if grid is not None:
        t.style = grid
    pt = 8 if n >= 7 else 9
    for i, (tr, values) in enumerate(zip(t._tbl.tr_lst, texts)):
        for tc, value in zip(tr.tc_lst, values):
            cell = _Cell(tc, t)
            cell.text = value
            if i == 0:
                _cell_shading(cell, "D9D9D9")
            for p in cell.paragraphs:                                # not the body text's indent and justification
                fmt = p.paragraph_format
                fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
                fmt.left_indent = fmt.right_indent = fmt.first_line_indent = Pt(0)
                for el in p._p.pPr.findall(qn("w:ind")):             # an indent counted in characters wins over Pt(0)
                    el.set(qn("w:firstLineChars"), "0")
                    el.set(qn("w:leftChars"), "0")
                fmt.space_before = fmt.space_after = Pt(2)
                for run in p.runs:
                    run.font.size = Pt(pt)
                    if i == 0:
                        run.bold = True
                fmt.keep_with_next = True if i == 0 else None        # no heading row alone at the foot of a page
        if max(map(len, values)) < 200:
            tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    t._tbl.tr_lst[0].get_or_add_trPr().append(OxmlElement("w:tblHeader"))    # again on every page
    set_widths(t, column_widths(texts, int(usable_width(doc) / 635), pt))
    doc.add_paragraph("")


def is_caption(alt: str) -> bool:
    """An image's alt text worth printing under it: not empty and not a generated name (diagram_02, img3)."""
    alt = alt.strip()
    return bool(alt) and not re.fullmatch(r"(diagram|image|img|fig|figure|pic)[_\-]?\d*([_\-][0-9a-f]+)?", alt, re.I)


def usable_width(doc: docx.Document):
    sec = doc.sections[-1]                   # the body's section (a template's first one may be its cover)
    return sec.page_width - sec.left_margin - sec.right_margin


CAPTION = re.compile(r"^(Table|Figure)\s*[:：]\s*(.+?)(?:\s+/\s+(.+))?$")


def add_caption(doc: docx.Document, kind: str, zh: str, en: str, count: dict) -> None:
    """The caption under a table / picture: 「表N 中文」 and 「Table N English」. Word renumbers the SEQ field."""
    count[kind] = count.get(kind, 0) + 1
    label = {"Table": "表", "Figure": "图"}[kind]
    lines = [(f"{label}{count[kind]} {zh}", None)] if en else []
    lines.append((kind + " ", en or zh))
    for text, tail in lines:
        p = doc.add_paragraph(style=_named(doc, "Caption"))
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run(text)
        if tail is not None:
            _field(p, f"SEQ {kind} \\* ARABIC", str(count[kind]))
            p.add_run(f" {tail}")
            p.paragraph_format.space_after = Pt(8)
        else:
            p.paragraph_format.keep_with_next = True


def picture_width(doc: docx.Document, path: str):
    """The text width, less for a small picture (it would be blown up and blurred) or a tall one (it has to fit the
    page)."""
    from docx.image.image import Image
    full = usable_width(doc)
    im = Image.from_file(path)
    if not im.px_width or not im.px_height:
        return full
    width = min(full, int(im.px_width / 110 * 914400))
    tallest = int(20 / 2.54 * 914400)
    return min(width, int(tallest * im.px_width / im.px_height))


def render_markdown(doc: docx.Document, md_text: str, img_base: str, out_dir: str, heading=None,
                    numbered_text: bool = False, tables=None, auto_numbers: bool = False) -> None:
    """`heading(level)`: the style of a heading (default: Heading n). `numbered_text`: the headings carry their section
    numbers in the text, so a template style's own auto-number is cancelled. `auto_numbers`: the other way round, the
    template numbers its headings and the typed numbers are left out. `tables(doc, chapter title, header, rows)`:
    writes a table its own way, or returns False for the default one."""
    captions: dict[str, int] = {}
    chapter = ""
    heading = heading or (lambda level: doc.styles[f"Heading {level}"])
    lines = md_text.splitlines()
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):     # blank, or a Markdown rule
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            chapter = re.sub(r"^\d+(\.\d+)*\s*", "", strip_inline(m.group(2)))
            p = doc.add_paragraph(chapter if auto_numbers else strip_inline(m.group(2)), style=heading(len(m.group(1))))
            if hasattr(heading, "dress"):
                heading.dress(p, len(m.group(1)))
            if numbered_text and not auto_numbers:
                from template_shell import no_numbering
                no_numbering(p)
            i += 1
            continue
        mi = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", stripped)
        if mi:
            path = mi.group(2)
            if not os.path.isabs(path):
                cand = os.path.join(img_base, path) if img_base else path
                path = cand if os.path.exists(cand) else os.path.join(out_dir, path)
            if os.path.exists(path):
                try:
                    doc.add_picture(path, width=picture_width(doc, path))
                    doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    below = next((x.strip() for x in lines[i + 1:] if x.strip()), "")
                    own = CAPTION.match(below)           # the `Figure:` line under it is its caption: not a second one
                    if is_caption(mi.group(1)) and not (own and own.group(1) == "Figure"):
                        cap = doc.add_paragraph(strip_inline(mi.group(1)), style=_named(doc, "Caption"))
                        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                except Exception as e:
                    doc.add_paragraph(f"[图片插入失败 {path}: {e}]")
            else:
                doc.add_paragraph(f"[缺图片 {path}]")
            i += 1
            continue
        if stripped.startswith("|"):
            header, rows, i = parse_table_block(lines, i)
            if not (tables and tables(doc, chapter, header, rows)):
                add_table(doc, header, rows)
            else:
                keep_on_page(doc, doc.tables[-1])
            continue
        mc = CAPTION.match(stripped)
        if mc:
            last = doc.paragraphs[-1] if doc.paragraphs else None    # the spacer after a table: the caption's place
            if last is not None and not last.text and not last._p.xpath(".//w:drawing"):
                last._p.getparent().remove(last._p)
            add_caption(doc, mc.group(1), strip_inline(mc.group(2)), strip_inline(mc.group(3) or ""), captions)
            i += 1
            continue
        mb = re.match(r"^[-*]\s+(.*)$", stripped)
        if mb:
            bullet = _named(doc, "List Bullet", "")
            doc.add_paragraph(strip_inline(mb.group(1)) if bullet is not None else "• " + strip_inline(mb.group(1)),
                              style=bullet or doc.styles["Normal"])
            i += 1
            continue
        if stripped.startswith(">"):
            doc.add_paragraph(strip_inline(stripped.lstrip(">").strip()))
            i += 1
            continue
        doc.add_paragraph(strip_inline(stripped))
        i += 1


def split_title(md_text: str) -> tuple[str, str]:
    """(title, the rest): a leading '# ' heading without a section number is the document's title."""
    lines = md_text.splitlines()
    for k, line in enumerate(lines):
        if not line.strip():
            continue
        m = re.match(r"^#\s+(.*)$", line.strip())
        if m and not re.match(r"^\d", m.group(1).strip()):
            return strip_inline(m.group(1)), "\n".join(lines[k + 1:])
        break
    return "", md_text


HISTORY_HEADING = re.compile(r"^#{1,6}\s*(文档)?修订(历史|记录)|^#{1,6}\s*(doc(ument)?\s+)?revision\s+history", re.I)


def _history_key(header: str) -> str:
    h = header.lower()
    for key, words in (("date", ("日期", "date")), ("change", ("变更", "内容", "说明", "change", "描述")),
                       ("author", ("作者", "修改人", "author")), ("version", ("版本", "revision", "version"))):
        if any(w in h for w in words):
            return key
    return ""


def split_history(body: str) -> tuple[list[dict], str]:
    """The document revision history kept in the Markdown, before the first numbered chapter:
    a heading such as `## 文档修订历史` followed by a table `| 版本 | 变更说明 | 作者 | 日期 |`, one row per version.
    Returns ([{version, change, author, date}], the body without that section). It fills the revision table of the
    Word file, so the history of earlier versions is not lost when a later version is generated."""
    lines = body.splitlines()
    for k, line in enumerate(lines):
        s = line.strip()
        if re.match(r"^#\s+\d", s):                          # the first numbered chapter: no history before it
            break
        if not HISTORY_HEADING.match(s):
            continue
        j = k + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j + 1 >= len(lines) or not lines[j].lstrip().startswith("|"):
            break
        header = [c.strip() for c in lines[j].strip().strip("|").split("|")]
        keys = [_history_key(h) for h in header]
        rows, e = [], j + 2
        while e < len(lines) and lines[e].lstrip().startswith("|"):
            cells = [strip_inline(c.strip()) for c in lines[e].strip().strip("|").split("|")]
            row = {key: cells[i] for i, key in enumerate(keys) if key and i < len(cells)}
            if any(row.values()):
                rows.append(row)
            e += 1
        return rows, "\n".join(lines[:k] + lines[e:])
    return [], body


def build(kind: str, md_path: str, out_path: str, *, img_base: str | None = None, project: str = "",
          version: str = "V0.1", date: str = "", author: str = "", change: str = "",
          template: str | None = None, adapter=None, notes: list | None = None) -> str:
    """Write the .docx of an SRS ("srs") or SAD ("sad") from its rendered Markdown; returns the output path.
    With `template` the company form is the shell (raises template_shell.ShellError when it is not the aligned
    version); without it the built-in layout. `adapter(body)` -> (body, table writer, headings number themselves,
    notes) brings the draft into a template's structure (template_spec.adapter); its notes are added to `notes`."""
    layout = LAYOUTS[kind]
    with open(md_path, encoding="utf-8") as f:
        title, body = split_title(f.read())
    history, body = split_history(body)
    meta = {"project": project or title, "version": version, "date": date or dt.date.today().isoformat(),
            "author": author}
    if change:
        meta["change"] = change
    if history:
        meta["history"] = history
    img_base = img_base or (os.path.dirname(os.path.abspath(md_path)) or ".")
    out_dir = os.path.dirname(os.path.abspath(out_path)) or "."
    tables, auto = None, False
    if adapter:
        body, tables, auto, found = adapter(body)
        if notes is not None:
            notes.extend(found)
    if template:
        from template_shell import open_shell
        doc, heading = open_shell(template, kind, meta, workdir=os.path.join(out_dir, ".template"))
        render_markdown(doc, body, img_base, out_dir, heading=heading, numbered_text=True, tables=tables,
                        auto_numbers=auto)
    else:
        doc = docx.Document()
        apply_layout(doc, layout)
        front_matter(doc, layout, meta)
        render_markdown(doc, body, img_base, out_dir, tables=tables)
    if notes is not None and tables is not None:
        notes.extend(getattr(tables, "notes", []))
    doc.save(out_path)
    return out_path
