"""Native "choose a folder / file" dialogs for the 软件研发工作台.

The page server runs on the user's own machine (it only listens on 127.0.0.1), so the dialog is opened by the
server process and shows up on the same desktop as the app window. Unlike a browser file input, it returns the
real path, so a document that already lies inside the repository is referenced instead of copied.
Blocking: call from a worker thread (`nicegui.run.io_bound`). One dialog at a time; a second click returns BUSY.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

BUSY = "busy"
_lock = threading.Lock()


def available() -> bool:
    try:
        import tkinter  # noqa: F401
        return True
    except ImportError:
        return False


def _with_dialog(show: Callable) -> str | None:
    if not _lock.acquire(blocking=False):
        return BUSY
    try:
        import tkinter as tk
        root = tk.Tk()                         # created and used in this thread only
        root.withdraw()
        root.attributes("-topmost", True)      # the server is a background process: keep the dialog above the app window
        try:
            chosen = show(root)
        finally:
            root.destroy()
        return str(Path(chosen)) if chosen else None
    finally:
        _lock.release()


def _start(initial: str | None) -> str | None:
    if not initial:
        return None
    p = Path(initial)
    return str(p if p.is_dir() else p.parent) if p.exists() or p.parent.is_dir() else None


def pick_folder(title: str = "选择工程目录", initial: str | None = None) -> str | None:
    """Folder chosen by the user, None when cancelled, BUSY when another dialog is already open."""
    from tkinter import filedialog
    return _with_dialog(lambda root: filedialog.askdirectory(parent=root, title=title, initialdir=_start(initial),
                                                             mustexist=True))


def pick_file(title: str = "选择文件", initial: str | None = None,
              types: tuple[tuple[str, str], ...] = (("Markdown", "*.md"), ("所有文件", "*.*"))) -> str | None:
    """File chosen by the user, None when cancelled, BUSY when another dialog is already open."""
    from tkinter import filedialog
    return _with_dialog(lambda root: filedialog.askopenfilename(parent=root, title=title, initialdir=_start(initial),
                                                                filetypes=list(types)))
