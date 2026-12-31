"""模型设置 (user request 2026-12-27): model and effort per stage, read from what the installed CLIs offer."""
import sys
from pathlib import Path

import pytest
import yaml

from orchestrator import config, design, integrate, machine, models, verify
from orchestrator.agents import AgentResult, spec_from_config

FAKE = Path(__file__).with_name("fake_model_cli.py").as_posix()


def cfg(claude="2.1.358", saved=None):
    return {"agents": {"agent1": {"cli": "claude", "model": "claude-opus-5-5", "effort": "high",
                                  "command": [sys.executable, FAKE, "claude", claude]},
                       "agent2": {"cli": "codex", "command": [sys.executable, FAKE, "codex", "0.180.0"]}},
            "models": saved or {"agents": {}, "stages": {}}}


def test_every_agent_step_of_every_board_is_a_stage_run_by_the_same_agent():
    """A step added to a board must show up on the page."""
    want = {**{f"dev.{s}": a for s, a in machine.AGENT_STEPS.items()},
            **{f"design.{s}": "agent1" for s in design.AGENT_STEPS},
            **{f"integrate.{s}": a for s, a in integrate.AGENT_STEPS.items()},
            **{f"verify.{s}": "agent2" for s in verify.AUTO if s != "export"}}
    assert {k: s.agent for k, s in models.STAGES.items()} == want
    assert {k: models.agent_for(cfg(), k) for k in models.STAGES} == want                     # nothing chosen
    assert all(models.agent_for(cfg(), k) is None for k in ("dev.build_check", "dev.merging", "design.export", "verify.export",
                                                            "integrate.merging", "integrate.release_build"))
    alone = {"agents": {"agent1": {"cli": "claude"}}}
    assert {models.agent_for(alone, k) for k in models.STAGES} == {"agent1"}                   # the only one there is


def test_who_runs_a_stage_is_saved_with_its_model_and_only_a_development_review_can_be_left_out(tmp_path):
    """User request 2026-12-31: every stage can be given to either agent."""
    h = config.Home(tmp_path)
    models.save(h, {"agents": {}, "stages": {
        "dev.develop": {"agent": "agent2"}, "dev.unit_verify": {"agent": "agent1", "cli": "claude", "effort": "max"},
        "dev.code_review": {"agent": "off"}, "integrate.code_review": {"agent": "off"}, "dev.design_a": {"agent": "agent7"},
        "design.gen_sad": {"agent": "agent2", "cli": "codex", "model": "gpt-5.6-sol"}}})
    c = cfg(saved=models.load(h.models))
    who = lambda k: models.agent_for(c, k)
    assert (who("dev.develop"), who("dev.unit_verify"), who("design.gen_sad")) == ("agent2", "agent1", "agent2")
    assert who("dev.code_review") is None and who("integrate.code_review") == "agent1" and who("dev.design_a") == "agent1"
    spec = lambda k: (lambda s: (s.cli, s.model, s.effort))(spec_from_config(c, who(k), k))
    assert spec("dev.develop") == ("codex", "gpt-6.3-astra", "high")                          # that agent's defaults
    assert spec("dev.unit_verify") == ("claude", "claude-opus-5-5", "max")
    cats = {a: models.catalog(c, a) for a in ("agent1", "agent2")}
    hint = next(x for x in models.newer_models(c, cats) if x.old == "gpt-5.6-sol")
    assert hint.agent == "agent2" and hint.where == ["stages.design.gen_sad"]                 # looked up in its own list
    new = models.replace_model(c["models"], "codex", hint, cats)
    assert new["stages"]["design.gen_sad"] == {"agent": "agent2", "cli": "codex", "model": hint.new}


@pytest.mark.parametrize("a, b, said", [("dev.design_a", "dev.design_b", "「设计方案 A」和「设计方案 B」"),
                                        ("dev.review_a", "dev.review_b", "「方案评审 1」和「方案评审 2」")])
