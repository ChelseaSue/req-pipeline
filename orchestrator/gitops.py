"""Git operations and the build gate (step 3). No agents here.

Branch layout per item:
    target branch  (e.g. autotest)            <- one --no-ff merge commit per item, then pushed
    bugfix-YYYYMMDD-<slug> / req-YYYYMMDD-<slug>, under the development branch's path (p100/main -> p100/bugfix-…)
                                              <- checked out in worktree_root/<ID>; one commit per step while
                                                 it is worked on, squashed into one and pushed before the merge.
                                                 An item that is not to be merged ends here: the branch is kept

The main working copy (projects.yaml `repo`) is never checked out. The merge is done without a working copy
(commit-tree + update-ref), unless the target branch is checked out in some worktree, in which case it is
merged there so that working copy stays consistent (its unrelated uncommitted files are left alone).
"""
from __future__ import annotations

import contextvars
import os
import shutil
import stat
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from orchestrator.agents import _kill_tree


class GitError(RuntimeError):
    pass


# Results of read-only git commands, kept only inside a `reuse` block (one look at a repository); None = no reuse.
_results: contextvars.ContextVar[dict | None] = contextvars.ContextVar("git_results", default=None)
_READ_ONLY = {"rev-parse", "for-each-ref", "show-ref", "ls-tree", "ls-files", "cat-file", "show", "log", "status"}


@contextmanager
def reuse(results: dict):
    """Within this block the same read-only git command runs once and its result is kept in `results`. For building
    one page: starting git is slow on Windows (20 to 130 ms each), and the page asks the same things repeatedly."""
    token = _results.set(results)
    try:
        yield
    finally:
        _results.reset(token)


def ahead(*calls: Callable[[], object]) -> None:
    """Inside a `reuse` block: run these independent reads at the same time, so the code that follows finds their git
    results ready. Outside one it does nothing. An error is left to the code that follows, which meets it again."""
    if _results.get() is None:
        return

    def quiet(call: Callable[[], object]) -> None:
        try:
            call()
        except Exception:
            pass
    with ThreadPoolExecutor(max_workers=8) as pool:
        for f in [pool.submit(contextvars.copy_context().run, quiet, c) for c in calls]:
            f.result()


