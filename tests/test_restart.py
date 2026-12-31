"""Program updates: the code fingerprint, restarting an outdated web server (only when the new code loads), and the
background loop handing over to the new code between two steps."""
import socket
from pathlib import Path

import pytest

from orchestrator import launcher, version
from orchestrator.__main__ import code_updated, run_loop
from orchestrator.config import Home
from orchestrator.lock import InstanceLock
from orchestrator.web import Backend


def code_tree(root: Path, text: str = "X = 1\n") -> Path:
    (root / "orchestrator").mkdir(parents=True, exist_ok=True)
    (root / "orchestrator" / "__init__.py").write_text("", encoding="utf-8")
    (root / "orchestrator" / "mod.py").write_text(text, encoding="utf-8")
    (root / "prompts").mkdir(exist_ok=True)
    (root / "prompts" / "p.md").write_text("prompt", encoding="utf-8")
    return root


# ------------------------------------------------------------------ fingerprint
def test_fingerprint_follows_python_code_only(tmp_path):
    root = code_tree(tmp_path / "code")
    fp = version.fingerprint(root)
    assert len(fp) == 12 and version.started(root) == fp and not version.changed(root)
    (root / "prompts" / "p.md").write_text("another prompt", encoding="utf-8")     # read by every step anyway
    (root / "orchestrator" / "__pycache__").mkdir()
    (root / "orchestrator" / "__pycache__" / "mod.cpython-313.pyc").write_bytes(b"\0")
    assert version.fingerprint(root) == fp
    (root / "orchestrator" / "mod.py").write_text("X = 1\n", encoding="utf-8")   # rewritten, same content
    assert version.fingerprint(root) == fp
    (root / "orchestrator" / "mod.py").write_text("X = 2\n", encoding="utf-8")
    assert version.fingerprint(root) != fp and version.changed(root) and version.started(root) == fp
    (root / "orchestrator" / "sub").mkdir()
    (root / "orchestrator" / "sub" / "new.py").write_text("", encoding="utf-8")   # a new module counts too
    assert version.fingerprint(root) not in (fp,)


# ------------------------------------------------------------------ launcher pieces
def test_check_code_reports_code_that_does_not_load(tmp_path):
    assert launcher.check_code() == ""                                         # this repository loads
    root = code_tree(tmp_path / "broken")
    (root / "orchestrator" / "web.py").write_text("def broken(:\n", encoding="utf-8")
    problem = launcher.check_code(root)
    assert "SyntaxError" in problem
    for name in ("web", "web_pages", "__main__"):                              # the pages load ...
        (root / "orchestrator" / f"{name}.py").write_text("X = 1\n", encoding="utf-8")
    assert launcher.check_code(root) == ""
    (root / "orchestrator" / "later.py").write_text("def broken(:\n", encoding="utf-8")   # ... a step's module does not
    assert "later.py" in launcher.check_code(root)


def test_wait_port_free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert launcher.wait_port_free(port, 0.6) is False
    assert launcher.wait_port_free(port, 5) is True


def test_shutdown_token_and_request_without_server(tmp_path):
    h = Home(tmp_path / "home")
    token = launcher.new_token(h, 8799)
    assert len(token) == 32 and launcher.token_path(h, 8799).read_text(encoding="utf-8") == token
    assert launcher.request_shutdown(h, 1) is False                            # nothing listens there


class Fake:
    def __init__(self, monkeypatch, served, problem="", stops=True):
        self.calls = []
        self.served = served
        monkeypatch.setattr(launcher, "served", lambda port: self.served)
        monkeypatch.setattr(launcher, "check_code", lambda *a, **k: self.calls.append("check") or problem)
        monkeypatch.setattr(launcher, "stop_server", lambda h, port, info: self.calls.append("stop") or stops)
        monkeypatch.setattr(launcher, "spawn_detached", lambda cmd, log, env: self.start(cmd))
        monkeypatch.setattr(launcher, "serving", lambda port: "spawn" in self.calls)
        monkeypatch.setattr(version, "fingerprint", lambda *a: "new000000000")

    def start(self, cmd):
        self.calls.append("spawn")
        self.cmd = cmd


def test_ensure_server_leaves_a_current_server_alone(tmp_path, monkeypatch):
    f = Fake(monkeypatch, {"version": "new000000000", "pid": 1})
    assert "已在运行" in launcher.ensure_server(Home(tmp_path), 8799) and f.calls == []


def test_ensure_server_restarts_an_outdated_server(tmp_path, monkeypatch):
    f = Fake(monkeypatch, {"version": "", "pid": 0})                            # older than the version check
    msg = launcher.ensure_server(Home(tmp_path), 8799)
    assert f.calls == ["check", "stop", "spawn"] and "已更新为新版本" in msg
    assert f.cmd[-3:] == ["serve", "--port", "8799"]


def test_ensure_server_keeps_the_old_server_when_the_new_code_is_broken(tmp_path, monkeypatch):
    f = Fake(monkeypatch, {"version": "old000000000", "pid": 1}, problem="SyntaxError: bad")
    msg = launcher.ensure_server(Home(tmp_path), 8799)
    assert f.calls == ["check"] and "旧版本" in msg and "SyntaxError: bad" in msg


