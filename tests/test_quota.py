"""The account's limit in the middle of a task (user request 2026-12-30): the task is paused, says when the limit is over,
goes on by itself from where it stopped, and never moves to the next stage with half a step done."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from orchestrator import agents, projects, quota, stats
from orchestrator import design as dz
from orchestrator import integrate as iz
from orchestrator.agents import QUOTA, AgentResult
from orchestrator.fake import fake_verify_runner
from orchestrator.machine import Outcome
from orchestrator.scheduler import Scheduler
from tests import test_design, test_integrate, test_steps, test_verify
from tests.test_agents import env as cli_env, run as run_cli, spec as fake_cli  # noqa: F401
from tests.test_gitops import repo  # noqa: F401
from tests.test_machine import make, new_req, store  # noqa: F401

design_env, verify_env, steps_env, integrate_env = (pytest.fixture(name=n)(getattr(m.env, "__wrapped__", m.env)) for n, m in (
    ("design_env", test_design), ("verify_env", test_verify), ("steps_env", test_steps), ("integrate_env", test_integrate)))
NOW = datetime(2026, 12, 30, 15, 0).astimezone()


def limit(session="s1", hours=2.0):
    """What run_agent returns when the account's limit ends the run."""
    return AgentResult(ok=False, attempts=1, duration_s=1.0, logs=[], error_kind=QUOTA, session_id=session,
                       error="You've hit your 5-hour limit", reset_at=(datetime.now() + timedelta(hours=hours)).timestamp())


class Limited:
    """A runner whose calls with these numbers (from 1) hit the limit; the others go to `inner`."""

    def __init__(self, inner, *at, match=lambda kw: True):
        self.inner, self.at, self.match, self.calls, self.n = inner, at, match, [], 0

    def __call__(self, agent, spec, prompt, **kw):
        self.n += self.match(kw)
        hit = self.match(kw) and self.n in self.at
        self.calls.append({"prompt": prompt, "resume": kw.pop("resume", None), "log": Path(kw["log_base"]).name, "hit": hit})
        return limit() if hit else self.inner(agent, spec, prompt, **kw)


def due(flow, tid):
    """The time the limit is over has come."""
    t = flow.store.load(tid)
    t["pause"]["resume_at"] = (datetime.now().astimezone() - timedelta(seconds=1)).isoformat()
    flow.store.save(t)


# ------------------------------------------------------------------ when, and going on in the same session
@pytest.mark.parametrize("said, when", [
    ("resets 6:40pm", (12, 30, 18, 40)), ("resets 2pm", (12, 31, 14, 0)), ("resets Jan 3, 12am", (1, 3, 0, 0)),
    ("try again in 3 hours 20 minutes.", (12, 30, 18, 20)), ("try again at 6:40 PM.", (12, 30, 18, 40)), ("Try again later.", None)])
def test_the_time_is_read_from_the_words(said, when):
    at = agents.reset_time("You've hit your limit · " + said, NOW)
    assert (at and (at.month, at.day, at.hour, at.minute)) == when


def test_how_the_time_is_written():
    assert [agents.when_text(NOW + timedelta(hours=h), NOW) for h in (3, 24, 100)] == ["18:00", "明天 15:00", "01-03 19:00"]
    p = quota.paused_until(AgentResult(ok=False, error="x", cli="codex"), "develop", NOW)           # not said: tried again
    assert p["at"] == "" and quota.when(p, NOW) == "没有给出恢复时间，15:30 再试" and p["cli"] == "codex"
    over = AgentResult(ok=False, error="x", reset_at=(NOW - timedelta(minutes=1)).timestamp())
    assert quota.when(quota.paused_until(over, "develop", NOW), NOW) == "没有给出恢复时间，15:05 再试"


def test_claude_says_when_the_limit_is_over(tmp_path, cli_env):  # noqa: F811
    at = int((datetime.now() + timedelta(hours=1)).timestamp())
    cli_env(FAKE_MODE="quota", FAKE_RESET=at)
    res = run_cli("claude", tmp_path)
    assert res.error_kind == QUOTA and res.reset_at == at and "恢复" in agents.short_fail(res)


