"""项目信息 page backend: find the repository under any folder, recognise documents in the development branch,
add missing documents (committed to the development branch), register."""
from pathlib import Path

import pytest
import yaml

from orchestrator import folder_picker, gitops, projects
from orchestrator.web import Backend
from tests.test_gitops import TARGET, repo, sh, write  # noqa: F401  (fixture reuse)
from tests.test_web_backend import detected, home  # noqa: F401

UT = projects.DEFAULT_UNIT_TEST["root"]          # unit tests live here by default


def new_repo(path: Path, files: dict[str, str] | None = None, commit: bool = True) -> Path:
    path.mkdir(parents=True)
    sh(path, "init", "-q", "-b", "main")
    sh(path, "config", "user.name", "t"); sh(path, "config", "user.email", "t@example.invalid")
    for rel, text in (files or {"README.md": "x\n"}).items():
        write(path / rel, text)
    if commit:
        sh(path, "add", "-A"); sh(path, "commit", "-q", "-m", "init")
    return path


# ------------------------------------------------------------------ finding the repository
def test_folder_without_any_repository_is_rejected(tmp_path):
    (tmp_path / "plain" / "a" / "b").mkdir(parents=True)
    s = projects.scan(tmp_path / "plain")
    assert "不是 git 仓库" in s["fatal"] and "重新选择" in s["fatal"] and "git init" in s["fatal"] and s["repos"] == []
    assert projects.scan("")["fatal"] == "请先选择工程目录"
    assert "目录不存在" in projects.scan(tmp_path / "nope")["fatal"]


def test_repository_found_in_a_sub_folder(tmp_path):
    r = new_repo(tmp_path / "ws" / "group" / "fw")
    s = projects.scan(tmp_path / "ws")
    assert s["fatal"] == "" and s["repos"] == [r.as_posix()] and "子目录里找到" in s["note"]


def test_folder_inside_a_repository_uses_its_root(repo):
    s = projects.scan(repo / "src" / "button")
    assert s["repos"] == [Path(repo).as_posix()] and "仓库根目录" in s["note"]
    assert projects.scan(repo)["note"] == ""


def test_several_repositories_are_listed_for_the_user_to_choose(tmp_path):
    a, b = new_repo(tmp_path / "ws" / "a"), new_repo(tmp_path / "ws" / "b")
    new_repo(tmp_path / "ws" / "node_modules" / "x")                 # skipped
    s = projects.scan(tmp_path / "ws")
    assert s["repos"] == [a.as_posix(), b.as_posix()] and "2 个 git 仓库" in s["note"]


def test_a_linked_worktree_maps_to_its_main_repository(repo, tmp_path):
    sh(repo, "worktree", "add", "-q", str(tmp_path / "wt"), TARGET)
    assert projects.scan(tmp_path / "wt")["repos"] == [Path(repo).as_posix()]


def test_repository_without_a_commit_is_rejected(tmp_path, home):
    r = new_repo(tmp_path / "empty", commit=False)
    assert "还没有任何提交" in projects.inspect_repo(r, home)["fatal"]


