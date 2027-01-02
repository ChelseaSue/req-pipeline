"""Every workbench page builds without an error, for items in every state (lesson 46).

Twice a page broke only when it was opened: a function the page used was defined after the code that first drew it
(the list page's filter, then the 忽略 button of the reminder banner). Backend tests cannot see that, so this test
starts a real server with items in all states and opens every page; NiceGUI builds a page while answering the request,
so an error shows up as a non-200 answer or a traceback in the server log."""
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from orchestrator.config import Home
from orchestrator.store import Store

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def titles(body: str) -> list[tuple[str, str]]:
    """(text, address) of each title in the top bar; the page being shown has no address, 任务列表 above a task has one."""
    kids = re.search(r'"wb-nav"[^{}]*"children":\[([\d,]+)\]', body).group(1).split(",")
    out = []
    for k in kids:
        own = re.search(rf'"{k}":(\{{.*?\}}),"\d+":', body).group(1)
        href = re.search(r'"href":"([^"]*)"', own)
        assert bool(href) != ("aria-current" in own) and ('"active"' in own or href), own
        out.append((re.search(r'"text":"([^"]*)"', own).group(1), href.group(1) if href else ""))
    return out


def items(h: Home) -> list[str]:
    s = Store(h.requirements, h.events)
    ids = []

    def make(status: str, kind: str = "requirement", **extra) -> None:
        r = s.create(title=f"{status} 任务", description="描述", acceptance_criteria=["准则"], project="demo", kind=kind,
                     skip=["swe4"] if status == "develop" else None)
        r.update(extra)
        if status != "new":
            s.transition(r, status, "orchestrator", f"to {status}")
        ids.append(r["id"])

    make("new")
    make("develop")
    make("pending_approval", design={"round": 1, "A": {"summary": "方案甲", "software_related": False,
                                                        "software_reason": "硬件问题"}, "B": {"summary": "方案乙"}},
         reviews={"by_agent1": {"recommend": "A", "totals": {"A": 40, "B": 30}, "must_fix": ["x"],
                                "software_opinion": "同意"}})
    make("blocked", kind="bug", block_reason="编译失败超过 3 次", blocked_from="build_check")
    make("paused", paused_from="design_b")
    make("pending_acceptance", target_branch="main", changed_modules=["button"],
         artifacts={"merge_commit": "abc123def456", "changed_files": ["src/button.c"]},
         outputs={"unit_verify": {"summary": "12 个用例全部通过"}})
    make("pending_acceptance", push_pending=True, push_problem="连不上远程")
    make("done", push_pending=True, push_problem="连不上远程")
    make("done")
    make("rejected")
    make("cancelled")
    make("unrelated", kind="bug")
    make("paused", paused_from="design_b", pause=paused_at("design_b"))
    return ids


def paused_at(step: str) -> dict:
    """task["pause"] of a task whose agent reached the account's limit (quota.py)."""
    at = (datetime.now().astimezone() + timedelta(hours=2)).replace(microsecond=0)
    return {"cli": "claude", "step": step, "at": at.isoformat(), "resume_at": (at + timedelta(minutes=1)).isoformat(), "error": ""}