ANY = {"type": "object"}


@pytest.mark.parametrize("cli, sid", [("claude", "fake-session"), ("codex", "fake-thread")])
def test_the_session_that_was_cut_off_goes_on(cli, sid, tmp_path, cli_env):  # noqa: F811
    spec = fake_cli(cli)
    cli_env(FAKE_MODE="quota", FAKE_DATA='{"resumed": ""}')

    def call():
        return quota.call(tmp_path, "T", "gen", agents.run_agent, "a", spec, "原来的提示", workdir=tmp_path, timeout_s=30,
                          schema=ANY, log_base=tmp_path / "T" / "gen", retries=0)
    assert call().error_kind == QUOTA
    assert json.loads((tmp_path / "T" / quota.FILE).read_text(encoding="utf-8"))["calls"]["gen"]["session"] == sid
    cli_env(FAKE_MODE="ok")
    assert call().data == {"resumed": sid, "again": True}
    # asked again after that (another call of the step hit the limit): the result is kept, nothing runs
    cli_env(FAKE_MODE="crash")
    res = call()
    assert res.ok and res.replayed and res.data["resumed"] == sid


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_session_that_is_gone_is_asked_in_full_and_told_that_part_is_done(cli, tmp_path, cli_env):  # noqa: F811
    cli_env(FAKE_GONE="1", FAKE_DATA='{"ok": true, "resumed": ""}')
    said = []
    res = agents.run_agent("a", fake_cli(cli), "提示", workdir=tmp_path, timeout_s=30, schema=ANY, log_base=tmp_path / "s",
                           retries=0, resume="old", on_event=lambda a, e: said.append(e.get("text", "")))
    assert res.ok and res.data["again"] is True and any("没能接上" in x for x in said)


# ------------------------------------------------------------------ design
def sad_task(design_env, **kw):
    h, root, st, flow, scripts = design_env
    task = test_design.make_task(st, root, kind="sad", word=True)
    task["inputs"]["srs"] = {"paths": [str(root / "系统需求/SYS-001 系统功能需求.docx")]}
    st.save(task)
    flow.confirm(task["id"], {})
    return task["id"]


def test_a_design_task_pauses_and_goes_on_from_the_same_step(design_env):
    h, root, st, flow, scripts = design_env
    said = []
    flow.on_event = lambda who, e: said.append(e.get("text", ""))
    flow.runner = run = Limited(flow.runner, 1)
    did = sad_task(design_env)
    test_design.run_all(flow, accept=False)
    t = st.load(did)
    assert t["status"] == "paused" and t["pause"]["step"] == "gen_sad" and t["pause"]["cli"] == "claude"
    assert "用量已到上限" in t["history"][-1]["note"] and "恢复" in t["history"][-1]["note"] and any("暂停在" in x for x in said)
    assert not any(c[1].startswith("build_") for c in scripts.calls)          # 校验与输出 did not start
    sched = Scheduler(make_wf(h), flow)
    assert sched.tick() is None and 0 < sched.next_auto_approve_s() < 3 * 3600 and "自动继续" in sched.waiting_for()
    other = sad_task(design_env)                                              # needs the same account: waits as well
    assert sched.tick() is None and st.load(other)["status"] == "queued"
    due(flow, did)
    assert "自动继续" in sched.tick()
    q = st.load(did)
    assert q["status"] == "queued" and q["resume_to"] == "gen_sad" and "pause" not in q
    sched.tick()
    assert st.load(did)["status"] == "gen_sad"                               # before the other one
    sched.tick()
    assert run.calls[1]["resume"] == "s1" and run.calls[1]["log"] == "gen_sad.2"
    assert st.load(did)["status"] == "export"
    assert "接着做" in next(x["note"] for x in reversed(st.load(did)["history"]) if x["to"] == "gen_sad")


def make_wf(h):
    from orchestrator.fake import FakeExecutor
    from orchestrator.machine import Workflow
    from orchestrator.store import Store
    return Workflow(Store(h.requirements, h.events), FakeExecutor())


