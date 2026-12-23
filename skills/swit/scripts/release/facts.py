#!/usr/bin/env python3
"""swit release facts: everything the delivery documents of this version are filled from, and a draft of them.

  release_facts.json   - the previous version's documents read field by field, the versions before and after,
                         the commits since the previous version (defect numbers found in their messages), the
                         changed files, the release files (size, time, MD5, CRC32), the design documents found in the
                         project, where the new version strings are in the code, the test conclusions
  release_content.json - a draft of every field: computed where the facts decide it, carried from the previous
                         version where a person decides it (listed under "carried"), 【待填：…】 where the agent
                         writes it (changes, transfer type, code review pre-check). Not overwritten without --force.

  facts.py --job <release_job.json> [--force]
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))   # -I (swit.py) does not add the script folder

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

import excel_form
import word_form
from rutil import (VERSION_KEYS, checksums, load_job, load_json, load_profile, norm, replace_tokens, save_json, tbd,
                   to_editable, todo, token_map)

VERSIONY = re.compile(r'[A-Za-z]?\d{5,}|\d+\.\d+')


def git(repo, *args) -> str:
    r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace')
    if r.returncode != 0:
        raise RuntimeError(f'git {" ".join(args)}: {r.stderr.strip()[:300]}')
    return r.stdout


# ------------------------------------------------------------------ reading the base documents
def read_base(doc: dict, work: Path, prof: dict) -> dict:
    ed = to_editable(doc['base'], work / 'base')
    if doc['kind'] in ('handover', 'test_request'):
        r = word_form.read_doc(ed, prof)
        f = r['fields']
        own = {'software': zh(f, 'sw_after'), 'hardware': pick_hw(f)}
        text = '\n'.join(zh(f, 'content_after') or [])
        for key, pat in (('app', r'APP\s*版本号\s*[:：]\s*(\S+)'), ('boot', r'BOOT\s*版本号\s*[:：]\s*(\S+)')):
            m = re.search(pat, text, re.I)
            if m:
                own[key] = m.group(1)
        return {'editable': ed.as_posix(), 'fields': f, 'table_images': r['table_images'], 'own': own}
    if doc['kind'] == 'register':
        r = excel_form.read_register(ed, prof)
        m = (r.get('manage') or {}).get('fields') or {}
        title = (r.get('manage') or {}).get('sheet') or ''
        hit = re.search(r'([A-Za-z]?\d[\w.]*)\s*[】\]]?\s*$', title)
        last = (r.get('history') or {}).get('last') or {}
        own = {'software': hit.group(1) if hit else '', 'app': m.get('app_internal') or '',
               'boot': m.get('boot_internal') or '', 'hardware': m.get('hw_internal') or last.get('hw') or '',
               'customer_sw': m.get('app_customer') or '', 'customer_part': m.get('customer_part') or '',
               'dids': dids_of(last.get('customer') or '')}
        return {'editable': ed.as_posix(), **r, 'own': own}
    if doc['kind'] == 'code_review':
        r = excel_form.read_review(ed, prof)
        return {'editable': ed.as_posix(), **r, 'own': {'software': (r.get('fields') or {}).get('review_version') or ''}}
    return {'editable': ed.as_posix(), 'own': {}}


def zh(fields, key):
    v = fields.get(key) or {}
    return v.get('zh', v.get('en'))


def pick_hw(f) -> str:
    after, before = zh(f, 'hw_after') or '', zh(f, 'hw_before') or ''
    return after if VERSIONY.search(after) else before


def dids_of(text: str) -> dict:
    return {m.group(1): m.group(2) for m in re.finditer(r'^\s*([A-Za-z]?[0-9A-Fa-f]{3,5})\s*[:：]\s*(\S+)', text or '', re.M)}


def previous_versions(job, bases) -> tuple[dict, list[str]]:
    """The versions of the previous release: from the previous version's documents, else from the templates."""
    warn = []
    pool = [b for d, b in bases if d['base_from'] == 'previous'] or [b for _, b in bases]
    softs = sorted({b['own'].get('software') for b in pool if b['own'].get('software')})
    if len(softs) > 1:
        warn.append(f'底稿的版本号不一致（{"、".join(softs)}），「变更前」按最新的 {softs[-1]}；'
                    f'请用 --prev-dir 指定上个版本的交付目录')
    out = {k: '' for k in VERSION_KEYS}
    out['dids'] = {}
    pref = [b for b in pool if b['own'].get('software') == (softs[-1] if softs else '')] + pool
    for k in VERSION_KEYS:
        out[k] = next((b['own'][k] for b in pref if b['own'].get(k)), '')
    for b in reversed(pref):
        out['dids'].update(b['own'].get('dids') or {})
    return out, warn


