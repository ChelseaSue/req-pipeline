"""Shared helpers for the swit scripts (stdlib only).

Everything project-specific lives in swit_project.json; this module only knows how to
load it, find templates by their document names (doc_names.py) and read/write JSON consistently.
"""
from __future__ import annotations

import copy
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS = SKILL_DIR / 'assets'

# a case ID: by the configuration management guide (<product>-SWIT-<project>-<component or SYS>-00001), or the
# older SWIT-00001 of an existing case register
CASE_ID_RE = re.compile(r'^(?:SWIT-\d{5}|[A-Z][A-Z0-9]*-SWIT-[A-Z0-9][A-Z0-9.]*(?:-[A-Z0-9][A-Z0-9.]*)*-[A-Z0-9][A-Z0-9_]*-\d{5})$')


def host_tool(name: str) -> str | None:
    """Resolve Windows batch launchers, excluding inherited Windows PATH entries in WSL."""
    path = os.get_exec_path()
    if sys.platform == 'linux' and 'microsoft' in os.uname().release.lower():
        path = [d for d in path if not re.match(r'^/mnt/[a-zA-Z]/', d)]
    return shutil.which(name, path=os.pathsep.join(path))


def utf8_console() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def load_json(path: str | Path, default=None):
    p = Path(path)
    if not p.exists():
        if default is not None:
            return copy.deepcopy(default)
        raise FileNotFoundError(p)
    with p.open('r', encoding='utf-8') as f:
        return json.load(f)


def save_json(path: str | Path, data) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + '.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, p)
    return p


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k.startswith('_comment'):
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def norm(s) -> str:
    """Normalise text for matching: NFKC, collapse whitespace, strip."""
    if s is None:
        return ''
    s = unicodedata.normalize('NFKC', str(s))
    return re.sub(r'\s+', ' ', s).strip()


def content_hash(obj) -> str:
    txt = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(txt.encode('utf-8')).hexdigest()[:16]


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- project config

