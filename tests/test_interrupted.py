"""Why a task stopped is said on its page (user request 2026-12-30: "out of quota" has to be seen there), and a .doc
template is converted by the task, not while the submit button is waited for."""
from pathlib import Path

import pytest

from orchestrator import agents, progress, stats, webdata
from orchestrator import design as dz
from orchestrator.agents import AgentResult
from tests.test_agents import env, run, spec  # noqa: F401  (env is a fixture)
from tests.test_design import FakeScripts, make_task, run_all
from tests.test_design import env as design_env  # noqa: F401

OLD = "软件架构设计（SAD）生成失败：process_error claude reported success: You've hit your 5-hour limit · resets 6:40pm (Asia/Taipei)"


@pytest.mark.parametrize("said, when", [
    ("You've hit your 5-hour limit · resets 6:40pm (Asia/Taipei)", "，18:40 恢复"),
    ("You've hit your weekly limit · resets Jan 3, 12am (Asia/Taipei)", "，Jan 3, 00:00 恢复"),
    ("You've hit your usage limit. Upgrade to Pro or try again in 3 hours 20 minutes.", "，3 小时 20 分钟后恢复"),
    ("You've hit your usage limit. Try again later.", "")])
def test_when_the_limit_is_over(said, when):
    text = agents.fail_text(AgentResult(ok=False, error_kind=agents.QUOTA, error=said))
    assert text.startswith(agents.QUOTA_TEXT + when + "。") and "任务在这里中断" in text and said in text


def test_a_reason_recorded_before_is_put_in_words_and_others_are_kept():
    assert agents.interrupted(OLD) and "18:40 恢复" in agents.reason_text(OLD)
    assert agents.reason_short(OLD, 24) == "用量已到上限，18:40 恢复"
    other = "模型检查没有通过：rate limit 参数缺失"
    assert not agents.interrupted(other) and agents.reason_text(other) == other and agents.reason_short(other, 4) == other[:4]


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize("mode, words, times", [("quota", "用量已到上限", 1), ("crash", "异常结束", 2)])
def test_the_reason_is_a_line_of_the_activity(cli, mode, words, times, tmp_path, env):  # noqa: F811
    """The run that hit the limit was shown as finished: `结束（success）`."""
    env(FAKE_MODE=mode)
    got = []
    run(cli, tmp_path, on_event=lambda a, e: got.append(progress.describe("agent1", e)))
    lines = [x for x in got if x and "失败：" in x]
    assert len(lines) == times and words in lines[0] and not [x for x in got if x and " 结束（" in x]
    assert ("马上再试一次" in lines[0]) == (times == 2) and "马上再试" not in lines[-1]
    row = webdata.parse_activity([f"    10:00:00 {lines[-1]}"], {})[-1]
    assert row["verb"] == "失败" and words in row["target"]


def test_the_statistics_count_it_as_the_limit():
    msg = agents.fail_text(AgentResult(ok=False, error_kind=agents.QUOTA, error="You've hit your 5-hour limit"), "恢复任务")
    req = {"runs": [{"step": "develop", "outcome": "agent_error", "message": msg, "ended_at": "2026-12-30T10:00:00+08:00"}]}
    assert stats._block_reason(req, "develop", "2026-12-30T10:00:01+08:00", "") == "额度用完"
    assert "点「重试」" not in msg and "额度恢复后恢复任务" in msg


def test_the_limit_during_the_automatic_check_is_said_with_the_document():
    task = {"runs": [{"step": "gen_sad", "ok": True}, {"step": "gen_sad", "fix": 1, "ok": False, "why": "用量已到上限"}]}
    assert dz.fix_failure(task) == {"stopped": "用量已到上限"}
    assert dz.fix_failure({"runs": task["runs"][:1]}) == {} == dz.fix_failure({"runs": []})


def test_the_task_checks_its_template_before_the_agent_starts(design_env, tmp_path):  # noqa: F811
    h, root, store, flow, _ = design_env
    said, asked, calls, runner = [], [], [], flow.runner
    flow.runner = lambda *a, **kw: calls.append(a) or runner(*a, **kw)

    class Forms(FakeScripts):
        bad = ["缺少章节：引言"]

        def check_form(self, doc, path):
            asked.append((doc, Path(path).name, len(calls)))
            return self.bad
    flow.scripts, flow.on_event = Forms(), lambda who, e: said.append(progress.describe(who, e))
    task = make_task(store, root, kind="srs", word=True)
    old = tmp_path / "旧模板.doc"
    old.write_bytes(b"old word " + str(tmp_path).encode())
    task["inputs"]["srs_template"] = {"paths": [old.as_posix()]}
    store.save(task)
    flow.confirm(task["id"], {})                                              # not looked at here: queued at once
    assert store.load(task["id"])["status"] == "queued" and not asked
    run_all(flow)
    t = store.load(task["id"])
    assert t["status"] == "failed" and t["failed_step"] == "gen_srs" and asked == [("srs", "旧模板.doc", 0)] and not calls
    assert "缺少章节：引言" in t["fail_reason"] and "修改配置" in t["fail_reason"]
    assert any("先用 Word 转换" in x for x in said) and any("任务停止：" in x for x in said)
    Forms.bad = []
    flow.retry(task["id"])
    run_all(flow)
    assert calls and store.load(task["id"])["status"] in ("review", "done")


def test_the_copy_of_a_template_in_the_worktree_is_not_converted_again(tmp_path):
    a, b = tmp_path / "a" / "模板.doc", tmp_path / "b" / "模板.doc"
    for p in (a, b):
        p.parent.mkdir()
        p.write_bytes(b"form " + str(tmp_path).encode())
    assert dz._form_cache(str(a)) == dz._form_cache(str(b)) and dz.unconverted(str(b))
    b.write_bytes(b"another")
    assert dz._form_cache(str(a)) != dz._form_cache(str(b))
