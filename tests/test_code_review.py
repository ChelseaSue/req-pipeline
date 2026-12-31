"""代码评审 (user request 2026-12-31): every development task's code is reviewed before it is built; an integration's merged
code is reviewed in place of its unit tests. What the change brought in sends it back, the rest is only listed."""
import json
from pathlib import Path

import pytest

from orchestrator import agents, code_review, gitops, integrate as iz, models
from orchestrator.agents import AgentResult, AgentSpec, StepPolicy, spec_from_config
from orchestrator.fake import FakeIntegrateScripts, fake_integrate_runner
from orchestrator.machine import ActionError
from orchestrator.web_review import verdict_chip
from tests.test_gitops import TARGET, commit_on, repo, sh  # noqa: F401  (fixture reuse)
from tests.test_integrate import env as integ, git, new_task, run_until, write  # noqa: F401
from tests.test_steps import DEV_RESULT, code_edit, env, to_develop  # noqa: F401

C1, C2, C3 = (f"int button(void) {{ return {n}; }}\n" for n in (11, 12, 13))


def found(*severities):
    return {"summary": f"看了改动，提出 {len(severities)} 条", "findings": [
        {"file": "src/button/button.c", "line": i, "severity": s, "summary": f"问题{i}-{s}", "scenario": f"条件{i}",
         "suggestion": f"建议{i}"} for i, s in enumerate(severities, 1)]}


def answers(text=None, status="fixed", note="加了边界判断"):
    def run(wd):
        if text:
            code_edit(wd, text)
        return {**DEV_RESULT, "review_answers": [{"id": "R1", "status": status, "note": note}]}
    return run


def reviews(runner):
    return [c for c in runner.calls if c["step"] == "code_review"]


