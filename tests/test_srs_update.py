"""软件需求已有新版本 / 按新版更新 (user request 2026-12-30): an architecture document waiting for acceptance is taken on
to the SRS now on the development branch, in place, only where that changed."""
import json
from pathlib import Path

import pytest

from orchestrator import review_items as ri
from orchestrator import srs_update as su
from orchestrator.agents import AgentResult
from orchestrator.design import ActionError, conflict_items, proposal_items
from orchestrator.fake import fake_design_runner
from tests.test_design import run_all
from tests.test_design_project import git, new_task, setup

HARA_NA = {"hara": {"choice": "na", "text": ""}}


def req(n, text, asil="QM", test="SWE.6"):
    return (f"| 字段 | 值 |\n|---|---|\n| 需求ID | FAKE_SRS_APP_00{n} |\n| 标题 | 需求{n} |\n| 描述 | {text} |\n"
            f"| ASIL | {asil} |\n| 测试 | {test} |\n\n")


def srs(version, *reqs, extra=""):
    return (f"# 示例 SRS\n\n## 文档修订历史\n\n| 版本 | 说明 |\n|---|---|\n| V0.1 | 初稿 |\n| {version} | 更新 |\n\n"
            f"# 1 引言Introduction\n\n范围。{extra}\n\n# 4 功能需求\n\n" + "".join(reqs))


OLD = srs("V0.3", req(1, "超时 300 ms"), req(2, "掉电保存"), req(3, "上电自检"))
NEW = srs("V0.4", req(1, "超时 500 ms", "ASIL B"), req(3, "上电自检", test="SWE.5"), req(4, "看门狗"))


def test_only_what_the_software_does_differently_counts_as_changed():
    c = su.changes(OLD, NEW)
    assert [r["id"][-1] for r in c["added"]] == ["4"] and [r["id"][-1] for r in c["removed"]] == ["2"]
    assert [(r["id"][-1], r["fields"]) for r in c["changed"]] == [
        ("1", {"描述": ("超时 300 ms", "超时 500 ms"), "ASIL": ("QM", "ASIL B")})]
    assert [r["id"][-1] for r in c["managed"]] == ["3"]                     # only how it is tested
    assert [x["title"] for x in c["chapters"]] == ["文档修订历史"]
    assert su.summary(c) == "新增 1 条、去掉 1 条、修改 1 条需求，另有 1 条只改了来源、测试这类管理字段、1 个章节有变化"
    text = su.report({"old": "V0.3", "new": "V0.4", "changes": c})
    assert "- ASIL：QM → ASIL B" in text and "- 描述：超时 300 ms → 超时 500 ms" in text and "（V0.3 → V0.4）" in text
    assert su.version_of(OLD) == "V0.3" and su.version_of("# 没有修订历史\n") == ""


def test_another_layout_of_the_same_text_is_no_change():
    """The new version was written on another form: English beside the titles, a header row, chapter numbers."""
    other = OLD.replace("# 1 引言Introduction", "# 2 引言").replace("| 字段 | 值 |\n|---|---|\n| 需求ID | FAKE_SRS_APP_001 |",
                                                                "| 需求ID | FAKE_SRS_APP_001 |\n|---|---|")
    assert other != OLD and not any(su.changes(OLD, other).values())
    long = su.changes(OLD, srs("V0.3", extra="".join(f"第 {i} 句。" for i in range(600))))
    assert "改动较多：直接对照两个版本的这一章" in su.report({"old": "", "new": "", "changes": long})


def in_review(tmp_path, result=None):
    repo, h, cfg, store, flow, calls = setup(tmp_path, {"srs": "docs/SRS.md", "sad": "docs/SAD.md"})
    commit_srs(repo, OLD)
    seen = []

    def runner(agent, spec, prompt, **kw):
        calls.append(prompt)
        res = fake_design_runner(agent, spec, prompt, **kw)
        seen.append(kw["schema"]["required"])
        if result and res.ok and "summary" in res.data:
            data = result(kw["schema"])
            assert set(data) <= set(kw["schema"]["properties"])
            res = AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={**res.data, **data})
        return res
    flow.runner = runner
    t = new_task(store, cfg, "sad")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    return repo, store, flow, calls, t, seen


def commit_srs(repo, text, name="docs/SRS.md"):
    git(repo, "checkout", "-q", "develop")
    (repo / name).write_text(text, encoding="utf-8")
    (repo / "docs" / "p.png").write_bytes(text.encode()[-9:])
    git(repo, "add", "--", name, "docs/p.png")
    git(repo, "commit", "-q", "-m", "SRS")


