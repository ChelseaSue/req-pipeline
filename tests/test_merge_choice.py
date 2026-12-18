"""Whether a finished item is merged into the development branch is decided at 验收通过 (user rule 2026-12-17, lesson 62;
from 2026-12-16 it was chosen when the item was created). Before acceptance the development branch is never touched:
the temporary branch is squashed into one commit and pushed. Accepted without merging: the branch is kept through
cleanup, and a reopened item goes on from it. Accepted with merging: the merging step runs then (sync, rebase, rebuild,
--no-ff merge, push), the item is closed and its temporary branches deleted; a conflict goes to develop and back to
待验收. Items created earlier with 合并 chosen are merged before acceptance, as they were.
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
    assert r["merge"] is False and not merges(r) and r["history"][0]["note"] == "需求录入"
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
    assert "验收时决定是否合并" in req["history"][-1]["note"] and "merge_commit" not in req["artifacts"]
    with pytest.raises(ActionError, match="验收时决定是否合并"):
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


def test_next_round_is_merged_with_the_earlier_work(tmp_path, repo, cfg):
    store, wf, rid, first = reopened(tmp_path, cfg, [edit_button(V2), lambda wt: write(wt / "src/button/b2.c", "int b2;\n")])
    commit_on(repo, TARGET, "notes.txt", "x\n", "other dev")
    drive(wf)
    wf.approve(rid, "A")
    drive(wf)
    assert store.load(rid)["status"] == "pending_acceptance"
    wf.accept(rid, merge=True)
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "done", req["block_reason"]
    assert "return 2" in sh(repo, "show", f"{TARGET}:src/button/button.c") and gitops.exists_in(repo, TARGET, "src/button/b2.c")
    assert gitops.exists_in(repo, TARGET, "notes.txt")
    assert not gitops.branch_exists(repo, first["feature_branch"])                         # its work is merged now
    assert not gitops.branch_exists(repo, req["feature_branch"])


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
    assert wd.merge_info(r, entry) == {"temp": "", "temp_note": "审核通过后创建", "merge": False, "decision": "验收时决定",
                                       "target": "develop", "source": "跟随工程设置"}
    r.update(status="merging", feature_branch="req-x", target_branch="develop")
    assert wd.status_text(r) == "整理与推送" and wd.stages(r)[5]["name"] == "整理推送"
    assert wd.stages(r)[5]["notes"] == ["验收时决定是否合并"]
    acc = wd.merge_info({**r, "status": "pending_acceptance"}, entry)
    assert acc["temp_note"] == "已推送，验收时决定是否合并" and acc["decision"] == "验收时决定"
    done = wd.merge_info({**r, "status": "done"}, entry)
    assert done["temp_note"] == "已保留" and done["decision"] == "不合并"
    assert wd.stages({**r, "status": "done"})[5]["notes"] == ["没有合并"]
    merged = {**r, "merge": True}
    assert wd.status_text(merged) == "合并与推送" and wd.merge_info(merged, entry)["merge"] is True
    assert wd.merge_info({**merged, "status": "done", "branches_cleaned": "t"}, entry)["temp_note"] == "已删除"
    assert wd.merge_info({**r, "status": "cancelled"}, entry)["temp_note"] == "已删除"
    assert wd.merge_info({**r, "status": "cancelled", "feature_branch": None}, entry)["temp_note"] == "没有创建"


def test_notification_of_an_item_that_is_not_merged():
    req = {"id": "REQ-9", "title": "长按熄灭", "merge": False, "artifacts": {"delivered_commit": "abcdef123456"},
           "feature_branch": "req-x", "target_branch": "develop", "changed_modules": ["button"], "design": {}, "reviews": {}}
    m = message(req, "pending_acceptance", "")
    assert "已完成开发，待验收（验收时决定是否合并）" in m and "临时分支 req-x（abcdef12）" in m and "已合并到" not in m


# ------------------------------------------------------------------ merging at acceptance (lesson 62)
def to_acceptance(tmp_path, cfg, edits):
    store, wf, rid = start(tmp_path, cfg, edits)
    drive(wf)
    assert store.load(rid)["status"] == "pending_acceptance", store.load(rid)["block_reason"]
    return store, wf, rid


def test_accepted_with_merging_merges_then_closes_and_deletes_the_branches(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = to_acceptance(tmp_path, cfg, [edit_button(V2)])
    feature = store.load(rid)["feature_branch"]
    assert gitops.branch_exists(bare, feature)                                 # pushed before acceptance
    commit_on(repo, TARGET, "notes.txt", "x\n", "other dev")                  # the development branch moved meanwhile
    sh(repo, "push", "-q", "origin", TARGET)
    wf.accept(rid, "可以", merge=True)
    req = store.load(rid)
    assert req["status"] == "merging" and req["merge"] and req["merge_at_accept"]
    assert Path(req["worktree"]).is_dir() and req["artifacts"]["kept"]["commit"]
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "done", req["block_reason"]
    assert "任务关闭" in req["history"][-1]["note"] and "已删除临时分支" in req["history"][-1]["note"]
    merge = req["artifacts"]["merge_commit"]
    assert gitops.rev(bare, TARGET) == gitops.rev(repo, TARGET) == merge
    assert "return 2" in sh(repo, "show", f"{TARGET}:src/button/button.c") and gitops.exists_in(repo, TARGET, "notes.txt")
    assert sh(repo, "rev-list", "--count", f"{merge}^1..{merge}^2") == "1"     # one commit, rebased on the new tip
    assert not gitops.branch_exists(repo, feature) and not gitops.branch_exists(bare, feature)
    assert not Path(req["worktree"]).exists() and "merge_at_accept" not in req
    assert any(s["name"] == "合并" for s in wd.stages(req))


def test_accepted_without_merging_leaves_the_development_branch(tmp_path, repo, cfg):
    store, wf, rid = to_acceptance(tmp_path, cfg, [edit_button(V2)])
    old = gitops.rev(repo, TARGET)
    wf.accept(rid)
    req = store.load(rid)
    assert req["status"] == "done" and not merges(req) and gitops.rev(repo, TARGET) == old
    assert gitops.branch_exists(repo, req["feature_branch"])


def test_a_conflict_at_the_merge_goes_to_develop_and_back_to_acceptance(tmp_path, repo, cfg):
    def resolve(wt):                     # what the develop agent does on a conflict: merge the target in, fix, commit
        gitops.git(wt, "merge", TARGET, check=False)
        write(wt / "src" / "button" / "button.c", "int button(void) { return 23; }\n")

    store, wf, rid = to_acceptance(tmp_path, cfg, [edit_button(V2), resolve])
    commit_on(repo, TARGET, "src/button/button.c", V3, "other dev")
    wf.accept(rid, merge=True)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["feedback"]["kind"] == "conflict" and "merge_at_accept" not in req
    assert "合并后回到待验收" in req["history"][-1]["note"]
    drive(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]          # merged, a person confirms again
    assert merges(req) and "return 23" in sh(repo, "show", f"{TARGET}:src/button/button.c")
    wf.accept(rid)
    assert store.load(rid)["status"] == "done"


def test_merging_at_acceptance_waits_for_a_running_item(tmp_path):
    s = Store(tmp_path / "r", tmp_path / "e.jsonl")
    ex = FakeExecutor()
    wf = Workflow(s, ex, 3)
    a = s.create(title="a", description="", acceptance_criteria=[], project="p")["id"]
    b = s.create(title="b", description="", acceptance_criteria=[], project="p")["id"]
    while s.load(a)["status"] != "pending_approval":
        wf.tick()
    wf.approve(a, "A")
    while s.load(a)["status"] != "pending_acceptance":
        wf.tick()
    while s.load(b)["status"] != "design_b":                                   # b is running now
        wf.tick()
    wf.accept(a, merge=True)
    r = s.load(a)
    assert r["status"] == "new" and r["resume_to"] == "merging" and ("prepare_merge", a) in ex.events
    while s.load(b)["status"] != "pending_approval":
        wf.tick()
    wf.tick()
    assert s.load(a)["status"] == "merging"
    wf.tick()
    assert s.load(a)["status"] == "done" and ("after_accept", a) in ex.events


def test_the_kept_branch_is_fetched_when_only_the_remote_has_it(tmp_path, repo, cfg):
    bare = with_remote(tmp_path, repo)
    store, wf, rid = to_acceptance(tmp_path, cfg, [edit_button(V2)])
    feature = store.load(rid)["feature_branch"]
    sh(repo, "branch", "-D", feature)
    wf.accept(rid, merge=True)
    drive(wf)
    assert store.load(rid)["status"] == "done" and "return 2" in sh(bare, "show", f"{TARGET}:src/button/button.c")


def test_nothing_changes_when_the_merge_cannot_start(tmp_path, repo, cfg):
    store, wf, rid = to_acceptance(tmp_path, cfg, [edit_button(V2)])
    sh(repo, "branch", "-D", store.load(rid)["feature_branch"])                # no remote either
    with pytest.raises(ActionError, match="找不到临时分支"):
        wf.accept(rid, merge=True)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance" and not merges(req) and "merge_at_accept" not in req


def test_the_page_offers_both_choices_and_creation_has_none(tmp_path, monkeypatch):
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(tmp_path))
    h = Home(tmp_path)
    h.config.write_text(yaml.safe_dump({"projects": {"p": {"repo": str(tmp_path), "target_branch": "main"}}}), encoding="utf-8")
    import inspect
    assert "merge" not in inspect.signature(Backend.submit).parameters
    assert "merge" not in inspect.signature(Backend.import_rows).parameters
    assert "merge" not in inspect.signature(Backend.update_item).parameters
    s = Store(h.requirements, h.events)
    rid = s.create(title="t", description="", acceptance_criteria=[], project="p")["id"]
    wf = Workflow(s, FakeExecutor(), 3)
    while s.load(rid)["status"] != "pending_approval":
        wf.tick()
    wf.approve(rid, "A")
    while s.load(rid)["status"] != "pending_acceptance":
        wf.tick()
    b = Backend(h, kick=lambda home: "")
    b.workflow = lambda: wf
    assert "临时分支保留" in b.decide(rid, "accept")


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
