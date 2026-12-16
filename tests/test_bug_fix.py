"""Bug fixes (问题修复): BUG-xxx work items through the same 1.0 flow, document update only when the approved analysis
says the fix changes requirements / architecture, attachments handed to the agents through the workspace."""
import re
from pathlib import Path

import pytest

from orchestrator import reqsheet
from orchestrator.report import review_lines
from orchestrator.store import MAX_ATTACHMENTS, Store
from orchestrator.web import Backend
from tests.test_gitops import TARGET, repo, sh  # noqa: F401  (fixture reuse)
from tests.test_steps import DOC_RESULT, code_edit, design_result, env, to_approval, uv_edit  # noqa: F401
from tests.test_web_backend import detected, home  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def bug_values(**over):
    v = {"severity": "严重 Critical", "description": "长按 3 秒后 LED 不熄灭", "steps": "1. 上电\n2. 长按按键 3 秒",
         "expected": "LED 熄灭", "reproducibility": "必现"}
    v.update(over)
    return v


# ------------------------------------------------------------------ store
def test_bug_ids_attachments_and_queue_order(tmp_path):
    s = Store(tmp_path / "requirements", tmp_path / "e.jsonl")
    r1 = s.create(title="需求", description="", acceptance_criteria=[], project="p")
    b1 = s.create(title="问题", description="", acceptance_criteria=[], project="p", kind="bug",
                  attachments=[("image.png", PNG), ("image.png", PNG), ("../lo,g.txt", b"log")])
    r2 = s.create(title="需求2", description="", acceptance_criteria=[], project="p")
    assert (r1["id"], b1["id"], r2["id"]) == ("REQ-001", "BUG-001", "REQ-002")
    assert b1["kind"] == "bug" and b1["history"][0]["note"].startswith("问题录入；")
    assert [a["name"] for a in b1["attachments"]] == ["image.png", "image-2.png", "lo_g.txt"]
    assert (tmp_path / "attachments" / "BUG-001" / "image-2.png").read_bytes() == PNG
    assert [r["id"] for r in s.all()] == ["REQ-001", "BUG-001", "REQ-002"]      # submission order, both kinds
    assert s.attachment_path("BUG-001/lo_g.txt") and s.attachment_path("../requirements/REQ-001.json") is None
    with pytest.raises(ValueError, match="附件最多"):
        s.create(title="x", description="", acceptance_criteria=[], project="p", kind="bug",
                 attachments=[(f"{i}.txt", b"x") for i in range(MAX_ATTACHMENTS + 1)])


def test_bug_fields_and_derived_criteria(tmp_path):
    fields = reqsheet.load_fields(None, "bug")
    keys = [f["key"] for f in fields]
    assert {"severity", "steps", "expected", "attachments"} <= set(keys)
    kw = reqsheet.to_requirement(bug_values(), fields, kind="bug")
    assert kw["kind"] == "bug" and kw["acceptance_criteria"] == ["按复现步骤操作，问题不再出现", "结果符合期望：LED 熄灭"]
    assert kw["attributes"]["steps"].startswith("1. 上电") and "attachments" not in kw["attributes"]
    assert reqsheet.validate(bug_values(expected=""), fields, kind="bug").errors == ["期望结果必填"]
    assert reqsheet.validate(bug_values(source_req_id="JIRA-7"), fields, {"JIRA-7"}, "bug").errors == \
        ["问题ID JIRA-7 已经录入过"]


# ------------------------------------------------------------------ flow
def only_bug(store, rid):
    """The env fixture queues REQ-001; take it out of the way and queue a bug instead."""
    req = store.load(rid)
    store.transition(req, "rejected", "test", "not part of this test")
    return store.create(title="长按 3 秒不熄灭", project="demo", merge=True, kind="bug", attachments=[("波形.png", PNG), ("log.txt", b"E 42")],
                        **{k: v for k, v in reqsheet.to_requirement(bug_values(), reqsheet.load_fields(None, "bug"),
                                                                     kind="bug").items() if k not in ("title", "kind")})["id"]


