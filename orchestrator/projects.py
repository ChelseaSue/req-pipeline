"""Target projects: find the git repository under a chosen folder, recognise its documents and build setup,
validate, and register (web page "项目信息").

A registered project is one file <home>/projects/<name>.yaml with the same keys as an entry under
`projects:` in projects.yaml; load_config merges both.

Documents are looked up in the *development branch*, not in the working copy: every requirement is developed in a
worktree checked out from that branch, so a document that exists only in the working copy (uncommitted, or on
another branch) is invisible to the pipeline.
"""
from __future__ import annotations

import json
import os
import re
from functools import partial
from pathlib import Path
from typing import Any

import yaml

from orchestrator import gitops
from orchestrator.config import Home

MODULE_ROOT_CANDIDATES = ("src", "Source", "source", "code", "app", "Sources")
PREFERRED_DOC_DIRS = ("docs/", "doc/", "文档/", "design/")
# keywords in file names, most specific first (the first keyword that matches decides the ranking)
DOC_KINDS: dict[str, dict[str, Any]] = {
    "srs": {"label": "软件需求规范", "keywords": ("srs", "软件需求", "需求规范", "需求", "requirement")},
    "sad": {"label": "软件架构设计", "keywords": ("sad", "软件架构", "架构", "architecture")},
}
# an SRS's trace data, kept beside it (srs-generator, 2026-12-28): the requirement table and the chapters are the
# template's only, so the lists the 追溯矩阵 needs are not in the document. Not a second SRS.
TRACE_LIST = "_追溯清单.md"
SKIP_DIRS = {"node_modules", "venv", "build", "out", "dist", "__pycache__", "worktrees"}
SCAN_DEPTH, SCAN_MAX_DIRS, SCAN_MAX_REPOS = 3, 4000, 20


def trace_list_of(srs: str | Path | None) -> str:
    """The 追溯清单 beside an SRS (<SRS 文件名>_追溯清单.md), "" without an SRS. It goes where the SRS goes: changed,
    backed up and committed with it. It need not exist (an older SRS has the lists in its appendix)."""
    return Path(srs).with_name(Path(srs).stem + TRACE_LIST).as_posix() if srs else ""


