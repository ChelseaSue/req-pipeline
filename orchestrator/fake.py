"""Fake executor: drives the state machine without agents or git (tests and `--fake` CLI runs).

A script maps a step to the outcomes it should return, in order, e.g.
    FakeExecutor({"build_check": ["fail", "fail", "ok"]})
Steps with no (remaining) script entry return "ok" with plausible default data.
"""
from __future__ import annotations

from typing import Any

from orchestrator.machine import Outcome
from orchestrator.store import merges

DEFAULT_DATA: dict[str, dict[str, Any]] = {
    "design_a": {"file": "private/proposals/A.md", "modules": ["button"], "summary": "方案 A（假）"},
    "design_b": {"file": "private/proposals/B.md", "modules": ["button"], "summary": "方案 B（假）"},
    "review_a": {"scores": {"A": 7, "B": 8}, "recommend": "B", "recommend_reason": "（假推荐理由）", "comments": "（假评审）"},
    "review_b": {"scores": {"A": 6, "B": 8}, "recommend": "B", "recommend_reason": "（假推荐理由）", "comments": "（假评审）"},
    "doc_update": {"updated_docs": ["docs/SRS.md", "docs/SAD.md"], "summary": "（假）"},
    "develop": {"changed_files": ["src/button/button.c"], "summary": "（假）"},
    "build_setup": {"summary": "（假）编译适配", "command": "fake-build"},
    "build_check": {"exit_code": 0},
    "unit_verify": {"passed": True, "design_deviation": "", "cases": 5, "coverage": {"statement": 100, "branch": 100}},
    "merging": {"merge_commit": "fake0000"},
}


class FakeExecutor:
    def __init__(self, script: dict[str, list[Any]] | None = None, modules: list[str] | None = None,
                 build_ready: bool = True):
        self.build_ready = build_ready          # False: no build command yet -> 编译适配 after develop
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.modules = modules or ["button"]
        self.calls: list[tuple[str, str]] = []        # (req id, step)
        self.events: list[tuple[str, str]] = []       # (action, req id): discard_uncommitted, cleanup_snapshots
        self.commits: list[tuple[str, str]] = []
        self.approved: list[str] = []
        self.abandoned: list[str] = []

    def run_step(self, step: str, req: dict[str, Any]) -> Outcome:
        self.calls.append((req["id"], step))
        queue = self.script.get(step)
        item = queue.pop(0) if queue else "ok"
        if isinstance(item, Outcome):
            return item
        if isinstance(item, Exception):
            raise item
        if item == "ok":
            if step == "build_setup":
                self.build_ready = True                  # the adapted command is saved for the project
            if step == "merging" and not merges(req):
                return Outcome("ok", {"merged": False, "commit": "fake0000"}, f"（假）没有合并，保留 {req['feature_branch']}")
            return Outcome("ok", dict(DEFAULT_DATA.get(step, {})), run={"attempts": 1, "duration_s": 0.0})
        return Outcome(item, message=f"fake {item} in {step}", run={"attempts": 1, "duration_s": 0.0})

    def on_approved(self, req: dict[str, Any]) -> None:
        self.approved.append(req["id"])
        req["target_branch"] = req.get("target_branch") or "develop/v0.1"
        from orchestrator.executor import branch_name
        req["feature_branch"] = branch_name(req, target=req["target_branch"])
        req["worktree"] = f"fake-wt/{req['id']}"

    def repush(self, req: dict[str, Any]) -> tuple[bool, str]:
        self.events.append(("repush", req["id"]))
        req["push_pending"] = False
        return True, "（假）已推送"

    def on_abandoned(self, req: dict[str, Any]) -> list[str]:
        self.abandoned.append(req["id"])
        return []

    def after_accept(self, req: dict[str, Any]) -> list[str]:
        self.events.append(("after_accept", req["id"]))
        if not merges(req):
            return [f"没有合并，临时分支 {req.get('feature_branch')} 保留"]
        if req.get("push_pending"):                     # same wording as RealExecutor.after_accept
            return ["未推送：临时分支保留，重新推送成功后删除"]
        return [f"（假）已删除临时分支 {req.get('feature_branch')}"]

    def prepare_merge(self, req: dict[str, Any]) -> None:
        self.events.append(("prepare_merge", req["id"]))

    def discard_uncommitted(self, req: dict[str, Any]) -> None:
        self.events.append(("discard_uncommitted", req["id"]))

    def cleanup_snapshots(self, req: dict[str, Any]) -> None:
        self.events.append(("cleanup_snapshots", req["id"]))

    def on_rewind(self, req: dict[str, Any], to: str) -> None:
        self.commits = [c for c in self.commits if c[0] != req["id"]]

    def after_step_ok(self, step: str, req: dict[str, Any]) -> None:
        self.commits.append((req["id"], step))

    def changed_modules(self, req: dict[str, Any]) -> list[str]:
        return list(self.modules)

    def needs_build_setup(self, req: dict[str, Any]) -> bool:
        return not self.build_ready


