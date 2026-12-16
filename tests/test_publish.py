"""Lesson 38: the merge step squashes the temporary branch into one commit, merges it into the development branch
and pushes both. Unpushed local commits of the development branch go up with them; a remote that has moved too is
merged in first. No connection / a refused push only leaves the item done and 未推送, and 重新推送 finishes it."""
import re
from pathlib import Path

import pytest

from orchestrator import gitops
from orchestrator.executor import branch_name, slug
from orchestrator.machine import ActionError
from tests.test_gitops import TARGET, cfg, commit_on, drive, edit_button, repo, setup, sh, write  # noqa: F401


def with_remote(tmp_path, repo, branch=TARGET):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", str(bare))
    sh(repo, "remote", "add", "origin", str(bare))
    sh(repo, "push", "-q", "origin", f"{branch}:{branch}")
    return bare


def to_merging(wf, store, rid):
    while store.load(rid)["status"] != "merging":
        wf.tick()


def other_dev_pushes(tmp_path, bare, rel, text):
    other = tmp_path / "other"
    sh(tmp_path, "clone", "-q", "-b", TARGET, str(bare), str(other))
    sh(other, "config", "user.name", "o"); sh(other, "config", "user.email", "o@example.invalid")
    write(other / rel, text)
    sh(other, "add", "-A"); sh(other, "commit", "-qm", "other dev"); sh(other, "push", "-q", "origin", TARGET)


def test_branch_name_from_the_chosen_design():
    req = {"id": "BUG-001", "kind": "bug", "selected_proposal": "B",
           "design": {"A": {"branch_slug": "x"}, "B": {"branch_slug": "0x606F PWM output!"}}}
    assert branch_name(req, "20261205") == "bugfix-20261205-0x606f-pwm-output"
    assert branch_name({"id": "REQ-007", "design": {}}, "20261205") == "req-20261205-req-007"
    assert branch_name(req, "20261205", "p100/main") == "p100/bugfix-20261205-0x606f-pwm-output"      # lesson 59
    assert branch_name(req, "20261205", "cust/p100/main") == "cust/p100/bugfix-20261205-0x606f-pwm-output"
    assert branch_name(req, "20261205", "main") == "bugfix-20261205-0x606f-pwm-output"
    assert slug("a-" * 30) == "a-a-a-a-a-a-a-a-a-a-a-a-a-a-a-a-a-a-a-a"


