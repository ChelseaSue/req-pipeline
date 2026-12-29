"""Which of the files a scan found are different documents (user request 2026-12-29).

A project folder keeps the same document several times: copies in other folders, older versions, review check lists
named after the document they review. All of them used to be chosen at once (8 HSI files of which 4 were different
documents), and what is chosen is used: the hardware context figure is drawn from every HSI chosen.

- the same document with the same content: one of them is kept, the others are listed as its copies
- the same document with different content (another version, or the same name): a person chooses, nothing is guessed
- a review check list is not the document it reviews: left out, a person may still take it
Only names and bytes decide; no model."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

CHECKLIST = re.compile(r"检查单|检查清单|检查表|check[ _-]?list", re.I)
# V1.0 / V1_13 / Rev2, a date 20261109, (1), 副本
VERSION = re.compile(r"(?<![a-z])(?:v|ver|rev)[ ._]?\d+(?:[._]\d+)*(?![a-z\d])|(?<!\d)20\d{6}(?!\d)|[(（](?:\d+|副本)[)）]|副本", re.I)


def doc_key(path: str) -> str:
    """The document a file is a version of: its name without version, date and copy marks, with the extension (a
    drawing and its exported PNG are two files, not two versions)."""
    p = Path(path)
    stem = re.sub(r"[\s_\-.]+", " ", VERSION.sub(" ", p.stem)).strip().lower()
    return (stem if re.search(r"\w", stem) else p.stem.lower()) + p.suffix.lower()


def _digest(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _content(paths: list[str]) -> dict[str, str]:
    """path -> what tells its content from the others' (read only where the size is the same)."""
    sizes: dict[str, int] = {}
    for p in paths:
        try:
            sizes[p] = Path(p).stat().st_size
        except OSError:
            sizes[p] = -1
    out = {}
    for p in paths:
        alone = sizes[p] < 0 or sum(1 for s in sizes.values() if s == sizes[p]) == 1
        try:
            out[p] = f"only:{p}" if alone else _digest(p)
        except OSError:
            out[p] = f"only:{p}"
    return out


def tidy(paths: list[str], checklists: bool = True) -> dict[str, Any]:
    """{"keep": the different documents, "copies": {kept: [the same content]}, "groups": {document: [versions]},
    "left_out": [check lists]}"""
    left_out = [p for p in paths if checklists and CHECKLIST.search(Path(p).name)]
    by_doc: dict[str, list[str]] = {}
    for p in paths:
        if p not in left_out:
            by_doc.setdefault(doc_key(p), []).append(p)
    keep, copies, groups = [], {}, {}
    for key, same in by_doc.items():
        content = _content(same) if len(same) > 1 else {}
        first: dict[str, str] = {}
        for p in same:
            c = content.get(p, p)
            if c in first:
                copies.setdefault(first[c], []).append(p)
            else:
                first[c] = p
        keep += first.values()
        if len(first) > 1:
            groups[key] = list(first.values())
    return {"keep": [p for p in paths if p in keep], "copies": copies, "groups": groups, "left_out": left_out}


# ------------------------------------------------------------------ one input row: {"paths", "candidates", "source",
# "removed", and when there is something to say "copies", "groups", "left_out", "both", "none", "taken"}
def open_groups(row: dict[str, Any]) -> dict[str, list[str]]:
    """The documents of the row of which several versions are chosen and nobody has decided yet."""
    paths, both = set(row.get("paths") or []), row.get("both") or []
    return {k: v for k, v in (row.get("groups") or {}).items() if k not in both and sum(p in paths for p in v) > 1}


def group_of(row: dict[str, Any], path: str) -> tuple[str, list[str]]:
    """(document, its versions) of a chosen file, ('', []) when there is only the one."""
    return next(((k, v) for k, v in (row.get("groups") or {}).items() if path in v), ("", []))


def group_text(files: list[str]) -> str:
    """What the versions of one document have in common, as the question to the person."""
    n = "两份" if len(files) == 2 else f" {len(files)} 份"
    if len({Path(p).name.lower() for p in files}) == 1:
        return f"这{n.strip()}文件同名，但内容不同，请选一份"
    return f"同一份文档有{'两' if len(files) == 2 else f' {len(files)} '}个版本，请选一份"


