"""Several branches of one repository (user decision 2026-12-24): a project is one branch of a repository, registered
once per branch; a new task picks the project and so the branch. Design and verification tasks work in their own
worktree, a detached checkout of the project's branch (the branch stays free, the repository folder is untouched),
commit what they produced back to that branch without overwriting anyone's change, and remove the worktree."""
import subprocess
from pathlib import Path

import yaml

from orchestrator import gitops, housekeeping, projects
from orchestrator import integrate as iz
from orchestrator import verify as vz
from orchestrator.config import Home, load_config
from orchestrator.design import DesignFlow, DesignStore, bind_project, merge_scan, scan
from orchestrator.fake import FakeVerifyScripts, fake_design_runner, fake_verify_runner
from orchestrator.web import Backend
from tests.test_design import FakeScripts, run_all
from tests.test_gitops import TARGET, commit_on, repo, sh, write  # noqa: F401  (fixture reuse)
from tests.test_integrate import env, new_task  # noqa: F401
from tests.test_web_backend import detected, home  # noqa: F401

HARA = {"hara": {"choice": "na", "text": ""}}


# ------------------------------------------------------------------ 项目信息: one project per branch
def test_each_branch_of_a_repository_is_its_own_project(repo, home, tmp_path):
    b = Backend(home)
    assert b.save_project_info(detected(repo, home))[1] == []                      # "demo" on develop/v0.1
    # 新建项目 on the same folder: the branch is chosen by hand (user request 2026-12-24), registered ones are marked
    pick = b.project_view(str(repo), new=True)
    assert pick["branch_unset"] and pick["target_branch"] == "" and pick["registered"] == "" and pick["name"] == ""
    assert set(pick["branches"]) == {"main", TARGET} and pick["taken"] == {TARGET: "demo"} and "docs" not in pick
    view = b.project_view(str(repo), "main", new=True)                            # chosen: recognised for that branch
    assert view["registered"] == "" and view["target_branch"] == "main" and not view.get("branch_unset")
    assert view["name"] == "repo-main" and view["worktree_root"].endswith("worktrees/repo-main")
    second = {**detected(repo, home), "name": view["name"], "target_branch": "main",
              "worktree_root": view["worktree_root"]}
    assert b.save_project_info(second)[:2] == ("repo-main", [])
    # the same branch again, under another name
    again = b.save_project_info({**second, "name": "other"})[1]
    assert again and f"分支 main 已经登记为工程 repo-main" in again[0]
    # each project opens with its own settings, not the repository's first one
    assert b.project_view(str(repo), name="demo")["target_branch"] == TARGET
    assert b.project_view(str(repo), name="repo-main")["registered"] == "repo-main"
    assert b.project_view(str(repo), "main")["registered"] == "repo-main"
    # every branch registered: all of them are marked
    assert b.project_view(str(repo), new=True)["taken"] == {TARGET: "demo", "main": "repo-main"}
    # one worktree root per project: the build wrapper (_build) of one project lives there
    sh(repo, "branch", "feat/x")
    third = {**second, "name": "", "target_branch": "feat/x", "worktree_root": b.cfg()["projects"]["demo"]["worktree_root"]}
    clash = b.save_project_info(third)[1]
    assert clash and "worktree 根目录和工程 demo 的相同" in clash[0] and "worktrees/repo-feat-x" in clash[0]
    # an unsaved branch is remembered as such, a saved one is not
    b.remember_view(b.project_view(str(repo), "feat/x"))
    assert b.unsaved_repo() == Path(repo).as_posix()
    b.remember_view(b.project_view(str(repo), "main"))
    assert b.unsaved_repo() == "" and b.default_project() == "repo-main"
    # 取消新建: nothing saved, the unregistered branch is forgotten, the page goes back to the project shown before
    b.remember_view(b.project_view(str(repo), "feat/x"))
    assert b.cancel_new_project() == "repo-main" and b.unsaved_repo() == ""
    assert "repo-feat-x" not in b.cfg()["projects"]


