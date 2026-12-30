"""Documents that wait for acceptance are in the project folder (user request 2026-12-29), what a task did is shown as
a whole (webdata.task_log), inputs with uncommitted changes are named, and the account's limit is said in words."""
import subprocess
from pathlib import Path

import pytest

from orchestrator import agents, placing, projects, webdata
from orchestrator.design import ActionError
from tests.test_design import run_all
from tests.test_design_project import git, new_task, setup

NA = {"hara": {"choice": "na", "text": ""}}
SRS = "aspice/swe.1/诊断服务_SRS.md"


def in_review(tmp_path, before=None):
    """An SRS task that waits for acceptance; the project folder has the development branch checked out."""
    repo, h, cfg, store, flow, calls = setup(tmp_path, {})
    git(repo, "checkout", "-q", "develop")
    if before:
        before(repo)
    t = new_task(store, cfg, "srs")
    flow.confirm(t["id"], NA)
    run_all(flow, accept=False)
    return repo, store, flow, calls, store.load(t["id"])


def test_the_documents_are_in_the_project_folder_until_accepted_there(tmp_path):
    repo, store, flow, calls, t = in_review(tmp_path)
    tip = git(repo, "rev-parse", "develop")
    assert t["status"] == "review" and placing.is_placed(t), t.get("placed")
    assert (repo / SRS).is_file() and git(repo, "rev-parse", "develop") == tip                    # there, not committed
    assert (repo / "aspice/swe.1").as_posix() in t["history"][-1]["note"]
    assert placing.view(t)["results"]["srs"]["md"] == (repo / SRS).as_posix()                    # what the page shows
    assert not [p for p in (repo / "aspice").rglob("*") if p.name.startswith(".") or ".rendered." in p.name]
    flow.feedback(t["id"], "3.2 节超时改为 500 ms")                                                # changed in the same place
    run_all(flow, accept=False)
    assert "第 1 轮意见：3.2 节超时改为 500 ms" in (repo / SRS).read_text(encoding="utf-8")
    flow.accept(t["id"])
    assert store.load(t["id"])["status"] == "done" and git(repo, "status", "--porcelain") == ""
    assert "500 ms" in git(repo, "show", f"develop:{SRS}")


def test_what_the_person_changed_by_hand_is_kept(tmp_path):
    repo, store, flow, calls, t = in_review(tmp_path)
    md = repo / SRS
    md.write_text(md.read_text(encoding="utf-8") + "\n我手动加的一行\n", encoding="utf-8")
    flow.feedback(t["id"], "删除 4.1 节")
    run_all(flow, accept=False)
    text = md.read_text(encoding="utf-8")
    assert "我手动加的一行" in text and "删除 4.1 节" in text                                       # both
    md.write_text(text + "\n验收前又改\n", encoding="utf-8")
    said = flow.accept(t["id"])
    assert "手动改过的文件" in said and "验收前又改" in git(repo, "show", f"develop:{SRS}")


def test_a_word_file_changed_by_hand_goes_to_the_agent(tmp_path):
    repo, store, flow, calls, t = in_review(tmp_path)
    wt, rel = placing.worktree(t), SRS.replace(".md", ".docx")
    (wt / rel).write_bytes(b"generated")
    t["results"]["srs"]["docx"] = (wt / rel).as_posix()
    store.save(t)
    flow.place_again(t["id"])
    (repo / rel).write_bytes(b"changed in Word")
    flow.feedback(t["id"], "标题改短")
    fb = store.load(t["id"])["feedback"][-1]
    assert "同步到 Markdown" in fb["text"] and Path(fb["files"][0]).read_bytes() == b"changed in Word"


def test_someone_s_own_file_is_not_overwritten_and_the_documents_stay_in_the_worktree(tmp_path):
    def mine(repo):
        (repo / SRS).parent.mkdir(parents=True)
        (repo / SRS).write_text("我自己的\n", encoding="utf-8")
    repo, store, flow, calls, t = in_review(tmp_path, mine)
    assert t["status"] == "review" and "没有覆盖" in t["placed"]["problems"][0] and SRS in t["placed"]["problems"][0]
    assert (repo / SRS).read_text(encoding="utf-8") == "我自己的\n" and placing.view(t) is t
    with pytest.raises(ActionError, match="没有覆盖"):
        flow.accept(t["id"])
    (repo / SRS).unlink()
    assert "已放到项目文件夹" in flow.place_again(t["id"]) and "（假）" in (repo / SRS).read_text(encoding="utf-8")


def test_an_open_file_is_named_and_nothing_is_half_written(tmp_path, monkeypatch):
    repo, store, flow, calls, t = in_review(tmp_path)
    old = (repo / SRS).read_bytes()
    flow.feedback(t["id"], "改一处")
    monkeypatch.setattr(placing, "_locked", lambda p: p.name.endswith(".md"))
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert "请先关闭" in t["placed"]["problems"][0] and (repo / SRS).read_bytes() == old
    monkeypatch.undo()
    flow.accept(t["id"])                                                              # closed: placed, then committed
    assert "改一处" in git(repo, "show", f"develop:{SRS}")


