"""Build the installable package: python -m orchestrator package [--out DIR] | --dir RELEASE_REPO

req-pipeline-v<version>-<date>-<commit>.zip (+ .sha256) with:
    req-pipeline/            the committed program files (git archive HEAD: no .venv, caches or uncommitted changes)
    req-pipeline/VERSION     version, commit, date
    req-pipeline/docs/workflow/   the workflow description, flow chart and implementation steps (committed with the program)
The package must not carry personal data: the build stops when the local user name, git e-mail or the proxy
configured in the working directory shows up in any text file.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re

import subprocess
import time
import zipfile
from pathlib import Path

from orchestrator import __version__
from orchestrator.config import CODE_ROOT

PREFIX = "req-pipeline/"
WORKFLOW_DOCS = ("需求自动化工作流说明_v1.0.md", "需求自动化工作流_v1.0.drawio", "落地实施步骤_v1.0.md")   # in docs/workflow/
TEXT_EXT = {".py", ".md", ".yaml", ".yml", ".json", ".txt", ".ps1", ".cmd", ".toml", ".drawio", ".rb", ".c", ".h"}


class PackageError(RuntimeError):
    pass


def _git(repo: Path, *args: str, strip: bool = True) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if p.returncode != 0:
        raise PackageError(f"git {' '.join(args)} 失败：{p.stderr.decode('utf-8', 'replace').strip()}")
    text = p.stdout.decode("utf-8", "replace")
    return text.strip() if strip else text


def personal_markers(repo: Path, extra: list[str] | None = None) -> list[str]:
    """Strings that must not appear in the package: user name, git e-mail, proxies of the working directory."""
    marks = set(extra or [])
    for name in (os.environ.get("USERNAME"), os.environ.get("USER"), Path.home().name):
        if name and len(name) >= 3 and name.lower() not in {"user", "admin", "administrator", "runner"}:
            marks.add(name)
    email = subprocess.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace").stdout.strip()
    if email:
        marks.add(email)
    try:
        from orchestrator.config import EXAMPLE_CONFIG, home
        # Proxy addresses of the working directory's config, commented-out lines included (a commented proxy
        # once slipped through); placeholders that the shipped example itself uses are not personal.
        url = r"https?://[\w.\-]+:\d{2,5}"
        shipped = set(re.findall(url, EXAMPLE_CONFIG.read_text(encoding="utf-8")))
        marks |= set(re.findall(url, home().config.read_text(encoding="utf-8"))) - shipped
    except (OSError, SystemExit, Exception):         # noqa: BLE001 - no working directory on a build machine
        pass
    return sorted(marks)


def _scan(name: str, data: bytes, markers: list[str]) -> list[str]:
    if Path(name).suffix.lower() not in TEXT_EXT:
        return []
    text = data.decode("utf-8", "replace").lower()
    return [f"{name}：含有 {m}" for m in markers if m.lower() in text]


def _entries(repo: Path, markers: list[str] | None) -> tuple[dict[str, bytes], list[str], str]:
    """What goes into a release (paths under PREFIX -> bytes), notes for the user, and the commit."""
    repo = Path(repo)
    commit = _git(repo, "rev-parse", "--short", "HEAD")
    notes = []
    # Not stripped: each porcelain line starts with a 2-column status (" M x"); stripping the whole output would
    # eat the first line's leading space and cut a letter off its name ("SKILL.md" -> "KILL.md").
    status = _git(repo, "-c", "core.quotepath=false", "status", "--porcelain", strip=False)
    dirty = [line[3:] for line in status.splitlines() if line.strip()]
    if dirty:
        notes.append("⚠ 以下改动没有提交，不会进包：" + "、".join(dirty[:10]) + ("…" if len(dirty) > 10 else ""))
    archive = subprocess.run(["git", "-C", str(repo), "archive", "--format=zip", f"--prefix={PREFIX}", "HEAD"],
                             capture_output=True)
    if archive.returncode != 0:
        raise PackageError(f"git archive 失败：{archive.stderr.decode('utf-8', 'replace')}")
    markers = personal_markers(repo) if markers is None else markers
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(archive.stdout)) as src:
        for info in src.infolist():
            if not info.is_dir():
                entries[info.filename] = src.read(info)
    skills, skill_notes, skills_commit = _skill_entries(repo)
    entries.update(skills)
    notes += skill_notes
    entries[PREFIX + "VERSION"] = (f"req-pipeline {__version__}\ncommit {commit}\n"
                                   + (f"skills {skills_commit}\n" if skills_commit else "")
                                   + f"built {time.strftime('%Y-%m-%d %H:%M')}\n").encode("utf-8")
    missing = [n for n in WORKFLOW_DOCS if f"{PREFIX}docs/workflow/{n}" not in entries]
    if missing:
        notes.append("⚠ 提交里没有这些工作流文档（应在 docs/workflow/）：" + "、".join(missing))
    leaks = [hit for name, data in entries.items() for hit in _scan(name, data, markers)]
    if leaks:
        raise PackageError("包里含有个人信息，已停止打包：\n" + "\n".join(leaks[:20]))
    return entries, notes, commit


def _skill_entries(repo: Path) -> tuple[dict[str, bytes], list[str], str]:
    """The skills the package carries (skills_sync.BUNDLED). In a development checkout the program's skills/<name> are
    links to the skills repository (the one source, 2026-12-26) and git does not track them: their committed
    content is taken from that repository's HEAD. A skill tracked in this repository itself comes with git archive."""
    from orchestrator import skills_sync
    out: dict[str, bytes] = {}
    notes: list[str] = []
    commits = set()
    for name in skills_sync.BUNDLED:
        link = Path(repo) / "skills" / name
        if not skills_sync.is_link(link):
            continue
        real = Path(os.path.realpath(link))
        top = Path(_git(real, "rev-parse", "--show-toplevel"))
        rel = real.relative_to(top).as_posix()
        commits.add(_git(top, "rev-parse", "--short", "HEAD"))
        dirty = [line[3:] for line in _git(top, "-c", "core.quotepath=false", "status", "--porcelain", "--", rel,
                                            strip=False).splitlines() if line.strip()]
        if dirty:
            notes.append(f"⚠ skills 仓库里 {name} 有没提交的改动，不会进包：" + "、".join(dirty[:5])
                         + ("…" if len(dirty) > 5 else ""))
        archive = subprocess.run(["git", "-C", str(top), "archive", "--format=zip", "HEAD", "--", rel],
                                 capture_output=True)
        if archive.returncode != 0:
            raise PackageError(f"从 skills 仓库取 {name} 失败：{archive.stderr.decode('utf-8', 'replace')}")
        with zipfile.ZipFile(io.BytesIO(archive.stdout)) as src:
            for info in src.infolist():
                if not info.is_dir():
                    out[f"{PREFIX}skills/{name}/{info.filename[len(rel) + 1:]}"] = src.read(info)
        if not any(k.startswith(f"{PREFIX}skills/{name}/") for k in out):
            raise PackageError(f"skills 仓库里 {rel} 没有提交过的文件")
    return out, notes, "、".join(sorted(commits))


