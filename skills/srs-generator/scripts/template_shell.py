#!/usr/bin/env python3
"""Word output on a company template ("套壳", user decision 2026-12-19): the template's cover, revision pages, table of
contents, header / footer and styles are kept, its example body is replaced by the generated document.

The SRS and the SAD adapt to the template they are given (template_spec.py, sad_spec.py) and stop only when that is
impossible. The SWDD has a fixed body, aligned with 软件详细设计规格说明书 V1.4: a template without its chapters gets a
clear "not adapted yet" (exit code 3 from the build script), one that says more or something else is used and the
differences are named (template_diff.py). The forms are named by their documents, not by their company numbers (they
change).

Shared by srs-generator, sad-generator and swdd-generator; the three copies must stay identical (a test checks it).
The templates themselves are never shipped with the skills (company documents).

    python template_shell.py --check srs <template.doc|.docx> [<cache dir for a converted .doc>]
                                                                   # {"ok": ..., "problems": [...]} as JSON
"""
from __future__ import annotations

import copy
import datetime as dt
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

# the forms the skills are aligned with: their level-1 chapters, in order (a keyword of each)
FORMS = {
    "srs": {"form": "软件需求规格说明书 V3.1", "chapters": ("引言", "产品总览", "软件总体", "功能需求", "非功能需求",
                                                           "非易失性存储器", "行业要求")},
    "sad": {"form": "软件架构设计规格说明书 V2.1", "chapters": ("引言", "术语和缩写", "系统描述", "设计约束", "实时分析",
                                                             "备选方案", "架构设计", "软件组件", "时序管理")},
    "swdd": {"form": "软件详细设计规格说明书", "chapters": ("组件设计",)},
}
# the documents whose header keeps the form's 文件编号 (user request 2026-12-25: the SRS); the others leave it empty
KEEP_NUMBER = ("srs",)
# the documents whose skill adapts to the template it is given instead of requiring the aligned form (user requests
# 2026-12-28 and 2026-12-29) -> the module beside this file that reads the template's structure
ADAPTIVE = {"srs": "template_spec", "sad": "sad_spec"}
# front-matter pages that are not chapters even though they sit at outline level 1
NOT_CHAPTERS = ("目录", "contents", "说明页", "instructions")
# the cover's title lines: "...规格说明书模板", "... Specification Template", "软件详细设计规格说明书Software ... Specification"
TITLE_RE = re.compile(r"(说明书|规范|Specification)\s*(模[板版]|[Tt]empl\s*ate)?\s*$")


class ShellError(Exception):
    """The template cannot be used (not found, not convertible, or its chapters do not match the aligned form)."""


# ------------------------------------------------------------------ reading the template
def to_docx(path: str | Path, workdir: str | Path | None = None) -> Path:
    """A .doc template as .docx (python-docx reads only .docx): LibreOffice when installed, else Word."""
    path = Path(path)
    if not path.is_file():
        raise ShellError(f"模板不存在：{path}")
    if path.suffix.lower() == ".docx":
        return path
    if path.suffix.lower() != ".doc":
        raise ShellError(f"模板要是 .doc 或 .docx：{path.name}")
    out = Path(workdir or tempfile.mkdtemp(prefix="tpl_"))
    out.mkdir(parents=True, exist_ok=True)
    dst = out / (path.stem + ".docx")
    if dst.is_file() and dst.stat().st_mtime >= path.stat().st_mtime:
        return dst
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        subprocess.run([soffice, "--headless", "--convert-to", "docx", "--outdir", str(out), str(path)],
                       capture_output=True, text=True, timeout=300)
    elif os.name == "nt":
        ps = ("$ErrorActionPreference='Stop'; $w = New-Object -ComObject Word.Application; $w.Visible = $false; "
              "try { $d = $w.Documents.Open($env:SRC, $false, $true); $d.SaveAs2($env:DST, 16); $d.Close(0) } "
              "finally { $w.Quit() }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=300,
                       env={**os.environ, "SRC": str(path), "DST": str(dst)})
    if not dst.is_file():
        raise ShellError("模板是 .doc，需要 Word 或 LibreOffice 转成 .docx（也可以先在 Word 里另存为 .docx）")
    return dst