def design_items(h: Home, repo: Path) -> list[str]:
    """Design tasks (设计板块) in every state."""
    from orchestrator.design import DesignStore
    s = DesignStore(h)
    md = repo / "design" / "x_SRS.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("# SRS\n【TBD-待补充：NVM】\n", encoding="utf-8")
    ids = []
    for kind, status, extra in (
            # the SRS draft has a 功能安全设计要求 (2026-12-25): its HARA / ASIL decision shows as provided
            ("srs", "draft", {"inputs": {"safety_req": {"paths": [md.as_posix()], "candidates": [], "source": "手动选择"},
                                         # two versions of one HSI, a copy of the first, a checklist left out (2026-12-29)
                                         "hsi": {"paths": [f"{repo.as_posix()}/HSI/HSI_V1.{n}.xlsx" for n in (0, 1)],
                                                 "candidates": [], "source": "脚本匹配",
                                                 "copies": {f"{repo.as_posix()}/HSI/HSI_V1.0.xlsx": ["D:/old/HSI_V1.0.xlsx"]},
                                                 "groups": {"hsi": [f"{repo.as_posix()}/HSI/HSI_V1.{n}.xlsx" for n in (0, 1)]},
                                                 "left_out": [f"{repo.as_posix()}/HSI/HSI_评审检查单.xlsx"]}}}),
            ("sad", "draft", {}), ("joint", "queued", {}), ("joint", "gen_sad", {}),
            ("srs", "done", {"trace": True, "results": {"srs": {
                "trace": {"xlsx": md.with_suffix(".xlsx").as_posix(), "lines": ["系统需求 3 条，已追溯 2，覆盖率 66.7%"],
                          "gaps": ["系统需求 SR-01-003 未追溯到软件需求"], "gap_count": 1, "warnings": ["引用了清单里没有的 SR-9"]},
                "md": md.as_posix(), "docx": "", "tbd": 1, "summary": "生成了",
                "docx_notes": ["模板没有章节「法规要求」，没有写入（含正文）"],
                "gates": [{"name": "SRS 结构（所选模板）", "ok": False, "full": True, "output": "差异 1 处\n  ✗ 缺少模板章节「范围」"},
                          {"name": "提示示例", "ok": True, "output": "", "hints": ["接口「供电电压」只在一侧"]}],
                "autofix": {"rounds": 1, "changes": ["补上接收方的输入行"], "not_done": ["图没有图源"], "left": []},
                "conflicts": [{"item": "SWR-001 超时", "code": "app.c:Timeout() 用 500 ms",
                               "document": "系统需求 SR-01-001 写 300 ms", "adopted": "按代码写 500 ms"}],
                                                 "new_gaps": [{"item": "通信矩阵", "impact": "3.5"}]}}}),
            ("sad", "done", {"results": {"sad": {"md": md.as_posix(), "tbd": 0, "gates": [
                {"name": "双向追溯", "ok": False, "output": "未覆盖 2 条"}, {"name": "分层自洽", "ok": True, "output": ""}]}}}),
            ("joint", "failed", {"failed_step": "export", "fail_reason": "模板转换失败"}), ("srs", "cancelled", {})):
        t = s.create(kind=kind, title=f"{kind}-{status}", project="demo", root=str(repo),
                     output_dir=(repo / "design").as_posix(), word=False, inputs={})
        t.update(extra)
        if status != "draft":
            s.transition(t, status, "orchestrator", f"to {status}")
        else:
            s.save(t)
        ids.append(t["id"])
    # 软件详细设计: modules instead of documents, one result per module
    mods = {"paths": [(repo / "Source/ModA").as_posix(), (repo / "Source/ModB").as_posix()],
            "candidates": [], "source": "手动选择"}
    sad = {"paths": [md.as_posix()], "candidates": [], "source": "脚本匹配"}
    for status, inputs, extra in (
            ("draft", {"modules": {"paths": [], "candidates": mods["paths"], "source": ""}}, {}),
            ("draft", {"modules": mods, "sad_doc": sad}, {}),
            ("gen_swdd", {"modules": mods}, {"results": {"swdd": {"modules": {"ModA": {"md": md.as_posix(), "tbd": 0}}}}}),
            ("done", {"modules": mods, "sad_doc": sad}, {"results": {"swdd": {"modules": {
                "ModA": {"md": md.as_posix(), "docx": md.as_posix(), "tbd": 1, "units": 5, "deviations": [],
                         "docx_notes": ["模板的章节「配置说明」SWDD 里没有，写了待补充"],
                         "summary": "生成了", "new_gaps": [{"item": "ASIL", "impact": "2.4.2"}], "notes": ""},
                "ModB": {"md": md.as_posix(), "tbd": 0, "units": 2, "deviations": ["SAD 写接口 A，代码是 B"],
                         "summary": "", "new_gaps": [], "notes": "cscope 不可用"}},
                "trace": {"xlsx": md.with_suffix(".xlsx").as_posix(), "lines": ["架构组件 2 个，已有详设 2，覆盖率 100.0%"],
                          "gaps": [], "gap_count": 0, "warnings": []}}}}),
            ("failed", {"modules": mods}, {"failed_step": "gen_swdd", "fail_reason": "模块 ModB 的 SWDD 生成失败：超时"})):
        t = s.create(kind="swdd", title=f"swdd-{status}", project="demo", root=str(repo), word=False, inputs=inputs,
                     output_dirs={"swdd": (repo / "aspice/swe.3").as_posix()}, prefix="demo")
        t.update(extra)
        if status != "draft":
            s.transition(t, status, "orchestrator", f"to {status}")
        ids.append(t["id"])
    # 软件详细设计 → 只生成追溯矩阵 (2026-12-25): one 追溯整理 per module
    tdir = repo / "runs-demo" / "trace_source"
    (tdir / "ModA").mkdir(parents=True, exist_ok=True)
    (tdir / "ModA" / "ModA_Software_Detailed_Design_trace.md").write_text("| Unit ID | Unit name |\n", encoding="utf-8")
    t = s.create(kind="swdd_trace", title="swdd_trace-done", project="demo", root=str(repo), word=False, trace=True,
                 inputs={"swdd_docs": {"paths": [md.as_posix()], "candidates": [], "source": "脚本匹配"}},
                 output_dirs={"swdd": (repo / "design").as_posix()})
    t["results"] = {"swdd": {"trace_source": tdir.as_posix(), "summary": "整理了 1 个模块", "notes": "",
                             "source_warnings": [], "trace": {"xlsx": md.with_suffix(".xlsx").as_posix(),
                                                              "lines": ["架构组件 1 个，已有详设 1"], "gaps": [],
                                                              "gap_count": 0, "warnings": []}}}
    s.transition(t, "done", "orchestrator", "to done")
    ids.append(t["id"])
    # paused at the account's limit (2026-12-30), its inputs being the copies in its worktree
    wt = repo.parent / "wt" / "DS-paused"
    t = s.create(kind="srs", title="srs-paused", project="demo", root=str(repo), word=False, output_dir=(repo / "design").as_posix(),
                 inputs={"system_req": {"paths": [(wt / "design/x_SRS.md").as_posix()], "candidates": [], "source": "手动选择"}})
    t.update(pause=paused_at("gen_srs"), work={"worktree": wt.as_posix(), "repo": str(repo)})
    s.transition(t, "paused", "orchestrator", "Claude Code 的用量用完了")
    ids.append(t["id"])
    # 只生成追溯矩阵 (2026-12-24): running (the step clock, actions in words) and done
    src = repo / "runs-demo" / "trace_source.md"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("| 需求ID | 标题 | 覆盖需求 |\n|---|---|---|\n| SW-1 | 甲 | SR-1 |\n", encoding="utf-8")
    srs = {"paths": [md.as_posix()], "candidates": [], "source": "项目信息"}
    for status, extra in (("gen_trace", {}), ("done", {"results": {"srs": {
            "trace_source": src.as_posix(), "summary": "整理了 1 条", "notes": "", "source_warnings": [],
            "trace": {"xlsx": md.with_suffix(".xlsx").as_posix(), "lines": ["系统需求 1 条，已追溯 1，覆盖率 100.0%"],
                      "gaps": [], "gap_count": 0, "warnings": ["追溯整理里有 1 个软件需求编号在软件需求规范 SRS里找不到原文"]}}}})):
        t = s.create(kind="srs_trace", title=f"trace-{status}", project="demo", root=str(repo), word=False, trace=True,
                     inputs={"srs": srs}, output_dirs={"srs": (repo / "design").as_posix()})
        t.update(extra)
        s.transition(t, status, "orchestrator", f"to {status}")
        ids.append(t["id"])
    # 人工验收 (2026-12-25): waiting, after one round of feedback, with a refused acceptance
    shot = repo / "runs-demo" / "截图.png"
    shot.write_bytes(b"\x89PNG")
    t = s.create(kind="srs", title="srs-review", project="demo", root=str(repo), word=False, inputs={},
                 output_dir=(repo / "design").as_posix())
    t.update(results={"srs": {"md": md.as_posix(), "tbd": 1, "summary": "生成了", "conflicts": [
                 {"item": "SWR-003 重试次数", "code": "com.c:Retry() 3 次", "document": "系统架构 SA-2 写 5 次",
                  "adopted": "按代码写 3 次"}], "proposals": [
                 {"id": "01", "item": "按键去抖时间", "section": "4.2", "proposal": "持续 40 ms 有效", "reason": "没有外设参数", "marked": True},
                 {"id": "02", "item": "采集组件", "section": "3.8", "proposal": "单独一个组件", "reason": "", "marked": True}]}},
             conflict_review={"srs:p1": {"choice": "hold", "text": "等架构组", "written": True}},
             feedback=[{"round": 1, "text": "3.2 节超时改为 500 ms", "files": [shot.as_posix()], "time": "2026-12-25T10:00:00+08:00",
                        "reply": {"summary": "改了 3.2 节", "changes": ["SRS 3.2 SWR-012：超时 500 ms"],
                                  "not_done": ["4.1 节的 CAN 表：输入里没有通信矩阵"], "notes": ""}}],
             accept_error="文档已生成，没有提交到开发分支 main：有了别的提交：x_SRS.md")
    s.transition(t, "review", "orchestrator", "第 1 轮修改已输出；等待人工验收")
    ids.append(t["id"])
    # an architecture document written from an SRS that has a newer version now (2026-12-30)
    used, now = md.with_name("used_SRS.md"), md.with_name("now_SRS.md")
    for f, v, text in ((used, "V0.3", "300 ms"), (now, "V0.4", "500 ms")):
        f.write_text(f"## 文档修订历史\n\n| {v} | x |\n\n## 4.1 需求\n\n| 需求ID | SW-1 |\n|---|---|\n| 标题 | 超时 |\n| 描述 | {text} |\n",
                     encoding="utf-8")
    t = s.create(kind="sad", title="sad-newer-srs", project="", root=str(repo), word=False, output_dir=(repo / "design").as_posix(),
                 inputs={"srs": {"paths": [now.as_posix()], "candidates": [], "source": "手动选择"}})
    t.update(results={"sad": {"md": md.as_posix(), "tbd": 0, "summary": "生成了"}},
             srs_used={"file": used.as_posix(), "version": "V0.3"})
    s.transition(t, "review", "orchestrator", "已输出；等待人工验收")
    ids.append(t["id"])
    # sent back by the person: queued for the round of changes (2026-12-30)
    t = s.create(kind="sad", title="sad-sent-back", project="", root=str(repo), word=False, output_dir=(repo / "design").as_posix(),
                 inputs={"srs": {"paths": [now.as_posix()], "candidates": [], "source": "手动选择"}})
    t["input_log"] = [{"time": "2026-12-30T08:00:00+08:00", "files": [{"label": "通信矩阵", "path": "D:/old/旧矩阵.xlsx"}]},
                      {"time": "2026-12-30T09:00:00+08:00", "files": [{"label": "软件需求规范 SRS", "path": now.as_posix()}]}]
    t.update(results={"sad": {"md": md.as_posix(), "tbd": 0, "summary": "生成了", "conflicts": [
                 {"item": "超时", "srs": "300 ms", "code": "", "document": "500 ms", "adopted": "300 ms"}]}},
             feedback=[{"round": 1, "text": "改 3.2 节", "files": [], "time": "2026-12-30T10:00:00+08:00"}], resume_to="revise")
    s.transition(t, "queued", "human", "验收不通过，第 1 轮意见")
    ids.append(t["id"])
    return ids