def _fake_trace(job: dict) -> list[str]:
    """The tables the 追溯矩阵 scripts read, one item each, so a fake run can export a matrix too."""
    if job["doc"] == "srs":
        return ["| 字段 | 值 |", "|---|---|", "| 需求ID | FAKE_SRS_APP_001 |", "| 标题 | 假需求 |",
                "| 覆盖需求 | SR-01-001 |"]
    if job["doc"] == "sad":
        return ["| 组件ID | 组件名 | 层 | 实现需求 |", "|---|---|---|---|", "| C-APP | 假组件 | APP | FAKE_SRS_APP_001 |", "",
                "| 需求 ID | 标题 | 实现组件ID | 状态 |", "|---|---|---|---|", "| FAKE_SRS_APP_001 | 假需求 | C-APP | ✅ |"]
    if job["doc"] == "swdd":
        m = job["module"]["name"]
        if job.get("call_graph"):                  # the units as the call table has them
            import json
            fns = json.load(open(job["call_graph"], encoding="utf-8")).get("functions") or []
            units = [(f["name"], f["scope"] or "Internal") for f in fns if f["state"] == "active" and not f["dead"]]
            if units:
                return ["| Component ID | Unit ID | Unit name | External/Internal Function |", "|---|---|---|---|",
                        *[f"| {m} | {m}_unit_{i:02d} | {n} | {s} |" for i, (n, s) in enumerate(units, 1)], "",
                        "| SAD Component ID | SAD Component Name | Unit ID | Unit Name |", "|---|---|---|---|",
                        *[f"| C-APP | 假组件 | {m}_unit_{i:02d} | {n} |" for i, (n, s) in enumerate(units, 1)]]
        return ["| Component ID | Unit ID | Unit name | External/Internal Function |", "|---|---|---|---|",
                f"| {m} | {m}_unit_01 | {m}_Main | External |", "",
                "| SAD Component ID | SAD Component Name | Unit ID | Unit Name |", "|---|---|---|---|",
                f"| C-APP | 假组件 | {m}_unit_01 | {m}_Main |"]
    return []