def outline_level(p: Paragraph) -> int | None:
    """The paragraph's outline level (0 = chapter), from the paragraph or its style chain."""
    ppr = p._p.pPr
    if ppr is not None and ppr.find(qn("w:outlineLvl")) is not None:
        return int(ppr.find(qn("w:outlineLvl")).get(qn("w:val")))
    st = p.style
    while st is not None:
        x = st.element.find(qn("w:pPr"))
        if x is not None and x.find(qn("w:outlineLvl")) is not None:
            return int(x.find(qn("w:outlineLvl")).get(qn("w:val")))
        st = st.base_style
    return None


def _paragraphs(doc: docx.Document) -> list[tuple[int, Paragraph]]:
    """(index among the body's children, paragraph) of the body's top-level paragraphs."""
    return [(i, Paragraph(el, doc)) for i, el in enumerate(doc.element.body) if el.tag == qn("w:p")]


def _is_chapter(p: Paragraph) -> bool:
    text = p.text.strip()
    return outline_level(p) == 0 and bool(text) and not any(w in text.lower() for w in NOT_CHAPTERS)


# ------------------------------------------------------------------ what a template asks for (编写说明)
def _plain(s: str) -> str:
    return re.sub(r"[\s:：]+", "", re.sub(r"\*\*|`|<br\s*/?>", "", s or "").replace("（", "(").replace("）", ")")).lower()


def remarks(doc: docx.Document) -> dict[str, str]:
    """{comment id: text} of a template: some templates write their instructions as comments (批注)."""
    from lxml import etree
    for rel in doc.part.rels.values():
        if rel.reltype.endswith("/comments") and not rel.is_external:
            root = etree.fromstring(rel.target_part.blob)
            return {c.get(qn("w:id")): " ".join("".join(t.text or "" for t in c.iter(qn("w:t"))).split())
                    for c in root.iter(qn("w:comment"))}
    return {}


def beside(el, comments: dict[str, str]) -> list[str]:
    """What stands at a paragraph or table of a template and is not in its text: its comments, and text boxes that hold
    a sentence (the labels of a drawn example are no instruction)."""
    out = [f"批注：{comments[i]}" for i in (r.get(qn("w:id")) for r in el.iter(qn("w:commentReference"))) if comments.get(i)]
    for box in el.iter(qn("w:txbxContent")):
        text = " ".join("".join(t.text or "" for t in box.iter(qn("w:t"))).split())
        if len(_plain(text)) >= 10:
            out.append(text)
    return list(dict.fromkeys(out))              # a text box is stored twice, for new and for old versions of Word


def asks(section: dict) -> str:
    """What a template says should stand in a section: its instructions, the tables and the figures it shows there."""
    said = [g for g in section["guide"] if _plain(g) not in ("", "na")]
    for t in section["tables"]:
        cells = t.get("fields") or next((r for r in t["rows"] if any(c.strip() for c in r)), [])
        if any(c.strip() for c in cells):
            said.append("表（" + " | ".join(c for c in cells if c.strip()) + "）")
    said += [f"图表题注「{c}」" for c in section.get("captions") or []]
    text = "；".join(x.rstrip("。；; ") for x in said)
    return text[:600] + "…" if len(text) > 600 else text


def unwritten(section: dict, own: list[str], below: list[str] = (), parent: bool = False) -> str:
    """Why a section the skill's own structure does not have is not written yet, "" when it is. `own`: its lines in the document, `below`:
    those of its subsections, `parent`: the template divides it (its subsections are looked at one by one)."""
    words = [x.strip() for x in [*own, *below] if x.strip()]
    if not words:
        return "" if parent else "还没有内容"
    said = [x for x in (_plain(re.sub(r"^批注：", "", g)) for g in section["guide"]
                      if not g.rstrip().endswith((":", "："))) if len(x) >= 4]
    title = _plain(section["title"])
    for x in own:
        gap = re.search(r"TBD(?:-?待补充)?[:：-]?(.*)$", x)
        text = _plain((gap.group(1) if gap else x).strip(" 【】[]>*-|"))
        if gap and text in ("", title) and len(words) == 1:      # not one open value of a table
            return "只写了待补充，没有写缺什么"
        if any(text == g or (len(text) >= 20 and g.startswith(text)) or (len(g) >= 15 and g in text) for g in said):
            return "照抄了模板的编写说明"
    table = any(sum(bool(c.strip()) for c in r) > 1 for t in section["tables"] for r in t["rows"][:2])
    if table and not any(x.startswith("|") for x in words) and not re.search(r"TBD|\bNA\b|N/A|不涉及|不适用", " ".join(words)):
        return "缺编写说明里的表"
    return ""


