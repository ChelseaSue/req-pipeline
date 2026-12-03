"""Git operations and the build gate (step 3). No agents here.

Branch layout per requirement:
    target branch  (e.g. develop/v0.1)  <- one --no-ff merge commit per requirement
    feature/REQ-xxx                     <- checked out in worktree_root/REQ-xxx; one commit per step

The main working copy (projects.yaml `repo`) is never checked out or modified. The merge is done
without a working copy (commit-tree + update-ref), unless the target branch is checked out in some
worktree, in which case it is merged there so that working copy stays consistent.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.agents import _kill_tree


class GitError(RuntimeError):
    pass


def git(cwd: Path | str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败（{p.returncode}）：{(p.stderr or p.stdout).strip()}")
    return p


def git_bytes(cwd: Path | str, *args: str) -> bytes:
    """Raw stdout (e.g. `show <ref>:<path>` of a binary file)."""
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    if p.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败（{p.returncode}）：{p.stderr.decode('utf-8', 'replace').strip()}")
    return p.stdout


def out(cwd: Path | str, *args: str) -> str:
    return git(cwd, *args).stdout.strip()


def rev(cwd: Path | str, ref: str) -> str:
    return out(cwd, "rev-parse", "--verify", f"{ref}^{{commit}}")


def branch_exists(repo: Path | str, branch: str) -> bool:
    return git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def is_ancestor(repo: Path | str, a: str, b: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def worktrees(repo: Path | str) -> list[dict[str, str]]:
    """Parsed `git worktree list --porcelain`: [{"worktree": path, "branch": "refs/heads/..", ...}]."""
    items, cur = [], {}
    for line in out(repo, "worktree", "list", "--porcelain").splitlines():
        if not line:
            if cur:
                items.append(cur)
            cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v
    if cur:
        items.append(cur)
    return items


def checked_out_at(repo: Path | str, branch: str) -> Path | None:
    for w in worktrees(repo):
        if w.get("branch") == f"refs/heads/{branch}":
            return Path(w["worktree"])
    return None


def _same(a: Path, b: Path) -> bool:
    return a.resolve().as_posix().lower() == b.resolve().as_posix().lower()


# ------------------------------------------------------------------ worktree lifecycle

def create_worktree(repo: Path, target: str, feature: str, wt: Path) -> None:
    """Create feature branch from target and check it out in wt. Idempotent (safe to retry after a crash)."""
    if not branch_exists(repo, target):
        raise GitError(f"目标分支 {target} 不存在")
    at = checked_out_at(repo, feature)
    if at is not None:
        if _same(at, wt):
            return                                    # already set up
        raise GitError(f"{feature} 已在其他位置检出：{at}")
    wt.parent.mkdir(parents=True, exist_ok=True)
    if wt.exists() and any(wt.iterdir()):
        raise GitError(f"worktree 目录已存在且非空：{wt}")
    if branch_exists(repo, feature):
        git(repo, "worktree", "add", str(wt), feature)
    else:
        git(repo, "worktree", "add", "-b", feature, str(wt), target)


def _force_writable(func, path, _exc) -> None:
    """shutil.rmtree error handler: git objects are read-only on Windows."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass                                   # still locked: the caller retries and reports


def remove_worktree(repo: Path, wt: Path, feature: str, *, delete_branch: bool) -> list[str]:
    """Remove the worktree (and optionally the branch). Returns warnings instead of raising,
    because cleanup failing (e.g. a file locked on Windows) must not undo a finished merge."""
    warnings = []
    if checked_out_at(repo, feature) is not None or wt.exists():
        err = ""
        for attempt in range(4):
            registered = any(_same(Path(w["worktree"]), wt) for w in worktrees(repo))
            if registered:
                p = git(repo, "worktree", "remove", "--force", str(wt), check=False)
                err = p.stderr.strip()
            elif wt.exists():
                # git already unregistered it but could not delete the folder (a file or the folder itself
                # was in use on Windows): finish the job directly.
                shutil.rmtree(wt, onerror=_force_writable)
            if not wt.exists():
                break
            time.sleep(1 + attempt)
        else:
            warnings.append(f"worktree 删除失败，请手动删除：{wt}（{err or '目录被占用'}）")
        git(repo, "worktree", "prune", check=False)
    if delete_branch and branch_exists(repo, feature):
        p = git(repo, "branch", "-D", feature, check=False)
        if p.returncode != 0:
            warnings.append(f"分支删除失败：{feature}（{p.stderr.strip()}）")
    return warnings


