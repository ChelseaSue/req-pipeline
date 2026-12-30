"""软件需求已有新版本 (user request 2026-12-30): an architecture document waiting for acceptance was written from the SRS
as it was when its task started; the task's worktree keeps that version, so 「继续修改」 never saw a newer one.

state(): the version the document follows against the one on the development branch now. changes(): what differs, one
requirement at a time, so the agent changes only what that touches. DesignFlow.update_srs puts the new version into
the worktree and starts a round of changes with that list."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

from orchestrator import gitops, placing, projects

ID_FIELD = re.compile(r"需求\s*(ID|编号|标识)|req(uirement)?\.?\s*(ID|No)", re.I)
# fields that say where a requirement comes from, how it is managed or tested, not what the software does: no reason to
# change a design
MANAGED = re.compile(r"^(覆盖|来源|测试|需求成熟度|成熟度|发布计划|需求版本|变更\s*ID|covered|test by|req maturity|release)", re.I)
HEADER = re.compile(r"^(字段|属性|field|attribute)$", re.I)          # the | 字段 | 值 | row of a requirement table
ENGLISH = re.compile(r"(?<=[\u4e00-\u9fff])\s*[A-Z][a-z]{2,}[\x20-\x7e]*$")       # 引言Introduction: the same chapter as 引言
VERSION = re.compile(r"^\|\s*(V?\d+(?:\.\d+)+)\s*\|", re.I | re.M)
CELL = re.compile(r"(?<!\\)\|")
CHANGES, OLD, NEW = "软件需求变化清单.md", "软件需求_原版.md", "软件需求_新版.md"      # files of the round
CHAPTER_CHARS = 1500                                 # a chapter written anew: read it, its differences say nothing


def plain(data: bytes | str) -> str:
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    return text.lstrip("\ufeff").replace("\r\n", "\n")


def version_of(text: str) -> str:
    """The last version of the revision history ("" when there is none)."""
    m = re.search(r"^#{1,6}[^\n]*(?:修订|变更|版本)(?:历史|记录)[^\n]*\n(.*?)(?=^#{1,6}\s|\Z)", text, re.M | re.S)
    found = VERSION.findall(m.group(1)) if m else []
    return found[-1] if found else ""


# ------------------------------------------------------------------ which versions
def _srs(task: dict[str, Any]) -> str:
    return next(iter(((task.get("inputs") or {}).get("srs") or {}).get("paths") or []), "")


def _show(repo: Path | str, ref: str, rel: str) -> str | None:
    if not gitops.exists_in(repo, ref, rel):
        return None
    return plain(gitops.git(repo, "show", f"{ref}:{rel}").stdout)


def keep(task: dict[str, Any], run_dir: Path) -> None:
    """The architecture document follows the SRS as it is now: remember that text and its version."""
    src = Path(_srs(task) or ".")
    if task["kind"] != "sad" or src.suffix.lower() != ".md" or not src.is_file():
        return
    text = plain(src.read_bytes())
    copy = run_dir / "srs_used.md"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(text.encode("utf-8"))
    task["srs_used"] = {"file": copy.as_posix(), "version": version_of(text)}


def _used(task: dict[str, Any], rel: str | None) -> str | None:
    kept = Path((task.get("srs_used") or {}).get("file") or "-")
    if kept.is_file():
        return plain(kept.read_bytes())
    w = task.get("work") or {}                        # a task from before 2026-12-30: the commit it started from
    return _show(w["worktree"], w["base"], rel) if rel and w.get("base") and placing.worktree(task) else None


def state(task: dict[str, Any], project: dict[str, Any] | None) -> dict[str, Any] | None:
    """None: nothing to say. Else {old, new: versions, old_text, new_text, changes, rel, uncommitted}; `changes` is None
    when the branch still has the same version and only the project folder has a newer, uncommitted one."""
    src = _srs(task)
    if task["kind"] != "sad" or task["status"] != "review" or Path(src).suffix.lower() != ".md":
        return None
    wt = placing.worktree(task)
    rel = projects.relative_in(wt, src) if wt else None
    old, uncommitted = _used(task, rel), False
    if old is None:
        return None
    if rel:
        branch = (task.get("work") or {}).get("branch") or (project or {}).get("target_branch") or ""
        new = _show(wt, f"refs/heads/{branch}", rel) if branch else None
        registered = ((project or {}).get("docs") or {}).get("srs") or ""
        if new is None and branch and registered.lower().endswith(".md"):    # renamed: the one 项目信息 has now
            rel, new = registered, _show(wt, f"refs/heads/{branch}", registered)
        at = placing.folder(task, project)
        if new is not None and at and (at / rel).is_file():
            uncommitted = plain((at / rel).read_bytes()) != new
    else:                                             # not under version control: the file itself
        new = plain(Path(src).read_bytes()) if Path(src).is_file() else None
    if new is None:
        return None
    diff = changes(old, new) if new != old else None
    if diff is not None and not any(diff.values()):
        diff = None                                   # spaces and the like
    if diff is None and not uncommitted:
        return None
    return {"old": version_of(old), "new": version_of(new), "old_text": old, "new_text": new, "changes": diff, "rel": rel,
            "uncommitted": uncommitted}


def bring_in(task: dict[str, Any], st: dict[str, Any]) -> None:
    """The new SRS with its 追溯清单 and pictures from the branch into the task's worktree, where every step reads it. The
    rest of the worktree stays as it was when the task started."""
    wt, rel = placing.worktree(task), st["rel"]
    if wt is None or not rel:
        return
    ref = f"refs/heads/{(task.get('work') or {}).get('branch') or ''}"
    links = [x for x in re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", st["new_text"]) if "://" not in x]
    beside = [y for x in links for y in (x, str(Path(x).with_suffix(".vsdx")))]
    files = [rel, projects.trace_list_of(rel), *(projects.relative_in(wt, wt / Path(rel).parent / x) for x in beside)]
    there = set(gitops.tracked_files(wt, ref))
    gitops.git(wt, "checkout", ref, "--", *dict.fromkeys(f for f in files if f and Path(f).as_posix() in there))
    task["inputs"]["srs"]["paths"] = [(wt / rel).as_posix()]


# ------------------------------------------------------------------ what differs
def _read(text: str) -> tuple[dict[str, dict[str, str]], dict[str, list[str]]]:
    """({requirement ID: {field: value}}, {chapter: its lines without the requirement tables}). A chapter is known by its
    title and the one above it (功能关联 is there once per feature), not by its number: that moves."""
    reqs: dict[str, dict[str, str]] = {}
    chapters: dict[str, list[str]] = {}
    name, seen, above, fence, block = "（文档开头）", {}, {}, False, []

    def close() -> None:
        rows = [[c.strip() for c in CELL.split(x.strip().strip("|"))] for x in block]
        rows = [r for r in rows if len(r) > 1 and not all(re.fullmatch(r":?-+:?", c) for c in r)]
        rid = next((r[1] for r in rows[:2] if ID_FIELD.search(r[0]) and len(r) == 2), "")
        if rid and len(rows) >= 3:
            reqs[rid] = {r[0]: re.sub(r"\s+", " ", " | ".join(r[1:])) for r in rows
                         if not ID_FIELD.search(r[0]) and not HEADER.match(r[0])}
        else:
            chapters.setdefault(name, []).extend(block)
        block.clear()
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        if not fence and line.lstrip().startswith("|"):
            block.append(line)
            continue
        if block:
            close()
        m = None if fence else re.match(r"(#{1,6})\s+(.*\S)", line)
        if m:
            level = len(m.group(1))
            title = re.sub(r"(?<=[\u4e00-\u9fff])\s+|\s+(?=[\u4e00-\u9fff])", "",
                           ENGLISH.sub("", re.sub(r"^\d+(\.\d+)*\.?\s*", "", m.group(2))))
            above = {k: v for k, v in above.items() if k < level}
            up = above[max(above)] if above and max(above) > 1 else ""
            above[level] = title
            title = f"{up} › {title}" if up else title
            seen[title] = seen.get(title, 0) + 1
            name = title + (f"（第 {seen[title]} 处）" if seen[title] > 1 else "")
            chapters.setdefault(name, [])
        elif line.strip():
            chapters.setdefault(name, []).append(line.rstrip())
    if block:
        close()
    return reqs, chapters


def _title(r: dict[str, str]) -> str:
    return next((v for k, v in r.items() if re.search(r"标题|需求名称|^title", k, re.I)), "")


def changes(old: str, new: str) -> dict[str, list[dict[str, Any]]]:
    """{added, removed: [{id, title, fields}], changed: [{id, title, fields: {name: (old, new)}}] -- with something the
    design may depend on --, managed: the same for those where only management fields differ, chapters: [{title, diff}]}"""
    (a, ca), (b, cb) = _read(old), _read(new)
    out: dict[str, list[dict[str, Any]]] = {
        "added": [{"id": i, "title": _title(r), "fields": r} for i, r in b.items() if i not in a],
        "removed": [{"id": i, "title": _title(r), "fields": r} for i, r in a.items() if i not in b],
        "changed": [], "managed": [], "chapters": []}
    for i, r in b.items():
        diff = {k: (a[i].get(k, ""), r.get(k, "")) for k in {**r, **a[i]} if a[i].get(k, "") != r.get(k, "")} if i in a else {}
        if diff:
            out["managed" if all(MANAGED.search(k) for k in diff) else "changed"].append({"id": i, "title": _title(r), "fields": diff})
    for t in [*cb, *(t for t in ca if t not in cb)]:
        x, y = ([re.sub(r"\s+", " ", v).strip() for v in c.get(t, [])] for c in (ca, cb))
        if x != y:
            out["chapters"].append({"title": t, "diff": [d for d in difflib.unified_diff(x, y, lineterm="", n=0)
                                                         if not d.startswith(("---", "+++", "@@"))]})
    return out


def summary(c: dict[str, list[dict[str, Any]]]) -> str:
    """「新增 19 条、去掉 2 条、修改 81 条需求，另有 6 个章节有变化」"""
    said = "、".join(f"{word} {len(c[k])} 条" for k, word in (("added", "新增"), ("removed", "去掉"), ("changed", "修改")) if c[k])
    rest = [f"{len(c['managed'])} 条只改了来源、测试这类管理字段"] if c["managed"] else []
    rest += [f"{len(c['chapters'])} 个章节有变化"] if c["chapters"] else []
    return "，".join([x for x in (said + "需求" if said else "",) if x] + [("另有 " if said else "") + "、".join(rest)] * bool(rest))


def report(st: dict[str, Any]) -> str:
    """软件需求变化清单.md: every difference with the old and the new wording, for the agent and for the person."""
    c = st["changes"]
    out = [f"# 软件需求变化清单（{st['old'] or '原版本'} → {st['new'] or '新版本'}）", "", summary(c) + "。", ""]
    for key, head in (("added", "新增的需求"), ("removed", "去掉的需求"), ("changed", "修改的需求")):
        if c[key]:
            out += [f"## {head}（{len(c[key])} 条）", ""]
        for r in c[key]:
            out += [f"### {r['id']} {r['title']}".rstrip(), ""]
            for k, v in r["fields"].items():
                if MANAGED.search(k):
                    continue
                if key != "changed":
                    out.append(f"- {k}：{v}")
                elif max(map(len, v)) <= 40:
                    out.append(f"- {k}：{v[0] or '（空）'} → {v[1] or '（空）'}")
                else:
                    out += [f"- {k}", f"  - 原：{v[0] or '（空）'}", f"  - 新：{v[1] or '（空）'}"]
            out.append("")
    if c["managed"]:
        out += [f"## 只改了管理字段的需求（{len(c['managed'])} 条，一般不影响架构）", "",
                *[f"- {r['id']}：{'、'.join(r['fields'])}" for r in c["managed"]], ""]
    if c["chapters"]:
        out += [f"## 其他有变化的章节（{len(c['chapters'])} 个；- 原，+ 新）", ""]
        for s in c["chapters"]:
            long = sum(map(len, s["diff"])) > CHAPTER_CHARS
            out += [f"### {s['title']}", ""] + (["改动较多：直接对照两个版本的这一章。", ""] if long else ["````diff", *s["diff"], "````", ""])
    return "\n".join(out)


# ------------------------------------------------------------------ the round of changes
def names(up: dict[str, Any]) -> str:
    """「V0.3 → V0.15」 as far as the documents say their versions"""
    return f"{up.get('old') or '原版本'} → {up.get('new') or '新版本'}"


def trace_errors(code: int, out: str) -> list[str]:
    """trace_check.py --json as a list the agent can work through ([] when it passed or did not run)."""
    try:
        r = json.loads(out[out.index("{"):out.rindex("}") + 1]) if code == 1 else {}
    except ValueError:
        return []
    return ([f"需求 {x} 没有分配到组件（组件表的实现需求、需求追溯表）" for x in r.get("uncovered") or []]
            + [f"追溯检查：{x}" for x in r.get("errors") or []]
            + [f"组件 {x} 没有实现任何需求，也没有写明存在理由" for x in r.get("components_without_requirement") or []]
            + [f"条目编号 {x} 用在了不同条目上" for x in r.get("duplicated_numbers") or []])