def test_a_newer_srs_on_the_branch_is_noticed(tmp_path):
    repo, store, flow, _, t, _ = in_review(tmp_path)
    assert t["srs_used"]["version"] == "V0.3" and flow.srs_news(t) is None
    with pytest.raises(ActionError, match="没有新版本"):
        flow.update_srs(t["id"])
    (repo / "docs/SRS.md").write_text(NEW, encoding="utf-8")                 # changed, not committed: said, not used
    news = flow.srs_news(t)
    assert news["uncommitted"] and news["changes"] is None
    with pytest.raises(ActionError, match="还没有提交"):
        flow.update_srs(t["id"])
    commit_srs(repo, NEW)
    news = flow.srs_news(t)
    assert (news["old"], news["new"], news["uncommitted"]) == ("V0.3", "V0.4", False)
    old = {k: v for k, v in t.items() if k != "srs_used"}                    # a task from before: the commit it started from
    assert su.summary(flow.srs_news(old)["changes"]) == su.summary(news["changes"])
    said = flow.accept(t["id"])                                              # not refused, but on record
    assert "软件需求已有新版本（V0.3 → V0.4），文档仍按原来的版本" in said and flow.srs_news(store.load(t["id"])) is None


def test_the_document_is_taken_on_to_the_new_srs_in_place(tmp_path):
    repo, store, flow, calls, t, seen = in_review(tmp_path)
    wt, sad = Path(t["work"]["worktree"]), Path(t["results"]["sad"]["md"])
    commit_srs(repo, NEW + "![图](p.png)\n")
    (repo / "docs/SAD.md").write_text(sad.read_text(encoding="utf-8") + "\n手动加的一行\n", encoding="utf-8")
    assert "V0.3 → V0.4" in flow.update_srs(t["id"], "顺便核对 4.2")
    t = store.load(t["id"])
    fb = t["feedback"][-1]
    assert t["status"] == "queued" and t["resume_to"] == "revise" and "新增 1 条" in fb["text"] and "顺便核对 4.2" in fb["text"]
    assert [Path(p).name for p in fb["files"]] == [su.CHANGES, su.OLD, su.NEW]
    assert t["srs_used"]["version"] == "V0.3"                                # until the round is done
    assert (wt / "docs/SRS.md").read_text(encoding="utf-8").startswith(NEW)
    assert (wt / "docs/p.png").read_bytes() == (repo / "docs/p.png").read_bytes()
    assert "手动加的一行" in sad.read_text(encoding="utf-8")                  # what the person changed is kept
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert "conflicts_gone" in seen[-1] and "review_items" in calls[-1] and "按新版软件需求更新" in calls[-1] and "没有用过的新编号" in calls[-1]
    job = json.loads((flow.runs / t["id"] / "revise_job.1.json").read_text(encoding="utf-8"))
    assert Path(job["srs_update"]["changes"]).is_file() and job["srs_update"]["srs"] == (wt / "docs/SRS.md").as_posix()
    text = (repo / "docs/SAD.md").read_text(encoding="utf-8")                # and it is in the project folder again
    assert "第 1 轮意见：软件需求已更新" in text and "手动加的一行" in text
    assert t["srs_used"]["version"] == "V0.4" and flow.srs_news(t) is None
    flow.accept(t["id"])
    assert "软件需求已更新" in git(repo, "show", "develop:docs/SAD.md") and git(repo, "show", "develop:docs/SRS.md").startswith(NEW[:40])


ONE = {"srs": "300 ms", "document": "500 ms", "adopted": "300 ms"}
IDEA = {"section": "6", "proposal": "p", "reason": "r"}


FIRST = {"conflicts": [{"item": x, **ONE} for x in "ABC"], "proposals": [{"id": f"0{i}", "item": f"P{i}", **IDEA} for i in (1, 2)]}


def answers(second):
    return lambda schema: (second if "conflicts_gone" in schema["required"] else FIRST if "conflicts" in schema["required"] else {})