def test_the_two_proposals_and_the_two_reviews_need_different_agents(tmp_path, a, b, said):
    """User rule 2026-12-31: otherwise it cannot be saved."""
    c = cfg()
    cats = {x: models.catalog(c, x) for x in ("agent1", "agent2")}
    one = {"agents": {}, "stages": {a: {"agent": "agent2", "cli": "codex", "effort": "low"}, "dev.develop": {"agent": "agent2"}}}
    assert [x for x in models.problems(one, c, cats) if said in x and "不同的 agent" in x]
    swap = {"agents": {}, "stages": {**one["stages"], b: {"agent": "agent1"}}}
    assert models.problems(swap, c, cats) == []
    assert models.problems({"agents": {}, "stages": {}}, {"agents": {"agent1": c["agents"]["agent1"]}}, {"agent1": cats["agent1"]}) == []
    h = config.Home(tmp_path)
    models.save(h, one)                                                       # by hand, or saved before the rule
    c["models"] = models.load(h.models)
    assert [models.agent_for(c, k) for k in (a, b, "dev.develop")] == ["agent1", "agent2", "agent2"]
    models.save(h, swap)
    c["models"] = models.load(h.models)
    assert [models.agent_for(c, k) for k in (a, b)] == ["agent2", "agent1"]


def test_without_settings_every_stage_runs_as_before():
    c = {"agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex", "effort": "high"}}}
    for key, s in models.STAGES.items():
        spec = spec_from_config(c, s.agent, key)
        if s.agent == "agent1":
            assert (spec.model, spec.effort) == (None, "medium" if models.is_review(key) else None), key
        else:                                   # design and review at High, every kind of testing at Medium (2026-12-18)
            assert (spec.model, spec.effort) == ("gpt-6.3-astra", "high" if key in ("dev.design_b", "dev.review_b") else "medium"), key


def test_the_stage_wins_over_the_default_and_the_page_over_projects_yaml():
    saved = {"agents": {"agent1": {"cli": "claude", "model": "opus"}, "agent2": {"cli": "codex", "effort": "xhigh"}},
             "stages": {"dev.develop": {"cli": "claude", "model": "claude-opus-5-6", "effort": "max"},
                        "verify.gen_ut": {"cli": "codex", "model": "gpt-6.2-sol", "effort": "low"},
                        "dev.doc_update": {"cli": "claude", "effort": models.NO_EFFORT}}}
    c = cfg(saved=saved)
    got = lambda a, k: (spec_from_config(c, a, k).model, spec_from_config(c, a, k).effort)
    assert got("agent1", "dev.develop") == ("claude-opus-5-6", "max") == got("agent1", "develop")
    assert got("agent1", "design.gen_srs") == ("opus", "high")                # the page's model, projects.yaml's effort
    assert got("agent1", "dev.doc_update") == ("opus", None)                  # a model without efforts: no option
    assert got("agent2", "verify.gen_ut") == ("gpt-6.2-sol", "low")
    assert got("agent2", "verify.gen_it") == ("gpt-6.3-astra", "medium")      # testing keeps its own default
    assert got("agent2", "dev.design_b") == ("gpt-6.3-astra", "xhigh")
    assert got("agent2", "integrate.gen_it") == ("gpt-6.3-astra", "medium")
    c["agents"]["agent2"]["step_effort"] = {"unit_verify": "high"}            # projects.yaml names the step for all of them
    assert got("agent2", "verify.gen_it") == ("gpt-6.3-astra", "high") and got("agent2", "verify.gen_ut")[1] == "low"
    c["agents"]["agent2"] = {"cli": "claude"}                                 # chosen for codex: not for claude
    assert got("agent2", "verify.gen_ut") == (None, None)


def test_the_file_is_written_read_and_noticed_by_a_running_loop(tmp_path):
    h = config.Home(tmp_path)
    h.config.write_text("agents: {agent1: {cli: claude}}  # by hand\n", encoding="utf-8")
    c = config.load_config(h.config)
    refresh = config.config_refresher(c, path=h.config)
    assert c["models"] == {"agents": {}, "stages": {}} and refresh() == ""
    models.save(h, {"agents": {"agent1": {"cli": "claude", "model": "opus"}},
                    "stages": {"dev.develop": {"cli": "claude", "effort": "xhigh"}, "dev.design_a": {"cli": "claude"}}})
    assert refresh() and spec_from_config(c, "agent1", "dev.develop").effort == "xhigh"
    assert "dev.design_a" not in yaml.safe_load(h.models.read_text(encoding="utf-8"))["stages"]      # 跟随默认
    assert h.config.read_text(encoding="utf-8").endswith("# by hand\n")


