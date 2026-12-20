"""SAD items carry IDs by the configuration management guide (user decisions 2026-12-20: no CodeBeamer; IDs
<product>-SWAD-<project>-<component or SYS>-00001, numbered per component).

The traceability matrices need an ID for every item they point at (044 / 042: components; 022: interfaces, dynamic
behaviour, resources, performance). sad-generator writes them — components, interfaces (接口ID column), and the
dynamic / resource / performance headings — its trace_check gate reports missing IDs and fails on an ID used twice,
and swit reads them (the component's short name is the requirement-name segment)."""
import json
import subprocess
import sys
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home
from orchestrator import verify as vz

SKILLS = CODE_ROOT / "skills"
P = "HODM-SWAD-GEN-DEMO"
SRS = "# SRS\n\n| 需求ID | HODM-SWRD-GEN-DEMO-BTN-00001 |\n|---|---|\n\n| 需求ID | HOD_SRS_LED_001 |\n|---|---|\n"


def sad(numbered: bool = True, dup: bool = False) -> str:
    n = (lambda x: f" {P}-{x}") if numbered else (lambda x: "")
    ifcol = ("| 接口ID | 服务名 | 原型/签名 | 描述 |\n|---|---|---|---|\n"
             f"| {P}-BTN-00002 | Btn_Main | `void Btn_Main(void)` | 采样 |\n| {P}-BTN-00003 | Btn_Get | `bool Btn_Get(void)` | 事件 |\n") \
        if numbered else ("| 服务名 | 原型/签名 | 描述 |\n|---|---|---|\n| Btn_Main | `void Btn_Main(void)` | 采样 |\n")
    led = "| 接口ID | 服务名 | 原型/签名 | 描述 |\n|---|---|---|---|\n" \
          f"| {P}-{'BTN-00003' if dup else 'LED-00002'} | Led_Set | `void Led_Set(bool on)` | 点灯 |\n"
    return (f"# 软件架构设计\n\n# 5 实时分析\n\n## 5.1 进程识别{n('SYS-00001')}\n\n10 ms 周期任务。\n\n"
            f"## 5.3 软件运行模式{n('SYS-00002')}\n\n上电 → 运行。\n\n## 5.5 共享资源{n('SYS-00003')}\n\n按下事件标志。\n\n"
            "# 7 架构设计\n\n### 7.2.3 组件定义\n\n| 组件ID | 组件名/实现模块 | 所属层 | 实现需求 |\n|---|---|---|---|\n"
            f"| {P}-BTN-00001 | 按键 `button` | 驱动层 | HODM-SWRD-GEN-DEMO-BTN-00001 |\n"
            f"| {P}-LED-00001 | 指示灯 `led` | 驱动层 | HOD_SRS_LED_001 |\n\n"
            f"# 8 软件组件 Software Components\n\n## 8.1 驱动层\n\n### 8.1.1 按键 {P}-BTN-00001\n\n组件 API：\n\n" + ifcol +
            f"\n### 8.1.2 指示灯 {P}-LED-00001\n\n组件 API：\n\n" + led +
            f"\n# 9 时序管理\n\n## 9.1 初始化时序{n('SYS-00004')}\n\n```plantuml\n@startuml\nA -> B : init\n@enduml\n```\n")


def check(tmp_path: Path, text: str) -> tuple[int, dict]:
    (tmp_path / "srs.md").write_text(SRS, encoding="utf-8")
    (tmp_path / "sad.md").write_text(text, encoding="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / "sad-generator" / "scripts" / "trace_check.py"),
                        "--srs", str(tmp_path / "srs.md"), "--sad", str(tmp_path / "sad.md"), "--reverse", "--json"],
                       capture_output=True, text=True, encoding="utf-8")
    return r.returncode, json.loads(r.stdout)


def test_the_gate_reads_both_requirement_id_schemes_reports_missing_ids_and_fails_on_an_id_used_twice(tmp_path):
    code, res = check(tmp_path, sad())
    assert code == 0 and res["items_without_number"] == [] and res["duplicated_numbers"] == []
    assert res["srs_requirements"] == 2 and res["coverage_rate"] == 100.0   # new and older requirement IDs both read
    code, res = check(tmp_path, sad(numbered=False))
    assert code == 0                                                   # an older SAD: told, not blocked
    assert {"5.1 进程识别（性能需求，缺 SWAD 编号）", "5.3 软件运行模式（动态行为，缺 SWAD 编号）",
            "5.5 共享资源（资源消耗，缺 SWAD 编号）", "9.1 初始化时序（动态行为，缺 SWAD 编号）"} <= set(res["items_without_number"])
    assert any("接口ID" in x for x in res["items_without_number"])
    code, res = check(tmp_path, sad(dup=True))
    assert code == 1 and res["duplicated_numbers"] == [f"{P}-BTN-00003（Btn_Get / Led_Set）"]   # one ID, two interfaces


