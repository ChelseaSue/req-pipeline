"""Whether a finished item is merged into the development branch is chosen when it is created, default no (user request
2026-12-16). Not merged: the development branch is never touched, the temporary branch is kept (squashed into one
commit, pushed when the project pushes) through acceptance and cleanup, and a reopened item goes on from it.
Also here: 编译与模块 is optional as a whole (module roots are recognised, the worktree root has a default)."""
import subprocess
from pathlib import Path

import pytest
import yaml

from orchestrator import gitops, housekeeping, projects
from orchestrator import webdata as wd
from orchestrator.config import Home, load_config
from orchestrator.executor import RealExecutor, removable_branches
from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Workflow
from orchestrator.notify import message
from orchestrator.store import Store, merges
from orchestrator.web import Backend
from tests.test_gitops import TARGET, Agents, cfg, commit_on, drive, edit_button, repo, sh, write  # noqa: F401
from tests.test_publish import with_remote
from tests.test_steps import code_edit, doc_edit, env, to_approval, uv_edit  # noqa: F401

V2, V3 = "int button(void) { return 2; }\n", "int button(void) { return 3; }\n"


def start(tmp_path, cfg, edits, merge=False):
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    wf = Workflow(store, RealExecutor(cfg, tmp_path / "runs", agent_steps=Agents(edits)), 3)
    rid = store.create(title="长按熄灭", description="", acceptance_criteria=[], project="demo", merge=merge)["id"]
    drive(wf)
    wf.approve(rid, "A")
    return store, wf, rid


def test_default_is_not_to_merge_and_older_items_are_merged(tmp_path):
    s = Store(tmp_path / "r", tmp_path / "e.jsonl")
    r = s.create(title="t", description="", acceptance_criteria=[], project="p")
    assert r["merge"] is False and not merges(r) and "不合并" in r["history"][0]["note"]
    assert merges(s.create(title="t", description="", acceptance_criteria=[], project="p", merge=True))
    del r["merge"]
    assert merges(r)                                        # submitted before the choice existed