def test_the_choices_come_from_the_clis():
    c1, c2 = models.catalog(cfg(), "agent1"), models.catalog(cfg(), "agent2")
    assert (c1.version, c2.version) == ("2.1.358", "0.180.0") and not c1.error and not c2.error
    assert c1.get("opus").name == "最新 Opus（现在 5.6）" and c1.get("opus").alias
    assert c1.get("claude-opus-5-6").name == "Opus 5.6"        # listed by the CLI only as the alias
    assert c1.get("claude-haiku-4-5-20251001").efforts == [] and "default" not in [m.id for m in c1.models]
    assert "ultra" in c2.get("gpt-6.3-astra").efforts
    assert c2.get("gpt-reserve") is None and c2.get("gpt-5.6-sol").retiring == "gpt-6.2-sol"
    assert models.catalog(cfg("2.1.332"), "agent1").get("opus").resolved == "claude-opus-5-5"
    broken = {"agents": {"agent1": {"cli": "claude", "command": [sys.executable, "-c", "raise SystemExit(3)"]}}}
    assert "不能运行" in models.catalog(broken, "agent1").error


def test_an_effort_the_model_does_not_have_is_refused():
    c = cfg()
    cats = {a: models.catalog(c, a) for a in ("agent1", "agent2")}
    bad = {"agents": {}, "stages": {"dev.develop": {"cli": "claude", "model": "claude-opus-4-6", "effort": "xhigh"},
                                    "dev.review_a": {"cli": "claude", "model": "claude-haiku-4-5-20251001"}}}
    said = models.problems(bad, c, cats)
    assert len(said) == 2 and any("编码" in x and "xhigh" in x for x in said) and any("没有推理深度" in x for x in said)
    bad["stages"]["dev.develop"]["effort"], bad["stages"]["dev.review_a"]["effort"] = "max", models.NO_EFFORT
    assert models.problems(bad, c, cats) == []


def test_newer_and_retiring_models_are_pointed_out_and_replaced_where_they_are_used():
    saved = {"agents": {}, "stages": {"dev.develop": {"cli": "claude", "model": "claude-opus-4-6", "effort": "max"},
                                      "dev.design_a": {"cli": "claude", "model": "opus"},
                                      "verify.gen_ut": {"cli": "codex", "model": "gpt-5.6-sol"}}}
    c = cfg(saved=saved)
    cats = {a: models.catalog(c, a) for a in ("agent1", "agent2")}
    hints = {(h.old, h.new, h.why): h.where for h in models.newer_models(c, cats)}
    assert hints == {("claude-opus-5-5", "claude-opus-5-6", "newer"): ["agents.agent1"],        # from projects.yaml
                     ("claude-opus-4-6", "claude-opus-5-6", "newer"): ["stages.dev.develop"],
                     ("gpt-5.6-sol", "gpt-6.2-sol", "retiring"): ["stages.verify.gen_ut"]}    # the alias follows by itself
    new = saved
    for h in models.newer_models(c, cats):
        new = models.replace_model(new, c["agents"][h.agent]["cli"], h, cats)
    after = {**c, "models": new}
    assert models.newer_models(after, cats) == []
    assert spec_from_config(after, "agent1", "dev.develop").model == "claude-opus-5-6"
    assert spec_from_config(after, "agent1", "dev.develop").effort == "max"
    assert saved["stages"]["dev.develop"]["model"] == "claude-opus-4-6"                        # not changed in place
    assert models.newer_models(cfg("2.1.332"), {"agent1": models.catalog(cfg("2.1.332"), "agent1")}) == []


