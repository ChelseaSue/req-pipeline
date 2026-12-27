"""Bring the installed claude / codex up to the version inside their VS Code extensions (user decision 2026-12-27).

Both extensions carry the complete program, and VS Code keeps them current. 检测新版本 compares that copy with the
installed one the workbench (and the terminal) runs; 升级 copies it over the installed one. Nothing is downloaded, and
the installed place and file names stay, so PATH needs no change:

    claude   <npm>/node_modules/@anthropic-ai/claude-code/bin/claude.exe (and npm's second copy in the platform package)
    codex    a folder holding codex.exe with its helpers (%LOCALAPPDATA%/Programs/codex-cli)

An upgrade copies into `.incoming` beside the installed files (with progress; it can be cancelled), compares the copy with
the source and starts it once, then waits until the loop is between two steps (hold_reason, asked by run_loop), takes the
loop's lock and swaps by renaming: Windows lets a running program be renamed, so a claude open in a terminal goes on with
the old file. The replaced files stay in `.previous` for 退回上一版. Whatever fails puts the old files back.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from orchestrator import models
from orchestrator.config import Home
from orchestrator.lock import InstanceLock, _pid_alive

NAMES = {"claude": "Claude Code", "codex": "Codex"}
EXTENSIONS = {"claude": ("anthropic.claude-code", "resources/native-binary", "claude.exe"),
              "codex": ("openai.chatgpt", "bin/windows-x86_64", "codex.exe")}
INCOMING, PREVIOUS, VERSION_FILE = ".incoming", ".previous", "version.txt"
CHUNK = 4 * 1024 * 1024


class UpdateError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ versions
def version_key(v: str) -> tuple:
    """Semantic version order: 0.177.4 < 0.180.0-alpha.5.1 < 0.180.0."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(?:-(.+))?$", v or "")
    if not m:
        return ()
    pre = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in (m[4] or "").split(".") if x)
    return (int(m[1]), int(m[2]), int(m[3]), 0 if pre else 1, pre)