def test_projects_yaml_entries_of_one_repository_get_a_worktree_root_each(tmp_path, repo):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    h.config.write_text(yaml.safe_dump({"projects": {
        "a": {"repo": str(repo), "target_branch": "main"}, "b": {"repo": str(repo), "target_branch": TARGET},
        "solo": {"repo": str(tmp_path / "solo-repo"), "target_branch": "main"}}}), encoding="utf-8")
    p = load_config(h.config)["projects"]
    assert p["a"]["worktree_root"].endswith("worktrees/a") and p["b"]["worktree_root"].endswith("worktrees/b")
    assert p["solo"]["worktree_root"].endswith("worktrees/solo-repo")          # alone: named after the repository


# ------------------------------------------------------------------ design tasks in their own worktree
def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def two_branches(tmp_path: Path, runner=None):
    """fw with develop and feature (different SRS), registered as two projects; the folder has main checked out."""
    r = tmp_path / "fw"
    for rel, text in {"src/ModA/a.c": "int a;\n", "docs/SRS.md": "# SRS develop\n", "docs/SAD.md": "# SAD develop\n"}.items():
        write(r / rel, text)
    git(r.parent, "init", "-q", "-b", "main", str(r))
    git(r, "config", "user.name", "t"); git(r, "config", "user.email", "t@t")
    git(r, "add", "-A"); git(r, "commit", "-q", "-m", "base")
    git(r, "branch", "develop")
    git(r, "branch", "feature")
    commit_on(r, "feature", "docs/SRS.md", "# SRS feature\n", "feature srs")
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    projs = {}
    for name, branch in (("fw-develop", "develop"), ("fw-feature", "feature")):
        projs[name] = {"repo": r.as_posix(), "target_branch": branch, "module_roots": ["src"],
                       "docs": {"srs": "docs/SRS.md", "sad": "docs/SAD.md"}, "worktree_root": (tmp_path / "wt" / name).as_posix()}
        projects.save_project(h, name, projs[name])
    cfg = {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}, "projects": projs}
    store = DesignStore(h)
    return r, h, cfg, store, DesignFlow(store, cfg, runner=runner or fake_design_runner, scripts=FakeScripts())


def sad_task(store, cfg, name):
    p = cfg["projects"][name]
    found = scan("sad", p["repo"], p)["inputs"]
    for key, f in (("chip_spec", "MCU 参考手册.pdf"), ("hsi", "HSI.xlsx"), ("comm_matrix", "CAN_Matrix.xlsx")):
        out = Path(p["repo"]).parent / "customer" / f      # required inputs, kept outside the repository
        out.parent.mkdir(exist_ok=True)
        out.write_bytes(b"x")
        found[key] = [out.as_posix()]
    t = store.create(kind="sad", title="诊断", project=name, root=p["repo"], word=False,
                     inputs=merge_scan({}, found), prefix="fw")
    bind_project(t, p)
    store.save(t)
    return t


AUTOSAR = {"autosar": {"choice": "decision", "text": "不采用 AUTOSAR"}, "hara": {"choice": "na", "text": ""}}


