"""Lesson 37: unit verification is judged on the code the item changed, not on the whole module.

BUG-001 failed four times because a fix touching a few functions was held to 100 % coverage of a 40-file
module and to MISRA violations in a file it never touched."""
import importlib.util
import json
from pathlib import Path

from orchestrator import gitops, scope
from tests.test_gitops import TARGET, repo, sh  # noqa: F401  (fixture reuse)
from tests.test_steps import DEV_RESULT, env, to_develop, uv_edit  # noqa: F401

from orchestrator import projects
UT = projects.DEFAULT_UNIT_TEST["root"]          # unit tests live here by default

ORIGINAL = "int button(void) { return 0; }\n"                        # line 1, untouched by the item
CHANGED = ORIGINAL + ("int long_press(int t)\n"                     # 2
                      "{\n"                                         # 3
                      "    if (t > 2000) { return 1; }\n"           # 4
                      "    return 0;\n"                             # 5
                      "}\n")                                        # 6


def dev_long_press(extra_file=False):
    def run(wd):
        (wd / "src" / "button" / "button.c").write_text(CHANGED, encoding="utf-8")
        if extra_file:
            (wd / "src" / "button" / "extra.c").write_text("int extra(void) { return 3; }\n", encoding="utf-8")
        return DEV_RESULT
    return run


def to_uv(wf, store, rid, runner, extra_file=False):
    to_develop(wf, store, rid, runner)
    runner.results["develop"] = dev_long_press(extra_file)
    wf.tick(); wf.tick(); wf.tick()                         # develop, code_review, build_check
    assert store.load(rid)["status"] == "unit_verify"


def verify(cov_files, findings=(), ccn_rows=(), gaps=(), **kw):
    """A unit_verify run whose result files have per-file data; the whole module is only 10 % covered."""
    def run(wd):
        r = uv_edit(wd, gaps=gaps)
        d = wd / UT / "button"
        cov = json.loads((d / "coverage.json").read_text(encoding="utf-8"))
        cov.update(statement=0.1, branch=0.1, coverage_files=list(cov_files))
        (d / "coverage.json").write_text(json.dumps(cov), encoding="utf-8")
        (d / "static.json").write_text(json.dumps({
            "misra_ok": not any(f["misra_level"] == "mandatory" for f in findings), "findings": list(findings),
            "cyclomatic_ok": all(r["ok"] for r in ccn_rows), "cyclomatic_rows": list(ccn_rows), "cyclomatic_limit": 15,
            "misra_summary": "x"}), encoding="utf-8")
        r.update(kw)
        return r
    return run


def mandatory(file, line):
    return {"file": file, "line": str(line), "rule": "misra-c2012-17.3", "misra_level": "mandatory", "severity": "style"}