def test_the_lists_to_confirm_follow_the_new_srs(tmp_path):
    """Those that no longer hold go, new ones and changed ones are confirmed (again), the others keep their confirmation."""
    second = {"conflicts_gone": ["sad:0"], "conflicts_new": [{"doc": "sad", "item": "D", **ONE}],
              "conflicts_changed": [{"key": "sad:2", "item": "C", **ONE, "srs": "500 ms", "adopted": "500 ms"}],
              "proposals_gone": ["sad:p0"], "proposals_new": [{"doc": "sad", "id": "03", "item": "P3", **IDEA}],
              "gaps": [{"doc": "sad", "item": "缺口", "impact": "5"}]}
    repo, store, flow, _, t, _ = in_review(tmp_path, answers(second))
    flow.confirm_conflicts(t["id"], {k: {"choice": "ok"} for k in ("sad:1", "sad:2", "sad:p1")})
    commit_srs(repo, NEW)
    flow.update_srs(t["id"])
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert [(c["item"], c["choice"], c["adopted"]) for c in conflict_items(t)] == [
        ("B", "ok", "300 ms"), ("C", "", "500 ms"), ("D", "", "300 ms")]
    assert [(p["item"], p["choice"]) for p in proposal_items(t)] == [("P2", "ok"), ("P3", "")]
    assert t["results"]["sad"]["new_gaps"] == [{"item": "缺口", "impact": "5", "tbd": "", "who": "", "searched": ""}]
    said = "\n".join(t["feedback"][-1]["reply"]["items"])
    assert "已去掉 2 条：冲突「A」、设计建议「P1」" in said and "有更新 1 条：冲突「C」" in said and "待确认 2 条：冲突「D」" in said
    assert "before" not in t["feedback"][-1]
    job = json.loads((flow.runs / t["id"] / "revise_job.1.json").read_text(encoding="utf-8"))["review_items"]
    assert [(c["key"], c["confirmed"]) for c in job["conflicts"]] == [("sad:0", "未确认"), ("sad:1", "保持 / 采用"), ("sad:2", "保持 / 采用")]


def test_the_lists_follow_a_round_of_feedback_too(tmp_path):
    """User request 2026-12-30: 继续修改 as well. What the person ordered changed is not asked about again."""
    second = {"conflicts_gone": ["sad:1"], "conflicts_changed": [{"key": "sad:0", "item": "A", **ONE, "adopted": "500 ms，按确认结果"}]}
    repo, store, flow, calls, t, _ = in_review(tmp_path, answers(second))
    flow.confirm_conflicts(t["id"], {**{k: {"choice": "ok"} for k in ("sad:1", "sad:2", "sad:p0", "sad:p1")},
                                     "sad:0": {"choice": "change", "text": "500 ms"}})
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review" and "review_items" in calls[-1] and "按新版软件需求更新" not in calls[-1]
    assert [(c["item"], c["choice"], c["applied"], c["adopted"]) for c in conflict_items(t)] == [
        ("A", "change", 1, "500 ms，按确认结果"), ("C", "ok", 0, "300 ms")]
    assert "验收通过" in flow.accept(t["id"])


def test_the_answer_taken_over_twice_is_the_same_as_once_and_a_failed_round_changes_nothing():
    t = {"kind": "sad", "results": {"sad": {"md": "x", "conflicts": [{"item": x, **ONE} for x in "AB"]}},
         "conflict_review": {"sad:1": {"choice": "ok"}}}
    before, data = ri.snapshot(t), {"conflicts_gone": ["sad:0", "nonsense"], "conflicts_new": [{"item": "N", **ONE}]}
    for _ in range(2):
        ri.merge(t, before, data, 1)
        assert [c["item"] for c in t["results"]["sad"]["conflicts"]] == ["B", "N"] and t["conflict_review"] == {"sad:0": {"choice": "ok"}}


def test_a_number_used_again_is_a_new_suggestion():
    t = {"results": {"sad": {"md": "x", "proposals": [{"id": "01", "item": "旧"}]}}, "conflict_review": {"sad:p0": {"choice": "ok", "written": True}}}
    ri.merge(t, ri.snapshot(t), {"proposals_new": [{"doc": "sad", "id": "01", "item": "新"}]}, 1)
    assert [p["id"] for p in t["results"]["sad"]["proposals"]] == ["", "01"] and set(t["conflict_review"]) == {"sad:p0"}


def test_each_document_and_module_keeps_its_own_list():
    t = {"results": {"srs": {"md": "x", "conflicts": [{"item": "S"}]},
                     "swdd": {"modules": {"ModA": {"deviations": ["d1", "d2"], "new_gaps": []}}}}, "conflict_review": {"swdd:ModA:1": {"choice": "ok"}}}
    before = ri.snapshot(t)
    assert ri.schema({"required": [], "properties": {}}, before)["properties"]["gaps"]["items"]["properties"]["doc"]["enum"] == ["srs", "swdd:ModA"]
    ri.merge(t, before, {"conflicts_gone": ["swdd:ModA:0"], "conflicts_new": [{"doc": "swdd:ModA", "item": "d3"}]}, 1)
    assert t["results"]["swdd"]["modules"]["ModA"]["deviations"] == ["d2", "d3"] and len(t["results"]["srs"]["conflicts"]) == 1
    assert t["conflict_review"] == {"swdd:ModA:0": {"choice": "ok"}}


