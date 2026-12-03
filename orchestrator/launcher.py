"""Background processes and the desktop entry point.

kick()          start `run --once` in the background (one loop at a time, see run_loop's flag handshake)
ensure_server() start the web page server in the background unless it already answers
open_app()      open the page in an Edge app-mode window (no address bar), falling back to the browser
create_shortcut() desktop shortcut "研发工作台" -> pythonw -m orchestrator open
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home
from orchestrator.lock import InstanceLock

DEFAULT_PORT = 8765
PING_PATH = "/api/ping"
PING_TEXT = "req-pipeline"


def _env(h: Home) -> dict[str, str]:
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "REQ_PIPELINE_HOME": str(h.root)}


def spawn_detached(cmd: list[str], log: Path, env: dict[str, str]) -> subprocess.Popen:
    """Start a process that outlives the shell or agent session that started it."""
    log.parent.mkdir(parents=True, exist_ok=True)
    kw: dict = {"cwd": str(CODE_ROOT), "stdin": subprocess.DEVNULL, "close_fds": True, "env": env}
    with open(log, "a", encoding="utf-8") as out:
        kw.update(stdout=out, stderr=subprocess.STDOUT)
        if os.name == "nt":
            # CREATE_NO_WINDOW, not DETACHED_PROCESS: a venv's python.exe is a redirector that starts the real
            # interpreter as a child; with DETACHED_PROCESS that child has no console to inherit, so Windows opens
            # a new, visible console window for it (lesson 18: the web server left a black window open).
            base = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                return subprocess.Popen(cmd, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
            except OSError:                    # the parent job does not allow breakaway
                return subprocess.Popen(cmd, creationflags=base, **kw)
        return subprocess.Popen(cmd, start_new_session=True, **kw)


def kick(h: Home) -> str:
    """Make sure a `run --once` loop will look at the queue. Returns a message for the user."""
    h.runs.mkdir(parents=True, exist_ok=True)
    flag = h.runs / "kick.flag"
    flag.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")   # a finishing loop takes another pass
    if os.environ.get("REQ_PIPELINE_NO_KICK"):          # page tests: record the kick, start nothing
        return "（测试模式：REQ_PIPELINE_NO_KICK 已设置，没有启动编排程序）"
    pid = InstanceLock.holder(h.lock)
    if pid:
        return f"编排程序已经在运行（pid {pid}），会接着处理新的状态，不需要再启动。"
    log = h.runs / f"loop-{time.strftime('%Y%m%d-%H%M%S')}.log"
    proc = spawn_detached([sys.executable, "-m", "orchestrator", "run", "--once"], log, _env(h))
    return f"已在后台启动编排程序（pid {proc.pid}），日志：{log}"


# ------------------------------------------------------------------ web server / desktop entry

def url(port: int = DEFAULT_PORT) -> str:
    return f"http://127.0.0.1:{port}/"


def serving(port: int = DEFAULT_PORT) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{PING_PATH}", timeout=1.5) as r:
            return PING_TEXT in r.read(200).decode("utf-8", "replace")
    except Exception:
        return False


def ensure_server(h: Home, port: int = DEFAULT_PORT, wait_s: float = 40.0) -> str:
    if serving(port):
        return f"研发工作台已在运行：{url(port)}"
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):     # started from the shortcut: the server itself needs no window either
        py = py[:-len("pythonw.exe")] + "python.exe"
    spawn_detached([py, "-m", "orchestrator", "serve", "--port", str(port)], h.runs / "serve.log", _env(h))
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if serving(port):
            return f"已启动研发工作台：{url(port)}"
        time.sleep(0.5)
    raise RuntimeError(f"研发工作台 {wait_s:.0f} 秒内没有启动，请看日志 {h.runs / 'serve.log'}")


def _edge() -> str | None:
    found = shutil.which("msedge")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return None


def open_app(port: int = DEFAULT_PORT) -> None:
    edge = _edge()
    if edge:
        subprocess.Popen([edge, f"--app={url(port)}", "--window-size=1320,900"], close_fds=True)
    else:
        webbrowser.open(url(port))


LEGACY_SHORTCUTS = ("需求工作台",)                # earlier names of the same shortcut


def create_shortcut(h: Home, name: str = "研发工作台") -> Path:
    """Desktop shortcut running `pythonw -m orchestrator open` (no console window). A shortcut under an earlier
    name is removed, but only if it is ours (its description starts with req-pipeline)."""
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    lnk = desktop / f"{name}.lnk"
    args = f'-m orchestrator --home "{h.root}" open'
    ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
          "$s.TargetPath = $env:TGT; $s.Arguments = $env:ARGS; $s.WorkingDirectory = $env:WD; "
          "$s.Description = 'req-pipeline 研发工作台'; $s.Save(); "
          "foreach ($old in ($env:OLD).Split('|')) { if ($old -and (Test-Path -LiteralPath $old)) { "
          "$o = (New-Object -ComObject WScript.Shell).CreateShortcut($old); "
          "if ($o.Description -like 'req-pipeline*') { Remove-Item -LiteralPath $old } } }")
    old = "|".join(str(desktop / f"{n}.lnk") for n in LEGACY_SHORTCUTS if n != name)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True,
                   env={**os.environ, "LNK": str(lnk), "TGT": str(pyw), "ARGS": args, "WD": str(CODE_ROOT), "OLD": old})
    return lnk
