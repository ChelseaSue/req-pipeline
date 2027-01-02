"""run_agent tests against tests/fake_cli.py (no real model calls)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from orchestrator.agents import (INVALID_RESULT, PROCESS_ERROR, TIMEOUT, AgentSpec, _extract_json,
                                 run_agent)

FAKE = str(Path(__file__).with_name("fake_cli.py"))
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}


def spec(cli):
    return AgentSpec(cli=cli, command=[sys.executable, FAKE, cli])


@pytest.fixture
def env(monkeypatch):
    def set_(**kw):
        for k, v in kw.items():
            monkeypatch.setenv(k, str(v))
    for k in ("FAKE_MODE", "FAKE_DATA", "FAKE_SLEEP", "FAKE_STATE", "FAKE_CHILD_PID"):
        monkeypatch.delenv(k, raising=False)
    return set_


def run(cli, tmp_path, **kw):
    kw.setdefault("timeout_s", 30)
    return run_agent("agentX", spec(cli), "测试提示词" * 2000, workdir=tmp_path, schema=SCHEMA,
                     log_base=tmp_path / "runs" / "step", **kw)


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_ok(cli, tmp_path, env):
    events = []
    res = run(cli, tmp_path, on_event=lambda a, e: events.append(e))
    assert res.ok and res.data == {"ok": True} and res.attempts == 1
    assert res.session_id in ("fake-session", "fake-thread")
    log = (tmp_path / "runs" / "step.jsonl").read_text(encoding="utf-8")
    assert len(log.splitlines()) >= 3 and events
    assert json.loads((tmp_path / "runs" / "step.result.json").read_text(encoding="utf-8")) == {"ok": True}
    if cli == "claude":   # the whole 20000-char prompt went through stdin
        assert "prompt_len=10000" in log


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_schema_violation_retried_then_fails(cli, tmp_path, env):
    env(FAKE_MODE="badschema")
    res = run(cli, tmp_path)
    assert not res.ok and res.error_kind == INVALID_RESULT and res.attempts == 2
    assert "schema violation" in res.error
    assert (tmp_path / "runs" / "step.try2.jsonl").exists()


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_not_json(cli, tmp_path, env):
    env(FAKE_MODE="notjson")
    res = run(cli, tmp_path, retries=0)
    assert not res.ok and res.error_kind == INVALID_RESULT and res.attempts == 1


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_crash(cli, tmp_path, env):
    env(FAKE_MODE="crash")
    res = run(cli, tmp_path)
    assert not res.ok and res.error_kind == PROCESS_ERROR and res.attempts == 2


def test_flaky_recovers_on_retry(tmp_path, env):
    env(FAKE_MODE="flaky", FAKE_STATE=tmp_path / "state")
    res = run("codex", tmp_path)
    assert res.ok and res.attempts == 2


def _alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                         errors="replace").stdout
    return str(pid) in out


@pytest.mark.skipif(os.name != "nt", reason="uses tasklist")
@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_timeout_kills_tree_and_is_not_retried(cli, tmp_path, env):
    pidfile = tmp_path / "child.pid"
    env(FAKE_MODE="sleep", FAKE_SLEEP=60, FAKE_CHILD_PID=pidfile)
    t0 = time.monotonic()
    res = run(cli, tmp_path, timeout_s=3)
    assert not res.ok and res.error_kind == TIMEOUT and res.attempts == 1
    assert time.monotonic() - t0 < 20
    child = int(pidfile.read_text())
    end = time.monotonic() + 15                      # a busy machine takes a moment to end it; by itself it sleeps 60 s
    while _alive(child) and time.monotonic() < end:
        time.sleep(0.2)
    assert not _alive(child), "grandchild process survived the timeout"


def test_extract_json_variants():
    assert _extract_json('{"a": 1}') == {"a": 1}
    assert _extract_json('结果如下：\n```json\n{"a": 2}\n```') == {"a": 2}
    assert _extract_json('done. {"x": {"y": 3}}') == {"x": {"y": 3}}
    with pytest.raises(ValueError):
        _extract_json("no json here")


def test_extra_env_reaches_agent(tmp_path, env):
    sp = AgentSpec(cli="claude", command=[sys.executable, FAKE, "claude"], env={"HTTPS_PROXY": "http://127.0.0.1:9"})
    res = run_agent("agentX", sp, "x", workdir=tmp_path, schema=SCHEMA, log_base=tmp_path / "runs" / "step", timeout_s=30)
    assert res.ok
    assert "proxy=http://127.0.0.1:9" in (tmp_path / "runs" / "step.jsonl").read_text(encoding="utf-8")


def test_relative_log_base_works_when_cwd_differs(tmp_path, env, monkeypatch):
    monkeypatch.chdir(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    res = run_agent("agentX", spec("codex"), "x", workdir=work, schema=SCHEMA, log_base=Path("runs/rel"), timeout_s=30)
    assert res.ok and (tmp_path / "runs" / "rel.result.json").exists()


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_usage_limit_is_not_retried(cli, tmp_path, env):
    from orchestrator.agents import QUOTA
    env(FAKE_MODE="quota")
    res = run(cli, tmp_path)
    assert not res.ok and res.error_kind == QUOTA and res.attempts == 1 and "usage limit" in res.error


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_unusable_model_is_not_retried(cli, tmp_path, env):
    """BUG-002: an old codex CLI rejected gpt-6.3-astra; retrying cannot help, the step says how to fix it."""
    from orchestrator.agents import MODEL
    from orchestrator.steps import AgentSteps
    env(FAKE_MODE="model")
    res = run(cli, tmp_path)
    assert not res.ok and res.error_kind == MODEL and res.attempts == 1 and "not supported" in res.error
    out = AgentSteps._failed(res, {})
    assert out.kind == "agent_error" and "npm install -g @openai/codex@latest" in out.message


def test_doctor_warns_when_a_cli_is_older_than_the_one_in_its_vs_code_extension(tmp_path, monkeypatch):
    """BUG-002: the installed codex 0.172.0 could not use a model that the extension's newer one listed."""
    from orchestrator import cli_update, doctor
    from orchestrator.config import Home
    monkeypatch.setattr(doctor, "_version", lambda cmd, which_: "1.0")
    monkeypatch.setattr(cli_update, "check", lambda cli, cfg=None: cli_update.Status(
        cli, "newer" if cli == "codex" else "current", "0.172.0", "0.177.4"))
    h = Home(tmp_path)
    h.config.write_text("agents: {agent2: {cli: codex}}", encoding="utf-8")
    items = {i.name: i for i in doctor.check(h)}
    assert items["codex 新版本"].state == doctor.WARN and "0.177.4" in items["codex 新版本"].detail
    assert "模型设置" in items["codex 新版本"].fix and "claude 新版本" not in items


