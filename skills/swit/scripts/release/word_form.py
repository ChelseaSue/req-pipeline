"""Read and fill the Word delivery forms (handover form, test submission checklist) by their labels.

Every edit is made on the runs of a paragraph through a character map, so formatting stays where it was:
  - check boxes are either characters (■ □ ☑ ☐ ☒) or Wingdings symbols (<w:sym w:font="Wingdings 2" w:char="0052"/>);
    an option is the text after its box, found by its name (or its English alias in the English half of a bilingual form);
  - a "lines" cell (修改前内容 / 修改后内容) is rewritten paragraph by paragraph in the formatting of its paragraphs;
  - the "must be submitted" list (a: ... ☑是 ☐否 V1.0  b: ...) is edited item by item: the two boxes and the version
    written after them.
The pictures inside the tables are the signatures and stamps of the previous version: they are removed.
"""
from __future__ import annotations

import copy
import json
import re

import docx
from docx.oxml.ns import qn

from rutil import TODO, is_en, norm, starts

ON_CHARS, OFF_CHARS = '■☑☒✔✓', '□☐'
SYM_ON = {'0052', '0054', '0053', '0050', '00FE', '0028', 'F052', 'F054', 'F053', 'F050', 'F0FE', 'F028'}
SYM_OFF = {'00A3', '00A8', '006F', 'F0A3', 'F0A8', 'F06F'}
W_T, W_SYM, W_TAB, W_BR, W_R = qn('w:t'), qn('w:sym'), qn('w:tab'), qn('w:br'), qn('w:r')
DRAWINGS = (qn('w:drawing'), qn('w:pict'), qn('w:object'))


# ------------------------------------------------------------------ character map of a paragraph
class Para:
    """The visible characters of a paragraph and where each one lives (a w:t offset, a w:sym, a w:tab / w:br)."""

    def __init__(self, p_elm):
        self.p = p_elm
        self.build()

    def build(self):
        self.chars, self.where = [], []
        for r in self.p.iter(W_R):
            for ch in r:
                if ch.tag == W_T:
                    for i, c in enumerate(ch.text or ''):
                        self.chars.append(c)
                        self.where.append(('t', ch, i))
                elif ch.tag == W_SYM:
                    code = (ch.get(qn('w:char')) or '').upper()
                    self.chars.append('☑' if code in SYM_ON else '☐' if code in SYM_OFF else '\ufffd')
                    self.where.append(('sym', ch, 0))
                elif ch.tag == W_TAB:
                    self.chars.append('\t')
                    self.where.append(('tab', ch, 0))
                elif ch.tag == W_BR:
                    self.chars.append('\n')
                    self.where.append(('br', ch, 0))
        self.text = ''.join(self.chars)

    def boxes(self) -> list[int]:
        return [i for i, c in enumerate(self.chars) if c in ON_CHARS + OFF_CHARS + '☑☐' and
                (self.where[i][0] == 'sym' or c in ON_CHARS + OFF_CHARS)]

    def checked(self, i: int) -> bool:
        return self.chars[i] in ON_CHARS or self.chars[i] == '☑'

    def set_box(self, i: int, on: bool):
        kind, elm, off = self.where[i]
        if kind == 'sym':
            font = elm.get(qn('w:font')) or ''
            two = '2' in font
            elm.set(qn('w:char'), ('0052' if two else '00FE') if on else ('00A3' if two else '00A8'))
        else:
            old = elm.text[off]
            square = old in '■□'
            new = ('■' if square else '☑') if on else ('□' if square else '☐')
            elm.text = elm.text[:off] + new + elm.text[off + 1:]
        self.build()

    def replace(self, a: int, b: int, new: str):
        """Replace the visible characters [a, b) (text only: tabs / symbols inside are kept) by new."""
        first = None
        for i in range(b - 1, a - 1, -1):           # right to left keeps the offsets of earlier characters valid
            kind, elm, off = self.where[i]
            if kind != 't':
                continue
            elm.text = elm.text[:off] + elm.text[off + 1:]
            first = (elm, off)
        if first is None:                           # nothing to cut: insert after the character before a
            for i in range(a - 1, -1, -1):
                if self.where[i][0] == 't':
                    first = (self.where[i][1], self.where[i][2] + 1)
                    break
        if first is None:
            raise ValueError('no text run to write into')
        elm, off = first
        elm.text = elm.text[:off] + new + elm.text[off:]
        if elm.text != elm.text.strip():
            elm.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
        self.build()


