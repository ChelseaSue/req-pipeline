"""Upgrading the installed claude / codex from the VS Code extensions (user decision 2026-12-27)."""
import json
import os
import threading
import time
from pathlib import Path

import pytest

from orchestrator import cli_update as cu
from orchestrator.config import Home
from orchestrator.lock import InstanceLock


def version_of(p: Path) -> str:
    """The test programs are text files holding their version."""
    try:
        return Path(p).read_text(encoding="utf-8").split("|")[0].strip()
    except OSError:
        return ""


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def extension(home: Path, cli: str, version: str, folder: str) -> Path:
    ident, sub, exe = cu.EXTENSIONS[cli]
    root = home / ".vscode" / "extensions"
    root.mkdir(parents=True, exist_ok=True)
    (root / "extensions.json").write_text(json.dumps([{"identifier": {"id": ident}, "relativeLocation": folder},
                                                      {"identifier": {"id": "x.y"}}]), encoding="utf-8")
    return write(root / folder / sub / exe, f"{version}|{'x' * 200}")


@pytest.fixture
def codex(tmp_path):
    src = extension(tmp_path / "user", "codex", "0.180.0", "openai.chatgpt-2")
    write(src.parent / "codex-resources" / "a.txt", "new resource")
    inst = cu.Installed(write(tmp_path / "codex-cli" / "codex.exe", "0.177.4|old"))
    write(inst.folder / "codex-resources" / "a.txt", "old resource")
    write(inst.folder / "mine.txt", "not part of codex")
    return Home(tmp_path / "home"), inst, src


def up(h, cli, inst, src, **kw):
    return cu.Upgrade(h, cli, inst, src, version_of=version_of, **kw)


def test_versions_are_ordered_like_releases():
    order = ["0.177.4", "0.180.0-alpha.5.1", "0.180.0-alpha.10", "0.180.0", "2.1.332", "2.1.358"]
    assert sorted(reversed(order), key=cu.version_key) == order


def test_the_extension_vs_code_has_registered_is_used(tmp_path):
    old = extension(tmp_path, "claude", "2.1.353", "anthropic.claude-code-2.1.353-win32-x64")
    new = extension(tmp_path, "claude", "2.1.358", "anthropic.claude-code-2.1.358-win32-x64")
    assert old.is_file() and cu.extension_program("claude", tmp_path) == new        # the old folder is still there
    new.unlink()
    assert cu.extension_program("claude", tmp_path) is None and cu.extension_program("codex", tmp_path) is None


@pytest.mark.parametrize("have,ext,state", [("2.1.332", "2.1.358", "newer"), ("2.1.358", "2.1.358", "current"),
                                            ("2.1.360", "2.1.358", "current"), ("2.1.332", None, "no_extension"),
                                            (None, "2.1.358", "missing")])
def test_detection(tmp_path, monkeypatch, have, ext, state):
    if ext:
        extension(tmp_path, "claude", ext, "c")
    inst = cu.Installed(write(tmp_path / "bin" / "claude.exe", have)) if have else None
    monkeypatch.setattr(cu, "installed_program", lambda cli, cfg=None: inst)
    monkeypatch.setattr(cu.models, "cli_version", lambda cmd, env=None: version_of(Path(cmd[0])))
    s = cu.check("claude", home_dir=tmp_path)
    assert s.state == state and s.text
    assert state != "newer" or (s.installed, s.available) == (have, ext)


def test_a_program_set_by_hand_or_run_through_node_is_not_replaced():
    with pytest.raises(cu.UpdateError, match="command"):
        cu.installed_program("claude", {"agents": {"agent1": {"cli": "claude", "command": ["x", "y.py"]}}})


def test_codex_folder_is_replaced_and_can_go_back(codex):
    h, inst, src = codex
    u = up(h, "codex", inst, src).start()
    u.join(20)
    assert u.phase == "done" and u.fraction == 1.0 and "0.177.4" in u.message, u.error
    assert version_of(inst.program) == "0.180.0"
    assert (inst.folder / "codex-resources" / "a.txt").read_text() == "new resource"
    assert (inst.folder / "mine.txt").exists() and not (inst.folder / cu.INCOMING).exists()
    assert cu.previous_version(inst) == "0.177.4" and cu.hold_reason(h) == "" and not h.lock.exists()
    b = up(h, "codex", inst, None, back=True).start()
    b.join(20)
    assert b.phase == "done", b.error
    assert version_of(inst.program) == "0.177.4" and (inst.folder / "codex-resources" / "a.txt").read_text() == "old resource"
    assert cu.previous_version(inst) == "0.180.0"                 # and forward again