def test_the_limit_during_the_automatic_check_does_not_go_on_to_the_next_stage(design_env):
    """This is what the user saw: the correction round was cut off and the task went on to 校验与输出."""
    h, root, st, flow, scripts = design_env
    left = ["缺少模板章节「网络安全设计」"]
    test_design.sad_checks(flow, scripts, left)
    fix = lambda kw: kw["schema"] is dz.srs_check.FIX_SCHEMA
    flow.runner = run = Limited(flow.runner, 1, match=fix)
    did = sad_task(design_env)
    test_design.run_all(flow, accept=False)
    t = st.load(did)
    assert t["status"] == "paused" and t["pause"]["step"] == "gen_sad" and len(run.calls) == 2
    flow.go_on(did)
    test_design.run_all(flow, accept=False)
    t = st.load(did)
    assert t["status"] == "review" and [c["resume"] for c in run.calls] == [None, None, "s1"]   # the document not again
    assert [(r.get("fix"), r["ok"]) for r in t["runs"]] == [(None, True), (1, False), (1, True)]
    assert t["results"]["sad"]["autofix"]["left"] == [] and "stopped" not in t["results"]["sad"]["autofix"]


def test_a_changed_configuration_starts_over(design_env):
    h, root, st, flow, _ = design_env
    flow.runner = run = Limited(flow.runner, 1)
    did = sad_task(design_env)
    test_design.run_all(flow, accept=False)
    flow.update_draft(did, title="改过")
    flow.confirm(did, {})
    test_design.run_all(flow, accept=False)
    assert run.calls[1]["resume"] is None and agents.PARTLY_DONE not in run.calls[1]["prompt"]
    assert st.load(did)["status"] == "review" and not quota.waits(st.load(did))


def test_a_paused_task_can_be_cancelled_and_pauses_again_when_the_limit_is_still_there(design_env):
    h, root, st, flow, _ = design_env
    flow.runner = run = Limited(flow.runner, 1, 2)
    did = sad_task(design_env)
    test_design.run_all(flow, accept=False)
    flow.go_on(did)
    test_design.run_all(flow, accept=False)
    assert st.load(did)["status"] == "paused" and run.calls[1]["resume"] == "s1"
    flow.cancel(did)
    assert st.load(did)["status"] == "cancelled" and quota.limits(st.all()) == {}
    with pytest.raises(dz.ActionError):
        flow.go_on(did)


# ------------------------------------------------------------------ verification, integration
def test_a_unit_test_goes_on_with_the_module_it_stopped_in(verify_env):
    h, root, st, flow = verify_env
    flow.runner = run = Limited(fake_verify_runner, 2)
    t = test_verify.ut_task(h, st, root, modules=("Diag", "Power"))
    flow.submit(t["id"])
    test_verify.run_all(flow)
    t = st.load(t["id"])
    assert t["status"] == "paused" and list(t["results"]["modules"]) == ["Diag"]
    flow.go_on(t["id"])
    test_verify.run_all(flow)
    t = st.load(t["id"])
    assert t["status"] == "done" and [(r["module"], r["ok"]) for r in t["runs"]] == [("Diag", True), ("Power", False), ("Power", True)]
    assert [c["resume"] for c in run.calls] == [None, None, "s1"]


