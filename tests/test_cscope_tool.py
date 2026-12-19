"""cscope on Windows: download / unpack / runtime libraries / environment, and paths with spaces (lesson 70)."""
import os
from pathlib import Path

import pytest

from orchestrator import cscope_tool as ct

windows = pytest.mark.skipif(os.name != "nt", reason="the MSYS2 build of cscope is only installed on Windows")


def test_the_newest_package_is_downloaded(tmp_path):
    index = ('<a href="cscope-15.9-2-x86_64.pkg.tar.zst">x</a> <a href="cscope-15.9-10-x86_64.pkg.tar.zst">y</a>'
             '<a href="cscope-15.9-3-x86_64.pkg.tar.zst.sig">s</a>')
    got = []

    def fetch(url):
        got.append(url)
        return index.encode() if url == ct.REPO else b"pkg"
    p = ct.download_package(tmp_path, fetch)
    assert p.name == "cscope-15.9-10-x86_64.pkg.tar.zst" and p.read_bytes() == b"pkg"   # 10 > 3 > 2, not by text
    with pytest.raises(ct.CscopeError, match="--from"):                                # offline: how to do it by hand
        ct.download_package(tmp_path, lambda url: (_ for _ in ()).throw(OSError("no network")))


@windows
def test_install_copies_the_exe_and_the_git_runtime_and_is_found_before_path_reloads(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    git = tmp_path / "Git"
    (git / "cmd").mkdir(parents=True); (git / "cmd" / "git.exe").write_bytes(b"")
    (git / "usr" / "bin").mkdir(parents=True)
    for d in ct.DLLS:
        (git / "usr" / "bin" / d).write_bytes(b"dll")
    exe = tmp_path / "cscope.exe"
    exe.write_bytes(b"exe")
    which = lambda name: str(git / "cmd" / "git.exe") if name == "git" else None
    lines = ct.install(source=exe, which=which, set_env=False, verify=False)
    dest = ct.default_dir()
    assert dest == tmp_path / "local" / "Programs" / "cscope"
    assert {p.name for p in dest.iterdir()} == {"cscope.exe", *ct.DLLS} and any("运行库取自" in x for x in lines)
    assert ct.find(lambda name: None) == str(dest / "cscope.exe")                  # not on PATH yet
    env = ct.tool_env({"PATH": r"C:\Windows", "TEMP": r"C:\t"})
    assert env["TMPDIR"] == r"C:\t" and env["PATH"].endswith(";" + str(dest))       # what the agents get
    assert ct.tool_env({"PATH": str(dest), "TMPDIR": r"D:\x"}) == {"PATH": str(dest), "TMPDIR": r"D:\x"}
    for var in ("ProgramFiles", "ProgramW6432"):
        monkeypatch.setenv(var, str(tmp_path / "empty"))
    with pytest.raises(ct.CscopeError, match="Git for Windows"):                   # no Git: says what to install
        ct.install(source=exe, which=lambda name: None, set_env=False, verify=False)


def test_folders_with_spaces_get_links_and_only_the_links_are_removed(tmp_path):
    """cscope 15.9 cannot read back a database whose file paths contain a space."""
    src = tmp_path / "proj"
    (src / "My Module").mkdir(parents=True)
    (src / "My Module" / "a.c").write_text("int a;\n", encoding="utf-8")
    (src / "My Module" / "b c.c").write_text("int b;\n", encoding="utf-8")
    (src / "plain.c").write_text("int p;\n", encoding="utf-8")
    files = [(src / "My Module" / "a.c").as_posix(), (src / "My Module" / "b c.c").as_posix(), (src / "plain.c").as_posix()]
    links = tmp_path / "run" / "cs"
    out, path_map, left = ct.link_spaced_dirs(files, links)
    assert (src / "plain.c").as_posix() in out and not any(" " in f for f in out)
    assert path_map == {(links / "d1").as_posix(): (src / "My Module").as_posix()}
    assert (links / "d1" / "a.c").read_text(encoding="utf-8") == "int a;\n"          # the link reaches the file
    assert left == [(src / "My Module" / "b c.c").as_posix()]                      # its own name has a space
    ct.unlink_dirs(links)
    assert not links.exists() and (src / "My Module" / "a.c").is_file()            # the sources stay


@windows
def test_path_folders_added_after_the_parent_started_are_picked_up(monkeypatch):
    """Lesson 71: the server restarts itself, so it kept the PATH of its first start and missed a folder added since."""
    from orchestrator import winenv
    sep = os.pathsep
    cur = sep.join([r"D:\prog\.venv\Scripts", r"C:\Windows"])
    assert winenv.merged_path(cur, [r"C:\Windows\\", r"C:\Users\u\bin"]) == cur + sep + r"C:\Users\u\bin"
    monkeypatch.setenv("PATH", cur)
    monkeypatch.setattr(winenv, "registry_path", lambda: [r"c:\windows", r"C:\Users\u\bin"])
    assert winenv.refresh_path() == [r"C:\Users\u\bin"]
    assert os.environ["PATH"].split(sep)[0] == r"D:\prog\.venv\Scripts"             # its own order is kept
    assert winenv.refresh_path() == []                                             # nothing twice