def verify_items(h: Home, repo: Path) -> list[str]:
    """Verification tasks (验证板块) in every state."""
    from orchestrator.verify import VerifyStore
    s = VerifyStore(h)
    rep = repo / "aspice/swe.4/ModA/report/unit_verification_report.html"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text("<html></html>", encoding="utf-8")
    swdd = repo / "aspice/swe.3/ModA/demo_ModA_Software_Detailed_Design_Document_EN.md"
    swdd.parent.mkdir(parents=True, exist_ok=True)
    swdd.write_text("# SWDD", encoding="utf-8")
    mods = {"paths": [(repo / "Source/ModA").as_posix()], "candidates": [], "source": "手动选择"}
    ut_in = {"modules": mods, "swdd": {"ModA": {"path": swdd.as_posix(), "candidates": [], "source": "脚本匹配"}}}
    module = {"passed": True, "reasons": [], "executed": 5, "tests_run": 6, "failed": 0, "passed_tests": 6,
              "statement": 1.0, "branch": 1.0, "targets": {"statement": 1.0, "branch": 1.0}, "misra_ok": True,
              "ccn_max": 4, "ccn_limit": 15, "files": {"unit_report": rep.as_posix()}, "source": "", "cases": 5,
              "workspace": rep.parent.parent.as_posix(), "summary": "5 条全部通过", "defects": [],
              "coverage_gaps": ["第 12 行短路后不可达"], "notes": "", "stray": []}
    bad = {**module, "passed": False, "failed": 1, "statement": 0.8, "reasons": ["1 个测试失败"], "stray": ["src/x.c"],
           "defects": [{"case": "SUT-00003", "expected": "1", "actual": "0", "location": "moda.c:42"}]}
    sad = repo / "aspice/swe.2/demo_SAD.md"
    sad.parent.mkdir(parents=True, exist_ok=True)
    sad.write_text("# SAD", encoding="utf-8")
    for n in ("软件集成测试报告-V1.1.xlsx", "软件集成测试报告-V1.2.xlsx"):   # two versions: the page asks which one
        (repo / n).write_bytes(b"x")
    it_in = {"sad": {"paths": [sad.as_posix()], "source": "脚本匹配"},
             "templates_dir": {"paths": [repo.as_posix()], "source": "手动选择"},
             "components": [{"short": "MODA", "id": "C-MODA", "name": "A", "dir": mods["paths"][0], "source": "脚本匹配"},
                            {"short": "MCAL", "id": "C-MCAL", "name": "drivers", "dir": "", "source": "不在范围"},
                            {"short": "COM", "id": "C-COM", "name": "com", "dir": "", "source": ""}]}
    it_done = {"mode": "full", "rounds": ["1"], "summary": "18 条", "passed": False, "verdict": "未通过（1 条用例失败）",
               "cases": {"total": 18, "executed": 16, "passed": 15, "failed": 1, "na": 2},
               "function_coverage": 0.95, "call_coverage": 0.9, "resources": "ROM 44 / 64 KB",
               "failures": [{"id": "SWIT-00008", "title": "会话超时恢复", "why": "期望 3 拍，实测 5 拍"}],
               "na": [{"id": "SWIT-00017", "title": "任务执行时间", "why": "依赖目标硬件"}],
               "gate": {"ok": True, "output": "PASS"}, "deliverables": {"record": rep.as_posix(), "report": rep.as_posix()},
               "head": "abc1234", "notes": "", "stray": []}
    ids = []
    for kind, status, inputs, extra in (
            ("ut", "draft", {"modules": {"paths": [], "candidates": mods["paths"]}}, {}),
            ("ut", "gen_ut", ut_in, {"results": {"modules": {"ModA": module}}}),
            ("ut", "done", ut_in, {"results": {"modules": {"ModA": module}, "passed": True, "verdict": "通过"}}),
            ("ut", "done", ut_in, {"results": {"modules": {"ModA": bad}, "passed": False, "verdict": "未通过（ModA）"}}),
            ("ut", "failed", ut_in, {"failed_step": "gen_ut", "fail_reason": "模块 ModA：没有执行任何测试"}),
            ("ut", "paused", ut_in, {"pause": paused_at("gen_ut")}),
            ("it", "draft", it_in, {}),
            ("it", "queued", it_in, {}),
            ("it", "done", it_in, {"results": it_done}),
            ("it", "done", it_in, {"regression": {"on": True, "previous": rep.as_posix(), "range": "a..HEAD"},
                                   "results": {**it_done, "mode": "regression", "passed": True, "verdict": "通过",
                                               "deliverables": {"regression": rep.as_posix()}}}),
            ("it", "failed", it_in, {"failed_step": "gen_it", "fail_reason": "交付物没有找到：测试报告"}),
            ("it", "cancelled", it_in, {})):
        t = s.create(kind=kind, title=f"{kind}-{status}", root=str(repo), out_dir=(repo / f"aspice/{kind}").as_posix(),
                     inputs=inputs, settings={"version": "V1", "mode": "full", "deliverables": True})
        t.update(extra)
        if status != "draft":
            s.transition(t, status, "orchestrator", f"to {status}")
        ids.append(t["id"])
    return ids


def integrate_items(h: Home, repo: Path) -> list[str]:
    """Integration tasks (集成板块, 2026-12-21) in every state."""
    from orchestrator.integrate import IntegrateStore
    s = IntegrateStore(h)
    hexf = repo / "aspice/release/V1.0.0/fw.hex"
    hexf.parent.mkdir(parents=True, exist_ok=True)
    hexf.write_text(":00000001FF", encoding="utf-8")
    lib = repo.parent / "发版文档"                     # swit's delivery mode: the template library (2026-12-22)
    for n in ("小版本/P_V1_软件提测检查单.docx", "小版本/P_V1_软件版本发布管理表.xlsx", "大版本/P_V1_软件移交通知单.docx",
              "大版本/P-软件合格性测试报告.xlsx"):
        (lib / n).parent.mkdir(parents=True, exist_ok=True)
        (lib / n).write_text("x", encoding="utf-8")
    inputs = {"target": "main", "branches": ["featA", "featB"], "base_ref": "V0.1", "base_commit": "abc1234",
              "components": [], "previous_record": "", "deliver_templates": lib.as_posix(), "release_kind": "大版本",
              "release_versions": {"app": "A2", "dids": "F195=0207"}}
    work = {"branch": "integ-V1.0.0", "worktree": (repo.parent / "wt/IN-001").as_posix(), "start": "abc1234",
            "merged": ["featA", "featB"], "shas": {"featA": "a" * 40, "featB": "b" * 40},
            "it_rounds": [{"mode": "full", "summary": "6 条", "cases": {"total": 6, "executed": 5, "passed": 4, "failed": 1,
                                                                          "na": 1},
                           "failures": [{"id": "C1", "title": "按键切换", "why": "期望亮，实际灭"}], "gate": {"ok": False,
                                                                                                    "output": "TBD 人员"}},
                          {"mode": "regression", "summary": "回归 2 条", "cases": {"total": 6, "executed": 2, "passed": 2,
                                                                               "failed": 0, "na": 1}, "gate": {"ok": True},
                           "outcome": {"round": "R1", "failed": [],
                                       "not_run": [{"id": "SYS-2", "title": "ROM 预算", "component": "", "kind": "target",
                                                    "reason": "map 未配置"},
                                                   {"id": "HAL-4", "title": "节拍接口", "component": "HAL",
                                                    "kind": "missing", "reason": "缺 TickHal"}]},
                           "accepted": ["HAL-4"]}]}
    results = {"merges": [{"ref": "featA", "sha": "a" * 40, "note": "已合并"},
                          {"ref": "featB", "sha": "b" * 40, "note": "已合并，解决了 1 个文件的冲突",
                           "conflicts": [{"path": "src/button/button.c", "how": "两边都保留"}]}],
               "fixes": [{"kind": "it", "summary": "修正 LED 切换", "cause": "组合后的时序问题", "changes": ["src/led/led.c"],
                          "commit": "c" * 40}],
               "unit": {"rounds": [{"modules": ["button"], "problems": []}]},
               "release": {"dir": hexf.parent.as_posix(), "files": [{"name": "fw.hex", "size": 11, "md5": "0" * 32,
                                                                     "crc32": "DEADBEEF", "path": hexf.as_posix()}]},
               "docs": {"files": [hexf.as_posix()], "builtin": True, "tbd": ["接收人"]},
               "accepted": [{"ids": ["HAL-4"], "title": "代码缺节拍接口", "detail": "", "note": "节拍接口下个版本补",
                             "time": "2026-12-22T10:00:00"}],
               "it_reviews": [{"round": 1, "time": "2026-12-22T10:00:00",
                               "problems": [{"id": "P1", "title": "代码缺节拍接口", "cases": ["HAL-4"], "strategy": "ignore",
                                             "note": "节拍接口下个版本补"}]}]}
    ids = []
    for status, extra in (("draft", {}), ("queued", {}), ("resolving", {"work": {**work, "conflict": {"ref": "featB"}}}),
                          ("fixing", {"work": {**work, "pending_fix": {"kind": "it", "detail": "C1"}}}),
                          ("pending_confirm", {"work": work, "results": {**results, "docs": {
                              "files": [hexf.as_posix()], "builtin": False, "kind": "大版本", "summary": "交付文件已写好",
                              "tbd": ["crc_of_data：【TBD-待补充：J-Flash 读取的 CRC of data】"],
                              "carried": [{"doc": "handover", "field": "ic", "label": "软件烧录的IC位号", "value": "U9"}],
                              "skipped": [{"file": "P-软件合格性测试报告.xlsx", "why": "SWE.6 暂不处理"}], "notes": []}}}),
                          ("blocked", {"work": work, "results": results, "blocked_step": "fixing",
                                       "block_reason": "集成测试未通过需要人决定：SAD 与代码不一致"}),
                          ("it_review", {"work": {**work, "it_summary": "2 个问题",
                                                  "it_issues": [{"id": "HAL-4", "title": "节拍接口", "verdict": "not_run",
                                                                 "kind": "missing", "reason": "缺 TickHal"},
                                                                {"id": "SYS-2", "title": "ROM 预算", "verdict": "not_run",
                                                                 "kind": "target", "reason": "map 未配置"}],
                                                  "it_problems": [{"id": "P1", "title": "代码缺 SAD 的节拍接口",
                                                                   "cases": ["HAL-4"], "cause": "TickHal 没有实现",
                                                                   "suggestion": "code", "why": "SAD 已定义"},
                                                                  {"id": "P2", "title": "没有目标机 map", "cases": ["SYS-2"],
                                                                   "cause": "", "suggestion": "input", "why": ""}]},
                                         "results": results}),
                          ("failed", {"failed_step": "gen_it", "fail_reason": "交付物没有找到"}),
                          ("done", {"work": work, "results": {**results, "final": {"merge_commit": "d" * 40, "tag": "V1.0.0",
                                                                                   "pushed": [], "push_errors": ["main：拒绝"],
                                                                                   "remote": "origin"}},
                                    "push_pending": True}),
                          ("cancelled", {})):
        t = s.create(title=f"in-{status}", project="demo", root=str(repo), inputs=dict(inputs),
                     settings={"version": "V1.0.0", "doc_version": "V0.1"})
        t.update(extra)
        if status != "draft":
            s.transition(t, status, "orchestrator", f"to {status}")
        ids.append(t["id"])
    # one that went the whole way, for 数据统计: a test that failed, the person's decision, 30 minutes of confirmation
    t = s.create(title="in-stats", project="demo", root=str(repo), inputs=dict(inputs), settings={"version": "V1.1.0"})
    at, frm = datetime.now().astimezone() - timedelta(days=40), "draft"
    for minute, to, note in ((0, "queued", "提交并入队"), (5, "merging", ""), (6, "build_check", ""), (16, "code_review", ""),
                             (26, "gen_it", ""), (86, "it_analysis", ""), (90, "it_review", ""),
                             (100, "queued", "人工审核集成测试问题：重新测试 1 个"), (101, "gen_it", ""), (131, "release_build", ""),
                             (136, "gen_docs", ""), (146, "pending_confirm", ""), (176, "queued", "确认：合入"),
                             (177, "finalizing", ""), (178, "done", "已合入 main")):
        t["history"].append({"time": (at + timedelta(minutes=minute)).isoformat(timespec="seconds"), "actor": "human",
                             "from": frm, "to": to, "note": note})
        frm = to
    t["status"] = "done"
    s.save(t)
    return ids + [t["id"]]