def test_pushes_one_commit_on_the_temporary_branch_and_the_merged_target(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    base = gitops.rev(repo, TARGET)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("SYNTAX_ERROR\n"), edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert not req["push_pending"]
    feature, merge = req["feature_branch"], req["artifacts"]["merge_commit"]
    assert feature.startswith("develop/req-")                             # next to develop/v0.1, on the remote too
    assert gitops.rev(bare, TARGET) == merge == gitops.rev(repo, TARGET)
    pushed = gitops.rev(bare, feature)                                    # the temporary branch stays on the remote
    assert sh(bare, "rev-list", "--count", f"{base}..{pushed}") == "1"   # develop x2 + unit_verify -> one commit
    assert sh(bare, "rev-parse", f"{merge}^2") == pushed
    msg = sh(bare, "log", "-1", "--format=%B", pushed)
    assert msg.startswith(f"[{rid}] 长按熄灭") and "改动：" in msg
    assert not gitops.branch_exists(repo, feature)                       # local copy removed with the worktree
    assert "两个分支都已推送到 origin" in req["history"][-1]["note"]


def test_remote_target_ahead_is_fast_forwarded_first(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    other_dev_pushes(tmp_path, bare, "src/main.c", "int main(void) { return 5; }\n")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert "快进" in req["history"][-1]["note"]
    assert "return 5" in sh(bare, "show", f"{TARGET}:src/main.c")
    assert "return 2" in sh(bare, "show", f"{TARGET}:src/button/button.c")


def test_unpushed_local_target_commits_are_pushed_along(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    commit_on(repo, TARGET, "notes.txt", "local only", "my unpushed work")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and not req["push_pending"], req["block_reason"]
    assert gitops.exists_in(bare, TARGET, "notes.txt")
    assert "1 个未推送提交一起推送了" in req["history"][-1]["note"] and "my unpushed work" in req["history"][-1]["note"]


def test_new_remote_branch_is_created_with_the_local_commits(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo, branch="main")                     # the remote has no TARGET yet
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    commit_on(repo, TARGET, "notes.txt", "local only", "my unpushed work")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and not req["push_pending"], req["block_reason"]
    assert gitops.rev(bare, TARGET) == req["artifacts"]["merge_commit"]
    note = req["history"][-1]["note"]
    assert "推送时新建" in note and "my unpushed work" in note


def test_diverged_target_gets_the_remote_merged_in(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    other_dev_pushes(tmp_path, bare, "src/main.c", "int main(void) { return 5; }\n")
    commit_on(repo, TARGET, "notes.txt", "local only", "my unpushed work")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and not req["push_pending"], req["block_reason"]
    assert "分叉" in req["history"][-1]["note"]
    for path, text in (("src/main.c", "return 5"), ("notes.txt", "local only"), ("src/button/button.c", "return 2")):
        assert text in sh(bare, "show", f"{TARGET}:{path}")


def test_diverged_with_a_conflict_finishes_locally_and_repush_after_a_person_merges(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    other_dev_pushes(tmp_path, bare, "notes.txt", "theirs\n")
    commit_on(repo, TARGET, "notes.txt", "mine\n", "my unpushed work")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and req["push_pending"], req["block_reason"]
    assert "没能和远程" in req["history"][-1]["note"] and "重新推送" in req["history"][-1]["note"]
    assert gitops.branch_exists(repo, req["feature_branch"])             # kept for the later push
    assert gitops.branch_exists(bare, req["feature_branch"])             # the temporary branch itself went up
    with pytest.raises(ActionError):                                     # still conflicting: stays 未推送
        wf.repush(rid)
    # the person merges the remote in by hand (resolving notes.txt), then pushes again from the page
    tmp = tmp_path / "fix"
    sh(repo, "worktree", "add", "-q", str(tmp), TARGET)
    gitops.git(tmp, "merge", f"origin/{TARGET}", check=False)
    write(tmp / "notes.txt", "both\n"); sh(tmp, "add", "-A"); sh(tmp, "commit", "-qm", "merge origin")
    assert "已推送" in wf.repush(rid)
    req = store.load(rid)
    assert not req["push_pending"] and not gitops.branch_exists(repo, req["feature_branch"])
    assert "both" in sh(bare, "show", f"{TARGET}:notes.txt")


def test_no_connection_finishes_locally_and_repush_later(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    sh(repo, "remote", "set-url", "origin", str(tmp_path / "unreachable.git"))
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and req["push_pending"], req["block_reason"]
    merge = req["artifacts"]["merge_commit"]
    assert gitops.rev(repo, TARGET) == merge and not Path(req["worktree"]).exists()
    assert gitops.branch_exists(repo, req["feature_branch"]) and req["push_problem"]
    with pytest.raises(ActionError):
        wf.repush(rid)                                                    # still no connection
    sh(repo, "remote", "set-url", "origin", str(bare))
    wf.repush(rid, "VPN 已连上")
    req = store.load(rid)
    assert not req["push_pending"] and "push_problem" not in req
    assert gitops.rev(bare, TARGET) == merge and gitops.branch_exists(bare, req["feature_branch"])
    assert not gitops.branch_exists(repo, req["feature_branch"])
    assert "VPN 已连上" in req["history"][-1]["note"]
    with pytest.raises(ActionError):
        wf.repush(rid)                                                    # nothing left to push


def test_refused_push_also_finishes_locally(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    hook = bare / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\nwhile read o n r; do case "$r" in refs/heads/develop/v0.1) echo locked; exit 1;; esac; done\n',
                    encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    old = gitops.rev(repo, TARGET)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and req["push_pending"]
    assert gitops.rev(bare, TARGET) == old and gitops.branch_exists(bare, req["feature_branch"])
    assert f"已推送 origin/{req['feature_branch']}" in req["history"][-1]["note"]
    hook.unlink()
    wf.repush(rid)
    assert gitops.rev(bare, TARGET) == store.load(rid)["artifacts"]["merge_commit"]


def test_uncommitted_files_in_the_target_checkout_are_neither_committed_nor_pushed(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    tgt = tmp_path / "target-wt"
    sh(repo, "worktree", "add", str(tgt), TARGET)
    write(tgt / "src" / "main.c", "int main(void) { return 7; }\n")       # e.g. an IDE build touched it
    write(tgt / "scratch.txt", "mine\n")
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    merge = req["artifacts"]["merge_commit"]
    assert gitops.rev(bare, TARGET) == merge
    assert sh(bare, "diff", "--name-only", f"{merge}^1", merge) == "src/button/button.c"   # only the item's change
    assert sorted(gitops.dirty_files(tgt)) == ["scratch.txt", "src/main.c"]               # still there, untouched


def test_merge_into_a_checked_out_branch(tmp_path, repo):
    tgt = tmp_path / "target-wt"
    sh(repo, "worktree", "add", str(tgt), TARGET)
    write(tgt / "scratch.txt", "mine\n")                                  # unrelated, uncommitted
    sh(repo, "branch", "theirs", TARGET)
    commit_on(repo, "theirs", "a.txt", "a\n", "theirs")
    commit_on(repo, TARGET, "b.txt", "b\n", "ours")
    sh(tgt, "reset", "-q", "--hard", TARGET); write(tgt / "scratch.txt", "mine\n")
    sha = gitops.merge_into(repo, TARGET, "theirs", "Merge theirs")
    assert gitops.rev(tgt, "HEAD") == sha and (tgt / "a.txt").exists() and gitops.dirty_files(tgt) == ["scratch.txt"]
    commit_on(repo, "theirs", "b.txt", "x\n", "conflicting")
    with pytest.raises(gitops.GitError, match="冲突"):
        gitops.merge_into(repo, TARGET, "theirs", "Merge theirs")
    assert gitops.rev(repo, TARGET) == sha and gitops.dirty_files(tgt) == ["scratch.txt"]


def test_push_can_be_switched_off(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    cfg["projects"]["demo"]["push"] = False
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and "没有推送" in req["history"][-1]["note"] and not req["push_pending"]
    assert re.fullmatch(r"[0-9a-f]{40}", req["artifacts"]["merge_commit"])
    assert gitops.rev(bare, TARGET) != gitops.rev(repo, TARGET)


def test_hand_set_push_settings_survive_saving_on_the_page(tmp_path):
    from orchestrator.config import Home
    from orchestrator.projects import save_project
    h = Home(tmp_path)
    path = save_project(h, "demo", {"repo": "r", "target_branch": "t"})
    path.write_text(path.read_text(encoding="utf-8") + "push: false\nremote: upstream\n", encoding="utf-8")
    save_project(h, "demo", {"repo": "r", "target_branch": "t2"})
    text = path.read_text(encoding="utf-8")
    assert "push: false" in text and "remote: upstream" in text and "target_branch: t2" in text