class Project:
    """swit_project.json + resolved workspace paths.

    Relative paths inside the config resolve against the config file's directory.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.root = self.path.parent
        defaults = load_json(ASSETS / 'swit_project.defaults.json')
        self.cfg = deep_merge(defaults, load_json(self.path))
        ws = self.cfg.get('workspace') or 'swit_ws'
        self.ws = self.resolve(ws)

    # ---- paths
    def resolve(self, p: str | Path | None) -> Path | None:
        if p in (None, ''):
            return None
        p = Path(os.path.expandvars(os.path.expanduser(str(p))))
        return p if p.is_absolute() else (self.root / p).resolve()

    def wsp(self, *parts: str) -> Path:
        return self.ws.joinpath(*parts)

    def get(self, dotted: str, default=None):
        cur = self.cfg
        for k in dotted.split('.'):
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    # ---- templates
    def template(self, key: str) -> Path:
        """Locate a template in templates.dir by the document's name (软件集成测试用例 / Software Integration
        Test Cases ...; doc_names.py), not by its company form number, which changes between releases.

        templates.files.<key> names the file when the folder holds several of a kind (a person chooses: no guessing
        between versions); templates.patterns.<key> (a glob) is still honoured for older project files.
        """
        tdir = self.resolve(self.get('templates.dir'))
        if not tdir:
            raise KeyError('templates.dir not configured')
        chosen = self.get(f'templates.files.{key}')
        if chosen:
            p = Path(chosen) if Path(chosen).is_absolute() else tdir / chosen
            if not p.is_file():
                raise FileNotFoundError(f'templates.files.{key}: {p} not found')
            return p
        pattern = self.get(f'templates.patterns.{key}')
        if pattern:
            hits = [Path(h) for h in glob.glob(str(tdir / pattern)) if not Path(h).name.startswith('~$')]
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from doc_names import kind_of
            kind = f'it_{key}'
            hits = sorted(p for p in tdir.iterdir() if p.is_file() and kind_of(p.name) == kind) if tdir.is_dir() else []
        if not hits:
            raise FileNotFoundError(f'no {key} template in {tdir}')
        if len(hits) > 1:
            raise ValueError(f'several {key} templates in {tdir}: ' + ', '.join(p.name for p in hits)
                             + f' — name the one to use in templates.files.{key}')
        return hits[0]

    # ---- language
    def lang(self) -> str:
        return self.get('content_language', 'en')

    def text(self, zh: str, en: str) -> str:
        lang = self.lang()
        if lang == 'zh':
            return zh
        if lang == 'bilingual':
            return f'{zh} {en}'
        return en


# --------------------------------------------------------------------------- what is a test object

WHY_CONFIG = {'MCAL': ('MCAL，只配置', 'MCAL, configured only'), 'BSW': ('BSW，只配置', 'BSW, configured only'),
              'COTS': ('外购件，只配置', 'bought component, configured only'),
              'STD': ('标准件，只配置', 'standard component, configured only')}


def config_reason(c: dict) -> tuple[str, str]:
    """(zh, en) why a component whose architecture design is configuration only is no test object."""
    layer = 'MCAL' if re.search(r'(?i)mcal|amal|微控制器', c.get('layer') or '') else 'BSW'
    return WHY_CONFIG.get(c.get('type') or '', WHY_CONFIG[layer])


def excluded_components(prj: Project, model: dict) -> dict[str, dict]:
    """{short name: {name, reason, requirements}} of the components that are no object of the integration test: the
    ones scope.exclusions names (`component`), and the BSW / MCAL / bought ones the architecture only configures
    unless scope.components takes them in. They are stubbed at the boundary; the calls our components make to them are
    still tested."""
    by = {c['short']: c for c in model.get('components', [])}
    scope = prj.get('scope.components') or []
    out = {}
    for c in by.values():
        if c.get('design') == 'config' and c['short'] not in scope:
            out[c['short']] = {'name': c['name'], 'reason': prj.text(*config_reason(c)),
                               'requirements': c.get('requirements') or []}
    for e in prj.get('scope.exclusions') or []:
        c = by.get(e.get('component') or '')
        if c and c['short'] not in scope:
            out[c['short']] = {'name': c['name'], 'reason': e.get('reason') or prj.text('人工排除', 'left out by a person'),
                               'requirements': e.get('requirements') or c.get('requirements') or []}
    return out


def integrated_components(prj: Project, model: dict) -> list[dict]:
    """The components linked with real code: scope.components, else all that are not excluded."""
    want, out = prj.get('scope.components') or [], excluded_components(prj, model)
    return [c for c in model['components'] if (c['short'] in want if want else c['short'] not in out)]


def untested_interfaces(prj: Project, model: dict) -> dict[str, str]:
    """{anchor key: reason} of the interfaces that get no case: those of excluded components, and the unchanged
    services of a BSW / MCAL / bought component of which this project changes only a part."""
    gone = excluded_components(prj, model)
    design = {c['short']: c.get('design') for c in model.get('components', [])}
    out = {}
    for i in model.get('interfaces', []):
        if i['component'] in gone:
            out[i['key']] = gone[i['component']]['reason']
        elif design.get(i['component']) == 'changed' and i.get('status') not in ('new', 'modified'):
            out[i['key']] = prj.text('沿用的接口，本项目没有修改', 'taken over unchanged')
    return out


def tested_model(prj: Project, model: dict) -> dict:
    """The model with only the interfaces that are test objects (every other anchor as it is)."""
    skip = untested_interfaces(prj, model)
    return dict(model, interfaces=[i for i in model.get('interfaces', []) if i['key'] not in skip])


def pick(row: dict, *keys: str, default: str = '') -> str:
    for k in keys:
        if k in row and row[k] not in (None, ''):
            return row[k]
    return default


def die(msg: str, code: int = 2):
    print(f'error: {msg}', file=sys.stderr)
    sys.exit(code)
