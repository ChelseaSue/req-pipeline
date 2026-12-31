"""Which agent runs a stage is chosen on the page 模型设置, for every stage of every board (user request 2026-12-31)."""
import pytest

from orchestrator import models, quota, report
from tests.test_design import env as design, make_task, run_all as run_design  # noqa: F401  (fixture reuse)
from tests.test_gitops import repo  # noqa: F401
from tests.test_integrate import env as integ, new_task, run_until  # noqa: F401
from tests.test_steps import code_edit, env, to_approval, to_develop  # noqa: F401
from tests.test_verify import env as verify, it_task, run_all as run_verify, ut_task  # noqa: F401

TWO = {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}
OTHER = {"agent1": "agent2", "agent2": "agent1"}


def swapped(board):
    """Every stage of the board given to the other agent."""
    return {"agents": {}, "stages": {s.key: {"agent": OTHER[s.agent]} for s in models.BOARDS[board][1]}}


def seen(flow):
    """The flow's runner, noting (step, agent, cli) of every call."""
    calls, inner = [], flow.runner

    def run(agent, spec, prompt, **kw):
        calls.append((kw["log_base"].name.split(".")[0], agent, spec.cli))
        return inner(agent, spec, prompt, **kw)
    flow.runner = run
    return calls


def check(board, calls, runs, steps):
    want = {s.key.split(".")[1]: OTHER[s.agent] for s in models.BOARDS[board][1]}
    assert {c[0] for c in calls} >= steps
    assert all((agent, cli) == (want[step], TWO[want[step]]["cli"]) for step, agent, cli in calls), calls
    assert runs and all((r.get("agent") or r.get("executor")) == want[r["step"]] for r in runs if r["step"] in want), runs


def test_a_design_task(design):
    h, root, store, flow, _ = design
    flow.cfg.update(agents=TWO, models=swapped("design"))
    calls = seen(flow)
    t = make_task(store, root)
    flow.confirm(t["id"], {"hara": {"choice": "na", "text": ""}})
    run_design(flow, accept=False)
    flow.feedback(t["id"], "补充一条")
    run_design(flow)
    t = store.load(t["id"])
    assert t["status"] == "done", t.get("fail_reason")
    check("design", calls, t["runs"], {"gen_srs", "gen_sad", "revise"})


def test_the_verification_tasks(verify):
    h, root, store, flow = verify
    flow.cfg = {**flow.cfg, "agents": TWO, "models": swapped("verify")}
    calls = seen(flow)
    ids = [ut_task(h, store, root)["id"], it_task(store, root)["id"]]
    for i in ids:
        flow.submit(i)
    run_verify(flow)
    check("verify", calls, [r for i in ids for r in store.load(i)["runs"]], {"gen_ut", "gen_it"})


def test_an_integration(integ):
    flow = integ["flow"]
    flow.cfg.update(agents=TWO, models=swapped("integrate"))
    calls = seen(flow)
    iid = new_task(integ)["id"]
    flow.submit(iid)
    t = run_until(flow, iid)
    assert t["status"] == "pending_confirm", t.get("fail_reason") or t.get("block_reason")
    check("integrate", calls, t["runs"], {"resolving", "code_review", "gen_it", "gen_docs"})
    assert t["results"]["review"]["rounds"][-1]["agent"] == "agent2"


def test_a_development_task(env, repo):
    h, cfg, store, wf, runner, rid = env
    cfg["models"] = swapped("dev")
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = lambda wd: code_edit(wd, "int button(void) { return 11; }\n")
    wf.tick(); wf.tick()
    req = store.load(rid)
    assert req["status"] == "build_check"
    calls = [(c["step"], c["agent"], c["cli"]) for c in runner.calls]
    check("dev", calls, req["runs"], {"design_a", "design_b", "review_a", "review_b", "doc_update", "develop", "code_review"})
    said = next(c["prompt"] for c in runner.calls if c["step"] == "develop")
    assert "（agent1 的评审）" in said                       # the second review, its author named


@pytest.mark.parametrize("agent1, shown", [("Claude Code", ("Codex", "Claude Code")),
                                           ("Codex", ("Codex（评审 1）", "Codex（评审 2）"))])         # both agents on one CLI
def test_the_approval_names_who_really_reviewed(env, repo, agent1, shown):
    h, cfg, store, wf, runner, rid = env
    cfg["models"] = {"agents": {}, "stages": {"dev.review_a": {"agent": "agent2"}, "dev.review_b": {"agent": "agent1"}}}
    to_approval(wf)
    req = store.load(rid)
    assert [req["reviews"][k]["agent"] for k in ("by_agent1", "by_agent2")] == ["agent2", "agent1"]
    assert tuple(report.reviewer_names(req, {"agent1": agent1, "agent2": "Codex"}).values()) == shown
    text = "\n".join(report.review_lines(req))
    assert all(f"{n} 评审：推荐" in text for n in report.reviewer_names(req).values())


def test_a_review_from_before_is_named_as_it_was():
    req = {"reviews": {"by_agent1": {"recommend": "A"}, "by_agent2": {"recommend": "B"}}}
    assert report.reviewer_names(req) == {"agent1": "agent1", "agent2": "agent2"}


def test_a_task_waits_for_the_limit_of_the_agent_it_was_given_to():
    cfg = {"agents": TWO, "models": {"stages": {"design.gen_sad": {"agent": "agent2"}, "verify.gen_ut": {"agent": "agent1"}}}}
    held = lambda cli, **t: bool(quota.held_by(t, cfg, {cli: {"cli": cli}}))
    assert held("codex", id="DS-001", kind="sad") and not held("claude", id="DS-001", kind="sad")
    assert held("claude", id="UT-001", kind="ut") and not held("codex", id="UT-001", kind="ut")
