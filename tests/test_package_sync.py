"""Releasing into a git repository (package --dir): no zip, nothing committed, the user's own edits never overwritten."""
import pytest

from orchestrator import gitops
from orchestrator.package import PackageError, sync_dir
from tests.test_gitops import repo, sh, write  # noqa: F401  (fixture reuse)


@pytest.fixture
def dest(tmp_path):
    d = tmp_path / "release"
    d.mkdir()
    sh(d, "init", "-q", "-b", "master")
    sh(d, "config", "user.name", "u"); sh(d, "config", "user.email", "u@example.invalid")
    write(d / ".gitattributes", "*.cmd text eol=crlf\n")
    write(d / "Microsoft" / "cache", "x")                                # something that is not part of the release
    write(d / "src" / "old.c", "int old(void);\n")                      # a file an older release had
    sh(d, "add", "-A"); sh(d, "commit", "-qm", "previous release")
    return d


def sync(repo, dest, tmp_path):
    return sync_dir(dest, repo=repo, docs_src=tmp_path / "no-docs", markers=[])


def test_sync_writes_the_release_and_commits_nothing(tmp_path, repo, dest):
    notes = sync(repo, dest, tmp_path)
    assert (dest / "src" / "button" / "button.c").read_text() == "int button(void) { return 0; }\n"
    assert (dest / "VERSION").read_text().startswith("req-pipeline ")
    assert not (dest / "src" / "old.c").exists()                       # gone from the release: deleted
    assert (dest / "Microsoft" / "cache").exists() and (dest / ".gitattributes").exists()   # not ours: kept
    assert sh(dest, "log", "--oneline") .count("\n") == 0                # still only the user's commit
    assert "没有提交" in notes[-1]


def test_files_keep_the_line_endings_the_release_repo_has(tmp_path, repo, dest):
    """The source keeps main.c in CRLF, the release repository in LF: no whole-file diff from line endings."""
    (repo / "src" / "main.c").write_bytes(b"int main(void) { return 0; }\r\n")
    if gitops.is_dirty(repo):
        sh(repo, "commit", "-qam", "crlf")
    assert b"\r\n" in gitops.git_bytes(repo, "show", "HEAD:src/main.c")
    (dest / "src" / "main.c").write_bytes(b"int main(void) { return 0; }\n")
    write(dest / "go.cmd", "echo old\n")                                  # eol=crlf by .gitattributes
    sh(dest, "add", "-A"); sh(dest, "commit", "-qm", "lf")
    write(repo / "go.cmd", "echo new\n")
    sh(repo, "add", "-A"); sh(repo, "commit", "-qm", "cmd")
    sync(repo, dest, tmp_path)
    assert (dest / "src" / "main.c").read_bytes() == b"int main(void) { return 0; }\n"
    assert (dest / "go.cmd").read_bytes() == b"echo new\r\n"
    assert "src/main.c" not in sh(dest, "status", "--porcelain")


def test_a_second_sync_before_the_user_commits_is_fine(tmp_path, repo, dest):
    sync(repo, dest, tmp_path)
    write(repo / "src" / "main.c", "int main(void) { return 1; }\n")
    sh(repo, "commit", "-qam", "next")
    sync(repo, dest, tmp_path)                                           # the first sync's files are not "user edits"
    assert "return 1" in (dest / "src" / "main.c").read_text()


def test_the_users_uncommitted_edits_stop_the_sync(tmp_path, repo, dest):
    sync(repo, dest, tmp_path)
    sh(dest, "add", "-A"); sh(dest, "commit", "-qm", "release 2")
    write(dest / "src" / "main.c", "int main(void) { return 42; }\n")  # edited by hand in the release repo
    write(dest / "notes.txt", "mine\n")
    with pytest.raises(PackageError, match="改了还没提交") as e:
        sync(repo, dest, tmp_path)
    assert "src/main.c" in str(e.value) and "notes.txt" in str(e.value)
    assert "return 42" in (dest / "src" / "main.c").read_text()        # untouched
    assert gitops.is_dirty(dest)
