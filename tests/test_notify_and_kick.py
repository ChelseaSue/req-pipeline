"""Step 5.5: notifications, store listeners, background start (kick) and its handshake with the run loop."""
import os

import pytest
import subprocess
import sys
from pathlib import Path

from orchestrator.__main__ import run_loop
from orchestrator.lock import InstanceLock
from orchestrator.notify import Notifier, message, payload
from orchestrator.store import Store

ROOT = Path(__file__).resolve().parent.parent


def req_doc(**over):
    r = {"id": "REQ-009", "title": "长按熄灭", "status": "x", "design": {
            "A": {"summary": "方案甲摘要"}, "B": {"summary": "方案乙摘要"}},
         "reviews": {"by_agent1": {"recommend": "A", "totals": {"A": 41, "B": 32}},
                     "by_agent2": {"recommend": "B", "totals": {"A": 30, "B": 40}}},
         "block_reason": "", "artifacts": {}, "target_branch": "develop/v0.1", "changed_modules": ["button"]}
    r.update(over)
    return r


# ------------------------------------------------------------------ messages
def test_messages_tell_the_human_what_to_do():
    m = message(req_doc(), "pending_approval", "")
    assert m.startswith("[req-pipeline] REQ-009 长按熄灭：待审核")
    assert "方案 A：方案甲摘要" in m and "agent1 推荐 A（A 41 / B 32）" in m and "REQ-009 选 A" in m
    m = message(req_doc(block_reason="develop 超时：no result"), "blocked", "")
    assert "需要人工处理" in m and "develop 超时" in m
    m = message(req_doc(artifacts={"merge_commit": "abcdef123456"}), "done", "")
    assert "已合并到 develop/v0.1（abcdef12）" in m and "button" in m


def test_payload_formats():
    r = req_doc()
    assert payload("wecom", "t", r, "done") == {"msgtype": "text", "text": {"content": "t"}}
    assert payload("dingtalk", "t", r, "done")["text"]["content"] == "t"
    assert payload("feishu", "t", r, "done") == {"msg_type": "text", "content": {"text": "t"}}
    assert payload("generic", "t", r, "done") == {"id": "REQ-009", "title": "长按熄灭", "status": "done", "text": "t"}


# ------------------------------------------------------------------ notifier
def test_notifier_filters_events_and_logs(tmp_path):
    sent = []
    n = Notifier({"webhook": "https://hook", "kind": "feishu"}, tmp_path / "notify.log",
                 post=lambda url, body, t: sent.append((url, body)) or "HTTP 200 ok", background=False)
    n(req_doc(), "review_b", "pending_approval", "")
    n(req_doc(), "develop", "build_check", "")                # not an event
    assert len(sent) == 1 and sent[0][0] == "https://hook" and "待审核" in sent[0][1]["content"]["text"]
    assert "REQ-009 -> pending_approval: HTTP 200 ok" in (tmp_path / "notify.log").read_text(encoding="utf-8")


def test_notifier_off_without_webhook_and_survives_failures(tmp_path):
    assert not Notifier({"webhook": ""}, tmp_path / "n.log").enabled
    assert not Notifier(None, tmp_path / "n.log").enabled

    def boom(url, body, t):
        raise OSError("network down")
    n = Notifier({"webhook": "https://hook"}, tmp_path / "n.log", post=boom, background=False)
    n(req_doc(), "x", "blocked", "")                          # must not raise
    assert "FAILED OSError: network down" in (tmp_path / "n.log").read_text(encoding="utf-8")


def test_store_listeners_called_and_isolated(tmp_path):
    seen = []

    def bad(*a):
        raise RuntimeError("listener bug")
    store = Store(tmp_path / "r", tmp_path / "e.jsonl", listeners=[bad, lambda req, f, t, n: seen.append((f, t))])
    req = store.create(title="t", description="", acceptance_criteria=[], project="p")
    store.transition(req, "design_a", "orchestrator", "go")
    assert seen == [("new", "design_a")] and store.load(req["id"])["status"] == "design_a"


# ------------------------------------------------------------------ run loop / kick handshake
class Wf:
    def __init__(self, script, flag, flag_on_call):
        self.script, self.flag, self.flag_on_call, self.calls = list(script), flag, flag_on_call, 0

    def tick(self):
        self.calls += 1
        if self.calls == self.flag_on_call:
            self.flag.write_text("kick")          # kick arrives while this loop is about to finish
        return self.script.pop(0) if self.script else None


def test_run_once_takes_another_pass_when_kicked_while_finishing(tmp_path):
    flag, lock = tmp_path / "kick.flag", tmp_path / "o.lock"
    flag.write_text("stale")                      # removed when the loop starts
    out = []
    wf = Wf(["a", None, "b", None], flag, flag_on_call=2)
    run_loop(wf, lock, flag, once=True, interval=0, out=out.append)
    assert [o.split()[-1] for o in out] == ["a", "b"] and wf.calls == 4
    assert not flag.exists() and not lock.exists()


def test_run_once_returns_when_idle(tmp_path):
    flag, lock = tmp_path / "kick.flag", tmp_path / "o.lock"
    wf = Wf([None], flag, flag_on_call=0)
    run_loop(wf, lock, flag, once=True, interval=0)
    assert wf.calls == 1