def set_para_text(p_elm, text: str):
    """The paragraph shows text, in the formatting of its first text run; a leading tab is kept."""
    runs = list(p_elm.iter(W_R))
    lead_tab = False
    for r in runs:
        kids = [c for c in r if c.tag in (W_T, W_SYM, W_TAB, W_BR)]
        if kids and kids[0].tag == W_TAB:
            lead_tab = True
        break
    target = None
    for r in runs:
        if any(c.tag == W_T for c in r):
            target = r
            break
    target = target if target is not None else (runs[0] if runs else None)
    for r in runs:
        for c in list(r):
            if c.tag in (W_T, W_SYM, W_BR) or (c.tag == W_TAB and not (lead_tab and r is runs[0])):
                r.remove(c)
            elif c.tag in DRAWINGS:
                r.remove(c)
    if target is None:
        target = p_elm.makeelement(W_R, {})
        p_elm.append(target)
    t = target.makeelement(W_T, {})
    t.text = text
    t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    target.append(t)


def para_text(p_elm) -> str:
    return Para(p_elm).text


# ------------------------------------------------------------------ locating fields
def unique_cells(row):
    out = []
    for c in row.cells:
        if all(c._tc is not o._tc for o in out):
            out.append(c)
    return out


def cell_text(cell) -> str:
    return '\n'.join(para_text(p._p) for p in cell.paragraphs)


def locate(doc, field: dict) -> list[dict]:
    """Every occurrence of a field: {'lang', 'label_cell', 'cell' (value cell) | 'paras'}."""
    hits = []
    if field.get('where') == 'body':
        for p in doc.paragraphs:
            lab = starts(para_text(p._p).strip(), field['starts'])
            if lab:
                hits.append({'lang': 'en' if is_en(lab) else 'zh', 'paras': [p._p]})
        return hits
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = unique_cells(row)
            for i, c in enumerate(cells):
                txt = cell_text(c).strip()
                if field.get('cell') == 'self':
                    lab = starts(txt, field['starts'])
                    if lab:
                        hits.append({'lang': 'en' if is_en(lab) else 'zh', 'label_cell': c, 'cell': c})
                    continue
                lab = starts(txt, field['labels'])
                if lab and (field['type'] == 'bracket' or i + 1 < len(cells)):
                    hits.append({'lang': 'en' if is_en(lab) else 'zh', 'label_cell': c,
                                 'cell': cells[i + 1] if i + 1 < len(cells) else None})
    return hits


def paras_of(hit) -> list:
    return hit['paras'] if 'paras' in hit else [p._p for p in hit['cell'].paragraphs]


# ------------------------------------------------------------------ choice boxes
def options(paras) -> list[tuple]:
    """[(Para, box index, option text, checked)] of every box in these paragraphs."""
    out = []
    for p_elm in paras:
        pa = Para(p_elm)
        bx = pa.boxes()
        for n, i in enumerate(bx):
            end = bx[n + 1] if n + 1 < len(bx) else len(pa.text)
            seg = pa.text[i + 1:end]
            seg = re.split(r'\s{2,}|\t|\n', seg.lstrip())[0].strip()
            out.append((pa, i, seg, pa.checked(i)))
    return out


def option_matches(text: str, name: str, aliases: dict) -> bool:
    t = norm(text)
    return any(n and t.startswith(norm(n)) for n in (name, aliases.get(name, '')))


def read_choice(paras) -> dict:
    opts = options(paras)
    return {'checked': [o[2] for o in opts if o[3]], 'options': [o[2] for o in opts]}


def write_choice(paras, value, aliases: dict) -> list[str]:
    """value: [option names] or {'checked': [...], 'replace': {old: new}}. Returns problems."""
    if isinstance(value, str):
        return [f'选项的值应为选项列表，收到「{value[:40]}」']
    checked = value if isinstance(value, list) else value.get('checked') or []
    problems = []
    found = set()
    for p_elm in paras:
        pa = Para(p_elm)
        for i in pa.boxes():
            pa_now = Para(p_elm)
            bx = pa_now.boxes()
            n = bx.index(i) if i in bx else None
            if n is None:
                continue
            end = bx[n + 1] if n + 1 < len(bx) else len(pa_now.text)
            seg = re.split(r'\s{2,}|\t|\n', pa_now.text[i + 1:end].lstrip())[0].strip()
            want = any(option_matches(seg, c, aliases) for c in checked)
            if want:
                found.update(c for c in checked if option_matches(seg, c, aliases))
            if pa_now.checked(i) != want:
                pa_now.set_box(i, want)
    for old, new in ((value.get('replace') or {}).items() if isinstance(value, dict) else ()):
        for p_elm in paras:
            pa = Para(p_elm)
            k = pa.text.find(old)
            if k >= 0:
                pa.replace(k, k + len(old), new)
                found.add('__replace__' + old)
    missing = [c for c in checked if c not in found]
    if missing:
        problems.append(f'没有找到选项：{"、".join(missing)}')
    return problems


