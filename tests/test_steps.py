"""Step 4a: design/review prompt building, isolation and result handling (fake runner, no real agents)."""
from pathlib import Path

import jsonschema
import pytest

from orchestrator import gitops
from orchestrator.agents import AgentResult
from orchestrator.config import Home
from orchestrator.executor import RealExecutor
from orchestrator.machine import Workflow
from orchestrator.steps import SCHEMAS, AgentSteps, schema_file
from orchestrator.store import Store
from tests.test_gitops import BUILD, TARGET, commit_on, repo, sh  # noqa: F401  (fixture reuse)

from orchestrator import projects
UT = projects.DEFAULT_UNIT_TEST["root"]          # unit tests live here by default

PROPOSAL = {"A": "# 方案甲\n用定时器计数实现长按检测。", "B": "# 方案乙\n在按键模块里加状态机。"}


def design_result(side):
    return {"summary": f"摘要{side}", "modules": ["button"], "files": ["src/button/button.c"],
            "doc_impact": {"srs": True, "sad": True, "reason": "新增长按行为"}, "proposal_md": PROPOSAL[side],
            "branch_slug": f"long-press-{side.lower()}", "software_related": True, "software_reason": "要改按键模块"}


def review_result(rec):
    s = {k: 7 for k in ("requirement_fit", "architecture", "change_scope", "risk", "testability")}
    return {"scores": {"A": s, "B": {**s, "risk": 9}}, "recommend": rec, "recommend_reason": f"REASON-{rec}", "comments": "COMMENT-MARKER-7f3", "must_fix": [],
            "software_opinion": ""}


REVIEWED = {"summary": "没有发现问题", "findings": []}          # a code review that is passed


class FakeRunner:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def __call__(self, agent, spec, prompt, *, workdir, timeout_s, schema, log_base, policy, rules, retries, on_event,
                 stop_requested=None):
        step = Path(log_base).name.split(".")[0]
        self.calls.append({"step": step, "agent": agent, "prompt": prompt, "rules": rules, "workdir": Path(workdir),
                           "policy": policy, "cli": spec.cli, "effort": spec.effort, "log_base": Path(log_base)})
        r = self.results.get(step)
        if isinstance(r, AgentResult):
            return r
        if callable(r):                       # side effects in the workdir, then the result
            r = r(Path(workdir))
        side = "A" if step.endswith("_a") else "B"
        data = r or (design_result(side) if step.startswith("design") else REVIEWED if step == "code_review"
                     else review_result("B"))
        jsonschema.Draft202012Validator(schema).validate(data)
        return AgentResult(ok=True, data=data, attempts=1, duration_s=1.0, logs=[])


@pytest.fixture
def env(tmp_path, repo):
    h = Home(tmp_path / "home")
    cfg = {
        "projects": {"demo": {"repo": str(repo), "target_branch": TARGET, "worktree_root": str(tmp_path / "wt"),
                              "build": {"command": "echo ok", "timeout_s": 30}, "module_roots": ["src"],
                              "docs": {"srs": "docs/SRS.md", "sad": "docs/SAD.md", "swdd_dir": "docs/swdd"}}},
        "agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex", "model": "m"}},
        "timeouts": {"design_a": 11}, "agent_retry": 1,
    }
    store = Store(h.requirements, h.events)
    runner = FakeRunner()
    wf = Workflow(store, RealExecutor(cfg, h.runs, agent_steps=AgentSteps(cfg, h, runner=runner)), 3)
    rid = store.create(title="长按 2 秒熄灭 LED", merge=True, description="按住按键 2 秒 LED 熄灭",
                       acceptance_criteria=["长按 2 秒后熄灭", "短按行为不变"], project="demo")["id"]
    return h, cfg, store, wf, runner, rid


def to_approval(wf):
    while wf.tick():
        pass


def test_schemas_are_strict_for_codex():
    """Codex --output-schema needs every property required and additionalProperties false, at every level."""
    def check(s, where):
        jsonschema.Draft202012Validator.check_schema(s)
        if s.get("type") == "object":
            assert s.get("additionalProperties") is False, where
            assert sorted(s["required"]) == sorted(s["properties"]), where
            for k, v in s["properties"].items():
                check(v, f"{where}.{k}")
        if s.get("type") == "array":
            check(s["items"], f"{where}[]")
    for f in SCHEMAS.glob("*.json"):
        check(schema_file(f.name), f.name)


