"""Design tasks belong to a project and use its 项目信息 (user request 2026-12-23): the registered SRS / SAD is the
input and is updated in place (backed up first); a new one goes to aspice/swe.1 / swe.2 and is registered; the SWDD
goes to the project's 软件详细设计 folder; the result is committed to the development branch (not pushed).
Each task works in its own worktree, a detached checkout of the project's branch (user decision 2026-12-24: tasks on
several branches of one repository); the outputs are committed from there, copied to runs/<编号>/output/ and the
worktree is removed."""
import subprocess
from pathlib import Path

import yaml

from orchestrator import gitops, projects
from orchestrator.config import Home
from orchestrator.design import DesignFlow, DesignStore, bind_project, merge_scan, out_names, scan
from orchestrator.fake import fake_design_runner
from tests.test_design import FakeScripts, SwddScripts, run_all

AUTOSAR = {"autosar": {"choice": "decision", "text": "不采用 AUTOSAR"}, "hara": {"choice": "na", "text": ""}}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def setup(tmp_path: Path, docs: dict, page: bool = True):
    repo = tmp_path / "fw"
    for rel, text in {"src/ModA/moda.c": "int a;\n", "docs/SRS.md": "# SRS 上一版\nSWR-001\n",
                      "docs/SAD.md": "# SAD 上一版\n", "系统需求/SYS-001 系统功能需求.docx": "x",
                      "芯片/MCU 参考手册.pdf": "x", "HSI/端口定义.xlsx": "x", "通信矩阵/CAN_Matrix.xlsx": "x"}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    git(repo.parent, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "branch", "develop")
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    entry = {"repo": repo.as_posix(), "target_branch": "develop", "docs": docs, "module_roots": ["src"],
             "worktree_root": (tmp_path / "wt").as_posix()}
    if page:                                        # registered on the 项目信息 page (not in projects.yaml)
        projects.save_project(h, "fw", entry)
    cfg = {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}}, "projects": {"fw": dict(entry)}}
    calls = []

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        return fake_design_runner(agent, spec, prompt, **kw)
    store = DesignStore(h)
    scripts = SwddScripts() if "swdd_dir" in docs else FakeScripts()
    return repo, h, cfg, store, DesignFlow(store, cfg, runner=runner, scripts=scripts), calls


def new_task(store, cfg, kind, title="诊断服务", modules=()):
    p = cfg["projects"]["fw"]
    rows = merge_scan({}, scan(kind, p["repo"], p)["inputs"])
    if modules:
        rows["modules"] = {"paths": [(Path(p["repo"]) / m).as_posix() for m in modules], "candidates": [],
                           "source": "手动选择"}
    t = store.create(kind=kind, title=title, project="fw", root=p["repo"], word=False, inputs=rows, prefix="fw")
    bind_project(t, p)
    store.save(t)
    return t


def test_the_registered_sad_is_updated_in_place_backed_up_committed_and_the_srs_is_the_input(tmp_path):
    repo, h, cfg, store, flow, calls = setup(tmp_path, {"srs": "docs/SRS.md", "sad": "docs/SAD.md"})
    t = new_task(store, cfg, "sad")
    assert t["inputs"]["srs"] == {"paths": [(repo / "docs/SRS.md").as_posix()], "candidates": [], "source": "项目信息"}
    assert t["targets"] == {"sad": (repo / "docs/SAD.md").as_posix()} and out_names(t, "sad")["md"] == "SAD.md"
    old_tip = git(repo, "rev-parse", "develop")
    flow.confirm(t["id"], AUTOSAR)
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    kept = h.runs / t["id"] / "output"
    assert t["results"]["sad"]["md"] == (kept / "docs/SAD.md").as_posix()                  # in place, then copied
    assert "（假）" in (kept / "docs/SAD.md").read_text(encoding="utf-8")
    assert not (tmp_path / "wt" / t["id"]).exists() and t["work"]["removed"]               # worktree removed
    assert (repo / "docs/SAD.md").read_text(encoding="utf-8") == "# SAD 上一版\n"           # repository folder untouched
    assert git(repo, "status", "--porcelain") == "" and git(repo, "branch", "--show-current") == "main"
    assert "上一版" in calls[0] and "已有条目沿用原来的编号" in calls[0]
    backup = Path(t["results"]["published"]["backup"])
    assert (backup / "sad" / "SAD.md").read_text(encoding="utf-8") == "# SAD 上一版\n"
    pub = t["results"]["published"]
    assert pub["commit"] and pub["commit"] != old_tip and pub["files"] == ["docs/SAD.md"]
    assert "（假）" in git(repo, "show", "develop:docs/SAD.md")                             # on the development branch
    saved = yaml.safe_load((h.projects_dir / "fw.yaml").read_text(encoding="utf-8"))
    assert saved["docs"]["commit"] == pub["commit"][:12] and saved["docs"]["sad"] == "docs/SAD.md"