def test_not_merged_keeps_the_branch_and_leaves_the_development_branch_alone(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    old = gitops.rev(repo, TARGET)
    store, wf, rid = start(tmp_path, cfg, [edit_button("SYNTAX_ERROR\n"), edit_button(V2)])
    while store.load(rid)["status"] != "merging":
        wf.tick()
    commit_on(repo, TARGET, "src/button/button.c", V3, "other dev")         # would conflict in a rebase: irrelevant here
    moved = gitops.rev(repo, TARGET)
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    feature, sha = req["feature_branch"], req["artifacts"]["delivered_commit"]
    assert gitops.rev(repo, TARGET) == moved and gitops.rev(bare, TARGET) == old      # neither merged nor pushed
    assert gitops.rev(repo, feature) == gitops.rev(bare, feature) == sha
    assert sh(repo, "rev-parse", f"{sha}^") == old                                     # one commit on the branch point
    assert sh(repo, "diff", "--name-only", old, sha) == "src/button/button.c"
    assert not Path(req["worktree"]).exists() and gitops.checked_out_at(repo, feature) is None
    assert "不合并进开发分支" in req["history"][-1]["note"] and "merge_commit" not in req["artifacts"]
    with pytest.raises(ActionError, match="没有合并"):
        wf.cancel(rid)
    wf.accept(rid)
    req = store.load(rid)
    assert req["status"] == "done" and f"临时分支 {feature} 保留" in req["history"][-1]["note"]
    assert gitops.branch_exists(repo, feature) and gitops.branch_exists(bare, feature)
    h = Home(tmp_path / "home"); h.runs.mkdir(parents=True)
    req.pop("branches_cleaned"); store.save(req)                                       # `req cleanup` leaves it too
    housekeeping.cleanup(h, cfg, store, RealExecutor(cfg, h.runs))
    assert gitops.branch_exists(repo, feature) and gitops.branch_exists(bare, feature)


def test_merged_deletes_the_branch(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = start(tmp_path, cfg, [edit_button(V2)], merge=True)
    drive(wf)
    wf.accept(rid)
    req = store.load(rid)
    assert "return 2" in sh(bare, "show", f"{TARGET}:src/button/button.c")
    assert not gitops.branch_exists(repo, req["feature_branch"]) and not gitops.branch_exists(bare, req["feature_branch"])


def test_unpushed_branch_is_pushed_again_and_kept(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = start(tmp_path, cfg, [edit_button(V2)])
    sh(repo, "remote", "set-url", "origin", str(tmp_path / "unreachable.git"))
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and req["push_pending"] and "未推送到远程" in req["history"][-1]["note"]
    wf.accept(rid)
    sh(repo, "remote", "set-url", "origin", str(bare))
    old = gitops.rev(bare, TARGET)
    assert "临时分支保留" in wf.repush(rid)
    req = store.load(rid)
    assert not req["push_pending"] and gitops.rev(bare, req["feature_branch"]) == req["artifacts"]["delivered_commit"]
    assert gitops.branch_exists(repo, req["feature_branch"]) and gitops.rev(bare, TARGET) == old


def reopened(tmp_path, cfg, edits):
    store, wf, rid = start(tmp_path, cfg, edits)
    drive(wf)
    first = store.load(rid)
    wf.reopen(rid, "短按也熄灭")
    return store, wf, rid, first


def test_reopened_goes_on_from_the_kept_branch(tmp_path, repo, cfg):
    store, wf, rid, first = reopened(tmp_path, cfg, [edit_button(V2), lambda wt: write(wt / "src/button/b2.c", "int b2;\n")])
    sha = first["artifacts"]["delivered_commit"]
    assert projects.start_point(store.load(rid), cfg["projects"]["demo"]) == (first["feature_branch"], first["feature_branch"])
    drive(wf)
    wf.approve(rid, "A")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert req["feature_branch"] != first["feature_branch"]
    assert sh(repo, "rev-parse", f"{req['artifacts']['delivered_commit']}^") == sha      # on top, not rewritten
    assert gitops.rev(repo, first["feature_branch"]) == sha                                # the first one is untouched
    assert removable_branches(req) == []


def test_cancelling_the_next_round_keeps_what_was_delivered(tmp_path, repo, cfg):
    store, wf, rid, first = reopened(tmp_path, cfg, [edit_button(V2)])
    drive(wf)
    wf.approve(rid, "A")
    second = store.load(rid)["feature_branch"]
    wf.cancel(rid)
    assert not gitops.branch_exists(repo, second)
    assert gitops.rev(repo, first["feature_branch"]) == first["artifacts"]["delivered_commit"]


def test_next_round_may_be_merged_with_the_earlier_work(tmp_path, repo, cfg):
    store, wf, rid, first = reopened(tmp_path, cfg, [edit_button(V2), lambda wt: write(wt / "src/button/b2.c", "int b2;\n")])
    wf.edit(rid, {"merge": True})
    commit_on(repo, TARGET, "notes.txt", "x\n", "other dev")
    drive(wf)
    wf.approve(rid, "A")
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert "return 2" in sh(repo, "show", f"{TARGET}:src/button/button.c") and gitops.exists_in(repo, TARGET, "src/button/b2.c")
    assert gitops.exists_in(repo, TARGET, "notes.txt")
    wf.accept(rid)
    assert not gitops.branch_exists(repo, first["feature_branch"])                         # its work is merged now


def test_a_branch_merged_by_hand_is_not_the_start_any_more(tmp_path, repo, cfg):
    store, wf, rid, first = reopened(tmp_path, cfg, [edit_button(V2)])
    p = cfg["projects"]["demo"]
    sh(repo, "branch", "-m", first["feature_branch"], "renamed")                           # the commit still exists
    assert projects.start_point(store.load(rid), p) == (first["artifacts"]["delivered_commit"], first["feature_branch"])
    sh(repo, "update-ref", f"refs/heads/{TARGET}", first["artifacts"]["delivered_commit"])
    assert projects.start_point(store.load(rid), p) == (TARGET, "")


def test_prompts_of_a_reopened_item_name_the_kept_branch(env, repo):
    h, cfg, store, wf, runner, rid = env
    req = store.load(rid); req["merge"] = False; store.save(req)
    runner.results.update({"doc_update": lambda wd: doc_edit(wd), "develop": lambda wd: code_edit(wd),
                           "unit_verify": lambda wd: uv_edit(wd)})
    to_approval(wf)
    wf.approve(rid, "B")
    to_approval(wf)
    first = store.load(rid)
    assert first["status"] == "pending_acceptance", first["block_reason"]
    wf.reopen(rid, "短按也熄灭")
    n = len(runner.calls)
    to_approval(wf)
    p = runner.calls[n]["prompt"]
    assert "上一轮已经完成（没有合并）" in p and first["feature_branch"] in p and "{{" not in p
    assert store.load(rid)["design"]["base_commit"] == first["artifacts"]["delivered_commit"]
    n = len(runner.calls)
    wf.approve(rid, "A"); wf.tick()
    assert f"从上一轮的临时分支 `{first['feature_branch']}`" in runner.calls[n]["prompt"]


# ------------------------------------------------------------------ what the pages and notifications say
def test_merge_info_and_labels():
    entry = {"target_branch": "develop"}
    r = {"id": "REQ-1", "status": "design_a", "merge": False, "history": []}
    assert wd.merge_info(r, entry) == {"temp": "", "temp_note": "审核通过后创建", "merge": False, "target": "develop",
                                       "source": "跟随工程设置"}
    r.update(status="merging", feature_branch="req-x", target_branch="develop")
    assert wd.status_text(r) == "整理与推送" and wd.stages(r)[5]["name"] == "整理分支"
    assert "不合并" in wd.stages(r)[5]["notes"]
    assert wd.merge_info({**r, "status": "done"}, entry)["temp_note"] == "已保留"
    merged = {**r, "merge": True}
    assert wd.status_text(merged) == "合并与推送" and wd.merge_info(merged, entry)["merge"] is True
    assert wd.merge_info({**merged, "status": "done", "branches_cleaned": "t"}, entry)["temp_note"] == "已删除"
    assert wd.merge_info({**r, "status": "cancelled"}, entry)["temp_note"] == "已删除"
    assert wd.merge_info({**r, "status": "cancelled", "feature_branch": None}, entry)["temp_note"] == "没有创建"


def test_notification_of_an_item_that_is_not_merged():
    req = {"id": "REQ-9", "title": "长按熄灭", "merge": False, "artifacts": {"delivered_commit": "abcdef123456"},
           "feature_branch": "req-x", "target_branch": "develop", "changed_modules": ["button"], "design": {}, "reviews": {}}
    m = message(req, "pending_acceptance", "")
    assert "已完成开发（未合并），待验收" in m and "临时分支 req-x（abcdef12）" in m and "已合并到" not in m


def test_changing_only_the_choice_does_not_start_over(tmp_path, monkeypatch):
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(tmp_path))
    h = Home(tmp_path)
    h.config.write_text(yaml.safe_dump({"projects": {"p": {"repo": str(tmp_path), "target_branch": "main"}}}), encoding="utf-8")
    b = Backend(h, kick=lambda home: "")
    values = {"description": "长按没反应", "expected": "熄灭", "severity": "一般 Major"}
    s = Store(h.requirements, h.events)
    from orchestrator.reqsheet import to_requirement
    rid = s.create(project="p", **to_requirement(values, b.fields("bug"), "标题", "bug"))["id"]
    wf = Workflow(s, FakeExecutor(), 3)
    wf.tick(); wf.tick()
    wf.pause(rid)
    title, shown = b.edit_values(rid)
    ok, msgs = b.update_item(rid, shown, title, merge=True)
    r = s.load(rid)
    assert ok, msgs
    assert merges(r) and not r["info_changed"] and "改为完成后合并进开发分支" in r["history"][-1]["note"]
    ok, _ = b.update_item(rid, {**shown, "expected": "两秒后熄灭"}, title, merge=False)
    r = s.load(rid)
    assert ok and not merges(r) and r["info_changed"]


# ------------------------------------------------------------------ 编译与模块: all optional
def test_module_roots_are_recognised_when_left_empty():
    d = projects.detect_module_roots
    assert d(["src/button/button.c", "Source/x/x.c"]) == ["src"]
    nested = ["01_VRM_APP/Source/Rte/Rte.c", "01_VRM_APP/Source/main.c", "02_FBL/app/boot/boot.c", "README.md",
              "01_VRM_APP/MCAL_Config/Mcal/Adc/src/Adc.c"]
    assert d(nested) == ["01_VRM_APP/Source", "02_FBL/app"]
    assert d(["main.c", "src/main.c", "a/src/main.c"]) == []


def test_project_without_the_optional_settings_is_valid_and_works(tmp_path, repo, cfg, monkeypatch):
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    entry = {"repo": str(repo), "target_branch": TARGET, "docs": {}, "module_roots": [], "worktree_root": ""}
    assert projects.validate_project(entry) == []
    h = Home(tmp_path / "home"); h.projects_dir.mkdir(parents=True); h.config.write_text("projects: {}\n", encoding="utf-8")
    projects.save_project(h, "demo", entry)
    loaded = load_config(h.config)["projects"]["demo"]
    assert loaded["worktree_root"] == projects.default_worktree_root("repo").as_posix()
    cfg["projects"]["demo"]["module_roots"] = []
    store, wf, rid = start(tmp_path, cfg, [edit_button(V2)])
    drive(wf)
    assert store.load(rid)["changed_modules"] == ["button"]


def test_output_folders_must_be_inside_the_repository_and_do_not_restart_items(repo, tmp_path):
    entry = {"repo": str(repo), "target_branch": TARGET}
    assert not projects.validate_project({**entry, "docs": {"swdd_dir": "文档/swdd"}, "unit_test": {"root": "ut"}})
    for bad in ("D:/out", "../out", "/abs", "."):
        assert any("SWDD 软件详设" in p for p in projects.validate_project({**entry, "docs": {"swdd_dir": bad}})), bad
        assert any("SWUV 软件单元验证" in p for p in projects.validate_project({**entry, "unit_test": {"root": bad}})), bad
    assert projects.fingerprint(entry) == projects.fingerprint({**entry, "unit_test": {"root": "ut", "deliverables": False}})