FAKE_CLI = Path(__file__).with_name("fake_model_cli.py")


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("pages") / "home"
    h = Home(home)
    h.root.mkdir(parents=True)
    repo = tmp_path_factory.mktemp("repo")
    h.config.write_text(yaml.safe_dump({"projects": {"demo": {"repo": str(repo), "target_branch": "main"}},
                                        # programs that only list their models (模型设置); nothing else starts them here
                                        "agents": {"agent1": {"cli": "claude", "model": "claude-opus-5-5", "command": [
                                                       sys.executable, str(FAKE_CLI), "claude", "2.1.358"]},
                                                   "agent2": {"cli": "codex", "command": [
                                                       sys.executable, str(FAKE_CLI), "codex", "0.180.0"]}}}),
                        encoding="utf-8")
    ids = items(h) + design_items(h, repo) + verify_items(h, repo) + integrate_items(h, repo)
    port = free_port()
    log = home / "serve-test.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "NICEGUI"))}   # else NiceGUI's test mode
    env.update(REQ_PIPELINE_NO_KICK="1", PYTHONIOENCODING="utf-8", REQ_PIPELINE_HOME=str(home))
    with open(log, "w", encoding="utf-8") as out:
        p = subprocess.Popen([sys.executable, "-m", "orchestrator", "--home", str(home), "serve", "--port", str(port)],
                             cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if get(base + "/api/ping")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail("server did not start:\n" + log.read_text(encoding="utf-8", errors="replace")[-3000:])
        yield base, ids, log
    finally:
        p.terminate()
        p.wait(timeout=20)


PAGES = ["/", "/?tab=history", "/?tab=current&status=blocked", "/new", "/new?kind=bug", "/new?tab=batch",
         "/new?tab=batch&kind=bug", "/project", "/stats", "/stats?tab=single",
         "/design", "/design?status=draft&days=", "/design/new", "/design/new/srs", "/design/new/sad",
         "/design/new/joint", "/design/new/joint?from=DS-001", "/design/new/srs?from=DS-001&edit=1",
         "/design/new/swdd", "/design/new/swdd?from=DS-010&edit=1", "/design?kind=swdd", "/design/new/srs_trace",
         "/design/new/sad_trace", "/design/new/swdd_trace",
         "/verify", "/verify/new", "/verify/new/ut", "/verify/new/it", "/verify/new/qt", "/verify/new/xx",
         "/verify/new/ut?from=UT-001&edit=1", "/verify/new/it?from=IT-001&edit=1", "/verify/new/it?from=IT-003",
         "/?board=verify", "/?board=verify&kind=ut", "/integrate", "/integrate/new", "/integrate/new?from=IN-001&edit=1",
         "/?board=integrate", "/models", "/integrate/stats", "/integrate/stats?tab=single", "/integrate/stats?tab=x&start=bad",
         "/integrate/stats?tab=single&task=IN-999"]


def test_every_page_builds(server):
    base, ids, log = server
    urls = PAGES + [f"/design/{rid}" if rid.startswith("DS-") else f"/verify/{rid}" if rid.startswith(("UT-", "IT-"))
                    else f"/integrate/{rid}" if rid.startswith("IN-") else f"/req/{rid}" for rid in ids] + \
        ["/verify/UT-999", "/integrate/IN-999"]
    bad = []
    for u in urls:
        code, body = get(base + u)
        if code != 200:
            bad.append(f"{u}: HTTP {code}")
    text = log.read_text(encoding="utf-8", errors="replace")
    assert not bad, "\n".join(bad) + "\n" + text[-4000:]
    assert "Traceback" not in text, text[-4000:]


def test_every_page_can_go_back_and_forward(server):
    """User request 2026-12-31: the workbench window has no browser bar."""
    base, ids, _ = server
    for u in ("/", "/new", "/project", "/models", "/verify/new/ut", f"/req/{ids[0]}"):
        body = get(base + u)[1]
        assert "history.back()" in body and "history.forward()" in body and "返回上一页" in body, u


def test_a_new_task_page_carries_the_id_of_what_was_filled_in(server):
    """返回 asks for the same address, id included, and gets the page as it was left (lesson 176)."""
    base, _, _ = server
    for u in ("/new", "/new?tab=batch", "/design/new/sad", "/verify/new/ut", "/integrate/new"):
        kid = re.search(r"set\('keep','([0-9a-f]{16})'\)", get(base + u)[1]).group(1)
        again = get(base + u + ("&" if "?" in u else "?") + f"keep={kid}")[1]
        assert "set('keep'" not in again, u                                 # known: the address stays


def test_every_page_has_the_four_blocks_and_no_current_project(server):
    """UI v5 frame (2026-12-18): side bar 开发 / 设计 / 验证 / 集成 + 项目信息. The 当前工程 of the top bar was
    removed (user request 2026-12-23): every new task chooses its 所属工程, by default the last one used."""
    base, ids, _ = server
    for u in ("/", "/new", "/project", "/stats", f"/req/{ids[0]}"):
        code, body = get(base + u)
        assert code == 200, u
        for text in ("任务列表", "开发", "设计", "验证", "集成", "项目信息"):
            assert text in body, (u, text)
        assert "当前工程" not in body and "wb-current-select" not in body, u
    assert "录入使用的工程" not in get(base + "/project")[1]


def test_the_mark_beside_the_name_is_also_the_icon_of_the_window(server):
    """User request 2027-01-02: the bar chart did not say what the program is, and the task bar showed another icon."""
    from urllib.parse import quote

    from orchestrator.web_style import LOGO
    body = get(server[0] + "/")[1]
    assert f"data:image/svg+xml,{quote(LOGO)}" in body          # the icon of the browser tab and of the window
    own = re.search(r'\{[^{}]*"wb-logo"[^{}]*\{[^{}]*\}', body).group(0)
    assert "M13 11.5l-3 2.8 3 2.8" in own and "bar_chart" not in body


def test_the_kinds_of_a_block_are_the_titles_of_the_top_bar(server):
    """User request 2027-01-01: no 新建设计 / 新建验证 above a second row of tabs; the page being shown is no link, a click
    on it must not empty the form."""
    base, ids, _ = server
    design = {"srs": "软件需求设计", "sad": "软件架构设计", "swdd": "软件详细设计"}
    verify = {"ut": "软件单元测试", "it": "软件集成测试", "qt": "软件合格性测试"}
    joint = next(i for i in ids if i.startswith("DS-") and "joint-failed" in get(base + f"/design/{i}")[1])
    for url, doc in (("new", "srs"), ("new/srs", "srs"), ("new/sad", "sad"), ("new/swdd", "swdd"), ("new/srs_trace", "srs"),
                     ("new/sad_trace", "sad"), ("new/swdd_trace", "swdd"), ("new/srs?from=DS-001&edit=1", "srs"),
                     ("new/swdd?from=DS-010&edit=1", "swdd"), (f"new/joint?from={joint}&edit=1", "srs")):
        body = get(f"{base}/design/{url}")[1]
        assert titles(body) == [(t, "" if k == doc else f"/design/new/{k}") for k, t in design.items()], url
        assert "q-tabs" not in body and "新建设计" not in body, url
        assert ('"返回 DS-' in body) == ("from=" in url), url
    for url, kind in (("new", "ut"), ("new/it", "it"), ("new/qt", "qt"), ("new/ut?from=UT-001&edit=1", "ut")):
        body = get(f"{base}/verify/{url}")[1]
        assert titles(body) == [(t, "" if k == kind else f"/verify/new/{k}") for k, t in verify.items()], url
        assert "q-tabs" not in body and "新建验证" not in body, url
    for url, here in (("/new?kind=bug", "新建任务"), ("/new?tab=batch&kind=bug", "批量导入")):       # the other one keeps the kind
        shown = dict(titles(get(base + url)[1]))
        assert list(shown) == ["新建任务", "批量导入", "数据统计"] and shown.pop(here) == "", url
        assert all("kind=bug" in v and "project=" in v for k, v in shown.items() if k != "数据统计"), shown
    assert titles(get(base + "/stats")[1])[2] == ("数据统计", "")
    assert titles(get(base + "/integrate/new")[1]) == [("新建集成", ""), ("数据统计", "/integrate/stats")]
    assert titles(get(base + "/integrate/stats")[1]) == [("新建集成", "/integrate/new"), ("数据统计", "")]
    for url, only in (("/", "任务列表"), ("/project", "项目信息"), ("/models", "模型设置")):
        assert titles(get(base + url)[1]) == [(only, "")], url
    for i in (ids[0], "DS-001"):                                            # a task's page: back to the list
        assert titles(get(base + (f"/design/{i}" if i.startswith("DS-") else f"/req/{i}"))[1]) == [("任务列表", "/")], i


def test_the_statistics_of_the_integration_board(server):
    """User request 2027-01-02: 集成 has a statistics page like 开发, in the same layout, over its own steps."""
    base, ids, _ = server
    iid = ids[-1]
    body = get(base + "/integrate/stats")[1]                     # the last 90 days: the task ended 40 days ago
    for text in ("综合统计", "单任务明细", "1 项", "完成与取消", "2 小时 58 分", "各步骤耗时", "各步骤任务中断次数", "合并分支", "测试问题审核等待",
                 "人工确认等待", "合入并打标签", "口径与数据覆盖", "1 / 1 项"):
        assert text in body, text
    for gone in ("任务类型", "与软件无关", "人工验收等待", "SWDD 与单元验证"):
        assert gone not in body, gone
    empty = get(base + "/integrate/stats?end_status=cancelled")[1]
    assert "当前筛选范围内没有已结束的任务" in empty and "0 项" in empty
    one = get(base + f"/integrate/stats?tab=single&task={iid}")[1]
    for text in (f"{iid} in-stats", "查看任务详情", "提交 ·", "测试问题审核等待 10 分钟 · 人工确认等待 30 分钟", "40 分钟", "集成测试 · 集成测试未通过",
                 "审核决定", "需人工介入", "执行失败", "未执行"):
        assert text in one, text
    dev = get(base + "/stats")[1]
    assert "任务类型" in dev and "与软件无关" in dev and "人工验收等待" in dev and "合入并打标签" not in dev


def test_one_task_list_for_every_board(server):
    """User request 2026-12-19: the boards share one processing slot, so 任务列表 is one list in the side bar with
    development items and design tasks; /design (the old design list) leads there."""
    base, ids, _ = server
    dev = [i for i in ids if not i.startswith("DS-")]
    design = [i for i in ids if i.startswith("DS-")]
    body = get(base + "/")[1]
    for text in ("任务列表", "板块", dev[0], design[2]):                    # DS-003: a queued joint design
        assert text in body, text
    for gone in ("新建任务", "新建设计", "新建验证", "新建集成"):           # buttons removed (user request 2026-12-23)
        assert gone not in body, gone
    only = get(base + "/?board=design")[1]
    assert design[2] in only and not any(f'"{i}"' in only for i in dev)
    code, landed = get(base + "/design?kind=swdd")                       # followed to /?board=design&kind=swdd
    assert code == 200 and "任务列表" in landed and "swdd-gen_swdd" in landed and "joint-queued" not in landed
    code, landed = get(base + "/design/docs?doc=swdd")              # 设计文档 removed (2026-12-19): history tasks
    assert code == 200 and "swdd-done" in landed and "swdd-gen_swdd" not in landed
    assert "/design/docs" not in get(base + "/design/new")[1]           # no such tab on the design board any more


def test_the_submit_button_is_at_the_bottom_right(server):
    """User decisions 2026-12-19: each design page is submitted and queued in one step (no 检查输入缺口 → 确认并生成);
    while it cannot be used it says how many things are left. 2026-12-20: only at the bottom right, like the
    development pages, not in the sticky bar any more. A draft from before only leads back to its configuration."""
    base, ids, _ = server
    body = get(base + "/design/new/srs")[1]
    assert body.count("提交并入队") == 1 and "项待处理" in body                # once, at the bottom
    assert "检查输入缺口" not in body and "确认并生成" not in body
    draft = next(i for i in ids if i.startswith("DS-"))                    # the first design task: a draft, no inputs
    body = get(base + f"/design/{draft}")[1]
    assert "继续配置" in body and "确认并生成" not in body and "输入缺口确认" not in body
    assert "保存并入队" in get(base + f"/design/new/srs?from={draft}&edit=1")[1]
    for path in ("/design/new/swdd?from=DS-010&edit=1", "/verify/new/ut?from=UT-001&edit=1"):    # lesson 174
        body = get(base + path)[1]
        assert "搜索或选择模块" in body and "添加目录" in body and "清空" in body and "清除搜索文字" in body, path
    assert "选择详设" in body and "移除" in body                              # each row of the unit test page (lesson 175)


def test_new_task_pages_are_roomy_and_the_lists_stay_dense(server):
    """User decision 2026-12-29: numbered cards, long explanations behind ?, the submit button in a bar that stays in
    view; task details and 项目信息 with the same spacing; the task list and the statistics as dense as before."""
    base, ids, _ = server

    def look(body: str) -> str:
        """The page's own look, from its element (the names are in the stylesheet of every page too)."""
        cls = next(c for c in re.findall(r'"class":\[([^\]]*)\]', body) if '"wb-page"' in c)
        return "form" if '"wb-form"' in cls else "loose" if '"wb-loose"' in cls else ""
    for path, steps in (("/new", 4), ("/new?tab=batch", 3), ("/design/new/srs", 3), ("/design/new/swdd", 3),
                        ("/design/new/srs_trace", 3), ("/verify/new/ut", 5), ("/verify/new/it", 6)):
        body = get(base + path)[1]
        assert look(body) == "form" and body.count('"wb-step-no"') == steps, (path, body.count('"wb-step-no"'))
        assert body.count("wb-actionbar") >= 1, path
    assert look(get(base + "/integrate/new")[1]) == "form"           # its cards come after the branches are read
    for path in ("/project", "/req/REQ-003", *(f"/{b}/{next(i for i in ids if i.startswith(p))}" for b, p in (
            ("design", "DS-"), ("verify", "UT-"), ("integrate", "IN-")))):
        assert look(get(base + path)[1]) == "loose", path
    for path in ("/", "/stats"):
        assert look(get(base + path)[1]) == "", path


def test_several_versions_of_one_document_are_chosen_on_the_page(server):
    """User request 2026-12-29: copies count once, a review checklist is left out, versions of one document wait for a
    choice and the task cannot be submitted before."""
    base, ids, _ = server
    body = get(base + f"/design/new/srs?from={next(i for i in ids if i.startswith('DS-'))}&edit=1")[1]
    for text in ("同一份文档有两个版本，请选一份", "两份都用", "1 处待确认", "另有 1 份相同副本，已合并", "没有采用：HSI_评审检查单.xlsx",
                 "仍要采用", "必选资料", "可选资料", "项需要你处理"):
        assert text in body, text


def test_what_the_template_changed_and_the_structure_check_are_on_the_task_page(server):
    base, ids, _ = server
    body = get(base + "/design/DS-005")[1]                  # the finished SRS task of design_items
    for text in ("Word 按所选模板做了 1 处调整", "没有写入（含正文）", "SRS 结构（所选模板）", "未通过", "缺少模板章节「范围」",
                 "还有 1 处问题", "接口「供电电压」只在一侧", "自动核对时改了 1 处", "图没有图源"):              # shown though that check passed
        assert text in body, text


def test_the_task_page_is_in_parts_and_what_is_settled_is_folded(server):
    """User request 2026-12-30 (整洁一点): files, checks and remarks each in one list; what a round of changes did stands
    in place of the first summary; points that are confirmed, or cannot be confirmed now, are one line."""
    base, ids, _ = server
    pages = [get(f"{base}/design/{i}")[1] for i in ids if i.startswith("DS-")]
    body = next(b for b in pages if "srs-review" in b)
    for text in ("文件", "Markdown 源文件", "第 1 轮修改：改了 3.2 节", "需要确认的冲突（1 处）"):
        assert text in body, text
    assert "待确认的事项" not in body and "见上方" not in "".join(pages) and "双向追溯完整" not in "".join(pages)
    sent = next(b for b in pages if "sad-sent-back" in b)
    assert "待确认的事项：1 处冲突" in sent and "wb-fold" in sent
    assert any("追溯覆盖" in b and "未追溯 1 项" in b and "检查结果" in b and "核对与说明" in b for b in pages)


def test_every_task_page_shows_its_input_files_and_what_came_in_later(server):
    """User request 2027-01-01: the task page listed what it wrote, not what it was given."""
    base, ids, _ = server
    pages = {i: get(f"{base}/{'design' if i.startswith('DS-') else 'verify' if i[:3] in ('UT-', 'IT-') else 'integrate'}/{i}")[1]
             for i in ids if i[:3] in ("DS-", "UT-", "IT-", "IN-")}
    review = next(b for b in pages.values() if "srs-review" in b)
    for text in ("输入文件（1 项，中途补充 1 项）", "中途补充", "意见的附件 · 第 1 轮修改 12-25 10:00", "截图.png", "没有提供：", "通信矩阵"):
        assert text in review, text
    changed = next(b for b in pages.values() if "sad-sent-back" in b)
    for text in ("中途补充 1 项", "修改配置时加入 12-30 09:00", "now_SRS.md", "修改配置时去掉：旧矩阵.xlsx（通信矩阵）"):
        assert text in changed, text
    swdd = next(b for b in pages.values() if "swdd-done" in b)
    assert "输入文件（3 项）" in swdd and "ModB" in swdd
    ut, it = (next(b for i, b in pages.items() if i.startswith(p) and f"{k}-done" in b) for p, k in (("UT-", "ut"), ("IT-", "it")))
    assert "ModA 的软件详细设计" in ut and "ModA 的源码" in ut and "中途补充" not in ut
    assert "组件 MODA 的源码" in it and "SWE.5 模板目录" in it and "没有提供：目标机 map 文件" in it
    assert any("交付文件模板目录" in b for i, b in pages.items() if i.startswith("IN-"))


def test_a_task_paused_at_the_limit_says_when_it_goes_on(server):
    """User request 2026-12-30: when the limit is over, from where the task goes on, and 修改配置 keeps the choices -- with
    the files of the project folder, not the copies in the task's worktree."""
    base, ids, _ = server
    pages = {i: get(f"{base}/design/{i}")[1] for i in ids if i.startswith("DS-")}
    rid = next(i for i, b in pages.items() if "srs-paused" in b)
    for text in ("任务已暂停：Claude Code 的用量用完了", "恢复", "停下的地方接着做", "也不会跳到下一个阶段", "现在继续", "修改配置"):
        assert text in pages[rid], text
    for prefix, board in (("UT-", "verify"), ("REQ-", "req")):
        bodies = [get(f"{base}/{board}/{i}")[1] for i in ids if i.startswith(prefix)]
        assert sum("任务已暂停：Claude Code 的用量用完了" in b and "现在继续" in b for b in bodies) == 1, prefix
    edit = get(f"{base}/design/new/srs?from={rid}&edit=1")[1]
    assert "x_SRS.md" in edit and "srs-paused" in edit and "DS-paused" not in edit


def test_where_the_swdd_template_differs_is_on_the_task_page(server):
    """What the template asks for and the SWDD does not have is named."""
    base, ids, _ = server
    pages = [get(f"{base}/design/{i}")[1] for i in ids if i.startswith("DS-")]
    body = next(b for b in pages if "模板的章节「配置说明」SWDD 里没有" in b)
    assert "Word 按所选模板排版，有 1 处和模板对不上，请核对" in body and "Word 按所选模板做了" not in body


def test_only_the_trace_matrix_can_be_made_for_an_srs(server):
    """User request 2026-12-24: 软件需求设计 can make only the 追溯矩阵 of an SRS that exists; a running design step says
    how long it has taken and whether its agent is there."""
    base, ids, _ = server
    body = get(base + "/design/new/srs")[1]
    assert "生成内容" in body and "只勾追溯矩阵时" in body and "至少选一项" in body
    # both ticked (user request 2026-12-25): the document and then its matrix, the template row shown
    assert "软件需求追溯矩阵模板" not in body and "软件需求追溯矩阵模板" in get(base + "/design/new/srs?trace=1")[1]
    body = get(base + "/design/new/srs_trace")[1]
    for text in ("系统需求", "系统架构", "软件需求规范 SRS", "软件需求追溯矩阵模板", "追溯矩阵（.xlsx）", "不推断"):
        assert text in body, text
    assert "Word（.docx）" not in body and "范围决定" not in body
    trace = [i for i in ids if i.startswith("DS-")][-5:-3]        # the last three are about the acceptance
    body = get(base + f"/design/{trace[0]}")[1]
    assert "整理追溯关系" in body and "已用" in body and "agent 未在运行" in body
    body = get(base + f"/design/{trace[1]}")[1]
    for text in ("软件需求追溯矩阵", "追溯整理", "trace_source.md", "找不到原文", "/srs-generator（追溯整理）"):
        assert text in body, text


def test_a_project_with_functional_safety_gives_its_safety_design_requirements(server):
    """User request 2026-12-25: 软件需求 tasks take an optional 功能安全设计要求, and HARA / ASIL is decided in its row
    (标 TBD / 本期不涉及 without a file), no longer a second time under 范围决定; the architecture too (2026-12-29)."""
    base, ids, _ = server
    body = get(base + "/design/new/srs")[1]
    assert "功能安全设计要求" in body and "本期不涉及即 ASIL 填 NA" in body and "功能安全 HARA / ASIL" not in body
    body = get(base + "/design/new/sad")[1]
    assert "功能安全设计要求" in body and "功能安全 HARA / ASIL" not in body
    assert "芯片规格说明书" in get(base + "/design/new/srs")[1] and "芯片规格说明书" in body      # the architecture too, 2026-12-29


def test_a_design_task_waits_for_acceptance_and_takes_feedback(server):
    """User request 2026-12-25: every design task is accepted by a person, or gets feedback with files."""
    base, ids, _ = server
    did = next(i for i in ids if i.startswith("DS-") and "srs-review" in get(base + f"/design/{i}")[1])
    body = get(base + f"/design/{did}")[1]
    for text in ("待验收", "验收通过", "继续修改", "填写修改建议", "提交修改建议", "收起", "粘贴截图", "人工验收",
                 "验收记录（1 轮意见）", "3.2 节超时改为 500 ms", "截图.png", "SWR-012：超时 500 ms",
                 "没有照做：4.1 节的 CAN 表", "没有提交", "取消任务",
                 # 需要确认的冲突 (2026-12-25): each one kept or changed before acceptance
                 "需要确认的冲突（1 处）", "SWR-003 重试次数", "系统架构 SA-2 写 5 次", "确认（保持现在的写法）", "提交确认",
                 "需要确认的设计建议（2 条）", "按键去抖时间", "持续 40 ms 有效", "采用", "保留待定：等架构组"):
        assert text in body, text
    listing = get(base + "/?board=design")[1]
    assert "待验收" in listing and "已修改 1 轮" in listing


def test_missing_files_are_decided_on_the_tab_and_the_design_is_not_asked_about(server):
    """User decisions 2026-12-19 and 2026-12-29: a missing optional file is handled per row of the input table (TBD or
    本期不涉及); 范围决定 is gone, 补充说明 takes what a person wants in particular."""
    base, _, _ = server
    for kind in ("srs", "sad"):
        body = get(base + f"/design/new/{kind}")[1]
        assert "范围决定" not in body and "架构平台（是否采用 AUTOSAR）" not in body and "补充说明（可选）" in body
        assert "未找到 · 标 TBD（相关内容待补充）" in body and "未找到 · 本期不涉及" in body
    for kind in ("swdd", "srs_trace", "sad_trace"):
        body = get(base + f"/design/new/{kind}")[1]
        assert "范围决定" not in body and "补充说明（可选）" not in body


def test_new_design_offers_three_kinds(server):
    """User decision 2026-12-19: 需求与架构联合设计 is gone from the new design pages; an old joint task can
    still be edited. 设计 opens on 软件需求设计."""
    base, ids, _ = server
    body = get(base + "/design/new")[1]
    assert "软件需求设计" in body and "软件架构设计" in body and "软件详细设计" in body
    assert "系统需求" in body                                              # the 软件需求设计 tab's inputs
    assert "需求与架构联合设计" not in body
    assert "最近使用的资料" not in body          # it only repeated 任务详情 → 重新生成 (user decision 2026-12-19)
    joint = next(i for i in ids if i.startswith("DS-") and "joint-failed" in get(base + f"/design/{i}")[1])
    assert "需求与架构联合设计" in get(base + f"/design/new/joint?from={joint}&edit=1")[1]


def test_the_verification_board_has_three_tabs_and_submits_in_one_step(server):
    """User request 2026-12-19: 验证 opens like 设计 — 软件单元测试 / 软件集成测试 / 软件合格性测试, each queued with one 提交并入队 (at the bottom right, 2026-12-20); 合格性测试 is a placeholder."""
    base, ids, _ = server
    body = get(base + "/")[1]
    assert "/verify/new" in body                                          # the side bar block is a link now
    body = get(base + "/verify/new")[1]                                    # followed to /verify/new/ut
    for text in ("软件单元测试", "软件集成测试", "软件合格性测试", "模块与详细设计", "提交并入队", "项待处理"):
        assert text in body, text
    assert body.count("提交并入队") == 1                                  # at the bottom right only (2026-12-20)
    body = get(base + "/verify/new/it")[1]
    for text in ("软件架构设计 SAD", "SWE.5 模板目录", "目标机 map", "组件与源码目录", "回归测试", "被测软件版本"):
        assert text in body, text
    # in parts, the explanations under the boxes (user 2026-12-23, as on 新建集成)
    for text in ("wb-section", "任务", "输入", "测试模式", "文档信息", "输出", "策略、指南的页眉和修订记录"):
        assert text in body, text
    assert "文档版本（" not in body and "项目根目录（" not in body
    ut = get(base + "/verify/new/ut")[1]
    for text in ("覆盖目标", "策略与交付物", "决定是否做 MC/DC", "Excel 交付物"):
        assert text in ut, text
    for url, parts in (("/design/new/srs", ("输入文档", "用作文档标题和文件名", "写进 Word 的页眉和修订记录")),
                       ("/design/new/swdd", ("模块与资料", "文档前缀", "前缀_模块_Software_Detailed_Design_Document_EN.md"))):
        page = get(base + url)[1]
        for text in ("wb-section", "任务", "输出", "文档以 Word 交付", *parts):
            assert text in page, (url, text)
        assert "交付格式" not in page, url               # Word + Markdown always (user rule 2026-12-25)
        assert "项目根目录（" not in page and "文档版本（" not in page, url
    body = get(base + "/verify/new/qt")[1]
    assert "功能建设中" in body and "SWIT-00017" in body                  # the cases moved to SWE.6 by IT-003
    edit = get(base + "/verify/new/it?from=IT-001&edit=1")[1]
    assert "保存并入队" in edit and "COM" in edit and "未匹配" in edit and "不在本次范围" in edit
    assert "测试报告模板" in edit and "2 份，请选择" in edit and "多份测试报告模板" in edit


def test_verification_task_pages_show_the_verdict_and_the_results(server):
    base, ids, _ = server
    ut = [i for i in ids if i.startswith("UT-")]
    it = [i for i in ids if i.startswith("IT-")]
    passed, failed = get(base + f"/verify/{ut[2]}")[1], get(base + f"/verify/{ut[3]}")[1]
    assert "测试通过" in passed and "单元验证报告" in passed and "覆盖缺口说明" in passed
    assert "测试未通过" in failed and "SUT-00003" in failed and "1 个测试失败" in failed and "src/x.c" in failed
    report = get(base + f"/verify/{it[2]}")[1]
    for text in ("SWIT-00008", "NA（转 SWE.6）", "跨组件调用覆盖率", "发起回归测试", "测试记录", "ROM 44 / 64 KB"):
        assert text in report, text
    assert "继续配置" in get(base + f"/verify/{ut[0]}")[1] and "重试" in get(base + f"/verify/{it[4]}")[1]
    rows = get(base + "/?board=verify")[1]
    assert ut[1] in rows and f'"{ids[0]}"' not in rows                     # only the verification board (a cell)


def test_the_id_rule_is_set_on_the_project_page_and_asked_for_by_new_tasks(server):
    """User decision 2026-12-20 (configuration management guide): new documents and test cases are numbered
    <产品英文名缩写>-<过程域>-<平台/客户+项目名称>-<需求名>-00001; the two project parts are set on 项目信息 and a
    design / verification task cannot be submitted before they are (the demo project has none)."""
    base, _, _ = server
    for url in ("/design/new/srs", "/design/new/swdd", "/verify/new/ut", "/verify/new/it"):
        body = get(base + url)[1]
        assert "所属工程还没有设置 ID 规则" in body, url
    for url in ("/design/new/srs", "/design/new/swdd", "/verify/new/it"):     # typed with the task (2026-12-20)
        assert "文档版本" in get(base + url)[1], url


def test_the_integration_board(server):
    """User request 2026-12-21: 集成 opens 新建集成; IN-xxx tasks are in the shared list; the one human step is 确认合入
    (or 退回修改); a blocked task says why and offers 处理后继续; a failed push offers 重新推送."""
    base, ids, _ = server
    body = get(base + "/")[1]
    assert "建设中，后续版本提供" not in body and "/integrate/new" in body     # the side bar block
    ins = [i for i in ids if i.startswith("IN-")]
    pages = {i: get(base + f"/integrate/{i}")[1] for i in ins}
    confirm = next(b for b in pages.values() if "等待确认" in b)
    for text in ("确认合入", "退回修改", "fw.hex", "DEADBEEF", "修正 LED 切换", "第 2 轮", "两边都保留", "button"):
        assert text in confirm, text
    blocked = next(b for b in pages.values() if "需要人工介入" in b)
    assert "处理后继续" in blocked and "SAD 与代码不一致" in blocked
    # an integration test that does not pass waits for the person's strategy per problem (2026-12-22)
    review = next(b for b in pages.values() if "集成测试没有通过，等待审核" in b)
    for text in ("P1 代码缺 SAD 的节拍接口", "建议：改代码", "建议：补充输入后重测", "未执行 HAL-4 节拍接口", "提交处理决定",
                 "补充输入（map / 组件对应）"):
        assert text in review, text
    assert "待审核测试问题" in get(base + "/?board=integrate")[1]
    rid = next(i for i, b in pages.items() if "集成测试没有通过，等待审核" in b)
    assert "保存输入，回到审核" in get(base + f"/integrate/new?from={rid}&edit=1")[1]   # 补充输入: map / components only
    for text in ("目标机用例缺输入（map 文件）", "未执行（已忽略） HAL-4", "节拍接口下个版本补", "→ 忽略（写进遗留问题）"):
        assert text in confirm, text
    assert any("重新推送" in b for b in pages.values())
    # swit's delivery mode (2026-12-22): the kind, what each document is based on, what is carried / skipped
    for text in ("交付文件（大版本）", "沿用上个版本、请确认", "软件烧录的IC位号＝U9", "未处理：P-软件合格性测试报告.xlsx",
                 "J-Flash 读取的 CRC of data"):
        assert text in confirm, text
    draft = ins[0]                                                         # created first, in draft
    new = get(base + f"/integrate/new?from={draft}&edit=1")[1]
    for text in ("版本类型", "大版本", "上个版本的交付文件目录", "将整理", "软件移交单 — 底稿 P_V1_软件移交通知单.docx",
                 "不处理", "P-软件合格性测试报告.xlsx", "APP 内部版本", "F195=0207", "如 DID，每行一个"):
        assert text in new, text
    # the page in parts, the explanations under the boxes (user request 2026-12-23: it read crowded)
    for text in ("本次版本", "上个版本", "要合并的分支", "合入后打成标签", "写进页眉和修订记录", "变更范围、回归测试和交付文件都从这里算起",
                 "输入资料", "文档信息", "交付文件", "版本信息", "发布文件", "wb-section", "添加分支…"):
        assert text in new, text
    assert "目标分支 *（" not in new and "本次版本号 *（" not in new          # no explanation in brackets in the labels
    assert "跳过集成测试" in new                                              # user request 2026-12-23
    dev = get(base + "/new")[1]                                              # the skip boxes: no notes in brackets
    for text in ("跳过 SWE.1 软件需求", "跳过 SWE.2 软件架构", "跳过 SWE.3 详细设计", "跳过 SWE.4 单元测试"):
        assert text in dev, text
    assert "软件需求（SRS）" not in dev and "SWE.4 单元验证" not in dev
    empty = get(base + "/integrate/new")[1]
    assert "还没有选择分支" in empty and "wb-empty" in empty
    lst = get(base + "/?board=integrate")[1]
    assert "软件集成" in lst or "in-draft" in lst


def test_project_documents_are_named_plainly_and_the_boards_read_them_from_project_info(server):
    """User request 2026-12-23: 项目文档 without the SRS / SAD / SWDD / SWUV prefixes, 软件集成测试 added; the boards
    show 项目信息's documents and folders read-only, and every new task has a 所属工程."""
    base, _, _ = server
    from orchestrator import projects          # the 项目信息 page draws its cards after loading: the names it uses
    assert [projects.DOC_KINDS[k]["label"] for k in ("srs", "sad")] == ["软件需求规范", "软件架构设计"]
    assert [label for label, _ in projects.output_dirs({})] == ["软件详细设计", "软件单元测试", "软件集成测试"]
    sad = get(base + "/design/new/sad")[1]
    # the demo project is written in projects.yaml: committed, not registered by itself
    for text in ("所属工程", "项目信息里没有登记", "去项目信息登记", "生成后不自动登记", "验收通过后提交到开发分支"):
        assert text in sad, text
    swdd = get(base + "/design/new/swdd")[1]
    assert "项目信息的软件详细设计目录" in swdd and "选择目录" not in swdd.split("项目根目录")[1].split("任务名称")[0]
    it = get(base + "/verify/new/it")[1]
    for text in ("所属工程", "项目信息里没有登记", "项目信息的软件集成测试目录", "路径要改请到「项目信息」"):
        assert text in it, text
    assert "项目信息的软件单元测试目录" in get(base + "/verify/new/ut")[1]
    integ = get(base + "/integrate/new")[1]
    assert "所属工程" in integ and "工程仓库" in integ and "去项目信息登记" in integ
    assert "所属工程" in get(base + "/new")[1]


def test_architecture_and_detailed_design_can_make_only_their_trace_matrix(server):
    """User request 2026-12-25: 软件架构设计 / 软件详细设计 can make only their 追溯矩阵 too; the greyed Markdown box says
    why it cannot be unticked (lesson 120); the places where the code and the other documents differ are listed."""
    base, ids, _ = server
    for doc in ("sad", "swdd"):
        body = get(base + f"/design/new/{doc}")[1]
        assert "生成内容" in body and "只勾追溯矩阵时" in body and "同时生成 Markdown 源文件" in body
        assert body.count("追溯矩阵（.xlsx）") == 1 and "交付格式" not in body       # only in 生成内容
    body = get(base + "/design/new/sad_trace")[1]
    for text in ("软件需求规范 SRS", "软件架构设计 SAD", "软件架构追溯矩阵模板", "追溯矩阵（.xlsx）", "SRS 和 SAD"):
        assert text in body, text
    assert "Word（.docx）" not in body and "范围决定" not in body and "用于核对设计偏差" not in body
    body = get(base + "/design/new/swdd_trace")[1]
    for text in ("软件详细设计 SWDD", "软件详细设计追溯矩阵模板", "文档前缀", "所属组件"):
        assert text in body, text
    assert "模块（源码目录）" not in body
    sw = next(i for i in ids if i.startswith("DS-") and "swdd_trace-done" in get(base + f"/design/{i}")[1])
    body = get(base + f"/design/{sw}")[1]
    for text in ("软件详细设计追溯矩阵", "ModA_Software_Detailed_Design_trace.md", "/swdd-generator（追溯整理）"):
        assert text in body, text
    srs = next(i for i in ids if i.startswith("DS-") and "srs-done" in get(base + f"/design/{i}")[1])
    body = get(base + f"/design/{srs}")[1]
    assert re.search(r"data-keep\W{1,8}conflicts", body)                        # a long list scrolls in its own box (2026-12-30)
    assert "需要确认的冲突（1 处）" in body and "app.c:Timeout() 用 500 ms" not in body and "1 处待确认" in body
    assert "已有源码目录" in get(base + "/design/new/srs")[1]


def test_a_newer_srs_is_said_on_the_page_of_the_architecture_task(server):
    base, ids, _ = server
    body = next(b for i in ids if i.startswith("DS-") and "sad-newer-srs" in (b := get(base + f"/design/{i}")[1]))
    for text in ("软件需求已有新版本", "V0.3 → V0.4：修改 1 条需求，另有 1 个章节有变化", "按新版更新"):
        assert text in body, text


def test_a_document_sent_back_is_at_its_generation_stage_again(server):
    """User request 2026-12-30: 继续修改 / 按新版更新 stayed at 人工验收, and the old lists looked current."""
    base, ids, _ = server
    body = next(b for i in ids if i.startswith("DS-") and "sad-sent-back" in (b := get(base + f"/design/{i}")[1]))
    at = {n: body.index(n) for n in ("输入检查", "生成架构（第 1 轮修改）", "校验与输出", "人工验收")}
    assert "current" in body[at["输入检查"]:at["生成架构（第 1 轮修改）"]] and "current" not in body[at["生成架构（第 1 轮修改）"]:at["人工验收"]]
    assert "这一轮修改之前的清单" in body


def test_model_settings_page(server):
    """User request 2026-12-27: 模型设置 under 项目信息 lists what the CLIs offer, per stage of every kind of task."""
    base, ids, log = server
    code, body = get(base + "/models")
    assert code == 200
    for text in ("模型设置", "检测新版本", "执行 agent", "设计方案 A", "方案评审 2", "生成架构（SAD）", "软件单元测试", "整理交付文件", "agent1 · Claude Code",
                 "agent2 · Codex", "当前版本 2.1.358", "Sonnet 5.5", "GPT-6.2 Sol", "默认：中 medium",
                 "Opus 5.5 有新版本：Opus 5.6", "agent1 的默认设置", "保存设置", "始终选择最新"):
        assert text in body, text
    for text in ("代码评审", "不评审", "强度默认：中 medium", "强度：最高 max"):    # who reviews and how deep (2026-12-31)
        assert text in body, text
    assert "强度：ultra" not in body and "强度：persistent" not in body
    assert "最新 Opus" not in body         # the aliases repeat the models below them (user, 2026-12-27) ...
    assert "未设置：" not in body           # an agent's default never chosen shows the value in use, not an option of its own
    assert "/models" in get(base + "/project")[1]                              # reached from the side bar of every page
    home = log.parent
    (home / "models.yaml").write_text(yaml.safe_dump({"agents": {"agent1": {"cli": "claude", "model": "opus"}},
        "stages": {"dev.develop": {"cli": "claude", "model": "claude-opus-9-9", "effort": "max"}}}), encoding="utf-8")
    try:
        body = get(base + "/models")[1]
        assert "Opus 9.9（当前 CLI 未列出）" in body and "有新版本" not in body            # an alias follows by itself
        assert "默认：最新 Opus（现在 5.6）" in body and "最新 Sonnet" not in body         # ... one already set still shows
        (home / "models.yaml").write_text(yaml.safe_dump({"latest": True, "agents": {}, "stages": {}}), encoding="utf-8")
        body = get(base + "/models")[1]
        assert "默认：Opus 5.6" in body and "默认：Opus 5.5" not in body and "有新版本：" not in body
        assert "必须由不同的 agent 执行" not in body
        (home / "models.yaml").write_text(yaml.safe_dump({"stages": {"dev.design_b": {"agent": "agent1"}, "dev.design_a": {"agent": "agent2"},
            "dev.develop": {"agent": "agent2", "cli": "codex", "model": "gpt-6.2-sol"}}}), encoding="utf-8")
        assert "GPT-6.2 Sol" in (body := get(base + "/models")[1]) and "必须由不同的 agent 执行" not in body      # swapped: fine
    finally:
        (home / "models.yaml").unlink()