# ------------------------------------------------------------------ recognising contents
def test_documents_are_looked_up_in_the_development_branch(tmp_path, home):
    r = new_repo(tmp_path / "fw", {"Makefile": "all:\n", "src/button/b.c": "", "docs/SRS.md": "# SRS\n",
                                   "docs/swdd/button/x.md": "", "docs/系统需求.docx": "", "unit_test/srs_test.md": ""})
    sh(r, "branch", "develop/v1")
    write(r / "docs" / "SAD.md", "# SAD (not committed)\n")                     # only in the working copy
    info = projects.inspect_repo(r, home)
    assert info["target_branch"] == "develop/v1" and info["fatal"] == ""
    srs, sad = info["docs"]["srs"], info["docs"]["sad"]
    assert srs["value"] == "" and srs["suggested"] == "docs/SRS.md" and srs["candidates"][0] == {"path": "docs/SRS.md", "in_branch": True}
    assert all("unit_test" not in c["path"] and "swdd" not in c["path"] for c in srs["candidates"])
    assert {"path": "docs/系统需求.docx", "in_branch": True} in srs["candidates"]          # Word: after Markdown
    assert srs["candidates"][-1]["path"].endswith(".docx")
    assert sad["value"] == "" and sad["candidates"] == [{"path": "docs/SAD.md", "in_branch": False}]
    assert not any("SAD" in p for p in info["problems"])                          # documents are optional
    # the branch already has docs/swdd: an existing swdd folder wins over the default aspice/swe.3 (2026-12-23)
    assert info["swdd_dir"] == "" and info["swdd_default"] == "docs/swdd" and info["module_roots"] == ["src"]
    assert info["builds"][0]["label"] == "Makefile" and info["build"]["command"]
    assert projects.doc_state(r, "develop/v1", "docs/SRS.md") == "branch"
    assert projects.doc_state(r, "develop/v1", "docs/SAD.md") == "commit"
    assert projects.doc_state(r, "develop/v1", "docs/none.md") == "missing"
    assert projects.doc_state(r, "develop/v1", "docs/系统需求.docx") == "convert"
    assert projects.doc_state(r, "develop/v1", "docs/x.pdf") == "bad_ext"
    assert projects.doc_state(r, "develop/v1", "") == "none"


def test_makefile_and_modules_come_from_the_development_branch(tmp_path, home):
    """The working copy may be on another branch (demo-fw: main lacked ext_wdg that develop/v0.1 has)."""
    r = new_repo(tmp_path / "fw", {"src/button/b.c": "", "src/main.c": "", "docs/SRS.md": "", "docs/SAD.md": ""})
    sh(r, "checkout", "-q", "-b", "develop/v1")
    write(r / "src" / "ext_wdg" / "w.c", ""); write(r / "Makefile", "all:\n")
    sh(r, "add", "-A"); sh(r, "commit", "-q", "-m", "dev only"); sh(r, "checkout", "-q", "main")
    info = projects.inspect_repo(r, home)
    assert info["target_branch"] == "develop/v1" and info["builds"] and info["build"]["command"]
    assert projects.modules_under(r, "develop/v1", ["src"]) == ["src/button", "src/ext_wdg"]
    assert projects.modules_under(r, "main", ["src"]) == ["src/button"]


def test_validate_requires_documents_in_the_development_branch(repo, home):
    d = detected(repo, home)
    write(repo / "docs" / "SAD2.md", "# new\n")                                 # untracked
    d["docs"] = {**d["docs"], "sad": "docs/SAD2.md"}
    assert any("开发分支 develop/v0.1 里没有" in p for p in projects.validate_project(d))
    assert projects.validate_project(d, pending={"docs/SAD2.md"}) == []
    d["docs"]["sad"] = "docs/SAD.docx"
    assert any("Markdown" in p for p in projects.validate_project(d))


def test_where_a_dropped_document_goes(repo, tmp_path):
    assert projects.doc_target(repo, "SAD.md", str(repo / "design" / "SAD.md"), []) == "design/SAD.md"
    assert projects.doc_target(repo, "SAD.md", str(tmp_path / "SAD.md"), ["spec/SRS.md"]) == "spec/SAD.md"
    assert projects.doc_target(repo, "SAD.md", None, []) == "docs/SAD.md"


# ------------------------------------------------------------------ committing documents
def test_commit_files_without_touching_the_main_working_copy(repo):
    head, status = sh(repo, "rev-parse", "HEAD"), sh(repo, "status", "--porcelain")
    new = gitops.commit_files(repo, TARGET, {"docs/SAD.md": "# SAD\r\n中文\n".encode()}, "add sad")
    assert gitops.exists_in(repo, TARGET, "docs/SAD.md") and sh(repo, "rev-parse", TARGET) == new
    assert sh(repo, "rev-parse", "HEAD") == head and sh(repo, "status", "--porcelain") == status
    assert gitops.commit_files(repo, TARGET, {"docs/SAD.md": "# SAD\r\n中文\n".encode()}, "again") == new   # no-op