def _run(cwd: Path | str, args: tuple[str, ...]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def git(cwd: Path | str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    results = _results.get()
    command = args[2:] if args[:1] == ("-c",) else args
    if results is None or not (command[0] in _READ_ONLY or command in (("branch", "--show-current"),
                                                                      ("remote", "get-url", "origin"))):
        p = _run(cwd, args)
    else:
        key = (str(Path(cwd)), args)
        p = results.get(key) or results.setdefault(key, _run(cwd, args))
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


def merge_base(repo: Path | str, ref: str) -> str:
    """The commit where HEAD left `ref`."""
    return out(repo, "merge-base", ref, "HEAD")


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

def create_worktree(repo: Path, target: str, feature: str, wt: Path, start: str = "") -> None:
    """Create feature branch from `start` (default: target) and check it out in wt. Idempotent (safe to retry after a
    crash)."""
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
        git(repo, "worktree", "add", "-b", feature, str(wt), start or target)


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


def task_worktree(repo: Path, branch: str, wt: Path) -> str:
    """A detached checkout of `branch`'s tip at `wt` for one design / verification task (user decision 2026-12-24):
    the branch itself stays free, so the repository folder (or anyone) can still check it out, and tasks on several
    branches of one repository do not get in each other's way. One already at `wt` is replaced. Returns the commit
    it starts from (the base for commit_onto)."""
    if not branch or not branch_exists(repo, branch):
        raise GitError(f"分支 {branch or '（未设置）'} 不存在")
    left = remove_worktree(repo, wt, "", delete_branch=False)
    if left:
        raise GitError("；".join(left))
    wt.parent.mkdir(parents=True, exist_ok=True)
    commit = rev(repo, branch)
    git(repo, "worktree", "add", "--detach", str(wt), commit)
    return commit


def _has_content(repo: Path | str, ref: str, rel: str, data: bytes) -> bool:
    """The file is at `ref` with this very content (as git would store it: line endings by the path's rules)."""
    at = git(repo, "rev-parse", "-q", "--verify", f"{ref}:{rel}", check=False).stdout.strip()
    if not at:
        return False
    p = subprocess.run(["git", "-C", str(repo), "hash-object", f"--path={rel}", "--stdin"], input=data, capture_output=True)
    return p.returncode == 0 and p.stdout.decode().strip() == at


def commit_onto(repo: Path, branch: str, files: dict[str, bytes], message: str, base: str) -> tuple[str, list[str]]:
    """commit_files for a task that worked from `base` (where its worktree started): (new tip, []), or ("", problems)
    without committing when the branch changed the same files since `base`, or when the branch is checked out (the
    repository folder) with uncommitted changes to them other than this very content (placing.py puts the documents
    there before they are accepted). Nothing a person did is overwritten. Commits on the branch
    meanwhile that touch other files are fine: these files go on top of them. So is one that has this very content
    (2026-12-30: this task's own commit, when the push after it was interrupted; or the person committed the file)."""
    for attempt in range(3):
        tip = rev(repo, branch)
        if base and tip != base:
            changed = set(out(repo, "-c", "core.quotepath=false", "diff", "--name-only", base, tip).splitlines())
            same = sorted(f for f in changed & set(files) if not _has_content(repo, tip, f, files[f]))
            if same:
                return "", [f"分支 {branch} 上这些文件在任务开始后有了别的提交：{'、'.join(same[:10])}"
                            + (f" 等 {len(same)} 个" if len(same) > 10 else "")]
        at = checked_out_at(repo, branch)
        if at is not None:
            dirty = sorted(f for f in set(dirty_files(at)) & set(files)
                           if not ((at / f).is_file() and (at / f).read_bytes() == files[f]))
            if dirty:
                return "", [f"仓库文件夹 {at.as_posix()} 检出了分支 {branch}，这些文件有未提交的修改：{'、'.join(dirty[:10])}"
                            + (f" 等 {len(dirty)} 个" if len(dirty) > 10 else "")]
        try:
            return commit_files(repo, branch, files, message), []
        except GitError:
            if attempt == 2 or rev(repo, branch) == tip:     # not a commit that came in between: a real failure
                raise
    raise GitError(f"提交到分支 {branch} 没有成功")


KEEP_IN_ROOT = ("_build",)          # worktree_root entries the pipeline keeps: the project's build command lives here


def root_entries(root: Path) -> list[str]:
    """Names directly under a project's worktree_root (to tell later what a task added there)."""
    try:
        return sorted(p.name for p in Path(root).iterdir())
    except OSError:
        return []


def prune_root(repo: Path, root: Path, before: list[str] | None, dry_run: bool = False) -> list[str]:
    """Remove what tasks left directly under worktree_root besides worktrees: build scripts that write next to the
    checkout (01_VRM_APP: postbuild wrote ../03_VRM_Output) end up here and no worktree removal reaches them.
    Kept: `_build`, design snapshots, every registered worktree, and with `before` everything that was already
    there when the task's worktree was created. Returns the removed names (best effort, never raises)."""
    root = Path(root)
    if not root.is_dir():
        return []
    registered = [Path(w["worktree"]) for w in worktrees(repo)] if (Path(repo) / ".git").exists() else []
    removed = []
    for p in root.iterdir():
        if (p.name in KEEP_IN_ROOT or p.name.startswith(SNAPSHOT_PREFIX) or (before is not None and p.name in before)
                or any(_same(p, w) for w in registered)):
            continue
        if dry_run:
            removed.append(p.name)
            continue
        try:
            shutil.rmtree(p, onerror=_force_writable) if p.is_dir() else p.unlink()
            removed.append(p.name)
        except OSError:
            pass
    return removed


def delete_remote_branch(repo: Path | str, remote: str, branch: str) -> None:
    """Delete a branch on the remote; a branch that is already gone counts as done."""
    try:
        _net(repo, "push", "-q", remote, "--delete", f"refs/heads/{branch}")
    except GitError as e:
        if "remote ref does not exist" not in str(e) and "unable to delete" not in str(e):
            raise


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


def remove_snapshots(repo: Path, root: Path, keep_roots: list[Path] | tuple = ()) -> None:
    """Remove the design snapshots of this repository (best effort; a locked folder is retried by the next design).
    Snapshots are recognised by name wherever they are, so moving worktree_root leaves none behind -- except under
    `keep_roots`, the worktree roots of the repository's other projects (other branches, 2026-12-24): theirs may be
    read right now."""
    for w in worktrees(repo):
        p = Path(w["worktree"])
        if p.name.startswith(SNAPSHOT_PREFIX) and not any(_same(p.parent, k) for k in keep_roots if not _same(k, root)):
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

def restore_ignored_tracked(wt: Path | str) -> list[str]:
    """Undo changes to tracked files that .gitignore marks as build products (committed by mistake earlier, e.g.
    IAR_Config/Debug/Exe/*.hex): a build rewrites them, and they must neither go into a step's commit nor leave
    the worktree dirty for the rebase before merging (lesson 35). Returns the restored paths."""
    # changed ∩ (tracked and ignored): "ls-files -m -i -c" would list the union, and -i needs -c
    lines = lambda *a: {f for f in git(wt, "-c", "core.quotepath=false", "ls-files", "-z", *a).stdout.split("\0") if f}
    changed = lines("-m")
    files = sorted(changed & lines("-i", "-c", "--exclude-standard")) if changed else []
    for i in range(0, len(files), 100):
        git(wt, "checkout", "-q", "--", *files[i:i + 100], check=False)
    return files


def commit_all(wt: Path, message: str) -> str | None:
    """Stage everything in the worktree and commit (never build products that happen to be tracked, see
    restore_ignored_tracked). Returns the sha, or None if nothing changed."""
    restore_ignored_tracked(wt)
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


def changed_lines(wt: Path, target: str, paths: list[str]) -> tuple[dict[str, set[int]], str]:
    """Lines added or modified on the feature branch since it left target, per file (new-side line numbers),
    and the raw zero-context diff (its hunk headers name the enclosing functions)."""
    text = git(wt, "-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff",
               f"{target}...HEAD", "--", *paths).stdout
    lines: dict[str, set[int]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip().strip('"')
            current = None if name == "/dev/null" else name[2:] if name.startswith("b/") else name
            if current is not None:
                lines.setdefault(current, set())
        elif line.startswith("@@") and current is not None:
            new = line.split("+", 1)[1].split(" ", 1)[0]            # "@@ -a,b +c,d @@ context"
            start, _, count = new.partition(",")
            n = int(count) if count else 1
            lines[current].update(range(int(start), int(start) + n))
    return lines, text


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
        # Uncommitted files there that the merge does not touch (e.g. tracked build products after an IDE
        # build) are left alone and stay out of the merge commit; git itself refuses when the merge would
        # overwrite one (lesson 38: refusing on any dirty file blocked BUG-001 for files it never changed).
        p = git(at, "merge", "--no-ff", "-m", message, feature, check=False)
        if p.returncode != 0:
            if git(at, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
                git(at, "merge", "--abort", check=False)
            raise GitError(f"目标分支 {target} 在 {at} 检出，那里未提交的改动和本次改动涉及同一批文件，无法合并；"
                           f"请先在那里提交或还原这些文件：{(p.stderr or p.stdout).strip()}")
        return rev(at, "HEAD")
    tree = out(repo, "rev-parse", f"{feat}^{{tree}}")
    new =out(repo, "commit-tree", tree, "-p", tip, "-p", feat, "-m", message)
    git(repo, "update-ref", "-m", f"req-pipeline: {message}", f"refs/heads/{target}", new, tip)  # fails if target moved
    return new


def merge_into(repo: Path, branch: str, ref: str, message: str) -> str:
    """Merge `ref` into the local `branch` with a merge commit (the remote's development branch into a local one that
    has its own unpushed commits). In its checkout if it has one, where unrelated uncommitted files are left alone;
    otherwise without a working copy (merge-tree). On a conflict nothing changes and GitError is raised."""
    at = checked_out_at(repo, branch)
    if at is not None:
        p = git(at, "merge", "--no-ff", "-m", message, ref, check=False)
        if p.returncode != 0:
            if git(at, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
                git(at, "merge", "--abort", check=False)
            raise GitError(f"把 {ref} 合并进 {branch} 时冲突（或被 {at} 里未提交的文件挡住），已撤销："
                           f"{(p.stdout + p.stderr).strip()[-1500:]}")
        return rev(at, "HEAD")
    tip, other = rev(repo, branch), rev(repo, ref)
    p = git(repo, "merge-tree", "--write-tree", "--name-only", tip, other, check=False)
    if p.returncode != 0:
        raise GitError(f"把 {ref} 合并进 {branch} 时冲突，已放弃：{p.stdout.strip()[-1500:]}")
    new = out(repo, "commit-tree", p.stdout.split()[0], "-p", tip, "-p", other, "-m", message)
    git(repo, "update-ref", f"refs/heads/{branch}", new, tip)
    return new


def squash(wt: Path, onto: str, message: str) -> str:
    """Turn the feature branch's commits since `onto` into one commit (lesson 38: the per-step commits, failed
    verification rounds included, are process records; the branch that is pushed carries one commit)."""
    if is_dirty(wt):
        raise GitError("worktree 有未提交的改动，无法整理提交")
    git(wt, "reset", "-q", "--soft", onto)
    if git(wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
        raise GitError(f"临时分支和 {onto} 没有差异，没有可提交的改动")
    git(wt, "commit", "-q", "-m", message)
    return rev(wt, "HEAD")


def own_base(wt: Path, target: str, base: str | None) -> str:
    """The commit the branch's own work starts from, when it is not rebased onto target: `base` (where the branch was
    created), or the latest target commit it contains when target was merged in since."""
    mb = out(wt, "merge-base", target, "HEAD")
    return base if base and is_ancestor(wt, mb, base) and is_ancestor(wt, base, "HEAD") else mb


def fast_forward(repo: Path, branch: str, to: str) -> None:
    """Move a local branch forward to `to` (it must be an ancestor of `to`); in its checkout if it has one."""
    at = checked_out_at(repo, branch)
    if at is not None:
        git(at, "merge", "-q", "--ff-only", to)            # leaves unrelated uncommitted files alone
    else:
        git(repo, "update-ref", f"refs/heads/{branch}", rev(repo, to), rev(repo, branch))


# ------------------------------------------------------------------ remote (lesson 38)

NET_TIMEOUT_S = 180


def has_remote(repo: Path | str, remote: str) -> bool:
    return git(repo, "remote", "get-url", remote, check=False).returncode == 0


def _net(cwd: Path | str, *args: str) -> subprocess.CompletedProcess:
    """A git command that talks to the remote: never waits for a password prompt, and is bounded in time."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if not (env.get("GIT_SSH_COMMAND") or env.get("GIT_SSH")
            or git(cwd, "config", "core.sshCommand", check=False).stdout.strip()):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=30"
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, stdin=subprocess.DEVNULL, timeout=NET_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {' '.join(args)} 超过 {NET_TIMEOUT_S} 秒没有完成，请检查网络 / VPN") from None
    if p.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败（{p.returncode}）：{(p.stderr or p.stdout).strip()}")
    return p


def remote_branch(repo: Path | str, remote: str, branch: str) -> str | None:
    """Fetch `branch` from the remote into refs/remotes/<remote>/<branch>; its sha, or None if the remote has none."""
    if not _net(repo, "ls-remote", "--heads", remote, f"refs/heads/{branch}").stdout.strip():
        return None
    _net(repo, "fetch", "-q", remote, f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    return rev(repo, f"refs/remotes/{remote}/{branch}")


def fetch(repo: Path | str, remote: str) -> None:
    """Update every refs/remotes/<remote>/* (to tell which local commits are on no branch of the remote)."""
    _net(repo, "fetch", "-q", "--prune", remote)


def catch_up(repo: Path, remote: str, target: str, notes: list[str], pub: dict[str, Any], when: str = "合并前") -> None:
    """Bring a local branch up to the remote one: fast-forward when only the remote moved; merge the remote in when
    both moved (git decides, a conflict changes nothing). Records in pub["local_commits"] the local commits the
    remote does not have, which a push takes along. Problems (no connection, conflicts) only go into `notes`: the
    work then goes on with the local branch, and pushing it later shows what is missing. `when`: said in the note
    ("合并前" for a development item, "开始前" / "推送前" for a design / verification task)."""
    repo = Path(repo)
    try:
        tip = remote_branch(repo, remote, target)
        local = rev(repo, target)
        if tip is None:
            fetch(repo, remote)                        # to tell which local commits the remote has on no branch
            span = [local, "--not", f"--remotes={remote}"]
            notes.append(f"远程还没有 {target}，推送时新建")
        elif local == tip or is_ancestor(repo, local, tip):
            if local != tip:
                fast_forward(repo, target, tip)
                notes.append(f"{when}已把本地 {target} 快进到 {remote}/{target}")
            return
        else:
            span = [f"{tip}..{local}"]
        pub["local_commits"] = out(repo, "-c", "core.quotepath=false", "log", "--oneline", "-20", *span).splitlines()
        if tip is not None and not is_ancestor(repo, tip, local):
            merge_into(repo, target, f"refs/remotes/{remote}/{target}", f"Merge {remote}/{target} into {target}")
            notes.append(f"本地 {target} 和 {remote}/{target} 分叉，已先把远程的新提交合并进本地 {target}")
    except GitError as e:
        notes.append(f"没能和远程 {target} 同步，这次用本地的 {target}：{e}")


def remote_only_branches(repo: Path | str, remote: str) -> list[str]:
    """Branches the remote has and the repository has no local branch of (after a fetch, refs/remotes/<remote>/*)."""
    local = set(out(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines())
    names = [r[len(remote) + 1:] for r in out(repo, "for-each-ref", "--format=%(refname:short)",
                                              f"refs/remotes/{remote}").splitlines()]
    return [n for n in names if n and n != "HEAD" and n not in local]


def track_remote_branch(repo: Path | str, remote: str, branch: str) -> None:
    """A local branch from <remote>/<branch>, following it (git branch --track)."""
    git(repo, "branch", "--track", branch, f"refs/remotes/{remote}/{branch}")


def push(repo: Path | str, remote: str, branch: str, *, force: bool = False) -> None:
    """Push a local branch to the same name on the remote. `force` (with lease) is only for the item's own
    temporary branch, whose commit is rewritten when the step is retried."""
    _net(repo, "push", "-q", *(["--force-with-lease"] if force else []), remote,
         f"refs/heads/{branch}:refs/heads/{branch}")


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
        pid_path = log.with_name(log.name + ".pid")      # lets a cancel end a long build (control.kill_running)
        pid_path.write_text(str(proc.pid), encoding="utf-8")
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            code = None
        finally:
            pid_path.unlink(missing_ok=True)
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