# A template mixes what it asks for with examples of it (user request 2026-12-30): an example shows which aspects to
# write about and in what form; what it says belongs to another project.
_LEADS = re.compile(r"(主要实现|mainly implements|例子|例如|示例|样例|比如|for example|examples?|e\.g\.)[^。；;]{0,12}[:：】\]]?\s*$", re.I)
_CAPTION = re.compile(r"^(图|表|figure|table)\s*\d+([-.]\d+)*\b", re.I)
_ASKING = re.compile(r"^(本节|本章|下表|下图(?!说明|显示|是)|请|注意|应|需|必须|如果|对于|这里|描述|说明|列出|总结|识别|标识|然后|每个|在所有|软件架构师|"
                     r"this (section|chapter)|the following (table|figure)|note|please|describe|list|if )", re.I)


def explain(section: dict) -> list[tuple[str, str]]:
    """[("要求" or "示例", text)] of a section's instructions: what follows 「例子有:」 up to the next sentence that asks
    for something is an example. Told by the wording only: in doubt the template itself is read."""
    out, sample = [], False
    for g in section["guide"]:
        if sample and _ASKING.match(g):
            sample = False
        if _CAPTION.match(g):                        # what follows a sample figure explains that figure
            sample = True
        out.append(("示例" if sample and not g.startswith("批注：") else "要求", g))
        if _LEADS.search(g):
            sample = True
    return out


def sample_rows(rows: list[list[str]], head: int = 0) -> list[list[str]]:
    """The filled-in rows of a template's table below its heading row; tool remarks (「<clear then add …>」) are none."""
    return [r for r in rows[head + 1:] if sum(bool(c.strip()) for c in r) > 1
            and not any(c.lstrip()[:1] in ("<", "＜", "{") for c in r if c.strip())]


def shown_examples(section: dict) -> list[str]:
    """Lines for `show`: the sample rows of the tables and how many sample figures there are."""
    out = []
    for t in section["tables"]:
        for r in (t.get("samples") or [])[:3]:
            text = " | ".join(r)
            out.append("示例行：" + (text[:240] + "…" if len(text) > 240 else text))
    if section.get("pictures"):
        out.append(f"示例图：{section['pictures']} 张。打开模板看画了哪些元素、怎样标注，照它的画法画本项目的图")
    return out


HOW_TO_READ = ("要求：照做。表头、示例行、示例图：说明要写哪些方面、用什么格式；示例里的名称、数值、条目是别的项目的，不照搬，"
               "本项目没有的方面不为了凑数去写。模板和 skill 自己的写法不同时，以模板为准。")


def copied(section: dict, lines: list[str]) -> list[str]:
    """Rows and lines of a document that say word for word what the template gives as an example."""
    if re.search(r"术语|缩写|terms|abbreviation", section["title"], re.I):
        return []                                    # the same abbreviation means the same everywhere
    rows = {tuple(_plain(c) for c in r) for t in section["tables"] for r in t.get("samples") or []}
    said = {_plain(g).lstrip("-•") for kind, g in explain(section) if kind == "示例"}
    out = []
    for n, x in enumerate(lines):
        if x.lstrip().startswith("|") and (not n or not lines[n - 1].lstrip().startswith("|")) and re.search(
                r"^\|[\s:|-]+$", lines[n + 1].strip() if n + 1 < len(lines) else "") and x.count("|") > 3:
            continue                                 # the heading row is the template's by intent
        cells = [c.strip() for c in x.strip().strip("|").split("|")] if x.lstrip().startswith("|") else [x.strip()]
        plain = [_plain(c) for c in cells]
        core = [c for c in plain if len(c) > 1 and not c.isdigit()]
        if len(core) > 1 and any(sum(c in r for c in core) == len(core) for r in rows) \
                or len(cells) == 1 and len(plain[0]) >= 6 and plain[0].lstrip("-•*") in said:
            out.append(" | ".join(c for c in cells if c))
    return out


