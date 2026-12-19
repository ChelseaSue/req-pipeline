"""Every workbench page builds without an error, for items in every state (lesson 46).

Twice a page broke only when it was opened: a function the page used was defined after the code that first drew it
(the list page's filter, then the 忽略 button of the reminder banner). Backend tests cannot see that, so this test
starts a real server with items in all states and opens every page; NiceGUI builds a page while answering the request,
so an error shows up as a non-200 answer or a traceback in the server log."""
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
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
    return ids


def design_items(h: Home, repo: Path) -> list[str]:
    """Design tasks (设计板块) in every state."""
    from orchestrator.design import DesignStore
    s = DesignStore(h)
    md = repo / "design" / "x_SRS.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("# SRS\n【TBD-待补充：NVM】\n", encoding="utf-8")
    ids = []
    for kind, status, extra in (
            ("srs", "draft", {}), ("sad", "draft", {}), ("joint", "queued", {}), ("joint", "gen_sad", {}),
            ("srs", "done", {"trace": True, "results": {"srs": {
                "trace": {"xlsx": md.with_suffix(".xlsx").as_posix(), "lines": ["系统需求 3 条，已追溯 2，覆盖率 66.7%"],
                          "gaps": ["系统需求 SR-01-003 未追溯到软件需求"], "gap_count": 1, "warnings": ["引用了清单里没有的 SR-9"]},
                "md": md.as_posix(), "docx": "", "tbd": 1, "summary": "生成了",
                                                 "new_gaps": [{"item": "通信矩阵", "impact": "3.5"}]}}}),
            ("sad", "done", {"results": {"sad": {"md": md.as_posix(), "tbd": 0, "gates": [
                {"name": "双向追溯", "ok": False, "output": "未覆盖 2 条"}, {"name": "分层自洽", "ok": True, "output": ""}]}}}),
            ("joint", "failed", {"failed_step": "export", "fail_reason": "模板转换失败"}), ("srs", "cancelled", {})):
        t = s.create(kind=kind, title=f"{kind}-{status}", project="demo", root=str(repo),
                     output_dir=(repo / "design").as_posix(), word=False, inputs={})
        t.update(extra)
        if status != "draft":
            s.transition(t, status, "orchestrator", f"to {status}")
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
    return ids


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("pages") / "home"
    h = Home(home)
    h.root.mkdir(parents=True)
    repo = tmp_path_factory.mktemp("repo")
    h.config.write_text(yaml.safe_dump({"projects": {"demo": {"repo": str(repo), "target_branch": "main"}},
                                        "agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}}),
                        encoding="utf-8")
    ids = items(h) + design_items(h, repo)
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
         "/design/new/swdd", "/design/new/swdd?from=DS-010&edit=1", "/design?kind=swdd"]


def test_every_page_builds(server):
    base, ids, log = server
    urls = PAGES + [f"/design/{rid}" if rid.startswith("DS-") else f"/req/{rid}" for rid in ids]
    bad = []
    for u in urls:
        code, body = get(base + u)
        if code != 200:
            bad.append(f"{u}: HTTP {code}")
    text = log.read_text(encoding="utf-8", errors="replace")
    assert not bad, "\n".join(bad) + "\n" + text[-4000:]
    assert "Traceback" not in text, text[-4000:]


def test_every_page_has_the_four_blocks_and_the_current_project(server):
    """UI v5 frame (2026-12-18): side bar 开发 / 设计 / 验证 / 集成 + 项目信息; 当前工程 in the top bar replaces
    「录入使用的工程」 on the 项目信息 page; the blocks not built yet are greyed out, not links."""
    base, ids, _ = server
    for u in ("/", "/new", "/project", "/stats", f"/req/{ids[0]}"):
        code, body = get(base + u)
        assert code == 200, u
        for text in ("任务列表", "开发", "设计", "验证", "集成", "项目信息", "当前工程", "建设中，后续版本提供"):
            assert text in body, (u, text)
    assert "录入使用的工程" not in get(base + "/project")[1]


def test_one_task_list_for_every_board(server):
    """User request 2026-12-19: the boards share one processing slot, so 任务列表 is one list in the side bar with
    development items and design tasks; /design (the old design list) leads there."""
    base, ids, _ = server
    dev = [i for i in ids if not i.startswith("DS-")]
    design = [i for i in ids if i.startswith("DS-")]
    body = get(base + "/")[1]
    for text in ("任务列表", "板块", "新建设计", dev[0], design[2]):         # DS-003: a queued joint design
        assert text in body, text
    only = get(base + "/?board=design")[1]
    assert design[2] in only and not any(f'"{i}"' in only for i in dev)
    code, landed = get(base + "/design?kind=swdd")                       # followed to /?board=design&kind=swdd
    assert code == 200 and "任务列表" in landed and "swdd-gen_swdd" in landed and "joint-queued" not in landed
    code, landed = get(base + "/design/docs?doc=swdd")              # 设计文档 removed (2026-12-19): history tasks
    assert code == 200 and "swdd-done" in landed and "swdd-gen_swdd" not in landed
    assert "/design/docs" not in get(base + "/design/new")[1]           # no such tab on the design board any more


def test_the_submit_button_is_in_the_bar_that_stays_on_screen(server):
    """User decisions 2026-12-19: each 新建设计 tab is submitted and queued in one step (no 检查输入缺口 → 确认并生成);
    提交并入队 is in the sticky bar and at the bottom and, while it cannot be used, says how many things are left. A
    draft from before only leads back to its configuration."""
    base, ids, _ = server
    body = get(base + "/design/new/srs")[1]
    assert body.count("提交并入队") >= 2 and "项待处理" in body                # the bar and the bottom
    assert "检查输入缺口" not in body and "确认并生成" not in body
    draft = next(i for i in ids if i.startswith("DS-"))                    # the first design task: a draft, no inputs
    body = get(base + f"/design/{draft}")[1]
    assert "继续配置" in body and "确认并生成" not in body and "输入缺口确认" not in body
    assert "保存并入队" in get(base + f"/design/new/srs?from={draft}&edit=1")[1]


def test_scope_decisions_and_missing_files_are_decided_on_the_tab(server):
    """User decisions 2026-12-19: the scope decisions are on the same page, folded, the title saying how many are still
    open; a missing optional file is handled per row of the input table (TBD or 本期不涉及)."""
    base, _, _ = server
    body = get(base + "/design/new/sad")[1]
    assert "范围决定（" in body and "项待确认" in body                     # AUTOSAR has no default
    assert "架构平台（是否采用 AUTOSAR）" in body
    assert "未找到 · 标 TBD（相关内容待补充）" in body and "未找到 · 本期不涉及" in body
    body = get(base + "/design/new/swdd")[1]
    assert "范围决定" not in body                                          # SWDD has no scope decisions


def test_new_design_offers_three_kinds(server):
    """User decision 2026-12-19: 需求与架构联合设计 is gone from 新建设计; an old joint task can still be edited.
    新建设计 is three tabs, opening on 软件需求设计."""
    base, ids, _ = server
    body = get(base + "/design/new")[1]
    assert "软件需求设计" in body and "软件架构设计" in body and "软件详细设计" in body
    assert "系统需求" in body                                              # the 软件需求设计 tab's inputs
    assert "需求与架构联合设计" not in body
    assert "最近使用的资料" not in body          # it only repeated 任务详情 → 重新生成 (user decision 2026-12-19)
    joint = next(i for i in ids if i.startswith("DS-") and "joint-failed" in get(base + f"/design/{i}")[1])
    assert "需求与架构联合设计" in get(base + f"/design/new/joint?from={joint}&edit=1")[1]