def test_changing_documents_in_an_integration_goes_on_with_the_first_backup(integrate_env, monkeypatch):
    e = integrate_env
    srs = test_integrate.write(e["repo"] / "docs/SRS.md", "# SRS\n")
    e["cfg"]["projects"]["fw"]["docs"] = {"srs": "docs/SRS.md"}
    left = ["甲"]
    monkeypatch.setattr(iz.srs_check, "findings", lambda p, before: (list(left) if before == "# SRS\n" else ["旧稿不对"], ""))
    monkeypatch.setattr(iz.srs_check, "draw", lambda p, before: "")
    PASS = test_integrate.PASS
    inner, _ = test_integrate._runner(e, [], [{**PASS, "SYS-1": ("fail", "需求写错了")}, PASS])

    def runner(agent, spec, prompt, **kw):
        if kw["schema"] is not iz.srs_check.FIX_SCHEMA:
            return inner(agent, spec, prompt, **kw)
        left.clear()
        return AgentResult(ok=True, attempts=1, logs=[], data={"summary": "", "changes": ["改"], "not_done": []})
    run = Limited(runner, 1, match=lambda kw: kw["schema"] is iz.srs_check.FIX_SCHEMA)
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=run, scripts=test_integrate.FakeIntegrateScripts())
    t = test_integrate.led_task(e)
    flow.submit(t["id"])
    stops = (*test_integrate.REVIEW_STOPS, "paused")
    test_integrate.run_until(flow, t["id"], stops=stops)
    flow.review_it(t["id"], {"P1": {"strategy": "srs", "note": "超时改为 500 ms"}})
    t = test_integrate.run_until(flow, t["id"], stops=stops)
    assert t["status"] == "paused" and t["pause"]["step"] == "doc_fix" and "doc_fixes" not in t["results"]
    flow.go_on(t["id"])
    t = test_integrate.run_until(flow, t["id"], stops=stops)
    fix = t["results"]["doc_fixes"]
    assert len(fix) == 1 and fix[0]["warnings"] == [] and list(fix[0]["docs"]) == ["srs"]
    assert (Path(fix[0]["backup"]) / "SRS.md").read_text(encoding="utf-8") == "# SRS\n" != Path(srs).read_text(encoding="utf-8")
    assert [c["resume"] for c in run.calls if c["resume"]] == ["s1"]


def test_a_conflict_that_is_not_solved_stops_after_three_tries(integrate_env):
    """The tries were counted on a copy that was thrown away: the same conflict was given to the agent for ever."""
    e = integrate_env
    n = []

    def runner(agent, spec, prompt, **kw):
        n.append(1)
        return AgentResult(ok=True, attempts=1, logs=[], data={"summary": "", "files": [], "needs_human": "", "notes": ""})
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=Limited(runner, 2), scripts=e["scripts"])
    t = test_integrate.new_task(e)
    flow.submit(t["id"])
    t = test_integrate.run_until(flow, t["id"], stops=("paused", "blocked"))
    assert t["status"] == "paused"
    flow.go_on(t["id"])
    t = test_integrate.run_until(flow, t["id"], stops=("paused", "blocked"))
    assert t["status"] == "blocked" and len(n) == iz.MAX_FIX                 # the pause did not cost a try


# ------------------------------------------------------------------ development
def test_a_development_step_goes_on_and_keeps_what_was_written(steps_env, repo):  # noqa: F811
    h, cfg, st, wf, runner, rid = steps_env
    seen = []

    test_steps.approve_and(wf, st, rid, runner, test_steps.doc_edit)

    def call(agent, spec, prompt, **kw):
        seen.append((Path(kw["log_base"]).name, kw.pop("resume", None), (Path(kw["workdir"]) / "src/button/button.c").read_text(encoding="utf-8")))
        if len(seen) == 1:
            (Path(kw["workdir"]) / "src/button/button.c").write_text("int half;\n", encoding="utf-8")
            return limit()
        return runner(agent, spec, prompt, **kw)
    wf.ex.agent_steps.runner = call
    runner.results["develop"] = test_steps.code_edit
    sched = Scheduler(wf)
    sched.tick()
    r = st.load(rid)
    assert r["status"] == "paused" and r["paused_from"] == "develop" and r["pause"]["cli"] == "claude"
    assert r["runs"][-1]["outcome"] == "quota" and "用量已到上限" in r["runs"][-1]["message"]
    assert [(x["kind"], x["reason"]) for x in stats.interruptions(r)][-1] == ("阻塞", "额度用完")
    assert sched.tick() is None and sched.next_auto_approve_s() > 0
    due(wf, rid)
    assert "自动继续" in sched.tick() and st.load(rid)["resume_to"] == "develop"
    sched.tick()
    sched.tick()
    assert seen[1][1:] == ("s1", "int half;\n") and st.load(rid)["status"] == "build_check"


