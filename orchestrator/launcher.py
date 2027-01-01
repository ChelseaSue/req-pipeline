"""Background processes and the desktop entry point.

kick()          start `run --once` in the background (one loop at a time, see run_loop's flag handshake)
ensure_server() start the web page server in the background unless it already answers; restart one that runs other
                code than the files on disk (version.py), but only after checking that the new code loads
open_app()      open the page in an Edge app-mode window (no address bar), falling back to the browser
create_shortcut() desktop shortcut "软件研发工作台" -> pythonw -m orchestrator open
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from orchestrator import version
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


def ping_text(code_version: str) -> str:
    """What the server answers on PING_PATH: 'req-pipeline <code version> <pid>'."""
    return f"{PING_TEXT} {code_version} {os.getpid()}"


def served(port: int = DEFAULT_PORT) -> dict | None:
    """{'version', 'pid'} of the workbench answering on the port, None when none answers. A server older than the
    version check answers without them ('' / 0)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{PING_PATH}", timeout=1.5) as r:
            text = r.read(300).decode("utf-8", "replace")
    except Exception:
        return None
    if PING_TEXT not in text:
        return None
    parts = text.strip().strip('"').split()
    return {"version": parts[1] if len(parts) > 1 else "",
            "pid": int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0}


def serving(port: int = DEFAULT_PORT) -> bool:
    return served(port) is not None


def console_python() -> str:
    """The interpreter for a background server or a check: python.exe even when we run under pythonw.exe (the
    shortcut), so that errors reach the log; CREATE_NO_WINDOW keeps it invisible."""
    py = sys.executable
    return py[:-len("pythonw.exe")] + "python.exe" if py.lower().endswith("pythonw.exe") else py


def check_code(root: Path = CODE_ROOT, timeout_s: float = 120) -> str:
    """'' when the code on disk loads, else the error's last lines: every module under orchestrator/ compiles (also
    those imported only later, inside a step) and the pages and the command line import cleanly. Done before a working
    server or loop is replaced: a broken update must not leave the user without a workbench."""
    script = ("import compileall, sys\n"
              "ok = compileall.compile_dir('orchestrator', quiet=1)\n"
              "import orchestrator.web, orchestrator.web_pages, orchestrator.__main__\n"
              "sys.exit(0 if ok else 1)\n")
    try:
        p = subprocess.run([console_python(), "-c", script],
                           cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{type(e).__name__}: {e}"
    return "" if p.returncode == 0 else "\n".join((p.stderr or p.stdout or "").strip().splitlines()[-15:])


def wait_port_free(port: int, timeout_s: float) -> bool:
    """Wait until nothing listens on 127.0.0.1:port (a plain bind, no SO_REUSEADDR: it fails while a server is
    there). True when free."""
    deadline = time.monotonic() + timeout_s
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.3)


def token_path(h: Home, port: int) -> Path:
    return h.runs / f"serve-{port}.token"


def new_token(h: Home, port: int) -> str:
    """Secret a running server accepts a shutdown request with; only local programs can read it from the working
    directory (a web page in a browser cannot), so no web page can stop the workbench."""
    token = secrets.token_hex(16)
    path = token_path(h, port)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    return token