def test_codex_gets_the_image_attachments_with_the_prompt(tmp_path):
    """Lesson 61. Tried with codex-cli 0.177.4: a name with a comma is split into two files."""
    from orchestrator.agents import StepPolicy, _claude_args, _codex_args
    s, policy = AgentSpec(cli="codex"), StepPolicy(images=[".req-attachments/波形 1.png", ".req-attachments/a,b.png"])
    args = _codex_args(s, policy, tmp_path, tmp_path / "s.json", tmp_path / "o.json")
    assert [a for a in args if a.startswith("--image")] == ["--image=.req-attachments/波形 1.png"] and args[-1] == "-"
    schema = tmp_path / "s.json"
    schema.write_text("{}", encoding="utf-8")
    assert not any(a.startswith("--image") for a in _claude_args(AgentSpec(cli="claude"), policy, schema, None))


def test_codex_model_and_effort_come_from_the_config(tmp_path):
    from orchestrator.agents import StepPolicy, _codex_args, spec_from_config
    cfg = {"agents": {"agent2": {"cli": "codex", "model": "gpt-6.2-sol", "effort": "high"}}}
    s = spec_from_config(cfg, "agent2")
    assert (s.model, s.effort) == ("gpt-6.2-sol", "high")
    args = _codex_args(s, StepPolicy(), tmp_path, tmp_path / "s.json", tmp_path / "o.json")
    assert args[args.index("-m") + 1] == "gpt-6.2-sol"
    assert args[args.index("-c") + 1] == 'model_reasoning_effort="high"' and args[-1] == "-"
    plain = _codex_args(spec_from_config({"agents": {"a": {"cli": "codex"}}}, "a"), StepPolicy(), tmp_path,
                        tmp_path / "s.json", tmp_path / "o.json")     # left out: GPT-6.3 Astra High
    assert plain[plain.index("-m") + 1] == "gpt-6.3-astra"
    assert plain[plain.index("-c") + 1] == 'model_reasoning_effort="high"'
    claude = spec_from_config({"agents": {"a": {"cli": "claude"}}}, "a")
    assert (claude.model, claude.effort) == (None, None)                  # Claude keeps its own default


