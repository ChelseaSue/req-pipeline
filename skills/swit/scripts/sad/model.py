#!/usr/bin/env python3
"""sad_ir.json + SAD profile rules -> arch_model.json (the architecture anchors).

Anchors (the things SWE.5 tests are traced to):
  modules / components        structure, from the "Software Components" chapter
  interfaces                  component APIs (vertical "Syntax:" tables or horizontal API tables)
  dynamic                     operating/functional modes (state machines) + sequence diagrams
  resource                    resource consumption items
  performance                 performance / timing items

IDs follow the configuration management guide (item_ids.py: <product>-SWAD-<project>-<component or SYS>-00001;
sad-generator writes them) and are taken verbatim; a component's short name is the ID's requirement-name segment.
An anchor without an ID keeps id=null and key "NOID:<slug>" and is reported - IDs are never invented.

What is tested follows the architecture (user decision 2027-01-01): each component carries "type" (COTS / STD / Reused /
Dev, as the SAD says), "layer", "requirements" and "design":
  config    a BSW / MCAL or other bought component that is only configured: no test object of its own
  changed   the same, with services this project adds or changes: only those (interface "status" new / modified)
  own       everything else: all its interfaces
  ''        the SAD says neither type nor layer
common.test_interfaces() applies it.

Usage:
  model.py --ir ws/sad/sad_ir.json [--project swit_project.json] [--supplement ws/sad/arch_supplement.json]
           -o ws/sad/arch_model.json [--summary] [--list]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ASSETS, Project, content_hash, deep_merge, load_json, norm, save_json, utf8_console  # noqa: E402
import diagrams  # noqa: E402
import item_ids  # noqa: E402

FUNC_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*\(')
MEASURE_RE = re.compile(r'(≤|<=|<|≥|>=|>|=|not exceed|must not exceed|less than|within|不超过|小于|大于)?\s*'
                        r'(\d+(?:\.\d+)?)\s*(us|µs|μs|ms|s|min|%|kb|kbyte|kbytes|byte|bytes|b|k|mb|hz|khz|mhz)\b', re.I)
PARSER = 2        # raise it when the same SAD gives other anchors: a baseline parsed by older rules is compared again
TIME_UNITS = {'us', 'µs', 'μs', 'ms', 's', 'min'}


# --------------------------------------------------------------------------- tree

class Node:
    __slots__ = ('num', 'title', 'lvl', 'blocks', 'children', 'parent', 'idx',
                 'id', 'upstream', 'downstream', 'body')

    def __init__(self, num, title, lvl, idx, parent=None):
        self.num, self.title, self.lvl, self.idx, self.parent = num, title, lvl, idx, parent
        self.blocks, self.children = [], []
        self.id, self.upstream, self.downstream, self.body = None, [], [], []

    def ancestors(self):
        n = self.parent
        while n is not None and n.lvl > 0:
            yield n
            n = n.parent

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def label(self):
        return f'{self.num} {self.title}'.strip()


def build_tree(blocks):
    root = Node('', '<root>', 0, -1)
    stack = [root]
    for i, b in enumerate(blocks):
        if b['t'] == 'h':
            while stack[-1].lvl >= b['lvl']:
                stack.pop()
            n = Node(b['num'], b['text'], b['lvl'], i, stack[-1])
            stack[-1].children.append(n)
            stack.append(n)
        else:
            stack[-1].blocks.append(b)
    return root


# --------------------------------------------------------------------------- item meta

def parse_items(root, prof):
    """Each heading's ID: the SAD's own number at the end of its title (the title keeps the rest)."""
    idre = re.compile(prof['item_detection']['id_regex'])
    for n in root.walk():
        n.body = [b for b in n.blocks
                  if not (b['t'] == 'p' and norm(b['text']) in ('Description', '描述') and not b.get('imgs'))]
        m = idre.search(n.title)
        if m:
            n.id = m.group(0)
            n.title = norm(idre.sub('', n.title).strip(' -:|'))
    return 'heading'


def body_text(n, deep=False):
    parts = []
    nodes = n.walk() if deep else [n]
    for x in nodes:
        if x is not n:
            parts.append(x.label())
        for b in x.body:
            if b['t'] == 'p':
                parts.append(norm(b['text']))
            elif b['t'] == 'tbl':
                parts.extend(' | '.join(c for c in r if c) for r in b['rows'])
            elif b['t'] == 'code':
                parts.append(f"[{b['lang']} diagram source]")
    return '\n'.join(p for p in parts if p)


def node_imgs(n, deep=False):
    nodes = n.walk() if deep else [n]
    return [i for x in nodes for b in x.body for i in b.get('imgs', [])]


def node_code(n, deep=False):
    nodes = n.walk() if deep else [n]
    return [b for x in nodes for b in x.body if b['t'] == 'code']


def node_hints(n, deep=False):
    nodes = n.walk() if deep else [n]
    return [h for x in nodes for b in x.body for h in b.get('diagram_hints', [])]


def measures(text):
    out = []
    for m in MEASURE_RE.finditer(text or ''):
        unit = m.group(3).lower()
        out.append({'op': (m.group(1) or '').strip(), 'value': float(m.group(2)), 'unit': unit,
                    'timing': unit in TIME_UNITS, 'text': m.group(0).strip()})
    return out


def slug(s):
    return re.sub(r'[^A-Za-z0-9一-鿿]+', '-', s).strip('-')[:48] or 'item'


def short(title, regex):
    m = re.search(regex, title or '')
    return m.group(1) if m else title


def refs_req(refs):
    return [{'id': a, 'name': b} for a, b in refs if not a.lower().startswith('milestone')]


# --------------------------------------------------------------------------- structure

def find_components(root, prof):
    chap_re = re.compile(prof['components_chapter_regex'])
    chapter = next((n for n in root.walk() if n.lvl and chap_re.search(n.title)), None)
    if chapter is None:
        return None, [], []
    mex = re.compile(prof['module_exclude_regex'])
    cex = re.compile(prof['component_exclude_regex'])
    modules, comps = [], []
    for m in chapter.children:
        if mex.search(m.title):
            continue
        mshort = short(m.title, prof['module_short_regex'])
        mod = {'id': m.id, 'name': m.title, 'short': mshort, 'num': m.num, '_node': m}
        modules.append(mod)
        for c in m.children:
            if cex.search(c.title) and not re.match(prof['component_type']['title_regex'], c.title):
                continue
            p = item_ids.parts(c.id) if c.id else None
            comps.append({'id': c.id, 'name': c.title,
                          'short': p['name'] if p else (c.id or short(c.title, prof['component_short_regex'])),
                          'num': c.num, 'module': mshort, 'module_id': m.id, 'layer': m.title,
                          'upstream': refs_req(c.upstream), 'downstream': [a for a, _ in c.downstream],
                          '_node': c})
    return chapter, modules, comps


TYPES = (('COTS', r'(?i)cots|外购|商用'), ('STD', r'(?i)^std|^标准|^standard'), ('Reused', r'(?i)reuse|复用|沿用'),
         ('Dev', r'(?i)^dev|自研|新开发|自主开发'))
STATUS = (('unchanged', r'(?i)未改|未修改|不变|unchanged|not modified'), ('modified', r'(?i)修改|modif|changed'),
          ('new', r'(?i)新建|新增|^new|added'))
REQ_RE = re.compile(r'[A-Za-z][A-Za-z0-9_.]*(?:-[A-Za-z0-9_.]+)*-\d+')


def _word(table, text):
    return next((k for k, rx in table if re.search(rx, text or '')), '')


def _cell(r, i):
    return norm(r[i]).strip('`* ') if i is not None and i < len(r) else ''


def plain_name(title, prof):
    """「COTS：CAN 驱动」 -> 「CAN 驱动」."""
    return re.sub(prof['component_type']['title_regex'], '', norm(title))


def find_types(root, comps, prof):
    """type and requirements of each component: the prefix of its heading, and the SAD's component tables (one row per
    component, found by its ID in any cell or by its name; a table may have the ID in its last column)."""
    ct = prof['component_type']
    th, nh, rh = (re.compile(ct[k]) for k in ('header_regex', 'name_header_regex', 'requirement_header_regex'))
    by = {}
    for c in comps:
        c['type'] = ''
        c['requirements'] = []
        m = re.match(ct['title_regex'], norm(c['name']))
        if m:
            c['type'] = _word(TYPES, m.group(1))
        for k in (c['id'], plain_name(c['name'], prof)):
            if k:
                by.setdefault(k, c)
    for n in root.walk():
        for b in n.body:
            if b['t'] != 'tbl' or len(b['rows']) < 2:
                continue
            head = [norm(x) for x in b['rows'][0]]
            ti = next((i for i, h in enumerate(head) if th.search(h)), None)
            ri = next((i for i, h in enumerate(head) if rh.search(h)), None)
            ni = next((i for i, h in enumerate(head) if nh.search(h)), None)
            if ti is None and ri is None:
                continue
            for r in b['rows'][1:]:
                c = next((by[norm(x).strip('`* ')] for x in r if norm(x).strip('`* ') in by), None)
                if c is None and ni is not None:
                    c = by.get(norm(re.sub(r'`[^`]*`', '', r[ni] if ni < len(r) else '')))
                if c is None:
                    continue
                if not c['type']:
                    c['type'] = _word(TYPES, _cell(r, ti))
                if ri is not None and ri < len(r):
                    c['requirements'] += [x for x in REQ_RE.findall(r[ri]) if x not in c['requirements']]


def design_of(c, interfaces, prof):
    """config / changed / own / '' (see the module's docstring). A component of the MCAL layer is a configured one
    whoever wrote the code, unless the SAD says it is newly developed; a BSW layer counts only without a type
    (a project's own scheduler in the BSW layer is its own design)."""
    ct = prof['component_type']
    bought = c['type'] in ('COTS', 'STD') or c['type'] != 'Dev' and re.search(ct['mcal_regex'], c['layer'] or '') \
        or not c['type'] and re.search(ct['bsw_regex'], c['layer'] or '')
    if bought:
        return 'changed' if any(i['component'] == c['short'] and i['status'] in ('new', 'modified') for i in interfaces) else 'config'
    return 'own' if c['type'] else ''


def _kv_rows(rows):
    out = {}
    for r in rows:
        if not r or not r[0]:
            continue
        k = norm(r[0]).rstrip(':：')
        out.setdefault(k, []).append(' | '.join(x for x in r[1:] if x and x != '/'))
    return out


def find_interfaces(comps, prof, warnings):
    ip = prof['interface']
    syn = re.compile(ip['syntax_row_regex'])
    hdr = re.compile(ip['api_table_header_regex'])
    exw = re.compile(ip['exclude_within_regex'])
    usw, chw = re.compile(ip['used_within_regex']), re.compile(ip['changed_within_regex'])
    idre = re.compile(prof['item_detection']['id_regex'])
    out, seen = [], {}
    for c in comps:
        cn = c['_node']
        for n in cn.walk():
            if n is not cn and (exw.search(n.title) or any(exw.search(a.title) for a in n.ancestors()
                                                           if a is not cn and cn in list(a.ancestors()) + [cn])):
                continue
            within = [a.title for a in [n, *n.ancestors()] if a is not cn and cn in list(a.ancestors())]
            part = 'changed' if any(chw.search(t) for t in within) else 'used' if any(usw.search(t) for t in within) else ''
            for b in n.body:
                if b['t'] != 'tbl' or not b['rows']:
                    continue
                rows = b['rows']
                srow = next((r for r in rows if r and syn.match(r[0] or '') and len(r) > 1), None)
                if srow:
                    sig = srow[1]
                    fm = FUNC_RE.search(sig)
                    name = fm.group(1) if fm else re.sub(r'\s+', '', n.title)
                    kv = _kv_rows(rows)
                    iid = n.id if n is not cn else None
                    if not iid:
                        m = idre.search(' '.join(kv.get('接口ID', kv.get('接口编号', []))))
                        iid = m.group(0) if m else None
                    _add_if(out, seen, warnings, c, name, sig, iid, n.label(), kv, n.upstream, n.downstream, part)
                    continue
                head = [norm(x) for x in rows[0]]
                col = next((i for i, h in enumerate(head) if hdr.match(h)), None)
                if col is None:
                    continue
                idcol = next((i for i, h in enumerate(head) if re.match(r'(?i)^(id|编号|接口id|接口编号)$', h)), None)
                for r in rows[1:]:
                    if col >= len(r) or not r[col]:
                        continue
                    fm = FUNC_RE.search(r[col])
                    if not fm:
                        continue
                    iid = None
                    if idcol is not None and idcol < len(r):
                        m = idre.search(r[idcol])
                        iid = m.group(0) if m else None
                    kv = {head[i]: [r[i]] for i in range(min(len(head), len(r))) if head[i]}
                    _add_if(out, seen, warnings, c, fm.group(1), r[col], iid, n.label(), kv, [], [], part)
    return out


def _field(kv, zh, en):
    """A row / column by its name in Chinese, English or both (「描述Description」, 「参数(输入)Parameters (in)」)."""
    for k, v in kv.items():
        if re.fullmatch(rf'(?i)(?:(?:{zh})\s*(?:{en})?|{en})', k):
            return v
    return []


def _add_if(out, seen, warnings, comp, name, sig, iid, where, kv, upstream, downstream, part=''):
    key = (comp['short'], name)
    status = _word(STATUS, ' '.join(_field(kv, '状态', 'Status'))) or {'changed': 'modified', 'used': 'unchanged'}.get(part, '')
    old = next((i for i in out if (i['component'], i['name']) == key), None) if key in seen else None
    if old is not None and part and old['part'] and part != old['part']:
        # the list of used services and the full description of a changed one: one interface, the fuller text kept
        status = status if part == 'changed' or old['status'] == 'unchanged' else old['status']
        if part == 'changed':
            out.remove(old)
            iid = iid or old['id']
        else:
            old['status'] = old['status'] if old['part'] == 'changed' else status
            return
    elif key in seen:
        warnings.append({'level': 'WARN', 'code': 'DUP-INTERFACE',
                         'msg': f"{comp['short']}.{name} 在 SAD 中出现多次（{seen[key]} / {where}），只保留第一处"})
        return
    seen[key] = where
    out.append({'id': iid, 'name': name, 'signature': norm(sig).strip('`'), 'component': comp['short'],
                'component_id': comp['id'], 'module': comp['module'], 'module_id': comp['module_id'],
                'where': where, 'status': status, 'part': part,
                'description': ' / '.join(_field(kv, '描述', 'Description')),
                'params_in': _field(kv, r'入参|参数\s*\(输入\)', r'Parameters \(in\)'),
                'params_out': _field(kv, r'出参|参数\s*\(输出\)', r'Parameters \(out\)'),
                'returns': ' / '.join(_field(kv, '返回值', 'Return value')),
                'reentrancy': ' / '.join(_field(kv, '可重入性', 'Reentrancy')),
                'sync': ' / '.join(_field(kv, '同步/异步', 'Sync/Async')),
                'used_by': ' '.join(_field(kv, '使用者|使用方', 'Used by|Users?|Consumers?')),
                'upstream': refs_req(upstream), 'downstream': [a for a, _ in downstream],
                'consumers': []})


def find_dependencies(comps, interfaces, prof, aliases=None):
    """Consumer relations from each component's dependency section.

    aliases: {alias: real function} from glue/RTE mapping headers (host/aliases.py); an alias that
    resolves to a documented interface counts as a use of that interface.
    """
    dep_re = re.compile(prof['dependency_section_regex'])
    srv_re = re.compile(r'(?i)服务|接口|函数|\bapi|service|interface|function')
    aliases = aliases or {}
    by_name = {}
    for itf in interfaces:
        by_name.setdefault(itf['name'], []).append(itf)
        by_name.setdefault(itf['name'].lower(), []).append(itf)
    named = {plain_name(c['name'], prof): c['short'] for c in comps}
    for itf in interfaces:                        # the SAD's own 使用者 column / row
        for who in re.split(r'[、,，;；/]\s*|\s{2,}', itf.pop('used_by', '')):
            short_ = named.get(norm(who))
            if short_ and short_ != itf['component'] and short_ not in itf['consumers']:
                itf['consumers'].append(short_)
    for c in comps:
        used, sigs = [], {}
        for n in c['_node'].walk():
            if not dep_re.search(n.title):
                continue
            for b in n.body:
                if b['t'] == 'tbl':
                    # 「提供组件 | 服务Service | …」: the service column names the function without brackets
                    col = next((i for i, h in enumerate(b['rows'][0]) if srv_re.search(h or '')), None) if b['rows'] else None
                    for r in b['rows'][1:] if col is not None else []:
                        fn = _cell(r, col)
                        if re.fullmatch(r'[A-Za-z_]\w*', fn) and (fn in by_name or '_' in fn):
                            used.append(fn)
                    for r in b['rows']:
                        for cell in r[:1]:
                            for fn in FUNC_RE.findall(cell):
                                used.append(fn)
                                sigs.setdefault(fn, cell)
                elif b['t'] == 'p':
                    used += FUNC_RE.findall(b['text'])
        c['uses'] = sorted(set(used))
        c['uses_sig'] = {k: v for k, v in sigs.items() if k in c['uses']}
        c['uses_resolved'] = {}
        ext = []
        for fn in c['uses']:
            real = aliases.get(fn, fn)
            if real != fn:
                c['uses_resolved'][fn] = real
            prov = by_name.get(real) or by_name.get(real.lower())
            if not prov:
                ext.append(fn)
                continue
            for itf in prov:
                if itf['component'] != c['short'] and c['short'] not in itf['consumers']:
                    itf['consumers'].append(c['short'])
        c['uses_external'] = ext


# --------------------------------------------------------------------------- anchors

def transitions_from_tables(n, prof):
    tt = prof['transition_table']
    fr, to, cd = re.compile(tt['from_regex']), re.compile(tt['to_regex']), re.compile(tt['cond_regex'])
    lab = re.compile(tt['label_regex']) if tt.get('label_regex') else None
    out = []
    for x in n.walk():
        for b in x.body:
            if b['t'] != 'tbl' or len(b['rows']) < 2:
                continue
            if lab is not None:
                hits = [(lab.match(r[0]), r) for r in b['rows'] if r and r[0]]
                hits = [(m, r) for m, r in hits if m]
                if hits:
                    for m, r in hits:
                        out.append({'from': m.group(1), 'to': m.group(2),
                                    'label': r[1] if len(r) > 1 else '', 'n': len(out) + 1})
                    continue
            head = [norm(h) for h in b['rows'][0]]
            fi = next((i for i, h in enumerate(head) if fr.search(h)), None)
            ti = next((i for i, h in enumerate(head) if to.search(h)), None)
            if fi is None or ti is None or fi == ti:
                continue
            ci = next((i for i, h in enumerate(head) if cd.search(h) and i not in (fi, ti)), None)
            for r in b['rows'][1:]:
                if max(fi, ti) < len(r) and r[fi] and r[ti]:
                    out.append({'from': r[fi], 'to': r[ti],
                                'label': r[ci] if ci is not None and ci < len(r) else '', 'n': len(out) + 1})
    return out


def find_anchors(root, chapter, modules, prof, extra):
    rules = list(prof['anchors']) + list(extra or [])
    comp_nodes = set()
    if chapter is not None:
        comp_nodes = {id(n) for n in chapter.walk()}
    mod_of = {}
    for m in modules:
        for n in m['_node'].walk():
            mod_of[id(n)] = m
    out, seen = [], set()
    for rule in rules:
        tre = re.compile(rule.get('title_regex', '.*'))
        wre = re.compile(rule['within_regex']) if rule.get('within_regex') else None
        groups = {}
        for n in root.walk():
            if not n.lvl or not tre.search(n.title):
                continue
            if (id(n) in comp_nodes) != bool(rule.get('in_components')):
                continue
            if wre and not any(wre.search(a.title) for a in n.ancestors()):
                continue
            if rule.get('leaf') and n.children:
                continue
            if rule.get('aggregate') == 'module':
                m = mod_of.get(id(n))
                if m is None:
                    continue
                groups.setdefault(m['short'], (m, []))[1].append(n)
                continue
            _emit(out, seen, rule, n, n.id, n.title, [n], prof)
        for mshort, (m, nodes) in groups.items():
            name = rule.get('name', '{module}').format(module=mshort)
            _emit(out, seen, rule, nodes[0], m['id'], name, nodes, prof, aggregate=True)
    return out


def _emit(out, seen, rule, n, aid, name, nodes, prof, aggregate=False):
    cat = rule['category']
    key = f"{cat}:{aid}" if aid else f"{cat}:NOID:{slug(name)}"
    if key in seen:
        return
    seen.add(key)
    deep = not aggregate
    text = '\n'.join(body_text(x, deep=deep) for x in nodes)
    members = []
    if aggregate:
        for x in nodes:
            comp = x.parent.title if x.parent else ''
            members.append({'id': x.id, 'component': comp, 'text': body_text(x),
                            'measures': measures(body_text(x))})
    a = {'key': key, 'id': aid, 'name': name, 'category': cat, 'kind': rule.get('kind', cat),
         'num': n.num if not aggregate else '', 'where': [x.label() for x in nodes],
         'text': text, 'measures': measures(text), 'members': members,
         'upstream': refs_req(sum((x.upstream for x in nodes), [])),
         'downstream': sorted({r for x in nodes for r, _ in x.downstream}),
         'images': [i for x in nodes for i in node_imgs(x, deep=deep)],
         'diagram_hints': [h for x in nodes for h in node_hints(x, deep=deep)],
         'diagrams': [], 'transitions': []}
    if cat == 'dynamic':
        for b in (c for x in nodes for c in node_code(x, deep=True)):
            d = diagrams.parse(b['lang'], b['text'])
            d['origin'] = f"{b['lang']}-source"
            a['diagrams'].append(d)
        for x in nodes:
            a['transitions'] += transitions_from_tables(x, prof)
    out.append(a)


# --------------------------------------------------------------------------- assembly

def load_profile(project: Project | None):
    name = (project.get('sad.profile') if project else None) or 'aspice_sad'
    p = Path(name)
    if not p.suffix:
        p = ASSETS / 'sad_profiles' / f'{name}.json'
    elif project and not p.is_absolute():
        p = project.resolve(name)
    prof = load_json(p)
    if project:
        prof = deep_merge(prof, project.get('sad.profile_overrides') or {})
    return prof


def merge_supplement(model, supp):
    """Claude's transcription of diagram images (arch_supplement.json), keyed by anchor id/key."""
    if not supp:
        return
    by = {}
    for a in model['dynamic']:
        by[a['key']] = a
        if a['id']:
            by[a['id']] = a
    for k, entry in supp.get('diagrams', {}).items():
        a = by.get(k)
        if a is None:
            model['warnings'].append({'level': 'WARN', 'code': 'SUPPLEMENT-ORPHAN',
                                      'msg': f'arch_supplement 条目 {k} 找不到对应动态行为锚点'})
            continue
        for d in entry if isinstance(entry, list) else [entry]:
            d = dict(d)
            d['origin'] = 'image-transcription'
            a['diagrams'].append(d)


def build(ir, prof, extra_anchors=None, supplement=None, aliases=None):
    root = build_tree(ir['blocks'])
    mode = parse_items(root, prof)
    warnings = []
    chapter, modules, comps = find_components(root, prof)
    if chapter is None:
        warnings.append({'level': 'FAIL', 'code': 'NO-COMPONENT-CHAPTER',
                         'msg': '未找到软件组件章节（components_chapter_regex），无法得到组件与接口'})
    interfaces = find_interfaces(comps, prof, warnings)
    find_types(root, comps, prof)
    for c in comps:
        c['design'] = design_of(c, interfaces, prof)
    find_dependencies(comps, interfaces, prof, aliases)
    anchors = find_anchors(root, chapter, modules, prof, extra_anchors)

    reqs = {}
    for n in root.walk():
        for a, b in n.upstream:
            if not a.lower().startswith('milestone'):
                reqs.setdefault(a, b)

    model = {
        'meta': {'source': ir['source'], 'sha256': ir['sha256'], 'format': ir['format'], 'item_mode': mode,
                 'aliases_used': len(aliases or {}), 'parser': PARSER},
        'modules': [{k: v for k, v in m.items() if not k.startswith('_')} for m in modules],
        'components': [{k: v for k, v in c.items() if not k.startswith('_')} for c in comps],
        'interfaces': interfaces,
        'dynamic': [a for a in anchors if a['category'] == 'dynamic'],
        'resource': [a for a in anchors if a['category'] == 'resource'],
        'performance': [a for a in anchors if a['category'] == 'performance'],
        'requirements': reqs,
        'warnings': warnings,
    }
    merge_supplement(model, supplement)
    for itf in interfaces:
        itf['key'] = f"interface:{itf['id']}" if itf['id'] else f"interface:NOID:{itf['component']}.{itf['name']}"
        itf['category'] = 'interface'
        itf.pop('part', None)
        itf['hash'] = content_hash({k: itf[k] for k in ('name', 'signature', 'description', 'params_in',
                                                         'params_out', 'returns', 'consumers')})
    for cat in ('dynamic', 'resource', 'performance'):
        for a in model[cat]:
            a['hash'] = content_hash({'name': a['name'], 'text': a['text'], 'diagrams': a['diagrams'],
                                      'transitions': a['transitions']})
    check(model)
    return model


def check(model):
    w = model['warnings']                         # layers / subsystems (the modules here) need no number
    hint = "（SAD 应按配置管理指南给它编号：<产品缩写>-SWAD-<项目>-<组件或 SYS>-00001）"
    for c in model['components']:
        if not c['id']:
            w.append({'level': 'WARN', 'code': 'NO-ID', 'msg': f"组件 {c['name']} 在 SAD 中没有编号{hint}"})
    for itf in model['interfaces']:
        if not itf['id']:
            w.append({'level': 'WARN', 'code': 'NO-ID', 'msg': f"接口 {itf['component']}.{itf['name']} 没有编号{hint}"})
    for cat in ('dynamic', 'resource', 'performance'):
        for a in model[cat]:
            if not a['id']:
                w.append({'level': 'WARN', 'code': 'NO-ID', 'msg': f"{cat} 锚点「{a['name']}」没有编号{hint}"})
    names = {}
    for itf in model['interfaces']:
        names.setdefault(itf['name'].lower(), set()).add(itf['name'])
    for variants in names.values():
        if len(variants) > 1:
            w.append({'level': 'WARN', 'code': 'NAME-CASE', 'msg': f"同一接口多种写法：{' / '.join(sorted(variants))}"})
    for a in model['dynamic']:
        has_src = any(d.get('origin', '').endswith('-source') for d in a['diagrams'])
        has_tr = any(d.get('origin') == 'image-transcription' for d in a['diagrams'])
        if a['images'] and not has_src and not has_tr and not a['transitions']:
            w.append({'level': 'TODO', 'code': 'IMAGE-ONLY',
                      'msg': f"动态行为「{a['name']}」只有图片（{len(a['images'])} 张）没有图源码：请 Claude 读图转写到 "
                             f"arch_supplement.json，并建议上游 SAD 附带 PlantUML/Mermaid 源码"})
        if not a['images'] and not a['diagrams'] and not a['transitions']:
            w.append({'level': 'WARN', 'code': 'NO-DIAGRAM', 'msg': f"动态行为「{a['name']}」既无图也无转移表，仅能按文字派生用例"})
    for a in model['dynamic']:
        for d in a['diagrams']:
            if d.get('origin') == 'image-transcription' and not d.get('verified'):
                w.append({'level': 'TODO', 'code': 'UNVERIFIED',
                          'msg': f"动态行为「{a['name']}」的读图转写尚未人工确认（verified=false）"})
                break


def summary(model, listing=False):
    lines = [f"SAD: {Path(model['meta']['source']).name}  (item mode: {model['meta']['item_mode']})",
             f"  modules      {len(model['modules']):4d}  {', '.join(m['short'] for m in model['modules'])}",
             f"  components   {len(model['components']):4d}  (" + ', '.join(
                 f"{d or 'type not stated'} {n}" for d in ('own', 'changed', 'config', '')
                 if (n := sum(c['design'] == d for c in model['components']))) + ')',
             f"  interfaces   {len(model['interfaces']):4d}",
             f"  dynamic      {len(model['dynamic']):4d}",
             f"  resource     {len(model['resource']):4d}",
             f"  performance  {len(model['performance']):4d}",
             f"  requirements {len(model['requirements']):4d} (upstream refs)"]
    if listing:
        for c in model['components']:
            n = sum(1 for i in model['interfaces'] if i['component'] == c['short'])
            lines.append(f"    [{c['module']}] {c['id'] or 'NO-ID'} {c['name']}  type={c['type'] or '-'} "
                         f"design={c['design'] or '-'} interfaces={n}  "
                         f"uses={len(c.get('uses', []))} external={len(c.get('uses_external', []))}")
        for cat in ('dynamic', 'resource', 'performance'):
            for a in model[cat]:
                dg = ','.join(d.get('origin', '?') for d in a['diagrams']) or '-'
                lines.append(f"    {cat:11s} {a['id'] or 'NO-ID':12s} {a['name'][:60]:60s} imgs={len(a['images'])} "
                             f"diag={dg} trans={len(a['transitions'])}")
    by = {}
    for w in model['warnings']:
        by.setdefault((w['level'], w['code']), []).append(w['msg'])
    for (lvl, code), msgs in sorted(by.items()):
        lines.append(f"  {lvl:5s} {code:18s} x{len(msgs)}")
        for m in msgs[: (len(msgs) if listing else 3)]:
            lines.append(f"        - {m}")
        if not listing and len(msgs) > 3:
            lines.append(f"        ... (+{len(msgs) - 3}, --list 查看全部)")
    return '\n'.join(lines)


def project_aliases(project):
    """Scan the project's source/include dirs for #define alias mappings (RTE/glue headers)."""
    root = project.resolve(project.get('sources.root'))
    if not root or not root.is_dir():
        return {}
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'host'))
    import aliases as _al
    dirs = [root] + [project.resolve(d) if Path(d).is_absolute() else root / d
                     for d in project.get('sources.include_dirs', [])]
    return _al.scan(dirs)


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ir', type=Path, required=True)
    ap.add_argument('--project', type=Path)
    ap.add_argument('--supplement', type=Path)
    ap.add_argument('-o', '--out', type=Path, required=True)
    ap.add_argument('--summary', action='store_true')
    ap.add_argument('--list', action='store_true')
    a = ap.parse_args()
    project = Project(a.project) if a.project else None
    prof = load_profile(project)
    supp = load_json(a.supplement) if a.supplement and a.supplement.exists() else None
    aliases = project_aliases(project) if project else {}
    model = build(load_json(a.ir), prof, project.get('sad.extra_anchors') if project else None, supp, aliases)
    save_json(a.out, model)
    if a.summary or a.list:
        print(summary(model, a.list))
    fails = [w for w in model['warnings'] if w['level'] == 'FAIL']
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
