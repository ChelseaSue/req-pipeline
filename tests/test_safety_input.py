"""「功能安全设计要求」 of the requirements and, since 2026-12-29, the architecture tasks (user request 2026-12-25): an optional input for projects with functional safety
requirements. The 功能安全 HARA / ASIL decision is merged into its row (user decision 2026-12-25): a file makes it
provided, none lets the row itself choose 标 TBD / 本期不涉及; either way it reaches the skill as the `hara` decision.
The detailed design and the matrix-only tasks have no such row."""
import os
import time

from orchestrator import skills_sync
from orchestrator.design import (DesignStore, build_job, gap_rows, input_keys, merge_scan,
                                 problems_before_start, scan)
from orchestrator.config import Home
from tests.test_design import project_dir


def _task(tmp_path, kind, safety: bool):
    root = project_dir(tmp_path)
    if safety:
        p = root / "功能安全" / "功能安全概念.docx"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    found = scan(kind, root)
    assert not found["error"], found["error"]
    store = DesignStore(Home(tmp_path / "home"))
    return root, store.create(kind=kind, title="诊断服务", project="", root=str(root),
                              output_dir=str(root / "design"), word=False, inputs=merge_scan({}, found["inputs"]))


def test_the_safety_design_requirements_are_found_and_settle_hara(tmp_path):
    root, t = _task(tmp_path, "srs", safety=True)
    doc = (root / "功能安全" / "功能安全概念.docx").as_posix()
    assert t["inputs"]["safety_req"]["paths"] == [doc]                 # by the skill's discover_inputs.py
    rows = {r["key"]: r for r in gap_rows(t)}
    assert rows["safety_req"]["choice"] == "provided" and "hara" not in rows     # one row, no second place
    assert not any("HARA" in p or "功能安全" in p for p in problems_before_start(t))
    job = build_job(t, "srs")
    assert {"key": "safety_req", "label": "功能安全设计要求", "path": doc, "source": "脚本匹配"} in job["inputs"]
    hara = next(d for d in job["decisions"] if d["key"] == "hara")
    assert hara["choice"] == "provided" and "以它为准" in hara["text"]


def test_without_them_the_row_decides_hara_and_the_skill_is_told_so(tmp_path):
    _, t = _task(tmp_path, "srs", safety=False)
    rows = {r["key"]: r for r in gap_rows(t)}
    assert rows["safety_req"]["state"] == "missing" and rows["safety_req"]["choice"] == "tbd"    # the default
    t["decisions"] = {"safety_req": {"choice": "na"}}
    job = build_job(t, "srs")
    assert not any(i["key"] == "safety_req" for i in job["inputs"])
    assert [d for d in job["decisions"] if d["key"] in ("hara", "safety_req")] == [
        {"key": "hara", "label": "功能安全 HARA / ASIL", "choice": "na", "text": ""}]
    # a task or remembered choice from before the merge: its HARA choice fills the row
    t["decisions"] = {"hara": {"choice": "na", "text": ""}}
    assert {r["key"]: r for r in gap_rows(t)}["safety_req"]["choice"] == "na"


def test_the_architecture_step_gets_the_same_decision_and_the_file(tmp_path):
    _, t = _task(tmp_path, "joint", safety=False)
    t["decisions"] = {"safety_req": {"choice": "na"}}
    assert next(d for d in build_job(t, "sad")["decisions"] if d["key"] == "hara")["choice"] == "na"
    root, alone = _task(tmp_path / "alone", "sad", safety=True)
    job = build_job(alone, "sad")
    assert [i["path"] for i in job["inputs"] if i["key"] == "safety_req"] == [(root / "功能安全" / "功能安全概念.docx").as_posix()]
    assert next(d for d in job["decisions"] if d["key"] == "hara")["choice"] == "provided"


def test_only_requirement_and_architecture_tasks_take_them(tmp_path):
    assert all("safety_req" in input_keys(k) for k in ("srs", "sad", "joint"))
    assert "safety_req" not in input_keys("sad_trace") + input_keys("swdd") + input_keys("srs_trace")


def test_skills_sync_points_out_changes_made_in_the_installed_copy(tmp_path):
    """Lesson 116: the installed srs-generator was edited and copied back over the source as a whole, losing what the
    source had got meanwhile. A sync / check now names the files the installed copy has newer."""
    src, dst = tmp_path / "src", tmp_path / "dst"
    for d in (src, dst):
        (d / "scripts").mkdir(parents=True)
    (src / "SKILL.md").write_text("source", encoding="utf-8")
    (src / "scripts" / "a.py").write_text("same", encoding="utf-8")
    (dst / "scripts" / "a.py").write_text("same", encoding="utf-8")
    (dst / "SKILL.md").write_text("edited here", encoding="utf-8")
    (dst / "notes.md").write_text("new here", encoding="utf-8")
    old = time.time() - 3600
    os.utime(src / "SKILL.md", (old, old))
    assert sorted(skills_sync.edited_here(src, dst)) == ["SKILL.md", "notes.md"]
    os.utime(dst / "SKILL.md", (old - 60, old - 60))                     # older than the source: the source moved on
    assert skills_sync.edited_here(src, dst) == ["notes.md"]
