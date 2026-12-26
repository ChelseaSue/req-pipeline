"""One source for the skills (user decision 2026-12-26): the skills repository. The program's skills/<name> and the
agents' ~/.claude/skills/<name>, ~/.codex/skills/<name> become links to it (junctions on Windows), copies are backed
up first; the release package takes the linked skills from the repository's committed content."""
import io
import subprocess
import zipfile
from pathlib import Path

import pytest

from orchestrator import package, skills_sync
from orchestrator.config import Home


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def skill(root: Path, name: str, text: str = "v1") -> Path:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n{text}\n", encoding="utf-8")
    return root / name


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = tmp_path / "skillsrepo"
    skill(repo / "skills", "a")
    skill(repo / "skills" / "pack" / "skills", "b")                       # kept as a git symbolic link
    (repo / "skills" / "b").write_text("pack/skills/b", encoding="utf-8")
    prog = tmp_path / "prog"
    skill(prog / "skills", "a").joinpath("SKILL.md").write_bytes(
        (repo / "skills" / "a" / "SKILL.md").read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))  # same, CRLF
    claude, codex = tmp_path / "claude", tmp_path / "codex"
    skill(claude, "a", "edited in the installed copy")
    (claude / "a" / "extra.md").write_text("only here", encoding="utf-8")
    skill(claude, "b")
    skill(claude, "mine")                                                  # not in the repository: left alone
    monkeypatch.setattr(skills_sync, "SOURCE", prog / "skills")
    monkeypatch.setattr(skills_sync, "BUNDLED", ("a",))
    monkeypatch.setattr(skills_sync, "targets", lambda: {"claude": claude, "codex": codex})
    return repo, prog, claude, codex, Home(tmp_path / "home")


def test_everything_links_to_the_repository_and_copies_are_backed_up(world):
    repo, prog, claude, codex, h = world
    lines = skills_sync.link(h, repo)
    for p in (prog / "skills" / "a", claude / "a", codex / "a"):
        assert skills_sync.is_link(p) and skills_sync.same_place(p, repo / "skills" / "a"), p
    assert skills_sync.same_place(claude / "b", repo / "skills" / "pack" / "skills" / "b")
    assert not skills_sync.is_link(claude / "mine") and not (codex / "b").exists()     # not installed there
    edited = next(x for x in lines if x.startswith("claude  a"))
    assert "原副本备份到" in edited and "不同的文件：SKILL.md、extra.md" in edited
    backup = Path(edited.split("原副本备份到 ")[1].split("）")[0])
    assert (backup / "extra.md").read_text(encoding="utf-8") == "only here"
    program = next(x for x in lines if x.startswith("program a"))
    assert "不一致" not in program                                         # CRLF only: the same
    assert skills_sync.skills_repo() == repo
    # one place changed, every place has it
    (claude / "a" / "SKILL.md").write_text("changed through Claude's link", encoding="utf-8")
    assert (repo / "skills" / "a" / "SKILL.md").read_text(encoding="utf-8") == "changed through Claude's link"
    assert (prog / "skills" / "a" / "SKILL.md").read_text(encoding="utf-8") == "changed through Claude's link"
    again = skills_sync.link(h, repo)
    assert all("已一致" in x for x in again), again
    assert {s for _, _, s in skills_sync.check()} == {"linked"}
    assert all("已一致" in x for x in skills_sync.sync(h))                 # sync links when the source is linked


def test_removing_a_link_keeps_what_it_points_at(world):
    repo, prog, claude, codex, h = world
    skills_sync.link(h, repo)
    skills_sync.remove_link(claude / "a")
    assert not (claude / "a").exists() and (repo / "skills" / "a" / "SKILL.md").is_file()


def test_a_repository_without_the_workbench_skills_is_refused(world, tmp_path):
    _, _, _, _, h = world
    (tmp_path / "empty" / "skills").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="没有工作台要用的 skill：a"):
        skills_sync.link(h, tmp_path / "empty")


def test_the_package_takes_linked_skills_from_the_repository_commit(world, monkeypatch):
    repo, prog, claude, codex, h = world
    git(repo.parent, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "skills")
    skills_sync.link(h, repo)
    (repo / "skills" / "a" / "draft.md").write_text("not committed", encoding="utf-8")
    entries, notes, commit = package._skill_entries(prog)
    assert set(entries) == {"req-pipeline/skills/a/SKILL.md"}
    assert entries["req-pipeline/skills/a/SKILL.md"].replace(b"\r\n", b"\n").startswith(b"---\nname: a")
    assert commit == git(repo, "rev-parse", "--short", "HEAD")
    assert any("没提交的改动" in n and "draft.md" in n for n in notes)
