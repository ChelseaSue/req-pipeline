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


def _workbench_windows() -> dict[int, str]:
    """Visible top-level windows whose title has 研发工作台 (hwnd -> title); Windows only."""
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.windll.user32, {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if user32.IsWindowVisible(hwnd) and "研发工作台" in buf.value:
            found[hwnd] = buf.value
        return True
    user32.EnumWindows(each, 0)
    return found


def _place(hwnd: int, size_px: tuple[int, int], screen_px: tuple[int, int]) -> None:
    """Centre the window at size_px real pixels (its visible frame: the invisible resize borders are added)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    w, h = min(size_px[0], int(screen_px[0] * 0.92)), min(size_px[1], int(screen_px[1] * 0.92))
    x, y = (screen_px[0] - w) // 2, (screen_px[1] - h) // 2
    user32.ShowWindow(hwnd, 9)                          # SW_RESTORE: a maximised window cannot be resized
    outer, frame = wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(outer))
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
        dl, dt = frame.left - outer.left, frame.top - outer.top             # DWMWA_EXTENDED_FRAME_BOUNDS
        dr, db = outer.right - frame.right, outer.bottom - frame.bottom
    else:
        dl = dt = dr = db = 0
    user32.SetWindowPos(hwnd, 0, x - dl, y - dt, w + dl + dr, h + dt + db, 0x0004)   # SWP_NOZORDER


def open_app(port: int = DEFAULT_PORT, wait_s: float = 20) -> None:
    """Open the workbench as an Edge app window of APP_WINDOW_PX real pixels, centred. Edge remembers the last
    size of an app window and then ignores --window-size, so the new window is also resized once it is there."""
    edge = _edge()
    if not edge:
        webbrowser.open(url(port))
        return
    scale, screen = _display()
    before = _workbench_windows() if screen else {}
    subprocess.Popen([edge, f"--app={url(port)}", *window_args(APP_WINDOW_PX, scale, screen)], close_fds=True)
    if not screen:
        return
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        new = [hwnd for hwnd in _workbench_windows() if hwnd not in before]
        if new:
            _place(new[0], APP_WINDOW_PX, screen)
            return
        time.sleep(0.3)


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