def safe_name(text: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-.")
    return name or "project"


def same_path(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(str(Path(a).expanduser().resolve())) == os.path.normcase(str(Path(b).expanduser().resolve()))


def default_name(repo: str | Path, branch: str) -> str:
    """工程名 suggested for a new registration: <仓库文件夹名>-<分支名> (user decision 2026-12-24: a project is one
    branch of a repository, several branches of one repository are several projects)."""
    return safe_name(f"{Path(repo).name}-{branch.replace('/', '-')}" if branch else Path(repo).name)


def on_branch(repo: str | Path, branch: str) -> bool:
    """Whether the repository folder has `branch` checked out (or no branch is given): a commit to that branch then
    goes through that working copy (gitops.commit_files), where a person may have changes of their own."""
    if not branch:
        return True
    try:
        return gitops.out(repo, "branch", "--show-current") == branch
    except gitops.GitError:
        return False


# ------------------------------------------------------------------ finding the repository

def _main_repo(d: Path) -> Path | None:
    """Repository root for a folder inside a git working copy; a linked worktree maps to its main repository."""
    try:
        top = Path(gitops.out(d, "rev-parse", "--show-toplevel"))
        common = Path(gitops.out(d, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    except (gitops.GitError, OSError):
        return None
    return common.parent if common.name == ".git" else top


def find_repos(path: str | Path) -> list[Path]:
    """The repository containing `path`, or else the repositories in its sub-folders (a few levels deep)."""
    root = Path(path)
    enclosing = _main_repo(root)
    if enclosing:
        return [enclosing]
    found: list[Path] = []
    queue, seen = [(root, 0)], 0
    while queue and seen < SCAN_MAX_DIRS and len(found) < SCAN_MAX_REPOS:
        d, depth = queue.pop(0)
        try:
            children = sorted((c for c in d.iterdir() if c.is_dir()), key=lambda c: c.name.lower())
        except OSError:
            continue
        for c in children:
            seen += 1
            if c.name.lower() in SKIP_DIRS or c.name.startswith((".", "_snapshot-", "$")):
                continue
            if (c / ".git").exists():
                r = _main_repo(c)
                if r and not any(same_path(r, f) for f in found):
                    found.append(r)
                continue                                   # do not look inside a repository (submodules etc.)
            if depth + 1 < SCAN_DEPTH:
                queue.append((c, depth + 1))
    return found


def scan(path: str | Path) -> dict[str, Any]:
    """{"fatal": message or "", "note": message or "", "repos": [posix paths]} for a folder the user chose."""
    raw = str(path).strip().strip('"')
    folder = Path(raw).expanduser()
    if not raw:
        return {"fatal": "请先选择工程目录", "note": "", "repos": []}
    if not folder.is_dir():
        return {"fatal": f"目录不存在：{folder}", "note": "", "repos": []}
    repos = find_repos(folder)
    if not repos:
        return {"fatal": f"所选目录不是 git 仓库，其下 {SCAN_DEPTH} 层子目录里也没有找到 git 仓库：{folder}。"
                         "工作流要在 git 仓库里建分支和 worktree，请重新选择，"
                         "或先在工程目录建好 git 仓库（git init 并至少提交一次）后再选择。",
                "note": "", "repos": []}
    note = ""
    if len(repos) > 1:
        note = f"所选目录下找到 {len(repos)} 个 git 仓库，请选择本工程使用哪一个"
    elif not same_path(repos[0], folder):
        inside = _main_repo(folder) is not None
        note = (f"所选目录在 git 仓库 {repos[0]} 里面，已按仓库根目录识别" if inside
                else f"所选目录不是 git 仓库，在其子目录里找到仓库 {repos[0]}")
    return {"fatal": "", "note": note, "repos": [r.as_posix() for r in repos]}


# ------------------------------------------------------------------ recognising the contents

def _rank(path: str, keywords: tuple[str, ...]) -> tuple | None:
    low = path.lower()
    name = low.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if "unit_test/" in low or "swdd" in low or "/node_modules/" in low or low.endswith(TRACE_LIST):
        return None
    hit = next((i for i, k in enumerate(keywords) if k in name), None)
    if hit is None:
        return None
    return (hit, not low.startswith(PREFERRED_DOC_DIRS), low.count("/"), low)


def _matches(paths: list[str], keywords: tuple[str, ...], ext: str) -> list[str]:
    ranked = [(r, p) for p in paths if p.lower().endswith(ext) and (r := _rank(p, keywords)) is not None]
    return [p for _, p in sorted(ranked)]


def _working_files(repo: Path) -> list[str]:
    """Files present in the main working copy (tracked or untracked, not ignored)."""
    text = gitops.git(repo, "-c", "core.quotepath=false", "ls-files", "-z", "--cached", "--others",
                      "--exclude-standard", check=False).stdout
    return [p for p in text.split("\0") if p]


DOC_EXTS = (".md", ".docx")


def doc_info(repo: str | Path, branch: str, current: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Per document kind: candidates (Markdown first, then Word) found in the development branch and in the
    working copy; "value": the configured one in `current`, else "" (documents are optional and only used when the user
    picks them); "suggested": the best Markdown candidate in the branch, else the best Word candidate."""
    repo = Path(repo)
    tracked = gitops.tracked_files(repo, branch) if branch and gitops.branch_exists(repo, branch) else []
    in_branch = set(tracked)
    working = [p for p in _working_files(repo) if p not in in_branch]
    out: dict[str, dict[str, Any]] = {}
    for kind, spec in DOC_KINDS.items():
        kw = spec["keywords"]
        cands = []
        for ext in DOC_EXTS:
            cands += [{"path": p, "in_branch": True} for p in _matches(tracked, kw, ext)]
            cands += [{"path": p, "in_branch": False} for p in _matches(working, kw, ext)]
        value = (current or {}).get(kind) or ""
        suggested = next((c["path"] for c in cands if c["in_branch"]), "")
        if value and not any(c["path"] == value for c in cands):
            cands.insert(0, {"path": value, "in_branch": value in in_branch})
        out[kind] = {"label": spec["label"], "candidates": cands, "value": value, "suggested": suggested}
    return out


def doc_state(repo: str | Path, branch: str, path: str, uploads: dict[str, bytes] | None = None) -> str:
    """"none" (no document: develop from the requirement and the code), "branch" (Markdown already in the
    development branch), "commit" (Markdown committed on save), "convert" (Word: converted to Markdown and
    committed on save), "missing" (file not found), "bad_ext"."""
    if not path:
        return "none"
    low = path.lower()
    if not low.endswith(DOC_EXTS):
        return "bad_ext"
    found = path in (uploads or {}) or (Path(repo) / path).is_file() or (
        bool(branch) and gitops.branch_exists(repo, branch) and gitops.exists_in(repo, branch, path))
    if not found:
        return "missing"
    if low.endswith(".docx"):
        return "convert"
    if path in (uploads or {}):
        return "commit"
    if branch and gitops.branch_exists(repo, branch) and gitops.exists_in(repo, branch, path):
        return "branch"
    return "commit"


def read_doc(repo: str | Path, branch: str, path: str, uploads: dict[str, bytes] | None = None) -> bytes:
    """Content of a chosen document: dropped-in data, else the working-copy file, else the branch version."""
    if path in (uploads or {}):
        return uploads[path]
    f = Path(repo) / path
    if f.is_file():
        return f.read_bytes()
    return gitops.git_bytes(repo, "show", f"{branch}:{path}")


# ------------------------------------------------------------------ build systems

def _find_exe(name: str, patterns: list[str]) -> str:
    import glob
    import shutil
    found = shutil.which(name)
    if found:
        return found
    hits = sorted(h for pat in patterns for h in glob.glob(pat))
    return hits[-1] if hits else ""


def detect_module_roots(tracked: list[str]) -> list[str]:
    """Source folders recognised in a branch's file list: a usual name (src, Source, ...) with module folders in it, at
    the top level, else one level down (a repository holding several programs: 01_VRM_APP/Source). [] when none."""
    top = [r for r in MODULE_ROOT_CANDIDATES if modules_in(tracked, [r])]
    if top:
        return top[:1]
    nested = sorted({"/".join(p.split("/")[:2]) for p in tracked
                     if p.count("/") > 2 and p.split("/")[1] in MODULE_ROOT_CANDIDATES})
    return [r for r in nested if modules_in(tracked, [r])]


def module_roots(project: dict[str, Any], repo: str | Path = "", ref: str = "") -> list[str]:
    """The project's module roots; when the setting is left empty (it is optional), the ones recognised in `ref`
    (a branch or commit of `repo`)."""
    roots = [r for r in project.get("module_roots") or [] if str(r).strip()]
    if roots or not repo or not ref:
        return roots
    try:
        return detect_module_roots(gitops.tracked_files(repo, ref))
    except (gitops.GitError, OSError):
        return []


def swdd_dir(project: dict[str, Any], repo: str | Path = "", ref: str = "") -> str:
    """Folder of the SWDD documents: the setting; when it is left empty, a folder named swdd that already exists in
    `ref` (a branch or commit of `repo`), else docs/swdd."""
    value = str((project.get("docs") or {}).get("swdd_dir") or "").strip()
    if value or not repo or not ref:
        return Path(value or DEFAULT_SWDD_DIR).as_posix()
    try:
        return _swdd_dir(gitops.tracked_files(repo, ref))
    except (gitops.GitError, OSError):
        return DEFAULT_SWDD_DIR


def unit_test_root(project: dict[str, Any]) -> str:
    return Path(str((project.get("unit_test") or {}).get("root") or "").strip() or DEFAULT_UNIT_TEST["root"]).as_posix()


def it_root(project: dict[str, Any]) -> str:
    """软件集成测试 folder (swit's workspace and deliverables), repository-relative (user request 2026-12-23)."""
    return Path(str((project.get("integration_test") or {}).get("root") or "").strip() or DEFAULT_IT_ROOT).as_posix()


def abs_dir(project: dict[str, Any], rel: str) -> str:
    """A project folder setting as an absolute path in the repository's working copy."""
    repo = project.get("repo") or ""
    return (Path(repo) / rel).as_posix() if repo and rel else ""


def doc_file(project: dict[str, Any], kind: str) -> str:
    """The registered SRS / SAD (项目信息) as an absolute path in the working copy, "" when none."""
    rel = (project.get("docs") or {}).get(kind) or ""
    return abs_dir(project, rel)


def _quote(path: str) -> str:
    return f'"{path}"' if " " in path else path


def detect_builds(repo: str | Path, branch: str, tracked: list[str] | None = None) -> list[dict[str, str]]:
    """Command-line builds recognisable from the project files in the development branch, best first.

    Each: {"label", "command", "clean_command", "note"}. IAR / Keil commands rebuild everything, so they need no
    clean command. An empty list is fine: the develop step then recognises the build itself (or the gate is skipped).
    """
    if tracked is None:
        tracked = gitops.tracked_files(repo, branch) if branch and gitops.branch_exists(repo, branch) else []
    out: list[dict[str, str]] = []
    if any(m in tracked for m in ("Makefile", "makefile", "GNUmakefile")):
        import shutil
        make = "mingw32-make" if shutil.which("mingw32-make") or not shutil.which("make") else "make"
        out.append({"label": "Makefile", "command": make, "clean_command": f"{make} clean", "note": ""})
    pf = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
    ewps = sorted(p for p in tracked if p.lower().endswith(".ewp"))
    if ewps:
        exe = _find_exe("IarBuild", [rf"{b}\IAR Systems\*\common\bin\IarBuild.exe" for b in pf])
        gitops.ahead(*(partial(gitops.git, repo, "show", f"{branch}:{ewp}", check=False) for ewp in ewps))
        for ewp in ewps:
            text = gitops.git(repo, "show", f"{branch}:{ewp}", check=False).stdout
            configs = re.findall(r"<configuration>\s*<name>([^<]+)</name>", text) or ["Debug"]
            for cfg in configs:
                out.append({"label": f"IAR {ewp} [{cfg}]",
                            "command": f"{_quote(exe or 'IarBuild.exe')} {_quote(ewp)} -build {cfg} -log warnings",
                            "clean_command": "",
                            "note": "" if exe else "本机没找到 IarBuild.exe，请确认 IAR 已安装或把它加入 PATH"})
    for proj in sorted(p for p in tracked if p.lower().endswith((".uvprojx", ".uvproj"))):
        exe = _find_exe("UV4", [r"C:\Keil_v5\UV4\UV4.exe", r"C:\Keil\UV4\UV4.exe"])
        out.append({"label": f"Keil {proj}", "command": f"{_quote(exe or 'UV4.exe')} -r {_quote(proj)} -j0 -o build_log.txt",
                    "clean_command": "", "note": "" if exe else "本机没找到 UV4.exe，请确认 Keil 已安装或把它加入 PATH"})
    if "CMakeLists.txt" in tracked:
        out.append({"label": "CMake", "command": "cmake -S . -B build && cmake --build build",
                    "clean_command": "cmake -E remove_directory build", "note": ""})
    return out


def effective_build(project: dict[str, Any], req: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """(command, clean_command, source) used by the build gate. source: "build_setup" (adapted by this item's
    编译适配 step and not saved to the project, i.e. a project written by hand in projects.yaml), "config"
    (项目信息 / projects.yaml, including what 编译适配 saved there), or "" (none yet: 编译适配 runs first)."""
    own = ((req or {}).get("outputs", {}).get("build_setup") or {})
    if own.get("command") and not own.get("saved_to_project"):
        return own["command"], "", "build_setup"
    b = project.get("build") or {}
    if b.get("command"):
        return b["command"], b.get("clean_command") or "", "config"
    return "", "", ""


BUILD_DIR = "_build"            # under worktree_root: the build wrapper written by 编译适配, shared by the items


def adapted_build_dir(project: dict[str, Any]) -> Path:
    """Where the adapted build wrapper of a project lives: next to the worktrees, outside the repository and
    outside the working directory (agents may run it; they must never see the working directory)."""
    return Path(project["worktree_root"]) / BUILD_DIR


def save_build(home: Home, name: str, build: dict[str, Any]) -> bool:
    """Merge `build` into the build settings of a project registered on the web page. False for a project written
    by hand in projects.yaml (the page and the workflow never rewrite that file)."""
    path = home.projects_dir / f"{safe_name(name)}.yaml"
    if not path.is_file():
        return False
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data["build"] = {**(data.get("build") or {}), **build}
    head = path.read_text(encoding="utf-8").splitlines(True)
    comment = head[0] if head and head[0].startswith("#") else ""
    path.write_text(comment + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return True


def doc_target(repo: str | Path, filename: str, source_path: str | None, other_docs: list[str]) -> str:
    """Repository-relative path for a document the user dropped in or picked: its own path when it already lies
    inside the repository, else next to the other project documents (default docs/)."""
    inside = relative_in(repo, source_path) if source_path else None
    if inside:
        return inside
    dirs = [p.rsplit("/", 1)[0] for p in other_docs if p and "/" in p]
    return f"{dirs[0] if dirs else 'docs'}/{Path(filename).name}"


def relative_in(repo: str | Path, path: str | Path) -> str | None:
    """`path` relative to the repository root (posix), or None when it lies outside the repository."""
    try:
        rel = Path(path).resolve().relative_to(Path(repo).resolve()).as_posix()
    except ValueError:
        return None
    return None if rel.startswith(".git/") else rel


def repo_dir(repo: str | Path, path: str) -> str:
    """A folder typed or picked on the 项目信息 page, as a repository-relative posix path when it lies inside the
    repository; a full path outside it is returned as it is (dir_state calls it "bad")."""
    p = str(path or "").strip().strip('"').strip()
    if p and Path(p).is_absolute():
        return relative_in(repo, p) or p
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p if p.startswith("/") else p.rstrip("/")


def output_dirs(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, folder) of the three folders the workflow writes to besides the sources."""
    return [(SWDD_LABEL, (entry.get("docs") or {}).get("swdd_dir") or ""),
            (SWUV_LABEL, (entry.get("unit_test") or {}).get("root") or ""),
            (SWIT_LABEL, (entry.get("integration_test") or {}).get("root") or "")]


def dir_state(repo: str | Path, branch: str, path: str) -> str:
    """"" (nothing set) / "bad" (not a folder inside the repository) / "file" (a file is in the way) /
    "exists" (in the working copy or the development branch) / "new" (created when the project is saved)."""
    p = str(path or "").replace("\\", "/")
    if not p:
        return ""
    parts = p.split("/")
    if p.startswith("/") or ":" in p or ".." in parts or p.strip("/.") == "" or parts[0].lower() == ".git":
        return "bad"
    full = Path(repo) / p
    if full.is_dir():
        return "exists"
    if any(x.is_file() for x in (full, *full.parents)):
        return "file"
    kind = gitops.git(repo, "cat-file", "-t", f"{branch}:{p}", check=False).stdout.strip() if branch else ""
    return {"tree": "exists", "blob": "file"}.get(kind, "new")


def create_output_dirs(entry: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Create the SWDD / SWUV folders that do not exist yet, in the working copy of the repository (git does not track
    empty folders, so this changes nothing for git). Returns (created, problems)."""
    created, problems = [], []
    for label, path in output_dirs(entry):
        if dir_state(entry["repo"], entry.get("target_branch") or "", path) != "new":
            continue
        try:
            (Path(entry["repo"]) / path).mkdir(parents=True, exist_ok=True)
            created.append(path)
        except OSError as e:
            problems.append(f"{label}的目录新建失败：{path}（{e.strerror or e}）")
    return created, problems


def last_commit(repo: str | Path, branch: str) -> str:
    return gitops.git(repo, "log", "-1", "--format=%h  %ad  %s", "--date=format:%Y-%m-%d %H:%M", branch,
                      check=False).stdout.strip()


def _swdd_dir(tracked: list[str]) -> str:
    """Existing folder named swdd (any level) in the branch, else the default aspice/swe.3 (created when needed;
    docs/swdd before 2026-12-23)."""
    for p in sorted(tracked):
        parts = p.split("/")
        for i, s in enumerate(parts[:-1]):
            if s.lower() == "swdd":
                return "/".join(parts[: i + 1])
    return DEFAULT_SWDD_DIR


def inspect_repo(repo: str | Path, home: Home, target: str | None = None, taken: Any = (),
                 pick: bool = False) -> dict[str, Any]:
    """Everything the project page shows for one repository. "fatal" when it has no commit yet.
    `taken`: branches already registered as projects; without a `target` another branch is suggested first.
    `pick`: a new project, whose development branch the user chooses (user request 2026-12-24): only the branches,
    nothing recognised yet ("target_branch" empty)."""
    repo = Path(repo)
    info: dict[str, Any] = {"repo": repo.as_posix(), "name": safe_name(repo.name), "branches": [], "fatal": "", "problems": []}
    # A registered repository may have been moved or deleted since: say so instead of failing the whole page.
    if not repo.is_dir():
        info["fatal"] = f"工程目录 {repo} 不存在（被移动或删除了？）。请重新选择工程目录后保存。"
        return info
    gitops.ahead(lambda: gitops.git(repo, "rev-parse", "--git-dir", check=False), lambda: local_branches(repo),
                 lambda: gitops.out(repo, "branch", "--show-current"),
                 lambda: gitops.git(repo, "remote", "get-url", "origin", check=False),
                 lambda: gitops.dirty_files(repo), lambda: _working_files(repo))
    if gitops.git(repo, "rev-parse", "--git-dir", check=False).returncode != 0:
        info["fatal"] = f"工程目录 {repo} 不是 git 仓库。请重新选择工程目录，或先在这里建好 git 仓库（至少提交一次）后再保存。"
        return info
    branches = [b for b in gitops.out(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines() if b]
    if not branches:
        info["fatal"] = f"git 仓库 {repo} 里还没有任何提交（没有分支）。请先至少提交一次，再重新选择。"
        return info
    current = gitops.out(repo, "branch", "--show-current")
    if pick:
        info.update({"branches": branches, "target_branch": "", "current_branch": current, "name": "",
                     "remote": gitops.git(repo, "remote", "get-url", "origin", check=False).stdout.strip(),
                     "last_commit": "", "dirty": len(gitops.dirty_files(repo)), **remote_choices(repo)})
        return info
    dev = [b for b in branches if b.lower().startswith(("develop", "dev/", "dev-"))]
    if target not in branches:
        order = list(dict.fromkeys(dev + ([current] if current else []) + branches))
        target = next((b for b in order if b not in taken), order[0])
    remote = gitops.git(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    gitops.ahead(lambda: last_commit(repo, target), lambda: gitops.tracked_files(repo, target),
                 lambda: gitops.branch_exists(repo, target))
    last = last_commit(repo, target)
    tracked = gitops.tracked_files(repo, target)          # the development branch, not the working copy
    builds = detect_builds(repo, target, tracked)
    roots = detect_module_roots(tracked)
    # Pre-fill only a build whose tool exists on this machine; the others are offered with their warning.
    first = next((b for b in builds if not b["note"]), {"command": "", "clean_command": ""})
    info.update({
        "branches": branches, "target_branch": target, "current_branch": current, "remote": remote,
        "last_commit": last, "dirty": len(gitops.dirty_files(repo)),
        "builds": builds,
        "build": {"command": first["command"], "clean_command": first["clean_command"], "timeout_s": 300},
        "module_roots": roots, "module_root_found": bool(roots),
        "docs": doc_info(repo, target),
        "swdd_dir": "", "swdd_default": _swdd_dir(tracked),         # left empty: the default is used
        "unit_test": {"root": "", "deliverables": False},
        "integration_test": {"root": ""},
        "worktree_root": default_worktree_root(default_name(repo, target)).as_posix(),
        "ids": {"product": "", "project": ""},
    })
    info["name"] = default_name(repo, target)
    if not roots:
        info["problems"].append("没找到常见的源码目录，请手动填写模块根目录（不填时不更新 SWDD、不做单元验证）")
    return info


def item_branch(req: dict[str, Any], project: dict[str, Any]) -> str:
    """The development branch of one work item: the branch it is already working against (after approval), else
    the branch chosen for this item in 修改信息 (dev_branch), else the project's development branch."""
    return req.get("target_branch") or req.get("dev_branch") or project.get("target_branch") or ""


def start_point(req: dict[str, Any], project: dict[str, Any]) -> tuple[str, str]:
    """(what the next round's work starts from, that branch's name or ""). Normally the development branch. An item
    that was not merged and then reopened goes on from its own temporary branch: its earlier work is only there.
    Unless that branch went into the development branch meanwhile (a person merged it)."""
    target = item_branch(req, project)
    last = (req.get("deliveries") or [{}])[-1]
    if last.get("merged") is not False:
        return target, ""
    repo, branch, commit = Path(project["repo"]), last.get("feature_branch") or "", last.get("commit") or ""
    ref = branch if branch and gitops.branch_exists(repo, branch) else commit
    if not ref or gitops.git(repo, "cat-file", "-e", f"{ref}^{{commit}}", check=False).returncode != 0 \
            or gitops.is_ancestor(repo, ref, target):
        return target, ""
    return ref, branch


# ------------------------------------------------------------------ a design / verification task's own worktree
def task_workspace(task: dict[str, Any], project: dict[str, Any], fresh: bool) -> str:
    """The task's own worktree, <worktree_root>/<编号>: a detached checkout of the project's branch (user decision
    2026-12-24: tasks on several branches of one repository; the branch stays free and the repository folder is not
    touched). `fresh`: from the branch's tip now (a new run); else the one it has is kept (a retry goes on).
    task["work"] = {worktree, base, branch}. Returns a problem, "" when ready."""
    w = task.setdefault("work", {})
    root = project.get("worktree_root") or default_worktree_root(task.get("project") or Path(project["repo"]).name)
    wt = Path(w.get("worktree") or Path(root) / task["id"])
    if not fresh and w.get("worktree") and not w.get("removed") and wt.is_dir():
        return ""
    branch = project.get("target_branch") or ""
    notes: list[str] = []
    remote = project_remote(project)
    if remote and branch:                   # from the remote's latest (user request 2026-12-24); offline: the local one
        gitops.catch_up(Path(project["repo"]), remote, branch, notes, {}, when="开始前")
    try:
        base = gitops.task_worktree(Path(project["repo"]), branch, wt)
    except gitops.GitError as e:
        return f"不能建临时工作目录 {wt.as_posix()}（分支 {branch}）：{e}"
    w.clear()
    w.update(worktree=wt.as_posix(), base=base, branch=branch, **({"sync": notes} if notes else {}))
    return ""


def remote_choices(repo: Path) -> dict[str, Any]:
    """The remote's branches that have no local branch yet (user request 2026-12-24: offered for a new project, a
    local branch is made when one is chosen). Read after a fetch of origin. When the fetch fails (offline), none are
    offered, only the local branches (user request 2026-12-24): what was fetched last time may be gone or stale.
    {"remote_name", "remote_only", "fetch_note"}."""
    remote, note = "origin", ""
    if not gitops.has_remote(repo, remote):
        return {"remote_name": "", "remote_only": [], "fetch_note": ""}
    try:
        gitops.fetch(repo, remote)
    except gitops.GitError as e:
        note = f"没能读取远程 {remote} 的分支，下拉框里只列出本地分支：{e}"
        return {"remote_name": remote, "remote_only": [], "fetch_note": note}
    return {"remote_name": remote, "remote_only": gitops.remote_only_branches(repo, remote), "fetch_note": note}


def project_remote(project: dict[str, Any] | None) -> str | None:
    """Where a project's branches are pushed: its `remote` (default origin); None when pushing is switched off
    (`push: false`) or the repository has no such remote. Same rule as the development items (executor)."""
    if not project or not project.get("repo"):
        return None
    remote = project.get("remote") or "origin"
    return remote if project.get("push", True) and gitops.has_remote(project["repo"], remote) else None


def push_task_branch(task: dict[str, Any], project: dict[str, Any] | None) -> str:
    """After a design / verification task committed to the project's branch: catch up with the remote (others may
    have pushed meanwhile) and push the branch (user request 2026-12-24). Recorded in results.published (pushed,
    push_error, sync) and task["push_pending"]; a failure does not fail the task: 重新推送 tries again.
    Without a new commit (its content is on the branch already: an acceptance interrupted after the commit) the branch
    is pushed all the same when the remote does not have it (2026-12-30).
    Returns what to add to the task's note, "" when there is nothing to push."""
    pub = (task.get("results") or {}).get("published") or {}
    remote, branch = project_remote(project), pub.get("branch") or ""
    due = bool(pub.get("commit") or task.get("push_pending"))
    if not remote or not branch or not (due or pub.get("files")):
        return ""
    repo, notes, sync = Path(project["repo"]), [], {}
    gitops.catch_up(repo, remote, branch, notes, sync, when="推送前")
    try:
        if not due and gitops.is_ancestor(repo, branch, f"refs/remotes/{remote}/{branch}"):
            pub["sync"] = notes
            return "".join("；" + n for n in notes)
        gitops.push(repo, remote, branch)
    except gitops.GitError as e:
        pub.update(push_error=str(e), sync=notes)
        task["push_pending"] = True
        return f"；没有推送到 {remote}（{e}），可点「重新推送」" + "".join("；" + n for n in notes)
    mine = f" [req-pipeline] {task.get('id')} "           # the task's own commit was not there before it
    own = [c for c in sync.get("local_commits") or [] if mine not in c]
    if own:
        notes.append(f"本地 {branch} 上原有的 {len(own)} 个未推送提交一起推送了：" + "，".join(own))
    pub.update(pushed=f"{remote}/{branch}", sync=notes)
    pub.pop("push_error", None)
    task["push_pending"] = False
    return f"，已推送到 {remote}" + "".join("；" + n for n in notes)


def keep_local(task: dict[str, Any], project: dict[str, Any] | None) -> str:
    """The person chose not to push (user request 2026-12-30): recorded in results.published.push_declined, so that the
    task page says so and offers the push. Nothing is asked of the remote. Returns what to add to the task's note."""
    pub = (task.get("results") or {}).get("published") or {}
    remote, branch = project_remote(project), pub.get("branch") or ""
    if not remote or not branch or not (pub.get("commit") or pub.get("files")):
        return ""
    if not pub.get("commit") and gitops.is_ancestor(project["repo"], branch, f"refs/remotes/{remote}/{branch}"):
        return ""
    pub["push_declined"] = True
    return f"，按你的选择没有推送到 {remote}"


def drop_task_workspace(task: dict[str, Any], project: dict[str, Any] | None) -> list[str]:
    """Remove the task's worktree (committed, cancelled). Warnings instead of errors: a locked folder goes with 清理."""
    w = task.get("work") or {}
    if not w.get("worktree") or w.get("removed") or not project or not project.get("repo"):
        return []
    warnings = gitops.remove_worktree(Path(project["repo"]), Path(w["worktree"]), "", delete_branch=False)
    w["removed"] = not warnings
    return warnings


def relocate(task: dict[str, Any], old: str | Path, new: str | Path, keys: tuple[str, ...]) -> None:
    """Paths under `old` in these entries of the task now under `new` (the copies kept after the worktree is gone).
    Each entry is replaced by a new object: a reference taken before (pub = task["results"]["published"]) is stale."""
    a, b = Path(old).as_posix(), Path(new).as_posix()
    for key in keys:
        if task.get(key):
            task[key] = json.loads(json.dumps(task[key], ensure_ascii=False).replace(a, b))


def into_worktree(value: Any, repo: str | Path, wt: str | Path) -> Any:
    """`value` (the inputs a page chose) with each path inside the repository folder turned into the same path in the
    task's worktree, when it is there (committed on the branch); a path that is not (a file only in the repository
    folder, a company template elsewhere) stays as it is."""
    if isinstance(value, dict):
        return {k: into_worktree(v, repo, wt) for k, v in value.items()}
    if isinstance(value, list):
        return [into_worktree(v, repo, wt) for v in value]
    if isinstance(value, str) and value:
        rel = relative_in(repo, value) if (":" in value or value.startswith("/")) else None
        if rel is not None:
            there = Path(wt) / rel if rel != "." else Path(wt)
            if there.exists():
                return there.as_posix()
    return value


def out_of_worktree(value: Any, repo: str | Path, wt: str | Path) -> Any:
    """The way back, for 修改配置 and 用这份配置重新生成 (user question 2026-12-30): the page works with the files of the project
    folder. The worktree's copies are the committed state, hide a later change, and are deleted with the worktree."""
    if isinstance(value, dict):
        return {k: out_of_worktree(v, repo, wt) for k, v in value.items()}
    if isinstance(value, list):
        return [out_of_worktree(v, repo, wt) for v in value]
    if isinstance(value, str) and Path(value).is_absolute():
        rel = relative_in(wt, value)
        if rel is not None:
            return (Path(repo) / rel if rel != "." else Path(repo)).as_posix()
    return value


def page_inputs(task: dict[str, Any] | None, project: dict[str, Any] | None) -> dict[str, Any]:
    """The inputs of an earlier task as the configuration page shows and saves them."""
    inputs, wt = dict((task or {}).get("inputs") or {}), ((task or {}).get("work") or {}).get("worktree")
    repo = (project or {}).get("repo")
    return out_of_worktree(inputs, repo, wt) if repo and wt else inputs


def uncommitted_inputs(value: Any, project: dict[str, Any] | None) -> list[str]:
    """Inputs of a new task (files or folders in the repository folder) with uncommitted changes: the task works on
    the committed version (into_worktree), so the person has to know (DS-003, 2026-12-29: the architecture was made
    from the committed SRS V0.3 while V0.14 lay uncommitted in the project folder). Repository-relative paths.
    Files not under version control are read where they are: not listed. Only for a folder on the project's branch."""
    repo = (project or {}).get("repo") or ""
    if not repo or not Path(repo).is_dir():
        return []
    try:
        at = gitops.checked_out_at(repo, (project or {}).get("target_branch") or "")
        if at is None or relative_in(at, repo) != ".":
            return []
        text = gitops.git(repo, "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=no", "-z").stdout
    except gitops.GitError:
        return []
    parts, dirty = iter(text.split("\0")), []
    for x in parts:
        if x:
            dirty.append(x[3:])
            if x[0] in "RC":
                next(parts, "")                      # -z: the old name follows
    used: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in ("candidates", "left_out", "none", "removed", "copies"):
                    walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, str) and (":" in v or v.startswith("/")):
            rel = relative_in(repo, v)
            if rel is not None:
                used.add(rel)
    if dirty:
        walk(value)
    return sorted(d for d in dirty if any(d == u or (u != "." and d.startswith(u + "/")) for u in used))


def local_branches(repo: str | Path) -> list[str]:
    if not repo or not Path(repo).is_dir():
        return []
    out = gitops.git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads", check=False).stdout
    return [b for b in out.splitlines() if b]


# The 编译与模块 card and the output folders (详细设计 / 单元测试 / 集成测试) of the 项目信息 page: read fresh each time
SOFT_KEYS = ("build", "module_roots", "docs.swdd_dir", "unit_test.root", "integration_test.root", "worktree_root", "ids")
# Default output folders under the project (user rules 2026-12-19): the only place they are written down
ASPICE_OUT = {"srs": "aspice/swe.1", "sad": "aspice/swe.2", "swdd": "aspice/swe.3", "ut": "aspice/swe.4",
              "it": "aspice/swe.5"}
DEFAULT_SWDD_DIR = ASPICE_OUT["swdd"]       # like the design board's SWDD output (user decision 2026-12-23)
DEFAULT_IT_ROOT = ASPICE_OUT["it"]          # swit's workspace and deliverables, as the verification board had it
# names on the page and in messages, without the SRS / SAD / SWDD / SWUV prefixes (user request 2026-12-23)
SWDD_LABEL, SWUV_LABEL, SWIT_LABEL = "软件详细设计", "软件单元测试", "软件集成测试"
# shared with the 验证板块 (user decision 2026-12-19: unit tests live in <工程>/aspice/swe.4/<模块>/ for both)
DEFAULT_UNIT_TEST = {"root": ASPICE_OUT["ut"], "deliverables": False}


def _norm_path(p: Any) -> str:
    s = str(p or "").replace("\\", "/").rstrip("/")
    return s.casefold() if os.name == "nt" else s


def fingerprint(entry: dict[str, Any] | None) -> str:
    """Short hash of the project settings that the work already done depends on: repository, development branch,
    SRS / SAD (paths, plus docs.commit when new documents were committed), unit test settings. An item in progress
    or paused starts over when it changes (user rule).

    SOFT_KEYS (build / clean command, module roots, SWDD and unit verification folders, worktree root) are left out on
    purpose: the build gate and unit verification read those fresh each time, an item's worktree keeps its path and
    snapshots are found by name (gitops.remove_snapshots), so a running / paused item carries on with the new values.
    Paths are normalised so that saving the page unchanged (other slashes, defaults filled in) is no change."""
    import hashlib
    import json
    e = entry or {}
    docs = e.get("docs") or {}
    key = {"repo": _norm_path(e.get("repo")), "target_branch": e.get("target_branch") or "",
           "docs": {k: _norm_path(docs.get(k)) for k in ("srs", "sad")} | {"commit": docs.get("commit") or ""},
           # the folder itself is soft; the key keeps its default so that fingerprints stored earlier stay valid
           "unit_test": {**DEFAULT_UNIT_TEST, **(e.get("unit_test") or {}), "root": DEFAULT_UNIT_TEST["root"]}}
    return hashlib.sha1(json.dumps(key, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def project_fp_reader(config_path: Path):
    """project_fp for Workflow: reads the configuration fresh each time (it may change while a loop runs)."""
    def fp(req: dict[str, Any]) -> str:
        from orchestrator.config import load_config
        try:
            return fingerprint(load_config(config_path)["projects"].get(req["project"]))
        except (SystemExit, Exception):              # noqa: BLE001 - no fingerprint, no restart decision from it
            return ""
    return fp


def default_worktree_root(name: str) -> Path:
    """Where the design snapshots and per-item worktrees go: %LOCALAPPDATA%/req-pipeline/worktrees/<name>.

    Not inside the working directory: agents must not reach it (other proposals, results), and the isolation
    check looks for its path in their logs (lesson 30: the first default put worktrees there). Not next to the
    repository either: that parent folder may itself be a git repository (a superproject).
    """
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "req-pipeline" / "worktrees" / safe_name(name)


def _inside(child: str | Path, parent: str | Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def modules_in(tracked: list[str], roots: list[str]) -> list[str]:
    """Module folders (direct sub-folders of each module root) in a branch's file list."""
    mods = set()
    for r in roots:
        prefix = r.strip("/") + "/"
        for p in tracked:
            rest = p[len(prefix):] if p.startswith(prefix) else ""
            if "/" in rest and not rest.startswith("."):
                mods.add(prefix + rest.split("/", 1)[0])
    return sorted(mods)


def modules_under(repo: str | Path, branch: str, roots: list[str]) -> list[str]:
    if not branch or not gitops.branch_exists(repo, branch):
        return []
    return modules_in(gitops.tracked_files(repo, branch), roots)


def detect_project(path: str | Path, home: Home) -> dict[str, Any]:
    """Flat suggested settings (an entry for projects.yaml) for the first repository found under `path`."""
    s = scan(path)
    if s["fatal"]:
        return {"fatal": s["fatal"], "problems": [s["fatal"]], "note": "", "branches": [], "repo": str(path)}
    info = inspect_repo(s["repos"][0], home)
    if info["fatal"]:
        return {**info, "problems": [info["fatal"]], "note": s["note"]}
    entry = {k: info[k] for k in ("name", "repo", "branches", "target_branch", "worktree_root", "build",
                                  "module_roots", "unit_test", "integration_test")}
    entry["docs"] = {"srs": info["docs"]["srs"]["suggested"], "sad": info["docs"]["sad"]["suggested"], "swdd_dir": ""}
    return {**entry, "fatal": "", "note": s["note"], "problems": info["problems"]}


# ------------------------------------------------------------------ validation and registration

def validate_project(entry: dict[str, Any], pending: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Blocking problems for a configured project (checked before saving and before a requirement is submitted).

    `pending`: document paths that are about to be committed to the development branch (counted as present).
    """
    problems = []
    repo = Path(entry.get("repo", ""))
    if not repo.is_dir():
        return [f"工程目录不存在：{repo}"]
    branch = entry.get("target_branch") or ""
    branch_ok = bool(branch) and gitops.branch_exists(repo, branch)
    if not branch:
        problems.append("没有设置开发分支")
    elif not branch_ok:
        problems.append(f"开发分支 {branch} 不存在")
    # The build command and the documents are optional (no command: develop recognises it or the gate is
    # skipped; no SRS / SAD: develop from the requirement and the code, and do not update documents).
    docs = entry.get("docs") or {}
    for key, label in (("srs", DOC_KINDS["srs"]["label"]), ("sad", DOC_KINDS["sad"]["label"])):
        path = docs.get(key) or ""
        if not path:
            continue
        if not path.lower().endswith(".md"):
            problems.append(f"{label}在工作流里必须是 Markdown（.md）文件（Word 版在项目信息页保存时会转换）：{path}")
        elif branch_ok and path not in pending and not gitops.exists_in(repo, branch, path):
            problems.append(f"{label}文件不存在（开发分支 {branch} 里没有）：{path}")
    for label, path in output_dirs(entry):
        state = dir_state(repo, branch if branch_ok else "", path)
        if state == "bad":
            problems.append(f"{label}的目录要在仓库里面，写相对路径（例如 aspice/swe.3），不能是仓库根目录：{path}")
        elif state == "file":
            problems.append(f"{label}的目录不能用，这个路径（或它的上一级）已经是一个文件：{path}")
    # module roots and worktree root are optional: recognised in the branch / the default folder
    wt = entry.get("worktree_root")
    if wt:
        from orchestrator.config import home as current_home
        if _inside(wt, current_home().root):
            problems.append(f"worktree 根目录不能放在工作目录里（agent 不能接触工作目录）：{wt}；"
                            f"建议改为 {default_worktree_root(repo.name).as_posix()}")
        elif _inside(wt, repo):
            problems.append(f"worktree 根目录不能放在仓库里面：{wt}")
    problems += [f"ID 规则：{p}" for p in id_problems(entry)]
    return problems


def registered_as(projects_: dict[str, Any], repo: str | Path, branch: str, but: str = "") -> str:
    """Name of the project (other than `but`) registered for this branch of this repository, "" when none. A project
    is one branch of a repository (user decision 2026-12-24)."""
    for n, e in projects_.items():
        if n != but and e.get("repo") and same_path(e["repo"], repo) and (e.get("target_branch") or "") == branch:
            return n
    return ""


def clash_problems(name: str, entry: dict[str, Any], projects_: dict[str, Any]) -> list[str]:
    """What another registered project already uses: the same branch of the same repository, the same worktree root
    (its _build folder holds the build wrapper of one project; snapshots are cleaned per root)."""
    problems = []
    other = registered_as(projects_, entry.get("repo") or "", entry.get("target_branch") or "", but=name)
    if other:
        problems.append(f"仓库 {entry.get('repo')} 的分支 {entry.get('target_branch')} 已经登记为工程 {other}，"
                        "请在上面的列表里点它修改")
    wt = entry.get("worktree_root") or ""
    for n, e in projects_.items():
        if n != name and wt and e.get("worktree_root") and same_path(e["worktree_root"], wt):
            problems.append(f"worktree 根目录和工程 {n} 的相同：{wt}；两个工程的编译脚本会互相覆盖，"
                            f"建议改为 {default_worktree_root(name).as_posix()}")
            break
    return problems


# ------------------------------------------------------------------ ID rule
# IDs by the company's configuration management guide (user decision 2026-12-20):
# <产品英文名缩写>-<过程域>-<平台/客户+项目名称>-<需求名>-00001. The two project parts are set on the 项目信息 page and
# go into the design / verification tasks; the rules themselves are the skills' item_ids.py (one copy of the rules).
ID_LABELS = {"product": "产品英文名缩写", "project": "平台/客户+项目名称"}
_ITEM_IDS: list[Any] = []


def item_ids() -> Any:
    if not _ITEM_IDS:
        import importlib.util
        from orchestrator.config import CODE_ROOT
        spec = importlib.util.spec_from_file_location("item_ids", CODE_ROOT / "skills" / "sad-generator" / "scripts" / "item_ids.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ITEM_IDS.append(mod)
    return _ITEM_IDS[0]


def doc_version(text: str) -> str:
    """The document version typed with a task: \"0.1\" / \"v0.1\" / \"V0.1\" -> \"V0.1\"; \"\" when it is not one. Written into
    the header and the revision history of the Word documents (user decision 2026-12-20; the configuration
    management guide's drafts are 0.Y)."""
    m = re.fullmatch(r"\s*[Vv]?\s*(\d+)\s*\.\s*(\d+)\s*", text or "")
    return f"V{int(m.group(1))}.{int(m.group(2))}" if m else ""


def id_scheme(entry: dict[str, Any] | None) -> dict[str, str]:
    """{product, project} of a project (or a task), "" when not set."""
    ids = (entry or {}).get("ids") or {}
    return {k: str(ids.get(k) or "").strip() for k in ID_LABELS}


def id_problems(entry: dict[str, Any] | None) -> list[str]:
    """Why the ID rule of a project is not usable; nothing set at all is no problem here (a task asks for it)."""
    s = id_scheme(entry)
    return item_ids().problems(s["product"], s["project"]) if any(s.values()) else []


def id_ready(entry: dict[str, Any] | None) -> bool:
    s = id_scheme(entry)
    return all(s.values()) and not id_problems(entry)


def id_prefix(entry: dict[str, Any] | None, area: str, name: str) -> str:
    """HODM-SWDD-GEN-DEMOFW-BTN- for a module / component, "" when the project has no usable ID rule."""
    s = id_scheme(entry)
    return item_ids().prefix(s["product"], area, s["project"], name) if id_ready(entry) else ""


def save_project(home: Home, name: str, entry: dict[str, Any]) -> Path:
    keep = ("repo", "target_branch", "worktree_root", "build", "docs", "module_roots", "unit_test", "integration_test",
            "ids", "push", "remote")
    data = {k: entry[k] for k in keep if k in entry}
    home.projects_dir.mkdir(parents=True, exist_ok=True)
    path = home.projects_dir / f"{safe_name(name)}.yaml"
    if path.exists():                    # set by hand in the file, not on the page (lesson 38): keep them
        old = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        data.update({k: old[k] for k in ("push", "remote") if k in old and k not in data})
    path.write_text("# Registered from the web page (软件研发工作台 · 项目信息). Same keys as an entry under projects: in projects.yaml.\n"
                    + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path