def test_design_and_review_flow(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_approval", req["block_reason"]
    assert [c["step"] for c in runner.calls] == ["design_a", "design_b", "review_a", "review_b"]
    assert [c["agent"] for c in runner.calls] == ["agent1", "agent2", "agent1", "agent2"]
    assert [c["effort"] for c in runner.calls] == [None, "high", None, "high"]    # Codex designs and reviews at High

    # all four ran in the same read-only snapshot of the target branch, not the main working copy
    base = gitops.rev(repo, TARGET)
    assert req["design"]["base_commit"] == base
    wds = {c["workdir"] for c in runner.calls}
    assert len(wds) == 1
    wd = wds.pop()
    assert wd != Path(repo) and gitops.rev(wd, "HEAD") == base
    assert all(c["policy"].codex_sandbox == "read-only" and "Edit" in c["policy"].disallowed_tools for c in runner.calls)
    assert runner.calls[0]["log_base"] == h.runs / rid / "design_a.r1"

    # proposals written by the orchestrator, stored by path
    a_file = Path(req["design"]["A"]["file"])
    assert a_file == h.proposals / rid / "r1" / "A.md" and "方案甲" in a_file.read_text(encoding="utf-8")
    assert req["design"]["B"]["summary"] == "摘要B" and "proposal_md" not in req["design"]["B"]

    # prompts: requirement + criteria present; design_b never sees A; nobody gets a home path
    p_a, p_b, r_a, r_b = (c["prompt"] for c in runner.calls)
    assert "长按 2 秒后熄灭" in p_a and "2. 短按行为不变" in p_a and "docs/SAD.md" in p_a
    assert "方案甲" not in p_b and "摘要A" not in p_b
    for c in runner.calls:
        assert str(h.root) not in c["prompt"] and h.root.as_posix() not in c["prompt"]
    assert "方案甲" in r_a and "方案乙" in r_b and "COMMENT-MARKER-7f3" not in r_b       # review_b gets no agent1 review
    assert "设计评审专家" in runner.calls[2]["rules"] and "软件设计工程师" in runner.calls[0]["rules"]

    # review results: totals computed, consensus shown
    assert req["reviews"]["by_agent1"]["totals"] == {"A": 35, "B": 37}
    assert req["consensus"] is True


def test_snapshot_pinned_even_if_target_moves_during_design(env, repo):
    h, cfg, store, wf, runner, rid = env
    wf.tick(); wf.tick()                                   # new -> design_a -> design_b
    first = store.load(rid)["design"]["base_commit"]
    commit_on(repo, TARGET, "x.txt", "x", "someone pushes during design")
    to_approval(wf)
    assert store.load(rid)["design"]["base_commit"] == first
    assert len({c["workdir"] for c in runner.calls}) == 1


def test_return_starts_new_round_with_comment_and_own_previous_proposal(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_approval(wf)
    commit_on(repo, TARGET, "x.txt", "x", "target moved")
    wf.return_(rid, "不要用定时器，复用主循环节拍")
    to_approval(wf)
    req = store.load(rid)
    assert req["design"]["round"] == 2 and req["design"]["base_commit"] == gitops.rev(repo, TARGET)
    p_a2, p_b2 = runner.calls[4]["prompt"], runner.calls[5]["prompt"]
    assert "第 2 轮" in p_a2 and "不要用定时器" in p_a2 and "方案甲" in p_a2
    assert "方案乙" in p_b2 and "方案甲" not in p_b2                   # each side only gets its own previous proposal
    assert runner.calls[4]["log_base"].name == "design_a.r2"
    assert Path(req["design"]["A"]["file"]).parent.name == "r2"
    # only one snapshot left (the old one was cleaned up)
    snaps = [w for w in gitops.worktrees(repo) if Path(w["worktree"]).name.startswith(gitops.SNAPSHOT_PREFIX)]
    assert len(snaps) == 1


def test_agent_failures_map_to_blocked(env):
    h, cfg, store, wf, runner, rid = env
    runner.results["design_b"] = AgentResult(ok=False, error_kind="timeout", error="no result", attempts=1)
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "blocked" and "超时" in req["block_reason"]
    assert req["runs"][-1]["outcome"] == "timeout" and req["runs"][-1]["agent"] == "agent2"


def test_isolation_warning_when_log_mentions_home(env):
    h, cfg, store, wf, runner, rid = env
    log = h.runs / rid / "spy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('{"type":"assistant","path":"' + h.root.as_posix() + '/private/proposals/REQ-001/r1/A.md"}\n', encoding="utf-8")
    steps = AgentSteps(cfg, h)
    assert steps._isolation_check([str(log)])
    log.write_text('{"type":"assistant","path":"src/button/button.c"}\n', encoding="utf-8")
    assert steps._isolation_check([str(log)]) == []


def test_full_flow_with_fake_agents_reaches_done(env, repo):
    h, cfg, store, wf, runner, rid = env
    runner.results["doc_update"] = lambda wd: doc_edit(wd)
    runner.results["develop"] = lambda wd: code_edit(wd)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd)
    to_approval(wf)
    wf.approve(rid, "B")
    to_approval(wf)
    req = store.load(rid)
    assert req["status"] == "pending_acceptance", req["block_reason"]
    # lesson 38: the per-step commits are squashed into one before the push and the merge
    assert sh(repo, "rev-parse", f"{TARGET}^2^") == sh(repo, "rev-parse", f"{TARGET}^1")
    msg = sh(repo, "log", "-1", "--format=%B", f"{TARGET}^2")
    assert msg.startswith("[REQ-001] ") and "方案：摘要B" in msg and "改动：" in msg and "单元验证：" in msg


# ------------------------------------------------------------------ 4b: doc_update
DOC_RESULT = {"summary": "新增 SWR-005，修改 SWR-002", "srs": {"added": ["SWR-005：长按熄灭"], "modified": ["SWR-002：松开翻转"],
              "deprecated": [], "sections": ["2. 软件需求"]},
              "sad": {"added": [], "modified": ["button：新增接口"], "deprecated": [], "sections": ["3. 接口"], "gates": "未运行：简化格式"},
              "criteria_trace": [{"criterion": "长按 2 秒后熄灭", "requirements": ["SWR-005"]}], "tbd": [], "proposal_deviations": []}


def doc_edit(wd, stray=False):
    (wd / "docs").mkdir(exist_ok=True)
    (wd / "docs" / "SRS.md").write_text("# SRS\nSWR-005\n", encoding="utf-8")
    (wd / "docs" / "SAD.md").write_text("# SAD\n", encoding="utf-8")
    if stray:
        (wd / "src" / "button" / "button.c").write_text("hacked\n", encoding="utf-8")
        (wd / "notes.txt").write_text("scratch", encoding="utf-8")
    return DOC_RESULT


def approve_and(wf, store, rid, runner, edit):
    runner.results["doc_update"] = edit
    to_approval(wf)
    req = store.load(rid)
    req["reviews"]["by_agent1"]["must_fix"] = ["MUSTFIX-ONLY-FOR-A"]     # agent1 recommended B in the fake...
    req["reviews"]["by_agent1"]["recommend"] = "A"                       # ...make it recommend A instead
    req["reviews"]["by_agent2"]["must_fix"] = ["MUSTFIX-FOR-B"]
    store.save(req)
    wf.approve(rid, "B", "同意 B，按评审意见处理")
    wf.tick()
    return store.load(rid)


def test_doc_update_prompt_and_commit(env, repo):
    h, cfg, store, wf, runner, rid = env
    req = approve_and(wf, store, rid, runner, lambda wd: doc_edit(wd))
    assert req["status"] == "develop", req["block_reason"]
    call = runner.calls[-1]
    assert call["step"] == "doc_update" and call["agent"] == "agent1"
    assert call["workdir"] == Path(req["worktree"]) and "Edit" in call["policy"].allowed_tools
    assert call["log_base"].name == "doc_update.1"
    pr = call["prompt"]
    assert "方案乙" in pr and "方案甲" not in pr                      # only the selected proposal
    assert "同意 B，按评审意见处理" in pr and "MUSTFIX-FOR-B" in pr and "MUSTFIX-ONLY-FOR-A" not in pr
    assert "srs-generator" in pr and "增量更新模式" in pr and "docs/SRS.md" in pr and "worktree" in pr
    assert "docs/SRS.md" in call["rules"] and "docs/SAD.md" in call["rules"]
    assert str(h.root) not in pr
    out = req["outputs"]["doc_update"]
    assert out["updated_docs"] == ["docs/SAD.md", "docs/SRS.md"] and out["warnings"] == []
    # the orchestrator committed exactly the two documents
    wt = Path(req["worktree"])
    assert sh(wt, "log", "-1", "--format=%s") == f"[{rid}][doc_update] 新增 SWR-005，修改 SWR-002"
    assert sorted(sh(wt, "show", "--name-only", "--format=", "HEAD").split()) == ["docs/SAD.md", "docs/SRS.md"]


def test_doc_update_discards_changes_outside_the_documents(env, repo):
    h, cfg, store, wf, runner, rid = env
    req = approve_and(wf, store, rid, runner, lambda wd: doc_edit(wd, stray=True))
    assert req["status"] == "develop"
    out = req["outputs"]["doc_update"]
    assert "src/button/button.c" in out["warnings"][0] and "notes.txt" in out["warnings"][0]
    wt = Path(req["worktree"])
    assert "hacked" not in (wt / "src" / "button" / "button.c").read_text() and not (wt / "notes.txt").exists()
    assert sorted(sh(wt, "show", "--name-only", "--format=", "HEAD").split()) == ["docs/SAD.md", "docs/SRS.md"]
    assert sorted(req["runs"][-1]["stray_files_discarded"]) == ["notes.txt", "src/button/button.c"]


def test_doc_update_keeps_the_trace_list_beside_the_srs(env, repo):
    """srs-generator keeps the trace data in <SRS>_追溯清单.md (2026-12-28): it was thrown away as a change outside the
    documents, so the SRS and the matrix built later no longer agreed."""
    h, cfg, store, wf, runner, rid = env
    side = "docs/SRS_追溯清单.md"
    commit_on(repo, TARGET, side, "| 需求ID |\n", "trace list")

    def edit(wd):
        (wd / side).write_text("| 需求ID |\n| SWR-005 |\n", encoding="utf-8")
        return doc_edit(wd, stray=True)
    req = approve_and(wf, store, rid, runner, edit)
    assert req["status"] == "develop", req["block_reason"]
    call = runner.calls[-1]
    assert side in call["prompt"] and side in call["rules"]
    assert sorted(req["runs"][-1]["stray_files_discarded"]) == ["notes.txt", "src/button/button.c"]
    wt = Path(req["worktree"])
    assert "SWR-005" in sh(wt, "show", f"HEAD:{side}")
    assert req["outputs"]["doc_update"]["updated_docs"] == ["docs/SAD.md", "docs/SRS.md"]


def test_doc_update_takes_no_new_trace_list(env, repo):
    h, cfg, store, wf, runner, rid = env
    side = "docs/SRS_追溯清单.md"

    def edit(wd):                                             # an older SRS has its lists in the appendix
        result = doc_edit(wd)
        (wd / side).write_text("x", encoding="utf-8")
        return result
    req = approve_and(wf, store, rid, runner, edit)
    assert req["runs"][-1]["stray_files_discarded"] == [side] and side not in runner.calls[-1]["prompt"]


def test_doc_update_warns_when_new_requirements_are_not_in_the_trace_list(env, repo):
    h, cfg, store, wf, runner, rid = env
    commit_on(repo, TARGET, "docs/SRS_追溯清单.md", "| 需求ID |\n", "trace list")
    req = approve_and(wf, store, rid, runner, lambda wd: doc_edit(wd))
    assert any("追溯清单 docs/SRS_追溯清单.md 没有更新" in w for w in req["outputs"]["doc_update"]["warnings"])


def test_doc_update_names_what_the_change_left_to_check_in_the_srs(env, repo):
    """srs-generator's check ran for design tasks only (2026-12-28): a development item that added a requirement without
    its 系统架构 line, in an SRS that has them, went through without a word. Old findings are not the item's."""
    h, cfg, store, wf, runner, rid = env
    req_table = "\n| 需求ID | {} |\n|---|---|\n| 标题 | t |\n| 描述 | d |\n| 覆盖需求 | {} |\n"
    first = "# SRS\n\n# 1 功能需求\n" + req_table.format("SWR-001", "系统需求：SYS-1<br>系统架构：FB01") + req_table.format("SWR-002", "SYS-2")
    commit_on(repo, TARGET, "docs/SRS.md", first, "srs")

    def edit(wd):
        result = doc_edit(wd)
        (wd / "docs" / "SRS.md").write_text(first + req_table.format("SWR-005", "SYS-1"), encoding="utf-8")
        return result
    runner.results["doc_update_fix"] = lambda wd: {"summary": "", "changes": [], "not_done": ["系统架构里没有对应元素"]}
    req = approve_and(wf, store, rid, runner, edit)
    assert req["status"] == "develop", req["block_reason"]
    note = next(w for w in req["outputs"]["doc_update"]["warnings"] if "检查问题" in w)
    assert "1 处" in note and "系统架构" in note and "SWR-005" in note and "SWR-002" not in note and "没有对应元素" in note
    assert [c["step"] for c in runner.calls].count("doc_update_fix") == 1          # nothing changed: not asked again


def test_doc_update_has_the_agent_correct_what_the_check_finds(env, repo):
    """User request 2026-12-28: figure and tables follow a clear rule, so the agent compares and corrects them itself;
    the SRS's Visio figure may change with it, other files still may not."""
    h, cfg, store, wf, runner, rid = env
    req_table = "\n| 需求ID | {} |\n|---|---|\n| 标题 | t |\n| 描述 | d |\n| 覆盖需求 | {} |\n"
    first = "# SRS\n\n# 1 功能需求\n\n![图](img/f.png)\n" + req_table.format("SWR-001", "系统需求：SYS-1<br>系统架构：FB01")
    for rel in ("docs/img/f.png", "docs/img/f.vsdx"):
        commit_on(repo, TARGET, rel, "old", "figure")
    commit_on(repo, TARGET, "docs/SRS.md", first, "srs")

    def edit(wd):
        result = doc_edit(wd)
        (wd / "docs" / "SRS.md").write_text(first + req_table.format("SWR-005", "SYS-1"), encoding="utf-8")
        return result

    def fix(wd):
        (wd / "docs" / "SRS.md").write_text(first + req_table.format("SWR-005", "系统需求：SYS-1<br>系统架构：FB01"), encoding="utf-8")
        (wd / "docs" / "img" / "f.vsdx").write_text("new", encoding="utf-8")
        (wd / "notes.txt").write_text("x", encoding="utf-8")
        return {"summary": "补上", "changes": ["SWR-005 补系统架构"], "not_done": []}
    runner.results["doc_update_fix"] = fix
    req = approve_and(wf, store, rid, runner, edit)
    out = req["outputs"]["doc_update"]
    assert req["status"] == "develop" and out["srs_check"]["left"] == [] and out["srs_check"]["rounds"] == 1
    assert out["warnings"] == ["已撤销文档以外的改动：notes.txt"]
    call = next(c for c in runner.calls if c["step"] == "doc_update_fix")
    assert "SWR-005" in call["prompt"] and "docs/img/f.vsdx" in call["prompt"] and "docs/img/f.vsdx" in call["rules"]
    wt = Path(req["worktree"])
    assert "docs/img/f.vsdx" in sh(wt, "show", "--name-only", "--format=", "HEAD")


def test_doc_update_draws_the_interface_figure_again_when_the_tables_changed(env, repo):
    """User decision 2026-12-28: the figure comes from the tables, so a change of the tables brings a new one and it is
    committed with the SRS; a figure the agent drew itself is no document of this step."""
    from test_interface_figure import FEATURES, srs
    h, cfg, store, wf, runner, rid = env
    tmp = Path(repo).parent / "srs_src.md"
    commit_on(repo, TARGET, "docs/SRS.md", srs(tmp).read_text(encoding="utf-8"), "srs")
    changed = {**FEATURES, "输出管理": [("PIN_NEW", "PWM_output", "输出管理", "HW 加热丝"), *FEATURES["输出管理"][1:]]}

    def edit(wd):
        result = doc_edit(wd)
        srs(wd / "docs" / "SRS.md", changed)
        (wd / "docs" / "own.vsdx").write_text("x", encoding="utf-8")
        return result
    req = approve_and(wf, store, rid, runner, edit)
    out = req["outputs"]["doc_update"]
    assert req["status"] == "develop", req["block_reason"]
    assert out["srs_check"]["left"] == [] and out["warnings"] == ["已撤销文档以外的改动：docs/own.vsdx"]
    names = sh(Path(req["worktree"]), "-c", "core.quotepath=false", "show", "--name-only", "--format=", "HEAD")
    assert "docs/srs_images/功能间接口图.png" in names and "docs/srs_images/功能间接口图.vsdx" in names
    assert "srs_images/功能间接口图.png" in (Path(req["worktree"]) / "docs" / "SRS.md").read_text(encoding="utf-8")


def test_doc_update_without_changes_warns(env):
    h, cfg, store, wf, runner, rid = env
    req = approve_and(wf, store, rid, runner, lambda wd: DOC_RESULT)
    assert req["status"] == "develop"
    assert req["outputs"]["doc_update"]["warnings"] == ["文档没有任何改动（docs/SRS.md、docs/SAD.md）"]


# ------------------------------------------------------------------ 4c: develop
DEV_RESULT = {"summary": "button 增加长按检测", "changes": [{"file": "src/button/button.c", "description": "长按计数"}],
              "must_fix": [{"item": "MUSTFIX-FOR-B", "status": "done", "note": "已处理"}],
              "self_build": {"ran": True, "passed": True, "note": "无警告"}, "build_env_problem": {"is_env_problem": False, "reason": ""},
              "deviations": [], "review_answers": []}


def code_edit(wd, text="int button(void) { return 2; }\n", touch_docs=False):
    (wd / "src" / "button" / "button.c").write_text(text, encoding="utf-8")
    if touch_docs:
        (wd / "docs" / "SAD.md").write_text("# SAD rewritten by develop\n", encoding="utf-8")
    return DEV_RESULT


def to_develop(wf, store, rid, runner):
    approve_and(wf, store, rid, runner, lambda wd: doc_edit(wd))       # ends in develop
    assert store.load(rid)["status"] == "develop"


def test_develop_prompt_policy_and_commit(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd, touch_docs=True)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "code_review", req["block_reason"]
    call = runner.calls[-1]
    assert call["step"] == "develop" and call["workdir"] == Path(req["worktree"])
    assert "Bash(echo ok)" in call["policy"].allowed_tools and "Bash(echo ok *)" in call["policy"].allowed_tools
    assert "方案乙" in call["prompt"] and "MUSTFIX-FOR-B" in call["prompt"] and "返工" not in call["prompt"]
    assert "`echo ok`" in call["rules"] and "docs" in call["rules"]
    out = req["outputs"]["develop"]
    assert out["changed_files"] == ["src/button/button.c"]
    assert out["warnings"] == ["已撤销对文档的改动：docs/SAD.md"]
    wt = Path(req["worktree"])
    assert sh(wt, "show", "--name-only", "--format=", "HEAD").split() == ["src/button/button.c"]
    assert "rewritten" not in (wt / "docs" / "SAD.md").read_text(encoding="utf-8")


def test_develop_rework_after_build_failure_gets_compiler_output(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["projects"]["demo"]["build"]["command"] = BUILD                 # fails on SYNTAX_ERROR in src/*.c
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd, "SYNTAX_ERROR\n")
    wf.tick(); wf.tick(); wf.tick()                                      # develop, code_review, build_check fails
    req = store.load(rid)
    assert req["status"] == "develop" and req["feedback"]["from"] == "build_check"
    runner.results["develop"] = lambda wd: code_edit(wd)
    wf.tick()
    pr = runner.calls[-1]["prompt"]
    assert "第 1 次返工：编译门禁失败" in pr and "error in" in pr
    assert str(h.root) not in pr and h.root.as_posix() not in pr       # the log path is not handed over
    assert store.load(rid)["status"] == "code_review"


def conflict_setup(env, repo, resolve):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd)
    wf.tick(); wf.tick(); wf.tick()                                      # develop, code_review, build_check
    req = store.load(rid)
    req["status"] = "merging"; store.save(req)                           # skip unit_verify (4d) for this test
    commit_on(repo, TARGET, "src/button/button.c", "int button(void) { return 3; }\n", "other dev")
    wf.tick()
    assert store.load(rid)["status"] == "develop"
    runner.results["develop"] = resolve
    wf.tick()
    return h, store, runner, rid