def choose(row: dict[str, Any], key: str, path: str) -> dict[str, Any]:
    """Use this version of the document; the others are taken out, and a rescan does not bring them back."""
    others = [p for p in (row.get("groups") or {}).get(key) or [] if p != path]
    paths = [p for p in row.get("paths") or [] if p not in others]
    removed = [p for p in row.get("removed") or [] if p != path]
    return {**_wanted(row, key), "paths": paths if path in paths else paths + [path],
            "removed": list(dict.fromkeys(removed + others)), "both": [k for k in row.get("both") or [] if k != key]}


def use_all(row: dict[str, Any], key: str) -> dict[str, Any]:
    return {**row, "both": list(dict.fromkeys((row.get("both") or []) + [key]))}


def use_none(row: dict[str, Any], key: str = "") -> dict[str, Any]:
    """都不用 (user request 2026-12-29): no version of the document; without `key`, none of the row's candidates. A
    rescan does not bring them back."""
    files = (row.get("groups") or {}).get(key) or [] if key else row.get("candidates") or []
    paths = [p for p in row.get("paths") or [] if p not in files]
    return {**row, "paths": paths, "candidates": [p for p in row.get("candidates") or [] if p not in files],
            "source": row.get("source", "") if paths else "", "removed": list(dict.fromkeys((row.get("removed") or []) + files)),
            "both": [k for k in row.get("both") or [] if k != key], "none": {**(row.get("none") or {}), key: list(files)}}


def _wanted(row: dict[str, Any], key: str) -> dict[str, Any]:
    """The row without a 都不用 for this document."""
    return {**{k: v for k, v in row.items() if k != "none"},
            **({"none": rest} if (rest := {k: v for k, v in (row.get("none") or {}).items() if k != key}) else {})}


def reopen(row: dict[str, Any], key: str) -> dict[str, Any]:
    """改选: every version is offered again."""
    if not key:                                      # the row's candidates
        files = (row.get("none") or {}).get("") or []
        return {**_wanted(row, ""), "candidates": files, "removed": [p for p in row.get("removed") or [] if p not in files]}
    group = (row.get("groups") or {}).get(key) or []
    row = {**_wanted(row, key), "source": row.get("source") or "脚本匹配",
           "candidates": list(dict.fromkeys((row.get("candidates") or []) + group))}
    return {**row, "paths": list(dict.fromkeys([p for p in row.get("paths") or [] if p not in group] + group)),
            "removed": [p for p in row.get("removed") or [] if p not in group],
            "both": [k for k in row.get("both") or [] if k != key]}


def take(row: dict[str, Any], path: str) -> dict[str, Any]:
    """仍要采用: a check list that was left out."""
    return {**row, "paths": list(dict.fromkeys((row.get("paths") or []) + [path])), "source": row.get("source") or "手动选择",
            "taken": list(dict.fromkeys((row.get("taken") or []) + [path])),
            "left_out": [p for p in row.get("left_out") or [] if p != path]}


def add(row: dict[str, Any], path: str) -> tuple[dict[str, Any], str]:
    """(row with the file added by hand, what to tell the person). The same content twice is not added."""
    paths = row.get("paths") or []
    if path in paths:
        return row, "这个文件已经在列表里"
    t = tidy(paths + [path], checklists=False)
    if path not in t["keep"]:
        same = next(k for k, v in t["copies"].items() if path in v)
        return row, f"和 {Path(same).name} 内容相同，没有重复添加"
    groups = {**(row.get("groups") or {}), **{k: v for k, v in t["groups"].items() if path in v}}
    out = {**row, "paths": paths + [path], "source": "手动选择",
           "removed": [p for p in row.get("removed") or [] if p != path]}
    if groups:
        out["groups"] = groups
    out["both"] = [k for k in row.get("both") or [] if path not in groups.get(k, [])]
    for k in [k for k, v in (row.get("none") or {}).items() if path in v]:            # wanted after all
        out = _wanted(out, k)
    return out, ""
