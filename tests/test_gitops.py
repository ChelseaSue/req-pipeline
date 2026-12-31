"""Step 3: git operations, build gate and the real executor, on a throwaway repo."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from orchestrator import gitops
from orchestrator.executor import RealExecutor
from orchestrator.fake import FakeExecutor
from orchestrator.machine import Outcome, Workflow
from orchestrator.store import Store

TARGET = "develop/v0.1"
# "Build" = check that no .c file under src contains the word SYNTAX_ERROR; prints like a compiler.
BUILD = (f'"{sys.executable}" -c "import pathlib,sys; bad=[str(p) for p in pathlib.Path(\'src\').rglob(\'*.c\') '
         f'if \'SYNTAX_ERROR\' in p.read_text()]; print(\'error in\', bad) if bad else print(\'build ok\'); sys.exit(1 if bad else 0)"')


def sh(cwd, *args):
    return gitops.out(cwd, *args)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit_on(repo: Path, branch: str, rel: str, text: str, msg: str):
    """Commit a file directly on a branch without touching any working copy (simulates another developer)."""
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=text,
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    idx = repo / ".git" / "tmp-index"
    env = {**__import__("os").environ, "GIT_INDEX_FILE": str(idx)}
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=env, capture_output=True, text=True, check=True).stdout.strip()
    run("read-tree", branch)
    run("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")
    tree = run("write-tree")
    new = run("commit-tree", tree, "-p", branch, "-m", msg)
    run("update-ref", f"refs/heads/{branch}", new)
    idx.unlink()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    sh(r, "init", "-q", "-b", "main")
    sh(r, "config", "user.name", "test"); sh(r, "config", "user.email", "test@example.invalid")
    sh(r, "config", "core.autocrlf", "false")
    write(r / "src" / "button" / "button.c", "int button(void) { return 0; }\n")
    write(r / "src" / "led_ctrl" / "led_ctrl.c", "int led(void) { return 1; }\n")
    write(r / "src" / "main.c", "int main(void) { return 0; }\n")
    write(r / ".gitignore", "build/\n")
    sh(r, "add", "-A"); sh(r, "commit", "-q", "-m", "baseline")
    sh(r, "branch", TARGET)
    return r


@pytest.fixture
def cfg(tmp_path, repo):
    return {
        "projects": {"demo": {
            "repo": str(repo), "target_branch": TARGET, "worktree_root": str(tmp_path / "wt"),
            "build": {"command": BUILD, "timeout_s": 60}, "module_roots": ["src"],
        }},
        "max_failures": 3,
    }


# ------------------------------------------------------------------ gitops primitives

def test_worktree_create_is_idempotent_and_removable(tmp_path, repo):
    wt = tmp_path / "wt" / "REQ-001"
    gitops.create_worktree(repo, TARGET, "feature/REQ-001", wt)
    gitops.create_worktree(repo, TARGET, "feature/REQ-001", wt)          # retry after a crash: no error
    assert (wt / "src" / "main.c").exists()
    assert gitops.checked_out_at(repo, "feature/REQ-001") is not None
    assert sh(repo, "branch", "--show-current") == "main"                # main working copy untouched
    assert gitops.remove_worktree(repo, wt, "feature/REQ-001", delete_branch=True) == []
    assert not wt.exists() and not gitops.branch_exists(repo, "feature/REQ-001")


def test_commit_all_and_changed_files(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    assert gitops.commit_all(wt, "nothing") is None
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    write(wt / "docs" / "SRS.md", "# SRS\n")
    write(wt / "build" / "out.o", "ignored")
    sha = gitops.commit_all(wt, "[R][develop] change")
    assert sha and sh(wt, "log", "-1", "--format=%s") == "[R][develop] change"
    commit_on(repo, TARGET, "src/led_ctrl/led_ctrl.c", "int led(void) { return 9; }\n", "other dev")
    assert sorted(gitops.changed_files(wt, TARGET)) == ["docs/SRS.md", "src/button/button.c"]   # not the other dev's file


def test_rebase_moves_onto_new_target_commits(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    gitops.commit_all(wt, "mine")
    assert gitops.rebase(wt, TARGET) == gitops.RebaseResult(True, moved=False)    # nothing new on target
    commit_on(repo, TARGET, "src/led_ctrl/led_ctrl.c", "int led(void) { return 9; }\n", "other dev")
    r = gitops.rebase(wt, TARGET)
    assert r.ok and r.moved and gitops.is_ancestor(wt, TARGET, "HEAD")


def test_rebase_conflict_is_aborted_and_files_recorded(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    before = gitops.commit_all(wt, "mine")
    commit_on(repo, TARGET, "src/button/button.c", "int button(void) { return 3; }\n", "other dev, same line")
    r = gitops.rebase(wt, TARGET)
    assert not r.ok and r.conflicts == ["src/button/button.c"]
    assert gitops.rev(wt, "HEAD") == before and not gitops.is_dirty(wt)          # aborted cleanly
    assert not (Path(sh(wt, "rev-parse", "--git-dir")) / "rebase-merge").exists()


def test_merge_no_ff_without_working_copy(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    feat = gitops.commit_all(wt, "mine")
    old = gitops.rev(repo, TARGET)
    sha = gitops.merge_no_ff(repo, TARGET, "feature/R", "[R] title")
    assert sh(repo, "rev-list", "--parents", "-n1", sha).split()[1:] == [old, feat]
    assert gitops.rev(repo, TARGET) == sha
    assert sh(repo, "status", "--porcelain") == "" and sh(repo, "branch", "--show-current") == "main"


def test_merge_where_target_is_checked_out(tmp_path, repo):
    tgt_wt = tmp_path / "target-wt"
    sh(repo, "worktree", "add", str(tgt_wt), TARGET)
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    gitops.commit_all(wt, "mine")
    write(tgt_wt / "src" / "main.c", "int main(void) { return 7; }\n")        # someone's local, unrelated change
    sha = gitops.merge_no_ff(repo, TARGET, "feature/R", "[R] title")
    assert gitops.rev(tgt_wt, "HEAD") == sha
    assert "return 2" in (tgt_wt / "src" / "button" / "button.c").read_text()
    assert gitops.dirty_files(tgt_wt) == ["src/main.c"]                       # left alone, not in the merge commit
    assert "return 0" in sh(repo, "show", f"{sha}:src/main.c")


def test_merge_refuses_when_the_target_checkout_has_changes_to_the_same_files(tmp_path, repo):
    """Lesson 38: only changes the merge would overwrite stop it; nothing is changed then."""
    tgt_wt = tmp_path / "target-wt"
    sh(repo, "worktree", "add", str(tgt_wt), TARGET)
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
    gitops.commit_all(wt, "mine")
    write(tgt_wt / "src" / "button" / "button.c", "int button(void) { return 9; }\n")
    old = gitops.rev(repo, TARGET)
    with pytest.raises(gitops.GitError, match="提交或还原"):
        gitops.merge_no_ff(repo, TARGET, "feature/R", "[R] title")
    assert gitops.rev(repo, TARGET) == old and "return 9" in (tgt_wt / "src" / "button" / "button.c").read_text()


def test_merge_refuses_unrebased_feature(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "a.txt", "a"); gitops.commit_all(wt, "mine")
    commit_on(repo, TARGET, "b.txt", "b", "other")
    with pytest.raises(gitops.GitError):
        gitops.merge_no_ff(repo, TARGET, "feature/R", "x")


def test_build_gate_ok_fail_timeout(tmp_path):
    ok = gitops.run_build(tmp_path, f'"{sys.executable}" -c "print(\'compiled\')"', 30, tmp_path / "l1.log")
    assert ok.exit_code == 0 and "compiled" in ok.log.read_text()
    bad = gitops.run_build(tmp_path, f'"{sys.executable}" -c "import sys; print(\'x.c:3: error\'); sys.exit(2)"', 30, tmp_path / "l2.log")
    assert bad.exit_code == 2 and "x.c:3: error" in bad.tail and "# exit code: 2" in bad.log.read_text()
    slow = gitops.run_build(tmp_path, f'"{sys.executable}" -c "import time; time.sleep(30)"', 1, tmp_path / "l3.log")
    assert slow.exit_code is None and slow.duration_s < 15


# ------------------------------------------------------------------ real executor + state machine

class Agents:
    """Fake agent steps that really edit the worktree (what the develop agent will do in step 4)."""

    def __init__(self, edits=None):
        self.fake = FakeExecutor()
        self.edits = list(edits or [])             # callables(wt) run on each develop call, in order

    def __call__(self, step, req):
        if step == "develop" and self.edits:
            self.edits.pop(0)(Path(req["worktree"]))
        return self.fake.run_step(step, req)


def setup(tmp_path, cfg, edits):
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    ex = RealExecutor(cfg, tmp_path / "runs", agent_steps=Agents(edits))
    wf = Workflow(store, ex, max_failures=3)
    rid = store.create(title="长按熄灭", description="", acceptance_criteria=[], project="demo", merge=True)["id"]
    while wf.tick():
        pass
    wf.approve(rid, "A")
    return store, wf, rid


def drive(wf):
    while wf.tick():
        pass


def edit_button(text):
    return lambda wt: write(wt / "src" / "button" / "button.c", text)


def test_happy_path_merges_and_cleans_up(tmp_path, repo, cfg):
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    wt = Path(store.load(rid)["worktree"])
    assert wt.exists()
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert req["changed_modules"] == ["button"]
    assert [c["step"] for c in req["artifacts"]["commits"] if c["sha"]] == ["develop"]   # fake doc/unit steps change nothing
    assert re.fullmatch(rf"develop/req-\d{{8}}-{rid.lower()}", req["feature_branch"])      # the fake design gives no slug
    assert not wt.exists() and not gitops.branch_exists(repo, req["feature_branch"])
    merge = req["artifacts"]["merge_commit"]
    assert gitops.rev(repo, TARGET) == merge
    assert sh(repo, "log", "-1", "--format=%s", merge) == f"[{rid}] 长按熄灭"
    assert sh(repo, "log", "--format=%s", f"{merge}^2", "-1") == f"[{rid}] 长按熄灭"     # squashed into one commit
    assert sh(repo, "rev-parse", f"{merge}^2^") == sh(repo, "rev-parse", f"{merge}^1")
    assert "return 2" in sh(repo, "show", f"{TARGET}:src/button/button.c")
    assert "没有推送" in req["history"][-1]["note"]                                  # the test repo has no remote


def test_build_failure_goes_back_to_develop_with_log_then_recovers(tmp_path, repo, cfg):
    store, wf, rid = setup(tmp_path, cfg, [edit_button("SYNTAX_ERROR\n"), edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance"
    assert req["counters"]["build_fail"] == 1
    fail_run = next(r for r in req["runs"] if r["step"] == "build_check" and r["outcome"] == "fail")
    log = Path(fail_run["logs"][0])
    assert log.name == "build_check.1.log" and "error in" in log.read_text()
    assert "error in" in fail_run["message"]                  # the tail travels with the rework request


def test_four_build_failures_block_and_abandon_cleans_up(tmp_path, repo, cfg):
    store, wf, rid = setup(tmp_path, cfg, [edit_button(f"SYNTAX_ERROR {i}\n") for i in range(4)])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "blocked" and req["counters"]["build_fail"] == 4
    wt = Path(req["worktree"])
    assert wt.exists()                                         # kept for the human to inspect
    wf.abandon(rid, "方向不对")
    assert store.load(rid)["status"] == "rejected"
    assert not wt.exists() and not gitops.branch_exists(repo, req["feature_branch"])
    assert gitops.rev(repo, TARGET) == gitops.rev(repo, "main")   # target untouched


def test_rebase_conflict_goes_back_to_develop(tmp_path, repo, cfg):
    def resolve(wt):                     # what the develop agent will do on a conflict: merge target in, fix, commit
        gitops.git(wt, "merge", TARGET, check=False)
        write(wt / "src" / "button" / "button.c", "int button(void) { return 23; }\n")

    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n"), resolve])
    # run until unit_verify is done, then someone else changes the same line on the target branch
    while store.load(rid)["status"] != "merging":
        wf.tick()
    commit_on(repo, TARGET, "src/button/button.c", "int button(void) { return 3; }\n", "other dev")
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["feedback"]["kind"] == "conflict"
    assert req["feedback"]["data"]["conflict_files"] == ["src/button/button.c"]
    assert req["counters"] == {"review_fail": 0, "build_fail": 0, "unit_verify_fail": 0}
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert "return 23" in sh(repo, "show", f"{TARGET}:src/button/button.c")


def test_rebuild_after_rebase_failure_goes_back_to_develop(tmp_path, repo, cfg):
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n"),
                                           lambda wt: write(wt / "src" / "led_ctrl" / "led_ctrl.c", "int led(void) { return 1; }\n")])
    while store.load(rid)["status"] != "merging":
        wf.tick()
    commit_on(repo, TARGET, "src/led_ctrl/led_ctrl.c", "SYNTAX_ERROR\n", "other dev broke the build")
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["feedback"]["data"].get("rebuild_failed") is True
    drive(wf)
    assert store.load(rid)["status"] == "pending_acceptance"


def test_agent_steps_missing_blocks_with_hint(tmp_path, cfg):
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    wf = Workflow(store, RealExecutor(cfg, tmp_path / "runs"), 3)
    rid = store.create(title="t", description="", acceptance_criteria=[], project="demo", merge=True)["id"]
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["status"] == "blocked" and "步骤 4" in req["block_reason"]


def test_approve_fails_cleanly_when_target_branch_missing(tmp_path, cfg):
    cfg["projects"]["demo"]["target_branch"] = "develop/nope"
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    wf = Workflow(store, RealExecutor(cfg, tmp_path / "runs", agent_steps=FakeExecutor().run_step), 3)
    rid = store.create(title="t", description="", acceptance_criteria=[], project="demo", merge=True)["id"]
    while wf.tick():
        pass
    with pytest.raises(gitops.GitError, match="不存在"):
        wf.approve(rid, "A")
    assert store.load(rid)["status"] == "pending_approval"


def test_rewind_undoes_commits_of_that_step_and_later(tmp_path, repo, cfg):
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n"),
                                           edit_button("int button(void) { return 5; }\n")])
    wt = Path(store.load(rid)["worktree"])
    base = gitops.rev(wt, "HEAD")
    while store.load(rid)["status"] != "unit_verify":
        wf.tick()
    assert gitops.rev(wt, "HEAD") != base
    write(wt / "junk.txt", "left over")
    wf.rewind(rid, "develop")
    req = store.load(rid)
    assert req["status"] == "develop"
    assert gitops.rev(wt, "HEAD") == base and not gitops.is_dirty(wt)       # develop commit and junk gone
    assert [c for c in req["artifacts"]["commits"] if c["step"] == "develop"] == []
    assert "develop" not in req["outputs"]
    drive(wf)                                                                # re-run with the second edit
    assert store.load(rid)["status"] == "pending_acceptance"
    assert "return 5" in sh(repo, "show", f"{TARGET}:src/button/button.c")


def test_build_gate_cleans_first(tmp_path):
    (tmp_path / "stale.o").write_text("x")
    clean = f'"{sys.executable}" -c "import os; os.remove(\'stale.o\'); print(\'cleaned\')"'
    build = f'"{sys.executable}" -c "import os,sys; print(\'stale\' if os.path.exists(\'stale.o\') else \'fresh\')"'
    r = gitops.run_build(tmp_path, build, 30, tmp_path / "b.log", clean_command=clean)
    text = r.log.read_text()
    assert r.exit_code == 0 and text.index("cleaned") < text.index("fresh") and "stale\n" not in text


def test_remove_worktree_finishes_when_git_unregistered_but_folder_remains(tmp_path, repo):
    wt = tmp_path / "wt" / "R"
    gitops.create_worktree(repo, TARGET, "feature/R", wt)
    write(wt / "build" / "out.o", "obj")
    # simulate "git removed its metadata but the folder could not be deleted"
    import shutil as _sh
    meta = Path(sh(repo, "rev-parse", "--git-common-dir"))
    meta = meta if meta.is_absolute() else (repo / meta)
    _sh.rmtree(meta / "worktrees" / "R")
    assert wt.exists() and gitops.checked_out_at(repo, "feature/R") is None
    assert gitops.remove_worktree(repo, wt, "feature/R", delete_branch=True) == []
    assert not wt.exists() and not gitops.branch_exists(repo, "feature/R")


def test_changed_supplier_code_gets_no_detailed_design_and_no_unit_test(tmp_path, repo, cfg):
    """User decision 2026-12-31: a regenerated configuration or a new SDK version is no module to design and test."""
    def edit(wt):
        write(wt / "src" / "button" / "button.c", "int button(void) { return 2; }\n")
        write(wt / "src" / "candrv" / "candrv.c", "/* Copyright (c) 2020 Vector Informatik GmbH */\nint can;\n")
    store, wf, rid = setup(tmp_path, cfg, [edit])
    drive(wf)
    req = store.load(rid)
    assert req["changed_modules"] == ["button"] and "src/candrv/candrv.c" in req["artifacts"]["changed_files"]