def test_develop_resolves_conflict_after_orchestrator_merges_target(env, repo):
    def resolve(wd):
        text = (wd / "src" / "button" / "button.c").read_text(encoding="utf-8")
        assert "<<<<<<<" in text                                         # the orchestrator merged before calling
        return code_edit(wd, "int button(void) { return 23; }\n")
    h, store, runner, rid = conflict_setup(env, repo, resolve)
    req = store.load(rid)
    assert req["status"] == "code_review", req["block_reason"]
    pr = runner.calls[-1]["prompt"]
    assert "合并开发分支时有冲突" in pr and "`src/button/button.c`" in pr
    assert req["runs"][-1]["conflict_files"] == ["src/button/button.c"]
    wt = Path(req["worktree"])
    parents = sh(wt, "rev-list", "--parents", "-n1", "HEAD").split()[1:]
    assert len(parents) == 2 and parents[1] == gitops.rev(repo, TARGET)  # a real merge commit of the target
    assert gitops.is_ancestor(wt, TARGET, "HEAD")


def test_develop_leaving_conflict_markers_blocks(env, repo):
    h, store, runner, rid = conflict_setup(env, repo, lambda wd: DEV_RESULT)   # agent changes nothing
    req = store.load(rid)
    assert req["status"] == "blocked" and "冲突标记" in req["block_reason"]