def test_design_tasks_on_two_branches_read_and_commit_their_own_branch(tmp_path):
    prompts = []

    def runner(agent, spec, prompt, **kw):
        prompts.append(prompt)
        return fake_design_runner(agent, spec, prompt, **kw)
    r, h, cfg, store, flow = two_branches(tmp_path, runner)
    a, b = sad_task(store, cfg, "fw-develop"), sad_task(store, cfg, "fw-feature")
    flow.confirm(a["id"], AUTOSAR)
    flow.confirm(b["id"], AUTOSAR)
    run_all(flow)
    a, b = store.load(a["id"]), store.load(b["id"])
    assert a["status"] == b["status"] == "done", (a.get("fail_reason"), b.get("fail_reason"))
    jobs = [Path(p.split("任务文件：")[1].split("。")[0]).read_text(encoding="utf-8") for p in prompts if "任务文件：" in p]
    assert any("develop" in j and "/wt/fw-develop/" in j for j in jobs) and any("/wt/fw-feature/" in j for j in jobs)
    assert a["results"]["published"]["branch"] == "develop" and b["results"]["published"]["branch"] == "feature"
    assert "（假）" in git(r, "show", "develop:docs/SAD.md") and "（假）" in git(r, "show", "feature:docs/SAD.md")
    assert git(r, "show", "feature:docs/SRS.md") == "# SRS feature"                 # its own SRS was the input
    assert git(r, "branch", "--show-current") == "main" and git(r, "status", "--porcelain") == ""
    assert not (tmp_path / "wt" / "fw-develop" / a["id"]).exists() and not (tmp_path / "wt" / "fw-feature" / b["id"]).exists()
    assert gitops.worktrees(r) and all(not Path(x["worktree"]).name.startswith("DS-") for x in gitops.worktrees(r))


def test_a_change_to_the_same_file_meanwhile_is_not_overwritten(tmp_path):
    def runner(agent, spec, prompt, **kw):
        res = fake_design_runner(agent, spec, prompt, **kw)
        commit_on(r, "develop", "docs/SAD.md", "# SAD changed by a colleague\n", "someone else")      # while the task generated
        return res
    r, h, cfg, store, flow = two_branches(tmp_path, runner)
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], AUTOSAR)
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "review" and "有了别的提交：docs/SAD.md" in t["accept_error"]       # refused on 验收通过
    assert git(r, "show", "develop:docs/SAD.md") == "# SAD changed by a colleague"                # not overwritten
    wt = Path(t["work"]["worktree"])
    assert "临时工作目录" in t["accept_error"] and "（假）" in (wt / "docs/SAD.md").read_text(encoding="utf-8")
    flow.cancel(t["id"])                                                          # cancelled: the worktree goes
    assert not wt.exists() and store.load(t["id"])["work"]["removed"]


def test_a_change_to_another_file_meanwhile_is_kept_and_the_result_goes_on_top(tmp_path):
    def runner(agent, spec, prompt, **kw):
        commit_on(r, "develop", "README.md", "readme\n", "someone else, another file")
        return fake_design_runner(agent, spec, prompt, **kw)
    r, h, cfg, store, flow = two_branches(tmp_path, runner)
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], AUTOSAR)
    run_all(flow)
    assert store.load(t["id"])["status"] == "done"
    assert git(r, "show", "develop:README.md") == "readme" and "（假）" in git(r, "show", "develop:docs/SAD.md")