def test_kick_does_not_start_a_second_loop(tmp_path):
    home = tmp_path / "home"
    (home / "runs").mkdir(parents=True)
    (home / "runs" / "orchestrator.lock").write_text(str(os.getpid()))   # a live process holds the lock
    p = subprocess.run([sys.executable, str(ROOT / "req.py"), "--home", str(home), "kick"],
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0 and "已经在运行" in p.stdout
    assert (home / "runs" / "kick.flag").exists()
    assert not list((home / "runs").glob("loop-*.log"))
    assert InstanceLock.holder(home / "runs" / "orchestrator.lock") == os.getpid()


def test_runs_without_a_console_like_the_desktop_shortcut(tmp_path, monkeypatch):
    """Lesson (6a): pythonw has sys.stdout = sys.stderr = None; the entry point used to crash silently."""
    from orchestrator.__main__ import main
    import yaml
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text(yaml.safe_dump({"projects": {}}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["orchestrator", "--home", str(home), "list"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    try:
        main()
    finally:
        log_stream = sys.stdout
        monkeypatch.undo()
        if log_stream is not None:
            log_stream.close()
    log = (home / "runs" / "desktop.log").read_text(encoding="utf-8")
    assert f"--home {home} list" in log


@pytest.mark.skipif(os.name != "nt", reason="Windows console behaviour")
def test_background_processes_get_no_console_window(tmp_path):
    """Lesson 18: DETACHED_PROCESS + the venv's python.exe redirector opened a visible console for the real interpreter."""
    from orchestrator.launcher import spawn_detached
    out = tmp_path / "probe.txt"
    probe = ("import ctypes,sys; open(sys.argv[1],'w').write(str(ctypes.windll.kernel32.GetConsoleWindow()))")
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    py = str(venv_py) if venv_py.exists() else sys.executable
    proc = spawn_detached([py, "-c", probe, str(out)], tmp_path / "probe.log", dict(os.environ))
    proc.wait(timeout=30)
    assert out.read_text() == "0"                       # no console window at all


def test_app_window_is_sized_in_real_pixels():
    """The workbench window: 2200 x 1500 real pixels, centred. Edge takes DIPs, so at 175 % it gets 1257 x 857;
    a smaller screen caps it at 92 %; without screen information the plain size is passed."""
    from orchestrator.launcher import APP_WINDOW_PX, window_args
    assert APP_WINDOW_PX == (2200, 1500)
    assert window_args((2200, 1500), 1.75, (3200, 2000)) == ["--window-size=1257,857", "--window-position=286,143"]
    assert window_args((2200, 1500), 1.0, (1920, 1080)) == ["--window-size=1766,993", "--window-position=77,44"]
    assert window_args((2200, 1500), 1.0, None) == ["--window-size=2200,1500"]


def test_app_window_is_placed_while_still_hidden(monkeypatch):
    """Edge, when already running, ignores --window-size and opens the app window at a size of its own: the window
    is caught as soon as it exists (still hidden, no title yet) and placed then, not after its page title appeared
    (that made it visibly jump). Other Edge windows are left alone; a window Edge moves back is put in place again."""
    from orchestrator import launcher
    assert launcher._target((2200, 1500), (3200, 2000)) == (500, 250, 2200, 1500)
    assert launcher._target((2200, 1500), (1920, 1080)) == (77, 43, 1766, 993)
    assert launcher._is_workbench("") and launcher._is_workbench("127.0.0.1_/")
    assert launcher._is_workbench("任务列表 · 软件研发工作台") and not launcher._is_workbench("新标签页 - Microsoft Edge")
    assert launcher._is_workbench("任务列表 · 软件开发工作台")            # a page of a server still on the old name
    assert "软件开发工作台" in launcher.LEGACY_SHORTCUTS                 # its desktop shortcut is replaced

    frames = [  # what _app_windows returns on each call: 7 = another Edge window, 9 = ours
        {7: (True, "新标签页")},                                                  # before the launch
        {7: (True, "新标签页")},
        {7: (True, "新标签页"), 9: (False, "")},                                  # created, still hidden
        {7: (True, "新标签页"), 9: (True, "127.0.0.1_/")},                        # shown
    ]
    seen, placed, events = {}, set(), []

    def windows():
        seen.clear()
        seen.update(frames.pop(0) if len(frames) > 1 else frames[0])
        return dict(seen)

    def place(hwnd, target):
        events.append(("place", hwnd, "visible" if seen[hwnd][0] else "hidden", target))
        placed.add(hwnd)
    monkeypatch.setattr(launcher, "_edge", lambda: "msedge.exe")
    monkeypatch.setattr(launcher, "_display", lambda: (1.75, (3200, 2000)))
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: events.append("launch"))
    monkeypatch.setattr(launcher, "_app_windows", windows)
    monkeypatch.setattr(launcher, "_placed", lambda hwnd, target: hwnd in placed)
    monkeypatch.setattr(launcher, "_place", place)
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    launcher.open_app(8765, wait_s=5, settle_s=0)
    assert events == ["launch", ("place", 9, "hidden", (500, 250, 2200, 1500))]

    placed.clear()                                   # Edge put it back after it appeared: placed again
    frames[:] = [{}, {9: (False, "")}, {9: (True, "127.0.0.1_/")}]
    moved_back = iter([False, False, True, True])
    monkeypatch.setattr(launcher, "_placed", lambda hwnd, target: next(moved_back))
    events.clear()
    launcher.open_app(8765, wait_s=5, settle_s=0)
    assert [e[:3] for e in events if e != "launch"] == [("place", 9, "hidden"), ("place", 9, "visible")]
