"""输入文件 of a task page (user request 2027-01-01): what the task was given and what came in later."""
from types import SimpleNamespace

from orchestrator import task_inputs as ti
from orchestrator.config import Home
from orchestrator.design import DesignFlow, DesignStore, input_rows, missing_labels


def rows(*paths):
    return [ti.row("系统需求", p, "手动选择") for p in paths]


def names(some):
    return [r["path"].rsplit("/", 1)[-1] for r in some]


def test_a_file_added_or_taken_out_by_a_change_of_the_configuration():
    t = {"status": "draft", "history": []}
    ti.before_change(t, rows("D:/p/a.docx"), None)
    assert "input_log" not in t                                   # never submitted: nothing came in later
    ti.note(t, rows("D:/p/a.docx", "D:/p/b.docx"), None, "2027-01-01T08:00:00+08:00")
    ti.note(t, rows("D:/p/b.docx", "D:/p/a.docx"), None)          # the same files again
    assert len(t["input_log"]) == 1
    now = rows("D:/p/b.docx", "D:/p/c.pdf")
    ti.note(t, now, None, "2027-01-01T09:00:00+08:00")
    found = ti.listing(t, now, None)
    assert names(found["given"]) == ["b.docx"] and names(found["removed"]) == ["a.docx"]
    assert [(r["path"], r["how"], r["when"][11:16]) for r in found["added"]] == [("D:/p/c.pdf", "修改配置时加入", "09:00")]


def test_a_task_from_before_gets_its_first_submission_when_it_is_changed():
    t = {"status": "failed", "history": [{"to": "draft"}, {"to": "queued"}], "queued_at": "2026-12-30T08:00:00+08:00"}
    ti.before_change(t, rows("D:/p/a.docx"), None)
    ti.note(t, rows("D:/p/a.docx", "D:/p/b.docx"), None)
    assert t["input_log"][0]["time"] == "2026-12-30T08:00:00+08:00"
    assert names(ti.listing(t, rows("D:/p/a.docx", "D:/p/b.docx"), None)["added"]) == ["b.docx"]


def test_the_worktrees_copy_is_the_project_folders_file(tmp_path):
    """The task works on copies in its worktree, which is gone afterwards: shown, compared and opened in the project."""
    repo, wt = tmp_path / "repo", tmp_path / "wt"
    for d in (repo, wt):
        (d / "doc").mkdir(parents=True)
        (d / "doc/a.docx").write_bytes(b"1")
    project = {"repo": repo.as_posix()}
    t = {"status": "done", "history": [], "work": {"worktree": wt.as_posix()}}
    ti.note(t, rows((repo / "doc/a.docx").as_posix()), project)
    found = ti.listing(t, rows((wt / "doc/a.docx").as_posix()), project)
    r, = found["given"]
    here, there = (repo / "doc/a.docx"), (wt / "doc/a.docx")
    assert not found["added"] and not found["removed"] and r["path"] == here.as_posix()
    assert ti.to_open(r) == (here.as_posix(), "")
    here.write_bytes(b"2")                                         # changed in the project meanwhile
    path, said = ti.to_open(r)
    assert path == there.as_posix() and "任务用的版本" in said
    # the project is not registered any more: the finished task still knows its folder
    gone = ti.listing({**t, "root": repo.as_posix()}, rows(there.as_posix()), None)
    assert gone["given"][0]["path"] == here.as_posix() and not gone["added"]
    there.unlink()
    assert ti.to_open(r) == (here.as_posix(), "")
    here.unlink()
    assert ti.to_open(r)[0] == "" and "已不在" in ti.to_open(r)[1]


def test_the_files_of_every_round_of_feedback_newest_first():
    t = {"history": [], "feedback": [
        {"round": 1, "time": "2026-12-30T08:00:00+08:00", "files": ["D:/f/1/截图.png", "D:/f/1/手动修改_x.docx"]},
        {"round": 2, "time": "2026-12-30T09:00:00+08:00", "files": ["D:/f/2/软件需求_新版.md"], "srs_update": {"new": "V0.2"}}]}
    found = ti.listing(t, [], None)
    assert [(r["how"], r["label"]) for r in found["added"]] == [
        ("第 2 轮修改", "软件需求更新"), ("第 1 轮修改", "意见的附件"), ("第 1 轮修改", "你手动改过的文档")]