def test_always_the_newest_follows_the_installed_cli_and_keeps_series_and_effort(tmp_path):
    """User request 2026-12-27: 始终选择最新 sets every model to the newest, also after an upgrade; efforts stay a choice."""
    saved = {"agents": {"agent1": {"cli": "claude", "model": "claude-opus-5-5"}}, "latest": True,
             "stages": {"dev.develop": {"cli": "claude", "model": "claude-opus-4-6", "effort": "max"},
                        "dev.doc_update": {"cli": "claude", "effort": "low"},
                        "dev.design_b": {"cli": "codex", "model": "gpt-6.2-astra", "effort": "ultra"},
                        "verify.gen_ut": {"cli": "codex", "model": "gpt-5.6-sol", "effort": "ultra"}}}
    h = config.Home(tmp_path)
    models.save(h, saved)
    assert models.load(h.models) == saved
    got = lambda c, k: (lambda s: (s.model, s.effort))(spec_from_config(c, models.STAGES[k].agent, k))
    c = cfg(saved=models.load(h.models))
    assert got(c, "design.gen_srs") == ("claude-opus-5-6", "high") and got(c, "dev.develop") == ("claude-opus-5-6", "max")
    assert got(c, "dev.doc_update") == ("claude-opus-5-6", "low")
    assert got(c, "dev.design_b") == ("gpt-6.3-astra", "ultra")               # its own series, not the newest of all
    assert got(c, "verify.gen_ut") == ("gpt-6.2-sol", "max")                  # no ultra there: the nearest it has
    assert got(cfg("2.1.332", saved), "dev.develop")[0] == "claude-opus-5-5"  # same file, older CLI: what that one knows
    broken = cfg(saved=saved)
    broken["agents"]["agent1"]["command"] = [sys.executable, "-c", "raise SystemExit(3)"]
    assert got(broken, "dev.develop") == ("claude-opus-4-6", "max")           # no list: the settings as they are
    cats = {a: models.catalog(c, a) for a in ("agent1", "agent2")}
    assert models.newer_models(c, cats) == [] and models.problems(saved, c, cats) == []
    off = models.stop_following(saved, c, cats)                               # unticked: nothing goes back to an old model
    assert "latest" not in off and "model" not in off["stages"]["dev.doc_update"]
    now = {**c, "models": off}
    assert all(got(now, k) == got(c, k) for k in models.STAGES)


def test_the_newest_of_a_series():
    cat = models.catalog(cfg(), "agent1")
    for old, new in (("opus", "opus"), ("claude-opus-9-9", "claude-opus-9-9"), ("other", "other"), (None, None),
                     ("claude-opus-4-6", "claude-opus-5-6")):
        assert models.newest(cat, old) == new
    m = cat.get("claude-opus-4-6")                                            # low medium high max
    assert [models.fit_effort(m, e) for e in ("xhigh", "max", None, "none")] == ["high", "max", None, "none"]
    assert models.fit_effort(cat.get("claude-haiku-4-5-20251001"), "high") is None


@pytest.mark.parametrize("mid,name", [("claude-opus-5-6", "Opus 5.6"), ("claude-opus-5", "Opus 5"), ("opus", "opus"),
                                      ("claude-haiku-4-5-20251001", "Haiku 4.5"), ("gpt-6.3-astra", "GPT-6.3 Astra"),
                                      ("claude-opus-5-6[1m]", "Opus 5.6"), ("other", "other")])
def test_model_names(mid, name):
    assert models.model_name(mid) == name


def test_a_run_records_the_model_that_ran():
    res = AgentResult(ok=True, model="claude-opus-5-6", effort="high")
    run = {"step": "develop", "agent": "agent1", **models.run_fields(res)}
    assert models.run_text(run, {"agent1": "Claude Code"}) == "Claude Code · Opus 5.6 · high"
    assert models.run_text({"step": "develop", "agent": "agent1"}, {}) == "" and models.run_fields(AgentResult(ok=True)) == {}
    from orchestrator.web_models import used_models
    assert used_models([run, {"step": "build_check"}, {**run, "effort": "max"}], lambda s: s.upper(), {}) == [
        ("DEVELOP", "agent1 · Opus 5.6 · max")]