def test_ensure_server_when_the_old_server_does_not_stop(tmp_path, monkeypatch):
    f = Fake(monkeypatch, {"version": "old000000000", "pid": 1}, stops=False)
    assert "没能停止旧服务" in launcher.ensure_server(Home(tmp_path), 8799) and "spawn" not in f.calls


def test_ensure_server_starts_one_when_none_runs(tmp_path, monkeypatch):
    f = Fake(monkeypatch, None)
    assert launcher.ensure_server(Home(tmp_path), 8799).startswith("已启动软件研发工作台：") and f.calls == ["spawn"]


# ------------------------------------------------------------------ the running server
def test_backend_notices_changed_code_and_restarts_only_when_it_loads(tmp_path, monkeypatch):
    b = Backend(Home(tmp_path), kick=lambda h: "", port=8799, code_version="old000000000")
    stopped = []
    b.shutdown_soon = lambda: stopped.append(1)
    monkeypatch.setattr(version, "fingerprint", lambda *a: "old000000000")
    assert not b.code_changed()
    monkeypatch.setattr(version, "fingerprint", lambda *a: "new000000000")
    assert b.code_changed()
    assert not Backend(Home(tmp_path)).code_changed()                          # outside a server: never
    monkeypatch.setattr(launcher, "restart_in_background", lambda h, port: "新代码加载失败")
    assert b.restart_server() == "新代码加载失败" and stopped == []              # keeps running
    monkeypatch.setattr(launcher, "restart_in_background", lambda h, port: "")
    assert b.restart_server() == "" and stopped == [1]


def test_restart_in_background_starts_a_server_that_waits_for_the_port(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(launcher, "check_code", lambda *a, **k: "")
    monkeypatch.setattr(launcher, "spawn_detached", lambda cmd, log, env: started.append(cmd))
    assert launcher.restart_in_background(Home(tmp_path), 8799) == ""
    assert started[0][-5:] == ["serve", "--port", "8799", "--wait-free", "60"]
    monkeypatch.setattr(launcher, "check_code", lambda *a, **k: "ImportError: x")
    assert "ImportError: x" in launcher.restart_in_background(Home(tmp_path), 8799) and len(started) == 1


def test_ping_text_carries_version_and_pid(monkeypatch):
    import os
    assert launcher.ping_text("abc123abc123") == f"req-pipeline abc123abc123 {os.getpid()}"


# ------------------------------------------------------------------ the background loop
class Ticks:
    def __init__(self, n):
        self.left, self.done = n, 0

    def tick(self):
        if self.left:
            self.left -= 1
            self.done += 1
            return f"step {self.done}"
        return None


def test_loop_stops_between_steps_when_the_code_changed(tmp_path):
    wf, lock, flag = Ticks(5), tmp_path / "loop.lock", tmp_path / "kick.flag"
    changed = iter([False, False, True])
    out = []
    why = run_loop(wf, lock, flag, True, 0, out=out.append, updated=lambda: next(changed))
    assert why == "updated" and wf.done == 2 and "程序代码已更新" in out[-1]
    assert InstanceLock.holder(lock) is None and not lock.exists()              # the successor can take over
    assert run_loop(Ticks(1), lock, flag, True, 0, out=out.append) == ""        # unchanged behaviour without it


def test_code_updated_ignores_a_broken_update_once(monkeypatch, capsys):
    monkeypatch.setattr(version, "started", lambda *a: "old000000000")
    monkeypatch.setattr(version, "changed", lambda *a: True)
    monkeypatch.setattr(version, "fingerprint", lambda *a: "bad000000000")
    checks = []
    updated = code_updated(check_code=lambda: checks.append(1) or "SyntaxError: bad")
    assert updated() is False and updated() is False and len(checks) == 1      # reported once, not re-checked
    assert "新代码加载失败" in capsys.readouterr().out
    monkeypatch.setattr(version, "fingerprint", lambda *a: "fix000000000")
    assert code_updated(check_code=lambda: "")() is True


@pytest.mark.parametrize("text,expected", [
    ('"req-pipeline abc123abc123 4321"', {"version": "abc123abc123", "pid": 4321}),
    ('"req-pipeline"', {"version": "", "pid": 0}),
])
def test_served_parses_old_and_new_pings(monkeypatch, text, expected):
    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return text.encode()
    monkeypatch.setattr(launcher.urllib.request, "urlopen", lambda *a, **k: R())
    assert launcher.served(1) == expected


def test_no_part_of_a_page_is_redrawn_on_a_timer_without_a_change():
    """Lesson 173: a click that falls on the redraw is lost (重启服务 sometimes took two clicks)."""
    import re
    for p in sorted((Path(__file__).resolve().parents[1] / "orchestrator").glob("web*.py")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if "ui.timer(" in line and "once=True" not in line:
                assert not re.search(r"\.refresh\b", line), f"{p.name}: {line.strip()}"


def test_the_restart_button_shows_only_while_the_page_is_connected():
    """Lesson 173. The names the script reads belong to NiceGUI: were they renamed, the button would never show."""
    import nicegui
    from orchestrator.web_layout import ONLINE_SCRIPT
    from orchestrator.web_style import CSS
    js = (Path(nicegui.__file__).parent / "static" / "nicegui.js").read_text(encoding="utf-8")
    for name in ("window.did_handshake", "window.socket"):
        assert name in ONLINE_SCRIPT and name + " = " in js
    assert "html:not(.wb-online) .wb-update{display:none!important}" in CSS
