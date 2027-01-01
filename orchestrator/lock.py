"""Single-instance lock for the orchestrator loop (two loops would run the same step twice)."""
from __future__ import annotations

import os
from pathlib import Path


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259         # STILL_ACTIVE
    try:
        os.kill(pid, 0)                               # signal 0 only probes on POSIX (never call this on Windows)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class InstanceLock:
    def __init__(self, path: Path):
        self.path = Path(path)

    @staticmethod
    def holder(path: Path) -> int | None:
        """PID of the live process holding the lock, or None (no lock file, or a stale one)."""
        try:
            pid = int(Path(path).read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            return None
        return pid if pid and _pid_alive(pid) else None

    def __enter__(self) -> "InstanceLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding="utf-8").strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if pid and _pid_alive(pid):
                    raise RuntimeError(f"已有编排程序在运行（pid {pid}），锁文件 {self.path}")
                self.path.unlink(missing_ok=True)      # stale lock from a crashed run
        raise RuntimeError(f"拿不到锁 {self.path}")

    def __exit__(self, *exc) -> None:
        self.path.unlink(missing_ok=True)