# ------------------------------------------------------------------ the "must be submitted" list
# "a：是否有…", "j  是否有…", "b：Is there…" and the typo "i：s there…"; the I of "Is there" is no item
ITEM_RE = re.compile(r'(?<![A-Za-z])([a-m])(?:\s*[：:]\s*|\s{2,})(?=是否|(?i:is\s|s\s+there))')


def submission_items(paras, yes_words, no_words):
    """[(Para, letter, start, end, yes box, no box, (version start, end))]."""
    out = []
    for p_elm in paras:
        pa = Para(p_elm)
        marks = list(ITEM_RE.finditer(pa.text))
        for n, m in enumerate(marks):
            a, b = m.start(), marks[n + 1].start() if n + 1 < len(marks) else len(pa.text)
            yes = no = None
            for i in pa.boxes():
                if not a <= i < b:
                    continue
                after = pa.text[i + 1:b].lstrip()
                if yes is None and any(after.lower().startswith(w.lower()) for w in yes_words):
                    yes = i
                elif no is None and any(after.lower().startswith(w.lower()) for w in no_words):
                    no = i
            if yes is None or no is None:
                continue
            word = next(w for w in no_words if pa.text[no + 1:b].lstrip().lower().startswith(w.lower()))
            vs = no + 1 + (len(pa.text[no + 1:b]) - len(pa.text[no + 1:b].lstrip())) + len(word)
            out.append((pa, m.group(1).lower(), a, b, yes, no, (vs, b)))
    return out


def read_submissions(paras, yes_words, no_words) -> dict:
    out = {}
    for pa, letter, a, b, yes, no, (vs, ve) in submission_items(paras, yes_words, no_words):
        tok = pa.text[vs:ve].split()
        out[letter] = {'yes': True if pa.checked(yes) else False if pa.checked(no) else None,
                       'version': tok[0] if tok else '', 'text': re.sub(r'\s+', ' ', pa.text[a:yes]).strip()}
    return out


def write_submissions(paras, value: dict, yes_words, no_words) -> list[str]:
    problems, done = [], set()
    if not isinstance(value, dict):
        return ['「必须提交」的值应为 {字母: {yes, version}}']
    for letter in sorted(value):
        want = value[letter]
        for p_elm in paras:
            items = [x for x in submission_items([p_elm], yes_words, no_words) if x[1] == letter]
            if not items:
                continue
            pa, _, a, b, yes, no, (vs, ve) = items[0]
            if want.get('yes') is not None:
                if pa.checked(yes) != bool(want['yes']):
                    pa.set_box(yes, bool(want['yes']))
                pa = Para(p_elm)
                if pa.checked(no) != (not want['yes']):
                    pa.set_box(no, not want['yes'])
            if 'version' in want:
                pa = Para(p_elm)
                pa, _, a, b, yes, no, (vs, ve) = [x for x in submission_items([p_elm], yes_words, no_words)
                                                  if x[1] == letter][0]
                region = pa.text[vs:ve]
                v = str(want.get('version') or '')
                m = re.search(r'\S+', region)
                if m:
                    tok_a, tok_b = vs + m.start(), vs + m.end()
                    pa.replace(tok_a, tok_b, v if v else ' ' * (tok_b - tok_a))
                elif v:
                    pad = max(2, len(region) - 2 - len(v))
                    pa.replace(vs, ve, '  ' + v + ' ' * pad)
            done.add(letter)
    missing = [k for k in value if k not in done]
    if missing:
        problems.append(f'「必须提交」清单里没有这些项：{"、".join(missing)}')
    return problems


