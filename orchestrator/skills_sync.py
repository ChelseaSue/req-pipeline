"""The agents' skill folders and the program's own skills/ folder.

One source (user decision 2026-12-26): the skills repository (D:/projects/skills, `skills/<name>`). The program's
skills/<name> (what the workbench runs) and ~/.claude/skills/<name>, ~/.codex/skills/<name> (what the agents load)
are links to it -- directory junctions on Windows (no admin rights; Claude Code and Codex both follow them) -- so a
change made in any of them is the same file everywhere. A release installed from the package has no skills
repository: its skills/ folder holds real copies, and the agents get copies of those, as before.

python -m orchestrator skills check                       # where each skill comes from
python -m orchestrator skills link --repo D:/projects/skills   # make the links (copies are backed up first)
python -m orchestrator skills sync                        # links when the program's skills are links, else copies
"""
from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import time
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home

SOURCE = CODE_ROOT / "skills"
# the skills the workbench runs and the release package carries
BUNDLED = ("sad-generator", "srs-generator", "swdd-generator", "swit", "swuv")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def targets() -> dict[str, Path]:
    return {"claude": Path.home() / ".claude" / "skills", "codex": Path.home() / ".codex" / "skills"}


# ------------------------------------------------------------------ links
def is_link(p: Path) -> bool:
    """A symbolic link or a directory junction (Windows)."""
    p = Path(p)
    return os.path.islink(p) or bool(getattr(os.path, "isjunction", lambda _: False)(p))


def make_link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        p = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True,
                           encoding="mbcs", errors="replace")
        if p.returncode != 0:
            raise RuntimeError(f"创建联接失败：{link} → {target}：{(p.stderr or p.stdout).strip()}")
    else:
        os.symlink(target, link, target_is_directory=True)


def remove_link(link: Path) -> None:
    """The link only, never what it points at (rmtree on a junction could follow it)."""
    if os.name == "nt" and not os.path.islink(link):
        os.rmdir(link)                              # a junction
    else:
        os.unlink(link)