def test_swit_reads_the_ids_and_takes_the_short_name_from_them(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    (tmp_path / "sad.md").write_text(sad(), encoding="utf-8")
    m = vz.sad_model(h, tmp_path / "sad.md")
    assert [(c["short"], c["id"]) for c in m["components"]] == [("BTN", f"{P}-BTN-00001"), ("LED", f"{P}-LED-00001")], \
        m["error"]
    model = json.loads(Path(m["model"]).read_text(encoding="utf-8"))
    assert sorted(i["id"] for i in model["interfaces"]) == [f"{P}-BTN-00002", f"{P}-BTN-00003", f"{P}-LED-00002"]
    assert {a["id"] for a in model["dynamic"]} == {f"{P}-SYS-00002", f"{P}-SYS-00004"}
    assert [a["id"] for a in model["resource"]] == [f"{P}-SYS-00003"]
    assert [a["id"] for a in model["performance"]] == [f"{P}-SYS-00001"]
    assert not [w for w in model["warnings"] if w["code"] == "NO-ID"]
    assert "CodeBeamer" not in (SKILLS / "swit" / "SKILL.md").read_text(encoding="utf-8")


def test_swit_numbers_integration_cases_per_component_by_the_guide(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    (tmp_path / "sad.md").write_text(sad(), encoding="utf-8")
    m = vz.sad_model(h, tmp_path / "sad.md")
    sys.path.insert(0, str(SKILLS / "swit" / "scripts"))
    sys.path.insert(0, str(SKILLS / "swit" / "scripts" / "cases"))
    try:
        from common import CASE_ID_RE, Project
        import derive
        pf = tmp_path / "swit_project.json"
        pf.write_text(json.dumps({"project": {"name": "demo", "id_scheme": {"product": "HODM", "project": "GEN-DEMO"}},
                                  "workspace": "ws", "sad": {"path": str(tmp_path / "sad.md")}}), encoding="utf-8")
        reg = {"meta": {}, "cases": []}
        derive.derive(json.loads(Path(m["model"]).read_text(encoding="utf-8")), Project(pf), reg)
    finally:
        sys.path.remove(str(SKILLS / "swit" / "scripts" / "cases"))
        sys.path.remove(str(SKILLS / "swit" / "scripts"))
    ids = [c["id"] for c in reg["cases"]]
    assert ids and all(CASE_ID_RE.match(i) for i in ids)
    by_name = {}
    for i in ids:
        name = i.rsplit("-", 2)[-2]
        by_name.setdefault(name, []).append(int(i[-5:]))
    assert {"BTN", "LED", "SYS"} <= set(by_name)                     # interfaces per component, the rest SYS
    assert all(sorted(v) == list(range(1, len(v) + 1)) for v in by_name.values())   # each name counts from 00001
    assert all(i.startswith("HODM-SWIT-GEN-DEMO-") for i in ids)


LEGACY = {f"{P}-BTN-00001": "C-BTN", f"{P}-BTN-00002": "IF-001", f"{P}-BTN-00003": "IF-002", f"{P}-LED-00001": "C-LED",
          f"{P}-LED-00002": "IF-003", f"{P}-SYS-00001": "PR-001", f"{P}-SYS-00002": "DB-001", f"{P}-SYS-00003": "RC-001",
          f"{P}-SYS-00004": "DB-002"}


def legacy_sad() -> str:
    text = sad()
    for new, old in LEGACY.items():
        text = text.replace(new, old)
    return text


def test_an_older_sad_keeps_its_c_if_db_numbers_and_both_the_gate_and_swit_still_read_them(tmp_path):
    """User decision 2026-12-20: new documents use the guide's IDs, existing ones are left as they are."""
    code, res = check(tmp_path, legacy_sad())
    assert code == 0 and not res["items_without_number"] and not res["duplicated_numbers"], res
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    (tmp_path / "old.md").write_text(legacy_sad(), encoding="utf-8")
    m = vz.sad_model(h, tmp_path / "old.md")
    assert [c["short"] for c in m["components"]] == ["C-BTN", "C-LED"], m["error"]
    model = json.loads(Path(m["model"]).read_text(encoding="utf-8"))
    assert sorted(i["id"] for i in model["interfaces"]) == ["IF-001", "IF-002", "IF-003"]
    assert not [w for w in model["warnings"] if w["code"] == "NO-ID"]


def test_a_case_register_numbered_the_older_way_keeps_its_format(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    (tmp_path / "sad.md").write_text(sad(), encoding="utf-8")
    m = vz.sad_model(h, tmp_path / "sad.md")
    sys.path.insert(0, str(SKILLS / "swit" / "scripts"))
    sys.path.insert(0, str(SKILLS / "swit" / "scripts" / "cases"))
    try:
        from common import Project
        import derive
        pf = tmp_path / "swit_project.json"
        pf.write_text(json.dumps({"project": {"name": "demo", "id_scheme": {"product": "HODM", "project": "GEN-DEMO"}},
                                  "workspace": "ws", "sad": {"path": str(tmp_path / "sad.md")}}), encoding="utf-8")
        reg = {"meta": {}, "cases": [{"id": "SWIT-00007", "slot": "gone", "status": "Obsolete"}]}
        derive.derive(json.loads(Path(m["model"]).read_text(encoding="utf-8")), Project(pf), reg)
    finally:
        sys.path.remove(str(SKILLS / "swit" / "scripts" / "cases"))
        sys.path.remove(str(SKILLS / "swit" / "scripts"))
    new = [c["id"] for c in reg["cases"] if c["slot"] != "gone"]
    assert new and all(i.startswith("SWIT-") and int(i[5:]) > 7 for i in new)


def test_the_id_rule_of_the_project_goes_into_every_design_and_verification_job(tmp_path):
    from orchestrator import design as dz, projects
    ids = {"product": "HODM", "project": "GEN-PLATA1.0"}
    assert projects.id_ready({"ids": ids}) and not projects.id_problems({})          # not set at all: no problem
    assert projects.id_problems({"ids": {"product": "hodm", "project": "GEN PLAT"}})   # lower case, space
    srs = {"id": "DS-001", "kind": "srs", "title": "demo", "root": str(tmp_path), "output_dirs": {"srs": str(tmp_path)},
           "inputs": {}, "decisions": {}, "ids": ids}
    assert dz.build_job(srs, "srs")["ids"] == ids
    assert "ids" not in dz.build_job({**srs, "ids": {}}, "srs")                       # none: the skill's old format
    swdd = {**srs, "kind": "swdd", "output_dirs": {"swdd": str(tmp_path)}, "prefix": "demo"}
    assert dz.build_swdd_job(swdd, "button", str(tmp_path), tmp_path)["ids"]["prefix"] == "HODM-SWDD-GEN-PLATA1.0-BUTTON-"
    ut = {"id": "UT-001", "kind": "ut", "title": "d", "root": str(tmp_path), "out_dir": "", "inputs": {},
          "settings": {"ids": ids}}
    assert vz.build_ut_job(ut, "button", str(tmp_path), "make")["id_prefix"] == "HODM-SWUT-GEN-PLATA1.0-BUTTON-"
    assert vz.build_ut_job({**ut, "settings": {}}, "button", str(tmp_path), "make")["id_prefix"] == ""
    it = {**ut, "id": "IT-001", "kind": "it"}
    assert vz.swit_project(it)["project"]["id_scheme"] == ids
    for doc in ("srs-generator/SKILL.md", "sad-generator/SKILL.md", "swdd-generator/SKILL.md", "swuv/SKILL.md"):
        text = (SKILLS / doc).read_text(encoding="utf-8")
        assert "配置管理指南" in text and ("`ids`" in text or "`ids.prefix`" in text or "`id_prefix`" in text), doc


def test_the_project_page_keeps_the_id_rule_and_refuses_a_malformed_one(tmp_path):
    from orchestrator import projects
    h = Home(tmp_path / "home")
    path = projects.save_project(h, "demo", {"repo": str(tmp_path), "target_branch": "main",
                                             "ids": {"product": "HODM", "project": "GEN-DEMO"}})
    assert "GEN-DEMO" in path.read_text(encoding="utf-8")
    bad = projects.validate_project({"repo": str(tmp_path), "ids": {"product": "HODM", "project": "GEN DEMO"}})
    assert any(p.startswith("ID 规则：") for p in bad)
    assert "ids" in projects.SOFT_KEYS                     # changing it does not restart work in progress
