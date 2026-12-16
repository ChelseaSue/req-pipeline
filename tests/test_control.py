"""Pause / continue / cancel (and editing a paused item), requested by the user after BUG-001 ran on the wrong branch.

Rules (user decisions):
- pause ends a running agent at once (no polling: the web page ends the process, the loop sees the exit);
  build / merge steps finish first;
- continue resumes where it stopped, unless the item's information or its project's settings changed while paused:
  then it starts over, with the same effect as cancel + resubmit;
- cancel ends it for good; while a pause / cancel is still being carried out, no other action is accepted.
"""
import os
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from orchestrator import control
from orchestrator.agents import STOPPED, AgentSpec, run_agent
from orchestrator.config import Home
from orchestrator.fake import FakeExecutor
from orchestrator.machine import ActionError, Outcome, Workflow
from orchestrator.store import Store
from orchestrator.web import Backend
from tests.test_gitops import repo  # noqa: F401  (fixture reuse)
from tests.test_web_backend import detected, home  # noqa: F401


# ------------------------------------------------------------------ agent layer: no polling, the exit wakes it up
def test_a_killed_agent_with_a_request_is_stopped_not_retried(tmp_path):
    runs, rid = tmp_path / "runs", "BUG-001"
    spec = AgentSpec(cli="codex", command=[sys.executable, "-c", "import time; time.sleep(60)"])

    def human():
        pid_file = runs / rid / "design_a.pid"
        for _ in range(100):                     # wait until the agent is running
            if pid_file.exists():
                break
            time.sleep(0.1)
        control.request(runs, rid, "pause")
        assert control.kill_running(runs, rid)
    threading.Thread(target=human, daemon=True).start()
    t0 = time.monotonic()
    res = run_agent("agent1", spec, "x", workdir=tmp_path, timeout_s=120, schema={"type": "object"},
                    log_base=runs / rid / "design_a", retries=2,
                    stop_requested=lambda: control.pending(runs, rid) is not None)
    assert res.error_kind == STOPPED and res.attempts == 1 and time.monotonic() - t0 < 30
    assert not (runs / rid / "design_a.pid").exists()           # removed when the agent ended


# ------------------------------------------------------------------ state machine
@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


def make(store, fp=None, script=None):
    ex = FakeExecutor(script)
    state = {"fp": "fp-1"}
    wf = Workflow(store, ex, 3, project_fp=fp or (lambda req: state["fp"]))
    return wf, ex, state


def new(store, title="t", kind="bug"):
    return store.create(title=title, description="d", acceptance_criteria=["c"], project="p", kind=kind)["id"]


def run_until_idle(wf):
    for _ in range(100):
        if wf.tick() is None:
            return


def st(store, rid):
    return store.load(rid)["status"]


def test_pause_queued_item_does_not_hold_the_pipeline_and_resumes_where_it_was(store):
    wf, ex, _ = make(store)
    a, b = new(store, "a"), new(store, "b")
    wf.pause(a)
    assert st(store, a) == "paused"
    run_until_idle(wf)                                         # b goes ahead
    assert st(store, b) == "pending_approval" and st(store, a) == "paused"
    assert wf.continue_(a) is False and st(store, a) == "new"
    store.transition(store.load(b), "rejected", "test", "")
    run_until_idle(wf)
    assert st(store, a) == "pending_approval"


def test_pause_in_a_step_resumes_at_that_step_and_redoes_it(store):
    wf, ex, _ = make(store)
    rid = new(store)
    wf.tick(); wf.tick()                                       # new -> design_a -> design_b
    wf.pause(rid)
    r = store.load(rid)
    assert r["paused_from"] == "design_b" and r["design"].get("A")
    wf.continue_(rid)
    note = (wf.tick(), store.load(rid)["history"][-1]["note"])
    assert st(store, rid) == "design_b" and "从 design_b 继续" in note[1]
    assert store.load(rid)["design"].get("A")                  # nothing was thrown away