def test_claude_both_npm_copies_change(tmp_path):
    src = extension(tmp_path / "user", "claude", "2.1.358", "c")
    pkg = tmp_path / "npm" / "claude-code"
    inst = cu.Installed(write(pkg / "bin" / "claude.exe", "2.1.332|old"),
                        [write(pkg / "node_modules" / "claude-code-win32-x64" / "claude.exe", "2.1.332|old")])
    u = up(Home(tmp_path / "home"), "claude", inst, src).start()
    u.join(20)
    assert u.phase == "done", u.error
    assert [version_of(p) for p in (inst.program, *inst.twins)] == ["2.1.358", "2.1.358"]
    assert src.is_file() and version_of(src) == "2.1.358"         # the extension keeps its own


def test_cancel_and_a_copy_that_does_not_start_leave_the_old_program(codex):
    h, inst, src = codex
    u = up(h, "codex", inst, src)
    u.cancel()
    u.run()
    assert u.phase == "cancelled" and version_of(inst.program) == "0.177.4" and not (inst.folder / cu.INCOMING).exists()
    write(src, "|broken")
    u = up(h, "codex", inst, src)
    u.run()
    assert u.phase == "failed" and "不能运行" in u.error and version_of(inst.program) == "0.177.4"


def test_a_failed_swap_puts_everything_back(codex, monkeypatch):
    h, inst, src = codex
    real, calls = cu._rename, []

    def flaky(a, b, attempts=10):
        calls.append(a)
        if Path(a).name == "codex.exe" and Path(a).parent.name == cu.INCOMING:
            raise PermissionError("in use")
        real(a, b, attempts)
    monkeypatch.setattr(cu, "_rename", flaky)
    u = up(h, "codex", inst, src)
    u.run()
    assert u.phase == "failed" and "已恢复" in u.error
    assert version_of(inst.program) == "0.177.4" and (inst.folder / "codex-resources" / "a.txt").read_text() == "old resource"
    assert cu.hold_reason(h) == "" and not h.lock.exists()


def test_a_new_program_that_does_not_run_after_the_swap_is_taken_back(codex):
    h, inst, src = codex
    u = cu.Upgrade(h, "codex", inst, src, version_of=lambda p: "" if Path(p).parent == inst.folder and
                   "0.180" in Path(p).read_text() else version_of(p))
    u.run()
    assert u.phase == "failed" and "已恢复" in u.error and version_of(inst.program) == "0.177.4"


def test_the_swap_waits_for_the_running_step_and_the_loop_goes_on_afterwards(codex):
    """The loop holds its lock for its whole life: without `hold` an upgrade would wait for the whole queue."""
    from orchestrator.__main__ import run_loop
    h, inst, src = codex
    entered, leave, seen = threading.Event(), threading.Event(), []

    class Wf:
        def tick(self):
            seen.append(version_of(inst.program))
            if len(seen) == 1:
                entered.set()
                leave.wait(20)
            return f"step {len(seen)}" if len(seen) < 3 else None
    loop = threading.Thread(target=run_loop, args=(Wf(), h.lock, h.runs / "kick.flag", True, 0),
                            kwargs={"out": lambda s: None, "hold": lambda: cu.hold_reason(h)}, daemon=True)
    loop.start()
    assert entered.wait(10)
    u = up(h, "codex", inst, src).start()
    end = time.time() + 10
    while u.phase != "wait" and time.time() < end:
        time.sleep(0.02)
    assert u.phase == "wait" and version_of(inst.program) == "0.177.4" and InstanceLock.holder(h.lock) == os.getpid()
    leave.set()
    u.join(20)
    loop.join(20)
    assert u.phase == "done" and not loop.is_alive(), u.error
    assert seen == ["0.177.4", "0.180.0", "0.180.0"]              # the running step kept the old one, the next has the new
    assert not h.lock.exists()


def test_waiting_can_be_cancelled_and_a_dead_servers_flag_does_not_stop_the_loop(codex):
    h, inst, src = codex
    with InstanceLock(h.lock):
        u = up(h, "codex", inst, src).start()
        end = time.time() + 10
        while u.phase != "wait" and time.time() < end:
            time.sleep(0.02)
        assert u.can_cancel and "正在替换 codex" in cu.hold_reason(h)
        u.cancel()
        u.join(10)
    assert u.phase == "cancelled" and version_of(inst.program) == "0.177.4" and cu.hold_reason(h) == ""
    write(h.runs / "cli_swap.flag", "999999 正在替换")
    assert cu.hold_reason(h) == ""