def build(out_dir: Path, repo: Path = CODE_ROOT,
          markers: list[str] | None = None) -> tuple[Path, list[str]]:
    """Write the package; returns (zip path, notes for the user). Raises PackageError."""
    entries, notes, commit = _entries(repo, markers)
    date = time.strftime("%Y%m%d")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"req-pipeline-v{__version__}-{date}-{commit}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(entries):
            z.writestr(name, entries[name])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    notes.append(f"{len(entries)} 个文件，{path.stat().st_size // 1024} KB，sha256 {digest[:16]}…")
    return path, notes


SYNC_RECORD = "req-pipeline-sync.json"          # inside the destination's .git: what the last sync wrote


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _eol_styles(dest: Path) -> dict[str, str]:
    """Line endings the destination repository keeps each tracked text file in ("lf" / "crlf"): its .gitattributes
    eol first, else what the index holds. Writing in that style keeps a release diff to the real changes."""
    styles = {}
    for line in _git(dest, "-c", "core.quotepath=false", "ls-files", "--eol", strip=False).splitlines():
        info, _, path = line.partition("\t")
        if "eol=crlf" in info:
            styles[path] = "crlf"
        elif "eol=lf" in info:
            styles[path] = "lf"
        elif info.startswith("i/lf"):
            styles[path] = "lf"
        elif info.startswith("i/crlf"):
            styles[path] = "crlf"
    return styles