def test_whole_module_gaps_and_old_violations_do_not_fail(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_uv(wf, store, rid, runner)
    runner.results["unit_verify"] = verify(
        [{"file": "src/button/button.c", "uncovered_lines": "1", "covered_lines": "2-5", "branch_lines": {"4": [2, 2]}},
         {"file": "src/button/legacy.c", "uncovered_lines": "1-300", "covered_lines": ""}],
        findings=[mandatory("src\\button\\button.c", 1), mandatory("src/button/legacy.c", 7)],
        ccn_rows=[{"unit": "legacy_fn", "ccn": 30, "ok": False}, {"unit": "long_press", "ccn": 2, "ok": True}])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["block_reason"] or req["defect_report"]
    out = req["outputs"]["unit_verify"]
    base = "\n".join(out["baseline"])
    assert "语句 10.0%" in base and "语句 4/4 行，分支 2/2" in base
    assert "原有 2 条 MISRA mandatory" in base and "legacy_fn（30）" in base
    assert "只作参考" in req["history"][-1]["note"]
    assert out["modules"][0]["changed_scope"]["lines_total"] == 4


def test_changed_code_gaps_violations_and_complexity_fail(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_uv(wf, store, rid, runner)
    runner.results["unit_verify"] = verify(
        [{"file": str(Path(store.load(rid)["worktree"]) / "src" / "button" / "button.c"),   # absolute paths work too
          "uncovered_lines": "1,5", "covered_lines": "2-4", "branch_lines": {"4": [1, 2]}}],
        findings=[mandatory("src/button/button.c", 4)], ccn_rows=[{"unit": "long_press", "ccn": 20, "ok": False}])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and req["counters"]["unit_verify_fail"] == 1
    rep = req["defect_report"]
    assert "本次改动的代码有 1 行没有被测试执行（3/4 行，目标 100%）：src/button/button.c 第 5 行" in rep
    assert "分支覆盖 1/2" in rep and "src/button/button.c 第 4 行" in rep
    assert "MISRA mandatory 违规：src/button/button.c:4 misra-c2012-17.3" in rep
    assert "改动的函数圈复杂度超限" in rep and "long_press（20）" in rep
    assert "第 1 行" not in rep                         # the untouched line is the module's baseline


def test_changed_source_file_without_coverage_data(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_uv(wf, store, rid, runner, extra_file=True)
    files = [{"file": "src/button/button.c", "uncovered_lines": "", "covered_lines": "2-5", "branch_lines": {}}]
    runner.results["unit_verify"] = verify(files)
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and "改动的源文件 src/button/extra.c 没有覆盖率数据" in req["defect_report"]

    runner.results["develop"] = lambda wd: DEV_RESULT
    wf.tick(); wf.tick(); wf.tick()
    runner.results["unit_verify"] = verify(files, gaps=["extra.c 只在量产配置下编译，宿主机无法构建"])
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["defect_report"]
    assert any("extra.c 没有覆盖率数据，agent 已说明原因" in x for x in req["outputs"]["unit_verify"]["baseline"])


def test_agent_objecting_only_to_the_whole_module_passes(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_uv(wf, store, rid, runner)
    runner.results["unit_verify"] = verify(
        [{"file": "src/button/button.c", "uncovered_lines": "1", "covered_lines": "2-5", "branch_lines": {}}],
        passed=False, defect_report="整个模块覆盖率 10%，未达到 100%")
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "merging", req["defect_report"]
    assert "整个模块覆盖率 10%" in req["outputs"]["unit_verify"]["notes"][-1]


def test_agent_defect_still_fails_when_files_check_out(env, repo):
    h, cfg, store, wf, runner, rid = env
    to_uv(wf, store, rid, runner)

    def with_defect(wd):
        r = verify([{"file": "src/button/button.c", "uncovered_lines": "", "covered_lines": "2-5", "branch_lines": {}}])(wd)
        r["modules"][0]["defects"] = ["SUT-1：Stop 后旧 OPEN 又入队"]
        r["passed"], r["defect_report"] = False, "Stop 后旧 OPEN 又入队"
        return r
    runner.results["unit_verify"] = with_defect
    wf.tick()
    req = store.load(rid)
    assert req["status"] == "develop" and "Stop 后旧 OPEN 又入队" in req["defect_report"]


def test_changed_lines_and_scope_helpers(repo):
    sh(repo, "checkout", "-q", "-b", "feature", TARGET)
    (repo / "src" / "button" / "button.c").write_text(CHANGED, encoding="utf-8")
    (repo / "src" / "main.c").write_text("int main(void) { return 9; }\n", encoding="utf-8")
    sh(repo, "commit", "-qam", "change")
    lines, diff = gitops.changed_lines(repo, TARGET, ["src/button"])
    assert lines == {"src/button/button.c": {2, 3, 4, 5, 6}}
    files, mdiff = scope.module_diff(*gitops.changed_lines(repo, TARGET, ["src"]), "src/button")
    assert set(files) == {"src/button/button.c"} and "long_press" in mdiff and "main" not in mdiff.replace("main(", "")
    assert scope.parse_ranges("3,7-9, x") == {3, 7, 8, 9} and scope.ranges_text([1, 2, 3, 5]) == "1-3,5"
    assert scope.match("..\\..\\src\\Button\\button.c", lines, repo) == "src/button/button.c"


def test_swuv_coverage_keeps_line_and_branch_detail(monkeypatch):
    """collect_coverage.py must give callers what they need to judge only the changed lines."""
    path = Path(__file__).resolve().parents[1] / "skills" / "swuv" / "scripts" / "collect_coverage.py"
    spec = importlib.util.spec_from_file_location("collect_coverage", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    report = {"files": [{"file": "src/a.c", "lines": [
        {"line_number": 1, "count": 3, "branches": [{"count": 1}, {"count": 0}]},
        {"line_number": 1, "count": 0, "branches": [{"count": 0}, {"count": 2}]},   # same line, second test executable
        {"line_number": 2, "count": 0, "branches": []},
        {"line_number": 3, "count": 0, "gcovr/noncode": True}]}]}

    class Done:
        stdout = json.dumps(report)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: Done())
    d = mod._line_details(Path("b"), Path("."), [])["src/a.c"]
    assert d == {"uncovered": "2", "covered": "1", "branches": {"1": [2, 2]}}