def fake_design_runner(agent: str, spec: Any, prompt: str, *, workdir: Any, timeout_s: float, schema: dict[str, Any],
                       log_base: Any, policy: Any = None, rules: Any = None, retries: int = 1, on_event: Any = None,
                       stop_requested: Any = None) -> Any:
    """A design step without an agent (`run --fake-agents`, page demos): reads the job named in the prompt and
    writes a small Markdown document with one TBD where the job says."""
    import json
    import re
    from pathlib import Path

    from orchestrator.agents import AgentResult
    if "not_done" in schema["properties"] and "notes" not in schema["properties"]:      # srs_check.FIX_SCHEMA
        return AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
            "summary": "（假）没有修改", "changes": [], "not_done": ["（假）示例文档不修改"]})
    job_path = Path(re.search(r"任务文件：(\S+?)。", prompt).group(1))
    job = json.loads(job_path.read_text(encoding="utf-8"))
    if job.get("mode") == "revise":                # 验收不通过: one line per document saying what the feedback asked
        changes = []
        for d in job["documents"]:
            p = Path(d["md"])
            p.write_text(p.read_text(encoding="utf-8") + f"\n<!-- 第 {job['round']} 轮意见：{job['feedback']['text']} -->\n",
                         encoding="utf-8")
            changes.append(f"{d['label']}：按意见修改（假）")
        return AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
            "summary": f"（假）按第 {job['round']} 轮意见修改", "changes": changes, "not_done": [], "notes": "",
            **({**{f"{k}_{x}": [] for k in ("conflicts", "proposals") for x in ("gone", "changed", "new")},
                "gaps": job["review_items"]["gaps"]} if job.get("review_items") else {})})
    if job["doc"] == "srs_trace":                  # 只生成追溯矩阵: the 追溯整理 of one requirement
        md = Path(job["output"]["md"])
        md.write_text("\n".join([
            "# 追溯整理（假）", "", "| 需求ID | 标题 | 覆盖需求 | 覆盖系统架构 | 出处 |", "|---|---|---|---|---|",
            "| FAKE_SRS_APP_001 | 假需求 | SR-01-001 |  | 3.1 |", "",
            "| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |", "|---|---|---|---|",
            "| SR-01-001 | 假系统需求 | FAKE_SRS_APP_001 |  |"]) + "\n", encoding="utf-8")
        return AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
            "md_path": md.as_posix(), "summary": "（假）整理追溯关系", "software_requirements": 1,
            "system_requirements": 1, "system_architecture": 0, "linked": 1, "notes": ""})
    if job["doc"] == "sad_trace":                  # one requirement allocated to one component
        md = Path(job["output"]["md"])
        md.write_text("\n".join([
            "# 追溯整理（假）", "", "## 组件", "", "| 组件ID | 组件名 | 实现需求 | 出处 |", "|---|---|---|---|",
            "| FAKE_SWC_APP | 假组件 | FAKE_SRS_APP_001 | 7.2.3 |", "", "## 需求分配", "",
            "| 需求 ID | 标题 | 实现组件ID | 出处 |", "|---|---|---|---|", "| FAKE_SRS_APP_001 | 假需求 | FAKE_SWC_APP | 10 |"]) + "\n",
            encoding="utf-8")
        return AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
            "md_path": md.as_posix(), "summary": "（假）整理需求分配", "software_requirements": 1, "components": 1,
            "linked": 1, "notes": ""})
    if job["doc"] == "swdd_trace":                 # one module, one unit of one component
        out = Path(job["output"]["dir"])
        (out / "ModA").mkdir(parents=True, exist_ok=True)
        (out / "ModA" / "ModA_Software_Detailed_Design_trace.md").write_text("\n".join([
            "# ModA（假）", "", "| Unit ID | Unit name |", "|---|---|", "| FAKE_SWDD_ModA_001 | ModA_Init |", "",
            "| SAD Component ID | SAD Component Name | Unit ID | Unit Name |", "|---|---|---|---|",
            "| FAKE_SWC_APP | 假组件 | FAKE_SWDD_ModA_001 | ModA_Init |"]) + "\n", encoding="utf-8")
        (out / "sad_components.md").write_text("\n".join([
            "| 组件ID | 组件名 | 实现需求 |", "|---|---|---|", "| FAKE_SWC_APP | 假组件 | FAKE_SRS_APP_001 |"]) + "\n",
            encoding="utf-8")
        return AgentResult(ok=True, attempts=1, duration_s=1.0, logs=[], data={
            "md_path": out.as_posix(), "summary": "（假）整理单元的所属组件", "modules": 1, "units": 1,
            "components": 1, "linked": 1, "notes": ""})
    out = Path(job["output"]["dir"]) / job["output"]["md"]
    out.parent.mkdir(parents=True, exist_ok=True)
    tbd = [d for d in job["decisions"] if d["choice"] == "tbd"]
    body = [f"# {job['title']} {job['doc'].upper()}（假）", "", "## 输入", *[f"- {i['label']}：{i['path']}" for i in job["inputs"]],
            "", "## 待补充", *[f"- {d['label']}：【TBD-待补充：{d['label']}】" for d in tbd], "", *_fake_trace(job)]
    out.write_text("\n".join(body) + "\n", encoding="utf-8")
    if job["doc"] == "srs":                        # its 追溯清单: what the matrix needs besides the SRS
        out.with_name(out.stem + "_追溯清单.md").write_text("\n".join([
            "# 追溯清单（假）", "", "| 需求ID | 标题 | 覆盖需求 | 覆盖系统架构 | 出处 |", "|---|---|---|---|---|",
            "| FAKE_SRS_APP_001 | 假需求 | SR-01-001 |  | 3.1 |", "",
            "| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |", "|---|---|---|---|",
            "| SR-01-001 | 假系统需求 | FAKE_SRS_APP_001 | ✅ |"]) + "\n", encoding="utf-8")
    data = {"md_path": out.as_posix(), "summary": f"（假）生成 {job['doc'].upper()}", "tbd_count": len(tbd),
            "new_gaps": [], "conflicts": [], "proposals": [], "gates": "（假）通过" if job["doc"] == "sad" else "", "notes": "",
            **({"platform": "（假）不采用 AUTOSAR：软件需求没有要求"} if job["doc"] == "sad" else {})}
    if job["doc"] == "swdd":                       # one module per run: SWDD_SCHEMA
        data = {k: v for k, v in data.items() if k not in ("gates", "conflicts", "proposals")}
        data.update(summary=f"（假）生成模块 {job['module']['name']} 的 SWDD", units=1, deviations=[])
    return AgentResult(ok=True, data=data, attempts=1, duration_s=1.0, logs=[])


