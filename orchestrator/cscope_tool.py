"""cscope on Windows: python -m orchestrator cscope [--from FILE] [--dir DIR]

swdd-generator finds callers / callees with cscope. Linux and macOS install it from the system package manager. On
Windows a native build already on the machine (e.g. cscope-win32 15.8a) only needs its folder on PATH; `req setup`
installs nothing then. Without one, this puts the MSYS2 build into a folder of its own:

- cscope.exe from the MSYS2 package (https://repo.msys2.org/msys/x86_64/cscope-*.pkg.tar.zst, unpacked with the
  tar.exe that ships with Windows 10 1803+);
- the two runtime libraries it needs (msys-2.0.dll, msys-ncursesw6.dll), copied from Git for Windows, which every
  workbench machine has;
- that folder appended to the user PATH, and the user variable TMPDIR set (the MSYS build looks for /tmp otherwise).

Limits of cscope 15.9 that callers have to live with:
- a database whose file paths contain a space cannot be read back ("File does not have expected format"), on every
  platform: `link_spaced_dirs` gives such folders a link without spaces;
- run outside an MSYS shell, `-q` (the inverted index) needs /bin/sh and sort and is skipped with a warning; the
  queries still work, a little slower on big projects;
- it opens no path written with backslashes, and in line mode (-l) it answers "Unable to search database" where 15.8
  says "cscope: 0 lines". What reads its answers is tried with both versions.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Callable

REPO = "https://repo.msys2.org/msys/x86_64/"
DLLS = ("msys-2.0.dll", "msys-ncursesw6.dll")
MANUAL = ("手动安装：从 https://repo.msys2.org/msys/x86_64/ 下载 cscope-<版本>-x86_64.pkg.tar.zst，"
          "运行 req cscope --from <下载的文件>；没有网络的电脑可以从已装好的电脑复制 cscope.exe，同样用 --from")


class CscopeError(RuntimeError):
    pass


def default_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / "cscope"


def find(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """cscope on PATH (brought up to date with the registry first: the server may run for days), else the copy
    `install` put in default_dir() -- also when the one on PATH does not start."""
    from orchestrator.winenv import refresh_path
    refresh_path()
    exe = which("cscope")
    p = default_dir() / "cscope.exe"
    if os.name != "nt" or not p.is_file():
        return exe
    return exe if exe and _runs(exe)[0] else str(p)


def _with_tmpdir(env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if env is None else env)
    if os.name == "nt" and not env.get("TMPDIR"):
        env["TMPDIR"] = env.get("TEMP") or env.get("TMP") or tempfile.gettempdir()
    return env


def tool_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """`env` (default: this process's) with what the Windows cscope needs: TMPDIR, and default_dir() on PATH when
    that is where it was installed (in front when the cscope found there does not start). Elsewhere `env` unchanged.
    Used for the agents' processes too."""
    env = _with_tmpdir(env)
    if os.name != "nt":
        return env
    d = default_dir()
    path = env.get("PATH") or env.get("Path") or ""
    if (d / "cscope.exe").is_file() and str(d).lower() not in [x.rstrip("\\").lower() for x in path.split(";")]:
        key = "PATH" if "PATH" in env or "Path" not in env else "Path"
        other = shutil.which("cscope", path=path)
        env[key] = ";".join([str(d), path] if other and not _runs(other)[0] else [x for x in (path, str(d)) if x])
    return env


_checked: dict[tuple[str, float], str] = {}               # the ones that work; a failure is tried again each time


def check(exe: str | None = None) -> tuple[bool, str]:
    """(usable, version or the reason)."""
    exe = exe or find()
    return _runs(exe) if exe else (False, "找不到 cscope")


def _runs(exe: str) -> tuple[bool, str]:
    """Runs `cscope -V`: a copy without its runtime libraries is on PATH but does not start (STATUS_DLL_NOT_FOUND)."""
    try:
        key = (exe, os.path.getmtime(exe))
    except OSError:
        key = (exe, 0.0)
    if key in _checked:
        return True, _checked[key]
    try:
        p = subprocess.run([exe, "-V"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=20, stdin=subprocess.DEVNULL, env=_with_tmpdir())
        text = (p.stdout + p.stderr).strip()
        if p.returncode == 0 and "version" in text:
            m = re.search(r"version\s+([\d.]+\w*)", text)
            res = (True, f"cscope {m.group(1)}" if m else text.splitlines()[-1].strip())
        elif p.returncode in (0xC0000135, -1073741515):
            res = (False, f"{exe} 缺少运行库（{'、'.join(DLLS)}）")
        else:
            res = (False, f"{exe} 运行失败（退出码 {p.returncode}）：{text[:120]}")
    except (OSError, subprocess.TimeoutExpired) as e:
        res = (False, f"{exe} 运行失败：{e}")
    if res[0]:
        _checked[key] = res[1]
    return res


HOW = ("处理办法：联网后在这台电脑上运行 req cscope；不能联网时，把下载好的 cscope 软件包或别的电脑上的 cscope.exe 拿来，"
       "运行 req cscope --from <文件>")
_installing = threading.Lock()


def ensure(say: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """`check`, installing cscope first when it is missing or does not start (user request 2026-12-30). Windows only:
    elsewhere the package manager needs administrator rights, so the command is named. (usable, version or the reason
    with what to do). Two callers at once install it once."""
    ok, why = check()
    if ok:
        return ok, why
    if os.name != "nt":
        return False, f"{why}。请先安装：Linux 用 sudo apt install cscope 或 sudo dnf install cscope，macOS 用 brew install cscope"
    with _installing:
        ok, why = check()
        if ok:
            return ok, why
        if say:
            say(f"{why}，正在自动安装 cscope")
        try:
            install()
        except (CscopeError, OSError, subprocess.SubprocessError) as e:
            text = str(e)
            return False, f"{why}；自动安装没有成功：{text}" + ("" if "--from" in text else f"。{HOW}")
        ok, now = check()
        if ok and say:
            say(f"cscope 已装好（{now}）")
        return ok, now if ok else f"{now}；已经自动安装过一次，仍然不能用。{HOW}"


# ------------------------------------------------------------------ paths with spaces
def link_spaced_dirs(files: list[str], link_root: Path) -> tuple[list[str], dict[str, str], list[str]]:
    """Paths cscope can read back: every folder that holds files and whose path has a space gets a link without
    spaces under `link_root` (a junction on Windows, no admin rights needed). Returns (paths, {link: real folder},
    files left out because their own name has a space or the link could not be made). Remove the links with
    `unlink_dirs` when done."""
    unlink_dirs(link_root)
    out, links, skipped = [], {}, []
    by_dir: dict[str, str] = {}
    for f in files:
        if " " not in f:
            out.append(f)
            continue
        parent, _, name = f.rpartition("/")
        if " " in name or " " in link_root.as_posix():
            skipped.append(f)
            continue
        if parent not in by_dir:
            link = link_root / f"d{len(by_dir) + 1}"
            by_dir[parent] = link.as_posix() if _make_link(link, Path(parent)) else ""
            if by_dir[parent]:
                links[by_dir[parent]] = parent
        if by_dir[parent]:
            out.append(f"{by_dir[parent]}/{name}")
        else:
            skipped.append(f)
    return out, links, skipped


def _make_link(link: Path, target: Path) -> bool:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            p = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
                               text=True, encoding="mbcs", errors="replace")
            return p.returncode == 0
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def unlink_dirs(link_root: Path) -> None:
    """Remove the links `link_spaced_dirs` made: the links only, never what they point to."""
    if not link_root.is_dir():
        return
    for p in link_root.iterdir():
        try:
            if os.name == "nt":
                os.rmdir(p)                 # a junction: removes the link, the target folder stays
            elif p.is_symlink():
                p.unlink()
        except OSError:
            pass
    try:
        link_root.rmdir()
    except OSError:
        pass


# ------------------------------------------------------------------ install (Windows)
def git_runtime(which: Callable[[str], str | None] = shutil.which) -> Path | None:
    """Git for Windows' usr\\bin, which holds the MSYS runtime libraries."""
    cands = []
    git = which("git")
    if git:
        cands += [p / "usr" / "bin" for p in list(Path(git).resolve().parents)[:3]]
    for env in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        if os.environ.get(env):
            cands += [Path(os.environ[env]) / "Git" / "usr" / "bin", Path(os.environ[env]) / "Programs" / "Git" / "usr" / "bin"]
    return next((c for c in cands if all((c / d).is_file() for d in DLLS)), None)


def _vkey(name: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", name))


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:        # noqa: S310 - fixed https URL
        return r.read()


def download_package(dest: Path, fetch: Callable[[str], bytes] = _fetch) -> Path:
    """The newest cscope package of the MSYS2 repository, saved into `dest`."""
    try:
        index = fetch(REPO).decode("utf-8", "replace")
    except Exception as e:                                       # noqa: BLE001 - network errors of every kind
        raise CscopeError(f"下载失败（{REPO}）：{e}。{MANUAL}") from e
    names = sorted(set(re.findall(r"cscope-[\d.]+-\d+-x86_64\.pkg\.tar\.zst", index)), key=_vkey)
    if not names:
        raise CscopeError(f"{REPO} 里没有找到 cscope 软件包。{MANUAL}")
    try:
        data = fetch(REPO + names[-1])
    except Exception as e:                                       # noqa: BLE001
        raise CscopeError(f"下载 {names[-1]} 失败：{e}。{MANUAL}") from e
    dest.mkdir(parents=True, exist_ok=True)
    (dest / names[-1]).write_bytes(data)
    return dest / names[-1]


def extract_exe(pkg: Path, work: Path) -> Path:
    """cscope.exe out of an MSYS2 package (.pkg.tar.zst) with the tar.exe of Windows (bsdtar, reads zstd)."""
    tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
    tar_cmd = str(tar) if tar.is_file() else (shutil.which("tar") or "tar")
    work.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([tar_cmd, "-xf", str(pkg), "-C", str(work), "usr/bin/cscope.exe"], capture_output=True,
                       text=True, encoding="mbcs" if os.name == "nt" else "utf-8", errors="replace")
    exe = work / "usr" / "bin" / "cscope.exe"
    if p.returncode != 0 or not exe.is_file():
        raise CscopeError(f"解压 {pkg.name} 失败：{(p.stderr or p.stdout).strip()[:200]}。Windows 自带的 tar 需要"
                          "Windows 10 1803 以上；也可以用 7-Zip 解出 usr/bin/cscope.exe，再运行 req cscope --from <cscope.exe>")
    return exe


def _user_env_set(name: str, value: str | None = None, append_path: str | None = None) -> str:
    """Set a user environment variable (HKCU\\Environment) and tell running programs. Returns what was done."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
        try:
            cur, typ = winreg.QueryValueEx(k, name)
        except FileNotFoundError:
            cur, typ = "", winreg.REG_EXPAND_SZ if name.lower() == "path" else winreg.REG_SZ
        if append_path is not None:
            parts = [x for x in str(cur).split(";") if x]
            if append_path.rstrip("\\").lower() in [x.rstrip("\\").lower() for x in parts]:
                return f"用户 PATH 里已有 {append_path}"
            winreg.SetValueEx(k, name, 0, typ, ";".join(parts + [append_path]))
            msg = f"已把 {append_path} 加进用户 PATH"
        else:
            if cur:
                return f"用户环境变量 {name} 已设置（{cur}），未改动"
            winreg.SetValueEx(k, name, 0, typ, value)
            msg = f"已设置用户环境变量 {name}={value}"
    try:                                     # WM_SETTINGCHANGE: Explorer reloads the environment for new programs
        import ctypes
        res = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 5000, ctypes.byref(res))
    except Exception:                        # noqa: BLE001 - only a courtesy; a new login picks it up anyway
        pass
    return msg


def _verify(exe: Path) -> None:
    """Build a database of two small files and ask who calls what."""
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "a.c").write_text("void B_Run(void);\nvoid A_Main(void)\n{\n    B_Run();\n}\n", encoding="utf-8")
        (d / "b.c").write_text("void B_Run(void)\n{\n}\n", encoding="utf-8")
        (d / "list.files").write_text(f"{(d / 'a.c').as_posix()}\n{(d / 'b.c').as_posix()}\n", encoding="ascii")
        env = tool_env()
        kw = dict(capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                  stdin=subprocess.DEVNULL, env=env, cwd=t)
        b = subprocess.run([str(exe), "-bk", "-i", "list.files", "-f", "db.out"], **kw)
        q = subprocess.run([str(exe), "-d", "-f", "db.out", "-L3", "B_Run"], **kw)
    if "A_Main" not in q.stdout:
        raise CscopeError(f"安装后试运行失败：{(b.stderr + q.stderr + q.stdout).strip()[:300]}")


def install(dest: Path | None = None, source: str | Path | None = None, *, fetch: Callable[[str], bytes] = _fetch,
            which: Callable[[str], str | None] = shutil.which, set_env: bool = True, verify: bool = True) -> list[str]:
    """Install cscope for Windows into `dest` (default %LOCALAPPDATA%\\Programs\\cscope). `source`: an MSYS2
    package (.pkg.tar.zst) or a cscope.exe to use instead of downloading."""
    if os.name != "nt":
        raise CscopeError("这个命令只用于 Windows；Linux 用 apt / dnf install cscope，macOS 用 brew install cscope")
    dest = Path(dest) if dest else default_dir()
    runtime = git_runtime(which)
    if not runtime:
        raise CscopeError(f"没找到 Git for Windows 的运行库（{'、'.join(DLLS)}）：先安装 Git for Windows（https://git-scm.com）")
    out = []
    with tempfile.TemporaryDirectory() as t:
        work = Path(t)
        src = Path(source) if source else None
        if src and not src.is_file():
            raise CscopeError(f"文件不存在：{src}")
        if src and src.suffix.lower() == ".exe":
            exe = src
        else:
            pkg = src or download_package(work, fetch)
            out.append(f"已下载 {pkg.name}" if not src else f"使用 {pkg}")
            exe = extract_exe(pkg, work / "x")
        dest.mkdir(parents=True, exist_ok=True)
        if exe.resolve() != (dest / "cscope.exe").resolve():
            shutil.copy2(exe, dest / "cscope.exe")
    for d in DLLS:
        shutil.copy2(runtime / d, dest / d)
    out.append(f"cscope 已放到 {dest}（运行库取自 {runtime}）")
    if set_env:
        out.append(_user_env_set("Path", append_path=str(dest)))
        out.append(_user_env_set("TMPDIR", value=os.environ.get("TEMP") or tempfile.gettempdir()))
    os.environ.setdefault("TMPDIR", os.environ.get("TEMP") or tempfile.gettempdir())
    if verify:
        _verify(dest / "cscope.exe")
        out.append("试运行通过：能建库、能查调用者")
    _checked.clear()
    out.append("软件研发工作台不用重启就能用；已经打开的终端要重新打开")
    return out
