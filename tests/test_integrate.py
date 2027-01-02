"""集成板块 (user request 2026-12-21): IN-xxx tasks merge branches into an integration branch, fix what breaks,
review the modules whose merged code is new (in place of their unit tests, 2026-12-31), run swit, build the release files, write the delivery
documents, and after one human confirmation merge into the target branch and tag it."""
import json
import subprocess
from pathlib import Path

import pytest

from orchestrator import gitops, stats_integrate
from orchestrator import integrate as iz
from orchestrator.agents import AgentResult
from orchestrator.config import Home
from orchestrator.design import ActionError
from orchestrator.fake import FakeIntegrateScripts, fake_integrate_runner


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def commit(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


SWE5 = ("软件集成测试用例.xlsx", "软件集成测试记录.xlsx", "软件集成测试报告.xlsx", "软件集成和集成测试策略模版.docx",
        "软件集成测试指南.docx", "软件集成测试追溯矩阵.xlsx", "软件集成回归测试记录.xlsx")


@pytest.fixture
def env(tmp_path):
    repo = tmp_path / "fw"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    write(repo / "src/button/button.c", "int b = 0;\n")
    write(repo / "src/led/led.c", "int l = 0;\n")
    write(repo / "aspice/swe.2/fw_SAD.md", "# SAD\n")
    write(repo / ".gitignore", "aspice/swe.4/*/build/\n")
    commit(repo, "v0.1")
    git(repo, "tag", "V0.1")
    git(repo, "checkout", "-q", "-b", "featA")
    write(repo / "src/button/button.c", "int b = 1;\n")
    commit(repo, "featA: button")
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "featB")
    write(repo / "src/button/button.c", "int b = 2;\n")
    write(repo / "src/led/led.c", "int l = 2;\n")
    commit(repo, "featB: button + led")
    git(repo, "checkout", "-q", "main")
    swe5 = tmp_path / "SWE5"
    for n in SWE5:
        write(swe5 / n, "x")
    # the template library of swit's delivery mode: one set per version kind (user decision 2026-12-22)
    deliver = tmp_path / "发版文档"
    write(deliver / "小版本/P1_V0.9_软件提测检查单.docx", "x")
    write(deliver / "小版本/P1_V0.9_软件版本发布管理表.xlsx", "x")
    write(deliver / "大版本/P1_V0.9_软件移交通知单.docx", "x")
    write(deliver / "大版本/P1_V0.9_软件提测检查单.docx", "x")
    write(deliver / "大版本/P1_V0.9_软件版本发布管理表.xlsx", "x")
    write(deliver / "大版本/P1-软件合格性测试报告.xlsx", "x")
    h = Home(tmp_path / "home")
    h.root.mkdir(parents=True)
    cfg = {"agent_retry": 0, "agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "claude"}},
           "projects": {"fw": {"repo": repo.as_posix(), "target_branch": "main", "worktree_root": (tmp_path / "wt").as_posix(),
                               "build": {"command": "make"}, "module_roots": ["src"], "push": False}}}
    store = iz.IntegrateStore(h)
    scripts = FakeIntegrateScripts()
    flow = iz.IntegrateFlow(store, cfg, runner=fake_integrate_runner, scripts=scripts)
    return {"repo": repo, "swe5": swe5, "deliver": deliver, "h": h, "cfg": cfg, "store": store, "flow": flow,
            "scripts": scripts, "tmp": tmp_path}


def new_task(e, branches=("featA", "featB"), record="", deliver=True, version="V1.0.0"):
    repo = e["repo"]
    inputs = {"target": "main", "branches": list(branches), "base_ref": "V0.1", "base_commit": git(repo, "rev-parse", "V0.1"),
              "sad": {"paths": [(repo / "aspice/swe.2/fw_SAD.md").as_posix()]},
              "templates_dir": {"paths": [e["swe5"].as_posix()]}, "map": {"paths": []},
              "components": [{"short": "BTN", "id": "x", "name": "button", "dir": (repo / "src/button").as_posix(),
                              "source": "脚本匹配"},
                             {"short": "LED", "id": "y", "name": "led", "dir": (repo / "src/led").as_posix(),
                              "source": "脚本匹配"}],
              "template_files": {}, "previous_record": record,
              "deliver_templates": e["deliver"].as_posix() if deliver else "", "artifact_glob": ""}
    settings = {"version": version, "doc_version": "V0.1", "language": "zh", "people": {"author": "张工"}, "ids": {}}
    return e["store"].create(title="fw 软件集成", project="fw", root=repo.as_posix(), inputs=inputs, settings=settings)


def run_until(flow, iid, stops=("pending_confirm", "done", "failed", "blocked", "cancelled"), limit=60):
    for _ in range(limit):
        t = flow.store.load(iid)
        if t["status"] in stops:
            return t
        flow.tick()
    raise AssertionError(f"没有停在 {stops}：{flow.store.load(iid)['status']}")


