"""改名 of a project registered on the page (user request 2026-12-24): its registration file and the project name every
task of every board records change together; the worktree root stays where it is; refused while the project's design
or verification tasks are queued or running. The loop reloads the settings when they change on disk, so a project
renamed (registered, edited) while it runs is known to it."""
import json

import yaml

from orchestrator import projects
from orchestrator.__main__ import run_loop
from orchestrator.config import Home, config_refresher, load_config
from orchestrator.design import DesignStore
from orchestrator.integrate import IntegrateStore
from orchestrator.verify import VerifyStore
from orchestrator.web import Backend
from tests.test_gitops import TARGET, repo, sh  # noqa: F401  (fixture reuse)
from tests.test_web_backend import home  # noqa: F401


def two_projects(h: Home, repo):
    """Two projects on one repository, registered without a worktree root: it then follows the project name."""
    for name, branch in (("a", "main"), ("b", TARGET)):
        projects.save_project(h, name, {"repo": repo.as_posix(), "target_branch": branch, "module_roots": ["src"],
                                        "docs": {"srs": "docs/SRS.md", "sad": "docs/SAD.md"}})


def record(store, rid: str, project: str, status: str, **extra) -> dict:
    t = {"id": rid, "title": rid, "project": project, "status": status, "updated_at": "2026-12-01T08:00:00", **extra}
    store.dir.mkdir(parents=True, exist_ok=True)
    store.path(rid).write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
    return t


def test_renaming_moves_the_registration_and_every_tasks_project_name(repo, home):
    two_projects(home, repo)
    b = Backend(home)
    root = b.cfg()["projects"]["a"]["worktree_root"]
    assert root.endswith("worktrees/a")                               # follows the name: shared repository
    req = b.store().create(title="t", description="d", acceptance_criteria=["c"], project="a")
    record(b.design_store(), "DS-001", "a", "done")
    record(b.verify_store(), "UT-001", "a", "failed")                 # stopped: keeps its worktree under the root
    record(b.integrate_store(), "IN-001", "a", "pending_confirm")
    record(b.design_store(), "DS-002", "b", "done")
    b.set_ui_state(last_project="a")

    assert b.rename_project("a", "fw main") == ("fw-main", [])        # made a safe name
    p = b.cfg()["projects"]
    assert "a" not in p and p["fw-main"]["target_branch"] == "main"
    assert p["fw-main"]["worktree_root"] == root                       # written down: the old folder stays in use
    assert not (home.projects_dir / "a.yaml").exists()
    assert b.store().load(req["id"])["project"] == "fw-main"
    for store, rid in ((b.design_store(), "DS-001"), (b.verify_store(), "UT-001"), (b.integrate_store(), "IN-001")):
        t = store.load(rid)
        assert t["project"] == "fw-main" and t["updated_at"] == "2026-12-01T08:00:00", rid   # 更新时间 unchanged
    assert b.design_store().load("DS-002")["project"] == "b"
    assert b.ui_state()["last_project"] == "fw-main"
    assert "已把工程 a 改名为 fw-main，4 个任务随之更新" in b.saved_note


def test_renaming_is_refused_while_design_or_verification_tasks_run(repo, home):
    two_projects(home, repo)
    b = Backend(home)
    record(b.design_store(), "DS-001", "a", "queued")
    record(b.verify_store(), "UT-001", "a", "gen_ut")
    record(b.design_store(), "DS-002", "a", "draft")                  # not started: fine
    record(b.design_store(), "DS-003", "b", "gen_sad")                # another project's: fine
    name, problems = b.rename_project("a", "c")
    assert name is None and "DS-001 DS-001（排队中）" in problems[0] and "UT-001 UT-001（单元测试中）" in problems[0]
    assert "DS-002" not in problems[0] and "DS-003" not in problems[0]
    assert "a" in b.cfg()["projects"] and b.design_store().load("DS-002")["project"] == "a"
    # a development item in an automatic step would save the old name back when the step ends
    record(b.design_store(), "DS-001", "a", "done")
    record(b.verify_store(), "UT-001", "a", "cancelled")
    req = b.store().create(title="t", description="d", acceptance_criteria=["c"], project="a")
    req["status"] = "develop"
    b.store().save(req)
    assert f"{req['id']} t（编码）" in b.rename_problems("a", "c")[0]
    req["status"] = "pending_approval"                                # waits for a person: fine
    b.store().save(req)
    assert b.rename_project("a", "c") == ("c", [])
    assert b.store().load(req["id"])["project"] == "c"


def test_renaming_checks_the_new_name(repo, home):
    two_projects(home, repo)
    raw = yaml.safe_load(home.config.read_text(encoding="utf-8"))
    raw["projects"]["hand"] = {"repo": repo.as_posix(), "target_branch": "other"}
    home.config.write_text(yaml.safe_dump(raw), encoding="utf-8")
    b = Backend(home)
    assert "已被另一个工程使用" in b.rename_problems("a", "b")[0]
    assert "已被另一个工程使用" in b.rename_problems("a", "hand")[0]
    assert b.rename_problems("a", "a") == ["新名字和现在的相同"]
    assert b.rename_problems("a", "  ") == ["请填写新的工程名"]
    assert "写在 projects.yaml 里" in b.rename_problems("hand", "x")[0]
    assert b.rename_problems("nope", "x") == ["没有登记工程 nope"]


def test_the_loop_reloads_the_settings_when_they_change(repo, home):
    two_projects(home, repo)
    wf_cfg, board_cfg = load_config(home.config), load_config(home.config)
    refresh = config_refresher(wf_cfg, board_cfg, wf_cfg, path=home.config)
    assert refresh() == ""
    Backend(home).rename_project("a", "renamed")
    assert refresh() == "项目设置已更新，后面的步骤按新设置执行"
    for c in (wf_cfg, board_cfg):                                     # in place: whoever holds it sees the new ones
        assert "renamed" in c["projects"] and "a" not in c["projects"]
    assert refresh() == ""
    (home.projects_dir / "b.yaml").write_text("repo: [unclosed\n", encoding="utf-8")
    assert refresh().startswith("项目设置读取失败，继续用之前的设置")
    assert "b" in wf_cfg["projects"]

    said, ticks = [], iter(["一步", None])

    class Wf:
        def tick(self):
            return next(ticks)
    calls = []
    run_loop(Wf(), home.runs / "o.lock", home.runs / "kick.flag", True, 0, out=said.append,
             refresh=lambda: calls.append(1) or ("项目设置已更新" if len(calls) == 1 else ""))
    assert len(calls) == 2 and "项目设置已更新" in said[0] and "一步" in said[1]