# ------------------------------------------------------------------ values
def read_value(hit, field, prof) -> object:
    w = prof['word']
    t = field['type']
    if t == 'text':
        return cell_text(hit['cell']).replace('\t', '').strip()
    if t == 'bracket':
        m = re.search(r'\[([^\]]*)\]', cell_text(hit['label_cell']))
        return m.group(1) if m else ''
    if t == 'choice':
        return read_choice(paras_of(hit))
    if t == 'lines':
        return [x.rstrip() for p in paras_of(hit) for x in para_text(p).replace('\t', '').split('\n')]
    if t == 'submissions':
        return read_submissions(paras_of(hit), w['submission_yes'], w['submission_no'])
    return None


def pick(value, lang):
    """A value for one language half: {'zh': ..., 'en': ...} or the same for both."""
    if isinstance(value, dict) and set(value) <= {'zh', 'en'} and value:
        return value.get(lang, value.get('zh'))
    return value


def write_value(hit, field, value, prof) -> list[str]:
    w = prof['word']
    t = field['type']
    value = pick(value, hit['lang'])
    if value is None:
        return []
    if t == 'text':
        ps = hit['cell'].paragraphs
        set_para_text(ps[0]._p, str(value))
        for p in ps[1:]:
            p._p.getparent().remove(p._p)
        return []
    if t == 'bracket':
        for p in hit['label_cell'].paragraphs:
            pa = Para(p._p)
            m = re.search(r'\[([^\]]*)\]', pa.text)
            if m:
                pa.replace(m.start(1), m.end(1), str(value))
                return []
        return ['标签格里没有方括号']
    if t == 'choice':
        return write_choice(paras_of(hit), value, w['choice_aliases'])
    if t == 'lines':
        if isinstance(value, str):
            value = [value]
        value = [x for line in value for x in str(line).split('\n')]
        ps = hit['cell'].paragraphs
        tmpl = copy.deepcopy((ps[1] if len(ps) > 1 else ps[0])._p)
        set_para_text(ps[0]._p, value[0] if value else '')
        for p in ps[1:]:
            p._p.getparent().remove(p._p)
        last = ps[0]._p
        for line in value[1:]:
            np_ = copy.deepcopy(tmpl)
            set_para_text(np_, line)
            last.addnext(np_)
            last = np_
        return []
    if t == 'submissions':
        return write_submissions(paras_of(hit), value, w['submission_yes'], w['submission_no'])
    return [f'未知栏目类型 {t}']


def table_images(doc) -> int:
    return sum(1 for tbl in doc.tables for el in tbl._tbl.iter() if el.tag in DRAWINGS)


def remove_table_images(doc) -> int:
    """The signatures / stamps of the previous version (pictures in the form's tables); header logos stay."""
    n = 0
    for tbl in doc.tables:
        for el in list(tbl._tbl.iter()):
            if el.tag in DRAWINGS:
                parent = el.getparent()
                if parent is not None and parent.tag == W_R and len([c for c in parent if c.tag != qn('w:rPr')]) == 1:
                    gp = parent.getparent()
                    if gp is not None:
                        gp.remove(parent)
                elif parent is not None:
                    parent.remove(el)
                n += 1
    return n


# ------------------------------------------------------------------ whole documents
def read_doc(path, prof) -> dict:
    """{field key: {'zh': value, 'en': value}} plus the number of table pictures."""
    doc = docx.Document(str(path))
    out = {}
    for f in prof['word']['fields']:
        for hit in locate(doc, f):
            out.setdefault(f['key'], {}).setdefault(hit['lang'], read_value(hit, f, prof))
    return {'fields': out, 'table_images': table_images(doc)}


def fill_doc(src, dst, values: dict, prof) -> dict:
    """Write values ({field key: value or {'zh','en'}}) into a copy of src. Returns problems and counts."""
    doc = docx.Document(str(src))
    problems, written = [], []
    removed = remove_table_images(doc) if prof['word'].get('remove_table_images', True) else 0
    for f in prof['word']['fields']:
        if f['key'] not in values:
            continue
        if TODO in json.dumps(values[f['key']], ensure_ascii=False):
            continue                                # not written yet: the gate reports it, the base text stays
        hits = locate(doc, f)
        if not hits:
            problems.append(f'没有找到栏目「{(f.get("labels") or f.get("starts"))[0]}」')
            continue
        for hit in hits:
            for p in write_value(hit, f, values[f['key']], prof):
                problems.append(f'{f["key"]}（{hit["lang"]}）：{p}')
        written.append(f['key'])
    doc.save(str(dst))
    return {'problems': problems, 'written': written, 'images_removed': removed}