def test_the_whole_integration_conflict_review_of_new_code_only_it_release_docs_confirm_merge_and_tag(env):
    e = env
    t = new_task(e)
    assert iz.problems_before_start(t, e["cfg"]["projects"]["fw"]) == []
    rows = iz.preview(e["repo"], "main", ["featA", "featB"], "V0.1")
    assert rows[0]["conflicts"] == [] and rows[1]["conflicts"] == [] and rows[1]["since_base"] == 1   # each alone merges
    e["flow"].submit(t["id"])
    t = run_until(e["flow"], t["id"])
    assert t["status"] == "pending_confirm", t.get("block_reason") or t.get("fail_reason")
    w = t["work"]
    hist = [h["note"] for h in t["history"]]
    assert any("合并 featB 时有 1 个文件冲突" in n for n in hist)          # featA went in first, featB conflicts
    assert w["merged"] == ["featA", "featB"]
    # only src/button differs from every source (both branches changed it, the conflict resolution combined them);
    # src/led is featB's version unchanged: it is not reviewed (user decision 2026-12-21)
    assert t["results"]["review"]["modules"] == ["button"] and "unit" not in t["results"]
    assert [r["paths"] for r in t["results"]["review"]["rounds"]] == [["src/button"]]
    assert t["results"]["it"]["mode"] == "full"                           # no record of the previous version
    rel = t["results"]["release"]
    assert [f["name"] for f in rel["files"]] == ["fw.hex"] and len(rel["files"][0]["md5"]) == 32
    assert len(rel["files"][0]["crc32"]) == 8
    docs = t["results"]["docs"]
    assert docs["kind"] == "小版本" and not docs["builtin"]
    assert sorted(Path(f).name for f in docs["files"]) == ["P1_V0.9_软件提测检查单_V1.0.0.docx",
                                                          "P1_V0.9_软件版本发布管理表_V1.0.0.xlsx"]
    assert docs["carried"] and docs["tbd"] == ["crc_of_data：【TBD-待补充：J-Flash 读取的 CRC of data】"]
    init = e["scripts"].release_calls[0]
    assert init[:2] == ["init", "--job-dir"] and init[init.index("--prev-commit") + 1] == git(e["repo"], "rev-parse", "V0.1")
    assert init[init.index("--version") + 1] == "V1.0.0" and "--file" in init      # the release file built before
    assert [c[0] for c in e["scripts"].release_calls] == ["init", "facts", "build", "check"]
    info = json.loads(Path(t["results"]["docs"]["info"]).read_text(encoding="utf-8"))
    assert info["version"] == "V1.0.0" and info["previous_version"]["ref"] == "V0.1"
    assert {c["subject"] for c in info["commits_since_previous"]} >= {"featA: button", "featB: button + led"}
    assert git(e["repo"], "rev-parse", "main") == w["start"]               # the target is untouched until confirmed

    e["flow"].confirm(t["id"])
    t = run_until(e["flow"], t["id"], stops=("done", "failed", "blocked"))
    assert t["status"] == "done", t.get("block_reason")
    head = git(e["repo"], "rev-parse", "main")
    assert git(e["repo"], "rev-parse", "V1.0.0^{commit}") == head
    assert git(e["repo"], "show", "main:src/led/led.c") == "int l = 2;"
    button = git(e["repo"], "show", "main:src/button/button.c")
    assert "int b = 1;" in button and "int b = 2;" in button               # both sides kept by the resolution
    assert git(e["repo"], "branch", "--list", "integ-V1.0.0")                # the integration branch is kept
    assert not Path(w["worktree"]).exists()
    assert not t.get("push_pending")
    s = stats_integrate.summary(t)                                         # 数据统计 reads what the flow really writes
    assert [(e["step"], e["kind"], e["reason"]) for e in s["interruptions"]] == [("merging", "失败返工", "合并冲突")]
    assert not s["skipped"] and [k for k, v in s["steps"].items() if not v["known"]] == [
        "fixing", "unit_verify", "it_analysis", "it_review", "doc_fix"]


def test_pushing_again_goes_into_the_history(env):
    e = env
    bare = e["tmp"] / "remote.git"
    git(e["repo"], "init", "-q", "--bare", str(bare))
    git(e["repo"], "remote", "add", "origin", str(bare))
    git(e["repo"], "push", "-q", "origin", "main")
    e["cfg"]["projects"]["fw"]["push"] = True

    def refused(*_):
        raise gitops.GitError("拒绝")
    e["scripts"].push = e["scripts"].push_tag = refused
    t = new_task(e, branches=("featB",))
    e["flow"].submit(t["id"])
    assert run_until(e["flow"], t["id"])["status"] == "pending_confirm"
    e["flow"].confirm(t["id"])
    t = run_until(e["flow"], t["id"], stops=("done", "failed", "blocked"))
    assert t["status"] == "done" and t["push_pending"], t.get("block_reason")
    assert e["flow"].repush(t["id"]).startswith("仍有推送失败")
    del e["scripts"].push, e["scripts"].push_tag
    assert e["flow"].repush(t["id"]) == "已推送"
    t = e["store"].load(t["id"])
    assert t["status"] == "done" and not t["push_pending"]
    ev = stats_integrate.summary(t)["interruptions"][-1]
    assert ev["kind"] == "推送失败" and [x["note"][:10] for x in ev["handlings"]] == ["重新推送：仍有推送失", "重新推送：已推送"]