def test_a_new_requirement_nobody_took_up_goes_back_to_the_agent(tmp_path):
    repo, store, flow, calls, t, _ = in_review(tmp_path)
    inner, left = flow.scripts.run, [["FAKE_SRS_APP_004"], []]

    def run(skill, script, args, **kw):
        if script == "trace_check.py" and "--json" in args:
            found = left.pop(0)
            return (1 if found else 0), json.dumps({"uncovered": found, "errors": []})
        return inner(skill, script, args, **kw)
    flow.scripts.run = run
    commit_srs(repo, NEW)
    flow.update_srs(t["id"])
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review" and "需求 FAKE_SRS_APP_004 没有分配到组件" in calls[-1] and not left
    assert t["results"]["sad"]["autofix"]["rounds"] == 1


def test_a_failed_round_can_be_tried_again_and_still_counts_as_not_updated(tmp_path):
    repo, store, flow, _, t, _ = in_review(tmp_path)
    commit_srs(repo, NEW)
    flow.update_srs(t["id"])
    good, flow.runner = flow.runner, lambda *a, **kw: AgentResult(ok=False, attempts=1, duration_s=1.0, logs=[], error="断线")
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "failed" and t["srs_used"]["version"] == "V0.3"
    flow.runner = good
    flow.retry(t["id"])
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review" and t["srs_used"]["version"] == "V0.4" and len(t["feedback"]) == 1


def test_trace_errors_reads_the_script_s_own_output():
    out = json.dumps({"uncovered": ["R1"], "errors": ["未知需求 ['R9']"], "components_without_requirement": ["C1"], "duplicated_numbers": ["N1"]})
    assert len(su.trace_errors(1, out)) == 4 and su.trace_errors(0, out) == [] and su.trace_errors(1, "Traceback") == []


def test_what_the_code_does_is_no_part_of_the_conflicts():
    """User decision 2026-12-30: SWE.1 and SWE.2 work from their input documents; a list from before that still names the
    code. The agent sees it to sort the entries out, nothing keeps it, and losing it alone needs no new confirmation."""
    old = [{"item": x, "srs": "300 ms", "code": "app.c 用 500 ms", "document": "HSI 写 400 ms", "adopted": "300 ms"} for x in "AB"]
    for d in ("srs", "sad"):
        t = {"kind": d, "results": {d: {"md": "x", "conflicts": old}}, "conflict_review": {f"{d}:0": {"choice": "ok"}}}
        before = ri.snapshot(t)
        assert [c["code"] for c in ri.job(before)["conflicts"]] == ["app.c 用 500 ms"] * 2
        assert "code" not in ri.schema({"required": [], "properties": {}}, before)["properties"]["conflicts_new"]["items"]["properties"]
        same = {k: v for k, v in old[0].items() if k != "code"}
        ri.merge(t, before, {"conflicts_gone": [f"{d}:1"], "conflicts_changed": [{**same, "key": f"{d}:0"}],
                             "conflicts_new": [{**same, "item": "N", "doc": d}]}, 1)
        assert t["results"][d]["conflicts"] == [same, {**same, "item": "N"}] and t["conflict_review"] == {f"{d}:0": {"choice": "ok"}}


def test_an_old_entry_that_only_names_the_code_is_not_asked_about(tmp_path):
    """User report 2026-12-30: a task already waiting for acceptance still asked about the code. No round of changes is
    needed for it; what stays keeps its key, and a document that contradicts itself is still a person's to settle."""
    import openpyxl
    from orchestrator.design import write_conflict_list
    code = {"code": "app.c 用 500 ms", "document": "", "srs": "300 ms", "adopted": "300 ms，按软件需求"}
    own = {**code, "item": "S", "adopted": "软件需求前后不一致，采用需求条目的写法"}
    docs = {**code, "item": "D", "document": "HSI 写 400 ms"}
    t = {"id": "DS-9", "title": "x", "kind": "sad", "results": {"sad": {"md": "x", "conflicts": [{**code, "item": "C"}, own, docs]}}}
    assert [(c["key"], c["item"]) for c in conflict_items(t)] == [("sad:1", "S"), ("sad:2", "D")]
    assert "code" not in conflict_items(t)[0]
    write_conflict_list(t, tmp_path / "list.xlsx")
    ws = openpyxl.load_workbook(tmp_path / "list.xlsx").active
    assert "共 2 处" in ws["A2"].value and "app.c" not in str([[c.value for c in r] for r in ws.iter_rows()])
    t["conflict_review"] = {"sad:2": {"choice": "ok"}}
    before = ri.snapshot(t)
    assert [c["key"] for c in ri.job(before)["conflicts"]] == ["sad:1", "sad:2"]
    assert "不再成立，已去掉 1 条：冲突「C」" in ri.merge(t, before, {}, 1)[0]
    assert [c["item"] for c in t["results"]["sad"]["conflicts"]] == ["S", "D"] and t["conflict_review"] == {"sad:1": {"choice": "ok"}}