def copied_note(title: str, found: list[str]) -> str:
    return (f"「{title}」有 {len(found)} 处和模板的示例一字不差：{'；'.join(x[:40] for x in found[:3])}"
            + ("……" if len(found) > 3 else "") + "。示例只示范写哪些方面和格式，确认是不是本项目的内容，不是就改写或删掉")


def lacking(section: dict, why: str) -> str:
    """The finding for a section the skill's own structure does not have (`why` "": it is not there)."""
    said = asks(section)
    return (f"模板章节「{section['title']}」{why}" if why else f"缺少模板章节「{section['title']}」") \
        + (f"；编写说明：{said}" if said else "；模板没有写说明，按标题的含义写")


def check(doc: docx.Document, kind: str) -> list[str]:
    """Problems that keep the template from being used for `kind` (empty when its chapters match the form)."""
    if kind in ADAPTIVE:                         # any template the skill can adapt to is accepted
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            spec = importlib.import_module(ADAPTIVE[kind])
        except ImportError:                      # the other skills' copy of this file: chapters checked as below
            spec = None
        if spec:
            try:
                spec.from_document(doc)
            except spec.SpecError as e:
                return [str(e)]
            return []
    form = FORMS[kind]
    found = [p.text.strip() for _, p in _paragraphs(doc) if _is_chapter(p)]
    want = list(form["chapters"])
    k = 0
    for text in found:
        if k < len(want) and want[k] in text:
            k += 1
    if k == len(want):
        return []
    return [f"模板的一级章节与 skill 适配的 {form['form']} 不一致，这个版本的模板还没有适配：缺少或顺序不同的章节"
            f"「{want[k]}」；模板里的一级章节：{'、'.join(t[:16] for t in found[:12]) or '（没有识别到）'}"]


def check_file(kind: str, template: str | Path, workdir: str | Path | None = None) -> list[str]:
    try:
        return check(docx.Document(str(to_docx(template, workdir))), kind)
    except ShellError as e:
        return [str(e)]
    except Exception as e:                       # a broken or password-protected file
        return [f"打不开模板 {Path(template).name}：{e}"]


# ------------------------------------------------------------------ the shell
def heading_styles(doc: docx.Document) -> tuple[dict[int, str], dict[int, object]]:
    """({level (1 = chapter): the style the template's own body uses for headings of that level},
    {level: the direct run formatting of its first such heading}): some forms put bold / size on the heading text
    itself rather than in the style (037's HR标题1 is not bold), so the style alone would look different."""
    styles: dict[int, str] = {}
    looks: dict[int, object] = {}
    body = False                                 # the front matter's headings (目录, 说明页, 修订记录) are not the body's
    for _, p in _paragraphs(doc):
        body = body or _is_chapter(p)
        lv = outline_level(p)
        if not body or lv is None or not p.text.strip() or p.style.name.lower() in ("title", "toc heading") \
                or not _is_body(p):
            continue
        if lv + 1 not in styles:
            styles[lv + 1] = p.style.name
            run = next((r for r in p.runs if r.text.strip()), None)
            if run is not None and run._r.rPr is not None:
                looks[lv + 1] = copy.deepcopy(run._r.rPr)
    return styles, looks


def _is_body(p: Paragraph) -> bool:
    """Not a table-of-contents line (toc 1, toc 2 ...)."""
    return not p.style.name.lower().startswith("toc")


def _style(doc: docx.Document, name: str):
    for s in doc.styles:
        try:
            if s.name == name:
                return s
        except Exception:
            pass
    return None


