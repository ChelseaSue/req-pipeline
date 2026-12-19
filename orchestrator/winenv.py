"""PATH as it is now, not as it was when the parent process started (Windows).

A process inherits its parent's environment. The workbench restarts itself (the new server is started by the old
one) and the main loop is kicked by the server, so a tool installed or a folder added to PATH after the first start
stayed invisible until the next login: cscope was on the user PATH, the page still said 找不到 cscope (lesson 71).
Every command therefore adds the folders of the current machine + user PATH (from the registry) that its own PATH
lacks, at the end, keeping its own order (the program's .venv stays first).
"""
from __future__ import annotations

import os


def registry_path() -> list[str]:
    """Machine PATH then user PATH from the registry, variables expanded; [] elsewhere or on any error."""
    if os.name != "nt":
        return []
    import winreg
    out: list[str] = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                value, _ = winreg.QueryValueEx(k, "Path")
        except OSError:
            continue
        out += [winreg.ExpandEnvironmentStrings(x).strip() for x in str(value).split(";") if x.strip()]
    return out


def merged_path(current: str, fresh: list[str]) -> str:
    """`current` with the folders of `fresh` it lacks appended (compared without case and trailing backslash)."""
    have = {x.rstrip("\\/").lower() for x in current.split(os.pathsep) if x}
    extra = []
    for d in fresh:
        key = d.rstrip("\\/").lower()
        if key and key not in have:
            have.add(key)
            extra.append(d)
    return os.pathsep.join([x for x in [current, *extra] if x])


def refresh_path() -> list[str]:
    """Bring this process's PATH up to date with the registry. Returns the folders added."""
    fresh = registry_path()
    if not fresh:
        return []
    cur = os.environ.get("PATH", "")
    new = merged_path(cur, fresh)
    if new != cur:
        os.environ["PATH"] = new
    return new[len(cur):].lstrip(os.pathsep).split(os.pathsep) if new != cur else []
