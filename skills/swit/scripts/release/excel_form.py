"""Read and fill the Excel delivery documents (release register, code review checklist) by their labels.

openpyxl keeps the logos and cell comments of the previous version; a merged area is written through its top-left
cell. Pictures in the signature area (rows of 编制 / 审核 / 批准 …) are the previous version's signatures: removed.
"""
from __future__ import annotations

import copy
import datetime as dt
import re

import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.utils import get_column_letter, range_boundaries

from rutil import norm, starts


# ------------------------------------------------------------------ cells
def text(v) -> str:
    if v is None:
        return ''
    if isinstance(v, (dt.datetime, dt.date)):
        return f'{v.year}/{v.month}/{v.day}'
    return str(v)


def merged_of(ws, r, c):
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= r <= rng.max_row and rng.min_col <= c <= rng.max_col:
            return rng
    return None


def anchor(ws, r, c):
    rng = merged_of(ws, r, c)
    return (rng.min_row, rng.min_col) if rng else (r, c)


def get(ws, r, c):
    r, c = anchor(ws, r, c)
    return ws.cell(r, c).value


def put(ws, r, c, value):
    r, c = anchor(ws, r, c)
    ws.cell(r, c).value = value


def typed(prev, new):
    """new in the kind of value the previous version had there: an ISO date of the draft becomes a date when the cell
    held a date and text in the same pattern when it held text ("2026/11/19"); a number stays a number."""
    if isinstance(new, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', new):
        d = dt.date.fromisoformat(new)
        if isinstance(prev, (dt.datetime, dt.date)):
            return dt.datetime(d.year, d.month, d.day)
        m = re.fullmatch(r'\s*\d{4}([/\-.])(\d{1,2})[/\-.](\d{1,2})\s*', str(prev or ''))
        if m:
            pad = (len(m.group(2)) == 2 and m.group(2)[0] == '0') or (len(m.group(3)) == 2 and m.group(3)[0] == '0')
            sep = m.group(1)
            return f'{d.year}{sep}{d.month:02d}{sep}{d.day:02d}' if pad else f'{d.year}{sep}{d.month}{sep}{d.day}'
        m = re.fullmatch(r'\s*\d{4}年\d{1,2}月\d{1,2}日\s*', str(prev or ''))
        if m:
            return f'{d.year}年{d.month}月{d.day}日'
        return new
    if isinstance(prev, (int, float)) and not isinstance(prev, bool) and isinstance(new, str) \
            and re.fullmatch(r'-?\d+(\.\d+)?', new.strip()):
        return int(new) if re.fullmatch(r'-?\d+', new.strip()) else float(new)
    if isinstance(prev, str) and isinstance(new, (int, float)) and not isinstance(new, bool):
        return str(new)
    return new


def put_like(ws, r, c, value, prev_cell=None):
    """Write value in the kind and number format of prev_cell (default: the cell itself before writing)."""
    r, c = anchor(ws, r, c)
    cell = ws.cell(r, c)
    src = prev_cell if prev_cell is not None else cell
    prev, fmt = src.value, src.number_format
    cell.value = typed(prev, value)
    if isinstance(cell.value, (dt.datetime, dt.date)) and isinstance(prev, (dt.datetime, dt.date)):
        cell.number_format = fmt
    elif isinstance(cell.value, str) and fmt == '@':
        cell.number_format = '@'


def find(ws, labels, after_row=0, row=None):
    """First cell (row-major) whose text starts with one of the labels."""
    for rr in ws.iter_rows(min_row=max(1, after_row + 1)):
        for cell in rr:
            if isinstance(cell, MergedCell) or cell.value is None:
                continue
            if row is not None and cell.row != row:
                continue
            if starts(text(cell.value), labels):
                return cell.row, cell.column
    return None


def right_of(ws, r, c):
    rng = merged_of(ws, r, c)
    c2 = (rng.max_col if rng else c) + 1
    return anchor(ws, r, c2)


def allowed(ws, r, c) -> list[str]:
    """The drop-down values of a cell (its data validation list), [] when it has none."""
    coord = f'{get_column_letter(c)}{r}'
    for dv in ws.data_validations.dataValidation:
        if dv.type != 'list' or coord not in dv.sqref:
            continue
        f = (dv.formula1 or '').strip()
        if f.startswith('"'):
            return [x for x in f.strip('"').split(',')]
        m = re.match(r"(?:'?([^'!]+)'?!)?\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)", f)
        if m:
            sh = ws.parent[m.group(1)] if m.group(1) and m.group(1) in ws.parent.sheetnames else ws
            c1, r1, c2, r2 = range_boundaries(f'{m.group(2)}{m.group(3)}:{m.group(4)}{m.group(5)}')
            return [text(sh.cell(rr, cc).value) for rr in range(r1, r2 + 1) for cc in range(c1, c2 + 1)
                    if sh.cell(rr, cc).value not in (None, '')]
    return []


def sheet(wb, title_has, title_not=()):
    for ws in wb.worksheets:
        t = norm(ws.title)
        if any(norm(w) in t for w in title_has) and not any(norm(w) in t for w in title_not):
            return ws
    return None


def sheet_with(wb, cells_has):
    for ws in wb.worksheets:
        if ws.sheet_state != 'visible':
            continue
        if all(find(ws, [w]) for w in cells_has):
            return ws
    return None


def header_columns(ws, row, columns: dict, extra_rows=0) -> dict:
    out = {}
    for key, labels in columns.items():
        for rr in range(row, row + extra_rows + 1):
            hit = find(ws, labels, after_row=rr - 1, row=rr)
            if hit:
                out[key] = hit[1]
                break
    return out


def copy_row_style(ws, src_row, dst_row, max_col):
    for c in range(1, max_col + 1):
        s, d = ws.cell(src_row, c), ws.cell(dst_row, c)
        if isinstance(d, MergedCell):
            continue
        if s.has_style:
            d._style = copy.copy(s._style)
    h = ws.row_dimensions[src_row].height
    if h:
        ws.row_dimensions[dst_row].height = h


def fit_height(ws, row, values):
    lines = max([len(str(v).split('\n')) for v in values if v] or [1])
    h = ws.row_dimensions[row].height or 15
    ws.row_dimensions[row].height = max(h, 14.5 * lines)


# ------------------------------------------------------------------ signature pictures
def signature_rows(ws, labels) -> tuple[int, int] | None:
    rows = [cell.row for rr in ws.iter_rows() for cell in rr
            if not isinstance(cell, MergedCell) and cell.value and starts(text(cell.value).strip(), labels)]
    return (min(rows) - 1, max(rows) + 1) if rows else None


def image_row(img):
    a = getattr(img, 'anchor', None)
    fr = getattr(a, '_from', None)
    return fr.row + 1 if fr is not None else None


def signature_images(ws, labels) -> list:
    span = signature_rows(ws, labels)
    if not span:
        return []
    return [im for im in ws._images if image_row(im) and span[0] <= image_row(im) <= span[1]]


def remove_signature_images(wb, labels) -> int:
    n = 0
    for ws in wb.worksheets:
        sig = signature_images(ws, labels)
        if sig:
            ws._images = [im for im in ws._images if im not in sig]
            n += len(sig)
    return n


def count_signature_images(path, labels) -> int:
    wb = openpyxl.load_workbook(str(path))
    return sum(len(signature_images(ws, labels)) for ws in wb.worksheets)


# ------------------------------------------------------------------ release register
def register_parts(wb, prof):
    rp = prof['register']
    hist = sheet_with(wb, rp['history_sheet']['has'])
    man = sheet(wb, rp['manage_sheet']['title_has'], rp['manage_sheet']['title_not'])
    return hist, man


def history(ws, prof):
    rp = prof['register']
    hr = find(ws, rp['history_columns']['no'])
    cols = header_columns(ws, hr[0], rp['history_columns'])
    last = None
    for r in range(hr[0] + 1, ws.max_row + 1):
        v = text(get(ws, r, cols['no'])).strip()
        if re.fullmatch(r'\d+', v):
            last = r
    return hr[0], cols, last


def grid_cell(ws, row_labels, col_labels):
    rr = find(ws, row_labels)
    cc = find(ws, col_labels)
    if not rr or not cc:
        return None
    rng = merged_of(ws, *cc)
    return anchor(ws, rr[0], rng.min_col if rng else cc[1])


def manage_cell(ws, spec):
    if 'label' in spec:
        hit = find(ws, spec['label'])
        return right_of(ws, *hit) if hit else None
    return grid_cell(ws, spec['grid'][0], spec['grid'][1])


def functions_block(ws, prof):
    fp = prof['register']['functions']
    hr = find(ws, fp['header'])
    if not hr:
        return None
    cols = header_columns(ws, hr[0], fp['columns'], extra_rows=1)
    stop = ws.max_row + 1
    s = find(ws, fp['stop'], after_row=hr[0])
    if s:
        stop = s[0]
    first = hr[0] + 2 if any(find(ws, fp['columns'][k], after_row=hr[0], row=hr[0] + 1) for k in ('degree', 'note')) \
        else hr[0] + 1
    rows, last = [], first - 1
    for r in range(first, stop):
        vals = {k: text(ws.cell(r, c).value) for k, c in cols.items() if not isinstance(ws.cell(r, c), MergedCell)}
        if any(v.strip() for v in vals.values()):
            rows.append({'row': r, **vals})
            last = r
    return {'cols': cols, 'first': first, 'last': last, 'stop': stop, 'rows': rows}


def read_register(path, prof) -> dict:
    wb = openpyxl.load_workbook(str(path))
    hist, man = register_parts(wb, prof)
    out = {'sheets': wb.sheetnames, 'problems': []}
    if hist is None:
        out['problems'].append('没有找到版本履历表（表头含 序号 / 版本说明）')
    else:
        hr, cols, last = history(hist, prof)
        out['history'] = {'sheet': hist.title, 'header_row': hr, 'last_row': last,
                          'last': {k: text(get(hist, last, c)) for k, c in cols.items()} if last else {},
                          'columns': sorted(cols)}
    if man is None:
        out['problems'].append('没有找到「软件版本发布管理」页')
    else:
        out['manage'] = {'sheet': man.title, 'fields': {}}
        for k, spec in prof['register']['manage_fields'].items():
            if k.startswith('_'):
                continue
            cell = manage_cell(man, spec)
            out['manage']['fields'][k] = text(get(man, *cell)) if cell else None
        fb = functions_block(man, prof)
        out['manage']['functions'] = [{k: v for k, v in r.items() if k != 'row'} for r in (fb or {}).get('rows', [])]
    return out


def fill_register(src, dst, values: dict, prof) -> dict:
    """values: {'history_row': {col key: value}, 'manage_title': str, 'manage': {field: value},
    'functions_add': [{no, group, item, degree, note}]}"""
    wb = openpyxl.load_workbook(str(src))
    hist, man = register_parts(wb, prof)
    problems = []
    row = values.get('history_row')
    if row and hist is not None:
        hr, cols, last = history(hist, prof)
        new = (last or hr) + 1
        if any(text(get(hist, new, c)).strip() for c in cols.values()):
            problems.append(f'履历表第 {new} 行不是空行，没有追加')
        else:
            if last:
                copy_row_style(hist, last, new, max(cols.values()))
            for k, v in row.items():
                if k in cols:
                    put_like(hist, new, cols[k], v, hist.cell(*anchor(hist, last, cols[k])) if last else None)
                else:
                    problems.append(f'履历表没有「{k}」列')
            fit_height(hist, new, row.values())
    if man is not None:
        if values.get('manage_title'):
            man.title = values['manage_title'][:31]
        for k, v in (values.get('manage') or {}).items():
            spec = prof['register']['manage_fields'].get(k)
            cell = manage_cell(man, spec) if spec else None
            if not cell:
                problems.append(f'发布管理页没有找到「{k}」')
                continue
            put_like(man, *cell, v)
        add = values.get('functions_add') or []
        if add:
            fb = functions_block(man, prof)
            if not fb:
                problems.append('发布管理页没有找到功能清单')
            else:
                r = fb['last'] + 1
                for item in add:
                    while r < fb['stop'] and any(isinstance(man.cell(r, c), MergedCell) for c in fb['cols'].values()):
                        r += 1
                    if r >= fb['stop']:
                        problems.append('功能清单后面没有空行可写，剩下的功能没有追加')
                        break
                    for k, v in item.items():
                        if k in fb['cols']:
                            man.cell(r, fb['cols'][k]).value = v
                    r += 1
    wb.save(str(dst))
    return {'problems': problems}


# ------------------------------------------------------------------ code review checklist
def review_parts(wb, prof):
    cp = prof['code_review']
    return sheet(wb, cp['sheet']['title_has'], cp['sheet']['title_not']), \
        sheet(wb, cp['defect_sheet']['title_has'], ('封面', 'cover', '修订', 'revision'))


def checks_table(ws, prof):
    cp = prof['code_review']['checks']
    hr = None
    for rr in ws.iter_rows():
        for cell in rr:
            if not isinstance(cell, MergedCell) and cell.value and starts(text(cell.value), cp['no']):
                if find(ws, cp['item'], after_row=cell.row - 1, row=cell.row):
                    hr = cell.row
                    break
        if hr:
            break
    if not hr:
        return None
    cols = header_columns(ws, hr, cp)
    rows = {}
    for r in range(hr + 1, ws.max_row + 1):
        v = text(ws.cell(r, cols['no']).value).strip()
        if re.fullmatch(r'\d+', v):
            rows[v] = r
        elif rows and not v:
            nxt = text(ws.cell(r + 1, cols['no']).value).strip()
            if not re.fullmatch(r'\d+', nxt):
                break
    return {'header_row': hr, 'cols': cols, 'rows': rows}


def participants(ws, prof):
    pp = prof['code_review']['participants']
    hr = find(ws, pp['header'])
    if not hr:
        return None
    cols = [h[1] for h in (find(ws, labs, after_row=hr[0] - 1, row=hr[0]) for labs in pp['clear']) if h]
    rows = []
    for r in range(hr[0] + 1, ws.max_row + 1):
        name = text(ws.cell(r, hr[1]).value).strip()
        if not name or starts(name, ['评审范围', 'Scope of Review']):
            break
        rows.append(r)
    return {'name_col': hr[1], 'clear_cols': cols, 'rows': rows}


def defects(ws, prof):
    cp = prof['code_review']
    hr = find(ws, cp['defect_columns']['id'])
    if not hr:
        return None
    cols = header_columns(ws, hr[0], cp['defect_columns'])
    rows = []
    for r in range(hr[0] + 1, ws.max_row + 1):
        vals = {k: ws.cell(r, c).value for k, c in cols.items()}
        if any(text(v).strip() for k, v in vals.items() if k != 'id'):
            rows.append((r, vals))
    return {'header_row': hr[0], 'cols': cols, 'rows': rows}


def read_review(path, prof) -> dict:
    wb = openpyxl.load_workbook(str(path))
    ws, dws = review_parts(wb, prof)
    cp = prof['code_review']
    out = {'problems': []}
    if ws is None:
        out['problems'].append('没有找到评审检查单页')
        return out
    out['sheet'] = ws.title
    out['fields'] = {}
    for k, spec in cp['fields'].items():
        hit = find(ws, spec['label'])
        out['fields'][k] = text(get(ws, *right_of(ws, *hit))) if hit else None
    ct = checks_table(ws, prof)
    if ct:
        kinds = cp['check_kinds']
        out['checks'] = {}
        for no, r in ct['rows'].items():
            item = text(get(ws, r, ct['cols']['item']))
            kind = next((k for k, words in kinds.items() if not k.startswith('_') and
                         any(norm(w) in norm(item) for w in words)), 'ai')
            out['checks'][no] = {'item': item.split('\n')[0], 'kind': kind,
                                 'result': text(ws.cell(r, ct['cols']['result']).value),
                                 'finding': text(get(ws, r, ct['cols']['finding'])) if 'finding' in ct['cols'] else ''}
        first = next(iter(ct['rows'].values()))
        out['result_values'] = allowed(ws, first, ct['cols']['result'])
    pt = participants(ws, prof)
    out['participants'] = [text(ws.cell(r, pt['name_col']).value) for r in pt['rows']] if pt else []
    if dws is not None:
        df = defects(dws, prof)
        if df:
            op = cp['open_status']
            out['defects'] = [{k: text(v) for k, v in vals.items()} for _, vals in df['rows']]
            out['open_defects'] = [d for d in out['defects'] if any(norm(w) in norm(d.get('status')) for w in op)]
            first = df['header_row'] + 1
            out['defect_values'] = {k: allowed(dws, first, c) for k, c in df['cols'].items() if allowed(dws, first, c)}
    out['signature_images'] = sum(len(signature_images(s, prof['signature_labels'])) for s in wb.worksheets)
    return out


def fill_review(src, dst, values: dict, prof) -> dict:
    """values: {'fields': {key: value}, 'clear_meeting': bool, 'checks': {no: {result, finding}},
    'defects_add': [{column key: value}], 'keep_open_defects': bool}"""
    wb = openpyxl.load_workbook(str(src))
    ws, dws = review_parts(wb, prof)
    cp = prof['code_review']
    problems = []
    removed = remove_signature_images(wb, prof['signature_labels'])
    if ws is None:
        return {'problems': ['没有找到评审检查单页'], 'images_removed': removed}
    for k, v in (values.get('fields') or {}).items():
        spec = cp['fields'].get(k)
        hit = find(ws, spec['label']) if spec else None
        if not hit:
            problems.append(f'评审检查单没有找到「{k}」')
            continue
        put_like(ws, *right_of(ws, *hit), v)
    if values.get('clear_meeting', True):
        pt = participants(ws, prof)
        for r in (pt or {}).get('rows', []):
            for c in pt['clear_cols']:
                put(ws, r, c, None)
    ct = checks_table(ws, prof)
    for no, v in (values.get('checks') or {}).items():
        if not ct or str(no) not in ct['rows']:
            problems.append(f'没有第 {no} 项检查项')
            continue
        r = ct['rows'][str(no)]
        if 'result' in v:
            ws.cell(r, ct['cols']['result']).value = v['result']
        if 'finding' in v and 'finding' in ct['cols']:
            put(ws, r, ct['cols']['finding'], v['finding'] or None)
    if dws is not None:
        df = defects(dws, prof)
        if df:
            op = cp['open_status']
            keep = [vals for _, vals in df['rows']
                    if values.get('keep_open_defects', True) and any(norm(w) in norm(text(vals.get('status'))) for w in op)]
            add = values.get('defects_add') or []
            first = df['header_row'] + 1
            style_row = df['rows'][0][0] if df['rows'] else first
            for r, _ in df['rows']:
                for c in df['cols'].values():
                    dws.cell(r, c).value = None
            ids = [int(v['id']) for v in keep if re.fullmatch(r'\d+', text(v.get('id')).strip())]
            nxt = max(ids or [0]) + 1
            for i, vals in enumerate(keep + add):
                r = first + i
                copy_row_style(dws, style_row, r, max(df['cols'].values()))
                if i >= len(keep):
                    vals = dict(vals)
                    vals.setdefault('id', nxt)
                    nxt += 1
                for k, v in vals.items():
                    if k in df['cols']:
                        dws.cell(r, df['cols'][k]).value = v
                    else:
                        problems.append(f'缺陷跟踪表没有「{k}」列')
    wb.save(str(dst))
    return {'problems': problems, 'images_removed': removed}
