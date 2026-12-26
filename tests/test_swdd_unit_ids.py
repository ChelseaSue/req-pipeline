"""编号冻结 (2026-12-26): a module's SWDD that existed before the task is checked against the task's backup with
swdd-generator's check_units.py; the result is shown with the module for the person who accepts it."""
from pathlib import Path

from orchestrator.config import Home
from orchestrator.design import DesignFlow, DesignStore

DOC = "fw_ModA_Software_Detailed_Design_Document_EN.md"


def table(rows) -> str:
    return "## 2.4.2\n\n| Unit ID | Unit name |\n|---|---|\n" + "".join(f"| {u} | {n} |\n" for u, n in rows)


def setup(tmp_path, before, after):
    flow = DesignFlow(DesignStore(Home(tmp_path / "home")), {})          # the real check_units.py
    task = {"backup": ""}
    if before is not None:
        base = tmp_path / "backup" / "swdd" / "ModA" / DOC
        base.parent.mkdir(parents=True)
        base.write_text(before, encoding="utf-8")
        task["backup"] = (tmp_path / "backup").as_posix()
    md = tmp_path / "wt" / "swdd" / "ModA" / DOC
    md.parent.mkdir(parents=True)
    md.write_text(after, encoding="utf-8")
    return flow, task, md


def test_kept_ids_pass_and_the_retired_one_is_recorded(tmp_path):
    flow, task, md = setup(tmp_path, table([("U_00001", "Init"), ("U_00002", "Run"), ("U_00003", "Stop")]),
                           table([("U_00001", "Init"), ("U_00003", "Stop"), ("U_00004", "Reset")]))
    gate = flow._unit_id_gate(task, md)
    assert gate["name"] == "编号冻结" and gate["ok"] is True, gate
    assert '<!-- swdd-retired: ["U_00002"] -->' in md.read_text(encoding="utf-8")


def test_renumbered_ids_are_reported(tmp_path):
    flow, task, md = setup(tmp_path, table([("U_00001", "Init"), ("U_00002", "Run"), ("U_00003", "Stop")]),
                           table([("U_00001", "Init"), ("U_00002", "Stop")]))             # globally renumbered
    gate = flow._unit_id_gate(task, md)
    assert gate["ok"] is False and "已发布的编号要保持不变" in gate["output"]


def test_a_new_module_or_an_unusable_baseline_is_not_checked(tmp_path):
    flow, task, md = setup(tmp_path, None, table([("U_00001", "Init")]))
    assert flow._unit_id_gate(task, md) is None
    flow, task, md = setup(tmp_path / "b", table([("U_00001", "Init"), ("U_00002", "Init")]),
                           table([("U_00001", "Init")]))
    gate = flow._unit_id_gate(task, md)
    assert gate["ok"] is None and "没有核对" in gate["output"]