# ------------------------------------------------------------------ 4d: unit_verify
def uv_edit(wd, module="button", failed=0, branch=1.0, gaps=(), deviation=(), stray=False, files=True, swdd="docs/swdd"):
    import json as _json
    (wd / swdd / module).mkdir(parents=True, exist_ok=True)
    (wd / swdd / module / f"demo_{module}_Software_Detailed_Design_Document_EN.md").write_text("# SWDD\n", encoding="utf-8")
    d = wd / UT / module
    (d / "test").mkdir(parents=True, exist_ok=True)
    (d / "test" / f"test_{module}.c").write_text("/* tests */\n", encoding="utf-8")
    (d / "build").mkdir(exist_ok=True)
    (d / "build" / "junk.o").write_text("obj", encoding="utf-8")            # must never be committed
    (wd / "cscope.out").write_text("db", encoding="utf-8")                  # must never be committed
    (d / "ut_spec.json").write_text(_json.dumps({"coverage_targets": {"statement": 1.0, "branch": 1.0}}), encoding="utf-8")
    if files:
        (d / "coverage.json").write_text(_json.dumps({"statement": 1.0, "branch": branch, "executed": 6, "passed": 6 - failed,
                                                      "failed": failed}), encoding="utf-8")
        (d / "static.json").write_text(_json.dumps({"misra_ok": True, "cyclomatic_ok": True}), encoding="utf-8")
    if stray:
        (wd / "src" / "button" / "button.c").write_text("fixed by verifier\n", encoding="utf-8")
    ok = bool(failed == 0 and not deviation and (branch >= 1.0 or gaps))
    return {"summary": "button 单元验证", "modules": [{
        "module": module, "swdd_path": f"docs/swdd/{module}/x.md", "swdd_changes": "新增", "cases": 3, "executed": 6,
        "passed": 6 - failed, "failed": failed, "statement": 1.0, "branch": branch, "misra_mandatory": 0, "ccn_ok": True,
        "coverage_gaps": list(gaps), "defects": [], "defaults_used": ["asil"]}],
        "design_deviation": list(deviation), "notes": [], "passed": ok, "defect_report": "" if ok else "AGENT-DEFECT-REPORT"}


