"""Real agent steps (step 4). One method per step: build the prompt, call the agent, post-process.

4a: design_a / design_b / review_a / review_b   (implemented)
4b: doc_update                                  (implemented)
4c: develop, code_review                        (implemented)
4d: unit_verify                                 (implemented)

Design and review run in a read-only snapshot of the target branch (both proposals and both reviews
see the same commit). Proposal texts come back inside the JSON result and are written by the
orchestrator to <home>/private/proposals; reviewers get both texts inline, never a path.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from orchestrator import callgraph, code_review, control, gitops, models, projects, quota, scope, srs_check
from orchestrator.models import run_fields
from orchestrator.agents import (QUOTA, STOPPED, TIMEOUT, AgentResult, AgentSpec, EventCallback, StepPolicy, fail_text,
                                 run_agent, short_fail, spec_from_config)
from orchestrator.config import CODE_ROOT, Home
from orchestrator.machine import Outcome
from orchestrator.store import KIND_LABEL, SKIP_SHORT, kind_of, merges, now_iso, skips

PROMPTS = CODE_ROOT / "prompts"
SCHEMAS = CODE_ROOT / "schemas"

READ_ONLY = StepPolicy(allowed_tools=["Read", "Glob", "Grep"],
                       disallowed_tools=["Edit", "Write", "NotebookEdit", "Bash", "WebFetch", "WebSearch"],
                       codex_sandbox="read-only")
WRITE_DOCS = StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Edit", "Write", "Skill",
                                       "Bash(python *)", "Bash(python3 *)"],
                        disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"],
                        codex_sandbox="workspace-write")
SCORE_DIMS = ["requirement_fit", "architecture", "change_scope", "risk", "testability"]
DOC_NAMES = {"srs": "软件需求规范（SRS）", "sad": "软件架构设计（SAD）"}
DOC_SKIP = {"srs": "swe1", "sad": "swe2"}               # the process whose skipping leaves the document alone
SKIP_EFFECT = {"swe1": "不更新 SRS", "swe2": "不更新 SAD", "swe3": "不生成、不更新 SWDD", "swe4": "不做单元验证"}
ATTACH_DIR = ".req-attachments"
BUILD_WORK_DIR = ".req-build"          # 编译适配 writes its build script here (excluded from git)
REFERENCE_MAX_CHARS = 40000
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
BUG_NOTES = {
    "review": ("**这是问题修复**：`requirement_fit` 评根因是否找准（有没有代码依据）、修复是否彻底（同类代码路径是否一并处理），"
               "`change_scope` 越小越好。同时核对两份方案对\"是否需要更新 SRS / SAD\"的判断（方案末尾的\"文档影响\"）："
               "只是代码实现与已有需求、设计不符时不需要更新；判断错了写进 `must_fix`。\n\n"),
    "develop": ("**这是问题修复**：先按方案在代码里确认根因（触发条件、出错位置），再修改；改动限于修复本问题和方案列出的同类缺陷，"
                "不顺带重构，不改变无关行为。\n\n"),
    "unit_verify": ("**这是问题修复**：确保至少有一个用例覆盖本问题的触发条件（复现场景，见上文的复现步骤），"
                    "并在 `notes` 里写明是哪个用例。\n\n"),
}


def configured_docs(project: dict[str, Any]) -> dict[str, str]:
    docs = project.get("docs") or {}
    return {k: Path(docs[k]).as_posix() for k in DOC_NAMES if docs.get(k)}


def docs_to_update(project: dict[str, Any], req: dict[str, Any], side: str = "") -> dict[str, str]:
    """The documents doc_update changes for this item when proposal `side` (default: the selected one) is carried
    out: the project's, minus the skipped ones, and for a bug fix only those the analysis says it changes."""
    s = skips(req)
    docs = {k: v for k, v in configured_docs(project).items() if DOC_SKIP[k] not in s}
    if kind_of(req) == "bug":
        impact = ((req.get("design") or {}).get(side or req.get("selected_proposal") or "") or {}).get("doc_impact") or {}
        docs = {k: v for k, v in docs.items() if impact.get(k)}
    return docs


def plan_after_approval(project: dict[str, Any], req: dict[str, Any], side: str) -> list[str]:
    """What runs once proposal `side` is approved, for the confirmation dialog: only the steps that will do something
    with this item's settings (lesson 59: a fixed text listed steps the item skips)."""
    docs, s = docs_to_update(project, req, side), skips(req)
    out = ["建临时分支"]
    if docs:
        out.append("更新 " + " / ".join(k.upper() for k in docs))
    out.append("编码")
    if not projects.effective_build(project, req)[0]:
        out.append("编译适配")
    out.append("编译门禁")
    if "swe3" not in s:
        out.append("更新 SWDD" if "swe4" in s else "SWDD 与单元验证")
    out.append("合并与推送" if merges(req) else "整理并推送临时分支 → 待验收（验收时决定是否合并）")
    return out


def doc_impact_text(impact: dict[str, Any] | None) -> str:
    """'需要更新 SAD（理由）' / '不需要更新 SRS / SAD（理由）' for proposals, the review summary and notifications."""
    if not impact:
        return "未说明"
    need = [k.upper() for k in ("srs", "sad") if impact.get(k)]
    reason = f"（{impact['reason']}）" if impact.get("reason") else ""
    return (f"需要更新 {' 和 '.join(need)}" if need else "不需要更新 SRS / SAD") + reason


def software_text(related: bool, reason: str = "") -> str:
    """'需要改动本工程软件' / '与软件无关（理由）' for proposals, the review summary and the review page."""
    text = "需要改动本工程软件" if related else "与软件无关，不需要改动本工程代码"
    return text + (f"（{reason}）" if reason else "")


def render(template: str, **values: Any) -> str:
    """Replace {{name}} placeholders (braces in Markdown/JSON stay untouched)."""
    for k, v in values.items():
        template = template.replace("{{" + k + "}}", str(v))
    return template


