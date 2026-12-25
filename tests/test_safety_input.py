"""软件需求任务的「功能安全设计要求」(user request 2026-12-25): an optional input for projects with functional safety
requirements; chosen, it settles the 功能安全 HARA / ASIL decision, which reaches the skill as provided."""
import os
import time

from orchestrator import skills_sync
from orchestrator.design import (DesignStore, build_job, gap_rows, input_keys, merge_scan, problems_before_start,
                                 scan)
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
    assert rows["hara"]["choice"] == "provided" and rows["hara"]["covered_by"] == "功能安全设计要求"
    assert not any("HARA" in p for p in problems_before_start(t))
    job = build_job(t, "srs")
    assert {"key": "safety_req", "label": "功能安全设计要求", "path": doc, "source": "脚本匹配"} in job["inputs"]
    hara = next(d for d in job["decisions"] if d["key"] == "hara")
    assert hara["choice"] == "provided" and "以它为准" in hara["text"]


def test_without_them_hara_is_decided_as_before_and_the_skill_is_told_so(tmp_path):
    _, t = _task(tmp_path, "srs", safety=False)
    t["decisions"] = {"hara": {"choice": "na", "text": ""}}
    rows = {r["key"]: r for r in gap_rows(t)}
    assert rows["safety_req"]["state"] == "missing" and rows["hara"]["choice"] == "na"
    job = build_job(t, "srs")
    assert not any(i["key"] == "safety_req" for i in job["inputs"])
    missing = next(d for d in job["decisions"] if d["key"] == "safety_req")
    assert missing["text"] == "没有这份输入：ASIL 和安全需求按范围决定「功能安全 HARA / ASIL」处理"


def test_only_software_requirement_tasks_take_them(tmp_path):
    assert "safety_req" in input_keys("srs") and "safety_req" in input_keys("joint")
    assert "safety_req" not in input_keys("sad") + input_keys("swdd") + input_keys("srs_trace")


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