def test_uncommitted_changes_in_the_repository_folder_are_not_overwritten(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    git(r, "checkout", "-q", "develop")
    write(r / "docs/SAD.md", "# SAD 我正在改\n")
    t = sad_task(store, cfg, "fw-develop")
    flow.confirm(t["id"], AUTOSAR)
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "review" and "检出了分支 develop，这些文件有未提交的修改：docs/SAD.md" in t["accept_error"]
    assert (r / "docs/SAD.md").read_text(encoding="utf-8") == "# SAD 我正在改\n"
    git(r, "checkout", "-q", "--", "docs/SAD.md")                     # the person cleans up, accepts again
    flow.accept(t["id"])
    assert store.load(t["id"])["status"] == "done"
    assert "（假）" in (r / "docs/SAD.md").read_text(encoding="utf-8")               # committed in that checkout


def test_cancelling_a_running_design_task_removes_its_worktree(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    t = sad_task(store, cfg, "fw-feature")
    flow.confirm(t["id"], AUTOSAR)
    flow.tick()                                                                   # started: worktree made
    wt = Path(store.load(t["id"])["work"]["worktree"])
    assert wt.is_dir() and git(wt, "rev-parse", "HEAD") == git(r, "rev-parse", "feature")
    assert git(wt, "branch", "--show-current") == ""                              # detached: the branch stays free
    flow.cancel(t["id"])
    flow.tick()
    assert store.load(t["id"])["status"] == "cancelled" and not wt.exists()


# ------------------------------------------------------------------ verification tasks
def test_unit_test_deliverables_are_committed_without_build_output(tmp_path):
    from tests.test_verify import project, ut_task
    root = project(tmp_path)
    write(root / ".gitignore", "*.log\n")
    git(root.parent, "init", "-q", "-b", "main", str(root))
    git(root, "config", "user.name", "t"); git(root, "config", "user.email", "t@t")
    git(root, "add", "-A"); git(root, "commit", "-q", "-m", "base")
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)

    def runner(agent, spec, prompt, **kw):
        res = fake_verify_runner(agent, spec, prompt, **kw)
        ws = Path(kw["workdir"]) / "aspice/swe.4/Diag"
        write(ws / "build/test/out/diag.o", "obj")                                    # Ceedling's
        write(ws / "ceedling.log", "ignored")
        return res
    cfg = {"agent_retry": 0, "agents": {"agent2": {"cli": "claude"}},
           "projects": {"fw": {"repo": root.as_posix(), "target_branch": "main", "worktree_root": (tmp_path / "wt").as_posix(),
                               "docs": {"swdd_dir": "aspice/swe.3"}}}}
    store = vz.VerifyStore(h)
    flow = vz.VerifyFlow(store, cfg, runner=runner, scripts=FakeVerifyScripts())
    t = ut_task(h, store, root)
    t["project"] = "fw"
    store.save(t)
    flow.submit(t["id"])
    flow.tick()                                                                   # started in its worktree
    started = store.load(t["id"])
    assert started["root"] == (tmp_path / "wt" / t["id"]).as_posix()
    assert vz.module_list(started)[0][1] == (tmp_path / "wt" / t["id"] / "Source/Diag").as_posix()
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    files = t["results"]["published"]["files"]
    assert "aspice/swe.4/Diag/coverage.json" in files and "aspice/swe.4/Diag/report/unit_verification_report.html" in files
    assert not any("/build/" in f or f.endswith(".log") for f in files)
    assert gitops.exists_in(root, "main", "aspice/swe.4/Diag/ut_spec.json")
    kept = Path(t["results"]["modules"]["Diag"]["files"]["unit_report"])
    assert kept.is_file() and "/output/" in kept.as_posix() and not (tmp_path / "wt" / t["id"]).exists()


# ------------------------------------------------------------------ integration: the project's branch
def test_the_integration_target_is_the_projects_branch(env):
    e = env
    t = new_task(e)
    t["inputs"]["target"] = "featA"                       # an older task that chose another branch before it started
    e["store"].save(t)
    e["flow"].start(e["store"].load(t["id"]))
    assert e["store"].load(t["id"])["inputs"]["target"] == "main"
    t = e["store"].load(t["id"])
    t["inputs"]["target"] = ""
    assert "所属工程没有设置开发分支" in "；".join(iz.problems_before_start(t, e["cfg"]["projects"]["fw"]))


# ------------------------------------------------------------------ 清理: a worktree left by a finished task
def test_cleanup_removes_the_worktree_a_finished_task_left(tmp_path):
    r, h, cfg, store, flow = two_branches(tmp_path)
    t = sad_task(store, cfg, "fw-develop")
    assert projects.task_workspace(t, cfg["projects"]["fw-develop"], fresh=True) == ""
    wt = Path(t["work"]["worktree"])
    t["status"] = "cancelled"                             # ended while a file in it was locked
    store.save(t)
    assert housekeeping.task_worktrees(h, cfg, dry_run=True) == [f"{t['id']}：删除临时工作目录 {wt.as_posix()}"]
    assert wt.is_dir()
    housekeeping.task_worktrees(h, cfg)
    assert not wt.exists() and store.load(t["id"])["work"]["removed"] and housekeeping.task_worktrees(h, cfg) == []