def to_unit_verify(wf, store, rid, runner):
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd)
    wf.tick(); wf.tick(); wf.tick()                         # develop, code_review, build_check
    req = store.load(rid)
    assert req["status"] == "unit_verify" and req["changed_modules"] == ["button"], req["block_reason"]


def test_unit_verify_pass_commits_swdd_and_tests_only(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, stray=True)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["block_reason"]
    call = runner.calls[-1]
    assert call["agent"] == "agent2" and call["policy"].codex_sandbox == "workspace-write"
    pr = call["prompt"]
    assert "`button`：源码 `src/button/`" in pr and "swdd-generator" in pr and "非交互模式" in pr
    assert "不需要（跳过 swuv 第 7 步）" in pr and "方案乙" in pr and str(h.root) not in pr
    assert "`docs/swdd/`" in call["rules"] and f"`{UT}/`" in call["rules"]
    wt = Path(req["worktree"])
    files = sorted(sh(wt, "show", "--name-only", "--format=", "HEAD").split())
    assert files == sorted(["docs/swdd/button/demo_button_Software_Detailed_Design_Document_EN.md",
                            f"{UT}/button/coverage.json", f"{UT}/button/static.json",
                            f"{UT}/button/test/test_button.c", f"{UT}/button/ut_spec.json"])
    assert "fixed by verifier" not in (wt / "src" / "button" / "button.c").read_text(encoding="utf-8")
    assert req["outputs"]["unit_verify"]["warnings"][0].startswith("已撤销")