def test_editing_or_changing_the_project_while_paused_starts_over(store):
    wf, ex, state = make(store)
    rid = new(store)
    run_until_idle(wf)
    wf.approve(rid, "A")
    wf.tick()                                                  # doc_update done -> develop
    wf.pause(rid)
    state["fp"] = "fp-2"                                       # e.g. the development branch changed
    assert wf.would_restart(store.load(rid)) is True
    assert wf.continue_(rid) is True
    r = store.load(rid)
    assert r["status"] == "new" and r["worktree"] is None and r["selected_proposal"] is None
    assert r["design"] == {"round": 2} and r["previous_rounds"] == [] and r["outputs"] == {}
    assert r["discarded_rounds"][0]["design"].get("A") and ex.abandoned == [rid]
    assert ("cleanup_snapshots", rid) in ex.events
    wf.tick()
    assert st(store, rid) == "design_a"

    rid2 = new(store, "b")
    wf2, _, _ = make(store, fp=lambda req: "same")
    store.transition(store.load(rid), "cancelled", "test", "")
    wf2.tick()                                                 # rid2 -> design_a
    wf2.pause(rid2)
    wf2.edit(rid2, {"description": "补充：只在低温下出现"}, [("log.txt", b"E 42")])
    r2 = store.load(rid2)
    assert r2["info_changed"] and r2["description"].startswith("补充") and r2["attachments"][0]["name"] == "log.txt"
    assert wf2.continue_(rid2) is True                         # info changed -> starts over


def test_request_during_a_step_discards_its_result(store, tmp_path):
    rid = new(store)
    runs = store.events_path.parent

    class Ex(FakeExecutor):
        def run_step(self, step, req):
            control.request(runs, req["id"], "pause")          # the human clicks while the step runs
            return Outcome("ok", {"summary": "x", "modules": [], "files": [], "proposal_md": "p",
                                  "doc_impact": {"srs": False, "sad": False, "reason": ""}})
    wf = Workflow(store, Ex(), 3)
    wf.tick(); wf.tick()
    r = store.load(rid)
    assert r["status"] == "paused" and r["paused_from"] == "design_a" and not r["design"].get("A")
    assert r["runs"][-1]["outcome"] == "stopped" and control.pending(runs, rid) is None


def test_cancel_cleans_up_and_cannot_continue(store):
    wf, ex, _ = make(store)
    rid = new(store)
    run_until_idle(wf)
    wf.approve(rid, "B")
    wf.cancel(rid, "不做了")
    assert st(store, rid) == "cancelled" and ex.abandoned == [rid]
    with pytest.raises(ActionError):
        wf.continue_(rid)
    with pytest.raises(ActionError):
        wf.pause(rid)


# ------------------------------------------------------------------ web backend: request vs direct, locking
@pytest.fixture
def backend(tmp_path, monkeypatch):
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text(yaml.safe_dump({"projects": {"p": {"repo": str(tmp_path / "repo"),
                                                           "worktree_root": str(tmp_path / "wt")}},
                                        "agents": {"agent1": {"cli": "claude"}}}), encoding="utf-8")
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(h.root))
    kicks = []
    b = Backend(h, kick=lambda hh: kicks.append(1) or "已在后台启动")
    b.kicks = kicks
    return b