# ------------------------------------------------------------------ project facts
def git_facts(job, prof) -> dict:
    repo, prev, head = job.get('repo'), (job.get('previous') or {}).get('commit'), job.get('head') or 'HEAD'
    if not repo or not Path(repo).exists():
        return {'available': False, 'why': '没有给代码仓库（repo）'}
    if not prev:
        return {'available': False, 'why': '没有给上个版本的提交'}
    try:
        raw = git(repo, 'log', '--no-merges', '--format=%H%x1f%ad%x1f%an%x1f%s%x1f%b%x1e', '--date=short',
                  f'{prev}..{head}')
        stat = git(repo, 'diff', '--shortstat', prev, head).strip()
        names = git(repo, 'diff', '--name-status', prev, head).strip().splitlines()
    except RuntimeError as e:
        return {'available': False, 'why': str(e)}
    pats = [re.compile(p) for p in prof['defect_id_patterns']]
    ignore = tuple(x.upper() + '-' for x in prof['ignore_id_prefixes'])
    commits = []
    for rec in raw.split('\x1e'):
        rec = rec.strip('\n')
        if not rec.strip():
            continue
        sha, date, author, subject, body = (rec.split('\x1f') + [''] * 5)[:5]
        ids = []
        for p in pats:
            for m in p.finditer(subject + '\n' + body):
                t = m.group(0)
                if not t.upper().startswith(ignore) and t not in ids:
                    ids.append(t)
        commits.append({'sha': sha[:10], 'date': date, 'author': author, 'subject': subject,
                        'body': body.strip()[:1500], 'defect_ids': ids})
    return {'available': True, 'range': f'{prev}..{head}', 'head': git(repo, 'rev-parse', head).strip(),
            'commits': commits, 'shortstat': stat,
            'changed_files': [dict(zip(('status', 'path'), ln.split('\t', 1))) for ln in names if '\t' in ln]}


def where_in_code(job, values: dict) -> dict:
    repo, head = job.get('repo'), job.get('head') or 'HEAD'
    out = {}
    if not repo or not Path(repo).exists():
        return out
    for k, v in values.items():
        if not v or len(str(v)) < 4:
            continue
        r = subprocess.run(['git', '-C', str(repo), 'grep', '-n', '-F', str(v), head, '--'], capture_output=True,
                           text=True, encoding='utf-8', errors='replace')
        hits = [ln.split(':', 1)[1] if ln.startswith(head + ':') else ln for ln in r.stdout.splitlines()]
        out[k] = {'value': v, 'found': bool(hits), 'where': hits[:5]}
    return out


def design_docs(job, prof) -> dict:
    root = job.get('docs_root') or job.get('repo')
    out = {}
    if not root or not Path(root).is_dir():
        return out
    rx = re.compile(r'(?i)(?:^|[_\-\s(（])v(\d+(?:\.\d+)+)')
    seen = 0
    for p in Path(root).rglob('*'):
        if any(part.startswith('.') or part in ('build', 'node_modules', '__pycache__') for part in p.parts):
            continue
        if not p.is_file() or p.suffix.lower() not in ('.doc', '.docx', '.xls', '.xlsx', '.pdf', '.md'):
            continue
        seen += 1
        if seen > 20000:
            break
        n = norm(p.stem)
        for title, words in prof['design_docs'].items():
            if title.startswith('_') or not any(norm(w) in n for w in words):
                continue
            m = rx.search(p.stem)
            out.setdefault(title, []).append({'path': p.as_posix(), 'version': f'V{m.group(1)}' if m else ''})
    return out


def test_facts(job) -> dict:
    it = job.get('integration_test') or {}
    if not it and job.get('project'):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        try:
            from common import Project
            prj = Project(job['project'])
            rounds = sorted(prj.wsp('results').glob('round_*.json'), key=lambda p: p.stat().st_mtime)
            if rounds:
                r = load_json(rounds[-1])
                vs = [x.get('verdict', 'not_run') for x in (r.get('results') or {}).values()]
                it = {'round': r.get('round'), 'total': len(vs), **{v: vs.count(v) for v in set(vs)},
                      'passed': vs.count('pass') > 0 and vs.count('fail') == 0}
        except Exception as e:      # the facts still help without the test round
            it = {'error': str(e)}
    return {'integration_test': it, 'unit_test': job.get('unit_test') or {}}


# ------------------------------------------------------------------ the draft
def yes_value(values):
    return next((v for v in values if v.upper().startswith('Y')), 'Y')


