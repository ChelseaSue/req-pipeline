#!/usr/bin/env python3
"""swit release build: fill every delivery document from release_content.json.

Each document is filled on an editable copy of its base (.docx / .xlsx), then saved in the base's format (.doc /
.xls when the previous version was) under the base's file name with the previous version's version strings
replaced by the new ones. The previous version's signatures are removed on the way; nothing is signed.

  build.py --job <release_job.json>
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))   # -I (swit.py) does not add the script folder

import argparse
import sys
from pathlib import Path

import excel_form
import word_form
from rutil import load_job, load_json, load_profile, save_json, to_format, token_map, replace_tokens


def out_name(base: str, own: dict, new: dict) -> str:
    p = Path(base)
    stem = replace_tokens(p.stem, token_map(own, new))
    if stem == p.stem and new.get('software') and new['software'] not in stem:
        stem = f'{stem}_{new["software"]}'
    return stem + p.suffix


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--job', required=True)
    a = ap.parse_args()
    job, jd = load_job(a.job)
    prof = load_profile(job)
    facts = load_json(jd / 'release_facts.json')
    content = load_json(jd / 'release_content.json')
    out_dir = Path(job.get('out_dir') or jd / 'out')
    out_dir.mkdir(parents=True, exist_ok=True)
    filled_dir = jd / 'work' / 'filled'
    filled_dir.mkdir(parents=True, exist_ok=True)
    new = facts['versions']['new']
    result, rc = {'outputs': [], 'notes': [], 'problems': []}, 0
    for d in job['docs']:
        k = d['kind']
        base = facts['bases'].get(k)
        values = (content.get('docs') or {}).get(k)
        if not base or values is None:
            result['problems'].append(f'{d["title"]}：没有事实或内容（先跑 release facts）')
            rc = 1
            continue
        name = out_name(d['base'], base['own'], new)
        ed = Path(base['editable'])
        filled = filled_dir / (Path(name).stem + ed.suffix)
        if k in ('handover', 'test_request'):
            r = word_form.fill_doc(ed, filled, values.get('fields') or {}, prof)
        elif k == 'register':
            r = excel_form.fill_register(ed, filled, values, prof)
        elif k == 'code_review':
            r = excel_form.fill_review(ed, filled, values, prof)
        else:
            continue
        written, note = to_format(filled, out_dir / name)
        if note:
            result['notes'].append(note)
        result['outputs'].append({'kind': k, 'title': d['title'], 'base': d['base'], 'filled': filled.as_posix(),
                                  'output': written.as_posix(), 'images_removed': r.get('images_removed', 0),
                                  'problems': r['problems']})
        result['problems'] += [f'{d["title"]}：{p}' for p in r['problems']]
        print(f'{d["title"]} -> {written}')
        for p in r['problems']:
            print(f'  ERROR {p}')
    save_json(jd / 'release_build.json', result)
    for n in result['notes']:
        print(f'  NOTE {n}')
    return 1 if rc or result['problems'] else 0


if __name__ == '__main__':
    sys.exit(main())
