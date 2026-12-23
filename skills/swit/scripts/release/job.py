#!/usr/bin/env python3
"""swit release init: write release_job.json - which delivery documents this version needs and what each is based on.

The document set is what the template library's sub-folder for the version kind holds (大版本/ or 小版本/). Each
document is filled on the previous version's document of the same kind (--prev-dir: the release register keeps the
history of every version), or on the template library's file when the previous version did not deliver that kind.
Documents marked skip in release_profile.json (SWE.6 qualification test record / report) are listed, not filled.

  job.py --job-dir <dir> | --project <swit_project.json>
         --kind 小版本|大版本 --version <new software version> --prev-ref <branch> --prev-commit <sha>
         --templates <library with 大版本/ 小版本/> [--prev-dir <previous version's delivery folder>]
         [--repo <git repo>] [--out <output folder>] [--file <release file> ...]
         [--set app=A... --set boot=B... --set did.F195=0207 ...]
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parent))   # -I (swit.py) does not add the script folder

import argparse
import sys
from pathlib import Path

from rutil import VERSION_KEYS, load_profile, save_json, scan_docs


def parse_sets(items) -> dict:
    out: dict = {'dids': {}}
    for it in items or []:
        if '=' not in it:
            raise SystemExit(f'--set 需要 键=值：{it}')
        k, v = (x.strip() for x in it.split('=', 1))
        if k.startswith('did.'):
            out['dids'][k[4:]] = v
        elif k in VERSION_KEYS:
            out[k] = v
        else:
            raise SystemExit(f'--set 不认识的键 {k}（可用：{", ".join(VERSION_KEYS)}、did.<名称>）')
    return out


def make_job(kind: str, version: str, templates: str, prev_dir: str = '', prof: dict | None = None, **kw) -> dict:
    prof = prof or load_profile()
    sub = prof['kind_dirs'].get(kind, kind)
    lib = Path(templates) / sub
    if not lib.is_dir():
        if scan_docs(templates, prof):             # a flat folder: its documents are the set for any kind
            lib = Path(templates)
        else:
            raise SystemExit(f'模板库里没有「{sub}」目录，也没有可识别的交付文档：{templates}')
    wanted = scan_docs(lib, prof)
    prev = scan_docs(prev_dir, prof) if prev_dir else {}
    docs, skipped, problems = [], [], []
    for k, files in wanted.items():
        rule = prof['kinds'][k]
        if rule.get('skip'):
            skipped += [{'kind': k, 'title': rule['title'], 'file': f, 'why': rule['skip']} for f in files]
            continue
        if len(files) > 1 or len(prev.get(k, [])) > 1:
            problems.append(f'{rule["title"]}有多份：{"、".join(Path(f).name for f in (prev.get(k) or files))}，请只留一份')
            continue
        base, src = (prev[k][0], 'previous') if prev.get(k) else (files[0], 'templates')
        docs.append({'kind': k, 'title': rule['title'], 'base': base, 'base_from': src})
    known = {f for fs in wanted.values() for f in fs}
    unrecognized = [f.as_posix() for f in sorted(lib.iterdir()) if f.is_file() and f.as_posix() not in known
                    and not f.name.startswith('~$')]
    versions = {k: '' for k in VERSION_KEYS}
    versions['dids'] = {}
    sets = kw.pop('sets', {}) or {}
    versions.update({k: v for k, v in sets.items() if k != 'dids'})
    versions['dids'].update(sets.get('dids') or {})
    versions['software'] = version
    job = {'_说明': '交付模式的任务文件（swit.py release init 生成）。versions 只写有变化的项，空着的沿用上一版。',
           'kind': sub, 'version': version, 'templates_dir': str(Path(templates).as_posix()),
           'previous_dir': Path(prev_dir).as_posix() if prev_dir else '',
           'previous': {'ref': kw.get('prev_ref') or '', 'commit': kw.get('prev_commit') or ''},
           'repo': kw.get('repo') or '', 'head': kw.get('head') or 'HEAD', 'docs_root': kw.get('docs_root') or '',
           'out_dir': kw.get('out') or '', 'versions': versions, 'release_files': kw.get('files') or [],
           'main_file': '', 'integration_test': kw.get('integration_test') or {}, 'unit_test': kw.get('unit_test') or {},
           'project': kw.get('project') or '', 'docs': docs, 'skipped': skipped,
           'unrecognized': unrecognized, 'problems': problems}
    return job


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--job-dir')
    ap.add_argument('--project')
    ap.add_argument('--kind', required=True)
    ap.add_argument('--version', required=True)
    ap.add_argument('--prev-ref', default='')
    ap.add_argument('--prev-commit', default='')
    ap.add_argument('--templates', required=True)
    ap.add_argument('--prev-dir', default='')
    ap.add_argument('--repo', default='')
    ap.add_argument('--docs-root', default='')
    ap.add_argument('--out', default='')
    ap.add_argument('--file', action='append', default=[])
    ap.add_argument('--set', action='append', default=[])
    a = ap.parse_args()
    repo, out, jd = a.repo, a.out, a.job_dir
    if a.project:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from common import Project
        prj = Project(a.project)
        jd = jd or str(prj.wsp('release', a.version))
        repo = repo or (str(prj.resolve(prj.get('sources.root'))) if prj.get('sources.root') else '')
        od = prj.get('output.dir')
        out = out or (str(Path(prj.resolve(od)) / 'release' / a.version) if od else '')
    if not jd:
        raise SystemExit('需要 --job-dir 或 --project')
    jd = Path(jd)
    out = out or str(jd / 'out')
    job = make_job(a.kind, a.version, a.templates, a.prev_dir, sets=parse_sets(a.set), prev_ref=a.prev_ref,
                   prev_commit=a.prev_commit, repo=repo, out=out, files=[Path(f).as_posix() for f in a.file],
                   docs_root=a.docs_root, project=a.project or '')
    p = save_json(jd / 'release_job.json', job)
    print(f'release job: {p}')
    for d in job['docs']:
        print(f"  {d['title']}: 底稿 {Path(d['base']).name}（{'上个版本' if d['base_from'] == 'previous' else '模板库'}）")
    for s in job['skipped']:
        print(f"  跳过 {Path(s['file']).name}：{s['why']}")
    for f in job['unrecognized']:
        print(f'  不认识的文件（不处理）：{Path(f).name}')
    for x in job['problems']:
        print(f'  ERROR {x}')
    return 1 if job['problems'] or not job['docs'] else 0


if __name__ == '__main__':
    sys.exit(main())
