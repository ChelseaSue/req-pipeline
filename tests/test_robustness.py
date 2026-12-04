"""Lesson 29: the background loop crashed on a Windows file-sharing clash and BUG-001 sat in 排队中 silently."""
import os
import threading
import time

import pytest

from orchestrator import store as store_mod
from orchestrator.__main__ import run_loop
from orchestrator.config import Home
from orchestrator.store import Store
from orchestrator.web import Backend


def make_store(tmp_path):
    return Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing semantics")
def test_save_waits_while_another_process_has_the_file_open(tmp_path):
    s = make_store(tmp_path)
    req = s.create(title="t", description="", acceptance_criteria=[], project="p", kind="bug")
    f = open(s.path(req["id"]), encoding="utf-8")            # like the web page reading it at that moment
    threading.Timer(0.3, f.close).start()
    t0 = time.monotonic()
    s.transition(req, "design_a", "orchestrator", "go")      # used to raise PermissionError (WinError 5)
    assert time.monotonic() - t0 >= 0.2 and s.load(req["id"])["status"] == "design_a"


def test_replace_is_retried_then_gives_up(tmp_path, monkeypatch):
    s = make_store(tmp_path)
    req = s.create(title="t", description="", acceptance_criteria=[], project="p")
    real, calls = os.replace, []

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(5, "拒绝访问")
        return real(a, b)
    monkeypatch.setattr(store_mod.os, "replace", flaky)
    s.transition(req, "design_a", "x", "")
    assert len(calls) == 3 and s.load(req["id"])["status"] == "design_a"
    monkeypatch.setattr(store_mod, "RETRY_S", 0.1)
    monkeypatch.setattr(store_mod.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(5, "x")))
    with pytest.raises(PermissionError):
        s.transition(req, "design_b", "x", "")
    assert not list((tmp_path / "requirements").glob("*.tmp"))  # no temp files left behind


class FlakyWf:
    def __init__(self, failures):
        self.failures, self.calls = failures, 0

    def tick(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise OSError("磁盘被占用")
        return None


def test_loop_survives_a_transient_error_but_not_a_persistent_one(tmp_path, monkeypatch):
    import orchestrator.__main__ as m
    monkeypatch.setattr(m, "TICK_RETRY_S", 0)
    out = []
    wf = FlakyWf(failures=2)
    run_loop(wf, tmp_path / "o.lock", tmp_path / "kick.flag", once=True, interval=0, out=out.append)
    assert wf.calls == 3 and sum("出错" in o for o in out) == 2
    with pytest.raises(OSError):
        run_loop(FlakyWf(failures=99), tmp_path / "o.lock", tmp_path / "kick.flag", once=True, interval=0, out=out.append)
    assert not (tmp_path / "o.lock").exists()                 # the lock is released even when it gives up


def test_page_says_when_nothing_processes_the_queue(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text("projects: {}\n", encoding="utf-8")
    kicks = []
    b = Backend(h, kick=lambda hh: kicks.append(1) or "已在后台启动编排程序")
    assert b.pipeline_stall() == ""                           # nothing waiting
    b.store().create(title="t", description="", acceptance_criteria=[], project="p", kind="bug")
    assert "BUG-001 在等待处理，但后台编排程序没有在运行" in b.pipeline_stall()
    h.runs.mkdir(parents=True, exist_ok=True)
    (h.runs / "loop-20261203-175706.log").write_text("Traceback ...\nPermissionError: [WinError 5] 拒绝访问。\n",
                                                     encoding="utf-8")
    assert "PermissionError: [WinError 5]" in b.pipeline_stall()
    (h.runs / "kick.flag").write_text("now", encoding="utf-8")   # just kicked: give the loop time to start
    assert b.pipeline_stall() == ""
    assert b.resume_pipeline() == "已在后台启动编排程序" and kicks == [1]


# ------------------------------------------------------------------ lesson 30: worktrees outside the working directory
def test_worktrees_default_outside_the_working_directory_and_validation(tmp_path, monkeypatch):
    from orchestrator import projects
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("REQ_PIPELINE_HOME", str(tmp_path / "home"))
    assert projects.default_worktree_root("my fw") == tmp_path / "local" / "req-pipeline" / "worktrees" / "my-fw"
    repo = tmp_path / "repo"
    repo.mkdir()
    base = {"repo": str(repo), "target_branch": "", "module_roots": ["src"]}
    inside_home = projects.validate_project({**base, "worktree_root": str(tmp_path / "home" / "worktrees" / "x")})
    assert any("不能放在工作目录里" in p for p in inside_home)
    assert any("不能放在仓库里面" in p for p in projects.validate_project({**base, "worktree_root": str(repo / "wt")}))
    ok = projects.validate_project({**base, "worktree_root": str(tmp_path / "local" / "wt")})
    assert not any("worktree" in p for p in ok)


def test_snapshots_are_removed_wherever_they_are(tmp_path):
    from orchestrator import gitops
    from tests.test_gitops import sh, write
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main"); sh(repo, "config", "user.name", "t"); sh(repo, "config", "user.email", "t@x.invalid")
    write(repo / "a.c", "x"); sh(repo, "add", "-A"); sh(repo, "commit", "-q", "-m", "a")
    head = gitops.rev(repo, "main")
    old = gitops.ensure_snapshot(repo, head, tmp_path / "old_root")
    gitops.remove_snapshots(repo, tmp_path / "new_root")      # worktree_root moved meanwhile
    assert not old.exists() and not any("_snapshot-" in w["worktree"] for w in gitops.worktrees(repo))


def test_live_activity_shows_the_latest_agent_actions(tmp_path, monkeypatch):
    h = Home(tmp_path / "home")
    h.root.mkdir()
    h.config.write_text("projects: {}\n", encoding="utf-8")
    b = Backend(h)
    req = b.store().create(title="t", description="", acceptance_criteria=[], project="p", kind="bug")
    b.store().transition(req, "design_a", "orchestrator", "go")
    h.runs.mkdir(parents=True, exist_ok=True)
    (h.runs / "loop-1.log").write_text(
        "18:09:25  BUG-001: new -> design_a\n"
        r"    18:15:51 agent1 Read C:\Users\u\AppData\Local\req-pipeline\worktrees\fw\_snapshot-7f6aaf688cef\Source\a.c"
        "\n"
        "    18:16:21 agent1 Glob .git*\n", encoding="utf-8")
    assert b.live_activity(req["id"]) == []                      # no loop holds the lock: nothing is running
    monkeypatch.setattr("orchestrator.lock.InstanceLock.holder", staticmethod(lambda path: 1234))
    assert b.live_activity(req["id"]) == [r"18:15:51 agent1 Read Source\a.c", "18:16:21 agent1 Glob .git*"]