def no_numbering(paragraph: Paragraph) -> None:
    """Cancel the heading style's own multilevel number: the generated text carries its section number already
    (without this Word paints a second number in front, offset by one)."""
    ppr = paragraph._p.get_or_add_pPr()
    for old in ppr.findall(qn("w:numPr")):
        ppr.remove(old)
    num = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    nid = OxmlElement("w:numId")
    nid.set(qn("w:val"), "0")
    num.append(ilvl)
    num.append(nid)
    pstyle = ppr.find(qn("w:pStyle"))
    if pstyle is not None:
        pstyle.addnext(num)
    else:
        ppr.insert(0, num)


def _set_text(p: Paragraph, text: str) -> None:
    """Replace a paragraph's text keeping the first run's formatting (fields such as DOCPROPERTY are dropped)."""
    runs = p.runs
    for el in list(p._p):
        if el.tag in (qn("w:r"), qn("w:hyperlink"), qn("w:fldSimple")):
            if not runs or el is not runs[0]._r:
                p._p.remove(el)
    if runs:
        runs[0].text = text
    else:
        p.add_run(text)


def _strip_template_word(text: str) -> str:
    t = re.sub(r"\s*模[板版]$", "", text.strip())
    t = re.sub(r"\s*[Tt]empl\s*ate\s*$", "", t)
    return t.strip()


def _fill_cover(doc: docx.Document, front: list, meta: dict) -> None:
    """The cover's title says 模板 / Template: drop the word; add the project under the last title line."""
    titles = []
    for el in front:
        if titles and "修订" in "".join(el.itertext()):         # the cover ends where the revision pages begin
            break
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            if TITLE_RE.search(p.text.strip()):
                titles.append(p)
        elif el.tag == qn("w:tbl"):
            for row in docx.table.Table(el, doc).rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        if TITLE_RE.search(p.text.strip()) and p not in titles:
                            titles.append(p)
    for p in titles:
        new = _strip_template_word(p.text)
        if new != p.text.strip():             # untouched otherwise: a title may mix run sizes (中文大字 + English)
            _set_text(p, new)
    if titles and meta.get("project"):
        last = titles[-1]
        new = OxmlElement("w:p")
        last._p.addnext(new)
        para = Paragraph(new, last._parent)
        if last._p.pPr is not None:
            new.insert(0, copy.deepcopy(last._p.pPr))
        run = para.add_run(meta["project"])
        src = last.runs[0] if last.runs else None
        run.bold = True if src is None else src.bold
        size = src.font.size if src is not None else None
        run.font.size = min(size, Pt(16)) if size else Pt(16)      # under the title, not as large as it
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER


def _column(header: str) -> str:
    h = header.lower().replace("\n", " ")
    if "日期" in h or "date" in h:
        return "date"
    if "内容" in h or "change" in h or "modify c" in h or "描述" in h:
        return "change"
    if "作者" in h or "author" in h or "修改人" in h or "modifier" in h or "modified by" in h:
        return "author"
    if "版本" in h or "revision" in h or "version" in h or "rev." in h:
        return "version"
    if "序号" in h or h.startswith("no"):
        return "no"
    return ""


def _fill_revision(doc: docx.Document, front: list, meta: dict) -> None:
    """The document revision history (the table after 文档修订 / Doc(ument) revision): its rows are the template's
    own examples or empty; they become meta["history"] (one row per version, oldest first, kept in the source
    Markdown) or, without it, a single row for this draft. Rows are added when the history is longer."""
    label = False
    for el in front:
        text = "".join(el.itertext())
        if el.tag == qn("w:p") and re.search(r"文档修订|doc(ument)?\s+revision", text, re.I):
            label = True
            continue
        if el.tag == qn("w:tbl") and label:
            t = docx.table.Table(el, doc)
            cols = [_column(c.text) for c in t.rows[0].cells]
            history = meta.get("history") or [{"version": meta.get("version", ""),
                                               "change": meta.get("change", "初稿 Initial draft"),
                                               "author": meta.get("author", ""), "date": meta.get("date", "")}]
            while len(t.rows) - 1 < len(history):
                t._tbl.append(copy.deepcopy(t.rows[-1]._tr))
            rows_values = [{"no": str(n), **h} for n, h in enumerate(history, 1)]
            for r, row in enumerate(t.rows[1:]):
                for j, cell in enumerate(row.cells):
                    values = rows_values[r] if r < len(rows_values) else {}
                    value = values.get(cols[j], "") if j < len(cols) else ""
                    for extra in cell.paragraphs[1:]:
                        extra._p.getparent().remove(extra._p)
                    _set_text(cell.paragraphs[0], value)
            return


