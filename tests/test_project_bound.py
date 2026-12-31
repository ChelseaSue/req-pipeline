"""Verification and integration tasks use their project's 项目信息 (user request 2026-12-23): the root is the
repository, the outputs are 软件单元测试 / 软件集成测试, the SWDD comes only from 软件详细设计, the SAD is the
registered one; read again when a task starts. A started task works in its own worktree of the project's branch and
commits its deliverables there (2026-12-24)."""
import subprocess
from pathlib import Path

from orchestrator import gitops
from orchestrator import integrate as iz
from orchestrator import projects
from orchestrator import verify as vz
from orchestrator.fake import FakeVerifyScripts, fake_verify_runner
from tests.test_verify import CFG, env, it_task, project, run_all, write  # noqa: F401  (fixture reuse)


def entry(root: Path, **extra) -> dict:
    return {"repo": root.as_posix(), "target_branch": "main", "docs": {"sad": "aspice/swe.2/fw_SAD.md",
                                                                       "swdd_dir": "design/swdd"},
            "unit_test": {"root": "tests/unit"}, "integration_test": {"root": "tests/integration"},
            "worktree_root": (root.parent / "wt").as_posix(), **extra}


def commit_all(root: Path) -> None:
    """The project as a git repository with everything on main (a started task checks the branch out)."""
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@t"],
                 ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_project_folders_and_the_registered_sad_are_what_a_verification_task_uses(tmp_path):
    root = project(tmp_path)
    write(root / "design/swdd/Diag/fw_Diag_Software_Detailed_Design_Document_EN.md")
    p = entry(root)
    ut = vz.bind_project({"kind": "ut", "inputs": {}}, p)
    assert ut["root"] == root.as_posix() and ut["out_dir"] == (root / "tests/unit").as_posix()
    it = vz.bind_project({"kind": "it", "inputs": {"sad": {"paths": ["D:/elsewhere/SAD.md"], "source": "手动选择"}}}, p)
    assert it["out_dir"] == (root / "tests/integration").as_posix()
    assert it["inputs"]["sad"] == {"paths": [(root / "aspice/swe.2/fw_SAD.md").as_posix()], "candidates": [],
                                   "source": "项目信息"}
    # only 项目信息's 软件详细设计 folder: the aspice/swe.3 copy is not offered any more
    assert vz.find_swdd(root, "Diag", p) == [(root / "design/swdd/Diag/fw_Diag_Software_Detailed_Design_Document_EN.md").as_posix()]
    assert vz.find_swdd(root, "Power", p) == []
    assert vz.find_swdd(root, "Power") == [(root / "aspice/swe.3/Power/fw_Power_Software_Detailed_Design_Document_EN.md").as_posix()]


def test_an_integration_test_without_a_registered_sad_cannot_start(env):
    h, root, store, flow = env
    commit_all(root)
    t = it_task(store, root)
    t["project"] = "fw"
    store.save(t)
    cfg = {**CFG, "projects": {"fw": entry(root, docs={})}}
    f = vz.VerifyFlow(store, cfg, runner=fake_verify_runner, scripts=FakeVerifyScripts())
    f.submit(t["id"])
    run_all(f)
    t = store.load(t["id"])
    assert t["status"] == "failed" and "缺少必需输入：软件架构设计 SAD" in t["fail_reason"]


def test_a_started_task_follows_the_project_and_writes_to_its_integration_test_folder(env):
    h, root, store, flow = env
    commit_all(root)
    t = it_task(store, root)
    t["project"] = "fw"
    store.save(t)
    cfg = {**CFG, "projects": {"fw": entry(root)}}
    f = vz.VerifyFlow(store, cfg, runner=fake_verify_runner, scripts=FakeVerifyScripts())
    f.submit(t["id"])
    run_all(f)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    # worked in <worktree_root>/IT-001, committed to main, copied to runs/IT-001/output/, worktree removed
    assert t["out_dir"] == (h.runs / t["id"] / "output" / "tests/integration").as_posix()
    assert (h.runs / t["id"] / "output/tests/integration/swit_project.json").is_file()
    pub = t["results"]["published"]
    assert pub["branch"] == "main" and pub["commit"] and "tests/integration/swit_project.json" in pub["files"]
    assert gitops.exists_in(root, "main", "tests/integration/swit_project.json")
    assert not any("/swit_ws/templates/" in f or "/swit_ws/sad/" in f for f in pub["files"])
    assert not (root.parent / "wt" / t["id"]).exists() and "已提交到分支 main" in t["history"][-1]["note"]


def test_the_integration_board_takes_the_sad_and_the_folder_from_the_project(tmp_path):
    root = project(tmp_path)
    p = entry(root)
    assert iz.project_sad(p, {"sad": {"paths": ["D:/x/SAD.md"]}})["paths"] == [(root / "aspice/swe.2/fw_SAD.md").as_posix()]
    old = {"sad": {"paths": ["D:/x/SAD.md"], "source": "手动选择"}}
    assert iz.project_sad({**p, "docs": {}}, old)["paths"] == ["D:/x/SAD.md"]      # none registered: what the task had
    assert vz.project_out(p, "it") == (root / "tests/integration").as_posix()
    assert vz.project_out({**p, "integration_test": {}}, "it") == (root / projects.DEFAULT_IT_ROOT).as_posix()


def test_the_scan_asks_git_for_the_swdd_folder_once_however_many_modules_there_are(tmp_path, monkeypatch):
    """Lesson 174: asked once per module, 182 modules took over 6 s."""
    from orchestrator.config import Home
    root = project(tmp_path)
    write(root / "docs/swdd/Diag/fw_Diag_Software_Detailed_Design_Document_EN.md")
    commit_all(root)
    calls, real = [], gitops.tracked_files
    monkeypatch.setattr(gitops, "tracked_files", lambda *a: (calls.append(a), real(*a))[1])
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True, exist_ok=True)
    found = vz.scan_ut(h, root, entry(root, docs={}))                     # 软件详细设计 folder not set: recognised
    assert len(found["modules"]) == 3 and len(calls) == 1
    assert [len(found["swdd"][m]) for m in ("Can", "Diag", "Power")] == [0, 1, 0]