class FakeVerifyScripts:
    """swit's release gate without swit (fake-agent runs, page demos)."""

    def check(self, project_file: Any, mode: str, rounds: list[str]) -> tuple[int, str]:
        return 0, f"（假）check --mode {mode} 通过"

    def convert(self, src: Any, out_dir: Any) -> tuple[str, str]:
        """An old-format template "converted": a copy with the new extension (no Word / Excel needed)."""
        import shutil
        from pathlib import Path
        src, out_dir = Path(src), Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / (src.stem + (".docx" if src.suffix.lower() == ".doc" else ".xlsx"))
        shutil.copyfile(src, dst)
        return dst.as_posix(), ""


def fake_verify_runner(agent: str, spec: Any, prompt: str, *, workdir: Any, timeout_s: float, schema: dict[str, Any],
                       log_base: Any, policy: Any = None, rules: Any = None, retries: int = 1, on_event: Any = None,
                       stop_requested: Any = None) -> Any:
    """A verification step without an agent: writes the result files swuv / swit would (coverage.json, static.json,
    reports; the deliverables due for the mode) so the workbench can read and judge them."""
    import json
    import re
    from pathlib import Path

    from orchestrator.agents import AgentResult
    job = json.loads(Path(re.search(r"任务文件：(\S+?)。", prompt).group(1)).read_text(encoding="utf-8"))
    if job["kind"] == "ut":
        ws = Path(job["workspace"])
        (ws / "report").mkdir(parents=True, exist_ok=True)
        t = job["coverage_targets"]
        (ws / "ut_spec.json").write_text(json.dumps({"component": job["module"]["name"], "output_dir": job["output_dir"],
                                                     "asil": job["asil"], "coverage_targets": t}), encoding="utf-8")
        (ws / "coverage.json").write_text(json.dumps({"statement": 1.0, "branch": 1.0, "tests_run": 6, "executed": 5,
                                                      "selected": 5, "passed": 5, "failed": 0}), encoding="utf-8")
        (ws / "static.json").write_text(json.dumps({"misra_ok": True, "cyclomatic_ok": True, "cyclomatic_max_found": 4,
                                                    "cyclomatic_limit": 15}), encoding="utf-8")
        for name in ("unit_verification_report.html", "static_verification_report.html"):
            (ws / "report" / name).write_text("<html><body>（假）报告</body></html>", encoding="utf-8")
        if job["deliverables"]:
            for word in ("用例", "报告", "追溯矩阵"):
                (ws / f"{job['module']['name']}_软件单元测试{word}.xlsx").write_bytes(b"")
        data = {"summary": f"（假）模块 {job['module']['name']} 5 条用例全部通过", "cases": 5, "defects": [],
                "coverage_gaps": [], "notes": ""}
        return AgentResult(ok=True, data=data, attempts=1, duration_s=1.0, logs=[])
    pf = Path(job["project_file"])
    cfg = json.loads(pf.read_text(encoding="utf-8"))
    defaults = json.loads((Path(__file__).resolve().parent.parent / "skills" / "swit" / "assets"
                           / "swit_project.defaults.json").read_text(encoding="utf-8"))
    names = defaults["output"]["names"]
    mode = job["mode"]
    rounds = ["1", "R1"] if mode == "regression" else ["1"]
    from orchestrator.verify import IT_DUE
    for key in IT_DUE[mode]:
        (pf.parent / names[key].format(project=cfg["project"]["name"], round=rounds[-1])).write_bytes(b"")
    base = pf.parent / "swit_ws" / "baseline"
    base.mkdir(parents=True, exist_ok=True)
    sad = cfg["sad"]["path"]
    if sad and Path(sad).is_file() and not (base / "arch_model.json").exists():
        from orchestrator.verify import sha256
        (base / "arch_model.json").write_text(json.dumps({"meta": {"sha256": sha256(sad)}, "components": []}),
                                              encoding="utf-8")
    data = {"mode": mode, "rounds": rounds, "summary": "（假）集成测试 6 条用例，5 条通过，1 条转 SWE.6 判 NA",
            "cases": {"total": 6, "executed": 5, "passed": 5, "failed": 0, "na": 1},
            "function_coverage": 0.95, "call_coverage": 0.9, "resources": "（假）没有选 map，资源类用例标 TBD",
            "failures": [], "na": [{"id": "SWIT-00006", "title": "任务执行时间", "why": "依赖目标硬件，转 SWE.6"}],
            "notes": ""}
    return AgentResult(ok=True, data=data, attempts=1, duration_s=1.0, logs=[])