def test_commit_files_on_a_checked_out_branch_commits_only_those_files(repo):
    write(repo / "src" / "main.c", "int main(void) { return 2; }\n")             # user's own uncommitted change
    new = gitops.commit_files(repo, "main", {"docs/SRS.md": b"# SRS\n"}, "add srs")
    assert sh(repo, "rev-parse", "HEAD") == new and gitops.exists_in(repo, "main", "docs/SRS.md")
    assert sh(repo, "status", "--porcelain") == "M src/main.c"                    # left alone, not committed


# ------------------------------------------------------------------ saving from the page
def test_save_commits_new_documents_then_registers(repo, home):
    b = Backend(home)
    d = detected(repo, home)
    d["docs"] = {**d["docs"], "sad": "docs/arch/SAD_v2.md"}
    uploads = {"docs/arch/SAD_v2.md": b"# SAD v2\n"}
    assert list(b.doc_files(d, uploads)[1]) == ["docs/arch/SAD_v2.md"]
    name, problems, sha = b.save_project_info(d, uploads)
    assert (name, problems) == ("demo", []) and sha
    assert gitops.exists_in(repo, TARGET, "docs/arch/SAD_v2.md")
    assert not (repo / "docs" / "arch").exists()                                 # main working copy untouched
    assert b.cfg()["projects"]["demo"]["docs"]["sad"] == "docs/arch/SAD_v2.md"
    assert b.project_rows()[0]["status"] == "✔ 可用"


def test_save_refuses_name_clash_handwritten_and_double_registration(repo, home, tmp_path):
    b = Backend(home)
    b.register_project(detected(repo, home))
    other = new_repo(tmp_path / "other", {"docs/SRS.md": "", "docs/SAD.md": "", "Makefile": "", "src/a/a.c": ""})
    d2 = {**detected(other, home), "name": "demo"}
    assert "已被另一个工程使用" in b.save_project_info(d2)[1][0]
    assert "已经登记为工程 demo" in b.save_project_info({**detected(repo, home), "name": "demo2"})[1][0]
    cfg = yaml.safe_load(home.config.read_text(encoding="utf-8"))
    cfg["projects"] = {"hand": {"repo": other.as_posix()}}
    home.config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert "写在 projects.yaml 里" in b.save_project_info({**detected(other, home), "name": "hand"})[1][0]
    assert b.project_view(other.as_posix())["readonly"] is True


def test_project_view_shows_registered_settings(repo, home):
    b = Backend(home)
    d = detected(repo, home)
    d["build"] = {"command": "make -j4", "clean_command": "make clean", "timeout_s": 600}
    b.register_project(d)
    v = b.project_view(projects.scan(repo / "src")["repos"][0])
    assert v["registered"] == "demo" and v["build"]["command"] == "make -j4" and v["docs"]["sad"]["value"] == "docs/SAD.md"


def test_only_one_native_dialog_at_a_time():
    with folder_picker._lock:
        assert folder_picker.pick_folder() == folder_picker.BUSY
        assert folder_picker.pick_file() == folder_picker.BUSY


def test_entry_pages_preselect_the_last_project_and_flag_an_unsaved_one(repo, home, tmp_path):
    """Feedback: a folder recognised on 项目信息 but never saved was expected on the entry page (lesson 28)."""
    b = Backend(home, kick=lambda h: "kicked")
    other = new_repo(tmp_path / "other", {"docs/SRS.md": "", "src/a/a.c": ""})
    b.register_project({**detected(other, home), "name": "aaa"})
    b.register_project(detected(repo, home))                    # "demo", saved last
    assert b.default_project() == "demo"
    fresh = new_repo(tmp_path / "fresh", {"src/x/x.c": ""})
    view = b.project_view(fresh.as_posix())
    b.remember_view(view)                                       # recognised, not saved
    assert b.unsaved_repo() == fresh.as_posix() and b.default_project() == "demo"
    b.remember_view(b.project_view(other.as_posix()))           # looking at a registered project selects it
    assert b.default_project() == "aaa" and b.unsaved_repo() == ""
    b.remember_view(view)
    b.save_project_info({**detected(fresh, home), "name": "fresh"})
    assert b.default_project() == "fresh" and b.unsaved_repo() == ""
    b.submit({"description": "x", "type": "功能需求", "verification_criteria": "y"}, "demo")
    assert b.default_project() == "demo"
    # no 当前工程 in the top bar any more (2026-12-23): choosing a 所属工程 on a new-task page is the next default
    b.use_project("aaa")
    assert b.default_project() == "aaa"
    b.use_project("not-registered")
    assert b.default_project() == "aaa"
    b.set_ui_state(entry_project="fresh")                       # stored by earlier versions: no longer decides
    assert b.default_project() == "aaa"


