#!/usr/bin/env python3
"""Shared by the traceability-matrix scripts of SRS, SAD, SWDD and Code (the file is the
same in all four skills; each skill must work on its own, so it is copied, not imported across skills).

1. Markdown helpers: pipe tables, the two-column requirement tables of an SRS, ID ranges such as `X_001~007`.
2. Filling a company traceability-matrix template (AU-QR-R&D-056 / 044 / 042 share one layout):
   - title in row 2 (B2:G2), header in row 3: B 序号 | C <left> ID | D <left> name | E <right> ID | F <right> name |
     G 备注; data from row 4;
   - statistics I3:J7: J4 count of the left items, J5 count of the right items, J6 left items that are traced,
     J7 coverage = J6 / J4.
   The cover, the template history and the header rows (with their comments) are kept; only the data area is
   rewritten, in the style of the template's first data row. A left item linked to several right items takes
   several rows with its 序号 / ID / name merged, as in the template's examples.
"""
from __future__ import annotations

import copy
import datetime as _dt
import re
from html.parser import HTMLParser
from dataclasses import dataclass, field

FIRST_ROW = 4
COL_NO, COL_LID, COL_LNAME, COL_RID, COL_RNAME, COL_REMARK = 2, 3, 4, 5, 6, 7
TBD = re.compile(r"TBD|待补充|待定", re.I)
NONE_TOKENS = {"", "—", "-", "–", "无", "none", "n/a", "na"}


# ------------------------------------------------------------------ markdown
def split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells, buf, i = [], "", 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line) and line[i + 1] == "|":
            buf += "|"
            i += 2
            continue
        if line[i] == "|":
            cells.append(buf.strip())
            buf = ""
        else:
            buf += line[i]
        i += 1
    cells.append(buf.strip())
    return cells


def _pipe_tables(text: str):
    """(position, header cells, data rows) of every pipe table."""
    lines = text.splitlines(keepends=True)
    starts, pos = [], 0
    for line in lines:
        starts.append(pos)
        pos += len(line)
    lines = [line.rstrip("\r\n") for line in lines]
    i = 0
    while i < len(lines):
        if lines[i].lstrip().startswith("|") and i + 1 < len(lines) \
                and re.match(r"^\s*\|?[\s\-:|]+\|?\s*$", lines[i + 1]) and "-" in lines[i + 1]:
            header, rows, j = split_row(lines[i]), [], i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows.append(split_row(lines[j]))
                j += 1
            yield starts[i], header, rows
            i = j
        else:
            i += 1


