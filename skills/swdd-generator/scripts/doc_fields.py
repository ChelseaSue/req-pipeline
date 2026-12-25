"""Fields of a company Word form that belong to the document made from it, not to the form.

Shared by srs-generator, sad-generator, swdd-generator and swit (identical copies; a test keeps them the same).
User decisions 2026-12-20:
  - the header's 版本 is the document version given with the task (V0.1 when none; 0.Y while a draft),
    its 编制日期 / 日期 the day the document is generated;
  - the header's 文件编号 and the cover's 发布 / 实施 dates are left for whoever releases the document
    (文件编号 empty, the dates XXXX-XX-XX): the form's own values describe the form, not this document;
    except the SRS, whose 文件编号 stays as the form has it (user request 2026-12-25: keep_number);
  - the word 模板 / 模版 / Template goes from the cover title.

Text in Word is split over runs at arbitrary places ("【20", "2", "6-4】"), and header fields often sit in text
boxes written twice (mc:Choice and mc:Fallback): every paragraph is handled on its own, replacing character
ranges across its runs, so both copies are changed and the run formatting stays.
"""
from __future__ import annotations

import datetime as dt
import re

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

# 「文件编号Document NO：【AU-QR-R&D-027】」「版本/修订Version/Revision：【3/1】」「编制日期Compilation date：【2026-10】」
HEADER_FIELD = re.compile(r"(?P<label>文件编号|Document\s*No\.?|编制日期|日期|Compilation\s*date|Date|版本|Version)"
                          r"[^【】\n]*?【(?P<val>[^】]*)】", re.I)
# a date of the cover's 发布 / 实施 line: "2026/10/28发布", "2026/10/28 Release", "Released on April 10, 2026"
COVER_DATE = re.compile(r"\d{4}\s*[/\-.年]\s*\d{1,2}\s*[/\-.月]\s*\d{1,2}(?:\s*日)?(?=\s*(?:发布|实施|Release|Implement))"
                        r"|(?:(?<=Released on )|(?<=Implemented on ))[A-Z][a-z]+\.?\s+\d{1,2},?\s+\d{4}", re.I)
# the word 模板 / 模版 closing the Chinese title (followed by the English one or the end), Template closing a title
TITLE_WORD = (re.compile(r"\s*模[板版](?=\s*(?:[A-Za-z]|$))"), re.compile(r"\s*\b[Tt]empl\s*ate\s*$"))
TITLE_HINT = re.compile(r"(说明书|规范|策略|指南|Specification|strateg|guide)", re.I)


def version_parts(version: str) -> tuple[str, str]:
    m = re.search(r"(\d+)\s*\.\s*(\d+)", version or "")
    return (m.group(1), m.group(2)) if m else ("0", "1")


def normalize_version(version: str) -> str:
    """"0.1" / "v0.1" / "V0.1" -> "V0.1"; "" when it is not a version."""
    m = re.fullmatch(r"\s*[Vv]?\s*(\d+)\s*\.\s*(\d+)\s*", version or "")
    return f"V{int(m.group(1))}.{int(m.group(2))}" if m else ""


def _texts(p) -> list:
    """The w:t of a paragraph that belong to it (not to a paragraph in a text box inside it)."""
    out = []
    for t in p.iter(W + "t"):
        anc = next(t.iterancestors(W + "p"), None)
        if anc is p:
            out.append(t)
    return out


def replace_span(texts: list, start: int, end: int, new: str) -> None:
    """Replace characters [start, end) of the concatenated texts by `new`, keeping the runs."""
    pos, done = 0, False
    for t in texts:
        s = t.text or ""
        a, b = pos, pos + len(s)
        pos = b
        if start == end:                                   # an empty field: insert where it is
            if not done and a <= start <= b:
                t.text = s[:start - a] + new + s[start - a:]
                t.set(XML_SPACE, "preserve")
                done = True
            continue
        if b <= start or a >= end:
            continue
        lo, hi = max(start, a) - a, min(end, b) - a
        t.text = s[:lo] + (new if not done else "") + s[hi:]
        t.set(XML_SPACE, "preserve")
        done = True


def _paragraph_text(p) -> tuple[list, str]:
    ts = _texts(p)
    return ts, "".join(t.text or "" for t in ts)


def fill_header_paragraph(p, version: str, date: dt.date, keep_number: bool = False) -> bool:
    ts, text = _paragraph_text(p)
    hits = list(HEADER_FIELD.finditer(text))
    for m in reversed(hits):
        label, old = m.group("label").lower(), m.group("val")
        if "编号" in label or label.replace(" ", "").startswith("documentno"):
            if keep_number:                                # the form's own number (SRS, 2026-12-25)
                continue
            new = ""
        elif "日期" in label or "date" in label:
            sep = "/" if "/" in old else "-"
            new = date.strftime(f"%Y{sep}%m{sep}%d")
        else:
            major, minor = version_parts(version)
            new = f"{major}/{minor}" if "/" in old else (normalize_version(version) or "V0.1")
        lead = old[:len(old) - len(old.lstrip())]
        trail = old[len(old.rstrip()):]
        replace_span(ts, m.start("val"), m.end("val"), lead + new + trail if new else "")
    return bool(hits)


def fill_headers(doc, version: str = "V0.1", date: dt.date | None = None, keep_number: bool = False) -> int:
    """The 文件编号 / 版本 / 编制日期 fields of every header and footer. Returns how many paragraphs changed.
    keep_number: leave 文件编号 as the form has it (the SRS) instead of emptying it."""
    date = date or dt.date.today()
    n, seen = 0, set()
    for rel in doc.part.rels.values():
        if "header" not in rel.reltype and "footer" not in rel.reltype:
            continue
        part = rel.target_part
        if id(part) in seen:
            continue
        seen.add(id(part))
        for p in part.element.iter(W + "p"):
            n += fill_header_paragraph(p, version, date, keep_number)
    return n


def strip_title_word(text: str) -> str:
    out = text
    for rx in TITLE_WORD:
        out = rx.sub("", out)
    return out


def clean_cover(elements) -> int:
    """Cover paragraphs (the body elements before the revision / ownership pages): the title loses 模板 / 模版 /
    Template, the 发布 / 实施 dates become XXXX-XX-XX. Returns how many paragraphs changed."""
    n = 0
    for el in elements:
        paragraphs = [el] if el.tag == W + "p" else list(el.iter(W + "p"))
        for p in paragraphs:
            ts, text = _paragraph_text(p)
            if not text.strip() or re.search(r"修订|revision", text, re.I):
                continue
            changed = False
            for m in reversed(list(COVER_DATE.finditer(text))):
                replace_span(ts, m.start(), m.end(), "XXXX-XX-XX")
                changed = True
            ts, text = _paragraph_text(p)
            if TITLE_HINT.search(text) and strip_title_word(text) != text:
                for rx in TITLE_WORD:
                    for m in reversed(list(rx.finditer(text))):
                        replace_span(ts, m.start(), m.end(), "")
                    ts, text = _paragraph_text(p)
                changed = True
            n += changed
    return n


def cover_elements(doc, stop=r"所\s*有\s*权|copyright|ownership|修订|revision|目\s*录|contents") -> list:
    """The paragraphs of the cover, in document order (text boxes and tables included, a text box's fallback
    copy too): up to the ownership statement / revision pages / contents. The cover's dates and the ownership
    statement often share one frame, so this goes paragraph by paragraph, not element by element."""
    out = []
    for p in doc.element.body.iter(W + "p"):
        text = "".join(t.text or "" for t in _texts(p))
        if re.search(stop, text, re.I):
            break
        out.append(p)
    return out