def _with_eol(data: bytes, style: str | None) -> bytes:
    if not style or b"\0" in data:
        return data
    lf = data.replace(b"\r\n", b"\n")
    return lf if style == "lf" else lf.replace(b"\n", b"\r\n")


def sync_dir(dest: Path, repo: Path = CODE_ROOT,
             markers: list[str] | None = None) -> list[str]:
    """Write the release into a directory (a git repository the user commits and pushes) instead of a zip.

    Files the user changed there and has not committed are never overwritten: the sync stops and lists them.
    Files the previous release had and this one does not are deleted, but only inside the release's own
    directories and root files, so anything else in the repository (.gitignore, .gitattributes, ...) is kept.
    Nothing is committed. Returns notes for the user. Raises PackageError."""
    entries, notes, commit = _entries(repo, markers)
    files = {name[len(PREFIX):]: data for name, data in entries.items()}
    dest = Path(dest)
    if not dest.is_dir():
        raise PackageError(f"目录不存在：{dest}")
    git_dir = dest / ".git"
    record_path = git_dir / SYNC_RECORD if git_dir.is_dir() else None
    record: dict[str, str | None] = {}
    changed: list[str] = []
    if record_path and record_path.is_file():
        record = json.loads(record_path.read_text(encoding="utf-8"))

    if git_dir.is_dir():
        status = _git(dest, "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all", strip=False)
        changed = [line[3:].strip('"') for line in status.splitlines() if line.strip()]
        # changed since the last commit there, and not by the previous sync: the user's own edits
        mine = [p for p in changed if (dest / p).is_file() and record.get(p) != _sha((dest / p).read_bytes())
                or not (dest / p).exists() and p not in record]
        if mine:
            raise PackageError(f"{dest} 里有你改了还没提交的文件，同步会覆盖它们，已停止：\n" + "\n".join(mine[:20])
                               + "\n请先提交或还原这些文件，再同步")
        tracked = [p for p in _git(dest, "-c", "core.quotepath=false", "ls-files", strip=False).splitlines() if p]
        styles = _eol_styles(dest)
        files = {p: _with_eol(d, styles.get(p)) for p, d in files.items()}
    else:
        tracked = []

    tops = {Path(p).parts[0] for p in files if len(Path(p).parts) > 1}
    stale = [p for p in set(tracked) | set(record)
             if p not in files and (dest / p).is_file()
             and ((len(Path(p).parts) > 1 and Path(p).parts[0] in tops) or record.get(p))]
    written = 0
    for rel, data in files.items():
        f = dest / rel
        if f.is_file() and f.read_bytes() == data:
            continue
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        written += 1
    for rel in stale:
        (dest / rel).unlink(missing_ok=True)
    if record_path:
        # None: deleted by a sync and not committed yet. Once committed the path is forgotten, so it is not counted
        # again and a file the user puts there later is the user's own.
        gone = {*stale, *(p for p in record if p in changed and not (dest / p).exists())}
        done = {**{p: None for p in gone}, **{p: _sha(d) for p, d in files.items()}}
        record_path.write_text(json.dumps(done, ensure_ascii=False, indent=0), encoding="utf-8")
    notes.append(f"已同步到 {dest}（提交 {commit}）：{len(files)} 个文件，更新 {written} 个，删除 {len(stale)} 个；"
                 "没有提交，请在那里检查后自己提交")
    return notes


