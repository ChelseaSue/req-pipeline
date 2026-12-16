"""Cleanup after finished items (user request 2026-12-14): temporary branches go at 验收通过 (locally and on the remote),
design snapshots whenever nobody designs, build output a task left next to its worktree, old step logs; `req cleanup`
applies the same rules to what earlier items left behind."""
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from orchestrator import gitops, housekeeping
from orchestrator.config import Home
from orchestrator.executor import RealExecutor
from orchestrator.fake import FakeExecutor
from orchestrator.machine import Workflow
from orchestrator.store import Store
from tests.test_gitops import TARGET, cfg, drive, edit_button, repo, setup, sh, write  # noqa: F401
from tests.test_publish import to_merging, with_remote


def test_accept_deletes_the_temporary_branch_locally_and_on_the_remote(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    feature = req["feature_branch"]
    assert req["status"] == "pending_acceptance" and gitops.branch_exists(bare, feature)
    wf.accept(rid, "台架验过")
    req = store.load(rid)
    assert req["status"] == "done" and req["branches_cleaned"]
    assert not gitops.branch_exists(bare, feature) and not gitops.branch_exists(repo, feature)
    assert gitops.rev(bare, TARGET) == req["artifacts"]["merge_commit"]           # the merge itself stays
    assert f"已删除临时分支 {feature}（含 origin 上的）" in req["history"][-1]["note"]


def test_accepted_while_unpushed_cleans_up_after_the_repush(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    to_merging(wf, store, rid)
    sh(repo, "remote", "set-url", "origin", str(tmp_path / "unreachable.git"))
    drive(wf)
    wf.accept(rid)
    req = store.load(rid)
    feature = req["feature_branch"]
    assert req["status"] == "done" and req["push_pending"] and gitops.branch_exists(repo, feature)
    assert "临时分支保留，重新推送成功后删除" in req["history"][-1]["note"] and "branches_cleaned" not in req
    sh(repo, "remote", "set-url", "origin", str(bare))
    wf.repush(rid)
    req = store.load(rid)
    assert not req["push_pending"] and req["branches_cleaned"]
    assert gitops.rev(bare, TARGET) == req["artifacts"]["merge_commit"]
    assert not gitops.branch_exists(bare, feature) and not gitops.branch_exists(repo, feature)   # never pushed now


def test_build_output_next_to_the_worktree_is_removed(tmp_path, repo, cfg):
    root = tmp_path / "wt"
    root.mkdir()
    (root / "keep_me.txt").write_text("there before", encoding="utf-8")
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    (root / "_build").mkdir(exist_ok=True)
    (root / "03_VRM_Output").mkdir()                       # a postbuild script wrote ../03_VRM_Output
    (root / "03_VRM_Output" / "app.hex").write_text("x", encoding="utf-8")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance"
    assert not (root / "03_VRM_Output").exists() and (root / "_build").exists() and (root / "keep_me.txt").exists()
    assert "已清理工作目录外的编译输出：03_VRM_Output" in req["history"][-1]["note"]


def test_snapshots_stay_while_another_item_of_the_project_designs(tmp_path):
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    ex = FakeExecutor()
    wf = Workflow(store, ex, 3)
    r1 = store.create(title="一", description="", acceptance_criteria=[], project="p", merge=True)["id"]
    r2 = store.create(title="二", description="", acceptance_criteria=[], project="p", merge=True)["id"]
    while store.load(r1)["status"] != "pending_approval":
        wf.tick()
    while store.load(r2)["status"] != "design_b":
        wf.tick()
    wf.approve(r1, "A")                                      # r2 reads the snapshot right now: it stays
    assert store.load(r1)["status"] == "new" and ("cleanup_snapshots", r1) not in ex.events
    while store.load(r2)["status"] != "pending_approval":
        wf.tick()
    wf.reject(r2, "不做")                                    # nobody designs any more
    assert ("cleanup_snapshots", r2) in ex.events


def _home(tmp_path):
    h = Home(tmp_path / "home")
    h.runs.mkdir(parents=True)
    h.requirements.mkdir(parents=True)
    return h


def test_old_logs_are_pruned(tmp_path):
    h = _home(tmp_path)
    store = Store(h.requirements, h.events)
    old = store.create(title="旧", description="", acceptance_criteria=[], project="p", merge=True)
    store.transition(old, "cancelled", "human", "取消")
    old = store.load(old["id"])
    old["history"][-1]["time"] = (datetime.now().astimezone() - timedelta(days=100)).isoformat(timespec="seconds")
    store.save(old)
    new = store.create(title="新", description="", acceptance_criteria=[], project="p", merge=True)
    store.transition(new, "cancelled", "human", "取消")
    running = store.create(title="进行中", description="", acceptance_criteria=[], project="p", merge=True)
    for r in (old, new, running):
        (h.runs / r["id"]).mkdir()
        (h.runs / r["id"] / "design_a.r1.jsonl").write_text("{}", encoding="utf-8")
    loop_old, loop_new = h.runs / "loop-20260801-000000.log", h.runs / "loop-20261214-000000.log"
    loop_old.write_text("x", encoding="utf-8"); loop_new.write_text("x", encoding="utf-8")
    t = time.time() - 100 * 86400
    os.utime(loop_old, (t, t))
    assert housekeeping.prune_logs(h, store, 0) == []                                      # 0: keep
    listed = housekeeping.prune_logs(h, store, 90, dry_run=True)
    assert len(listed) == 2 and (h.runs / old["id"]).exists()
    housekeeping.prune_logs(h, store, 90)
    assert not (h.runs / old["id"]).exists() and store.load(old["id"])["logs_pruned_at"]
    assert (h.runs / new["id"]).exists() and (h.runs / running["id"]).exists()
    assert not loop_old.exists() and loop_new.exists()
    assert housekeeping.log_retention_days({}) == 90 and housekeeping.log_retention_days({"log_retention_days": 0}) == 0


def test_cleanup_command_handles_what_earlier_items_left(tmp_path, repo, cfg):
    """BUG-001 style: accepted before the cleanup rules, its temporary branch is still on the remote; a stray
    03_VRM_Output lies under worktree_root."""
    bare = with_remote(tmp_path, repo)
    store, wf, rid = setup(tmp_path, cfg, [edit_button("int button(void) { return 2; }\n")])
    drive(wf)
    req = store.load(rid)
    feature = req["feature_branch"]
    store.transition(req, "done", "human", "（旧版本）验收通过")                          # no cleanup back then
    root = tmp_path / "wt"
    (root / "03_VRM_Output").mkdir(parents=True)
    h = Home(tmp_path)
    ex = RealExecutor(cfg, tmp_path / "runs")
    dry = housekeeping.cleanup(h, cfg, store, ex, dry_run=True)
    assert any(f"删除临时分支 {feature}" in x for x in dry) and any("03_VRM_Output" in x for x in dry)
    assert gitops.branch_exists(bare, feature) and (root / "03_VRM_Output").exists()        # dry run changes nothing
    done = housekeeping.cleanup(h, cfg, store, ex)
    assert not gitops.branch_exists(bare, feature) and not (root / "03_VRM_Output").exists()
    assert store.load(rid)["branches_cleaned"] and any("已删除临时分支" in x for x in done)
    assert housekeeping.cleanup(h, cfg, store, ex) == []                                    # nothing left