def analysis(srs=False, sad=False):
    def run(wd):
        assert (wd / ".req-attachments" / "波形.png").read_bytes() == PNG          # attachments are in the workspace
        return {**design_result("A"), "doc_impact": {"srs": srs, "sad": sad, "reason": "实现与 SAD 不符，SAD 本身正确"}}
    return run


def test_bug_without_document_impact_skips_doc_update_and_reaches_done(env, repo):
    h, cfg, store, wf, runner, rid = env
    bid = only_bug(store, rid)
    runner.results.update({"design_a": analysis(), "design_b": analysis(), "develop": lambda wd: code_edit(wd),
                           "unit_verify": lambda wd: uv_edit(wd)})
    to_approval(wf)
    req = store.load(bid)
    assert req["status"] == "pending_approval", req["block_reason"]
    summary = "\n".join(review_lines(req))
    assert "问题：长按 3 秒不熄灭" in summary and "文档影响：不需要更新 SRS / SAD（实现与 SAD 不符" in summary
    assert "> 文档影响：不需要更新 SRS / SAD" in Path(req["design"]["A"]["file"]).read_text(encoding="utf-8")
    wf.approve(bid, "A", "同意")
    to_approval(wf)
    req = store.load(bid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    assert re.fullmatch(r"develop/bugfix-\d{8}-long-press-a", req["feature_branch"])     # lesson 38: bugfix-<date>-<slug>
    steps = [c["step"] for c in runner.calls]
    assert "doc_update" not in steps and "跳过文档更新" in req["outputs"]["doc_update"]["summary"]
    design = runner.calls[0]
    assert "根因分析" in design["prompt"] and "## 问题 BUG-001：长按 3 秒不熄灭" in design["prompt"]
    assert "### 复现步骤" in design["prompt"] and "`.req-attachments/波形.png`（图片" in design["prompt"]
    assert "严重程度：严重 Critical" in design["prompt"] and "软件问题分析工程师" in design["rules"]
    review = next(c for c in runner.calls if c["step"] == "review_a")
    assert "这是问题修复" in review["prompt"]
    dev = next(c for c in runner.calls if c["step"] == "develop")
    assert "这是问题修复" in dev["prompt"] and "本次修复不涉及文档变更" in dev["prompt"]
    assert "已更新并提交" not in dev["prompt"]
    uv = next(c for c in runner.calls if c["step"] == "unit_verify")
    assert "触发条件" in uv["prompt"]
    for c in runner.calls:
        assert "{{" not in c["prompt"] and str(h.root) not in c["prompt"] and h.root.as_posix() not in c["prompt"]
    assert f"[{bid}]" in sh(repo, "log", "--format=%s", "-1", TARGET)
    assert ".req-attachments" not in sh(repo, "ls-tree", "-r", "--name-only", TARGET)


def test_bug_that_changes_the_architecture_updates_only_the_sad(env, repo):
    h, cfg, store, wf, runner, rid = env
    bid = only_bug(store, rid)

    def sad_only(wd):
        (wd / "docs").mkdir(exist_ok=True)
        (wd / "docs" / "SAD.md").write_text("# SAD v2\n", encoding="utf-8")
        return DOC_RESULT
    runner.results.update({"design_a": analysis(sad=True), "design_b": analysis(), "doc_update": sad_only})
    to_approval(wf)
    wf.approve(bid, "A", "同意")
    wf.tick()
    req = store.load(bid)
    assert req["status"] == "develop", req["block_reason"]
    c = next(c for c in runner.calls if c["step"] == "doc_update")
    assert "sad-generator" in c["prompt"] and "srs-generator" not in c["prompt"] and "这是问题修复" in c["prompt"]
    assert "`docs/SAD.md`" in c["rules"] and "SRS.md" not in c["rules"]
    assert req["outputs"]["doc_update"]["updated_docs"] == ["docs/SAD.md"]


def test_requirement_still_updates_documents_whatever_doc_impact_says(env, repo):
    h, cfg, store, wf, runner, rid = env
    runner.results.update({"design_a": lambda wd: {**design_result("A"), "doc_impact": {"srs": False, "sad": False, "reason": "x"}}})
    from tests.test_steps import doc_edit
    runner.results["doc_update"] = lambda wd: doc_edit(wd)
    to_approval(wf)
    wf.approve(rid, "A", "同意")
    wf.tick()
    assert any(c["step"] == "doc_update" for c in runner.calls)
    assert re.fullmatch(r"develop/req-\d{8}-long-press-a", store.load(rid)["feature_branch"])


# ------------------------------------------------------------------ web backend
def test_submit_bug_with_attachments_and_remember_the_folder(repo, home):
    kicks = []
    b = Backend(home, kick=lambda h: kicks.append(1) or "kicked")
    b.register_project(detected(repo, home))
    bid, check = b.submit(bug_values(source_req_id="JIRA-7"), "demo", kind="bug", attachments=[("截图.png", PNG)])
    assert bid == "BUG-001" and check.errors == [] and kicks == [1]
    r = b.store().load(bid)
    assert r["attachments"][0]["name"] == "截图.png" and (home.attachments / "BUG-001" / "截图.png").exists()
    assert b.existing_ids("bug") == {"JIRA-7"} and b.existing_ids("requirement") == set()
    assert b.requirements()[0]["kind"] == "问题"
    big = [("big.bin", b"0" * (20 * 1024 * 1024 + 1))]
    assert any("超过" in e for e in b.submit(bug_values(), "demo", kind="bug", attachments=big)[1].errors)
    assert b.ui_state()["last_project"] == "demo"                              # remembered by register / submit
    b.set_ui_state(last_folder="D:/work")
    assert Backend(home).ui_state()["last_folder"] == "D:/work"


def test_requirement_takes_attachments_too(repo, home):
    from tests.test_web_backend import FORM
    b = Backend(home, kick=lambda h: "x")
    b.register_project(detected(repo, home))
    field = next(f for f in b.fields("requirement") if f["type"] == "attachments")      # puts the box on the page
    assert field["label"] == "附件"
    rid, check = b.submit(FORM, "demo", attachments=[("时序.png", PNG), ("信号表.txt", b"KEY 1")])
    r = b.store().load(rid)
    assert check.errors == [] and [a["name"] for a in r["attachments"]] == ["时序.png", "信号表.txt"]
    assert "attachments" not in r["attributes"] and (home.attachments / rid / "时序.png").read_bytes() == PNG
    assert b.parse_upload(b.template("requirement"), "t.xlsx", "requirement")[1] == []   # not a column of the sheet


def test_requirement_attachments_reach_the_design(env):
    h, cfg, store, wf, runner, rid = env
    req = store.load(rid)
    req["attachments"] = store.add_attachments(req, [("波形.png", PNG)])
    store.save(req)
    runner.results.update({"design_a": analysis(), "design_b": analysis()})              # the file is in the workspace
    to_approval(wf)
    assert store.load(rid)["status"] == "pending_approval", store.load(rid)["block_reason"]
    p = runner.calls[0]["prompt"]
    assert all(c["policy"].images == [".req-attachments/波形.png"] for c in runner.calls)  # agents.py: codex --image
    assert "`.req-attachments/波形.png`（图片" in p and "附件是需求的补充信息" in p


def test_cli_new_bug(tmp_path, repo):
    import subprocess
    import sys
    import yaml
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text(yaml.safe_dump({"projects": {"demo": {"repo": str(repo)}}}), encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    run = lambda *a: subprocess.run([sys.executable, str(root / "req.py"), "--home", str(home), *a],
                                    capture_output=True, text=True, encoding="utf-8")
    p = run("new", "--kind", "bug", "--project", "demo", "--title", "长按不熄灭", "--desc", "长按 3 秒不熄灭",
            "--steps", "长按 3 秒", "--expected", "LED 熄灭")
    assert p.returncode == 0 and p.stdout.strip() == "BUG-001", p.stderr
    r = Store(home / "requirements", home / "runs" / "e.jsonl").load("BUG-001")
    assert r["kind"] == "bug" and r["attributes"] == {"steps": "长按 3 秒", "expected": "LED 熄灭"}
    assert r["acceptance_criteria"] == ["按复现步骤操作，问题不再出现", "结果符合期望：LED 熄灭"]
    assert "BUG-001  问题" in run("list").stdout


# ------------------------------------------------------------------ uploaded bug sheets
def filled_template(b, kind, rows):
    import io
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(b.template(kind)))
    ws = wb.worksheets[0]
    header = [c.value for c in ws[1]]
    for r, values in enumerate(rows, start=3):
        for col, h in enumerate(header, start=1):
            for key, v in values.items():
                if h and key in h:
                    ws.cell(row=r, column=col, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_bug_sheet_template_upload_and_import(repo, home):
    kicks = []
    b = Backend(home, kick=lambda h: kicks.append(1) or "kicked")
    b.register_project(detected(repo, home))
    data = filled_template(b, "bug", [
        {"问题ID": "JIRA-1", "严重程度": "严重 Critical", "问题现象": "上电后 LED 常亮", "复现步骤": "上电", "期望结果": "LED 熄灭"},
        {"问题ID": "JIRA-2", "严重程度": "一般 Major", "问题现象": "短按无反应"},            # 期望结果 missing
        {"问题ID": "JIRA-1", "严重程度": "轻微 Minor", "问题现象": "重复", "期望结果": "x"}])  # duplicate inside the sheet
    rows, problems = b.parse_upload(data, "问题表.xlsx", "bug")
    assert problems == []
    assert [r.example for r in rows] == [True, False, False, False]                     # the template's example row
    assert rows[1].check.errors == [] and rows[2].check.errors == ["期望结果必填"]
    assert rows[3].check.errors == ["问题ID JIRA-1 已经录入过"]
    created, messages = b.import_rows([rows[1].values], "demo", "bug")
    assert created == ["BUG-001"] and kicks == [1]
    r = b.store().load("BUG-001")
    assert r["kind"] == "bug" and r["acceptance_criteria"] == ["按复现步骤操作，问题不再出现", "结果符合期望：LED 熄灭"]


def test_wrong_sheet_kind_is_pointed_out(repo, home):
    b = Backend(home)
    bug_sheet = filled_template(b, "bug", [{"问题现象": "x", "期望结果": "y", "严重程度": "一般 Major"}])
    rows, problems = b.parse_upload(bug_sheet, "a.xlsx", "requirement")
    assert "这张表看起来是问题表" in problems[0]
    req_sheet = filled_template(b, "requirement", [{"描述": "长按熄灭", "类型": "功能需求", "验证准则": "长按熄灭"}])
    rows, problems = b.parse_upload(req_sheet, "b.xlsx", "requirement")
    assert problems == [] and [r.example for r in rows] == [True, False] and rows[1].check.errors == []
    assert "这张表看起来是需求表" in b.parse_upload(req_sheet, "b.xlsx", "bug")[1][0]


def test_severity_is_optional_and_not_filled_in_for_the_user():
    from orchestrator import reqsheet
    from orchestrator.web_pages import PRIMARY_FIELDS
    field = next(f for f in reqsheet.load_fields(kind="bug") if f["key"] == "severity")
    assert not field.get("required") and "default" not in field
    assert "severity" not in PRIMARY_FIELDS["bug"]                                   # under 其他问题属性
    assert not {"asil", "priority"} & set(PRIMARY_FIELDS["requirement"])             # under 其他需求属性