def ensure_excludes(repo: Path, patterns: list[str]) -> None:
    """Add ignore patterns to the repository's info/exclude (shared by all worktrees, never committed).

    Used for tool by-products the agents create (Ceedling build dirs, cscope databases) so they can
    neither be committed nor show up as stray changes, without touching the project's own .gitignore.
    """
    common = Path(out(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = (Path(repo) / common).resolve()
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    have = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    missing = [p for p in patterns if p not in have]
    if missing:
        with open(exclude, "a", encoding="utf-8", newline="\n") as f:
            if have and have[-1] != "":
                f.write("\n")
            f.write("# req-pipeline: tool by-products\n" + "\n".join(missing) + "\n")


SNAPSHOT_PREFIX = "_snapshot-"


def remove_snapshots(repo: Path, root: Path) -> None:
    """Remove every design snapshot under root (best effort; a locked folder is retried by the next design)."""
    for w in worktrees(repo):
        p = Path(w["worktree"])
        if p.name.startswith(SNAPSHOT_PREFIX) and _same(p.parent, root):
            git(repo, "worktree", "remove", "--force", str(p), check=False)
    git(repo, "worktree", "prune", check=False)


def ensure_snapshot(repo: Path, commit: str, root: Path) -> Path:
    """A detached, read-only-by-convention checkout of `commit` for the design and review steps.

    Shared while the target branch does not move; snapshots of other commits under `root` are removed
    (V1.0 is serial, so nothing else is using them).
    """
    path = root / f"{SNAPSHOT_PREFIX}{commit[:12]}"
    for w in worktrees(repo):
        p = Path(w["worktree"])
        if p.name.startswith(SNAPSHOT_PREFIX) and _same(p.parent, root) and not _same(p, path):
            git(repo, "worktree", "remove", "--force", str(p), check=False)
    git(repo, "worktree", "prune", check=False)
    if any(_same(Path(w["worktree"]), path) for w in worktrees(repo)):
        if rev(path, "HEAD") == commit and not is_dirty(path):
            return path
        git(repo, "worktree", "remove", "--force", str(path), check=False)
    root.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "--detach", str(path), commit)
    return path


# ------------------------------------------------------------------ commits and diffs

def commit_all(wt: Path, message: str) -> str | None:
    """Stage everything in the worktree and commit. Returns the sha, or None if nothing changed."""
    git(wt, "add", "-A")
    if git(wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return None
    git(wt, "commit", "-q", "-m", message)
    return rev(wt, "HEAD")


def tracked_files(repo: Path | str, ref: str) -> list[str]:
    """Every file path in the tree of `ref`."""
    text = git(repo, "-c", "core.quotepath=false", "ls-tree", "-r", "-z", "--name-only", ref).stdout
    return [p for p in text.split("\0") if p]


def exists_in(repo: Path | str, ref: str, path: str) -> bool:
    return git(repo, "cat-file", "-e", f"{ref}:{path}", check=False).returncode == 0


def commit_files(repo: Path | str, branch: str, files: dict[str, bytes], message: str) -> str:
    """Commit these files (repository-relative path -> content) onto `branch`. Returns the new tip.

    Like merge_no_ff: without touching the main working copy (temporary index + commit-tree + update-ref), unless
    the branch is checked out somewhere; then the files are written and committed there (only these paths) so that
    working copy stays consistent. Nothing changes (and the old tip is returned) when the content is identical.
    """
    repo = Path(repo)
    at = checked_out_at(repo, branch)
    if at is not None:
        for rel, data in files.items():
            dest = at / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        git(at, "add", "--", *files)
        if git(at, "diff", "--cached", "--quiet", "--", *files, check=False).returncode != 0:
            git(at, "commit", "-q", "-m", message, "--only", "--", *files)
        return rev(at, "HEAD")
    tip = rev(repo, branch)
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}

        def run(*args: str, data: bytes | None = None) -> str:
            p = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, env=env)
            if p.returncode != 0:
                raise GitError(f"git {' '.join(args)} 失败（{p.returncode}）："
                               f"{(p.stderr or p.stdout).decode('utf-8', 'replace').strip()}")
            return p.stdout.decode("utf-8", "replace").strip()
        run("read-tree", tip)
        for rel, data in files.items():
            blob = run("hash-object", "-w", f"--path={rel}", "--stdin", data=data)
            run("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")
        tree = run("write-tree")
        if tree == out(repo, "rev-parse", f"{tip}^{{tree}}"):
            return tip
        new = run("commit-tree", tree, "-p", tip, "-m", message)
    git(repo, "update-ref", "-m", f"req-pipeline: {message}", f"refs/heads/{branch}", new, tip)   # fails if branch moved
    return new


def changed_files(wt: Path, target: str) -> list[str]:
    """Files changed on the feature branch since it left target (three-dot diff = from the merge base)."""
    text = out(wt, "-c", "core.quotepath=false", "diff", "--name-only", f"{target}...HEAD")
    return [line for line in text.splitlines() if line]


def is_dirty(wt: Path) -> bool:
    return bool(out(wt, "status", "--porcelain"))


def dirty_files(wt: Path) -> list[str]:
    """Paths changed in the worktree, tracked or untracked (ignored files excluded)."""
    text = git(wt, "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all").stdout
    paths = []
    for line in text.splitlines():
        path = line[3:]
        if " -> " in path:                       # rename: keep the new name
            path = path.split(" -> ", 1)[1]
        paths.append(path.strip('"'))
    return paths


