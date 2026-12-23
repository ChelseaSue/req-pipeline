#!/usr/bin/env python3
"""swit release check: the gate of the delivery documents.

FAIL when
  - a document of the job has no output;
  - release_content.json still has 【待填：…】 (the agent's part is not done);
  - a field written for the new version (变更后…, storage path, checksum, review version …), an output file name or
    the register's sheet name still has a version string of the previous version;
  - a signature / stamp picture of the previous version is left;
  - the register's history is not numbered one after another.
Listed (not failed): 【TBD-待补充：…】 for a person, the fields carried from the previous version, the documents skipped.

  check.py --job <release_job.json>       -> release_check.json, exit 1 on FAIL
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))   # -I (swit.py) does not add the script folder

import argparse
import re
import sys
from pathlib import Path

import excel_form
import word_form
from rutil import TBD, TODO, load_job, load_json, load_profile, old_tokens_in, save_json, token_map


def walk(v, path=''):
    if isinstance(v, dict):
        for k, x in v.items():
            if not str(k).startswith('_'):
                yield from walk(x, f'{path}.{k}' if path else str(k))
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from walk(x, f'{path}[{i}]')
    else:
        yield path, v


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--job', required=True)
    a = ap.parse_args()
    job, jd = load_job(a.job)
    prof = load_profile(job)
    facts = load_json(jd / 'release_facts.json')
    content = load_json(jd / 'release_content.json')
    build = load_json(jd / 'release_build.json', default={'outputs': [], 'notes': [], 'problems': []})
    new = facts['versions']['new']
    fails, tbds = [], []
    pairs = set(token_map(facts['versions']['previous'], new))
    for b in facts['bases'].values():
        pairs |= set(token_map(b.get('own') or {}, new))
    pairs = sorted(pairs, key=lambda p: -len(p[0]))

    for path, v in walk(content.get('docs') or {}):
        if isinstance(v, str) and TODO in v:
            fails.append(f'还没写：{path}：{v[:80]}')
        elif isinstance(v, str) and TBD in v:
            tbds.append({'where': path, 'what': v})
    fails += [f'生成时的问题：{p}' for p in build.get('problems') or []]

    outs = {o['kind']: o for o in build.get('outputs') or []}
    for d in job['docs']:
        o = outs.get(d['kind'])
        if not o or not Path(o['output']).is_file():
            fails.append(f'{d["title"]}没有生成（先跑 release build）')
            continue
        name = Path(o['output']).name
        if old_tokens_in(name, pairs):
            fails.append(f'{d["title"]}：文件名里还有上个版本的版本号 {"、".join(old_tokens_in(name, pairs))}')
        filled = Path(o['filled'])
        if d['kind'] in ('handover', 'test_request'):
            r = word_form.read_doc(filled, prof)
            if r['table_images']:
                fails.append(f'{d["title"]}：表格里还有 {r["table_images"]} 张图片（上个版本的签字 / 章）')
            for f in prof['word']['fields']:
                if f.get('role') != 'after' or f['key'] not in r['fields']:
                    continue
                for lang, val in r['fields'][f['key']].items():
                    old = old_tokens_in(str(val), pairs)
                    if old:
                        fails.append(f'{d["title"]}「{(f.get("labels") or f.get("starts"))[0]}」（{lang}）还有上个版本的版本号：'
                                     f'{"、".join(old)}')
        elif d['kind'] == 'register':
            r = excel_form.read_register(filled, prof)
            fails += [f'{d["title"]}：{p}' for p in r['problems']]
            man = r.get('manage') or {}
            if new['software'] not in (man.get('sheet') or ''):
                fails.append(f'{d["title"]}：发布管理页的页名「{man.get("sheet")}」不是本版本')
            if old_tokens_in(man.get('sheet') or '', pairs):
                fails.append(f'{d["title"]}：页名还有上个版本的版本号')
            for k, spec in prof['register']['manage_fields'].items():
                val = (man.get('fields') or {}).get(k)
                if not k.startswith('_') and old_tokens_in(str(val or ''), pairs):
                    fails.append(f'{d["title"]}：发布管理页「{k}」还有上个版本的版本号')
            prev_crc = (facts['bases'][d['kind']].get('manage') or {}).get('fields', {}).get('checksum')
            if prev_crc and str(prev_crc).strip() and str(prev_crc).strip() == str((man.get('fields') or {}).get('checksum')).strip():
                fails.append(f'{d["title"]}：checksum 还是上个版本的值')
            wb = excel_form.openpyxl.load_workbook(str(filled))
            hist, _ = excel_form.register_parts(wb, prof)
            if hist is not None:
                hr, cols, last = excel_form.history(hist, prof)
                nos = [int(excel_form.text(excel_form.get(hist, rr, cols['no'])).strip())
                       for rr in range(hr + 1, (last or hr) + 1)
                       if re.fullmatch(r'\d+', excel_form.text(excel_form.get(hist, rr, cols['no'])).strip())]
                if nos != list(range(nos[0], nos[0] + len(nos))) if nos else False:
                    fails.append(f'{d["title"]}：履历表序号不连续：{nos}')
                prev_last = (facts['bases'][d['kind']].get('history') or {}).get('last', {}).get('no')
                if prev_last and nos and nos[-1] != int(prev_last) + 1:
                    fails.append(f'{d["title"]}：履历表没有追加本版本的一行（最后一行序号 {nos[-1]}）')
        elif d['kind'] == 'code_review':
            r = excel_form.read_review(filled, prof)
            if r.get('signature_images'):
                fails.append(f'{d["title"]}：签字区还有 {r["signature_images"]} 张图片（上个版本的签字）')
            for k in ('product_name', 'review_version'):
                if old_tokens_in(str((r.get('fields') or {}).get(k) or ''), pairs):
                    fails.append(f'{d["title"]}「{k}」还有上个版本的版本号')
            allowed = r.get('result_values') or []
            for no, c in (r.get('checks') or {}).items():
                if allowed and c['result'] and c['result'] not in allowed and TBD not in c['result']:
                    fails.append(f'{d["title"]}：第 {no} 项的结果「{c["result"]}」不是下拉值')

    report = {'ok': not fails, 'failures': fails, 'tbd': tbds, 'carried': content.get('carried') or [],
              'skipped': job.get('skipped') or [], 'notes': (build.get('notes') or []) + (content.get('notes') or []),
              'outputs': [{'title': o['title'], 'output': o['output']} for o in build.get('outputs') or []],
              'warnings': facts.get('warnings') or []}
    save_json(jd / 'release_check.json', report)
    print('release check:', 'PASS' if not fails else 'FAIL')
    for f in fails:
        print(f'  FAIL {f}')
    print(f'  TBD（留给人）：{len(tbds)} 处；沿用上一版待确认：{len(report["carried"])} 项；'
          f'跳过：{len(report["skipped"])} 份')
    return 0 if not fails else 1


if __name__ == '__main__':
    sys.exit(main())