def request_shutdown(h: Home, port: int) -> bool:
    try:
        token = token_path(h, port).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"", method="POST",
                                 headers={"X-Req-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def _listener_pid(port: int) -> int:
    """PID listening on 127.0.0.1:port (Windows netstat), 0 when unknown."""
    if os.name != "nt":
        return 0
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=15,
                             encoding="utf-8", errors="replace",      # only the ASCII lines are read
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0
    m = re.search(rf"^\s*TCP\s+127\.0\.0\.1:{port}\s+\S+\s+LISTENING\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def stop_server(h: Home, port: int, info: dict, wait_s: float = 30) -> bool:
    """Stop the workbench on the port: ask it to shut down; a server older than that request (or one that does not
    answer it) is ended by its PID. True once the port is free."""
    if not request_shutdown(h, port):
        pid = info.get("pid") or _listener_pid(port)
        if not pid:
            return False
        try:
            os.kill(pid, signal.SIGTERM)          # TerminateProcess on Windows; the venv launcher exits with it
        except OSError:
            return False
    return wait_port_free(port, wait_s)


def ensure_server(h: Home, port: int = DEFAULT_PORT, wait_s: float = 40.0) -> str:
    """The workbench server runs the code on disk: start it, or restart one that runs older code. The new code is
    checked first; when it does not load, the old server keeps running and the message says why."""
    info = served(port)
    if info and info["version"] == version.fingerprint():
        return f"软件研发工作台已在运行：{url(port)}"
    updated = ""
    if info:
        problem = check_code()
        if problem:
            return f"软件研发工作台已在运行（旧版本）：磁盘上的新代码加载失败，没有重启。\n{problem}"
        if not stop_server(h, port, info):
            return f"软件研发工作台已在运行（旧版本）：没能停止旧服务，请稍后再试。{url(port)}"
        updated = "（已更新为新版本）"
    spawn_detached([console_python(), "-m", "orchestrator", "serve", "--port", str(port)], h.runs / "serve.log", _env(h))
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if serving(port):
            return f"已启动软件研发工作台{updated}：{url(port)}"
        time.sleep(0.5)
    raise RuntimeError(f"软件研发工作台 {wait_s:.0f} 秒内没有启动，请看日志 {h.runs / 'serve.log'}")


def restart_in_background(h: Home, port: int) -> str:
    """From the running server (程序已更新 · 重启服务): check the new code, then start a server that waits for this one
    to free the port. Returns '' when it is on its way (the caller then shuts itself down), else why not."""
    problem = check_code()
    if problem:
        return "磁盘上的新代码加载失败，没有重启：\n" + problem
    spawn_detached([console_python(), "-m", "orchestrator", "serve", "--port", str(port), "--wait-free", "60"],
                   h.runs / "serve.log", _env(h))
    return ""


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


APP_WINDOW_PX = (2200, 1500)       # the app window on screen, in real pixels (user, 2026-12-05)


def window_args(size_px: tuple[int, int], scale: float, screen_px: tuple[int, int] | None) -> list[str]:
    """Edge takes --window-size / --window-position in scaled pixels (DIPs): convert from real pixels at the display
    scaling, keep the window on the screen (at most 92 % of it) and centre it."""
    w, h = size_px
    if screen_px:
        w, h = min(w, int(screen_px[0] * 0.92)), min(h, int(screen_px[1] * 0.92))
    args = [f"--window-size={round(w / scale)},{round(h / scale)}"]
    if screen_px:
        args.append(f"--window-position={round((screen_px[0] - w) / 2 / scale)},{round((screen_px[1] - h) / 2 / scale)}")
    return args


def _display() -> tuple[float, tuple[int, int] | None]:
    """(display scaling, screen size in real pixels) on Windows; (1.0, None) when unknown."""
    if sys.platform != "win32":
        return 1.0, None
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()                     # real pixels from GetSystemMetrics (this short-lived process only)
        dpi = user32.GetDpiForSystem() if hasattr(user32, "GetDpiForSystem") else 96
        return (dpi or 96) / 96, (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    except Exception:                                   # noqa: BLE001 - a convenience: fall back to the plain size
        return 1.0, None


WS_CAPTION = 0x00C00000


def _app_windows() -> dict[int, tuple[bool, str]]:
    """Top-level Edge windows with a caption, visible or not yet (hwnd -> (visible, title)); Windows only."""
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value.startswith("Chrome_WidgetWin") and user32.GetWindowLongW(hwnd, -16) & WS_CAPTION == WS_CAPTION:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            found[hwnd] = (bool(user32.IsWindowVisible(hwnd)), buf.value)
        return True
    user32.EnumWindows(each, 0)
    return found


def _is_workbench(title: str) -> bool:
    """The new app window: no title yet, Edge's app name for the address (127.0.0.1_/), or the page title."""
    return not title or "127.0.0.1" in title or any(n in title for n in ("软件研发工作台",) + LEGACY_SHORTCUTS)


def _target(size_px: tuple[int, int], screen_px: tuple[int, int]) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the visible frame: size_px real pixels (at most 92 % of the screen), centred."""
    w, h = min(size_px[0], int(screen_px[0] * 0.92)), min(size_px[1], int(screen_px[1] * 0.92))
    return (screen_px[0] - w) // 2, (screen_px[1] - h) // 2, w, h


def _frame(hwnd: int) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """(outer window rect, visible frame rect); the frame is the outer rect when DWM cannot tell."""
    import ctypes
    from ctypes import wintypes
    outer, frame = wintypes.RECT(), wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(outer))
    o = (outer.left, outer.top, outer.right, outer.bottom)
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
        return o, (frame.left, frame.top, frame.right, frame.bottom)       # DWMWA_EXTENDED_FRAME_BOUNDS
    return o, o


def _placed(hwnd: int, target: tuple[int, int, int, int]) -> bool:
    x, y, w, h = target
    return _frame(hwnd)[1] == (x, y, x + w, y + h)


def _place(hwnd: int, target: tuple[int, int, int, int]) -> None:
    """Move the window so that its visible frame is the target (the invisible resize borders are added). A window
    not shown yet stays hidden: it then appears in place, without first showing at Edge's own size."""
    import ctypes
    user32 = ctypes.windll.user32
    if user32.IsZoomed(hwnd) or user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                      # SW_RESTORE: a maximised window cannot be resized
    x, y, w, h = target
    o, f = _frame(hwnd)
    dl, dt, dr, db = f[0] - o[0], f[1] - o[1], o[2] - f[2], o[3] - f[3]
    user32.SetWindowPos(hwnd, 0, x - dl, y - dt, w + dl + dr, h + dt + db, 0x0014)   # SWP_NOZORDER | NOACTIVATE


def open_app(port: int = DEFAULT_PORT, wait_s: float = 20, settle_s: float = 1.0) -> None:
    """Open the workbench as an Edge app window of APP_WINDOW_PX real pixels, centred.

    When Edge is already running it ignores --window-size / --window-position and opens the app window at a size of
    its own; moving the window once its page title showed up made it visibly jump (about 0.2 s at the wrong size).
    So the new window is caught as soon as Edge creates it, still hidden, and placed then; it is watched until it has
    stayed in place for settle_s after appearing, and put back if Edge moved it."""
    edge = _edge()
    if not edge:
        webbrowser.open(url(port))
        return
    scale, screen = _display()
    before = set(_app_windows()) if screen else set()
    subprocess.Popen([edge, f"--app={url(port)}", *window_args(APP_WINDOW_PX, scale, screen)], close_fds=True)
    if not screen:
        return
    target = _target(APP_WINDOW_PX, screen)
    deadline, ours, steady_since = time.monotonic() + wait_s, None, None
    while time.monotonic() < deadline:
        windows = _app_windows()
        if ours is None:
            ours = next((h for h, (_, title) in windows.items() if h not in before and _is_workbench(title)), None)
        if ours is not None:
            if ours not in windows:
                return                                  # closed meanwhile
            if not _placed(ours, target):
                _place(ours, target)
                steady_since = None
            elif windows[ours][0]:
                steady_since = steady_since or time.monotonic()
                if time.monotonic() - steady_since >= settle_s:
                    return
        time.sleep(0.01)


LEGACY_SHORTCUTS = ("需求工作台", "研发工作台", "软件开发工作台")   # earlier names of the same shortcut


def create_shortcut(h: Home, name: str = "软件研发工作台") -> Path:
    """Desktop shortcut running `pythonw -m orchestrator open` (no console window). A shortcut under an earlier
    name is removed, but only if it is ours (its description starts with req-pipeline)."""
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    lnk = desktop / f"{name}.lnk"
    args = f'-m orchestrator --home "{h.root}" open'
    ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
          "$s.TargetPath = $env:TGT; $s.Arguments = $env:ARGS; $s.WorkingDirectory = $env:WD; "
          "$s.Description = 'req-pipeline 软件研发工作台'; $s.Save(); "
          "foreach ($old in ($env:OLD).Split('|')) { if ($old -and (Test-Path -LiteralPath $old)) { "
          "$o = (New-Object -ComObject WScript.Shell).CreateShortcut($old); "
          "if ($o.Description -like 'req-pipeline*') { Remove-Item -LiteralPath $old } } }")
    old = "|".join(str(desktop / f"{n}.lnk") for n in LEGACY_SHORTCUTS if n != name)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True,
                   env={**os.environ, "LNK": str(lnk), "TGT": str(pyw), "ARGS": args, "WD": str(CODE_ROOT), "OLD": old})
    return lnk