@pytest.mark.parametrize("folders_filled", [True, False])
def test_unit_verify_failing_tests_go_back_to_develop_with_report(env, repo, folders_filled):
    h, cfg, store, wf, runner, rid = env
    if not folders_filled:                # left empty on the 项目信息 page: the defaults are protected just the same
        cfg["projects"]["demo"]["docs"]["swdd_dir"] = ""
        cfg["projects"]["demo"]["unit_test"] = {"root": "", "deliverables": False}
    swdd = "docs/swdd" if folders_filled else projects.DEFAULT_SWDD_DIR      # aspice/swe.3 since 2026-12-23
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, failed=2, swdd=swdd)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["unit_verify_fail"] == 1
    assert "2 个测试失败" in req["defect_report"] and "AGENT-DEFECT-REPORT" in req["defect_report"]
    wt = Path(req["worktree"])
    # the failed verification's SWDD and tests are committed, not left lying around for develop to pick up
    assert sh(wt, "log", "-1", "--format=%s") == f"[{rid}][unit_verify] 单元验证未通过（第 1 次）"
    assert not gitops.is_dirty(wt)

    def dev_touching_tests(wd):
        (wd / UT / "button" / "test" / "test_button.c").write_text("/* weakened */\n", encoding="utf-8")
        (wd / swdd / "button" / "extra.md").write_text("x", encoding="utf-8")
        return code_edit(wd, "int button(void) { return 7; }\n")
    runner.results["develop"] = dev_touching_tests
    wf.tick()
    pr = runner.calls[-1]["prompt"]
    assert "第 1 次返工：单元验证失败" in pr and "2 个测试失败" in pr
    assert "weakened" not in (wt / UT / "button" / "test" / "test_button.c").read_text(encoding="utf-8")
    assert sh(wt, "show", "--name-only", "--format=", "HEAD").split() == ["src/button/button.c"]