class _HtmlTable(HTMLParser):
    """Rows of one HTML table (the outermost; a table nested in a cell only adds its text to that cell). A cell
    spanning several columns is followed by empty cells, so a two-column field table keeps two columns."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.depth, self.cell, self.span = 0, None, 1

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
        elif self.depth == 1 and tag == "tr":
            self.rows.append([])
        elif self.depth == 1 and tag in ("td", "th") and self.rows:
            self.cell, span = [], dict(attrs).get("colspan") or "1"
            self.span = int(span) if span.isdigit() else 1
        elif tag in ("br", "p", "div", "li") and self.cell is not None:      # lines of a cell stay apart
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag == "table":
            self.depth -= 1
        elif self.depth == 1 and tag in ("td", "th") and self.cell is not None:
            self.rows[-1] += [" ".join("".join(self.cell).split())] + [""] * (self.span - 1)
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def html_tables(text: str):
    """(position, header cells, data rows) of every HTML table: Word documents converted to Markdown keep tables
    with merged cells as HTML (项目信息 / docconv, pandoc), and a company SRS has its requirement tables so."""
    for m in re.finditer(r"<table\b.*?</table\s*>", text, flags=re.I | re.S):
        chunk, opened = m.group(0), m.group(0).lower().count("<table")
        end = m.end()
        while opened > chunk.lower().count("</table"):         # nested tables: extend to the matching end
            nxt = re.search(r"</table\s*>", text[end:], flags=re.I)
            if not nxt:
                break
            chunk += text[end:end + nxt.end()]
            end += nxt.end()
        parser = _HtmlTable()
        parser.feed(chunk)
        rows = [r for r in parser.rows if any(c for c in r)]
        if rows:
            yield m.start(), rows[0], rows[1:]


def iter_tables(text: str):
    """(header cells, data rows) of every table, pipe or HTML, in document order."""
    found = list(_pipe_tables(text)) + list(html_tables(text))
    for _, header, rows in sorted(found, key=lambda t: t[0]):
        yield header, rows


def plain(cell: str) -> str:
    """Cell text without Markdown emphasis, code marks and HTML line breaks."""
    s = re.sub(r"<br\s*/?>", " ", cell or "", flags=re.I)
    return re.sub(r"[`*]", "", s).strip()


def col(header: list[str], pattern: str) -> int | None:
    rx = re.compile(pattern, re.I)
    return next((k for k, h in enumerate(header) if rx.search(plain(h))), None)


def expand_ranges(text: str) -> str:
    """`OXY_SRS_O2_001~003` -> `OXY_SRS_O2_001, OXY_SRS_O2_002, OXY_SRS_O2_003` (also `X_001~X_003`, `～`).
    The short form keeps the prefix of the first ID and the width of its number."""
    def rep(m: re.Match) -> str:
        pre, a, pre2, b = m.group(1), m.group(2), m.group(3), m.group(4)
        if pre2 and pre2 != pre:
            return m.group(0)
        lo, hi = int(a), int(b)
        if hi < lo or hi - lo > 500:
            return m.group(0)
        return ", ".join(f"{pre}{n:0{len(a)}d}" for n in range(lo, hi + 1))
    # the prefix may hold dots (a project segment like GEN-PLATA1.0 in HODM-SWRD-GEN-PLATA1.0-BTN-00001~00003)
    return re.sub(r"(?<![A-Za-z0-9_.\-])([A-Za-z][A-Za-z0-9_.\-]*?)(\d+)\s*[~～]\s*([A-Za-z][A-Za-z0-9_.\-]*[_\-])?(\d+)(?![\d])",
                  rep, text or "")


def find_ids(cell: str, known: list[str]) -> list[str]:
    """The IDs of `known` that the cell names (ranges expanded, whole tokens only), in the order of `known`."""
    text = expand_ranges(plain(cell))
    return [k for k in known if re.search(rf"(?<![A-Za-z0-9_.\-]){re.escape(k)}(?![A-Za-z0-9_.\-])", text)]


def first_id(cell: str) -> tuple[str, str]:
    """('SR-01-001', '制氧') from 'SR-01-001 制氧' — the leading token and the rest."""
    s = plain(cell)
    m = re.match(r"([A-Za-z0-9][A-Za-z0-9_.\-]*\d[A-Za-z0-9_.\-]*)\s*[:：\-–—]?\s*(.*)$", s)
    return (m.group(1), m.group(2).strip()) if m else (s, "")


def is_id(s: str) -> bool:
    return bool(s) and not TBD.search(s) and s.lower() not in NONE_TOKENS and not re.search(r"\s", s) \
        and bool(re.search(r"\d", s))


@dataclass
class Req:
    id: str
    title: str = ""
    fields: dict[str, str] = field(default_factory=dict)


REQ_ID_KEY = r"^(需求\s*ID|Req(uirement)?\s*ID)"


def two_columns(header: list[str], rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """A requirement table as the Word template lays it out -- 「需求ID | X」 across the width, 「类型 | A | 需求成熟度 | B」
    two fields in a row -- as 字段 | 值 pairs. Any other table comes back unchanged: a list of requirements has a
    title, not an ID, after its 需求ID."""
    if len(header) < 3 or not re.match(REQ_ID_KEY, plain(header[0]), re.I) or not is_id(plain(header[1])):
        return header, rows
    pairs = [[r[k], r[k + 1] if k + 1 < len(r) else ""] for r in [header] + rows
             for k in range(0, len(r), 2) if plain(r[k])]
    return pairs[0], pairs[1:]


def parse_requirements(text: str, *, keep_duplicates=False) -> list[Req]:
    """Requirements of an SRS in either form: one table per requirement (字段 | 值; an SRS converted from Word may
    have two fields in a row) or one table with a 需求ID column and one row per requirement."""
    out: list[Req] = []
    seen = set()
    for header, rows in iter_tables(text):
        header, rows = two_columns(header, rows)
        k = col(header, REQ_ID_KEY)
        # Historical two-cell definition with the ID in the header itself.
        if len(header) == 2 and k == 0 and is_id(plain(header[1])):
            k = None
        if len(header) == 2 and k is None:                     # 字段 | 值
            pairs = rows if re.match(r"^(字段|field)", plain(header[0]), re.I) else [header] + rows
            kv = {plain(r[0]): (r[1] if len(r) > 1 else "") for r in pairs if r}
            rid = next((plain(v) for key, v in kv.items() if re.match(REQ_ID_KEY, key, re.I)), "")
            if is_id(rid) and (keep_duplicates or rid not in seen):
                seen.add(rid)
                title = next((plain(v) for key, v in kv.items() if re.match(r"^(标题|title)", key, re.I)), "")
                out.append(Req(rid, title, kv))
        elif k is not None:
            t = col(header, r"^(标题|title)")
            for r in rows:
                if k >= len(r):
                    continue
                rid = plain(r[k])
                if is_id(rid) and (keep_duplicates or rid not in seen):
                    seen.add(rid)
                    kv = {plain(h): (r[j] if j < len(r) else "") for j, h in enumerate(header)}
                    out.append(Req(rid, plain(r[t]) if t is not None and t < len(r) else "", kv))
    if not out:
        # Trace-only imports may contain just field rows without a Markdown separator.
        for line in text.splitlines():
            row = split_row(line)
            if len(row) == 2 and re.fullmatch(REQ_ID_KEY, plain(row[0]), re.I):
                rid = plain(row[1])
                if is_id(rid) and (keep_duplicates or rid not in seen):
                    seen.add(rid)
                    out.append(Req(rid, "", {"需求ID": rid}))
    return out


def field_of(req: Req, pattern: str) -> str:
    rx = re.compile(pattern, re.I)
    return next((v for key, v in req.fields.items() if rx.search(key)), "")


COVER_LABEL = re.compile(r"(?:^|(?<=[\s;；,，。|]))(?:覆盖)?(系统需求|系统架构)\s*(?:System\s+(?:Req(?:uirement)?s?|Arch(?:itecture)?))?\s*[:：]\s*", re.I)


def split_cover(cell: str) -> tuple[str, str]:
    """(system requirements, system architecture) of a 覆盖需求 cell. A template with this one trace field holds both,
    each on its own line: `系统需求：SYS-0001<br>系统架构：FB01, SYS_INT_06`. A cell without the labels is all system
    requirements, as before."""
    s = plain(cell)
    marks = list(COVER_LABEL.finditer(s))
    if not marks:
        return s, ""
    part = {"系统需求": [s[:marks[0].start()]], "系统架构": []}
    for m, nxt in zip(marks, marks[1:] + [None]):
        part[m.group(1)].append(s[m.end():nxt.start() if nxt else len(s)])
    return tuple(" ".join(x.strip(" ;；") for x in part[k] if x.strip(" ;；")) for k in ("系统需求", "系统架构"))


def parse_components(text: str) -> list[dict]:
    """[{id, name, impl}] from the table with a 组件ID column and a 实现需求 column."""
    for header, rows in iter_tables(text):
        ci, ii = col(header, r"组件\s*ID|component\s*id|模块\s*ID|module\s*id"), col(header, r"实现需求|implements|覆盖需求|^requirements?$")
        if ci is None or ii is None:
            continue
        ni = col(header, r"组件名|名称|name")
        ni = ni if ni is not None and ni != ci else (ci + 1 if ci + 1 < len(header) and ci + 1 != ii else None)
        out, seen = [], set()
        for r in rows:
            if max(ci, ii) >= len(r):
                continue
            cid = plain(r[ci])
            if not cid or cid.lower() in NONE_TOKENS or cid in seen:
                continue
            seen.add(cid)
            out.append({"id": cid, "name": plain(r[ni]) if ni is not None and ni < len(r) else "", "impl": r[ii]})
        if out:
            return out
    return []


# ------------------------------------------------------------------ the template
@dataclass
class Row:
    left_id: str
    left_name: str
    rights: list[tuple[str, str]] = field(default_factory=list)
    remark: str = ""


def find_sheet(wb, *keywords: str):
    """The first sheet whose title holds every keyword (case-insensitive)."""
    for ws in wb.worksheets:
        if all(k.lower() in ws.title.lower() for k in keywords):
            return ws
    return None


def _row_styles(ws) -> dict[int, object]:
    return {c: copy.copy(ws.cell(FIRST_ROW, c)._style) for c in range(COL_NO, COL_REMARK + 1)}


def clear_data(ws) -> None:
    for rng in list(ws.merged_cells.ranges):
        if rng.min_row >= FIRST_ROW and rng.min_col <= COL_REMARK:
            ws.unmerge_cells(str(rng))
    for r in range(FIRST_ROW, ws.max_row + 1):
        for c in range(COL_NO, COL_REMARK + 1):
            cell = ws.cell(r, c)
            cell.value = None
            cell.comment = None


def fill_sheet(ws, rows: list[Row], n_left: int, n_right: int, n_traced: int) -> None:
    """Write the rows and the statistics (J4..J6; J7 = J6/J4 as a formula) into a cleared template sheet."""
    from openpyxl.styles import Alignment
    styles = _row_styles(ws)
    clear_data(ws)
    r, n = FIRST_ROW, 0
    for row in rows:
        span = max(1, len(row.rights))
        n += 1 if row.left_id else 0
        for k in range(span):
            for c, st in styles.items():
                ws.cell(r + k, c)._style = copy.copy(st)
            if k < len(row.rights):
                ws.cell(r + k, COL_RID, row.rights[k][0])
                ws.cell(r + k, COL_RNAME, row.rights[k][1])
        if row.left_id:
            ws.cell(r, COL_NO, n)
            ws.cell(r, COL_LID, row.left_id)
            ws.cell(r, COL_LNAME, row.left_name)
        if row.remark:
            ws.cell(r, COL_REMARK, row.remark)
        if span > 1:
            for c in (COL_NO, COL_LID, COL_LNAME, COL_REMARK):
                ws.merge_cells(start_row=r, start_column=c, end_row=r + span - 1, end_column=c)
                a = ws.cell(r, c).alignment
                ws.cell(r, c).alignment = Alignment(horizontal=a.horizontal, vertical="center", wrap_text=True)
        r += span
    ws["J4"], ws["J5"], ws["J6"] = n_left, n_right, n_traced
    ws["J7"] = "=IF(J4=0,0,J6/J4)"
    ws["J7"].number_format = "0.0%"


def _history_sheet(wb):
    """(sheet, header row) of the document's revision history (日期 | 版本 | 作者 | 变更履历 | 文档状态 from column B)."""
    ws = find_sheet(wb, "修订履历") or find_sheet(wb, "revision history")
    if ws is None:
        return None, None
    head = next((r for r in range(1, min(ws.max_row, 20) + 1)
                 if "日期" in str(ws.cell(r, 2).value or "") or "date" in str(ws.cell(r, 2).value or "").lower()), None)
    return ws, head