def test_a_new_srs_goes_to_swe1_and_is_registered(tmp_path):
    repo, h, cfg, store, flow, _ = setup(tmp_path, {})
    t = new_task(store, cfg, "srs")
    assert t["output_dirs"]["srs"] == (repo / "aspice/swe.1").as_posix() and not t["targets"]
    flow.confirm(t["id"], {"hara": {"choice": "na", "text": ""}})
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    rel = "aspice/swe.1/诊断服务_SRS.md"
    assert t["results"]["published"]["registered"] == [rel] and "已登记到项目信息" in t["history"][-1]["note"]
    saved = yaml.safe_load((h.projects_dir / "fw.yaml").read_text(encoding="utf-8"))
    assert saved["docs"]["srs"] == rel
    assert gitops.exists_in(repo, "develop", rel)


def test_the_swdd_goes_to_the_projects_detailed_design_folder(tmp_path):
    repo, h, cfg, store, flow, _ = setup(tmp_path, {"swdd_dir": "", "sad": "docs/SAD.md"})
    t = new_task(store, cfg, "swdd", modules=["src/ModA"])
    assert t["output_dirs"]["swdd"] == (repo / "aspice/swe.3").as_posix()                 # the new default
    assert t["inputs"]["sad_doc"]["source"] == "项目信息"
    flow.confirm(t["id"], {})
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    md = "aspice/swe.3/ModA/fw_ModA_Software_Detailed_Design_Document_EN.md"
    assert t["results"]["published"]["files"] == [md] and gitops.exists_in(repo, "develop", md)
    saved = yaml.safe_load((h.projects_dir / "fw.yaml").read_text(encoding="utf-8"))
    assert "commit" not in saved["docs"]                    # an SWDD is not part of the project's fingerprint


def test_a_project_written_in_projects_yaml_is_committed_but_not_re_registered(tmp_path):
    repo, h, cfg, store, flow, _ = setup(tmp_path, {}, page=False)
    t = new_task(store, cfg, "srs")
    flow.confirm(t["id"], {"hara": {"choice": "na", "text": ""}})
    run_all(flow)
    t = store.load(t["id"])
    pub = t["results"]["published"]
    assert t["status"] == "done" and pub["commit"] and not pub["registered"] and "projects.yaml" in pub["note"]


def test_a_change_in_the_project_after_the_task_was_made_is_followed_when_it_starts(tmp_path):
    repo, h, cfg, store, flow, _ = setup(tmp_path, {"srs": "docs/SRS.md"})
    t = new_task(store, cfg, "sad")
    assert not t["targets"]                                  # no SAD yet: aspice/swe.2
    cfg["projects"]["fw"]["docs"] = {"srs": "docs/SRS.md", "sad": "docs/SAD.md"}       # registered meanwhile
    flow.confirm(t["id"], AUTOSAR)
    run_all(flow)
    t = store.load(t["id"])
    assert t["status"] == "done" and t["results"]["sad"]["md"].endswith("/output/docs/SAD.md")