def test_claude_model_and_effort_come_from_the_config(tmp_path):
    """User setting 2026-12-27: agent1 runs a chosen Claude model at High; left out, neither option is passed."""
    from orchestrator.agents import AgentSpec, StepPolicy, _claude_args, spec_from_config
    schema = tmp_path / "s.json"
    schema.write_text("{}", encoding="utf-8")
    s = spec_from_config({"agents": {"agent1": {"cli": "claude", "model": "claude-opus-5-6", "effort": "high"}}},
                         "agent1", "develop")
    args = _claude_args(s, StepPolicy(), schema, None)
    assert args[args.index("--model") + 1] == "claude-opus-5-6" and args[args.index("--effort") + 1] == "high"
    plain = _claude_args(AgentSpec(cli="claude"), StepPolicy(), schema, None)
    assert "--model" not in plain and "--effort" not in plain


def test_codex_runs_unit_verification_at_medium_and_the_rest_at_the_configured_effort():
    """User setting 2026-12-18: design and review at High, SWDD + unit verification at Medium, even when the
    config says `effort: high`; `step_effort` in projects.yaml changes it per step."""
    from orchestrator.agents import spec_from_config
    cfg = {"agents": {"agent2": {"cli": "codex", "effort": "high"}, "plain": {"cli": "codex"}}}
    for agent in ("agent2", "plain"):
        assert {s: spec_from_config(cfg, agent, s).effort for s in ("design_b", "review_b", "unit_verify")} == \
            {"design_b": "high", "review_b": "high", "unit_verify": "medium"}
        assert spec_from_config(cfg, agent).effort == "high"               # no step (smoke test): the agent's effort
    own = {"agents": {"agent2": {"cli": "codex", "effort": "xhigh", "step_effort": {"unit_verify": "low",
                                                                                     "review_b": "high"}}}}
    assert [spec_from_config(own, "agent2", s).effort for s in ("design_b", "review_b", "unit_verify")] == \
        ["xhigh", "high", "low"]
    claude = {"agents": {"agent2": {"cli": "claude", "step_effort": {"unit_verify": "low"}}}}
    assert spec_from_config(claude, "agent2", "unit_verify").effort == "low"  # Claude too, but only what is written
    assert spec_from_config(claude, "agent2", "design_b").effort is None


def test_codex_gets_the_extra_writable_folders(tmp_path):
    """Lesson 109: add_dirs went to claude only, so codex (agent2) could not write outside its workdir, e.g. the
    integration test's <工程>/aspice/swe.5 beside the integration worktree. Tried with codex-cli 0.177.4 (--add-dir)."""
    from orchestrator.agents import StepPolicy, _codex_args
    args = _codex_args(AgentSpec(cli="codex"), StepPolicy(codex_sandbox="workspace-write", add_dirs=["D:/a", "D:/b"]),
                       tmp_path, tmp_path / "s.json", tmp_path / "o.json")
    assert [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"] == ["D:/a", "D:/b"] and args[-1] == "-"
    read_only = _codex_args(AgentSpec(cli="codex"), StepPolicy(add_dirs=["D:/a"]), tmp_path, tmp_path / "s.json",
                            tmp_path / "o.json")
    assert "--add-dir" not in read_only