def draft(job, facts, prof) -> dict:
    prev, new = facts['versions']['previous'], facts['versions']['new']
    files = facts['release_files']
    main = next((f for f in files if f['path'] == job.get('main_file')), None) or (files[0] if files else None)
    today = dt.date.today().isoformat()
    docs, carried = {}, []

    def carry(kind, key, label, value):
        carried.append({'doc': kind, 'field': key, 'label': label, 'value': value})
        return value

    for d in job['docs']:
        k, base = d['kind'], facts['bases'][d['kind']]
        pairs = token_map(base['own'], new)
        if k in ('handover', 'test_request'):
            f, out = base['fields'], {}
            labels = {x['key']: (x.get('labels') or x.get('starts'))[0] for x in prof['word']['fields']}
            for key in ('urgency', 'shell_label', 'tooling'):
                if key in f:
                    out[key] = carry(k, key, labels[key], {'checked': zh(f, key)['checked']})
            for key in ('project_no', 'product', 'ic', 'project_level', 'config_path'):
                if key in f:
                    v = f[key]
                    out[key] = carry(k, key, labels[key], v['zh'] if v.get('en', v['zh']) == v['zh'] else v)
            out['transfer_type'] = todo('按本次变更选移交类型：{"checked": ["BUG修复"]}；有新增或变更选「变更」，'
                                        '并用 "replace": {"此处请填写变更号": "<REQ 编号>"} 写变更号；没有上个版本选「首版」')
            out['sw_before'] = prev['software'] or tbd('上个版本的软件版本号')
            out['sw_after'] = new['software']
            hw_changed = new['hardware'] and new['hardware'] != prev['hardware']
            out['hw_before'] = prev['hardware'] or zh(f, 'hw_before') or ''
            if hw_changed:
                out['hw_after'] = new['hardware']
            else:
                own_after = zh(f, 'hw_after') or ''
                out['hw_after'] = carry(k, 'hw_after', labels['hw_after'],
                                        own_after if own_after and not VERSIONY.search(own_after) else prev['hardware'])
            if 'file_size' in f:
                out['file_size'] = main['size_text'] if main else tbd('发布文件（大小）')
                out['file_time'] = main['mtime_text'] if main else tbd('发布文件（修改时间）')
            out['crc_of_data'] = tbd('J-Flash 读取的 CRC of data')
            if 'svn_rev' in f:
                out['svn_rev'] = tbd('上传后的 SVN 版本')
            if 'storage_path' in f:
                out['storage_path'] = carry(k, 'storage_path', labels['storage_path'],
                                            replace_tokens(zh(f, 'storage_path') or '', pairs))
            langs = sorted(f.get('content_after', {}).keys()) or ['zh']
            for key, what in (('content_before', '修改前内容：沿用上一版「修改后内容」的写法，内容是上个版本的情况'),
                              ('content_after', '修改后内容：APP / BOOT 分组写新增、变更、修复内容（提交说明里有缺陷编号就带上，没有只写内容），'
                                                '有「关键信息」段的按本次版本号更新')):
                out[key] = {lg: [todo(what + ('（英文）' if lg == 'en' else ''))] for lg in langs} if len(langs) > 1 \
                    else [todo(what)]
            if 'submissions' in f:
                subs = {}
                for letter, it in (zh(f, 'submissions') or {}).items():
                    subs[letter] = {'yes': it['yes'], 'version': replace_tokens(it['version'], pairs)}
                out['submissions'] = carry(k, 'submissions', labels['submissions'], subs)
            docs[k] = {'fields': out}
        elif k == 'register':
            h = (base.get('history') or {}).get('last') or {}
            man = base.get('manage') or {}
            no = int(h['no']) + 1 if re.fullmatch(r'\d+', h.get('no') or '') else 1
            remark = re.sub(r'0x[0-9A-Fa-f]+', tbd('J-Flash 读取的 CRC of data'), h.get('remark') or '')
            row = {'no': no, 'project_no': carry(k, 'history_row.project_no', '履历表：项目编号', h.get('project_no')),
                   'hw': new['hardware'] or prev['hardware'],
                   'sw_internal': replace_tokens(h.get('sw_internal') or '', pairs),
                   'customer': replace_tokens(h.get('customer') or '', pairs),
                   'notes': todo('版本说明：按上一行的写法（APP: / BOOT: 下分 新增内容 / 变更内容 / 修复内容）写本次变更'),
                   'publisher': carry(k, 'history_row.publisher', '履历表：发布者', h.get('publisher')),
                   'date': today, 'remark': remark or tbd('J-Flash 读取的 CRC of data')}
            title = man.get('sheet') or ''
            own_sw = base['own'].get('software')
            mt = title.replace(own_sw, new['software']) if own_sw and own_sw in title else todo('发布管理页的页名')
            docs[k] = {'history_row': row, 'manage_title': mt,
                       'manage': {'date': today, 'app_internal': new['app'] or prev['app'],
                                  'app_customer': new['customer_sw'] or prev['customer_sw'],
                                  'customer_part': new['customer_part'] or prev['customer_part'],
                                  'boot_internal': new['boot'] or prev['boot'],
                                  'hw_internal': new['hardware'] or prev['hardware'],
                                  'checksum': tbd('J-Flash 读取的 CRC of data')},
                       'functions_add': []}
        elif k == 'code_review':
            fl = base.get('fields') or {}
            yv = yes_value(base.get('result_values') or [])
            it, ut = facts['tests']['integration_test'], facts['tests']['unit_test']
            code = facts['in_code']
            checks = {}
            for no, c in (base.get('checks') or {}).items():
                if c['kind'] == 'unit':
                    v = yv if ut.get('passed') else tbd('静态验证和单元测试的结论')
                elif c['kind'] == 'integration':
                    v = yv if it.get('passed') else todo('集成测试未通过或没有结论：按实际情况选结果并写说明')
                elif c['kind'] == 'qualification':
                    v = tbd('合格性测试（SWE.6）结论')
                elif c['kind'] == 'version':
                    want = [x for x in ('app', 'boot') if new.get(x)]
                    ok = want and all((code.get(x) or {}).get('found') for x in want)
                    v = yv if ok else todo('给出的 APP / BOOT 版本号在代码里没有找到（见 facts.in_code），核对后选结果并记缺陷')
                else:
                    v = todo(f'AI 预审：{c["item"]}（结果取下拉值之一，不通过写发现并加缺陷）')
                checks[no] = {'result': v, 'finding': ''}
            docs[k] = {'fields': {'product_name': replace_tokens(fl.get('product_name') or '', pairs),
                                  'review_version': new['software'], 'scale': tbd('工作产品规模'),
                                  'review_date': None, 'review_status': None},
                       'clear_meeting': True, 'checks': checks, 'defects_add': [], 'keep_open_defects': True}
    return {'_说明': '交付文件内容（swit.py release facts 生成的草稿）。【待填：…】由 agent 写；【TBD-待补充：…】留给人；'
                    'carried 是沿用上一版、需要人确认的栏目。写完运行 release build。',
            'docs': docs, 'carried': carried, 'notes': []}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--job', required=True)
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    job, jd = load_job(a.job)
    prof = load_profile(job)
    work = jd / 'work'
    bases = []
    for d in job['docs']:
        bases.append((d, read_base(d, work, prof)))
    prev, warn = previous_versions(job, bases)
    new = {k: (job.get('versions') or {}).get(k) or prev.get(k, '') for k in VERSION_KEYS}
    new['dids'] = {**prev.get('dids', {}), **((job.get('versions') or {}).get('dids') or {})}
    given = {k for k in VERSION_KEYS if (job.get('versions') or {}).get(k)}
    files = []
    for f in job.get('release_files') or []:
        if Path(f).is_file():
            files.append(checksums(Path(f)))
        else:
            warn.append(f'发布文件不存在：{f}')
    facts = {'job': Path(a.job).resolve().as_posix(), 'kind': job['kind'], 'version': job['version'],
             'versions': {'previous': prev, 'new': new, 'given': sorted(given),
                          'carried': [k for k in VERSION_KEYS if k not in given and prev.get(k)]},
             'bases': {d['kind']: b for d, b in bases}, 'git': git_facts(job, prof),
             'release_files': files, 'design_docs': design_docs(job, prof),
             'in_code': where_in_code(job, {k: new[k] for k in ('app', 'boot', 'software', 'customer_sw')}),
             'tests': test_facts(job), 'skipped': job.get('skipped') or [], 'warnings': warn}
    save_json(jd / 'release_facts.json', facts)
    cp = jd / 'release_content.json'
    if cp.exists() and not a.force:
        print(f'kept {cp} (--force to redraft)')
    else:
        save_json(cp, draft(job, facts, prof))
        print(f'draft {cp}')
    print(f'facts {jd / "release_facts.json"}')
    g = facts['git']
    print(f"  commits: {len(g.get('commits', []))}" if g.get('available') else f"  git: {g.get('why')}")
    print(f"  versions carried from the previous release: {', '.join(facts['versions']['carried']) or '-'}")
    for w in warn:
        print(f'  WARN {w}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