# ------------------------------------------------------------------ development
def test_a_problem_the_change_brought_in_goes_back_and_the_answer_reaches_the_next_review(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    runner.results.update(develop=lambda wd: code_edit(wd, C1), code_review=lambda wd: found("nit", "must_fix"))
    wf.tick(); wf.tick()                                                 # develop, code_review
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["review_fail"] == 1
    out = req["outputs"]["code_review"]
    assert [(f["id"], f["severity"]) for f in out["findings"]] == [("R1", "must_fix"), ("R2", "nit")] and not out["passed"]
    runner.results.update(develop=answers(C2), code_review=lambda wd: found("pre_existing", "nit"))
    wf.tick()
    said = runner.calls[-1]["prompt"]
    assert "问题2-must_fix" in said and "条件2" in said and "问题1-nit" not in said and "review_answers" in said
    wf.tick()
    req = store.load(rid)                                                # older problems and small advice do not send it back
    assert req["status"] == "build_check" and req["counters"]["review_fail"] == 0
    again = reviews(runner)[-1]["prompt"]
    assert "问题2-must_fix" in again and "已修改。加了边界判断" in again
    assert "另有 2 条" in req["history"][-1]["note"]


def test_the_review_reads_only_the_code_of_this_task_and_its_own_changes_are_undone(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)                                    # its doc_update changed SRS and SAD
    runner.results["develop"] = lambda wd: code_edit(wd, C1)

    def careless(wd):
        code_edit(wd, "broken\n"); (wd / "review.txt").write_text("x", encoding="utf-8")
        return found()
    runner.results["code_review"] = careless
    wf.tick(); wf.tick()
    call, req = reviews(runner)[0], store.load(rid)
    wt = Path(req["worktree"])
    base = gitops.merge_base(wt, TARGET)
    assert call["prompt"].startswith(f"/code-review medium {base[:12]}..HEAD -- src/button/button.c\n")
    assert call["agent"] == "agent1" and call["effort"] == "medium" and call["rules"] is None or call["rules"] == ""
    assert "Edit" in call["policy"].disallowed_tools and call["policy"].codex_sandbox == "read-only"
    assert (wt / "src/button/button.c").read_text(encoding="utf-8") == C1 and not (wt / "review.txt").exists()
    assert "review.txt" in req["outputs"]["code_review"]["warnings"][0]


def test_the_fourth_time_stops_and_a_person_goes_on_or_lets_it_go(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    n = iter(range(100))
    runner.results.update(develop=lambda wd: code_edit(wd, f"int a{next(n)};\n"), code_review=lambda wd: found("must_fix"))
    while store.load(rid)["status"] != "blocked":
        wf.tick()
    req = store.load(rid)
    assert len(reviews(runner)) == 4 and "问题1-must_fix" in req["block_reason"] and "恢复到「编码」" in req["block_reason"]
    wf.resume(rid, "develop", "按 SRS 的边界改")                           # with a comment: the agent goes on
    while store.load(rid)["status"] != "develop":
        wf.tick()
    wf.tick()
    assert "按 SRS 的边界改" in runner.calls[-1]["prompt"]
    while store.load(rid)["status"] != "blocked":
        wf.tick()
    before = len(reviews(runner))
    wf.resume(rid, "build_check", "量程由硬件保证")
    while store.load(rid)["status"] in ("new", "build_check"):
        wf.tick()
    req = store.load(rid)
    assert req["status"] == "unit_verify" and len(reviews(runner)) == before
    assert req["outputs"]["code_review"]["waived"] == "量程由硬件保证" and req["artifacts"]["reviewed"]["by"] == "human"
    assert verdict_chip(req["outputs"]["code_review"]) == ("人工放行", "amber")


def test_code_that_was_passed_is_not_reviewed_again_and_later_only_what_is_new(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd, C1)
    wf.tick(); wf.tick()
    first = store.load(rid)["artifacts"]["reviewed"]["commit"]

    def back(status="develop"):
        req = store.load(rid); req["status"] = status; store.save(req)
    back(); runner.results["develop"] = lambda wd: DEV_RESULT            # sent back later, nothing changed
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["status"] == "build_check" and len(reviews(runner)) == 1 and "不重复评审" in req["history"][-1]["note"]
    assert req["outputs"]["code_review"]["level"] == "medium"             # the result that counts stays on the page

    def add(wd):
        (wd / "src/button/extra.c").write_text("int e;\n", encoding="utf-8")
        return DEV_RESULT
    back(); runner.results["develop"] = add
    wf.tick(); wf.tick()
    head = reviews(runner)[-1]["prompt"].splitlines()[0]
    assert head == f"/code-review medium {first[:12]}..HEAD -- src/button/extra.c"
    # the development branch was merged in: this change meets other people's code, all of it is reviewed
    commit_on(repo, TARGET, "src/led/other.c", "int o;\n", "other dev")
    wt = Path(store.load(rid)["worktree"])
    sh(wt, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-edit", TARGET)
    back("code_review"); wf.tick()
    head = reviews(runner)[-1]["prompt"].splitlines()[0]
    assert "button.c" in head and "extra.c" in head and "other.c" not in head


def test_a_false_alarm_is_answered_and_reviewed_once_more_without_a_change(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    runner.results.update(develop=lambda wd: code_edit(wd, C1), code_review=lambda wd: found("must_fix"))
    wf.tick(); wf.tick()
    runner.results.update(develop=answers(None, "not_a_bug", "调用方已限幅"), code_review=lambda wd: found())
    wf.tick()
    assert "没有改代码，已回答评审的问题" in store.load(rid)["history"][-1]["note"]
    wf.tick()
    assert "不是问题。调用方已限幅" in reviews(runner)[-1]["prompt"] and store.load(rid)["status"] == "build_check"


def test_not_reviewed_when_switched_off_or_without_code_and_an_old_task_goes_on(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    req = store.load(rid); req["counters"].pop("review_fail"); store.save(req)            # created before the step
    runner.results["develop"] = lambda wd: DEV_RESULT
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["status"] == "build_check" and not reviews(runner) and "没有改动代码" in req["history"][-1]["note"]
    req["status"] = "develop"; store.save(req)
    cfg["models"] = {"agents": {}, "stages": {"dev.code_review": {"agent": "off"}}}
    runner.results["develop"] = lambda wd: code_edit(wd, C1)
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["status"] == "build_check" and not reviews(runner) and "不评审" in req["history"][-1]["note"]
    assert verdict_chip(req["outputs"]["code_review"])[0] == "未评审"


def test_without_a_build_command_the_review_comes_before_the_build_setup(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_develop(wf, store, rid, runner)
    cfg["projects"]["demo"]["build"] = {}
    runner.results["develop"] = lambda wd: code_edit(wd, C1)
    wf.tick(); wf.tick()
    assert reviews(runner) and store.load(rid)["status"] == "build_setup"


# ------------------------------------------------------------------ who and how thorough
@pytest.mark.parametrize("level", code_review.LEVELS)
def test_the_level_reaches_either_cli(level):
    claude, codex = AgentSpec(cli="claude", effort=level), AgentSpec(cli="codex", effort=level)
    prompt, rules = code_review.request(claude, "a" * 40, ["src/a.c"], context="C", focus="F")
    assert prompt.startswith(f"/code-review {level} {'a' * 12}..HEAD -- src/a.c\n") and "只读" in prompt and not rules
    prompt, rules = code_review.request(codex, "a" * 40, ["src/a.c"], context="C", focus="F")
    assert not prompt.startswith("/") and code_review.DEPTH[level] in prompt and rules
    assert "ultra" not in code_review.LEVELS and "persistent" not in code_review.LEVELS


def test_agent2_reviews_when_chosen(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["models"] = {"agents": {}, "stages": {"dev.code_review": {"agent": "agent2"}}}
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd, C1)
    wf.tick(); wf.tick()
    call, req = reviews(runner)[0], store.load(rid)
    assert (call["agent"], call["cli"]) == ("agent2", "codex") and not call["prompt"].startswith("/")
    assert req["runs"][-1]["executor"] == "agent2" and req["outputs"]["code_review"]["agent"] == "agent2"


def test_the_result_of_a_command_in_a_session_of_its_own_is_read():
    """Lesson 168: /code-review runs in a forked session; the outer `result` has no structured output."""
    evt = {"type": "assistant", "message": {"content": [{"type": "text", "text": "x"},
                                                        {"type": "tool_use", "name": "StructuredOutput", "input": found()}]}}
    assert agents._structured(evt) == [found()] and agents._structured({"message": {"content": "text"}}) == []


# ------------------------------------------------------------------ integration
def integrating(e, results, fix=None, **kw):
    seen = {"steps": [], "prompts": []}
    results = list(results)

    def runner(agent, spec, prompt, **k):
        step = Path(k["log_base"]).name.split(".")[0]
        seen["steps"].append(step); seen["prompts"].append((step, prompt))
        if step == "code_review" and results:
            data = results.pop(0)
            return AgentResult(ok=True, data=data, attempts=1, duration_s=0.1, logs=[])
        if step == "fixing" and fix:
            return AgentResult(ok=True, data=fix(Path(k["workdir"])), attempts=1, duration_s=0.1, logs=[])
        return fake_integrate_runner(agent, spec, prompt, **k)
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts(**kw))
    return flow, seen


def fixed(status="fixed", note="两边都保留"):
    return {"summary": "已处理", "cause": "", "changes": [], "needs_human": "", "notes": "", "components": [], "retest": False,
            "review_answers": [{"id": "R1", "status": status, "note": note}]}


def test_merged_code_is_reviewed_in_place_of_the_unit_tests_and_the_documents_say_so(integ):
    e = integ
    flow, seen = integrating(e, [])
    t = new_task(e, deliver=False)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm" and "unit_verify" not in seen["steps"]
    tos = [x["to"] for x in t["history"]]
    assert tos.index("build_check") < tos.index("code_review") < tos.index("gen_it")
    prompt = next(p for s, p in seen["prompts"] if s == "code_review")
    assert prompt.startswith(f"/code-review medium {t['work']['start'][:12]}..HEAD -- src/button\n")
    assert "featA" in prompt and "解决了冲突" in prompt
    info = json.loads(Path(t["results"]["docs"]["info"]).read_text(encoding="utf-8"))
    assert info["unit_tests"]["done"] is False and info["unit_tests"]["modules"] == ["button"] and info["code_review"]["passed"]
    note = Path(t["results"]["docs"]["files"][0]).read_text(encoding="utf-8")
    assert "单元测试：用代码评审代替" in note and "button" in note and "单元测试通过" not in note
    assert flow._release_ut(t) == {}                                      # swit leaves it to a person


def test_nothing_new_after_the_merge_needs_no_review(integ):
    e = integ
    flow, seen = integrating(e, [])
    t = new_task(e, branches=("featA",))
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm" and "code_review" not in seen["steps"]
    assert "不需要评审" in t["results"]["review"]["note"]


def test_a_failed_review_is_fixed_built_and_reviewed_with_the_answers(integ):
    e = integ

    def fix(wd):
        with open(wd / "src/button/button.c", "a", encoding="utf-8") as f:
            f.write("int fixed;\n")
        return fixed()
    flow, seen = integrating(e, [found("must_fix", "nit"), found()], fix)
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"
    assert [r["passed"] for r in t["results"]["review"]["rounds"]] == [False, True]
    assert t["results"]["fixes"][0]["kind"] == "code_review" and "code_review" not in t["work"]["fix_counts"]
    fixing = next(p for s, p in seen["prompts"] if s == "fixing")
    assert "问题1-must_fix" in fixing and "问题2-nit" not in fixing and code_review.FIX_RULE in fixing
    assert "已修改。两边都保留" in [p for s, p in seen["prompts"] if s == "code_review"][1]
    assert sum(1 for r in t["runs"] if r["step"] == "build_check") >= 2


def test_a_false_alarm_in_an_integration_is_reviewed_again_not_stopped(integ):
    e = integ
    flow, seen = integrating(e, [found("must_fix"), found()], lambda wd: fixed("not_a_bug", "调用方已限幅"))
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm" and t["results"]["review"]["rounds"][-1]["passed"]
    assert "不是问题。调用方已限幅" in [p for s, p in seen["prompts"] if s == "code_review"][1]


@pytest.mark.parametrize("comment", ["", "按 featA 的时序改"])
def test_the_fourth_failed_review_waits_for_a_person(integ, comment):
    e = integ
    flow, seen = integrating(e, [found("must_fix")] * 4, lambda wd: fixed("deferred", "不确定"))
    t = new_task(e, deliver=False)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "blocked" and "已经自动修改 3 次" in t["block_reason"] and "问题1-must_fix" in t["block_reason"]
    n = seen["steps"].count("code_review")
    flow.resume(t["id"], comment)
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"
    note = Path(t["results"]["docs"]["files"][0]).read_text(encoding="utf-8")
    if comment:                                                           # the agent goes on with it, then a new review
        assert comment in [p for s, p in seen["prompts"] if s == "fixing"][-1]
        assert seen["steps"].count("code_review") == n + 1 and "人工放行" not in note
    else:                                                                 # let go: said in the release note
        assert seen["steps"].count("code_review") == n and "人工放行" in note and "问题1-must_fix" in note


def test_what_a_person_changed_by_hand_is_reviewed(integ):
    e = integ
    flow, seen = integrating(e, [found("must_fix")] * 4, lambda wd: fixed("deferred", "不确定"))
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    wt = Path(t["work"]["worktree"])
    write(wt / "src/button/button.c", "int by_hand;\n")
    n = seen["steps"].count("code_review")
    flow.resume(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm" and seen["steps"].count("code_review") == n + 1
    assert git(wt, "show", "HEAD:src/button/button.c") == "int by_hand;"


def test_a_file_outside_every_module_is_reviewed_when_the_integration_wrote_it(integ):
    e = integ

    def fix(wd):
        write(wd / "config/board.h", "#define X 1\n"); write(wd / "notes.md", "x\n")
        return fixed()
    flow, seen = integrating(e, [], fix, build_codes=[1, 0])
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"
    assert t["results"]["review"]["rounds"][0]["paths"] == ["src/button", "config/board.h"]


def test_a_task_that_stopped_at_the_unit_tests_goes_on_with_the_review(integ):
    e = integ
    flow, seen = integrating(e, [])
    t = new_task(e)
    flow.submit(t["id"])
    while flow.store.load(t["id"])["status"] != "code_review":
        flow.tick()
    p = flow.store.path(t["id"])
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw.update(status="failed", failed_step="unit_verify", fail_reason="x")
    raw["results"]["unit"] = {"rounds": [{"modules": ["button"], "problems": [], "summary": "旧结果"}]}
    p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    flow.retry(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm" and "code_review" in seen["steps"]
    assert iz.unit_info({"results": {"unit": {"rounds": [1]}}}) == {"rounds": [1]}       # an older task's result is shown as it was


def test_skipping_the_integration_test_too_is_said_plainly(integ):
    e = integ
    flow, _ = integrating(e, [])
    t = new_task(e, deliver=False)
    t["settings"]["skip_it"] = True; e["store"].save(t)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert iz.NOT_RUN_AT_ALL in Path(t["results"]["docs"]["files"][0]).read_text(encoding="utf-8")