def test_running_item_is_stopped_by_request_and_other_actions_are_locked(backend, monkeypatch):
    rid = backend.store().create(title="t", description="d", acceptance_criteria=["c"], project="p", kind="bug")["id"]
    backend.store().transition(backend.store().load(rid), "design_a", "orchestrator", "")
    killed = []
    monkeypatch.setattr(control, "kill_running", lambda runs, r: killed.append(r) or [1])
    monkeypatch.setattr(Backend, "loop_running", lambda self: True)
    msg = backend.control(rid, "pause")
    assert "正在暂停" in msg and killed == [rid] and backend.store().load(rid)["status"] == "design_a"
    for action in ("pause", "cancel", "continue"):             # locked until the loop has carried it out
        with pytest.raises(ActionError, match="正在暂停"):
            backend.control(rid, action)
    ok, msgs = backend.update_item(rid, {"description": "x", "expected": "y", "severity": "一般 Major"})
    assert not ok and "正在暂停" in msgs[0]
    monkeypatch.setattr(Backend, "loop_running", lambda self: False)   # the loop has gone: finish it here
    assert backend.pending_control(rid) is None and backend.store().load(rid)["status"] == "paused"


def test_idle_items_change_directly_and_continue_kicks(backend):
    rid = backend.store().create(title="t", description="d", acceptance_criteria=["c"], project="p", kind="bug")["id"]
    assert backend.control(rid, "pause") == "已暂停"
    ok, _ = backend.update_item(rid, {"description": "新的现象", "expected": "LED 熄灭", "severity": "严重 Critical"},
                                title="新标题")
    r = backend.store().load(rid)
    assert ok and r["title"] == "新标题" and r["attributes"]["severity"] == "严重 Critical" and r["info_changed"]
    msg = backend.control(rid, "continue")
    assert msg.startswith("信息已修改，从头开始") and backend.kicks == [1] and backend.store().load(rid)["status"] == "new"
    assert backend.control(rid, "cancel") == "已取消"
    with pytest.raises(ActionError):
        backend.control(rid, "continue")


# ------------------------------------------------------------------ the item's own project / development branch
def test_item_branch_precedence():
    from orchestrator.projects import item_branch
    p = {"target_branch": "main"}
    assert item_branch({}, p) == "main"
    assert item_branch({"dev_branch": "autotest"}, p) == "autotest"
    assert item_branch({"dev_branch": "autotest", "target_branch": "develop"}, p) == "develop"   # already working


def test_changed_branch_is_used_for_snapshot_and_worktree(tmp_path):
    from orchestrator import gitops
    from orchestrator.executor import RealExecutor
    from orchestrator.steps import AgentSteps
    from tests.test_gitops import TARGET, sh, write
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main"); sh(repo, "config", "user.name", "t"); sh(repo, "config", "user.email", "t@x.invalid")
    write(repo / "a.c", "1"); sh(repo, "add", "-A"); sh(repo, "commit", "-q", "-m", "one")
    sh(repo, "branch", "autotest")
    write(repo / "a.c", "2"); sh(repo, "commit", "-qam", "two (the fix is already on main)")
    cfg = {"projects": {"p": {"repo": str(repo), "target_branch": "main", "worktree_root": str(tmp_path / "wt"),
                              "module_roots": ["src"], "build": {}, "docs": {}}}, "agents": {"agent1": {"cli": "claude"}}}
    req = {"id": "BUG-001", "project": "p", "dev_branch": "autotest", "design": {"round": 1}}
    steps = AgentSteps(cfg, Home(tmp_path / "home"))
    snap = steps._snapshot(req)
    assert req["design"]["base_commit"] == gitops.rev(repo, "autotest") != gitops.rev(repo, "main")
    assert (snap / "a.c").read_text() == "1"
    assert "开发分支 `autotest`" in steps._context({**req, "title": "t", "description": "d", "acceptance_criteria": []})
    assert RealExecutor(cfg, tmp_path / "runs")._paths(req)[1] == "autotest"


