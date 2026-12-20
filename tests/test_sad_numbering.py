"""SAD items carry the SAD's own stable numbers (user decision 2026-12-20: no CodeBeamer any more, so no SWAD IDs).

The traceability matrices need an ID for every item they point at (044 / 042: components; 022: interfaces, dynamic
behaviour, resources, performance). sad-generator numbers them — components C-XXX, interfaces IF-001 (接口ID column),
DB-001 / RC-001 / PR-001 at the end of the heading — its trace_check gate reports missing numbers and fails on a
number used twice, and swit reads the numbers instead of CodeBeamer's."""
import json
import subprocess
import sys
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home
from orchestrator import verify as vz

SKILLS = CODE_ROOT / "skills"
SRS = "# SRS\n\n| 需求ID | X_SRS_BTN_001 |\n|---|---|\n\n| 需求ID | X_SRS_LED_001 |\n|---|---|\n"


def sad(numbered: bool = True, dup: bool = False) -> str:
    n = (lambda x: f" {x}") if numbered else (lambda x: "")
    ifcol = ("| 接口ID | 服务名 | 原型/签名 | 描述 |\n|---|---|---|---|\n"
             f"| IF-001 | Btn_Main | `void Btn_Main(void)` | 采样 |\n| IF-002 | Btn_Get | `bool Btn_Get(void)` | 事件 |\n") \
        if numbered else ("| 服务名 | 原型/签名 | 描述 |\n|---|---|---|\n| Btn_Main | `void Btn_Main(void)` | 采样 |\n")
    led = "| 接口ID | 服务名 | 原型/签名 | 描述 |\n|---|---|---|---|\n" \
          f"| {'IF-002' if dup else 'IF-003'} | Led_Set | `void Led_Set(bool on)` | 点灯 |\n"
    return (f"# 软件架构设计\n\n# 5 实时分析\n\n## 5.1 进程识别{n('PR-001')}\n\n10 ms 周期任务。\n\n"
            f"## 5.3 软件运行模式{n('DB-001')}\n\n上电 → 运行。\n\n## 5.5 共享资源{n('RC-001')}\n\n按下事件标志。\n\n"
            "# 7 架构设计\n\n### 7.2.3 组件定义\n\n| 组件ID | 组件名/实现模块 | 所属层 | 实现需求 |\n|---|---|---|---|\n"
            "| C-BTN | 按键 `button` | 驱动层 | X_SRS_BTN_001 |\n| C-LED | 指示灯 `led` | 驱动层 | X_SRS_LED_001 |\n\n"
            "# 8 软件组件 Software Components\n\n## 8.1 驱动层\n\n### 8.1.1 按键 C-BTN\n\n组件 API：\n\n" + ifcol +
            "\n### 8.1.2 指示灯 C-LED\n\n组件 API：\n\n" + led +
            f"\n# 9 时序管理\n\n## 9.1 初始化时序{n('DB-002')}\n\n```plantuml\n@startuml\nA -> B : init\n@enduml\n```\n")


def check(tmp_path: Path, text: str) -> tuple[int, dict]:
    (tmp_path / "srs.md").write_text(SRS, encoding="utf-8")
    (tmp_path / "sad.md").write_text(text, encoding="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / "sad-generator" / "scripts" / "trace_check.py"),
                        "--srs", str(tmp_path / "srs.md"), "--sad", str(tmp_path / "sad.md"), "--reverse", "--json"],
                       capture_output=True, text=True, encoding="utf-8")
    return r.returncode, json.loads(r.stdout)


def test_the_gate_reports_missing_numbers_and_fails_on_a_number_used_twice(tmp_path):
    code, res = check(tmp_path, sad())
    assert code == 0 and res["items_without_number"] == [] and res["duplicated_numbers"] == []
    code, res = check(tmp_path, sad(numbered=False))
    assert code == 0                                                   # an older SAD: told, not blocked
    assert {"5.1 进程识别（缺 PR-xxx）", "5.3 软件运行模式（缺 DB-xxx）", "5.5 共享资源（缺 RC-xxx）",
            "9.1 初始化时序（缺 DB-xxx）"} <= set(res["items_without_number"])
    assert any("接口ID" in x for x in res["items_without_number"])
    code, res = check(tmp_path, sad(dup=True))
    assert code == 1 and res["duplicated_numbers"] == ["IF-002（Btn_Get / Led_Set）"]   # one number, two interfaces


def test_swit_reads_the_sads_own_numbers(tmp_path):
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    (tmp_path / "sad.md").write_text(sad(), encoding="utf-8")
    m = vz.sad_model(h, tmp_path / "sad.md")
    assert [(c["short"], c["id"]) for c in m["components"]] == [("C-BTN", "C-BTN"), ("C-LED", "C-LED")], m["error"]
    model = json.loads(Path(m["model"]).read_text(encoding="utf-8"))
    assert sorted(i["id"] for i in model["interfaces"]) == ["IF-001", "IF-002", "IF-003"]
    assert {a["id"] for a in model["dynamic"]} == {"DB-001", "DB-002"}
    assert [a["id"] for a in model["resource"]] == ["RC-001"] and [a["id"] for a in model["performance"]] == ["PR-001"]
    assert not [w for w in model["warnings"] if w["code"] == "NO-ID"]
    assert "CodeBeamer" not in (SKILLS / "swit" / "SKILL.md").read_text(encoding="utf-8")