# ------------------------------------------------------------------ SWDD 软件详设 / SWUV 软件单元验证 folders
def test_typed_or_picked_folder_becomes_relative_to_the_repository(repo, tmp_path):
    full = Path(repo) / "文档" / "swdd"
    assert projects.repo_dir(repo, str(full)) == "文档/swdd"                      # need not exist yet
    assert projects.repo_dir(repo, f'"{full}"') == "文档/swdd"
    assert projects.repo_dir(repo, ".\\docs\\swdd\\") == "docs/swdd"
    for outside in (str(tmp_path / "elsewhere"), str(repo), str(Path(repo) / ".git"), "../x", "/abs", ".git/x"):
        assert projects.dir_state(repo, TARGET, projects.repo_dir(repo, outside)) == "bad", outside


def test_missing_output_folders_are_created_when_the_project_is_saved(repo, home):
    b = Backend(home)
    before = sh(repo, "status", "--porcelain")
    d = {**detected(repo, home), "name": "demo"}
    d["docs"] = {**d["docs"], "swdd_dir": str(Path(repo) / "设计" / "swdd")}
    d["unit_test"] = {"root": "verify/swuv", "deliverables": False}
    assert projects.dir_state(repo, TARGET, "verify/swuv") == "new"
    name, problems, _ = b.save_project_info(d)
    assert (name, problems) == ("demo", []) and b.created_dirs == ["设计/swdd", "verify/swuv"]
    assert (Path(repo) / "设计" / "swdd").is_dir() and (Path(repo) / "verify" / "swuv").is_dir()
    saved = yaml.safe_load((home.projects_dir / "demo.yaml").read_text(encoding="utf-8"))
    assert saved["docs"]["swdd_dir"] == "设计/swdd" and saved["unit_test"]["root"] == "verify/swuv"
    assert sh(repo, "status", "--porcelain") == before                           # git does not see empty folders
    assert b.save_project_info(d)[1] == [] and b.created_dirs == []              # nothing left to create


def test_output_folder_blocked_by_a_file_is_refused_before_anything_is_saved(repo, home):
    write(Path(repo) / "taken", "x")
    d = {**detected(repo, home), "name": "demo", "unit_test": {"root": "taken/swuv", "deliverables": False}}
    name, problems, _ = Backend(home).save_project_info(d)
    assert name is None and "软件单元测试" in problems[0] and "已经是一个文件" in problems[0]
    assert not (home.projects_dir / "demo.yaml").exists()


def test_folder_that_is_only_in_the_development_branch_is_not_created_again(repo):
    sh(repo, "checkout", "-q", "-b", "other")
    sh(repo, "rm", "-rq", "src"); sh(repo, "commit", "-q", "-m", "no src")
    entry = {"repo": str(repo), "target_branch": TARGET, "docs": {"swdd_dir": "src/button"}}
    assert projects.dir_state(repo, TARGET, "src/button") == "exists"
    assert projects.create_output_dirs(entry) == ([], []) and not (Path(repo) / "src" / "button").exists()


# ------------------------------------------------------------------ document paths are empty until the user fills them
def test_empty_folders_are_saved_empty_and_not_created(repo, home):
    b = Backend(home)
    assert b.project_view(str(repo))["branch_unset"]        # not registered: the development branch is chosen first
    v = b.project_view(str(repo), TARGET)
    assert v["swdd_dir"] == "" and v["unit_test"]["root"] == "" and all(d["value"] == "" for d in v["docs"].values())
    d = {**detected(repo, home), "docs": {"srs": "", "sad": "", "swdd_dir": ""}, "unit_test": v["unit_test"]}
    assert b.save_project_info(d)[1] == [] and b.created_dirs == []
    assert not (Path(repo) / "aspice" / "swe.3").exists() and not (Path(repo) / UT).exists()
    assert not (Path(repo) / projects.DEFAULT_IT_ROOT).exists()
    saved = b.cfg()["projects"]["demo"]
    assert projects.swdd_dir(saved, repo, TARGET) == "aspice/swe.3" and projects.unit_test_root(saved) == UT
    assert projects.it_root(saved) == "aspice/swe.5"                        # 软件集成测试 (user request 2026-12-23)