def test_cancelling_takes_the_documents_out_again_but_not_what_the_person_changed(tmp_path):
    repo, store, flow, calls, t = in_review(tmp_path)
    flow.cancel(t["id"])
    assert not (repo / SRS).exists() and not (repo / "aspice").exists() and git(repo, "status", "--porcelain") == ""
    t2 = new_task(store, flow.cfg, "srs")
    flow.confirm(t2["id"], NA)
    run_all(flow, accept=False)
    (repo / SRS).write_text("改过\n", encoding="utf-8")
    assert "保留" in flow.cancel(t2["id"]) and (repo / SRS).read_text(encoding="utf-8") == "改过\n"


def test_inputs_with_uncommitted_changes_are_named(tmp_path):
    repo, h, cfg, store, flow, _ = setup(tmp_path, {"srs": "docs/SRS.md"})
    p = cfg["projects"]["fw"]
    (repo / "docs/SRS.md").write_text("# SRS 改了没提交\n", encoding="utf-8")
    rows = {"srs": {"paths": [(repo / "docs/SRS.md").as_posix()]}, "code": {"paths": [(repo / "src").as_posix()]}}
    assert projects.uncommitted_inputs(rows, p) == []                 # main is checked out: not the project's branch
    git(repo, "stash", "-q")
    git(repo, "checkout", "-q", "develop")
    git(repo, "stash", "pop", "-q")
    assert projects.uncommitted_inputs(rows, p) == ["docs/SRS.md"]
    (repo / "src/ModA/moda.c").write_text("int b;\n", encoding="utf-8")
    (repo / "src/ModA/new.c").write_text("int c;\n", encoding="utf-8")     # not under version control: read as it is
    assert projects.uncommitted_inputs(rows, p) == ["docs/SRS.md", "src/ModA/moda.c"]
    assert projects.uncommitted_inputs({"srs": {"paths": [], "candidates": [(repo / "docs/SRS.md").as_posix()]}}, p) == []


LOG = """14:46:20  DS-003: queued -> gen_sad
    14:46:29 agent1 说明：先加载 skill。
    14:46:30 agent1 Read C:/w/DS-003/aspice/a.md
    14:46:31 agent1 Bash 运行脚本 x.py
15:33:20  DS-003: gen_sad -> export
    15:33:20 工作台 渲染图（41 个），图多时要几分钟
15:38:03  DS-003: export -> review
15:38:15  DS-004: queued -> gen_sad
    15:38:21 agent1 Read D:/w/DS-003/b.md
"""


def test_everything_a_task_did_is_listed_not_only_the_last_actions(tmp_path):
    (tmp_path / "loop-20261229-144607.log").write_text(LOG, encoding="utf-8")
    names = {"agent1": "Claude Code"}
    rows = webdata.task_log(tmp_path, "DS-003", names, running="")
    assert [r.get("head") or r["verb"] for r in rows] == ["gen_sad", "输出", "读取", "运行脚本", "export", "工作台"]
    assert rows[2]["target"] == "a.md"                       # an action that names the task's own folder stays (it once
    assert rows[5]["target"].startswith("渲染图（41 个）")     # started the list anew)
    assert [r.get("head") or r["target"] for r in webdata.task_log(tmp_path, "DS-004", names)] == ["gen_sad", "b.md"]
    (tmp_path / "loop-20261229-160000.log").write_text("    16:00:01 agent1 Read C:/w/c.md\n", encoding="utf-8")
    assert webdata.task_log(tmp_path, "DS-004", names, running="gen_sad")[-1]["target"] == "c.md"     # a loop that went on
    assert len(webdata.task_log(tmp_path, "DS-004", names)) == 2


def test_the_limit_of_the_account_is_recognised_and_said_in_words():
    for text in ("claude reported usage_limit_reached rate_limit_error: x", "You've hit your 5-hour limit · resets 6:40pm (Asia/Taipei)"):
        assert agents._QUOTA_RE.search(text)
    said = agents.fail_text(agents.AgentResult(ok=False, error_kind=agents.QUOTA,
                                               error="You've hit your 5-hour limit · resets 6:40pm (Asia/Taipei)"))
    assert "用量已到上限，18:40 恢复" in said and "重试" in said and "process_error" not in said
    assert agents.fail_text(agents.AgentResult(ok=False, error_kind="timeout", error="x")).startswith("超过本步的时间上限")


def test_documents_already_in_the_folder_can_be_committed(tmp_path):
    """The commit of documents that are already in the folder is refused only when they differ."""
    from orchestrator import gitops
    r = tmp_path / "r"
    subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
    git(r, "config", "user.name", "t"); git(r, "config", "user.email", "t@t")
    (r / "a").write_text("a\n"); git(r, "add", "-A"); git(r, "commit", "-q", "-m", "a")
    base = git(r, "rev-parse", "HEAD")
    (r / "b.md").write_bytes(b"new\n")
    assert gitops.commit_onto(r, "main", {"b.md": b"other\n"}, "m", base)[1]
    assert gitops.commit_onto(r, "main", {"b.md": b"new\n"}, "m", base)[1] == [] and git(r, "status", "--porcelain") == ""