def same_place(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def repo_skill(repo: Path, name: str) -> Path | None:
    """<repo>/skills/<name> when it is a skill (a folder with SKILL.md). The repository keeps some skills as git
    symbolic links, which a Windows checkout writes as a small text file holding the target path: followed."""
    p = Path(repo) / "skills" / name
    if p.is_file() and p.stat().st_size < 512:
        try:
            p = (p.parent / p.read_text(encoding="utf-8").strip()).resolve()
        except (OSError, UnicodeDecodeError):
            return None
    return p if (p / "SKILL.md").is_file() else None


def skills_repo() -> Path | None:
    """The skills repository the program's skills/ folder links to; None for a release (real copies)."""
    for name in BUNDLED:
        p = SOURCE / name
        if is_link(p):
            real = Path(os.path.realpath(p))
            return real.parent.parent                # <repo>/skills/<name>
    return None


# ------------------------------------------------------------------ comparing copies
def _files(root: Path) -> dict[str, Path]:
    return {f.relative_to(root).as_posix(): f for f in root.rglob("*")
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc"}


def _differs(a: Path, b: Path) -> bool:
    """True if the trees differ (caches ignored; CRLF and LF count as the same)."""
    if not b.exists():
        return True
    fa, fb = _files(a), _files(b)
    if set(fa) != set(fb):
        return True
    return any(fa[k].read_bytes().replace(b"\r\n", b"\n") != fb[k].read_bytes().replace(b"\r\n", b"\n") for k in fa)


def changed_files(src: Path, dst: Path) -> list[str]:
    """Files of the copy `dst` that the source does not have or has otherwise (CRLF and LF the same)."""
    fs, fd = _files(src), _files(dst)
    return sorted(k for k, f in fd.items()
                  if k not in fs or fs[k].read_bytes().replace(b"\r\n", b"\n") != f.read_bytes().replace(b"\r\n", b"\n"))


def edited_here(src: Path, dst: Path) -> list[str]:
    """Files of the installed copy `dst` that differ from the source and are newer than it (or exist only there):
    someone changed the installed copy itself. Those changes belong in the source, merged file by file --
    copying the whole installed folder back over the source loses what the source got meanwhile (lesson 116)."""
    out = []
    if not dst.is_dir():
        return out
    for f in sorted(dst.rglob("*")):
        if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
            continue
        rel = f.relative_to(dst)
        s = src / rel
        if not s.exists() or (f.stat().st_mtime > s.stat().st_mtime and not filecmp.cmp(s, f, shallow=False)):
            out.append(rel.as_posix())
    return out


# ------------------------------------------------------------------ check
def check(repo: Path | None = None) -> list[tuple[str, str, str]]:
    """[(place, skill, state)]: place "program" (the workbench's skills/) or an agent; state "linked" (a link to the
    source), "same" / "differs" (a copy), "missing", "elsewhere" (a link to something else)."""
    repo = repo or skills_repo()
    rows = []
    places = ([("program", SOURCE)] if repo else []) + list(targets().items())
    for place, root in places:
        names = list(BUNDLED)
        if repo and place != "program" and root.is_dir():
            names += sorted(p.name for p in root.iterdir() if p.name not in names and repo_skill(repo, p.name))
        for name in names:
            src = repo_skill(repo, name) if repo else SOURCE / name
            dst = root / name
            if src is None:
                continue
            if is_link(dst):
                state = "linked" if same_place(dst, src) else "elsewhere"
            elif not dst.exists():
                state = "missing"
            else:
                state = "differs" if _differs(src, dst) else "same"
            rows.append((place, name, state))
    return rows


# ------------------------------------------------------------------ link / sync
def _backup_dir(home: Home, stamp: str, place: str, name: str) -> Path:
    return home.runs / "_skill_backups" / stamp / place / name


def link(home: Home, repo: Path, agents: set[str] | None = None) -> list[str]:
    """Point the program's skills/ and the agents' skill folders at the skills repository. A copy is backed up to
    <home>/runs/_skill_backups/<time>/ and replaced; when it differed from the repository, the files that were
    newer in the copy are named (merge them into the repository by hand if they are wanted)."""
    repo = Path(repo)
    if not (repo / "skills").is_dir():
        raise RuntimeError(f"{repo} 不是 skills 仓库（没有 skills 目录）")
    missing = [n for n in BUNDLED if repo_skill(repo, n) is None]
    if missing:
        raise RuntimeError(f"skills 仓库里没有工作台要用的 skill：{'、'.join(missing)}")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    lines = []
    for place, name, state in check(repo):
        if place != "program" and agents is not None and place not in agents:
            continue
        root = SOURCE if place == "program" else targets()[place]
        dst, src = root / name, repo_skill(repo, name)
        label = f"{place:<7} {name:<26}"
        if state == "linked":
            lines.append(f"{label} 已一致（联接到 {src}）")
            continue
        note = ""
        if state == "elsewhere":
            note = f"（原来联接到 {os.path.realpath(dst)}）"
            remove_link(dst)
        elif state in ("same", "differs"):
            backup = _backup_dir(home, stamp, place, name)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(dst, backup, ignore=IGNORE)
            shutil.rmtree(dst)
            note = f"（原副本备份到 {backup}）"
            if state == "differs":                  # replaced whole: every file it had otherwise, not only newer ones
                other = changed_files(src, backup)
                note += ("；原副本和仓库不一致" + (f"，不同的文件：{'、'.join(other[:5])}{' 等' if len(other) > 5 else ''}"
                                                   "，需要的话从备份按文件合并进仓库" if other else ""))
        make_link(dst, src)
        lines.append(f"{label} 已联接到 {src}{note}")
    return lines


def copy(home: Home, agents: set[str] | None = None) -> list[str]:
    """A release (no skills repository): install / update the agents' copies from the program's skills/."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    lines = []
    for agent, skill, state in check():
        if agents is not None and agent not in agents:
            continue
        if state == "same":
            lines.append(f"{agent:<6} {skill:<16} 已一致")
            continue
        dst = targets()[agent] / skill
        if is_link(dst):
            remove_link(dst)
            lines.append(f"{agent:<6} {skill:<16} 原来是联接，改为副本")
        elif dst.exists():
            backup = _backup_dir(home, stamp, agent, skill)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(dst, backup, ignore=IGNORE)
            shutil.rmtree(dst)
            lines.append(f"{agent:<6} {skill:<16} 已更新（旧版备份到 {backup}）")
            edited = edited_here(SOURCE / skill, backup)
            if edited:
                lines.append(f"{'':<6} {'':<16} 注意：已安装的副本里有比源新的改动（{'、'.join(edited[:5])}"
                             f"{' 等' if len(edited) > 5 else ''}），可能是直接改了已安装的 skill；"
                             "要保留就从备份里按文件合并回源，不要整份覆盖")
        else:
            lines.append(f"{agent:<6} {skill:<16} 已安装")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SOURCE / skill, dst, ignore=IGNORE)
    return lines


def sync(home: Home, agents: set[str] | None = None) -> list[str]:
    """Links when the program's skills/ links to a skills repository (a development checkout), else copies."""
    repo = skills_repo()
    return link(home, repo, agents) if repo else copy(home, agents)