def test_a_design_task_notes_what_it_is_submitted_with(tmp_path):
    h = Home(tmp_path / "home")
    a, b, out = tmp_path / "系统需求.docx", tmp_path / "芯片手册.pdf", tmp_path / "out"
    for f in (a, b):
        f.write_bytes(b"x")
    pick = lambda f: {"paths": [f.as_posix()], "candidates": [], "source": "手动选择"}      # noqa: E731
    inputs = {k: pick(a) for k in ("system_req", "hsi", "comm_matrix")} | {"chip_spec": pick(b)}
    store = DesignStore(h)
    t = store.create(kind="srs", title="x", project="", root=tmp_path.as_posix(), output_dir=out.as_posix(), word=False, inputs=inputs)
    flow = DesignFlow(store, {"projects": {}}, scripts=SimpleNamespace())
    flow.confirm(t["id"], {})
    t = store.load(t["id"])
    store.transition(t, "failed", "orchestrator", "x")
    flow.update_draft(t["id"], inputs={**inputs, "supplements": pick(tmp_path / "补充.xlsx")})
    (tmp_path / "补充.xlsx").write_bytes(b"x")
    flow.confirm(t["id"], {})
    t = store.load(t["id"])
    found = ti.listing(t, input_rows(t), None)
    assert names(found["added"]) == ["补充.xlsx"] and len(found["given"]) == 4
    assert "系统需求" not in missing_labels(t) and "产品需求" in missing_labels(t)


def test_a_unit_test_task_notes_a_strategy_added_after_a_failure(tmp_path):
    from orchestrator import verify as vz
    h = Home(tmp_path / "home")
    src, swdd, strategy = tmp_path / "Source/ModA", tmp_path / "ModA_SWDD.md", tmp_path / "单元验证策略.docx"
    src.mkdir(parents=True)
    for f in (swdd, strategy):
        f.write_bytes(b"x")
    inputs = {"modules": {"paths": [src.as_posix()], "source": "手动选择"}, "swdd": {"ModA": {"path": swdd.as_posix()}}}
    store = vz.VerifyStore(h)
    t = store.create(kind="ut", title="x", root=tmp_path.as_posix(), out_dir=(tmp_path / "ut").as_posix(), inputs=inputs, settings={})
    flow = vz.VerifyFlow(store, {"projects": {}})
    flow.submit(t["id"])
    t = store.load(t["id"])
    assert vz.missing_labels(t) == ["单元验证策略"]
    store.transition(t, "failed", "orchestrator", "x")
    flow.update_draft(t["id"], inputs={**inputs, "strategy": {"paths": [strategy.as_posix()], "source": "手动选择"}})
    flow.submit(t["id"])
    t = store.load(t["id"])
    found = ti.listing(t, vz.input_rows(t), None)
    assert names(found["added"]) == ["单元验证策略.docx"] and names(found["given"]) == ["ModA_SWDD.md", "ModA"]


def test_an_integration_task_shows_the_map_file_added_at_its_review(tmp_path):
    """补充输入后重测 saves without a new submission."""
    from orchestrator import integrate as iz
    store = iz.IntegrateStore(Home(tmp_path / "home"))
    t = store.create(title="x", project="demo", root=tmp_path.as_posix(), settings={"version": "V1"},
                     inputs={"components": [{"short": "A", "dir": "D:/p/a", "source": "脚本匹配"}], "deliver_templates": "D:/t"})
    store.transition(t, "it_review", "orchestrator", "x")
    flow = iz.IntegrateFlow(store, {"projects": {}})
    flow.update_draft(t["id"], inputs={**t["inputs"], "map": {"paths": ["D:/p/fw.map"], "source": "手动选择"}})
    t = store.load(t["id"])
    found = ti.listing(t, iz.input_rows(t), None)
    assert names(found["added"]) == ["fw.map"] and names(found["given"]) == ["a", "t"]
    assert iz.missing_labels(t) == ["上一轮测试记录"]
    assert [r["label"] for r in iz.input_rows({**t, "settings": {"skip_it": True}})] == ["交付文件模板目录"]
