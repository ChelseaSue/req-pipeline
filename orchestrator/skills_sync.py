"""Keep the agents' skill folders in sync with req-pipeline/skills (the single source).

python -m orchestrator skills check   # report which installed copies differ
python -m orchestrator skills sync    # back up differing copies to <home>/runs/_skill_backups/<time>/, then overwrite
"""
from __future__ import annotations

import filecmp
import shutil
import time
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home

SOURCE = CODE_ROOT / "skills"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def targets() -> dict[str, Path]:
    return {"claude": Path.home() / ".claude" / "skills", "codex": Path.home() / ".codex" / "skills"}


def _differs(a: Path, b: Path) -> bool:
    """True if directory trees a and b differ (ignoring caches)."""
    if not b.exists():
        return True
    cmp = filecmp.dircmp(a, b, ignore=["__pycache__"])

    def walk(c: filecmp.dircmp) -> bool:
        if c.left_only or c.right_only or c.funny_files:
            return True
        _, mismatch, errors = filecmp.cmpfiles(c.left, c.right, c.common_files, shallow=False)
        if mismatch or errors:
            return True
        return any(walk(sub) for sub in c.subdirs.values())
    return walk(cmp)


def edited_here(src: Path, dst: Path) -> list[str]:
    """Files of the installed copy `dst` that differ from the source and are newer than it (or exist only there):
    someone changed the installed copy itself. Those changes belong in req-pipeline/skills, merged file by file —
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


def check() -> list[tuple[str, str, str]]:
    """[(agent, skill, state)] with state in {"same", "differs", "missing"}."""
    rows = []
    for skill in sorted(p.name for p in SOURCE.iterdir() if p.is_dir()):
        for agent, root in targets().items():
            dst = root / skill
            state = "missing" if not dst.exists() else ("differs" if _differs(SOURCE / skill, dst) else "same")
            rows.append((agent, skill, state))
    return rows


def sync(home: Home, agents: set[str] | None = None) -> list[str]:
    """Install / update the skills for these agents (default: all of targets())."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    lines = []
    for agent, skill, state in check():
        if agents is not None and agent not in agents:
            continue
        if state == "same":
            lines.append(f"{agent:<6} {skill:<16} 已一致")
            continue
        dst = targets()[agent] / skill
        if dst.exists():
            backup = home.runs / "_skill_backups" / stamp / agent / skill
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(dst, backup, ignore=IGNORE)
            shutil.rmtree(dst)
            lines.append(f"{agent:<6} {skill:<16} 已更新（旧版备份到 {backup}）")
            edited = edited_here(SOURCE / skill, backup)
            if edited:
                lines.append(f"{'':<6} {'':<16} 注意：已安装的副本里有比源新的改动（{'、'.join(edited[:5])}"
                             f"{' 等' if len(edited) > 5 else ''}），可能是直接改了已安装的 skill；"
                             "要保留就从备份里按文件合并回 req-pipeline/skills，不要整份覆盖")
        else:
            lines.append(f"{agent:<6} {skill:<16} 已安装")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SOURCE / skill, dst, ignore=IGNORE)
    return lines
