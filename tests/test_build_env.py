"""Generic build-environment rules (lessons 35 and 36, BUG-001 on the real VRM project):

- build products that are tracked although .gitignore lists them are restored after a build and never committed;
- what a person writes when resuming / continuing reaches every later agent step (e.g. "use build_all.bat").
How a particular project builds is not the workflow's business: the 编译适配 step works it out
(tests/test_optional_inputs.py).
"""
from orchestrator import gitops
from orchestrator.config import Home
from orchestrator.fake import FakeExecutor
from orchestrator.machine import Workflow
from orchestrator.store import Store
from tests.test_gitops import sh, write


def git_repo(path):
    path.mkdir(parents=True)
    sh(path, "init", "-q", "-b", "main"); sh(path, "config", "user.name", "t"); sh(path, "config", "user.email", "t@x.invalid")
    return path


def test_tracked_build_products_are_restored_and_never_committed(tmp_path):
    repo = git_repo(tmp_path / "r")
    write(repo / "IAR_Config" / "Debug" / "Exe" / "app.hex", "old"); write(repo / "src" / "a.c", "1")
    write(repo / "IAR_Config" / "Debug" / "List" / "app.map", "untouched by the build")
    sh(repo, "add", "-A"); sh(repo, "commit", "-q", "-m", "products committed by mistake")
    write(repo / ".gitignore", "Debug/\n"); sh(repo, "add", ".gitignore"); sh(repo, "commit", "-q", "-m", "ignore")
    write(repo / "IAR_Config" / "Debug" / "Exe" / "app.hex", "rebuilt"); write(repo / "src" / "a.c", "2")
    sha = gitops.commit_all(repo, "fix")
    assert sha and gitops.out(repo, "show", "--name-only", "--format=", sha) == "src/a.c"
    assert (repo / "IAR_Config" / "Debug" / "Exe" / "app.hex").read_text() == "old"
    write(repo / "IAR_Config" / "Debug" / "Exe" / "app.hex", "rebuilt again")
    assert gitops.restore_ignored_tracked(repo) == ["IAR_Config/Debug/Exe/app.hex"]   # only what changed
    assert gitops.out(repo, "status", "--porcelain") == ""


def test_build_gate_leaves_the_worktree_clean(tmp_path):
    from orchestrator.executor import RealExecutor
    app = git_repo(tmp_path / "app")
    write(app / "src" / "main.c", "int main(void){return 0;}\n"); write(app / "Debug" / "app.hex", "old")
    sh(app, "add", "-A"); sh(app, "commit", "-q", "-m", "init")
    write(app / ".gitignore", "Debug/\n"); sh(app, "add", ".gitignore"); sh(app, "commit", "-q", "-m", "ignore")
    build = "python -c \"import pathlib; pathlib.Path('Debug/app.hex').write_text('new')\""
    cfg = {"projects": {"p": {"repo": str(app), "target_branch": "main", "worktree_root": str(tmp_path / "wtroot"),
                              "build": {"command": build, "timeout_s": 60}, "docs": {}, "module_roots": ["src"]}}}
    ex = RealExecutor(cfg, tmp_path / "runs")
    req = {"id": "BUG-001", "kind": "bug", "project": "p", "runs": [], "outputs": {}, "artifacts": {}}
    ex.on_approved(req)
    out = ex.run_step("build_check", req)
    assert out.kind == "ok", out.message
    assert gitops.out(req["worktree"], "status", "--porcelain") == ""          # clean for the next commit / rebase


def test_missing_build_command_is_an_environment_problem_not_a_skip(tmp_path):
    from orchestrator.executor import RealExecutor
    app = git_repo(tmp_path / "app")
    write(app / "src" / "main.c", "int main(void){return 0;}\n"); sh(app, "add", "-A"); sh(app, "commit", "-q", "-m", "i")
    cfg = {"projects": {"p": {"repo": str(app), "target_branch": "main", "worktree_root": str(tmp_path / "wtroot"),
                              "build": {}, "docs": {}, "module_roots": ["src"]}}}
    ex = RealExecutor(cfg, tmp_path / "runs")
    req = {"id": "REQ-001", "kind": "requirement", "project": "p", "runs": [], "outputs": {}, "artifacts": {}}
    ex.on_approved(req)
    assert ex.needs_build_setup(req) is True
    assert ex.run_step("build_check", req).kind == "env"


def test_resume_and_continue_notes_reach_the_agents(tmp_path):
    from orchestrator.steps import AgentSteps
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    wf = Workflow(store, FakeExecutor(), 3)
    rid = store.create(title="t", description="d", acceptance_criteria=["c"], project="p", kind="bug")["id"]
    store.transition(store.load(rid), "blocked", "orchestrator", "build_check 第 4 次失败")
    wf.resume(rid, "build_check", "编译脚本用 build_all.bat")
    wf.pause(rid)
    wf.continue_(rid, "只编 APP 就行")
    req = store.load(rid)
    assert [n["note"] for n in req["human_notes"]] == ["编译脚本用 build_all.bat", "只编 APP 就行"]
    cfg = {"projects": {"p": {"repo": str(tmp_path), "target_branch": "main", "docs": {}, "module_roots": []}},
           "agents": {"agent1": {"cli": "claude"}}}
    text = AgentSteps(cfg, Home(tmp_path / "home"))._context({**req, "design": {"base_commit": "0" * 40}}, "ws")
    assert "人工补充说明" in text and "编译脚本用 build_all.bat" in text and "只编 APP 就行" in text


def test_build_setup_runs_after_develop_only_when_there_is_no_command(tmp_path):
    store = Store(tmp_path / "requirements", tmp_path / "runs" / "events.jsonl")
    ex = FakeExecutor(build_ready=False)
    wf = Workflow(store, ex, 3)
    rid = store.create(title="t", description="d", acceptance_criteria=["c"], project="p")["id"]
    while store.load(rid)["status"] != "pending_approval":
        wf.tick()
    wf.approve(rid, "A")
    while store.load(rid)["status"] not in ("pending_acceptance", "blocked"):
        wf.tick()
    steps = [s for _, s in ex.calls]
    assert steps.count("build_setup") == 1 and steps.index("develop") < steps.index("build_setup") < steps.index("build_check")
    rid2 = store.create(title="t2", description="d", acceptance_criteria=["c"], project="p")["id"]
    while store.load(rid2)["status"] != "pending_approval":
        wf.tick()
    wf.approve(rid2, "A")
    while store.load(rid2)["status"] not in ("pending_acceptance", "blocked"):
        wf.tick()
    assert [s for _, s in ex.calls].count("build_setup") == 1                  # the next item reuses the command