def _update_fields_on_open(doc: docx.Document) -> None:
    settings = doc.settings.element
    el = settings.find(qn("w:updateFields"))
    if el is None:
        el = OxmlElement("w:updateFields")
        settings.append(el)
    el.set(qn("w:val"), "true")


def open_shell(template: str | Path, kind: str, meta: dict, workdir: str | Path | None = None):
    """(document, heading style of a level) — the template with its body removed, ready for the generated one.
    Raises ShellError when the template is not the aligned form."""
    doc = docx.Document(str(to_docx(template, workdir)))
    problems = check(doc, kind)
    if problems:
        raise ShellError("；".join(problems))
    styles, looks = heading_styles(doc)
    body = doc.element.body
    children = list(body)
    first = next(i for i, p in _paragraphs(doc) if _is_chapter(p))
    front = children[:first]
    # a page that explains how to use the template (032's 说明页) is not part of a document
    keep, skip = [], False
    for el in front:
        if el.tag == qn("w:p"):
            p = Paragraph(el, doc)
            if outline_level(p) == 0 and p.text.strip():
                skip = any(w in p.text.lower() for w in ("说明页", "instructions"))
        if skip and not el.findall(".//" + qn("w:sectPr")):
            body.remove(el)
        else:
            keep.append(el)
    for el in children[first:]:
        if el.tag != qn("w:sectPr"):
            body.remove(el)
    meta = {"version": "V0.1", "date": dt.date.today().isoformat(), **{k: v for k, v in meta.items() if v}}
    _fill_cover(doc, keep, meta)
    _fill_revision(doc, keep, meta)
    # header 文件编号 / 版本 / 编制日期 and the cover's 发布 / 实施 dates belong to this document (doc_fields.py);
    # the SRS keeps the form's 文件编号 (user request 2026-12-25)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import doc_fields
    try:
        day = dt.date.fromisoformat(str(meta["date"])[:10])
    except ValueError:
        day = dt.date.today()
    doc_fields.fill_headers(doc, meta["version"], day, keep_number=kind in KEEP_NUMBER)
    doc_fields.clean_cover(doc_fields.cover_elements(doc))
    if meta.get("project"):
        doc.core_properties.title = meta["project"]
    _update_fields_on_open(doc)

    custom = any(not s.lower().startswith("heading") for s in styles.values())

    def heading(level: int):
        """The template's heading style for this level. Deeper levels than the template uses: the built-in
        Heading n when the template's headings are the built-in ones, else its deepest own style (a built-in
        Heading 3 of 16 pt under a custom 14 pt chapter style would turn the hierarchy upside down)."""
        deepest = styles.get(max(styles)) if styles else None
        name = styles.get(level) or (None if custom else (f"Heading {level}" if _style(doc, f"Heading {level}") else None)) \
            or deepest or "Normal"
        return _style(doc, name) or doc.styles["Normal"]

    def dress(paragraph: Paragraph, level: int) -> None:
        """The template's direct formatting of a heading of this level (or the deepest one it has) on our heading."""
        look = looks.get(level)                  # an lxml element: tested with `is None`, never by truth value
        if look is None and looks and level > max(looks):
            look = looks[max(looks)]
        if look is None:
            return
        for run in paragraph.runs:
            old = run._r.rPr
            if old is not None:
                run._r.remove(old)
            run._r.insert(0, copy.deepcopy(look))
    heading.dress = dress
    return doc, heading


def body_style(doc: docx.Document, name: str, fallback: str = "Normal"):
    return _style(doc, name) or _style(doc, fallback) or doc.styles["Normal"]


def main() -> int:
    if len(sys.argv) in (4, 5) and sys.argv[1] == "--check":
        problems = check_file(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) == 5 else None)
        print(json.dumps({"ok": not problems, "form": FORMS[sys.argv[2]]["form"], "problems": problems},
                         ensure_ascii=False))
        return 0 if not problems else 3
    print(__doc__)
    return 2


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