def test_a_failed_integration_test_waits_for_the_persons_review_then_the_code_is_fixed_and_checked_again(env):
    """User decision 2026-12-22: an integration test that does not pass is never fixed on its own -- agent1 groups the
    problems, a person chooses what to do with each."""
    e = env
    calls = {"gen_it": 0}

    def runner(agent, spec, prompt, **kw):
        res = fake_integrate_runner(agent, spec, prompt, **kw)
        if Path(kw["log_base"]).name.startswith("gen_it"):
            calls["gen_it"] += 1
            if calls["gen_it"] == 1:
                res.data = {**res.data, "cases": {**res.data["cases"], "failed": 1, "passed": 4},
                            "failures": [{"id": "C1", "title": "按键切换", "why": "期望亮，实际灭"}]}
        return res
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=("it_review", "pending_confirm", "failed", "blocked"))
    assert t["status"] == "it_review", t.get("fail_reason")
    assert not t["results"].get("fixes")                                  # nothing changed before the review
    (pr,) = t["work"]["it_problems"]
    assert pr["cases"] == ["C1"] and pr["suggestion"] == "code"
    with pytest.raises(ActionError):
        flow.review_it(t["id"], {})                                          # every problem needs a decision
    flow.review_it(t["id"], {"P1": {"strategy": "code", "note": "按 SAD 的切换时序改"}})
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm", t.get("block_reason") or t.get("fail_reason")
    assert [r["mode"] for r in t["work"]["it_rounds"]] == ["full", "regression"]
    fixes = t["results"]["fixes"]
    assert len(fixes) == 1 and fixes[0]["kind"] == "it" and fixes[0]["commit"]
    assert t["results"]["it_reviews"][0]["problems"][0]["strategy"] == "code"
    assert len(t["results"]["review"]["rounds"]) == 2                        # the fix changed button again