def test_a_check_round_of_the_document_update_pauses_too(steps_env, repo, monkeypatch):  # noqa: F811
    h, cfg, st, wf, runner, rid = steps_env
    from orchestrator import steps
    left = ["甲"]
    monkeypatch.setattr(steps.srs_check, "findings", lambda p, before: (list(left), ""))
    monkeypatch.setattr(steps.srs_check, "draw", lambda p, before: "")
    runner.results["doc_update_fix"] = limit()
    r = test_steps.approve_and(wf, st, rid, runner, test_steps.doc_edit)
    assert r["status"] == "paused" and r["paused_from"] == "doc_update"
    n = len([c for c in runner.calls if c["step"] == "doc_update"])

    def fix(agent, spec, prompt, **kw):
        assert kw.pop("resume") == "s1"
        left.clear()
        return AgentResult(ok=True, attempts=1, logs=[], data={"summary": "", "changes": ["改"], "not_done": []})
    wf.ex.agent_steps.runner = lambda a, s, p, **kw: fix(a, s, p, **kw) if "_fix" in Path(kw["log_base"]).name else runner(a, s, p, **kw)
    wf.continue_(rid)
    wf.tick()
    wf.tick()
    r = st.load(rid)
    assert r["status"] == "develop" and r["outputs"]["doc_update"]["srs_check"]["left"] == []
    assert len([c for c in runner.calls if c["step"] == "doc_update"]) == n               # the update itself not again


def test_information_changed_during_the_pause_waits_for_the_person_and_starts_over(store):  # noqa: F811
    wf, ex = make(store, {"design_b": [Outcome("quota", quota.paused_until(limit(), "design_b"), "用量已到上限")]})
    rid = new_req(store)
    for _ in range(3):
        wf.tick()
    r = store.load(rid)
    assert r["status"] == "paused" and quota.waits(r)
    wf.edit(rid, {"description": "改过"})
    assert quota.waits(store.load(rid)) is None and wf.go_on_due() is None
    assert wf.continue_(rid) is True
    r = store.load(rid)
    assert r["status"] == "new" and not r.get("resume_to") and "go_on" not in r and "pause" not in r


def test_only_what_needs_the_same_account_waits(design_env):
    cfg = {"agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}}
    reached = {"claude": {"cli": "claude"}}
    held = lambda **t: bool(quota.held_by(t, cfg, reached))
    assert held(id="DS-001", kind="sad") and not held(id="DS-001", kind="sad", resume_to="export")
    assert not held(id="UT-001", kind="ut") and not held(id="IN-001") and held(id="IN-001", resume_to="fixing")
    assert held(id="REQ-001") and not held(id="REQ-001", resume_to="design_b") and not held(id="REQ-001", go_on=True)


# ------------------------------------------------------------------ 修改配置
def test_the_configuration_page_gets_the_files_of_the_project_folder(tmp_path):
    """After the task started its inputs are the copies in its worktree: shown on 修改配置 they hid a later change and were
    gone once the task was cancelled."""
    repo_, wt = tmp_path / "fw", tmp_path / "wt" / "DS-001"
    a = (repo_ / "docs/SRS.md").as_posix()
    outside = (tmp_path / "模板.docx").as_posix()
    for p in (Path(a), wt / "docs/SRS.md", Path(outside)):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    inputs = {"srs": {"paths": [a], "source": "项目信息"}, "sad_template": {"paths": [outside]}, "skip": {"choice": "none"},
              "map": {"paths": [(repo_ / "Debug/a.map").as_posix()]}}
    task = {"inputs": projects.into_worktree(inputs, repo_, wt), "work": {"worktree": wt.as_posix()}}
    assert task["inputs"]["srs"]["paths"][0] != a
    assert projects.page_inputs(task, {"repo": str(repo_)}) == inputs
    assert projects.page_inputs(None, {"repo": str(repo_)}) == {} and projects.page_inputs({"inputs": inputs}, None) == inputs