# ------------------------------------------------------------------ 集成板块 (IN-xxx)
class FakeIntegrateScripts:
    """The integration board's scripts without tools: a build that always passes and leaves a release file, swit's
    gate that passes, conversion by copying, the SAD mode from the workspace only, pushes that are recorded."""

    def __init__(self, build_codes: list[int] | None = None):
        self.build_codes = list(build_codes or [])
        self.pushed: list[tuple[str, str]] = []

    def build(self, wt: Any, command: str, clean: str, timeout_s: float, log: Any) -> Any:
        from pathlib import Path
        from orchestrator.gitops import BuildResult
        code = self.build_codes.pop(0) if self.build_codes else 0
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        Path(log).write_text(f"$ {command}\n（假）编译{'通过' if code == 0 else '失败：error: x undeclared'}\n", encoding="utf-8")
        if code == 0:
            out = Path(wt) / "build"
            out.mkdir(exist_ok=True)
            (out / "fw.hex").write_text(":00000001FF\n", encoding="utf-8")
        return BuildResult(code, 0.1, Path(log), "（假）编译" + ("通过" if code == 0 else "失败：error: x undeclared"))

    def check(self, project_file: Any, mode: str, rounds: list[str]) -> tuple[int, str]:
        return 0, f"（假）check --mode {mode} 通过"

    def convert(self, src: Any, out_dir: Any) -> tuple[str, str]:
        return FakeVerifyScripts().convert(src, out_dir)

    def sad_mode(self, h: Any, out: Any, sad: str) -> tuple[str, str]:
        from orchestrator.verify import detect_mode
        return detect_mode(out, sad, None)

    def release(self, args: list[str]) -> tuple[int, str]:
        """swit's delivery mode without Office: init by swit's own make_job, a one-field draft, outputs copied from
        their bases, a gate that fails while the draft still has 【待填】."""
        import json
        from pathlib import Path
        from orchestrator import integrate as iz
        sub, a = args[0], {}
        it = iter(args[1:])
        for k in it:
            a.setdefault(k, []).append(next(it, ""))
        one = lambda k: (a.get(k) or [""])[0]                                   # noqa: E731
        self.release_calls = getattr(self, "release_calls", []) + [list(args)]
        jd = Path(one("--job-dir")) if sub == "init" else Path(one("--job")).parent
        jd.mkdir(parents=True, exist_ok=True)
        if sub == "init":
            job = iz._release_job_module().make_job(one("--kind"), one("--version"), one("--templates"), one("--prev-dir"),
                                                    out=one("--out"), files=a.get("--file") or [],
                                                    prev_ref=one("--prev-ref"), prev_commit=one("--prev-commit"))
            (jd / "release_job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
            return (1 if job["problems"] else 0), "（假）release init"
        job = json.loads((jd / "release_job.json").read_text(encoding="utf-8"))
        if sub == "facts":
            (jd / "release_facts.json").write_text("{}", encoding="utf-8")
            content = {"docs": {d["kind"]: {"fields": {"content_after": "【待填：修改后内容】"}} for d in job["docs"]},
                       "carried": [{"doc": d["kind"], "field": "project_no", "label": "项目编号", "value": "（假）P-1"}
                                   for d in job["docs"]], "notes": []}
            (jd / "release_content.json").write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
            return 0, "（假）release facts"
        out = Path(job["out_dir"])
        if sub == "build":
            out.mkdir(parents=True, exist_ok=True)
            outs = []
            for d in job["docs"]:
                dst = out / f"{Path(d['base']).stem}_{job['version']}{Path(d['base']).suffix}"
                dst.write_bytes(Path(d["base"]).read_bytes())
                outs.append({"kind": d["kind"], "title": d["title"], "output": dst.as_posix(), "filled": dst.as_posix()})
            (jd / "release_build.json").write_text(json.dumps({"outputs": outs, "notes": [], "problems": []},
                                                              ensure_ascii=False), encoding="utf-8")
            return 0, "（假）release build"
        content = json.loads((jd / "release_content.json").read_text(encoding="utf-8"))
        build = json.loads((jd / "release_build.json").read_text(encoding="utf-8"))
        todo = "【待填" in json.dumps(content, ensure_ascii=False)
        report = {"ok": not todo, "failures": ["还没写：content_after"] if todo else [],
                  "tbd": [{"where": "crc_of_data", "what": "【TBD-待补充：J-Flash 读取的 CRC of data】"}],
                  "carried": content.get("carried") or [], "skipped": job.get("skipped") or [], "notes": [],
                  "outputs": [{"title": o["title"], "output": o["output"]} for o in build["outputs"]], "warnings": []}
        (jd / "release_check.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        return (1 if todo else 0), "（假）release check " + ("FAIL" if todo else "PASS")

    def push(self, repo: Any, remote: str, branch: str) -> None:
        self.pushed.append((remote, branch))

    def push_tag(self, repo: Any, remote: str, tag: str) -> None:
        self.pushed.append((remote, f"tag:{tag}"))


def fake_integrate_runner(agent: str, spec: Any, prompt: str, *, workdir: Any, timeout_s: float, schema: dict[str, Any],
                          log_base: Any, policy: Any = None, rules: Any = None, retries: int = 1, on_event: Any = None,
                          stop_requested: Any = None) -> Any:
    """The integration board's agent steps without an agent (the step is the log's name): conflicts resolved by
    keeping both sides, a fix that adds a comment, unit test result files, swit (as the verification fake) and the
    delivery documents copied from their templates."""
    import json
    import re
    import shutil
    import subprocess
    from pathlib import Path

    from orchestrator.agents import AgentResult
    step = Path(log_base).name.split(".")[0]
    wd = Path(workdir)

    def ok(data: dict[str, Any]) -> Any:
        return AgentResult(ok=True, data=data, attempts=1, duration_s=0.5, logs=[])
    if step == "resolving":
        files = re.findall(r"^- `(.+?)`$", prompt, re.M)
        for f in files:
            p = wd / f
            text = p.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            p.write_text("".join(x for x in text if not x.startswith(("<<<<<<< ", "=======", ">>>>>>> "))), encoding="utf-8")
        return ok({"summary": f"（假）保留两边的改动，解决了 {len(files)} 个文件的冲突",
                   "files": [{"path": f, "how": "两边都保留"} for f in files], "needs_human": "", "notes": ""})
    if step == "fixing":
        tracked = subprocess.run(["git", "-C", str(wd), "ls-files", "*.c"], capture_output=True, text=True).stdout.split()
        target = wd / (tracked[0] if tracked else "fix.c")
        with open(target, "a", encoding="utf-8") as f:
            f.write("/* (fake) integration fix */\n")
        return ok({"summary": "（假）修正了导致问题的代码", "cause": "（假）两个分支的改动组合后的问题",
                   "changes": [target.relative_to(wd).as_posix()], "needs_human": "", "notes": ""})
    if step == "unit_verify":
        mods = re.findall(r"^- `([^`]+)`：源码 `", prompt, re.M)
        ut_root = re.search(r"在 `(.+?)/<模块>/` 下更新并执行单元测试", prompt).group(1)
        swdd_dir = re.search(r"更新 `(.+?)/<模块>/` 下的 SWDD", prompt).group(1)
        for m in mods:
            ws = wd / ut_root / m
            ws.mkdir(parents=True, exist_ok=True)
            (ws / "coverage.json").write_text(json.dumps({"statement": 1.0, "branch": 1.0, "executed": 4, "tests_run": 4,
                                                          "passed": 4, "failed": 0}), encoding="utf-8")
            (ws / "static.json").write_text(json.dumps({"misra_ok": True, "cyclomatic_ok": True}), encoding="utf-8")
            (ws / "ut_spec.json").write_text(json.dumps({"coverage_targets": {"statement": 1.0, "branch": 1.0}}),
                                             encoding="utf-8")
            sd = wd / swdd_dir / m
            sd.mkdir(parents=True, exist_ok=True)
            (sd / f"{m}_Software_Detailed_Design_Document_EN.md").write_text(f"# {m}（假）\n", encoding="utf-8")
        return ok({"summary": f"（假）{len(mods)} 个模块的单元测试通过", "passed": True, "design_deviation": [],
                   "modules": [{"module": m, "coverage_gaps": [], "defects": []} for m in mods], "notes": []})
    if step == "gen_it":
        return fake_verify_runner(agent, spec, prompt, workdir=workdir, timeout_s=timeout_s, schema=schema,
                                  log_base=log_base)
    if step == "it_analysis":
        # the failed cases as one problem; the not-run ones left for the workbench to group by their reason class
        failed = re.findall(r"^- `([^`]+)`.*?：\*\*失败\*\*", prompt, re.M)
        return ok({"summary": f"（假）{len(failed)} 条失败是同一个原因",
                   "problems": [{"title": "（假）代码没有按 SAD 实现", "cases": failed, "cause": "（假）分析",
                                 "suggestion": "code", "why": "（假）"}] if failed else []})
    if step == "doc_fix":
        files = re.findall(r"「增量更新模式」修改 `(.+?)`", prompt)
        for f in files:
            with open(f, "a", encoding="utf-8") as fh:
                fh.write("\n（假）按集成测试审核意见修改\n")
        return ok({"summary": f"（假）改了 {len(files)} 份文档", "changes": files, "notes": ""})
    if step == "gen_docs":
        # swit's delivery mode: the agent writes the 【待填】 of the draft (the workbench builds and checks)
        m = re.search(r"内容草稿：`(.+?)`", prompt)
        if m and Path(m.group(1)).is_file():
            p = Path(m.group(1))
            p.write_text(p.read_text(encoding="utf-8").replace("【待填：修改后内容】", "（假）本次变更"), encoding="utf-8")
        return ok({"summary": "（假）交付文件内容已写好", "files": [], "tbd": ["接收人"]})
    return AgentResult(ok=False, error=f"（假）没有这一步：{step}", error_kind="agent_error", attempts=1, duration_s=0.0,
                       logs=[])