def test_the_same_kind_of_problem_more_than_three_times_needs_a_person(env):
    e = env
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=fake_integrate_runner,
                            scripts=FakeIntegrateScripts(build_codes=[1, 1, 1, 1]))
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "blocked" and "已经自动修改 3 次" in t["block_reason"]
    assert len(t["results"]["fixes"]) == 3
    flow.resume(t["id"], "编译环境已修好")
    assert "block_reason" not in flow.store.load(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"


def test_a_previous_record_makes_it_a_regression_unless_the_sad_changed(env):
    e = env
    rec = write(e["tmp"] / "上一轮/fw-Software Integration Test Records_1.xlsx", "x")
    t = new_task(e, record=rec.as_posix())
    e["flow"].submit(t["id"])
    t = run_until(e["flow"], t["id"])
    assert t["work"]["it_mode"] == "regression" and t["results"]["it"]["mode"] == "regression"
    job = json.loads(sorted((e["h"].runs / t["id"]).glob("it_job.*.json"))[0].read_text(encoding="utf-8"))
    assert job["regression"]["previous"] == rec.as_posix()
    assert job["regression"]["range"].startswith(git(e["repo"], "rev-parse", "V0.1"))

    base = e["repo"] / "aspice/swe.5/swit_ws/baseline/arch_model.json"     # a baseline of another SAD
    base.write_text(json.dumps({"meta": {"sha256": "other"}}), encoding="utf-8")
    t2 = new_task(e, record=rec.as_posix(), version="V1.0.1")
    e["flow"].submit(t2["id"])
    t2 = run_until(e["flow"], t2["id"])
    assert t2["work"]["it_mode"] == "sad-change"


def test_returned_with_comments_goes_back_to_fixing_and_a_moved_target_is_merged_first(env):
    e = env
    t = new_task(e)
    e["flow"].submit(t["id"])
    t = run_until(e["flow"], t["id"])
    e["flow"].return_(t["id"], "LED 初始化顺序不对")
    t = run_until(e["flow"], t["id"])
    assert t["status"] == "pending_confirm"
    assert t["results"]["fixes"][-1]["kind"] == "review"
    with pytest.raises(ActionError):
        e["flow"].return_(t["id"], "  ")
    # someone pushes to main meanwhile: it is merged into the integration branch and checked again
    write(e["repo"] / "README.md", "readme\n")
    moved = commit(e["repo"], "docs: readme")
    e["flow"].confirm(t["id"])
    t = run_until(e["flow"], t["id"])
    assert t["status"] == "pending_confirm"
    assert "main" in t["work"]["merged"]
    assert any("目标分支 main 在集成期间有新提交" in h["note"] for h in t["history"])
    e["flow"].confirm(t["id"])
    t = run_until(e["flow"], t["id"], stops=("done", "failed", "blocked"))
    assert t["status"] == "done"
    assert subprocess.run(["git", "-C", str(e["repo"]), "merge-base", "--is-ancestor", moved, "main"]).returncode == 0


def test_without_templates_the_builtin_release_note_and_handover_sheet_are_written(env):
    e = env
    t = new_task(e, deliver=False)
    e["flow"].submit(t["id"])
    t = run_until(e["flow"], t["id"])
    files = [Path(f) for f in t["results"]["docs"]["files"]]
    assert [f.name for f in files] == ["fw_V1.0.0_版本发布说明.md", "fw_V1.0.0_软件移交单.md"]
    sheet = files[1].read_text(encoding="utf-8")
    assert "fw.hex" in sheet and "MD5" in sheet and "张工" in sheet and "【TBD-待补充：接收人】" in sheet
    # the integration test deliverables copied into aspice/release/<版本>/集成测试/ are no SWE.5 templates for the
    # next scan (found in the integration demo, 2026-12-21)
    from orchestrator import verify as vz
    assert (Path(t["results"]["docs"]["files"][0]).parent / "集成测试").is_dir()
    found = vz.scan_it(e["h"], e["repo"], e["cfg"]["projects"]["fw"])
    assert not any("aspice/release" in d for d in found["templates_dir"]), found["templates_dir"]


def test_skipping_the_integration_test_needs_no_test_inputs_and_passes_the_step(env):
    """User request 2026-12-23: 跳过集成测试 on the task -- swit is not run, the step passes, the documents say so."""
    e = env
    seen = []

    def runner(agent, spec, prompt, **kw):
        seen.append(Path(kw["log_base"]).name)
        return fake_integrate_runner(agent, spec, prompt, **kw)
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = new_task(e, deliver=False)
    t["inputs"].update(sad={"paths": []}, templates_dir={"paths": []}, components=[],
                       previous_record=(e["tmp"] / "gone.xlsx").as_posix())
    t["settings"]["skip_it"] = True
    e["store"].save(t)
    p = e["cfg"]["projects"]["fw"]
    assert iz.problems_before_start(t, p) == []                           # SAD / SWE.5 templates not needed
    assert iz.problems_before_start({**t, "settings": {**t["settings"], "skip_it": False}}, p)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm", t.get("fail_reason") or t.get("block_reason")
    assert t["results"]["it"]["skipped"] and not t["work"].get("it_rounds")
    assert not any(n.startswith("gen_it") for n in seen)
    assert any(h["note"] == "按任务设置跳过集成测试" for h in t["history"])
    note = Path(t["results"]["docs"]["files"][0]).read_text(encoding="utf-8")
    assert "集成测试：" + iz.IT_SKIPPED in note
    assert flow._release_it(t)["passed"] is True


def test_problems_before_start(env):
    e = env
    p = e["cfg"]["projects"]["fw"]
    t = new_task(e)
    t["inputs"]["branches"] = ["main", "nope"]
    git(e["repo"], "tag", "V9")
    t["settings"]["version"] = "V9"
    probs = iz.problems_before_start(t, p)
    assert any("不能是目标分支本身" in x for x in probs) and any("分支不存在：nope" in x for x in probs)
    assert any("标签 V9 已经存在" in x for x in probs)
    t["settings"]["version"] = "V 1"
    assert any("不能用作 git 标签" in x for x in iz.problems_before_start(t, p))
    assert iz.problems_before_start(t, {**p, "build": {}})[0].startswith("工程还没有编译命令")
    assert iz.problems_before_start(t, None) == ["所属工程还没有登记：请先在「项目信息」里保存工程"]


def test_the_boards_share_one_slot_and_one_task_list(env, tmp_path):
    from orchestrator.scheduler import queue_order
    e = env
    t = new_task(e)
    e["flow"].submit(t["id"])
    assert queue_order([], [], [], e["store"].all()) == [t["id"]]
    busy = {"id": "DS-001"}
    e["flow"].others = lambda: busy
    assert e["flow"].tick() is None and e["store"].load(t["id"])["status"] == "queued"


def test_the_delivery_mode_takes_the_kind_the_previous_versions_documents_and_the_versions_that_changed(env):
    e = env
    lib = e["deliver"]
    pv = iz.release_preview(lib.as_posix(), "大版本")
    assert sorted(d["kind"] for d in pv["docs"]) == ["handover", "register", "test_request"]
    assert all(d["base_from"] == "templates" for d in pv["docs"])
    assert [Path(x["file"]).name for x in pv["skipped"]] == ["P1-软件合格性测试报告.xlsx"]        # SWE.6: not now
    prev = e["tmp"] / "V0.9交付"
    write(prev / "P1_V0.9_软件版本发布管理表.xlsx", "x")
    pv = iz.release_preview(lib.as_posix(), "大版本", prev.as_posix())
    assert {d["kind"]: d["base_from"] for d in pv["docs"]} == {"handover": "templates", "register": "previous",
                                                              "test_request": "templates"}
    inp = {"release_versions": {"app": " A2 ", "boot": "", "dids": "F195=0207\nF1C1：X-1\n坏行"}}
    assert iz.release_sets(inp, {"version": "V1.0.0"}) == ["software=V1.0.0", "app=A2", "did.F195=0207", "did.F1C1=X-1"]
    t = new_task(e)
    t["inputs"]["release_kind"] = "大版本"
    t["inputs"]["prev_deliver"] = (e["tmp"] / "nope").as_posix()
    assert any("上个版本的交付文件目录已不存在" in x for x in iz.problems_before_start(t, e["cfg"]["projects"]["fw"]))
    t["inputs"]["prev_deliver"] = ""
    t["inputs"]["deliver_templates"] = (e["tmp"] / "SWE5").as_posix()
    assert any("没有可识别的交付文档" in x for x in iz.problems_before_start(t, e["cfg"]["projects"]["fw"]))


def test_the_delivery_gate_decides_not_the_agent(env):
    e = env
    t = new_task(e)
    real = e["flow"].runner

    def lazy(agent, spec, prompt, **kw):                   # an agent that leaves the draft as it was
        if Path(kw["log_base"]).name.startswith("gen_docs"):
            return real(agent, spec, "", **kw)
        return real(agent, spec, prompt, **kw)
    e["flow"].runner = lazy
    e["flow"].submit(t["id"])
    t = run_until(e["flow"], t["id"])
    assert t["status"] == "failed" and "交付文件没有通过门禁" in t["fail_reason"] and "还没写" in t["fail_reason"]


def test_an_sad_that_is_not_committed_is_read_where_it_is(env):
    e = env
    sad = write(e["repo"] / "aspice/swe.2/new_SAD.md", "# 新 SAD（未提交）\n")
    t = new_task(e)
    t["inputs"]["sad"] = {"paths": [sad.as_posix()]}
    t["work"] = {"worktree": (e["tmp"] / "wt/IN-001").as_posix()}
    (e["tmp"] / "wt/IN-001/aspice/swe.2").mkdir(parents=True)
    (e["tmp"] / "wt/IN-001/src/button").mkdir(parents=True)
    it = e["flow"].it_task(t)
    assert it["inputs"]["sad"]["paths"] == [sad.as_posix()]                  # not in the worktree: the original
    assert it["inputs"]["components"][0]["dir"] == (e["tmp"] / "wt/IN-001/src/button").as_posix()
    # a component folder the integration branch does not have is not integrated -- never the checkout's copy of
    # another branch's code (demo-fw run, 2026-12-22)
    assert it["inputs"]["components"][1]["dir"] == ""


def test_the_resolver_sees_both_sides_and_a_resolution_it_was_unsure_of_is_committed_when_the_person_resumes(env):
    """demo-fw run (2026-12-21): the agent resolved the conflict right but asked a person whether the other branch's
    3U was deliberate -- it could not tell without the merge base. It now gets each side's diff; when it still asks,
    the person can accept its resolution with 处理后继续."""
    e = env
    seen = {}

    def runner(agent, spec, prompt, **kw):
        res = fake_integrate_runner(agent, spec, prompt, **kw)
        if Path(kw["log_base"]).name.startswith("resolving"):
            seen["prompt"] = prompt
            res.data = {**res.data, "needs_human": "不确定另一边是不是有意保留原值"}
        return res
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = new_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"])
    assert t["status"] == "blocked" and "处理后继续" in t["block_reason"]
    assert "```diff" in seen["prompt"] and "+int b = 2;" in seen["prompt"] and "+int b = 1;" in seen["prompt"]
    flow.resume(t["id"], "agent 的解决方案没问题")
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"
    assert t["work"]["merged"] == ["featA", "featB"]
    assert sum(1 for r in t["runs"] if r["step"] == "resolving") == 1          # committed, not resolved again


# ---------------------------------------------------------------- the person's review of integration test problems
CASES = [{"id": "BTN-1", "name": "按键接口", "component": "BTN", "execution": "host"},
         {"id": "BTN-2", "name": "按键去抖接口", "component": "BTN", "execution": "host"},
         {"id": "LED-1", "name": "LED 输出接口", "component": "LED", "execution": "host"},
         {"id": "SYS-1", "name": "LED 输出时序", "component": "", "anchor_id": "SAD-LED-00005", "execution": "host"},
         {"id": "SYS-2", "name": "ROM 预算", "component": "", "execution": "target-static"},
         {"id": "SYS-3", "name": "资源评审", "component": "", "execution": "review"}]
PASS = {c["id"]: ("pass", "") for c in CASES}


def swit_files(repo: Path, rnd: str, verdicts: dict[str, tuple[str, str]]) -> None:
    """swit's own record of a round (what it_outcome reads)."""
    ws = repo / "aspice/swe.5/swit_ws"
    write(ws / "cases/cases.json", json.dumps({"meta": {}, "cases": CASES}, ensure_ascii=False))
    write(ws / f"results/round_{rnd}.json", json.dumps(
        {"round": rnd, "selected": [c["id"] for c in CASES],
         "results": {cid: {"verdict": v, "reason": why} for cid, (v, why) in verdicts.items()}}, ensure_ascii=False))


def led_task(e, **kw):
    t = new_task(e, **kw)
    t["inputs"]["components"] = [
        {"short": "BTN", "id": "SAD-BTN-00001", "name": "按键", "dir": (e["repo"] / "src/button").as_posix(), "source": "脚本匹配"},
        {"short": "LED", "id": "SAD-LED-00001", "name": "LED 输出", "dir": "", "source": "不在范围"}]
    e["store"].save(t)
    return t


ROUND1 = {**PASS, "BTN-2": ("not_run", "缺少去抖接口实现"), "LED-1": ("not_run", "component not integrated"),
          "SYS-1": ("fail", "没有 LED 输出"), "SYS-2": ("not_run", "target.map_file not configured"),
          "SYS-3": ("not_run", "review result not recorded")}


def test_not_run_cases_are_classified_by_their_reason(env):
    e = env
    t = led_task(e)
    swit_files(e["repo"], "1", ROUND1)
    pf = e["repo"] / "aspice/swe.5/swit_project.json"
    write(pf, json.dumps({"workspace": "swit_ws", "scope": {"components": ["BTN"]}}))
    oc = iz.it_outcome(pf, ["1"], t["inputs"]["components"])
    assert [f["id"] for f in oc["failed"]] == ["SYS-1"]
    # LED was left out by the person (found for the dynamic case too, by its anchor); the target case lacks the map;
    # the review case lacks the review; BTN-2 is in scope and did not run
    assert {x["id"]: x["kind"] for x in oc["not_run"]} == {"BTN-2": "missing", "LED-1": "excluded", "SYS-2": "target",
                                                          "SYS-3": "review"}
    t["inputs"]["components"][1]["source"] = ""                                 # not left out, just not mapped
    assert {x["id"]: x["kind"] for x in iz.it_outcome(pf, ["1"], t["inputs"]["components"])["not_run"]}["LED-1"] == "unmapped"


def _runner(e, fixes, rounds, seen=None):
    """gen_it writes swit's round files from `rounds` (one per call); fixing answers from `fixes` (one per call)."""
    seen = seen if seen is not None else {}
    seen.setdefault("prompts", {})

    def runner(agent, spec, prompt, **kw):
        step = Path(kw["log_base"]).name.split(".")[0]
        seen["prompts"].setdefault(step, []).append(prompt)
        if step == "fixing":
            f = fixes.pop(0)
            if f.get("create"):
                write(Path(kw["workdir"]) / f["create"], "int led_out = 1;\n")
            return AgentResult(ok=True, attempts=1, duration_s=0.1, logs=[], data={
                "summary": f.get("summary", "（假）"), "cause": "", "changes": [f["create"]] if f.get("create") else [],
                "needs_human": f.get("needs_human", ""), "notes": "", "components": f.get("components", []),
                "retest": f.get("retest", False)})
        res = fake_integrate_runner(agent, spec, prompt, **kw)
        if step == "gen_it":
            swit_files(e["repo"], res.data["rounds"][-1], rounds.pop(0))
        return res
    return runner, seen


REVIEW_STOPS = ("it_review", "pending_confirm", "failed", "blocked", "done")


def test_whatever_the_reason_the_person_reviews_and_what_is_let_go_goes_into_the_release_note(env):
    e = env
    runner, seen = _runner(e, [], [ROUND1])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e, deliver=False)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "it_review"
    # every failed or not-run case is in a problem: the analysis grouped the failure, the rest by reason class
    probs = {pr["id"]: pr for pr in t["work"]["it_problems"]}
    assert sorted(c for pr in probs.values() for c in pr["cases"]) == ["BTN-2", "LED-1", "SYS-1", "SYS-2", "SYS-3"]
    sug = {c: pr["suggestion"] for pr in probs.values() for c in pr["cases"]}
    assert sug == {"SYS-1": "code", "BTN-2": "code", "LED-1": "ignore", "SYS-2": "input", "SYS-3": "ignore"}
    assert "**失败**" in seen["prompts"]["it_analysis"][0] and "**未执行**" in seen["prompts"]["it_analysis"][0]
    with pytest.raises(ActionError):                                       # letting go needs a reason
        flow.review_it(t["id"], {k: {"strategy": "ignore"} for k in probs})
    flow.review_it(t["id"], {k: {"strategy": "ignore", "note": f"{k} 下个版本处理"} for k in probs})
    t = run_until(flow, t["id"])
    assert t["status"] == "pending_confirm"
    assert len(t["work"]["it_rounds"]) == 1                                  # no new test round
    assert sorted(t["work"]["accepted_cases"]) == ["BTN-2", "LED-1", "SYS-1", "SYS-2", "SYS-3"]
    note = Path(t["results"]["docs"]["files"][0]).read_text(encoding="utf-8")
    assert "## 遗留问题" in note and "P1 下个版本处理" in note and "SYS-1" in note
    assert "SYS-2 ROM 预算：未执行（目标机用例缺输入（map 文件））" in note
    assert note.count("SYS-2 ROM 预算") == 1                                 # once, under the decision that let it go
    assert "  - SYS-2 ROM 预算" in note