def prompt_file(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")


def schema_file(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


def check_module(wt: Path, ut_root: str, m: dict[str, Any],
                 changed: dict[str, set[int]], diff: str) -> tuple[list[str], list[str]]:
    """Verify one module from swuv's own result files instead of trusting the agent's summary.

    Judged on the lines this item changed (`changed`, from git), not on the whole module: the module's
    untouched code is its baseline, reported in the second list but never a failure (lesson 37)."""
    name = m["module"]
    d = wt / ut_root / name
    problems: list[str] = []
    baseline: list[str] = []
    try:
        cov = json.loads((d / "coverage.json").read_text(encoding="utf-8"))
        static = json.loads((d / "static.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FileNotFoundError(f"{name}：缺少或无法读取 static.json / coverage.json（{e}）")
    try:
        targets = json.loads((d / "ut_spec.json").read_text(encoding="utf-8")).get("coverage_targets", {})
    except (OSError, ValueError):
        targets = {}
    executed, failed = cov.get("executed") or 0, cov.get("failed") or 0
    if executed == 0:
        problems.append(f"{name}：没有执行任何测试")
    if failed:
        problems.append(f"{name}：{failed} 个测试失败")
    explained = "\n".join(m.get("coverage_gaps") or [])
    whole = f"整个模块覆盖率：语句 {(cov.get('statement') or 0):.1%}、分支 {(cov.get('branch') or 0):.1%}"

    if "coverage_files" in cov:
        sc = scope.coverage(cov, changed, wt)
        st, bt = targets.get("statement", 1.0), targets.get("branch", 1.0)
        if sc["uncovered"] and st is not None and (
                not sc["line_detail"] or sc["lines_covered"] + 1e-9 < st * sc["lines_total"]):
            where = "；".join(f"{f} 第 {scope.ranges_text(n)} 行" for f, n in sc["uncovered"].items())
            got = f"{sc['lines_covered']}/{sc['lines_total']} 行，" if sc["line_detail"] else ""
            problems.append(f"{name}：本次改动的代码有 {sum(map(len, sc['uncovered'].values()))} 行没有被测试执行"
                            f"（{got}目标 {st:.0%}）：{where}")
        if (bt is not None and sc["branches_total"] and sc["branches_covered"] + 1e-9 < bt * sc["branches_total"]
                and not explained):            # gcov is condition-level; explained short-circuit gaps are accepted
            where = "；".join(f"{f} 第 {scope.ranges_text(n)} 行" for f, n in sc["partial_branches"].items())
            problems.append(f"{name}：本次改动的代码分支覆盖 {sc['branches_covered']}/{sc['branches_total']}"
                            f"（目标 {bt:.0%}），未覆盖的分支在：{where}；不可达的要在 coverage_gaps 里逐条说明")
        for f in sc["no_data"]:
            if Path(f).name.lower() in explained.lower():
                baseline.append(f"{name}：改动的 {f} 没有覆盖率数据，agent 已说明原因")
            else:
                problems.append(f"{name}：改动的源文件 {f} 没有覆盖率数据（没有纳入单元测试构建），"
                                "要纳入测试，或在 coverage_gaps 里说明为什么无法纳入")
        m["changed_scope"] = {k: v for k, v in sc.items() if k not in ("line_detail", "branch_detail")}
        if sc["line_detail"] and sc["branch_detail"]:
            mine = (f"语句 {sc['lines_covered']}/{sc['lines_total']} 行，"
                    f"分支 {sc['branches_covered']}/{sc['branches_total']}")
        else:
            mine = (f"有 {sum(map(len, sc['uncovered'].values()))} 行没有执行"
                    "（coverage.json 没有逐行的已覆盖 / 分支数据，请更新 swuv）")
        baseline.append(f"{name}：{whole}，只作参考；判定按本次改动的代码：{mine}")
    else:                                       # no per-file data: only the module totals can be judged
        for kind in ("statement", "branch"):
            target, got = targets.get(kind, 1.0), cov.get(kind)
            if target is not None and got is not None and got + 1e-9 < target:
                if kind == "branch" and explained:
                    continue
                problems.append(f"{name}：{kind} 覆盖率 {got:.1%} 低于目标 {target:.0%}"
                                "（coverage.json 没有逐文件数据，只能按整个模块判定）")

    ms = scope.misra(static, changed, wt)
    if ms is None:
        if static.get("misra_ok") is False:
            problems.append(f"{name}：MISRA mandatory 违规（{static.get('misra_summary', '')}）")
    else:
        mine, old = ms
        if mine:
            problems.append(f"{name}：本次改动的代码有 MISRA mandatory 违规：{'；'.join(mine)}")
        if old:
            baseline.append(f"{name}：模块原有 {old} 条 MISRA mandatory 违规，不在本次改动的代码里，不计入判定")
    cc = scope.ccn(static, diff)
    if cc is None:
        if static.get("cyclomatic_ok") is False:
            problems.append(f"{name}：圈复杂度超限（最大 {static.get('cyclomatic_max_found')}，"
                            f"限值 {static.get('cyclomatic_limit')}）")
    else:
        mine, old = cc
        if mine:
            problems.append(f"{name}：本次改动的函数圈复杂度超限（限值 {static.get('cyclomatic_limit')}）：{'、'.join(mine)}")
        if old:
            baseline.append(f"{name}：本次没有改动、原本就超过圈复杂度限值的函数：{'、'.join(old)}")
    return problems, baseline


class AgentSteps:
    def __init__(self, cfg: dict[str, Any], home: Home, on_event: EventCallback | None = None,
                 runner: Callable[..., AgentResult] = run_agent):
        self.cfg = cfg
        self.home = home
        self.on_event = on_event
        self.runner = runner              # tests pass a fake

    def __call__(self, step: str, req: dict[str, Any]) -> Outcome:
        handler = {"design_a": self._design, "design_b": self._design,
                   "review_a": self._review, "review_b": self._review,
                   "doc_update": self._doc_update, "develop": self._develop,
                   "code_review": self._code_review,
                   "build_setup": self._build_setup, "unit_verify": self._unit_verify}.get(step)
        if handler is None:
            return Outcome("agent_error", message=f"{step} 还没有接入真实 agent（第 4d 步）")
        return handler(step, req)

    # ---------------------------------------------------------- shared
    def _project(self, req: dict[str, Any]) -> dict[str, Any]:
        return self.cfg["projects"][req["project"]]

    def _snapshot(self, req: dict[str, Any]) -> Path:
        """Pin the design round to one commit of the target branch and return its read-only checkout."""
        p = self._project(req)
        repo = Path(p["repo"])
        base = req["design"].get("base_commit")
        if not base:
            base = gitops.rev(repo, projects.start_point(req, p)[0])
            req["design"]["base_commit"] = base            # saved with the step result
        return gitops.ensure_snapshot(repo, base, Path(p["worktree_root"]))

    @staticmethod
    def _origin(req: dict[str, Any]) -> str:
        """Where the item's worktree was branched from, for the prompts."""
        if req.get("start_branch"):
            return (f"上一轮的临时分支 `{req['start_branch']}`（含上一轮的改动，还没有合并到开发分支 "
                    f"`{req['target_branch']}`）")
        return f"开发分支 `{req['target_branch']}` "

    def _docs(self, req: dict[str, Any]) -> dict[str, str]:
        """The SRS / SAD this project has ({"srs": path, "sad": path}, only those configured). Both are optional:
        without them the requirement is designed and developed from the requirement itself and the code, and no
        document is created or updated."""
        return configured_docs(self._project(req))

    def _skipped_docs(self, req: dict[str, Any]) -> dict[str, str]:
        """The project's documents this item leaves alone because it skips SWE.1 / SWE.2."""
        s = skips(req)
        return {k: v for k, v in self._docs(req).items() if DOC_SKIP[k] in s}

    def _updated_docs(self, req: dict[str, Any]) -> dict[str, str]:
        return docs_to_update(self._project(req), req)

    @staticmethod
    def _skip_line(req: dict[str, Any]) -> str:
        s = skips(req)
        return ("；本任务按设置跳过 " + "、".join(f"{SKIP_SHORT[k]}（{SKIP_EFFECT[k]}）" for k in SKIP_EFFECT if k in s)
                if s else "")

    def _build_cmd(self, req: dict[str, Any]) -> tuple[str, str]:
        """(build command, source) — see projects.effective_build."""
        cmd, _, source = projects.effective_build(self._project(req), req)
        return cmd, source

    def _swdd_dir(self, req: dict[str, Any]) -> str:
        """SWDD folder of this item; recognised in its worktree (before there is one: in its development branch)."""
        p = self._project(req)
        wt = req.get("worktree")
        if wt and Path(wt).is_dir():
            return projects.swdd_dir(p, wt, "HEAD")
        return projects.swdd_dir(p, p.get("repo", ""), projects.item_branch(req, p) if p.get("repo") else "")

    def _context(self, req: dict[str, Any], workspace: str | None = None) -> str:
        p = self._project(req)
        if workspace is None:
            start, own = projects.start_point(req, p)
            where = f"上一轮的临时分支 `{own}`（还没有合并到开发分支）" if own else f"开发分支 `{projects.item_branch(req, p)}` "
            workspace = (f"当前目录是目标工程 `{req['project']}` 在{where}上的只读快照"
                         f"（提交 `{req['design']['base_commit'][:12]}`）。")
        kind = kind_of(req)
        docs = self._docs(req)
        missing = [DOC_NAMES[k] for k in DOC_NAMES if k not in docs]
        parts = [f"{DOC_NAMES[k]}：`{v}`" for k, v in docs.items()]
        if missing:
            parts.append(f"本工程没有{'、'.join(missing)}：以{KIND_LABEL[kind]}本身和现有代码为依据，流程中不新建、不更新"
                         + ("这份文档" if len(missing) == 1 else "这些文档"))
        swdd = self._swdd_dir(req)
        docs_line = "；".join(parts) + f"；软件详细设计目录：`{swdd}`" + self._skip_line(req) + "。"
        cmd, source = self._build_cmd(req)
        build_line = (f"`{cmd}`" + ("（由编译适配生成）" if source == "build_setup" else "")) if cmd \
            else "还没有（开发完成后，由编译适配步骤确定）"
        criteria = "\n".join(f"{i}. {c}" for i, c in enumerate(req["acceptance_criteria"], 1)) or "（未提供）"
        fields = self._fields(req)
        description = req["description"] or "（无补充描述）"
        if kind == "bug":
            description = f"### {fields.get('description', {}).get('label', '问题现象')}\n\n{description}"
        sections = "".join(f"### {fields[k]['label']}\n\n{v}\n\n" for k, v in (req.get("attributes") or {}).items()
                           if fields.get(k, {}).get("type") == "textarea")
        notes = req.get("human_notes") or []
        if notes:
            sections += ("### 人工补充说明（流程中恢复 / 继续时填写，代表需求方的决定，按它执行）\n\n"
                         + "\n".join(f"- {n['note']}（{n['when']}时）" for n in notes) + "\n\n")
        return render(prompt_file("_context.md"),
                      kind_label=KIND_LABEL[kind], id=req["id"], title=req["title"], source=self._source(req),
                      description=description, sections=sections, attachments=self._attachment_lines(req),
                      criteria=criteria, workspace=workspace, docs_line=docs_line, build_line=build_line,
                      module_roots="、".join(f"`{r}`" for r in self._roots(req)) or "（未配置）")

    def _roots(self, req: dict[str, Any]) -> list[str]:
        p = self._project(req)
        return projects.module_roots(p, p.get("repo") or "", projects.item_branch(req, p))

    def _fields(self, req: dict[str, Any]) -> dict[str, dict[str, Any]]:
        from orchestrator.reqsheet import load_fields
        return {f["key"]: f for f in load_fields(self.home, kind_of(req))}

    def _source(self, req: dict[str, Any]) -> str:
        """External ID and the short template attributes (type, ASIL, severity, ...) as a list; multi-line fields
        (reproduction steps, expected result, logs) become their own sections in _context."""
        from orchestrator.reqsheet import ID_LABEL
        fields = self._fields(req)
        lines = [f"- {ID_LABEL[kind_of(req)]}：{req['source_req_id']}"] if req.get("source_req_id") else []
        lines += [f"- {fields.get(k, {}).get('label', k)}：{v}" for k, v in (req.get("attributes") or {}).items()
                  if fields.get(k, {}).get("type") != "textarea"]
        return ("\n" + "\n".join(lines) + "\n") if lines else ""

    # ---------------------------------------------------------- attachments
    @staticmethod
    def _attachment_lines(req: dict[str, Any]) -> str:
        items = req.get("attachments") or []
        if not items:
            return ""
        lines = []
        for a in items:
            image = Path(a["name"]).suffix.lower() in IMAGE_EXTS
            lines.append(f"- `{ATTACH_DIR}/{a['name']}`" + ("（图片，可以直接查看）" if image else ""))
        return "\n### 附件（只读，已放在当前目录下）\n\n" + "\n".join(lines) + "\n"

    def _place_attachments(self, req: dict[str, Any], workdir: Path) -> None:
        """Copy the work item's attachments into the agent's workspace (agents must not read the home folder).
        The folder is excluded from git, so it is never committed and never counts as a change."""
        items = req.get("attachments") or []
        if not items:
            return
        gitops.ensure_excludes(Path(self._project(req)["repo"]), [f"{ATTACH_DIR}/"])
        dest = Path(workdir) / ATTACH_DIR
        dest.mkdir(parents=True, exist_ok=True)
        for a in items:
            src = self.home.attachments / a["file"]
            if src.is_file() and not (dest / a["name"]).exists():
                shutil.copyfile(src, dest / a["name"])

    @staticmethod
    def _images(req: dict[str, Any], workdir: Path) -> list[str]:
        """The image attachments in the workspace, handed to Codex with the prompt (lesson 61). Claude opens them itself."""
        paths = [f"{ATTACH_DIR}/{a['name']}" for a in req.get("attachments") or []
                 if Path(a["name"]).suffix.lower() in IMAGE_EXTS]
        return [p for p in paths if (Path(workdir) / p).is_file()]

    def _call(self, step: str, req: dict[str, Any], prompt: str, rules: str, schema: dict[str, Any],
              workdir: Path, policy: StepPolicy, log_name: str | None = None,
              fix: bool = False) -> tuple[AgentResult, dict[str, Any]]:
        """log_name defaults to <step>.r<round> (design/review); later steps pass <step>.<n>. fix: a round of correcting
        what a check found (after a pause at the account's limit the check says anew what is left)."""
        agent = models.agent_for(self.cfg, f"dev.{step}")
        review = step == code_review.STEP
        self._place_attachments(req, workdir)
        policy = replace(policy, images=self._images(req, workdir))
        runs = self.home.runs
        if not log_name:
            log_name = f"{step}.r{req['design']['round']}"
            if quota.going_on(runs, req["id"]):        # the log of the part before the pause is kept
                log_name += f".{sum(1 for r in req['runs'] if r['step'] == step) + 1}"
        log_base = runs / req["id"] / log_name
        res = quota.call(runs, req["id"], step + (".fix" if fix else ""), self.runner,
                          agent, self._spec(step, agent), prompt, once=not fix, again=review, workdir=workdir,
                          timeout_s=self.cfg.get("timeouts", {}).get(
                              step, 2400 if step == "build_setup" else code_review.TIMEOUT_S if review else 1200),
                          schema=schema, log_base=log_base, policy=policy, rules=rules,
                          retries=self.cfg.get("agent_retry", 1), on_event=self.on_event,
                          stop_requested=lambda: control.pending(self.home.runs, req["id"]) is not None)
        run = {"agent": agent, "attempts": res.attempts, "duration_s": res.duration_s, "logs": res.logs,
               "session_id": res.session_id, "usage": res.usage, "cost_usd": res.cost_usd, **run_fields(res)}
        warnings = self._isolation_check(res.logs)
        if warnings:
            run["isolation_warnings"] = warnings
        return res, run

    def _spec(self, step: str, agent: str) -> AgentSpec:
        return spec_from_config(self.cfg, agent, f"dev.{step}")

    def _isolation_check(self, logs: list[str]) -> list[str]:
        """The agent must never touch the orchestrator's home (other proposals, other reviews, results)."""
        needles = {self.home.root.as_posix().lower(), str(self.home.root).lower(),
                   str(self.home.root).lower().replace("\\", "\\\\")}
        hits = []
        for log in logs:
            if not log.endswith(".jsonl") or not Path(log).exists():
                continue
            text = Path(log).read_text(encoding="utf-8", errors="replace").lower()
            if any(n in text for n in needles):
                hits.append(f"{Path(log).name} 中出现了工作目录路径 {self.home.root}，请检查 agent 是否读取了不该读的文件")
        return hits

    @staticmethod
    def _failed(res: AgentResult, run: dict[str, Any]) -> Outcome:
        if res.error_kind == STOPPED:
            return Outcome("stopped", message="已按人工请求停止", run=run)
        if res.error_kind == QUOTA:                    # the machine pauses the item until the limit is over
            return Outcome("quota", quota.paused_until(res, run.get("step", "")), short_fail(res), run)
        kind = "timeout" if res.error_kind == TIMEOUT else "agent_error"
        return Outcome(kind, message=fail_text(res, "恢复任务"), run=run)

    # ---------------------------------------------------------- 4a: design
    def _design(self, step: str, req: dict[str, Any]) -> Outcome:
        side = "A" if step == "design_a" else "B"
        workdir = self._snapshot(req)
        rnd = req["design"]["round"]
        rework = ""
        if rnd > 1 and req["previous_rounds"]:
            prev = req["previous_rounds"][-1]
            merged = prev.get("after_merge")
            # Reopened at acceptance: both designers start from the proposal that was implemented and merged.
            own = prev.get("selected_proposal") if merged else side
            prev_file = (prev.get("design", {}).get(own or side) or {}).get("file")
            previous = Path(prev_file).read_text(encoding="utf-8") if prev_file and Path(prev_file).exists() else "（上一轮方案缺失）"
            if merged:
                files = "、".join(f"`{f}`" for f in merged.get("changed_files") or []) or "（未记录）"
                target = merged.get("target_branch") or ""
                if merged.get("merged") is False:
                    done, where = "已经完成（没有合并）", (f"提交在临时分支 `{merged.get('feature_branch')}`（提交 "
                                  f"`{(merged.get('commit') or '')[:12]}`），没有合并进开发分支 `{target}`")
                else:
                    done, where = "已经合入", f"合入开发分支 `{target}`（合并提交 `{(merged.get('merge_commit') or '')[:12]}`）"
                rework = render(prompt_file("design_reopen.md"), round=rnd, comment=prev.get("comment", ""),
                                previous=previous, selected=own or "?", done=done, where=where, changed_files=files)
            else:
                rework = render(prompt_file("design_rework.md"), round=rnd, comment=prev.get("comment", ""), previous=previous)
        bug = kind_of(req) == "bug"
        prompt = render(prompt_file("design_bug.md" if bug else "design.md"), context=self._context(req), rework=rework)
        rules = render(prompt_file("rules_readonly.md"), role="软件问题分析工程师" if bug else "软件设计工程师")
        res, run = self._call(step, req, prompt, rules, schema_file("design.json"), workdir, READ_ONLY)
        if not res.ok:
            return self._failed(res, run)

        d = res.data or {}
        have = self._docs(req)
        impact = {k: bool(d["doc_impact"].get(k)) and k in have for k in DOC_NAMES}    # no document -> nothing to update
        impact["reason"] = d["doc_impact"].get("reason", "")
        path = self.home.proposals / req["id"] / f"r{rnd}" / f"{side}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        related = d.get("software_related", True) is not False
        # The structured judgements are appended so reviewers and the human see exactly what later steps follow.
        path.write_text(d["proposal_md"].rstrip() + "\n\n---\n\n> 文档影响：" + doc_impact_text(impact) + "\n"
                        + "> 软件相关性：" + software_text(related, d.get("software_reason", "")) + "\n",
                        encoding="utf-8")
        data = {"file": path.as_posix(), "summary": d["summary"], "modules": d["modules"], "files": d["files"],
                "branch_slug": d.get("branch_slug", ""), "doc_impact": impact, "base_commit": req["design"]["base_commit"], "chars": len(d["proposal_md"]),
                "software_related": related, "software_reason": d.get("software_reason", "")}
        return Outcome("ok", data, f"方案 {side} 完成" + ("（判断与软件无关）" if not related else "")
                       + f"：{d['summary'][:80]}", run)

    # ---------------------------------------------------------- 4a: review
    def _review(self, step: str, req: dict[str, Any]) -> Outcome:
        workdir = self._snapshot(req)
        texts = {}
        for side in ("A", "B"):
            f = (req["design"].get(side) or {}).get("file")
            if not f or not Path(f).exists():
                return Outcome("agent_error", message=f"找不到方案 {side} 的文件：{f}")
            texts[side] = Path(f).read_text(encoding="utf-8")
        prompt = render(prompt_file("review.md"), context=self._context(req),
                        proposal_a=texts["A"], proposal_b=texts["B"],
                        kind_note=BUG_NOTES["review"] if kind_of(req) == "bug" else "")
        rules = render(prompt_file("rules_readonly.md"), role="设计评审专家")
        res, run = self._call(step, req, prompt, rules, schema_file("review.json"), workdir, READ_ONLY)
        if not res.ok:
            return self._failed(res, run)

        d = dict(res.data or {})
        d["agent"] = run["agent"]                      # who wrote it: chosen on the page 模型设置
        d["totals"] = {s: sum(d["scores"][s][k] for k in SCORE_DIMS) for s in ("A", "B")}
        t = d["totals"]
        return Outcome("ok", d, f"推荐方案 {d['recommend']}（A {t['A']} 分 / B {t['B']} 分，满分 50）", run)

    # ---------------------------------------------------------- 4b: doc_update
    def _doc_update(self, step: str, req: dict[str, Any]) -> Outcome:
        docs = self._docs(req)
        sel = req["selected_proposal"]
        bug = kind_of(req) == "bug"
        if not docs:
            msg = f"本工程没有 SRS / SAD，跳过文档更新（以{KIND_LABEL[kind_of(req)]}和现有代码为依据开发）"
            return Outcome("ok", {"summary": msg, "skipped": True, "updated_docs": [], "warnings": []}, msg)
        impact = (req["design"].get(sel) or {}).get("doc_impact") or {}
        if bug:
            # A bug fix updates only the documents the approved analysis says it changes (often none).
            docs = {k: v for k, v in docs.items() if impact.get(k)}
            if not docs:
                msg = f"问题修复不涉及需求 / 架构变更（方案 {sel}：{impact.get('reason') or '未说明理由'}），跳过文档更新"
                return Outcome("ok", {"summary": msg, "skipped": True, "updated_docs": [], "warnings": []}, msg)
        skipped = self._skipped_docs(req)          # SWE.1 / SWE.2 skipped when the item was created
        docs = {k: v for k, v in docs.items() if k not in skipped}
        if not docs:
            msg = (f"按任务设置跳过 {'、'.join(SKIP_SHORT[DOC_SKIP[k]] for k in skipped)}，"
                   f"不更新 {' / '.join(k.upper() for k in skipped)}")
            return Outcome("ok", {"summary": msg, "skipped": True, "updated_docs": [], "warnings": []}, msg)
        srs, sad = docs.get("srs"), docs.get("sad")
        wt = Path(req["worktree"])
        f = (req["design"].get(sel) or {}).get("file")
        if not f or not Path(f).exists():
            return Outcome("agent_error", message=f"找不到选定方案 {sel} 的文件：{f}")
        must_fix = self._review_guidance(req, sel)

        workspace = (f"当前目录是本需求的 worktree（分支 `{req['feature_branch']}`，从{self._origin(req)}拉出），"
                     f"直接在这里修改文件。")
        side = projects.trace_list_of(srs)         # the SRS's 追溯清单, only one that is there already
        side = side if side and (wt / side).is_file() else ""
        steps = []
        if srs:
            steps.append(f'调用 `srs-generator` skill，按其中的"增量更新模式"修改 `{srs}`'
                         + (f"，它的追溯清单 `{side}` 同步更新。" if side else "。"))
        if sad:
            if srs:
                trace = "，追溯以第 1 步更新后的 SRS 为准。"
            elif "srs" in skipped:
                trace = (f"。本任务跳过 SWE.1，SRS（`{skipped['srs']}`）不更新、不要修改："
                         "追溯对应本需求和 SRS 里已有的条目。")
            else:
                trace = "。本工程没有 SRS，追溯直接对应本需求。"
            steps.append(("再" if srs else "") + f'调用 `sad-generator` skill，按其中的"增量更新模式"修改 `{sad}`' + trace)
        elif "sad" in skipped:
            steps.append(f"本任务跳过 SWE.2，SAD（`{skipped['sad']}`）不更新，不要修改。")
        steps.append("改完后重新通读一遍改动的部分，确认" + ("SRS 与 SAD 之间、" if srs and sad else "")
                     + "文档与选定方案之间没有矛盾。")
        absent_note = ""
        for k in (k for k in DOC_NAMES if k not in docs):
            why = f"本任务跳过 {SKIP_SHORT[DOC_SKIP[k]]}，不更新 {k.upper()}" if k in skipped else f"本工程没有 {k.upper()}"
            absent_note += (f"- {why}：`{k}` 字段的各列表都填空列表"
                            + (f"，`gates` 写\"{why}\"" if k == "sad" else "") + "。\n")
        prompt = render(prompt_file("doc_update.md"), context=self._context(req, workspace), selected=sel,
                        review_comment=req["review_comment"] or "（无）", must_fix=must_fix,
                        proposal=Path(f).read_text(encoding="utf-8"),
                        doc_names=" " + " 和 ".join(k.upper() for k in docs),
                        steps="\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)), absent_note=absent_note,
                        kind_note=(f"**这是问题修复**：选定方案判断需要更新 {' 和 '.join(k.upper() for k in docs)}"
                                   f"（{impact.get('reason') or '未说明理由'}）。只改与本修复直接相关的需求 / 架构内容，"
                                   "其余内容保持不变。\n\n") if bug else "",
                        trace_id=req.get("source_req_id") or req["id"])
        extra = srs_check.companions(wt / srs, wt) if srs else []      # the 追溯清单 and the SRS's Visio figures
        rules = render(prompt_file("rules_docs.md"), files="、".join(f"`{v}`" for v in [*docs.values(), *extra]))
        n = sum(1 for r in req["runs"] if r["step"] == step) + 1
        res, run = self._call(step, req, prompt, rules, schema_file("doc_update.json"), wt, WRITE_DOCS,
                              log_name=f"{step}.{n}")

        # Whatever the agent did, only the project's documents may change in this step.
        allowed, stray, drawn = set(docs.values()), [], False

        def only_documents() -> list[str]:
            changed = gitops.dirty_files(wt)
            extra.extend(f for f in (srs_check.companions(wt / srs, wt) if srs else []) if f not in extra and drawn)
            odd = [c for c in changed if c not in allowed and c not in extra]
            if odd:
                gitops.discard(wt, odd)
                stray.extend(x for x in odd if x not in stray)
                run["stray_files_discarded"] = stray
            return changed
        changed = only_documents()
        if not res.ok:
            return self._failed(res, run)

        # srs-generator's check: what the change brought in goes back to the agent, not to a person (2026-12-28)
        unchecked, undrawn, failed = "", "", None
        before = gitops.git(wt, "show", f"HEAD:{srs}", check=False).stdout if srs in changed else ""

        def check() -> list[str] | None:
            nonlocal unchecked, undrawn, drawn
            undrawn, drawn = srs_check.draw(wt / srs, before), True         # its figure is one of the files that may change
            found, unchecked = srs_check.findings(wt / srs, before)
            return found

        def fix(found: list[str], k: int) -> dict[str, Any] | None:
            nonlocal failed
            r, more = self._call(step, req, srs_check.fix_prompt(srs, extra, found, context=self._context(req, workspace)),
                                 rules, srs_check.FIX_SCHEMA, wt, WRITE_DOCS, log_name=f"{step}_fix.{n}.{k}", fix=True)
            run["duration_s"] = (run.get("duration_s") or 0) + (more.get("duration_s") or 0)
            run["cost_usd"] = (run.get("cost_usd") or 0) + (more.get("cost_usd") or 0)
            run["logs"] = [*(run.get("logs") or []), *(more.get("logs") or [])]
            only_documents()
            failed = r if not r.ok else None
            return dict(r.data or {}) if r.ok else None
        settled = srs_check.settle(check, fix) if srs in changed else None
        if failed is not None and failed.error_kind in (STOPPED, QUOTA):       # not on to the next step half checked
            return self._failed(failed, run)
        changed = gitops.dirty_files(wt)

        d = dict(res.data or {})
        d["updated_docs"] = sorted(c for c in changed if c in allowed)
        warnings = [f"已撤销文档以外的改动：{', '.join(stray)}"] if stray else []
        if not d["updated_docs"]:
            warnings.append("文档没有任何改动（" + "、".join(docs.values()) + "）")
        if side and srs in changed and side not in changed and (d.get("srs") or {}).get("added"):
            warnings.append(f"SRS 新增了需求，但追溯清单 {side} 没有更新：再生成追溯矩阵前请先补上")
        if settled:
            d["srs_check"] = settled
            note = f"SRS 的改动没有核对（检查脚本没有运行成功：{unchecked}）" if unchecked else srs_check.warning(settled)
            warnings += [x for x in (undrawn, note) if x]
        if d.get("proposal_deviations"):
            # Later steps follow the SAD; make it visible where the SAD left the approved proposal (step 5 lesson).
            warnings.append(f"文档与选定方案有 {len(d['proposal_deviations'])} 处不同：" + "；".join(d["proposal_deviations"]))
        d["warnings"] = warnings
        msg = d["summary"] + ("；" + "；".join(warnings) if warnings else "")
        return Outcome("ok", d, msg, run)

    # ---------------------------------------------------------- 4c: develop
    def _approved(self, req: dict[str, Any]) -> tuple[str, str, str]:
        """(selected side, proposal text, must-fix list as Markdown) for the steps after approval."""
        sel = req["selected_proposal"]
        f = (req["design"].get(sel) or {}).get("file")
        if not f or not Path(f).exists():
            raise FileNotFoundError(f"找不到选定方案 {sel} 的文件：{f}")
        return sel, Path(f).read_text(encoding="utf-8"), self._review_guidance(req, sel)

    @staticmethod
    def _review_guidance(req: dict[str, Any], sel: str) -> str:
        """What the reviews ask of the selected proposal.

        must_fix lists are written for the proposal a reviewer recommended. When the human picks the
        other one, that reviewer's must_fix does not apply, but its comments still discuss the selected
        proposal, so they are handed over in full instead (found in step 5: picking the non-recommended
        proposal used to leave develop with no review guidance at all).
        """
        parts = []
        for key, r in req["reviews"].items():
            who = f"{r.get('agent') or key.removeprefix('by_')} 的评审"
            if r.get("recommend") == sel:
                parts += [f"- {m}（{who}）" for m in r.get("must_fix", [])]
            elif r.get("comments"):
                quoted = "\n".join(f"  > {line}" for line in r["comments"].splitlines())
                parts.append(f"- {who}推荐的是方案 {r.get('recommend')}，没有针对方案 {sel} 列必须处理的问题；"
                             f"下面是它的完整评审意见，其中指出的方案 {sel} 的问题同样要处理：\n{quoted}")
        return "\n".join(parts) or "（无）"

    def _feedback(self, req: dict[str, Any], wt: Path) -> tuple[str, list[str]]:
        """Rework section of the develop prompt, and the files left with conflict markers (if any).

        Only content goes into the prompt, never orchestrator paths (logs live in the home folder).
        """
        fb = req.get("feedback")
        if not fb:
            return "", []
        build, source = self._build_cmd(req)
        data = fb.get("data") or {}
        conflicts: list[str] = []
        if fb["from"] == "build_check":
            reason = "编译门禁失败"
            detail = (f"编译命令 `{build}` 退出码 {data.get('exit_code')}，输出末尾：\n\n```text\n{data.get('tail', '')}\n```\n\n"
                      "先判断失败原因：是代码问题（编译错误、链接错误、新增警告）就修改代码；如果不是代码问题，而是编译环境问题"
                      "（找不到编译工具、文件或路径，编译脚本自身出错，缺少仓库外的依赖等），**不要修改代码**，"
                      "在结果的 `build_env_problem` 里填 `is_env_problem: true` 并写明依据，编排程序会转去做编译适配。")
        elif fb["from"] == "merging":
            conflicts = gitops.merge_in(wt, req["target_branch"])
            if data.get("rebuild_failed"):
                reason = "合并开发分支的最新提交后编译失败"
                detail = (f"编排程序已把开发分支 `{req['target_branch']}` 的最新提交合并进当前分支（尚未提交）。"
                          f"合并后编译失败，输出末尾：\n\n```text\n{data.get('tail', '')}\n```")
            else:
                reason = "合并开发分支时有冲突"
                detail = (f"编排程序已把开发分支 `{req['target_branch']}` 的最新提交合并进当前分支（尚未提交）。")
            if conflicts:
                detail += ("\n\n以下文件有冲突标记（`<<<<<<<` / `=======` / `>>>>>>>`），请逐个解决，"
                           "同时保留开发分支上别人的改动和本需求的改动，并清除全部冲突标记：\n\n"
                           + "\n".join(f"- `{c}`" for c in conflicts))
        elif fb["from"] == "code_review":
            reason = "代码评审没有通过"
            detail = (f"评审发现下面这些必须修改的问题：\n\n{code_review.findings_text(code_review.must_fix(data))}\n\n"
                      + code_review.FIX_RULE)
        elif fb["from"] == "unit_verify":
            reason = "单元验证失败"
            detail = f"缺陷报告：\n\n{fb.get('detail', '')}"
            if req.get("design_deviation"):
                detail += f"\n\n设计偏差：\n\n{req['design_deviation']}"
        else:
            reason, detail = fb["from"], str(fb.get("detail", ""))
        text = render(prompt_file("develop_feedback.md"), count=fb.get("count") or 1, reason=reason, detail=detail)
        return text, conflicts

    def _develop(self, step: str, req: dict[str, Any]) -> Outcome:
        p = self._project(req)
        docs = p.get("docs") or {}
        have = self._docs(req)
        build, source = self._build_cmd(req)
        configured = build                      # configured, or adapted by 编译适配: the agent may run it
        wt = Path(req["worktree"])
        try:
            sel, proposal, must_fix = self._approved(req)
        except FileNotFoundError as e:
            return Outcome("agent_error", message=str(e))
        feedback, conflicts = self._feedback(req, wt)

        names = "、".join(f"`{v}`" for v in have.values())
        bug = kind_of(req) == "bug"
        updated = self._updated_docs(req)          # a bug fix or a skipped SWE.1 / SWE.2 leaves documents untouched
        skipped = self._skipped_docs(req)
        updated_names = "、".join(f"`{v}`" for v in updated.values())
        if have:
            if updated == have:
                doc_basis = f"**设计文档**：{names} 已按本需求更新过，是编码的直接依据。"
            else:
                work = "修复" if bug else "需求"
                doc_basis = (f"**设计文档**：{names} 描述了现有的需求和设计" + ("，修复后的代码要与之一致" if bug else "")
                             + (f"；其中 {updated_names} 已按本次{work}更新。" if updated
                                else "；本次修复不涉及文档变更。" if bug and not skipped else f"；本次{work}没有更新文档。"))
                if skipped:
                    doc_basis += (f"本任务按设置跳过 {'、'.join(SKIP_SHORT[DOC_SKIP[k]] for k in skipped)}，"
                                  f"{'、'.join(f'`{v}`' for v in skipped.values())} 没有按本{work}更新：本{work}新增或改变的内容"
                                  "以选定方案为准。")
            if "sad" in skipped:
                sad_rule = ("SAD 本次没有更新（跳过 SWE.2）：本需求新增或改变的设计以选定方案为准，其余细节按 SAD 的分层和现有"
                            "代码风格自行决定。不要删除现有的公开接口，除非方案明确要求。")
            elif "sad" in have:
                sad_rule = ("SAD 与方案不一致时以 SAD 为准；两者都没写到的细节，按 SAD 的分层和现有代码风格自行决定。"
                            "不要删除现有的公开接口，除非 SAD 明确要求。")
            else:
                sad_rule = "本工程没有 SAD：方案没写到的细节，按现有代码的分层和风格自行决定。不要删除现有的公开接口，除非方案明确要求。"
            read_first = f"{names}和相关源码"
        else:
            doc_basis = "**本工程没有 SRS / SAD**：以需求本身、选定方案和现有代码为依据编码，不新建也不更新设计文档。"
            sad_rule = "方案没写到的细节，按现有代码的分层和风格自行决定。不要删除现有的公开接口，除非方案明确要求。"
            read_first = "相关源码"
        if configured:
            self_build = f"改完后运行 `{build}` 编译自检，有错误或新增警告就修正，直到编译通过。"
            build_rule = f"可以运行编译命令 `{build}` 自检；不要运行其他命令。"
        else:
            self_build = ("工程还没有编译命令（开发完成后由编译适配步骤确定）：不要运行任何命令，`self_build.ran` 填 false。")
            build_rule = "工程还没有编译命令：不要运行任何命令。"
        workspace = (f"当前目录是本需求的 worktree（分支 `{req['feature_branch']}`，从{self._origin(req)}拉出），"
                     + (f"{updated_names} 已更新并提交，" if updated else "") + "直接在这里修改代码。")
        prompt = render(prompt_file("develop.md"), context=self._context(req, workspace), selected=sel,
                        review_comment=req["review_comment"] or "（无）", must_fix=must_fix, proposal=proposal,
                        feedback=feedback, doc_basis=doc_basis, sad_rule=sad_rule, read_first=read_first,
                        self_build=self_build, review_answers=code_review.ANSWERS_FIELD,
                        kind_note=BUG_NOTES["develop"] if bug else "")
        doc_dirs = sorted({Path(v).parent.as_posix() for v in have.values()}
                          | {self._swdd_dir(req)})
        doc_dirs.append(projects.unit_test_root(p))
        rules = render(prompt_file("rules_code.md"), docs="`、`".join(doc_dirs) or "docs", build_rule=build_rule)
        tools = ["Read", "Glob", "Grep", "Edit", "Write"]
        if configured:                    # only a command the user configured may be run by the agent
            tools += [f"Bash({build})", f"Bash({build} *)", f"PowerShell({build})", f"PowerShell({build} *)"]
        policy = StepPolicy(allowed_tools=tools, disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"],
                            codex_sandbox="workspace-write")
        n = sum(1 for r in req["runs"] if r["step"] == step) + 1
        res, run = self._call(step, req, prompt, rules, schema_file("develop.json"), wt, policy, log_name=f"{step}.{n}")
        if conflicts:
            run["conflict_files"] = conflicts

        # Documents belong to doc_update / unit_verify: undo any change the agent made to them.
        changed = gitops.dirty_files(wt)
        swdd_dir, ut_root = self._swdd_dir(req), projects.unit_test_root(p)
        protected = [c for c in changed
                     if c in {Path(docs.get("srs", "")).as_posix(), Path(docs.get("sad", "")).as_posix(),
                              projects.trace_list_of(docs.get("srs"))}
                     or c.startswith(swdd_dir + "/")
                     or c.startswith(ut_root + "/")]
        if protected:
            gitops.discard(wt, protected)
            run["doc_changes_discarded"] = protected
        if not res.ok:
            return self._failed(res, run)
        left = [c for c in conflicts if gitops.has_conflict_markers(wt / c)]
        if left:
            return Outcome("agent_error", message=f"冲突标记没有清除：{', '.join(left)}", run=run)

        d = dict(res.data or {})
        d["changed_files"] = sorted(set(gitops.dirty_files(wt)))
        warnings = [f"已撤销对文档的改动：{', '.join(protected)}"] if protected else []
        if not d["changed_files"]:
            only_answers = (req.get("feedback") or {}).get("from") == "code_review" and d.get("review_answers")
            warnings.append("没有改代码，已回答评审的问题，再评审一次" if only_answers else "没有任何代码改动")
        if d["self_build"]["ran"] and not d["self_build"]["passed"]:
            warnings.append("agent 自检编译未通过")
        env = d.get("build_env_problem") or {}
        if env.get("is_env_problem"):
            warnings.append(f"开发步骤判断上次编译失败是编译环境问题：{env.get('reason', '')}")
        elif not configured:
            warnings.append("工程还没有编译命令，接下来先做编译适配")
        d["warnings"] = warnings
        msg = d["summary"] + ("；" + "；".join(warnings) if warnings else "")
        return Outcome("ok", d, msg, run)

    # ---------------------------------------------------------- 代码评审 (code_review)
    def _review_scope(self, req: dict[str, Any], wt: Path) -> tuple[str, list[str], str]:
        """(commit to compare with, files to review, what was reviewed before): the task's whole change; after a review
        that was passed only what came later, unless the development branch was merged in since (other people's code and
        this change meet anew then)."""
        p = self._project(req)
        docs = p.get("docs") or {}
        skip = [Path(v).as_posix() for v in (docs.get("srs"), docs.get("sad"), projects.trace_list_of(docs.get("srs"))) if v]
        skip += [self._swdd_dir(req), projects.unit_test_root(p), ATTACH_DIR, BUILD_WORK_DIR]
        base = gitops.merge_base(wt, req["target_branch"])
        done = (req.get("artifacts") or {}).get("reviewed") or {}
        later = bool(done.get("commit")) and done.get("base") == base and gitops.is_ancestor(wt, done["commit"], "HEAD")
        since = done["commit"] if later else base
        files = [f for f in gitops.changed_files(wt, since) if code_review.is_code(f, skip)]
        return since, files, done.get("by", "") if later else ""

    def _code_review(self, step: str, req: dict[str, Any]) -> Outcome:
        who = models.agent_for(self.cfg, f"dev.{step}")
        if who is None:
            msg = "模型设置里选了「不评审」，跳过代码评审"
            return Outcome("ok", {"summary": msg, "findings": [], "passed": True, "skipped": True}, msg)
        wt = Path(req["worktree"])
        since, files, before = self._review_scope(req, wt)
        head = gitops.rev(wt, "HEAD")
        last = req["outputs"].get(step) or {}
        if not files:
            if before:                              # the last result stays on the page: it is the one that counts
                msg = "人工放行后代码没有再改，不重复评审" if before == "human" else "上次评审通过后代码没有再改，不重复评审"
                return Outcome("ok", {**last, "passed": True, "unchanged": True}, msg)
            msg = "本次没有改动代码，不需要评审"
            return Outcome("ok", {"summary": msg, "findings": [], "passed": True, "skipped": True}, msg)
        previous = "" if last.get("passed", True) else code_review.previous_text(
            code_review.must_fix(last), (req["outputs"].get("develop") or {}).get("review_answers"))
        spec = self._spec(step, who)
        workspace = (f"当前目录是本{KIND_LABEL[kind_of(req)]}的 worktree（分支 `{req['feature_branch']}`），代码已按选定方案修改并提交，"
                     "还没有编译。")
        focus = f"选定方案的摘要：{summary}" if (summary := ((req.get("design") or {}).get(req.get("selected_proposal") or "")
                                                     or {}).get("summary")) else ""
        if req.get("review_comment"):
            focus += f"\n\n审核意见（代表需求方的决定）：{req['review_comment']}"
        prompt, rules = code_review.request(spec, since, files, context=self._context(req, workspace), focus=focus.strip(),
                                            previous=previous)
        n = sum(1 for r in req["runs"] if r["step"] == step) + 1
        clean = set(gitops.dirty_files(wt))
        res, run = self._call(step, req, prompt, rules, schema_file("code_review.json"), wt, code_review.policy(),
                              log_name=f"{step}.{n}")
        stray = code_review.discard_changes(wt, clean)
        if stray:
            run["stray_files_discarded"] = stray
        if not res.ok:
            out = self._failed(res, run)
            if out.kind == "agent_error":
                out.message += code_review.failed_hint(spec.cli)
            return out
        d = {**code_review.judge(res.data), "commit": head, "since": since, "files": files, "agent": who,
             "cli": spec.cli, "level": code_review.level_of(spec), "at": now_iso()}
        if stray:
            d["warnings"] = [f"已撤销评审时对文件的改动：{', '.join(stray)}"]
        if d["passed"]:
            req["artifacts"]["reviewed"] = {"commit": head, "base": gitops.merge_base(wt, req["target_branch"]),
                                            "by": who, "at": d["at"]}
            return Outcome("ok", d, code_review.verdict(d), run)
        return Outcome("fail", d, f"{code_review.verdict(d)}：\n{code_review.findings_text(code_review.must_fix(d))}", run)

    # ---------------------------------------------------------- 编译适配 (build_setup)
    def _reference(self, b: dict[str, Any]) -> tuple[str, list[str]]:
        """(prompt section, folders the agent may read) for the build reference a person gave on the 项目信息 page:
        a build script / program (file) or a folder, plus free-text notes. Notes from resuming come via _context."""
        parts, dirs = [], []
        ref = (b.get("reference") or "").strip().strip('"')
        if ref:
            path = Path(ref)
            if path.is_file():
                dirs.append(str(path.parent))
                text = gitops.decode_output(path.read_bytes())
                cut = "\n…（后面省略，可以直接读取原文件）" if len(text) > REFERENCE_MAX_CHARS else ""
                parts.append(f"参考编译脚本 / 程序：`{path}`（可以读取它所在的目录）\n\n```text\n"
                             f"{text[:REFERENCE_MAX_CHARS]}{cut}\n```")
            elif path.is_dir():
                dirs.append(str(path))
                names = sorted(x.name + ("/" if x.is_dir() else "") for x in path.iterdir())[:200]
                parts.append(f"参考编译目录：`{path}`（可以读取），内容：" + "、".join(f"`{n}`" for n in names))
            else:
                parts.append(f"填写的参考编译脚本 `{ref}` 不存在：请按工程文件自行判断，并在 `needs_human` 里提醒路径不对。")
        if (b.get("notes") or "").strip():
            parts.append("编译说明：\n\n" + b["notes"].strip())
        if not parts:
            parts.append("没有提供：请从工程文件（如 Makefile、IDE 工程文件、仓库里的编译脚本）判断编译方式。")
        return "\n\n".join(parts), dirs

    def _situation(self, req: dict[str, Any], command: str) -> str:
        """Why 编译适配 runs: no command yet, or the last build failure (its output, never the log's home path)."""
        last = next((r for r in reversed(req["runs"]) if r["step"] == "build_check"), None)
        env = ((req["outputs"].get("develop") or {}).get("build_env_problem") or {})
        if last and last["outcome"] != "ok" and command:
            tail = ""
            for log in last.get("logs") or []:
                if Path(log).is_file():
                    tail = "\n".join(gitops.decode_output(Path(log).read_bytes()).splitlines()[-60:])
            text = f"编译门禁用现有的编译命令 `{command}` 失败了，输出末尾：\n\n```text\n{tail}\n```"
            if env.get("is_env_problem"):
                text += f"\n\n开发步骤看过这段输出，判断不是代码问题：{env.get('reason', '')}"
            return text + "\n\n请找出原因，写出能编译通过的编译脚本（可以在现有命令的基础上改）。"
        return "工程还没有编译命令：请弄清楚它怎么编译，写出编译脚本。"

    def _build_setup(self, step: str, req: dict[str, Any]) -> Outcome:
        p = self._project(req)
        repo, wt = Path(p["repo"]), Path(req["worktree"])
        gitops.ensure_excludes(repo, [f"{BUILD_WORK_DIR}/"])
        work, shared = wt / BUILD_WORK_DIR, projects.adapted_build_dir(p)
        if work.exists():
            shutil.rmtree(work)
        if (shared / "build.cmd").is_file():                # improve the current script instead of starting over
            shutil.copytree(shared, work)
            existing = "（已有上次适配生成的版本，已放在 `.req-build/`：在它的基础上修改）"
        else:
            work.mkdir(parents=True)
            existing = ""
        b = p.get("build") or {}
        command, _ = self._build_cmd(req)
        reference, dirs = self._reference(b)
        workspace = f"当前目录是本条目的 worktree（分支 `{req['feature_branch']}`），里面是已经改好的代码。"
        prompt = render(prompt_file("build_setup.md"), context=self._context(req, workspace),
                        situation=self._situation(req, command), reference=reference, existing=existing,
                        worktree=wt, repo=repo, worktree_root=Path(p["worktree_root"]))
        run_script = [f"{t}({c}{a})" for t in ("Bash", "PowerShell")
                      for c in (".req-build/build.cmd", "./.req-build/build.cmd", ".req-build\\build.cmd",
                                ".\\.req-build\\build.cmd", "cmd /c .req-build\\build.cmd", "cmd //c .req-build\\build.cmd")
                      for a in ("", " *")]
        policy = StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Edit", "Write", *run_script],
                            disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"], codex_sandbox="workspace-write",
                            add_dirs=sorted({str(repo.parent), *dirs}))
        n = sum(1 for r in req["runs"] if r["step"] == step) + 1
        res, run = self._call(step, req, prompt, prompt_file("rules_build.md"), schema_file("build_setup.json"), wt,
                              policy, log_name=f"{step}.{n}")

        # It may only write under .req-build/: anything else it changed in the repository is undone.
        gitops.restore_ignored_tracked(wt)
        touched = [c for c in gitops.dirty_files(wt) if not c.startswith(f"{BUILD_WORK_DIR}/")]
        if touched:
            gitops.discard(wt, touched)
            run["repo_changes_discarded"] = touched
        if not res.ok:
            return self._failed(res, run)
        d = dict(res.data or {})
        warn = f"；已撤销它对仓库文件的改动：{', '.join(touched)}" if touched else ""
        script = work / "build.cmd"
        t = d.get("self_test") or {}
        if not script.is_file() or d.get("needs_human") or (t.get("ran") and not t.get("passed")):
            why = d.get("needs_human") or (t.get("note") if t.get("ran") else "") or "没有生成 .req-build/build.cmd"
            return Outcome("fail", d, f"{d.get('summary', '')}：{why}{warn}", run)

        if shared.exists():
            shutil.rmtree(shared)
        shutil.copytree(work, shared)
        cmd = f'"{shared / "build.cmd"}"'
        adapted = {"by": req["id"], "at": now_iso(), "reference": b.get("reference", ""), "summary": d.get("summary", ""),
                   "how": d.get("how", "")}
        saved = projects.save_build(self.home, req["project"], {"command": cmd, "clean_command": "", "adapted": adapted})
        if saved:                                  # the executor shares this configuration: use it from now on
            p["build"] = {**b, "command": cmd, "clean_command": "", "adapted": adapted}
        d.update(command=cmd, saved_to_project=saved)
        msg = d.get("summary", "") + ("；已保存为工程的编译命令，后续条目直接使用" if saved else
                                      f"；工程写在 projects.yaml 里，只有本条目使用它，长期使用请把编译命令改为 {cmd}") + warn
        return Outcome("ok", d, msg, run)

    # ---------------------------------------------------------- 4d: unit_verify
    def _module_path(self, req: dict[str, Any], module: str, wt: Path) -> str | None:
        for root in projects.module_roots(self._project(req), wt, "HEAD"):
            if (wt / root / module).is_dir():
                return f"{Path(root).as_posix()}/{module}"
        return None

    def _check_module(self, wt: Path, ut_root: str, m: dict[str, Any],
                      changed: dict[str, set[int]], diff: str) -> tuple[list[str], list[str]]:
        return check_module(wt, ut_root, m, changed, diff)

    @staticmethod
    def _baseline_note(d: dict[str, Any]) -> str:
        return ("\n判定按本次改动的代码；以下是模块原有的情况，只作参考：\n" + "\n".join(f"- {x}" for x in d["baseline"])
                if d.get("baseline") else "")

    def _unit_verify(self, step: str, req: dict[str, Any]) -> Outcome:
        p = self._project(req)
        docs = p.get("docs", {})
        ut = p.get("unit_test", {})
        ut_root, swdd_dir = projects.unit_test_root(p), self._swdd_dir(req)
        wt = Path(req["worktree"])
        skip = skips(req)
        if "swe3" in skip:                          # skipping SWE.3 also skips SWE.4 (store.normalize_skip)
            msg = "按任务设置跳过 SWE.3 / SWE.4，不更新 SWDD，不做单元验证"
            return Outcome("ok", {"summary": msg, "modules": [], "design_deviation": "", "skipped": True}, msg)
        swdd_only = "swe4" in skip                  # SWE.4 skipped: only the SWDD is updated
        work = "详细设计更新" if swdd_only else "单元验证"
        modules = req.get("changed_modules") or []
        if not modules:
            msg = f"本次没有改动任何模块（只改了文档、模块根目录下的单独文件，或供应商、工具生成的代码），跳过{work}"
            roots = projects.module_roots(p, wt, "HEAD")
            if wt.is_dir() and not projects.modules_under(wt, req["feature_branch"], roots):     # say it: nothing is ever verified
                msg = (f"没有识别到模块（模块根目录{'（' + '、'.join(roots) + '）下没有模块文件夹' if roots else '没有设置，也没有识别到'}），"
                       f"跳过{work}；请在「项目信息 → 编译与模块」检查模块根目录")
            return Outcome("ok", {"modules": [], "design_deviation": "", "skipped": True}, msg)
        if not swdd_only:
            gitops.ensure_excludes(Path(p["repo"]), [f"{ut_root}/*/build/", "cscope.out", "cscope.in.out",
                                                     "cscope.po.out", "cscope.files", "cppcheck-addon-ctu-file-list",
                                                     f"{ut_root}/*/report/coverage/"])
        paths = {m: self._module_path(req, m, wt) for m in modules}
        missing = [m for m, path in paths.items() if path is None]
        if missing:
            return Outcome("agent_error", message=f"在模块根目录下找不到这些模块：{', '.join(missing)}")
        try:
            sel, proposal, _ = self._approved(req)
        except FileNotFoundError as e:
            return Outcome("agent_error", message=str(e))

        build, _ = self._build_cmd(req)
        sad = self._docs(req).get("sad")
        stale = bool(sad) and "swe2" in skip        # SAD not updated for this item: a reference, not the authority
        authority = sad if sad and not stale else None
        workspace = (f"当前目录是本需求的 worktree（分支 `{req['feature_branch']}`），代码已按本需求修改"
                     + ("并通过编译门禁。" if build else "（工程没有编译命令，编译门禁已跳过）。"))
        files = req.get("artifacts", {}).get("changed_files") or []

        def module_line(m: str) -> str:
            mine = [f for f in files if f.startswith(paths[m] + "/")]
            return f"- `{m}`：源码 `{paths[m]}/`" + (f"；本次改动的文件：{'、'.join(f'`{f}`' for f in mine)}" if mine else "")
        module_lines = "\n".join(module_line(m) for m in modules)
        if build and "make" in build.lower():
            build_info = f"工程编译命令：`{build}`（`include_dirs` / `defines` 可以从 `{build} -n` 的输出里取）"
        elif build:
            build_info = (f"工程编译命令：`{build}`（`include_dirs` / `defines` 从它使用的工程文件里取，"
                          "如 IAR `.ewp` 的 CCIncludePath2 / CCDefines，Keil `.uvprojx` 的 IncludePath / Define）")
        else:
            build_info = ("工程没有编译命令：`include_dirs` / `defines` 从工程文件里取（IAR `.ewp`、Keil `.uvprojx`、"
                          "Makefile、CMakeLists.txt 等），都没有时按源码的 `#include` 推断")
        if authority:
            swdd_step = (f'使用 `swdd-generator` skill，按其中的"增量更新模式"生成或更新该模块的 SWDD，'
                         f"并与 SAD（`{sad}`）逐项核对，记录设计偏差。")
            basis = (f"**以 SAD 为准**：SAD（`{sad}`）已在审核通过后按本需求更新，是判断设计偏差的唯一依据。下面的选定方案只作背景："
                     "代码和 SAD 一致、只是与方案原文不同，说明是更新 SAD 时已经采纳的调整，写进 `notes`，**不算设计偏差**。")
            deviation_field = "SWDD / 代码与 SAD（或 SRS）不一致的地方，每项写明 SAD 怎么说、实际怎样；没有则为空列表。"
        elif stale:
            swdd_step = (f'使用 `swdd-generator` skill，按其中的"增量更新模式"生成或更新该模块的 SWDD（以代码为准），'
                         f"并与 SAD（`{sad}`）核对；本任务跳过 SWE.2，SAD 没有按本需求更新，不要修改 SAD。")
            basis = (f"**本任务跳过 SWE.2**：SAD（`{sad}`）没有按本需求更新，只作参考。SWDD 按代码如实描述；与 SAD 不一致的地方"
                     "写进 `design_deviation` 作为提醒，编排程序不据此判为不通过。下面的选定方案只作背景，"
                     "代码与方案原文不同的地方写进 `notes`。")
            deviation_field = "SWDD / 代码与 SAD 不一致的地方（SAD 本次没有更新，只作提醒，不影响判定）；没有则为空列表。"
        else:
            swdd_step = ('使用 `swdd-generator` skill，按其中的"增量更新模式"生成或更新该模块的 SWDD（以代码为准）。'
                         "本工程没有 SAD，不做设计偏差核对，也不要新建 SAD。")
            basis = ("**本工程没有 SAD**：SWDD 按代码如实描述，不做设计偏差核对。下面的选定方案只作背景，"
                     "代码与方案原文不同的地方写进 `notes`，不算设计偏差。")
            deviation_field = "本工程没有 SAD，固定为空列表。"
        try:                                        # no cscope, no SWDD: a person sees to it before an agent is started
            tables = callgraph.in_worktree(Path(p["repo"]), wt, paths)
        except callgraph.CallGraphError as e:
            return Outcome("blocked", message=f"{e}\n解决后点「处理后继续」，从这一步接着做。")
        swdd_step += callgraph.step_note(tables)
        common = dict(context=self._context(req, workspace), modules=module_lines, swdd_dir=swdd_dir,
                      prefix=req["project"], ut_root=ut_root, swdd_step=swdd_step, basis=basis,
                      deviation_field=deviation_field, selected=sel, review_comment=req["review_comment"] or "（无）",
                      proposal=proposal)
        if swdd_only:
            prompt = render(prompt_file("swdd_update.md"), **common)
            rules = render(prompt_file("rules_swdd.md"), swdd_dir=swdd_dir, ut_root=ut_root)
            schema = schema_file("swdd_update.json")
        else:
            prompt = render(prompt_file("unit_verify.md"), build_info=build_info,
                            deliverables="需要（执行 swuv 第 7 步）" if ut.get("deliverables") else "不需要（跳过 swuv 第 7 步）",
                            asil=(req.get("attributes") or {}).get("asil") or "未指定（按 QM）",
                            kind_note=BUG_NOTES["unit_verify"] if kind_of(req) == "bug" else "", **common)
            rules = render(prompt_file("rules_verify.md"), swdd_dir=swdd_dir, ut_root=ut_root)
            schema = schema_file("unit_verify.json")
        policy = StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Edit", "Write", "Skill", "Bash", "PowerShell"],
                            disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"], codex_sandbox="workspace-write")
        n = sum(1 for r in req["runs"] if r["step"] == step) + 1
        res, run = self._call(step, req, prompt, rules, schema, wt, policy, log_name=f"{step}.{n}")
        graph_notes = callgraph.finish(wt, tables, swdd_dir)

        # Only SWDD and unit-test files may change (only SWDD when SWE.4 is skipped); source fixes belong to develop.
        changed = gitops.dirty_files(wt)
        stray = [c for c in changed if not (c.startswith(swdd_dir + "/") or (not swdd_only and c.startswith(ut_root + "/")))]
        if stray:
            gitops.discard(wt, stray)
            run["stray_files_discarded"] = stray
        if not res.ok:
            return self._failed(res, run)

        d = dict(res.data or {})
        if graph_notes:                             # the document, not the code: said, not sent back to develop
            d["notes"] = list(d.get("notes") or []) + graph_notes
        reported = {m["module"]: m for m in d["modules"]}
        problems: list[str] = []
        baseline: list[str] = []
        if swdd_only:
            d["swdd_only"] = True
            lacking = [m for m in modules if m not in reported or not list((wt / swdd_dir / m).glob("*.md"))]
            if lacking:                             # develop cannot write an SWDD: a person has to look at it
                return Outcome("agent_error", d, f"详细设计更新没有产出这些模块的 SWDD：{', '.join(lacking)}", run)
        else:
            changed, diff = gitops.changed_lines(wt, req["target_branch"], [paths[m] for m in modules])
            try:
                for m in modules:
                    if m not in reported:
                        problems.append(f"{m}：结果里没有这个模块")
                        continue
                    if not list((wt / swdd_dir / m).glob("*.md")):
                        problems.append(f"{m}：{swdd_dir}/{m}/ 下没有 SWDD 文档")
                    mine, old = self._check_module(wt, ut_root, reported[m], *scope.module_diff(changed, diff, paths[m]))
                    problems += mine
                    baseline += old
            except FileNotFoundError as e:
                return Outcome("agent_error", d, f"单元验证没有产出可核对的结果：{e}", run)
            if baseline:
                d["baseline"] = baseline

        if not authority and d["design_deviation"]:     # nothing to deviate from: keep them visible as notes
            why = "（跳过 SWE.2，SAD 未按本需求更新，不计为偏差）" if stale else "（无 SAD，不计为偏差）"
            d["notes"] = list(d.get("notes") or []) + [f"{why}{x}" for x in d["design_deviation"]]
            d["design_deviation"] = []
            if not any(m.get("failed") or m.get("defects") for m in d["modules"]):
                d["passed"] = True                       # the deviations were the agent's only objection
        deviation = "\n".join(f"- {x}" for x in d["design_deviation"])
        d["design_deviation"] = deviation
        d["checks"] = problems
        if stray:
            d["warnings"] = [f"已撤销 SWDD{'' if swdd_only else ' / 单元测试'}目录以外的改动：{', '.join(stray)}"]
        if swdd_only:
            if not deviation:
                d["passed"] = True
                return Outcome("ok", d, d["summary"] + "（按任务设置跳过 SWE.4，未做单元验证）", run)
            d["passed"] = False
            return Outcome("fail", d, ("设计偏差：\n" + deviation
                                       + (f"\n\nagent 的说明：\n{d['defect_report']}" if d.get("defect_report") else "")), run)
        if not problems and not deviation:
            if d["passed"]:
                return Outcome("ok", d, d["summary"] + self._baseline_note(d), run)
            if not any(m.get("defects") for m in d["modules"]):
                # the agent's objection is outside the gate's scope (typically the module's untouched code)
                d["notes"] = list(d.get("notes") or []) + [
                    "agent 判定不通过，但没有报告缺陷，按本次改动的代码核对结果文件也通过；agent 的说明："
                    + (d.get("defect_report") or "（无）")]
                d["passed"] = True
                return Outcome("ok", d, d["summary"] + self._baseline_note(d), run)
            problems.append("结果文件核对通过，但 agent 报告了缺陷；以 agent 的缺陷报告为准")
        report = "\n".join(f"- {x}" for x in problems)
        if deviation:
            report += ("\n" if report else "") + "设计偏差：\n" + deviation
        if d.get("defect_report"):
            report += "\n\nagent 的缺陷报告：\n" + d["defect_report"]
        return Outcome("fail", d, report.strip(), run)