def test_defaults_stored_by_earlier_versions_are_shown_empty_until_the_folder_exists(repo, home):
    b = Backend(home)
    projects.save_project(home, "demo", {**detected(repo, home), "docs": {"srs": "docs/SRS.md", "swdd_dir": "docs/swdd"},
                                         "unit_test": {"root": UT, "deliverables": False}})
    v = b.project_view(str(repo))
    # docs/swdd was the default until 2026-12-23: a project that stored it keeps it (registered values do not change)
    assert v["swdd_dir"] == "docs/swdd" and v["unit_test"]["root"] == "" and v["docs"]["srs"]["value"] == "docs/SRS.md"
    (Path(repo) / UT).mkdir(parents=True)
    assert b.project_view(str(repo))["unit_test"]["root"] == UT


def test_a_stored_unit_test_folder_other_than_the_default_is_shown_as_it_is_used(repo, home):
    """The default became aspice/swe.4 (2026-12-19): a project that stores unit_test keeps using it, and the page
    shows it instead of an empty field that would read as the default."""
    projects.save_project(home, "demo", {**detected(repo, home), "unit_test": {"root": "unit_test", "deliverables": False}})
    assert Backend(home).project_view(str(repo))["unit_test"]["root"] == "unit_test"


def test_empty_swdd_setting_uses_the_folder_that_is_already_there(tmp_path, home):
    r = new_repo(tmp_path / "fw", {"app/doc/SWDD/button/x.md": "", "src/button/b.c": ""})
    assert projects.swdd_dir({"docs": {"swdd_dir": ""}}, r, "main") == "app/doc/SWDD"
    assert projects.swdd_dir({"docs": {"swdd_dir": "mine"}}, r, "main") == "mine"
    assert projects.inspect_repo(r, home)["swdd_default"] == "app/doc/SWDD"


# ------------------------------------------------------------------ the page asks git each thing once
def test_project_view_runs_each_git_command_once_and_the_page_needs_none(repo, home, monkeypatch):
    import threading
    b = Backend(home)
    projects.save_project(home, "demo", {**detected(repo, home), "docs": {"srs": "docs/SRS.md", "swdd_dir": "docs/swdd"}})
    plain = b.project_view(str(repo))
    ran, lock, real = [], threading.Lock(), gitops._run

    def counted(cwd, args):
        with lock:
            ran.append(args)
        return real(cwd, args)
    monkeypatch.setattr(gitops, "_run", counted)
    results = {}
    assert b.project_view(str(repo), None, results) == plain
    assert len(ran) == len(set(ran))                                   # nothing asked twice
    ran.clear()
    with gitops.reuse(results):                                        # what drawing the page asks
        v = plain
        projects.doc_state(v["repo"], v["target_branch"], "docs/SRS.md", {})
        projects.modules_under(v["repo"], v["target_branch"], projects.module_roots({"module_roots": []}, v["repo"], v["target_branch"]))
    assert ran == []
    sh(repo, "branch", "develop/new")                                  # outside the block: read afresh
    assert "develop/new" in projects.local_branches(repo) and ran


def test_reuse_never_covers_commands_that_change_something(repo, monkeypatch):
    ran, real = [], gitops._run
    monkeypatch.setattr(gitops, "_run", lambda cwd, args: ran.append(args) or real(cwd, args))
    with gitops.reuse({}):
        for name in ("a", "b"):
            gitops.git(repo, "branch", name)
            gitops.git(repo, "branch", "-D", name)
        gitops.git(repo, "branch", "-D", "a", check=False)
        gitops.git(repo, "branch", "-D", "a", check=False)
    assert len(ran) == 6