def discard(wt: Path, paths: list[str]) -> None:
    """Throw away uncommitted changes to these paths: restore tracked files, delete untracked ones."""
    for p in paths:
        if git(wt, "ls-files", "--error-unmatch", "--", p, check=False).returncode == 0:
            git(wt, "checkout", "HEAD", "--", p)
        else:
            (wt / p).unlink(missing_ok=True)


# ------------------------------------------------------------------ rebase and merge

@dataclass
class RebaseResult:
    ok: bool
    moved: bool = False                                   # True if target had new commits
    conflicts: list[str] = field(default_factory=list)
    message: str = ""


def rebase(wt: Path, target: str) -> RebaseResult:
    """Rebase the feature branch onto target. On conflict: record the files and abort."""
    if is_dirty(wt):
        return RebaseResult(False, message="worktree 有未提交的改动，无法 rebase")
    if is_ancestor(wt, target, "HEAD"):
        return RebaseResult(True)                          # target already contained (e.g. merged in to fix a conflict)
    p = git(wt, "rebase", target, check=False)
    if p.returncode == 0:
        return RebaseResult(True, moved=True)
    conflicts = [f for f in out(wt, "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=U").splitlines() if f]
    git(wt, "rebase", "--abort", check=False)
    return RebaseResult(False, conflicts=conflicts, message=(p.stdout + p.stderr).strip()[-3000:])


def merge_in(wt: Path, target: str) -> list[str]:
    """Merge target into the feature branch without committing, leaving conflict markers for the develop agent.

    Idempotent: returns [] if target is already contained; if a merge is already in progress, returns its
    unresolved files. The orchestrator commits the merge after the agent has resolved the files.
    """
    if is_ancestor(wt, target, "HEAD"):
        return []
    in_progress = git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0
    if not in_progress:
        git(wt, "merge", "--no-ff", "--no-commit", target, check=False)
    return [f for f in out(wt, "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=U").splitlines() if f]


def has_conflict_markers(path: Path) -> bool:
    if not path.exists():
        return False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(("<<<<<<< ", ">>>>>>> ")) or line == "=======":
            return True
    return False


def merge_no_ff(repo: Path, target: str, feature: str, message: str) -> str:
    """Merge feature into target with a merge commit. Requires feature to be rebased onto target.

    Returns the merge commit sha.
    """
    tip, feat = rev(repo, target), rev(repo, feature)
    if not is_ancestor(repo, tip, feat):
        raise GitError(f"{feature} 不包含 {target} 的最新提交，需要先 rebase")
    at = checked_out_at(repo, target)
    if at is not None:                                     # someone has target checked out: merge there
        if is_dirty(at):
            raise GitError(f"目标分支 {target} 在 {at} 检出且有未提交改动，无法合并")
        git(at, "merge", "--no-ff", "-m", message, feature)
        return rev(at, "HEAD")
    tree = out(repo, "rev-parse", f"{feat}^{{tree}}")
    new =out(repo, "commit-tree", tree, "-p", tip, "-p", feat, "-m", message)
    git(repo, "update-ref", "-m", f"req-pipeline: {message}", f"refs/heads/{target}", new, tip)  # fails if target moved
    return new


# ------------------------------------------------------------------ build gate

@dataclass
class BuildResult:
    exit_code: int | None                                  # None = timed out
    duration_s: float
    log: Path
    tail: str


def run_build(wt: Path, command: str, timeout_s: float, log: Path, tail_lines: int = 60,
              clean_command: str | None = None) -> BuildResult:
    """Run the project's build command in the worktree; stdout+stderr go to one log file.

    clean_command runs first (its exit code is only logged), so the gate never reuses objects
    left by the develop agent's own trial builds.
    """
    log.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    with open(log, "w", encoding="utf-8", errors="replace") as f:
        if clean_command:
            f.write(f"$ {clean_command}\n# cwd: {wt}\n\n")
            f.flush()
            try:
                c = subprocess.run(clean_command, cwd=wt, shell=True, stdout=f, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, timeout=timeout_s).returncode
            except subprocess.TimeoutExpired:
                c = "timeout"
            f.write(f"\n# clean exit code: {c}\n\n")
        f.write(f"$ {command}\n# cwd: {wt}\n\n")
        f.flush()
        proc = subprocess.Popen(command, cwd=wt, shell=True, stdout=f, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            code = None
        f.write(f"\n# exit code: {code if code is not None else f'timeout after {timeout_s}s'}\n")
    text = decode_output(log.read_bytes())
    return BuildResult(code, round(time.monotonic() - t0, 1), log, "\n".join(text.splitlines()[-tail_lines:]))


def decode_output(data: bytes) -> str:
    """Tool output: UTF-8 if it is, else the system code page (cmd.exe and many compilers on a Chinese
    Windows write GBK; reading that as UTF-8 garbled the compiler messages handed to the develop step)."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return data.decode(locale.getpreferredencoding(False) or "mbcs", errors="replace")
