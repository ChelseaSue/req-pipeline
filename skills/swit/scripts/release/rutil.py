"""Shared helpers of swit's delivery mode (swit.py release ...).

The delivery documents of a version are filled on the delivery documents of the PREVIOUS version (the release register
keeps a growing history), so every script reads and writes fields found by their labels (assets/release_profile.json),
never by row / column numbers or form numbers.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import shutil
import sys
import unicodedata
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
from common import ASSETS, deep_merge, load_json, save_json  # noqa: E402

TODO = '【待填'                     # a value the agent still has to write (the gate fails on it)
TBD = '【TBD-待补充：'              # a value a person has to supply (listed, not failed)
VERSION_KEYS = ('software', 'app', 'boot', 'hardware', 'customer_sw', 'customer_part')
VERSION_TEXT = {'software': '软件版本号', 'app': 'APP 内部版本', 'boot': 'BOOT 内部版本', 'hardware': '硬件版本',
                'customer_sw': '客户软件版本号', 'customer_part': '客户零件号'}


def todo(what: str) -> str:
    return f'{TODO}：{what}】'


def tbd(what: str) -> str:
    return f'{TBD}{what}】'


def norm(s) -> str:
    """For label matching: NFKC, lower case, no whitespace at all ("移 交 类 型" == "移交类型")."""
    if s is None:
        return ''
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(s))).lower()


def starts(text, labels) -> str:
    """The label a text starts with ('' when none)."""
    t = norm(text)
    for lab in labels:
        n = norm(lab)
        if n and t.startswith(n):
            return lab
    return ''


def is_en(label: str) -> bool:
    return bool(label) and all(ord(ch) < 128 for ch in label)


def load_profile(job: dict | None = None) -> dict:
    prof = load_json(ASSETS / 'release_profile.json')
    return deep_merge(prof, (job or {}).get('profile_overrides') or {})


def doc_kind(name: str, prof: dict) -> str:
    """The delivery document kind of a file name ('' when it is none or ambiguous)."""
    base = os.path.basename(name)
    if base.startswith('~$'):
        return ''
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    n = re.sub(r'\s+', ' ', re.sub(r'[_\-.]+', ' ', stem.lower()))
    hits = []
    for kind, rule in prof['kinds'].items():
        if kind.startswith('_'):
            continue
        if ext not in ((('.doc', '.docx') if rule['type'] == 'word' else ('.xls', '.xlsx'))):
            continue
        if any(w.lower() in n for w in rule.get('never', [])):
            continue
        if all(any(w.lower() in n for w in group) for group in rule['all']):
            hits.append(kind)
    return hits[0] if len(hits) == 1 else ''


def scan_docs(folder: str | Path | None, prof: dict) -> dict[str, list[str]]:
    """{kind: [files]} directly in a folder (not recursive: one folder is one release)."""
    out: dict[str, list[str]] = {}
    if not folder or not Path(folder).is_dir():
        return out
    for f in sorted(Path(folder).iterdir()):
        if f.is_file():
            k = doc_kind(f.name, prof)
            if k:
                out.setdefault(k, []).append(f.as_posix())
    return out


# ------------------------------------------------------------------ versions
def token_map(old: dict, new: dict) -> list[tuple[str, str]]:
    """(old, new) version strings to replace, longest first so a short token never cuts into a longer one."""
    pairs = []
    for k in VERSION_KEYS:
        o, n = str(old.get(k) or '').strip(), str(new.get(k) or '').strip()
        if o and n and o != n and len(o) >= 3:
            pairs.append((o, n))
    od, nd = old.get('dids') or {}, new.get('dids') or {}
    for k, n in nd.items():
        o = str(od.get(k) or '').strip()
        if o and n and o != str(n) and len(o) >= 3:
            pairs.append((o, str(n)))
    return sorted(pairs, key=lambda p: -len(p[0]))


def replace_tokens(text: str, pairs) -> str:
    if not isinstance(text, str):
        return text
    for o, n in pairs:
        text = text.replace(o, n)
    return text


def old_tokens_in(text: str, pairs) -> list[str]:
    return [o for o, _ in pairs if isinstance(text, str) and o in text]


# ------------------------------------------------------------------ files
def checksums(path: Path) -> dict:
    data = path.read_bytes()
    st = path.stat()
    mt = dt.datetime.fromtimestamp(st.st_mtime)
    return {'name': path.name, 'path': path.as_posix(), 'size': len(data),
            'size_text': {'zh': f'{size_kb(len(data))} ({len(data):,} 字节)', 'en': f'{size_kb(len(data))} ({len(data):,} bytes)'},
            'mtime': mt.isoformat(timespec='seconds'),
            'mtime_text': {'zh': f'{mt.year}年{mt.month}月{mt.day}日，{mt:%H:%M:%S}',
                           'en': f'{mt:%B} {mt.day}, {mt.year}, {mt:%H:%M:%S}'},
            'md5': hashlib.md5(data).hexdigest(), 'crc32': f'0x{zlib.crc32(data) & 0xFFFFFFFF:08X}'}


def size_kb(n: int) -> str:
    """Like the Windows file properties: 523914 bytes -> '511 KB' (three significant digits, truncated)."""
    for unit, div in (('KB', 1024), ('MB', 1024 ** 2), ('GB', 1024 ** 3)):
        v = n / div
        if v < 1000 or unit == 'GB':
            if v >= 100:
                return f'{int(v)} {unit}'
            if v >= 10:
                return f'{int(v * 10) / 10:g} {unit}'
            return f'{int(v * 100) / 100:g} {unit}'
    return f'{n} B'


def to_editable(src: str | Path, work: Path) -> Path:
    """.doc / .xls -> .docx / .xlsx in the work folder (docs/convert.py); newer formats are copied."""
    src = Path(src)
    work.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in ('.docx', '.xlsx'):
        dst = work / src.name
        shutil.copyfile(src, dst)
        return dst
    sys.path.insert(0, str(SCRIPTS / 'docs'))
    import convert
    return convert.convert(src, work)


def to_format(src: Path, dst: Path) -> tuple[Path, str]:
    """Save the filled .docx / .xlsx as dst (the previous version's format). Returns (written file, note)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.suffix.lower() == src.suffix.lower():
        shutil.copyfile(src, dst)
        return dst, ''
    sys.path.insert(0, str(SCRIPTS / 'docs'))
    import convert
    if convert.convert_back(src, dst):
        return dst, ''
    keep = dst.with_suffix(src.suffix)
    shutil.copyfile(src, keep)
    return keep, (f'{dst.name}：本机没有 Word/Excel（或 WPS、LibreOffice）可把它存回 {dst.suffix}，'
                  f'输出为 {keep.suffix}，需要时请用 Office 另存为 {dst.suffix}')


def load_job(path: str | Path) -> tuple[dict, Path]:
    p = Path(path).resolve()
    return load_json(p), p.parent


__all__ = ['TODO', 'TBD', 'todo', 'tbd', 'norm', 'starts', 'is_en', 'load_profile', 'doc_kind', 'scan_docs',
           'token_map', 'replace_tokens', 'old_tokens_in', 'checksums', 'to_editable', 'to_format', 'load_job',
           'load_json', 'save_json', 'VERSION_KEYS', 'VERSION_TEXT']