def test_unit_verify_trusts_files_over_agent_and_checks_deviation(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)

    def lying(wd):                                       # agent says pass, but coverage.json shows a failure
        r = uv_edit(wd, failed=1)
        r["passed"], r["defect_report"] = True, ""
        return r
    runner.results["unit_verify"] = lying
    wf.tick()
    assert store.load(rid)["status"] == "develop"
    runner.results["develop"] = lambda wd: code_edit(wd)
    wf.tick(); wf.tick(); wf.tick()                      # develop, code_review (nothing changed), build_check
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, deviation=["SAD 说 X，代码是 Y"])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and "SAD 说 X，代码是 Y" in req["design_deviation"]
    assert req["counters"]["unit_verify_fail"] == 2


def test_unit_verify_branch_gap_accepted_only_when_explained(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, branch=0.9, gaps=["a || b 短路，b 的假分支不可达"])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["block_reason"]


def test_unit_verify_without_result_files_blocks(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd, files=False)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "blocked" and "static.json" in req["block_reason"]
    assert req["counters"]["unit_verify_fail"] == 0


def test_unit_verify_skipped_when_no_module_changed(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)

    def main_only(wd):
        (wd / "src" / "main.c").write_text("int main(void) { return 1; }\n", encoding="utf-8")
        return DEV_RESULT
    runner.results["develop"] = main_only
    for _ in range(4):                                   # develop, code_review, build_check, unit_verify (skipped)
        wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging" and req["outputs"]["unit_verify"]["skipped"] is True
    assert runner.calls[-1]["step"] == "code_review"     # no agent call for unit_verify