# ------------------------------------------------------------------ the two copies
def extension_program(cli: str, home_dir: Path | None = None) -> Path | None:
    """The program in the extension VS Code has registered now. Older versions' folders lie around until VS Code
    removes them, so the folder names are not trusted, only extensions.json."""
    ident, sub, exe = EXTENSIONS[cli]
    found = []
    for base in (".vscode", ".vscode-insiders"):
        root = (home_dir or Path.home()) / base / "extensions"
        try:
            rows = json.loads((root / "extensions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in rows if isinstance(rows, list) else []:
            if str((r.get("identifier") or {}).get("id", "")).lower() == ident and r.get("relativeLocation"):
                p = root / r["relativeLocation"] / sub / exe
                if p.is_file():
                    found.append(p)
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


@dataclass
class Installed:
    """The installed copy. `twins`: further files that are the same program (npm's platform package)."""
    program: Path
    twins: list[Path] = field(default_factory=list)

    @property
    def folder(self) -> Path:
        return self.program.parent


def installed_program(cli: str, cfg: dict[str, Any] | None = None) -> Installed | None:
    """What the workbench runs, when it is a program this module can replace; UpdateError says why not, None: not
    installed at all."""
    from orchestrator.agents import AgentSpec, resolve_command
    own = next((a.get("command") for a in ((cfg or {}).get("agents") or {}).values()
                if isinstance(a, dict) and a.get("cli") == cli and a.get("command")), None)
    try:
        cmd = resolve_command(AgentSpec(cli=cli, command=own))
    except FileNotFoundError:
        return None
    p = Path(cmd[-1])
    if own:
        raise UpdateError(f"projects.yaml 里用 command 指定了程序（{' '.join(cmd)}），请自行更新")
    if len(cmd) != 1 or p.name.lower() != EXTENSIONS[cli][2] or "node_modules" in p.parts and cli == "codex":
        raise UpdateError(f"{cli} 的安装方式不能用复制升级（{cmd[-1]}）。请在终端运行 "
                          + ("npm install -g @anthropic-ai/claude-code@latest" if cli == "claude"
                             else "npm install -g @openai/codex@latest"))
    twins = []
    if cli == "claude":
        pkg = p.parent.parent                        # …/@anthropic-ai/claude-code
        twins = [t for t in pkg.glob("node_modules/@anthropic-ai/claude-code-win32-*/claude.exe")]
    return Installed(p, twins)


@dataclass
class Status:
    cli: str
    state: str                       # newer | current | no_extension | missing | manual
    installed: str = ""
    available: str = ""
    path: str = ""
    previous: str = ""               # the version kept for 退回上一版
    text: str = ""


def check(cli: str, cfg: dict[str, Any] | None = None, home_dir: Path | None = None) -> Status:
    """检测新版本: the installed copy against the extension's. Nothing is asked over the network."""
    src = extension_program(cli, home_dir)
    st = Status(cli, "current", available=models.cli_version([str(src)]) if src else "")
    try:
        inst = installed_program(cli, cfg)
    except UpdateError as e:
        st.state, st.text = "manual", str(e)
        return st
    if inst is None:
        st.state = "missing"
        st.text = f"本机没有装 {cli}：" + ("npm install -g @anthropic-ai/claude-code，装好后就能从这里升级" if cli == "claude"
                                            else "npm install -g @openai/codex，然后运行一次 codex 完成登录")
        return st
    st.path = inst.program.as_posix()
    st.installed = models.cli_version([str(inst.program)])
    st.previous = previous_version(inst)
    if not src:
        st.state, st.text = "no_extension", f"没有找到 VS Code 的 {NAMES[cli]} 扩展，不能从扩展升级"
    elif not st.available:
        st.state, st.text = "no_extension", f"扩展里的 {cli} 不能运行：{src}"
    elif version_key(st.available) > version_key(st.installed):
        st.state = "newer"
        st.text = f"可以升级：{st.installed or '（现有的不能运行）'} → {st.available}"
    else:
        st.text = (f"已是最新（VS Code 扩展里是 {st.available}）" if st.available == st.installed
                   else f"比 VS Code 扩展里的 {st.available} 新，不用升级")
    return st


def previous_version(inst: Installed) -> str:
    try:
        v = (inst.folder / PREVIOUS / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v if (inst.folder / PREVIOUS / inst.program.name).is_file() else ""


# ------------------------------------------------------------------ the loop makes room
def _flag(h: Home) -> Path:
    return h.runs / "cli_swap.flag"


def hold_reason(h: Home) -> str:
    """For run_loop: why it should wait between two steps, "" when it need not. A flag left by a process that is gone
    does not count."""
    try:
        pid, _, what = _flag(h).read_text(encoding="utf-8").partition(" ")
        return what if _pid_alive(int(pid)) else ""
    except (OSError, ValueError):
        return ""


# ------------------------------------------------------------------ the upgrade
PHASES = {"copy": "复制", "verify": "校验", "wait": "已就绪，等当前步骤结束后替换", "swap": "替换", "confirm": "确认新版本",
          "done": "完成", "failed": "没有完成", "cancelled": "已取消"}


class Upgrade:
    """One upgrade (or 退回上一版) on a background thread; the page polls the fields."""

    def __init__(self, h: Home, cli: str, inst: Installed, source: Path | None, *, back: bool = False,
                 after: Callable[[], None] | None = None, version_of: Callable[[Path], str] | None = None):
        self.h, self.cli, self.inst, self.source, self.back = h, cli, inst, source, back
        self.after = after
        self.version_of = version_of or (lambda p: models.cli_version([str(p)]))
        self.phase, self.error, self.message = "copy", "", ""
        self.done_bytes = self.total_bytes = 0
        self.old_version = self.new_version = ""
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- what the page reads
    @property
    def running(self) -> bool:
        return self.phase not in ("done", "failed", "cancelled")

    @property
    def can_cancel(self) -> bool:
        return self.phase in ("copy", "verify", "wait")

    @property
    def fraction(self) -> float:
        return self.done_bytes / self.total_bytes if self.total_bytes else 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def start(self) -> "Upgrade":
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()
        return self

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # ---- the work
    def run(self) -> None:
        incoming = self.inst.folder / INCOMING
        try:
            self.old_version = self.version_of(self.inst.program)
            if self.back:
                self._stage_previous(incoming)
            else:
                self._copy(incoming)
            self.phase = "verify"
            self.new_version = self.version_of(incoming / self.inst.program.name)
            if not self.new_version:
                raise UpdateError("复制过来的程序不能运行，没有替换现有的")
            self._check_cancel()
            self._swap_between_steps(incoming)
            self.phase = "done"
            self.message = f"{NAMES[self.cli]} 已{'退回' if self.back else '升级'}到 {self.new_version}（原来是 {self.old_version or '不能运行的版本'}）"
        except Cancelled:
            self.phase, self.message = "cancelled", "已取消，现有的程序没有改动"
        except Exception as e:                       # noqa: BLE001 - shown on the page; the old files are back
            self.phase, self.error = "failed", str(e) if isinstance(e, UpdateError) else f"{type(e).__name__}: {e}"
        finally:
            if self.back and self.phase != "done" and incoming.is_dir() and not (self.inst.folder / PREVIOUS).exists():
                _rename(incoming, self.inst.folder / PREVIOUS)      # it is still the kept version
            shutil.rmtree(incoming, ignore_errors=True)
            if self.after:
                self.after()

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled

    def _files(self) -> list[tuple[Path, Path]]:
        """(source, path inside the installed folder): claude is one file, codex its whole folder."""
        assert self.source is not None
        if self.cli == "claude":
            return [(self.source, Path(self.inst.program.name))]
        root = self.source.parent
        return [(p, p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_file()]

    def _copy(self, incoming: Path) -> None:
        shutil.rmtree(incoming, ignore_errors=True)
        files = self._files()
        self.total_bytes = sum(p.stat().st_size for p, _ in files)
        free = shutil.disk_usage(self.inst.folder).free
        if free < self.total_bytes * 1.2:
            raise UpdateError(f"磁盘空间不够：需要约 {self.total_bytes * 1.2 / 1e6:.0f} MB，{self.inst.folder.drive} 只剩 {free / 1e6:.0f} MB")
        import hashlib
        for src, rel in files:
            dst = incoming / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            seen = hashlib.sha256()
            with open(src, "rb") as r, open(dst, "wb") as w:
                while block := r.read(CHUNK):
                    self._check_cancel()
                    w.write(block)
                    seen.update(block)
                    self.done_bytes += len(block)
            back = hashlib.sha256()
            with open(dst, "rb") as r:
                while block := r.read(CHUNK):
                    self._check_cancel()
                    back.update(block)
            if back.digest() != seen.digest():
                raise UpdateError(f"{rel.as_posix()} 复制后的内容和扩展里的不一样，没有替换现有的程序")

    def _stage_previous(self, incoming: Path) -> None:
        prev = self.inst.folder / PREVIOUS
        if not (prev / self.inst.program.name).is_file():
            raise UpdateError("没有保留的上一版")
        shutil.rmtree(incoming, ignore_errors=True)
        _rename(prev, incoming)
        self.done_bytes = self.total_bytes = 1

    def _swap_between_steps(self, incoming: Path) -> None:
        """Wait for the loop to stand between two steps, then swap with its lock held."""
        flag = _flag(self.h)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(f"{os.getpid()} 正在替换 {self.cli} 程序", encoding="utf-8")
        try:
            while True:
                self._check_cancel()
                try:
                    with InstanceLock(self.h.lock):
                        self.phase = "swap"
                        undo = swap(self.inst, incoming, self.old_version)
                        try:
                            self.phase = "confirm"
                            got = self.version_of(self.inst.program)
                            if got != self.new_version:
                                raise UpdateError(f"替换后版本不对（{got or '不能运行'}），已恢复原来的 {self.old_version}")
                        except BaseException:
                            undo()
                            raise
                        return
                except RuntimeError as e:
                    if isinstance(e, UpdateError) or self.phase != "verify" and self.phase != "wait":
                        raise
                    self.phase = "wait"               # the loop holds the lock: a step is running
                    time.sleep(0.5)
        finally:
            flag.unlink(missing_ok=True)


def _rename(a: Path, b: Path, attempts: int = 10) -> None:
    """Virus scanners hold a fresh program for a moment."""
    for i in range(attempts):
        try:
            os.rename(a, b)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.3)


def _make_room(prev: Path) -> None:
    """`prev` free for the version being replaced; a program still running from the one before is only moved aside."""
    for old in prev.parent.glob(PREVIOUS + "-old*"):
        shutil.rmtree(old, ignore_errors=True)
    if prev.exists():
        aside = prev.with_name(f"{PREVIOUS}-old{int(time.time())}")
        _rename(prev, aside)
        shutil.rmtree(aside, ignore_errors=True)


def swap(inst: Installed, incoming: Path, old_version: str) -> Callable[[], None]:
    """Move what `incoming` holds into the installed folder, the replaced entries into `.previous`. Returns the undo.
    A failure half way undoes itself."""
    folder, prev = inst.folder, inst.folder / PREVIOUS
    _make_room(prev)
    prev.mkdir()
    moved: list[tuple[Path, Path]] = []               # (from, to), in order

    def move(a: Path, b: Path) -> None:
        _rename(a, b)
        moved.append((a, b))

    def undo() -> None:
        for a, b in reversed(moved):
            _rename(b, a)
        shutil.rmtree(prev, ignore_errors=True)
        _link_twins(inst)

    try:
        for item in sorted(incoming.iterdir()):
            if item.name == VERSION_FILE:
                continue
            if (folder / item.name).exists():
                move(folder / item.name, prev / item.name)
            move(item, folder / item.name)
        (prev / VERSION_FILE).write_text(old_version, encoding="utf-8")
        _link_twins(inst)
    except BaseException as e:
        undo()
        raise UpdateError(f"替换失败，已恢复原来的程序：{type(e).__name__}: {e}") from e
    return undo


def _link_twins(inst: Installed) -> None:
    """npm keeps the program twice (hard links): the platform package's copy follows, so both stay one version."""
    for t in inst.twins:
        tmp = t.with_name(t.name + ".new")
        old = t.with_name(t.name + ".old")
        tmp.unlink(missing_ok=True)
        try:
            os.link(inst.program, tmp)
        except OSError:
            shutil.copy2(inst.program, tmp)
        try:
            old.unlink(missing_ok=True)
        except OSError:
            continue                                   # still running from the one before: this copy keeps its version
        _rename(t, old)
        _rename(tmp, t)
        try:
            old.unlink()
        except OSError:
            pass                                       # in use; removed the next time