def test_update_item_changes_branch_and_rejects_unknown_ones(backend, tmp_path):
    from tests.test_gitops import sh, write
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main"); sh(repo, "config", "user.name", "t"); sh(repo, "config", "user.email", "t@x.invalid")
    write(repo / "a.c", "1"); sh(repo, "add", "-A"); sh(repo, "commit", "-q", "-m", "one"); sh(repo, "branch", "autotest")
    rid = backend.store().create(title="t", description="d", acceptance_criteria=["c"], project="p", kind="bug")["id"]
    backend.control(rid, "pause")
    vals = {"description": "d", "expected": "e", "severity": "一般 Major"}
    assert backend.branch_choices("p") == {"": "跟随工程设置（未设置）", "autotest": "autotest", "main": "main"}
    ok, msgs = backend.update_item(rid, vals, dev_branch="nope")
    assert not ok and "没有本地分支 nope" in msgs[0]
    ok, _ = backend.update_item(rid, vals, dev_branch="autotest")
    r = backend.store().load(rid)
    assert ok and r["dev_branch"] == "autotest" and r["info_changed"]
    ok, msgs = backend.update_item(rid, vals, project="no-such-project")
    assert not ok and "请选择或登记一个工程" in msgs[0]
    assert backend.control(rid, "continue").startswith("信息已修改，从头开始")
    assert backend.store().load(rid)["dev_branch"] == "autotest"          # survives the restart


# ------------------------------------------------------------------ project settings changed (user rule): only
# 编译与模块 changed -> items carry on; anything else -> items in progress / paused start over
BASE = {"repo": "D:/r", "target_branch": "main", "worktree_root": "C:/wt", "build": {"command": "make"},
        "docs": {"srs": "docs/SRS.md", "sad": "", "swdd_dir": "docs/swdd"}, "module_roots": ["src"]}


def test_fingerprint_ignores_build_and_modules_but_not_the_rest():
    from orchestrator.projects import fingerprint
    fp = fingerprint(BASE)
    soft = {**BASE, "build": {"command": "iarbuild x.ewp -build Debug", "clean_command": "c", "timeout_s": 900},
            "module_roots": ["src/app", "src/drv"], "docs": {**BASE["docs"], "swdd_dir": "doc/swdd"},
            "worktree_root": "E:/wt", "unit_test": {"root": "ut"}}   # 编译与模块 and the two output folders
    assert fingerprint(soft) == fp
    same = {**BASE, "repo": r"D:\r" + "\\", "unit_test": {"root": "unit_test", "deliverables": False}, "name": "x"}
    assert fingerprint(same) == fp                              # saving the page unchanged is no change
    for change in ({"target_branch": "autotest"}, {"repo": "D:/other"},
                   {"docs": {**BASE["docs"], "srs": "docs/SRS_v2.md"}}, {"docs": {**BASE["docs"], "commit": "abc"}},
                   {"unit_test": {"root": "unit_test", "deliverables": True}}):
        assert fingerprint({**BASE, **change}) != fp, change


def test_paused_item_resumes_after_a_build_change_and_starts_over_after_a_branch_change(store):
    from orchestrator.projects import fingerprint
    cfg = {"p": dict(BASE)}
    wf, _, _ = make(store, fp=lambda req: fingerprint(cfg["p"]))
    rid = new(store)
    wf.tick(); wf.tick()                                        # design_a done -> design_b
    wf.pause(rid)
    cfg["p"] = {**BASE, "build": {"command": "iarbuild"}, "module_roots": ["src/app"]}
    assert wf.would_restart(store.load(rid)) is False
    cfg["p"] = {**cfg["p"], "target_branch": "autotest"}
    assert wf.would_restart(store.load(rid)) is True


def test_item_in_progress_starts_over_when_settings_change_between_steps(store):
    from orchestrator.projects import fingerprint
    cfg = {"p": dict(BASE)}
    wf, _, _ = make(store, fp=lambda req: fingerprint(cfg["p"]))
    rid = new(store)
    wf.tick(); wf.tick()                                        # -> design_a, design_a done -> design_b
    assert store.load(rid)["design"].get("A")
    cfg["p"]["build"] = {"command": "iarbuild"}                 # 编译与模块: carries on
    wf.tick()
    assert st(store, rid) == "review_a"
    cfg["p"]["target_branch"] = "autotest"                      # e.g. projects.yaml edited by hand
    wf.tick()
    r = store.load(rid)
    assert r["status"] == "new" and r["design"] == {"round": 2} and r["discarded_rounds"][0]["design"].get("A")
    assert "工程设置已修改，从头开始" in r["history"][-1]["note"]
    wf.tick()
    assert st(store, rid) == "design_a" and store.load(rid)["project_fp"] == fingerprint(cfg["p"])