def test_change_the_code_and_the_new_component_is_integrated_and_a_question_goes_back_to_the_review(env):
    """demo-fw run (2026-12-22): agent1 created the LED component the SAD asked for, but the component table still had
    LED out of scope, so the regression passed without testing it."""
    e = env
    runner, seen = _runner(
        e, [{"needs_human": "SAD 有 LED 输出组件，代码里没有：要按 SAD 补吗？"},
            {"create": "src/ledout/ledout.c", "components": [{"component": "LED", "dir": "src/ledout"}]}],
        [ROUND1, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    decide = {pr["id"]: {"strategy": "code", "note": "按 SAD 补齐 LED 输出组件"} for pr in t["work"]["it_problems"]}
    flow.review_it(t["id"], decide)
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "it_review" and "要按 SAD 补吗" in t["work"]["review_note"]   # not 需人工介入
    flow.review_it(t["id"], decide)
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "pending_confirm", t.get("block_reason")
    assert "人的意见：按 SAD 补齐 LED 输出组件" in seen["prompts"]["fixing"][1]
    assert "src/ledout" in seen["prompts"]["code_review"][-1]                # the new module is reviewed too
    led = t["inputs"]["components"][1]
    assert led["source"] == "集成时补充" and led["dir"].endswith("src/ledout")
    cfg = json.loads((e["repo"] / "aspice/swe.5/swit_project.json").read_text(encoding="utf-8"))
    assert cfg["sources"]["component_dirs"]["LED"] == "src/ledout" and "LED" in cfg["scope"]["components"]


def test_a_component_the_architecture_leaves_out_is_not_taken_in_by_the_agent(env):
    """The scope is the architecture's (user decision 2026-12-31): an agent that reports a folder for a component that
    is only configured does not bring it into the integration test."""
    e = env
    runner, _ = _runner(e, [{"create": "src/ledout/ledout.c", "components": [{"component": "LED", "dir": "src/ledout"}]}],
                        [ROUND1, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    t["inputs"]["components"][1].update(why="只配置", design="config")
    e["store"].save(t)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    flow.review_it(t["id"], {pr["id"]: {"strategy": "code", "note": ""} for pr in t["work"]["it_problems"]})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["inputs"]["components"][1]["source"] == "不在范围"
    cfg = json.loads((e["repo"] / "aspice/swe.5/swit_project.json").read_text(encoding="utf-8"))
    assert cfg["scope"]["components"] == ["BTN"]
    assert [(x["component"], x["reason"]) for x in cfg["scope"]["exclusions"]] == [("LED", "只配置")]


def test_a_second_folder_of_a_component_is_added_not_swapped(env):
    """demo-fw run (2026-12-22): agent1 created src/tick_hal for the SAD's HAL timer and reported HAL -> src/tick_hal;
    the HAL component's src/gpio_hal must stay in the integration test."""
    e = env
    runner, _ = _runner(e, [{"create": "src/tickhal/tick.c", "components": [{"component": "BTN", "dir": "src/tickhal"}]}],
                        [{**PASS, "BTN-2": ("not_run", "缺少节拍接口")}, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    flow.review_it(t["id"], {pr["id"]: {"strategy": "code", "note": ""} for pr in t["work"]["it_problems"]})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "pending_confirm", t.get("block_reason")
    btn = t["inputs"]["components"][0]
    assert btn["dir"].endswith("src/button") and btn["extra_dirs"][0].endswith("src/tickhal")
    cfg = json.loads((e["repo"] / "aspice/swe.5/swit_project.json").read_text(encoding="utf-8"))
    assert cfg["sources"]["component_dirs"]["BTN"] == ["src/button", "src/tickhal"]


def test_retest_and_added_inputs_go_straight_back_to_the_integration_test(env):
    e = env
    runner, seen = _runner(e, [], [{**PASS, "BTN-2": ("not_run", "no test implemented"),
                                    "SYS-2": ("not_run", "target.map_file not configured")}, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    probs = {c: pr["id"] for pr in t["work"]["it_problems"] for c in pr["cases"]}
    # 补充输入: while the task waits, only the map file and the component folders may be changed
    mp = write(e["tmp"] / "fw.map", "map")
    flow.update_draft(t["id"], inputs={"map": {"paths": [mp.as_posix()]}, "target": "nope"})
    t = e["store"].load(t["id"])
    assert t["status"] == "it_review" and t["inputs"]["map"]["paths"] == [mp.as_posix()] and t["inputs"]["target"] == "main"
    flow.review_it(t["id"], {probs["BTN-2"]: {"strategy": "retest", "note": "测试没写，补上"},
                             probs["SYS-2"]: {"strategy": "input", "note": "已补 map"}})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "pending_confirm"
    assert len(t["work"]["it_rounds"]) == 2 and not t["results"].get("fixes")
    assert "测试没写，补上" in seen["prompts"]["gen_it"][1] and "已补 map" in seen["prompts"]["gen_it"][1]
    assert not any(h["to"] in ("fixing", "build_check") for h in t["history"][-6:])
    cfg = json.loads((e["repo"] / "aspice/swe.5/swit_project.json").read_text(encoding="utf-8"))
    assert cfg["target"]["map_file"] == mp.as_posix()


def test_changing_the_srs_takes_its_trace_list_along(env):
    """The 追溯清单 beside the SRS (2026-12-28): backed up with it, and the prompt says to update both."""
    e = env
    srs = write(e["repo"] / "docs/SRS.md", "# SRS\n")
    side = write(e["repo"] / "docs/SRS_追溯清单.md", "| 需求ID |\n")
    e["cfg"]["projects"]["fw"]["docs"] = {"srs": "docs/SRS.md"}
    runner, seen = _runner(e, [], [{**PASS, "SYS-1": ("fail", "需求写错了")}, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    flow.review_it(t["id"], {"P1": {"strategy": "srs", "note": "超时改为 500 ms"}})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert "按集成测试审核意见修改" in Path(srs).read_text(encoding="utf-8"), t.get("fail_reason")
    backup = Path(t["results"]["doc_fixes"][0]["backup"])
    assert sorted(p.name for p in backup.iterdir()) == ["SRS.md", "SRS_追溯清单.md"]
    assert t["results"]["doc_fixes"][0]["warnings"] == []                 # the change brought nothing new to check
    assert f"SRS 的追溯清单 `{Path(side).as_posix()}` 随 SRS 同步更新" in seen["prompts"]["doc_fix"][0]


def test_changing_the_srs_reports_what_the_change_left_to_check(env, monkeypatch):
    e = env
    write(e["repo"] / "docs/SRS.md", "# SRS\n")
    e["cfg"]["projects"]["fw"]["docs"] = {"srs": "docs/SRS.md"}
    seen = []
    monkeypatch.setattr(iz.srs_check, "findings", lambda srs, before: seen.append(before) or (["甲"], ""))
    monkeypatch.setattr(iz.srs_check, "draw", lambda srs, before: "功能间接口图没有生成：x")
    inner, asked = _runner(e, [], [{**PASS, "SYS-1": ("fail", "需求写错了")}, PASS])

    def runner(agent, spec, prompt, **kw):
        if kw["schema"] is not iz.srs_check.FIX_SCHEMA:
            return inner(agent, spec, prompt, **kw)
        asked["fix"] = prompt
        return AgentResult(ok=False, attempts=1, duration_s=0.1, logs=[], error_kind="crash", error="x")
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    flow.review_it(t["id"], {"P1": {"strategy": "srs", "note": "超时改为 500 ms"}})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert set(seen) == {"# SRS\n"} and "1. 甲" in asked["fix"]
    assert t["results"]["doc_fixes"][0]["warnings"][0] == "功能间接口图没有生成：x"
    assert "1 处检查问题" in t["results"]["doc_fixes"][0]["warnings"][1]    # a correction that failed stops nothing
    assert t["status"] not in ("failed", "doc_fix") and any("1 处检查问题" in str(x) for x in t["history"])


def test_changing_the_sad_edits_the_original_file_and_tests_it_as_an_architecture_change(env):
    e = env
    runner, seen = _runner(e, [], [{**PASS, "SYS-1": ("fail", "SAD 的时序写错了")}, PASS])
    flow = iz.IntegrateFlow(e["store"], e["cfg"], runner=runner, scripts=FakeIntegrateScripts())
    t = led_task(e)
    sad = Path(t["inputs"]["sad"]["paths"][0])
    flow.submit(t["id"])
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    with pytest.raises(ActionError):                                       # no SRS in this project
        flow.review_it(t["id"], {"P1": {"strategy": "srs", "note": "x"}})
    flow.review_it(t["id"], {"P1": {"strategy": "sad", "note": "LED 时序以代码为准"}})
    t = run_until(flow, t["id"], stops=REVIEW_STOPS)
    assert t["status"] == "pending_confirm", t.get("fail_reason")
    assert "按集成测试审核意见修改" in sad.read_text(encoding="utf-8")           # the original file
    fix = t["results"]["doc_fixes"][0]
    assert (Path(fix["backup"]) / sad.name).read_text(encoding="utf-8") == "# SAD\n"
    assert "LED 时序以代码为准" in seen["prompts"]["doc_fix"][0] and "sad-generator" in seen["prompts"]["doc_fix"][0]
    job = json.loads(sorted((e["h"].runs / t["id"]).glob("it_job.2.json"))[0].read_text(encoding="utf-8"))
    assert job["mode"] == "sad-change"                                       # new and changed anchors get cases
    assert not t["results"].get("fixes")                                     # no code change was chosen
