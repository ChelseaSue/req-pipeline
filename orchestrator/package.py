"""Build the installable package: python -m orchestrator package [--out DIR]

req-pipeline-v<version>-<date>-<commit>.zip (+ .sha256) with:
    req-pipeline/            the committed program files (git archive HEAD: no .venv, caches or uncommitted changes)
    req-pipeline/VERSION     version, commit, date
    req-pipeline/docs/workflow/   the workflow description and flow chart (from ../workflow/v1.0, when present)
The package must not carry personal data: the build stops when the local user name, git e-mail or the proxy
configured in the working directory shows up in any text file.
"""
from __future__ import annotations

import hashlib
import io
import os
import re

import subprocess
import time
import zipfile
from pathlib import Path

from orchestrator import __version__
from orchestrator.config import CODE_ROOT

PREFIX = "req-pipeline/"
WORKFLOW_DOCS = ("需求自动化工作流说明_v1.0.md", "需求自动化工作流_v1.0.drawio")
TEXT_EXT = {".py", ".md", ".yaml", ".yml", ".json", ".txt", ".ps1", ".cmd", ".toml", ".drawio", ".rb", ".c", ".h"}


class PackageError(RuntimeError):
    pass


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if p.returncode != 0:
        raise PackageError(f"git {' '.join(args)} 失败：{p.stderr.decode('utf-8', 'replace').strip()}")
    return p.stdout.decode("utf-8", "replace").strip()


def personal_markers(repo: Path, extra: list[str] | None = None) -> list[str]:
    """Strings that must not appear in the package: user name, git e-mail, proxies of the working directory."""
    marks = set(extra or [])
    for name in (os.environ.get("USERNAME"), os.environ.get("USER"), Path.home().name):
        if name and len(name) >= 3 and name.lower() not in {"user", "admin", "administrator", "runner"}:
            marks.add(name)
    email = subprocess.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True).stdout.strip()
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


def build(out_dir: Path, repo: Path = CODE_ROOT, docs_src: Path | None = None,
          markers: list[str] | None = None) -> tuple[Path, list[str]]:
    """Write the package; returns (zip path, notes for the user). Raises PackageError."""
    repo = Path(repo)
    docs_src = Path(docs_src) if docs_src else repo.parent / "workflow" / "v1.0"
    commit = _git(repo, "rev-parse", "--short", "HEAD")
    date = time.strftime("%Y%m%d")
    notes = []
    dirty = [line[3:] for line in _git(repo, "-c", "core.quotepath=false", "status", "--porcelain").splitlines() if line]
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
    entries[PREFIX + "VERSION"] = (f"req-pipeline {__version__}\ncommit {commit}\nbuilt {time.strftime('%Y-%m-%d %H:%M')}\n"
                                   ).encode("utf-8")
    added = []
    for name in WORKFLOW_DOCS:
        f = docs_src / name
        if f.is_file():
            entries[f"{PREFIX}docs/workflow/{name}"] = f.read_bytes()
            added.append(name)
    notes.append("已附带工作流文档：" + "、".join(added) if added else f"⚠ 没找到工作流文档（{docs_src}），包里不含流程图")
    leaks = [hit for name, data in entries.items() for hit in _scan(name, data, markers)]
    if leaks:
        raise PackageError("包里含有个人信息，已停止打包：\n" + "\n".join(leaks[:20]))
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