def test_restart_request_during_a_step_and_not_after_a_finished_merge(store):
    runs = store.events_path.parent

    class Ex(FakeExecutor):
        when = "design_b"

        def run_step(self, step, req):
            if step == self.when:
                control.request(runs, req["id"], "restart", "项目信息已修改")
            return super().run_step(step, req)
    ex = Ex()
    wf = Workflow(store, ex, 3)
    rid = new(store)
    wf.tick(); wf.tick(); wf.tick()                             # design_b runs, the page asks for a restart
    r = store.load(rid)
    assert r["status"] == "new" and not r["design"].get("A") and r["runs"][-1]["outcome"] == "stopped"
    assert control.pending(runs, rid) is None
    ex.when = "merging"                                         # requested while merging: the merge stands
    run_until_idle(wf)
    wf.approve(rid, "A")
    run_until_idle(wf)
    assert st(store, rid) == "pending_acceptance" and control.pending(runs, rid) is None


def test_saving_project_info_restarts_items_in_progress_only_when_more_than_build_changed(repo, home):
    h = home
    kicks = []
    b = Backend(h, kick=lambda hh: kicks.append(1) or "已在后台启动")
    entry = detected(repo, h)
    assert b.save_project_info(entry)[1] == []
    s = b.store()
    mk = lambda t: s.create(title=t, description="d", acceptance_criteria=["c"], project="demo", kind="bug")["id"]
    busy, held, waiting = mk("busy"), mk("held"), mk("waiting")
    r = s.load(busy); r["design"]["A"] = {"summary": "旧方案"}; s.transition(r, "pending_approval", "test", "")
    b.workflow().pause(held)

    # the page re-saves what it shows: unchanged -> nothing happens
    v = b.project_view(str(repo))
    shown = {"name": "demo", "repo": v["repo"], "target_branch": v["target_branch"], "worktree_root": v["worktree_root"],
             "build": v["build"], "docs": {"srs": v["docs"]["srs"]["value"], "sad": v["docs"]["sad"]["value"],
                                           "swdd_dir": v["swdd_dir"]},
             "module_roots": v["module_roots"], "unit_test": v.get("unit_test") or {"root": "unit_test", "deliverables": False}}
    assert b.restart_preview(shown) == {"restart": [], "paused": []}

    soft = {**shown, "build": {"command": "make -j8", "clean_command": "make clean", "timeout_s": 600},
            "module_roots": ["src"], "docs": {**shown["docs"], "swdd_dir": "doc/swdd"}}
    assert b.restart_preview(soft) == {"restart": [], "paused": []}
    assert b.save_project_info(soft)[1] == [] and b.restart_notes == []
    assert s.load(busy)["status"] == "pending_approval" and kicks == []

    hard = {**soft, "target_branch": "main"}
    pv = b.restart_preview(hard)
    assert [x.split()[0] for x in pv["restart"]] == [busy] and [x.split()[0] for x in pv["paused"]] == [held]
    assert b.save_project_info(hard)[1] == []
    r = s.load(busy)
    assert r["status"] == "new" and r["design"] == {"round": 2} and kicks == [1]
    assert any(busy in n and "从头开始" in n for n in b.restart_notes) and any(held in n for n in b.restart_notes)
    assert s.load(held)["status"] == "paused" and s.load(waiting)["status"] == "new"
    assert b.workflow().would_restart(s.load(held)) is True      # continue will start it over