def test_review_guidance_when_human_picks_the_non_recommended_proposal():
    """Found in step 5: the reviewer's comments must reach develop even if it recommended the other proposal."""
    req = {"reviews": {
        "by_agent1": {"recommend": "A", "must_fix": ["FIX-FOR-A"], "comments": "A 好\n方案 B 的命名 ISSUE-OF-B"},
        "by_agent2": {"recommend": "B", "must_fix": ["FIX-FOR-B"], "comments": "B 的评审意见"}}}
    g = AgentSteps._review_guidance(req, "B")
    assert "FIX-FOR-B（agent2 的评审）" in g and "FIX-FOR-A" not in g
    assert "agent1 的评审推荐的是方案 A" in g and "ISSUE-OF-B" in g
    assert AgentSteps._review_guidance({"reviews": {}}, "A") == "（无）"


def test_doc_update_reports_departures_from_the_proposal(env):
    """Step 5 lesson: the SAD may legitimately depart from the approved proposal; the human must see where."""
    h, cfg, store, wf, runner, rid = env
    req = approve_and(wf, store, rid, runner,
                      lambda wd: {**doc_edit(wd), "proposal_deviations": ["方案说不加宏，SAD 加了 EXT_WDG_TIMEOUT_MS：落实评审的编译期检查"]})
    assert req["status"] == "develop"
    note = req["history"][-1]["note"]
    assert "文档与选定方案有 1 处不同" in note and "EXT_WDG_TIMEOUT_MS" in note


def test_unit_verify_prompt_makes_sad_the_authority(env, repo):
    """Step 5 lesson: code matching the SAD but not the proposal text is not a design deviation."""
    h, cfg, store, wf, runner, rid = env
    to_unit_verify(wf, store, rid, runner)
    runner.results["unit_verify"] = lambda wd: uv_edit(wd)
    wf.tick()
    pr = runner.calls[-1]["prompt"]
    assert "以 SAD 为准" in pr and "唯一依据" in pr and "`notes`" in pr


def test_design_snapshot_removed_after_approval(env, repo):
    """Step 5 lesson: the read-only design snapshot used to linger after approval."""
    h, cfg, store, wf, runner, rid = env
    to_approval(wf)
    snap = runner.calls[0]["workdir"]
    assert snap.exists()
    wf.approve(rid, "A")
    assert not snap.exists()
    assert not [w for w in gitops.worktrees(repo) if Path(w["worktree"]).name.startswith(gitops.SNAPSHOT_PREFIX)]


def test_company_id_and_asil_reach_doc_update_unit_verify_and_merge(env, repo):
    """需求工作台: the company requirement ID is the trace ID in SRS/SAD and in the merge commit; ASIL drives swuv."""
    h, cfg, store, wf, runner, rid = env
    req = store.load(rid)
    req["source_req_id"], req["attributes"] = "OXY-SW-K1-LongPress-F-00012", {"asil": "ASIL B"}
    store.save(req)
    runner.results.update({"doc_update": lambda wd: doc_edit(wd), "develop": lambda wd: code_edit(wd),
                           "unit_verify": lambda wd: uv_edit(wd)})
    to_approval(wf)
    wf.approve(rid, "A")
    to_approval(wf)
    assert store.load(rid)["status"] == "pending_acceptance", store.load(rid)["block_reason"]
    prompts = {c["step"]: c["prompt"] for c in runner.calls}
    assert "统一写作 `OXY-SW-K1-LongPress-F-00012`" in prompts["doc_update"]
    assert "- 需求ID：OXY-SW-K1-LongPress-F-00012" in prompts["design_a"]
    assert "ASIL 等级：ASIL B" in prompts["unit_verify"]
    assert sh(repo, "log", "-1", "--format=%s", TARGET) == f"[{rid}][OXY-SW-K1-LongPress-F-00012] 长按 2 秒熄灭 LED"