def clear_revisions(wb) -> int:
    """Empty the revision history rows (a matrix generated from another project's file carries that project's
    history); returns how many rows were cleared."""
    ws, head = _history_sheet(wb)
    if head is None:
        return 0
    n, r = 0, head + 1
    while ws.cell(r, 2).value not in (None, ""):
        for c in range(2, 7):
            ws.cell(r, c).value = None
        n, r = n + 1, r + 1
    return n


def add_revision(wb, version: str = "V0.1", change: str = "", status: str = "草稿", author: str = "") -> None:
    """One line in the document's revision history (日期 | 版本 | 作者 | 变更履历 | 文档状态), below the header.
    A last line of the same version is updated in place (a matrix generated again for the same document version
    does not pile up lines); `change` defaults to 新建 for the first line and 更新 afterwards."""
    ws, head = _history_sheet(wb)
    if head is None:
        return
    r = head + 1
    while ws.cell(r, 2).value not in (None, ""):
        r += 1
    if r > head + 1 and str(ws.cell(r - 1, 3).value or "").strip() == version:
        r -= 1
    change = change or ("新建" if r == head + 1 else "更新")
    for c, v in zip(range(2, 7), (_dt.date.today().isoformat(), version, author, change, status)):
        ws.cell(r, c, v)


def fill_cover(wb, project: str, subtitle: str = "") -> list[str]:
    """Write the project name (and a subtitle line such as `SRS V0.3 / Sys V0.2`) on the cover and above the
    revision history, keeping the template's title (…追溯矩阵 / …Traceability Matrix). Returns the project names
    found there that differ from `project` — a sign that the "template" was another project's matrix (a changed
    subtitle of the same project is not reported)."""
    found: list[str] = []
    title_rx = re.compile(r"[^\s]*追溯矩阵|traceability\s+matrix", re.I)
    cover = find_sheet(wb, "封面") or find_sheet(wb, "cover")
    done = False
    for row in (cover.iter_rows() if cover is not None else []):
        for c in row:
            v = c.value
            if done or not isinstance(v, str) or not title_rx.search(v):
                continue
            lines = v.split("\n")
            first = next(k for k, x in enumerate(lines) if title_rx.search(x))
            keep = [x for x in lines if title_rx.search(x)]
            old_project = " ".join(x.strip() for x in lines[:first] if x.strip())
            if old_project and old_project != project:
                found.append(old_project)
            c.value = "\n".join([project] + keep + ([subtitle] if subtitle else []))
            done = True
    ws, head = _history_sheet(wb)
    for r in range(1, head or 1):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(r, c).value
            m = title_rx.search(v) if isinstance(v, str) else None
            if not m:
                continue
            prefix, title = v[:m.start()].strip(), v[m.start():].strip()
            if prefix and prefix != project:
                found.append(prefix)
            ws.cell(r, c).value = f"{project} {title}"
            if subtitle and r + 1 < head:
                ws.cell(r + 1, c).value = subtitle
            return found
    return found


def coverage(traced: int, total: int) -> float:
    return round(traced / total * 100, 1) if total else 0.0
