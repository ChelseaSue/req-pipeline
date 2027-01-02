"""集成板块 (user request 2026-12-21): software integration as tasks IN-xxx.

A person picks the target branch, the branches to merge (in order), the previous version (a branch / tag and one of
its commits), the version number and the integration test inputs; the workbench then

  merging        creates the integration branch integ-<version> from the target in its own worktree and merges the
                 branches one by one (--no-ff);
  resolving      agent1 resolves a merge conflict (then merging goes on with the next branch);
  build_check    the project's build command;
  fixing         agent1 fixes the code: a build error, a finding of the code review, a failed integration test case or the
                 person's comments; never the tests' expected values;
  code_review    agent1 (or agent2, chosen on the page 模型设置): /code-review of the modules whose merged code differs from
                 every source branch (both branches changed it, a conflict resolution or a fix changed it), in place of
                 their SWDD update and unit tests (user decision 2026-12-31): the page and the release note say so;
  gen_it         agent2: swit. With the previous version's test record: a regression over <previous>..HEAD (an
                 architecture change when the SAD's anchors changed); without one: every case. After a fix: a
                 regression from the last record. 跳过集成测试 on the task (settings.skip_it, user request
                 2026-12-23): no swit run, the step passes and the delivery documents say it was not done;
  release_build  builds the release files again, MD5 / CRC32, into <工程>/aspice/release/<版本>/;
  gen_docs       swit's delivery mode with the template library (大版本/ 小版本/): each delivery document filled on
                 the previous version's one (init / facts / build / check by the workbench, the agent writes the
                 changes and the code review pre-check); without a library a built-in release note and handover sheet;
  pending_confirm  a person looks at everything; confirms, or returns it with comments (-> fixing);
  finalizing     merges the integration branch into the target (--no-ff), tags it with the version and pushes;
                 a target that moved meanwhile is merged into the integration branch first and checked again.

Rules the user set (2026-12-21): the target branch is only touched after the person's confirmation; conflicts and
failed tests are fixed automatically, more than 3 times on the same kind of problem or a cause in the requirements /
architecture documents -> blocked; only the one human step; the integration branch is kept; the delivery files are
not committed.
(2026-12-22) An integration test that does not pass -- any failed case, any selected case not executed, whatever the
reason -- is not fixed automatically: agent1 groups the cases into problems by cause (it_analysis), and the person
chooses the strategy per problem (it_review): change the code, the SAD or the SRS (the original files, backed up
first), test again, test again after adding inputs (map file, component folders), or let it go (recorded as accepted,
into the release note's 遗留问题, not raised again). Documents are changed first (doc_fix), then the code (fixing ->
build_check -> code_review), then the integration test runs again (architecture-change mode after an SAD change).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import threading
import zlib
from pathlib import Path
from typing import Any, Callable

from orchestrator import code_review, control, gitops, models, projects, quota, srs_check, task_inputs
from orchestrator.agents import fail_text
from orchestrator.config import CODE_ROOT, Home
from orchestrator.design import ActionError
from orchestrator.models import run_fields
from orchestrator.store import _atomic_write, _read, now_iso, safe_filename

KIND_TITLE = {"integrate": "软件集成"}
PREFIX = "IN"
ID_RE = re.compile(r"^IN-(\d+)\.json$")
STEPS = ("merging", "resolving", "build_check", "doc_fix", "fixing", "code_review", "gen_it", "it_analysis",
         "release_build", "gen_docs", "finalizing")
AUTO = STEPS
AGENT_STEPS = {"resolving": "agent1", "fixing": "agent1", "code_review": "agent1", "gen_it": "agent2",
               "it_analysis": "agent1", "doc_fix": "agent1", "gen_docs": "agent1"}
TERMINAL = ("done", "cancelled")
STATUS_LABEL = {"draft": "待提交", "queued": "排队中", "merging": "合并分支", "resolving": "解决冲突",
                "build_check": "编译检查", "fixing": "自动修改", "code_review": "代码评审", "gen_it": "集成测试",
                "it_analysis": "分析测试问题", "it_review": "待审核测试问题", "doc_fix": "修改设计文档",
                "release_build": "编译发布文件", "gen_docs": "整理交付文件", "pending_confirm": "待确认",
                "finalizing": "合入并打标签", "done": "已完成", "failed": "执行失败", "paused": "已暂停", "blocked": "需人工介入",
                "cancelled": "已取消",
                "unit_verify": "SWDD 与单元验证"}       # until 2026-12-31: in the history of older tasks
STATUS_TONE = {**{s: "blue" for s in STEPS}, "draft": "amber", "queued": "grey", "pending_confirm": "amber",
               "it_review": "amber",
               "done": "green", "failed": "red", "paused": "purple", "blocked": "red", "cancelled": "grey"}
STAGES = (("合并", ("merging", "resolving")), ("编译与修改", ("build_check", "doc_fix", "fixing")),
          ("代码评审", ("code_review",)), ("集成测试", ("gen_it", "it_analysis", "it_review")), ("发布与交付", ("release_build", "gen_docs")), ("确认", ("pending_confirm",)),
          ("合入", ("finalizing",)))
MAX_FIX = 3                                     # the same kind of fix more often -> blocked (user rule 2026-12-21)
FIX_KIND = {"build": "编译错误", "code_review": "代码评审未通过", "ut": "单元测试未通过", "it": "集成测试问题（人工审核后改代码）", "review": "确认时的意见"}
# why a selected integration test case did not run (from swit's record; a hint for the analysis and the person)
NOT_RUN_KIND = {"unmapped": "组件没有接入集成测试（源码映射里没有）",
                "missing": "没有执行（代码缺 SAD 定义的内容，或测试没有实现 / 被忽略）",
                "excluded": "不在集成测试范围的组件（架构只做配置，或建任务时排除）", "target": "目标机用例缺输入（map 文件）",
                "review": "评审类用例，评审结果没有登记"}
# what the person may choose per integration test problem (user decision 2026-12-22)
STRATEGIES = {"code": "改代码", "sad": "改架构设计（SAD）", "srs": "改需求（SRS）", "retest": "重新测试",
              "input": "补充输入后重测", "ignore": "忽略（写进遗留问题）"}
NO_UT = "用代码评审代替，没有更新 SWDD，也没有重跑单元测试"        # user decision 2026-12-31
NOT_RUN_AT_ALL = "合并后的代码只经过编译和代码评审，没有运行过测试"        # with 跳过集成测试
IT_SKIPPED = "本版本未做集成测试（建任务时选择跳过）"
# task settings that change the path through the flow: each one has to show in the 软件集成 page of the flow chart
# and in §9.7 of the description (tests/test_workflow_docs.py; lesson 108: 跳过集成测试 was added without them)
FLOW_OPTIONS = {"skip_it": "跳过集成测试"}
RELEASE_DIR = "aspice/release"                 # <工程>/aspice/release/<版本>/, not committed
ARTIFACT_EXT = (".hex", ".bin", ".s19", ".srec", ".mot", ".elf", ".axf", ".out")
DEFAULT_TIMEOUT_S = {"resolving": 2400, "fixing": 2400, "code_review": code_review.TIMEOUT_S, "gen_it": 14400, "gen_docs": 2400,
                     "it_analysis": 1800, "doc_fix": 2400}


# ------------------------------------------------------------------ small git helpers (the project's repository)
def refs(repo: str | Path) -> dict[str, list[str]]:
    """Local branches, remote branches (origin/x) and tags, newest first, for the page."""
    def names(*pattern: str) -> list[str]:
        p = gitops.git(repo, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", *pattern, check=False)
        return [x for x in p.stdout.splitlines() if x and not x.endswith("/HEAD")]
    return {"local": names("refs/heads"), "remote": names("refs/remotes"), "tags": names("refs/tags")}


def ref_exists(repo: str | Path, ref: str) -> bool:
    return bool(ref) and gitops.git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", check=False).returncode == 0


def commits_of(repo: str | Path, ref: str, n: int = 30) -> list[dict[str, str]]:
    """The latest commits of a ref (sha, short sha, date, subject), for picking the previous version's node."""
    p = gitops.git(repo, "log", f"-{n}", "--format=%H%x1f%h%x1f%ad%x1f%s", "--date=short", ref, check=False)
    out = []
    for line in p.stdout.splitlines():
        sha, short, date, subject = (line.split("\x1f") + ["", "", "", ""])[:4]
        out.append({"sha": sha, "short": short, "date": date, "subject": subject})
    return out


def tag_exists(repo: str | Path, tag: str) -> bool:
    return gitops.git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False).returncode == 0


def valid_ref_name(name: str) -> bool:
    return bool(name) and gitops.git(".", "check-ref-format", f"refs/tags/{name}", check=False).returncode == 0


def branch_name(version: str) -> str:
    return "integ-" + re.sub(r"[^A-Za-z0-9._-]+", "-", version.strip()).strip("-.")


def tree_of(repo: str | Path, ref: str, path: str) -> str:
    """The tree object of a folder at a ref ("" when the folder is not there)."""
    p = gitops.git(repo, "rev-parse", "-q", "--verify", f"{ref}:{path}", check=False)
    return p.stdout.strip() if p.returncode == 0 else ""


def preview(repo: str | Path, target: str, branches: list[str], base: str) -> list[dict[str, Any]]:
    """What merging each branch into the target brings (the page's 预检): commits since the target, commits since the
    previous version, files that conflict with the target (git merge-tree, nothing is changed)."""
    rows = []
    for ref in branches:
        row: dict[str, Any] = {"ref": ref, "ok": ref_exists(repo, ref), "ahead": 0, "since_base": 0, "conflicts": []}
        if row["ok"] and ref_exists(repo, target):
            c = gitops.git(repo, "rev-list", "--count", f"{target}..{ref}", check=False).stdout.strip()
            row["ahead"] = int(c or 0)
            if base and ref_exists(repo, base):
                c = gitops.git(repo, "rev-list", "--count", f"{base}..{ref}", check=False).stdout.strip()
                row["since_base"] = int(c or 0)
            p = gitops.git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", target, ref, check=False)
            if p.returncode == 1:                                  # conflicts: the tree id, then the file names
                row["conflicts"] = [x for x in p.stdout.splitlines()[1:] if x.strip()]
        rows.append(row)
    return rows


def linked_items(reqs: list[dict[str, Any]], ref: str) -> dict[str, str] | None:
    """The workbench item whose temporary branch this is (REQ-xxx / BUG-xxx), for the release note."""
    name = ref.split("/", 1)[1] if ref.startswith(("origin/",)) else ref
    for r in reqs:
        if r.get("feature_branch") and r["feature_branch"] == name:
            return {"id": r["id"], "title": r["title"]}
    return None


def input_rows(task: dict[str, Any]) -> list[dict[str, str]]:
    """Every file and folder chosen for the task (输入文件 on its page); the branches are in 任务信息."""
    from orchestrator import verify as vz
    inp, rec = task.get("inputs") or {}, (task.get("inputs") or {}).get("previous_record") or ""
    out = [] if (task.get("settings") or {}).get("skip_it") else vz.input_rows(
        {"kind": "it", "inputs": inp, "regression": {"on": bool(rec), "previous": rec}})
    for key, label in (("deliver_templates", "交付文件模板目录"), ("prev_deliver", "上个版本的交付文件目录")):
        if inp.get(key):
            out.append(task_inputs.row(label, inp[key]))
    return out


def missing_labels(task: dict[str, Any]) -> list[str]:
    """The optional inputs nothing was chosen for."""
    inp, out = task.get("inputs") or {}, []
    if not (task.get("settings") or {}).get("skip_it"):
        out += [] if (inp.get("map") or {}).get("paths") else ["目标机 map 文件"]
        out += [] if inp.get("previous_record") else ["上一轮测试记录"]
    return out


# ------------------------------------------------------------------ before a task may be queued
def problems_before_start(task: dict[str, Any], project: dict[str, Any] | None) -> list[str]:
    """Why the task cannot be queued yet (提交并入队 stays disabled)."""
    from orchestrator import verify as vz
    out: list[str] = []
    inp, s = task.get("inputs") or {}, task.get("settings") or {}
    if not project or not project.get("repo"):
        return ["所属工程还没有登记：请先在「项目信息」里保存工程"]
    repo = project["repo"]
    inp = {**inp, "sad": project_sad(project, inp)}            # 项目信息's (user request 2026-12-23)
    if not projects.effective_build(project)[0]:
        out.append("工程还没有编译命令：请先在「项目信息 → 编译与模块」填写（或先在开发流程里做一次编译适配）")
    target = inp.get("target") or ""
    if not target:
        out.append("所属工程没有设置开发分支（目标分支）：请先在「项目信息」里设置")
    elif not gitops.branch_exists(repo, target):
        out.append(f"目标分支 {target} 在本地不存在")
    branches = inp.get("branches") or []
    if not branches:
        out.append("请选择要合并的分支")
    for ref in branches:
        if ref == target:
            out.append(f"要合并的分支不能是目标分支本身：{ref}")
        elif not ref_exists(repo, ref):
            out.append(f"分支不存在：{ref}")
    base = inp.get("base_commit") or ""
    if not base:
        out.append("请选择上个版本的节点（分支或标签，以及其中一个提交）")
    elif not ref_exists(repo, base):
        out.append(f"上个版本的节点不存在：{base}")
    version = (s.get("version") or "").strip()
    if not version:
        out.append("请填写本次的版本号（合入后打成标签）")
    elif not valid_ref_name(version):
        out.append(f"版本号不能用作 git 标签：{version}（不要有空格和 ~ ^ : ? * [ \\ 等字符）")
    elif tag_exists(repo, version) and task.get("status") != "pending_confirm":
        out.append(f"标签 {version} 已经存在，请换一个版本号")
    elif gitops.branch_exists(repo, branch_name(version)) and not (task.get("work") or {}).get("branch"):
        out.append(f"集成分支 {branch_name(version)} 已经存在（上次集成留下的）：请换一个版本号，或先删除这个分支")
    if not projects.doc_version(s.get("doc_version", "V0.1")):
        out.append("文档版本要写成 V0.1 这样的格式（草稿用 0.Y，正式发布用 X.Y）")
    rec = inp.get("previous_record") or ""
    if rec and not Path(rec).is_file() and not s.get("skip_it"):
        out.append(f"上个版本的测试记录已不存在：{rec}")
    folder = inp.get("deliver_templates") or ""
    prev = inp.get("prev_deliver") or ""
    if folder and not Path(folder).is_dir():
        out.append(f"交付文件模板目录已不存在：{folder}")
    elif folder:
        if prev and not Path(prev).is_dir():
            out.append(f"上个版本的交付文件目录已不存在：{prev}")
        pv = release_preview(folder, inp.get("release_kind") or RELEASE_KINDS[0], prev)
        out += [f"交付文件：{x}" for x in pv["problems"]]
        if not pv["problems"] and not pv["docs"]:
            out.append(f"交付文件模板目录里没有可以整理的交付文档（{inp.get('release_kind') or RELEASE_KINDS[0]}）：{folder}")
    if s.get("skip_it"):                        # no integration test: its inputs are not needed
        return out
    it = {"kind": "it", "inputs": {k: inp.get(k) for k in ("sad", "templates_dir", "map", "components", "template_files")
                                   if inp.get(k) is not None},
          "settings": {**s, "mode": "regression" if rec else "full"}, "regression": {"on": bool(rec), "previous": rec},
          "out_dir": "x"}
    out += [p for p in vz.problems_before_start(it) if "被测软件版本" not in p]
    return out


# ------------------------------------------------------------------ store
def _today(task: dict[str, Any]) -> dict[str, Any]:
    """A task that stopped at SWDD 与单元验证 (until 2026-12-31) goes on with the code review."""
    for place, key in ((task, "status"), (task, "blocked_step"), (task, "failed_step"), (task, "resume_to"),
                       (task.get("pause") or {}, "step")):
        if place.get(key) == "unit_verify":
            place[key] = "code_review"
    return task


class IntegrateStore:
    def __init__(self, h: Home):
        self.h = h
        self.dir = h.integrations
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def path(self, iid: str) -> Path:
        return self.dir / f"{iid}.json"

    def load(self, iid: str) -> dict[str, Any]:
        with self._lock:
            p = self.path(iid)
            if not ID_RE.match(p.name) or not p.exists():
                raise KeyError(f"没有这个集成任务：{iid}")
            return _today(_read(p))

    def save(self, task: dict[str, Any]) -> None:
        with self._lock:
            task["updated_at"] = now_iso()
            _atomic_write(self.path(task["id"]), json.dumps(task, ensure_ascii=False, indent=2))

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [_today(_read(p)) for p in self.dir.iterdir() if ID_RE.match(p.name)]
        return sorted(items, key=lambda t: t.get("created_at", ""))

    def create(self, *, title: str, project: str, root: str, inputs: dict[str, Any], settings: dict[str, Any],
               actor: str = "human") -> dict[str, Any]:
        with self._lock:
            nums = [int(m.group(1)) for p in self.dir.iterdir() if (m := ID_RE.match(p.name))]
            iid = f"{PREFIX}-{(max(nums) + 1) if nums else 1:03d}"
            task = {"id": iid, "kind": "integrate", "title": title.strip() or f"{project} 软件集成", "project": project,
                    "root": Path(root).as_posix() if root else "", "inputs": inputs, "settings": settings,
                    "status": "draft", "history": [], "runs": [], "results": {}, "work": {}, "created_at": now_iso()}
            self.transition(task, "draft", actor, "新建")
            return task

    def transition(self, task: dict[str, Any], to: str, actor: str, note: str = "") -> None:
        with self._lock:
            frm = task.get("status") if task.get("history") else None
            task["status"] = to
            task["history"].append({"time": now_iso(), "actor": actor, "from": frm, "to": to, "note": note})
            self.save(task)


# ------------------------------------------------------------------ result schemas
RESOLVE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "files", "needs_human", "notes"],
    "properties": {"summary": {"type": "string"}, "notes": {"type": "string"},
                   "files": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                        "required": ["path", "how"],
                                                        "properties": {"path": {"type": "string"},
                                                                       "how": {"type": "string"}}}},
                   "needs_human": {"type": "string"}}}
FIX_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "cause", "changes", "needs_human", "notes", "components", "retest", "review_answers"],
    "properties": {"summary": {"type": "string"}, "cause": {"type": "string"}, "notes": {"type": "string"},
                   "changes": {"type": "array", "items": {"type": "string"}}, "needs_human": {"type": "string"},
                   "components": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                             "required": ["component", "dir"],
                                                             "properties": {"component": {"type": "string"},
                                                                            "dir": {"type": "string"}}}},
                   "retest": {"type": "boolean"}, "review_answers": code_review.ANSWERS_SCHEMA}}
DOCS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "files", "tbd"],
    "properties": {"summary": {"type": "string"},
                   "files": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                        "required": ["template", "output"],
                                                        "properties": {"template": {"type": "string"},
                                                                       "output": {"type": "string"}}}},
                   "tbd": {"type": "array", "items": {"type": "string"}}}}


ANALYSIS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "problems"],
    "properties": {"summary": {"type": "string"},
                   "problems": {"type": "array", "items": {
                       "type": "object", "additionalProperties": False,
                       "required": ["title", "cases", "cause", "suggestion", "why"],
                       "properties": {"title": {"type": "string"}, "cause": {"type": "string"}, "why": {"type": "string"},
                                      "cases": {"type": "array", "items": {"type": "string"}},
                                      "suggestion": {"type": "string", "enum": list(STRATEGIES)}}}}}}
DOCFIX_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "changes", "notes"],
    "properties": {"summary": {"type": "string"}, "notes": {"type": "string"},
                   "changes": {"type": "array", "items": {"type": "string"}}}}
# a not-run case the analysis did not place: the strategy to suggest from its reason class
SUGGEST_FOR_KIND = {"unmapped": "input", "missing": "code", "excluded": "ignore", "target": "input", "review": "ignore"}


def project_sad(project: dict[str, Any] | None, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    """The SAD input row of an integration: the one registered in 项目信息 (read-only on the page, user request
    2026-12-23); a task from before keeps the SAD it chose when the project has none registered."""
    f = projects.doc_file(project or {}, "sad")
    if f:
        return {"paths": [f], "candidates": [], "source": "项目信息"}
    return dict((inputs or {}).get("sad") or {"paths": [], "candidates": [], "source": ""})


def doc_paths(task: dict[str, Any], project: dict[str, Any]) -> dict[str, str]:
    """The SAD (the task's) and the SRS (the project's) a person may have changed from the review page: only Markdown
    files that exist -- the generators' incremental mode writes Markdown (a Word document is changed by hand)."""
    from orchestrator.steps import configured_docs
    out = {}
    sad = next(iter(project_sad(project, task.get("inputs")).get("paths") or []), "")
    srs = configured_docs(project).get("srs", "")
    if srs and not Path(srs).is_absolute():
        srs = (Path(project.get("repo") or ".") / srs).as_posix()
    for k, v in (("sad", sad), ("srs", srs)):
        if v and Path(v).is_file() and Path(v).suffix.lower() == ".md":
            out[k] = Path(v).as_posix()
    return out


def release_dir(task: dict[str, Any]) -> Path:
    v = safe_filename((task.get("settings") or {}).get("version") or task["id"]) or task["id"]
    return Path(task["root"]) / RELEASE_DIR / v


RELEASE_KINDS = ("小版本", "大版本")
# the version fields of swit's delivery mode (release_job.json versions); only what changed is filled in
VERSION_FIELDS = (("software", "软件版本号"), ("app", "APP 内部版本"), ("boot", "BOOT 内部版本"), ("hardware", "硬件版本"),
                  ("customer_sw", "客户软件版本号"), ("customer_part", "客户零件号"))


def _release_job_module():
    """swit's release/job.py (make_job), loaded under its own name: the delivery documents are swit's business."""
    import importlib.util
    import sys
    d = CODE_ROOT / "skills" / "swit" / "scripts" / "release"
    if "swit_release_job" not in sys.modules:
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
        spec = importlib.util.spec_from_file_location("swit_release_job", d / "job.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["swit_release_job"] = mod
    return sys.modules["swit_release_job"]


def release_preview(folder: str, kind: str, prev: str = "") -> dict[str, Any]:
    """The documents swit's delivery mode will fill from the template library (大版本/ 小版本/ sub-folders) and what
    each is based on (the previous version's delivery folder first), without writing anything."""
    if not folder:
        return {"docs": [], "skipped": [], "problems": [], "unrecognized": []}
    try:
        j = _release_job_module().make_job(kind or RELEASE_KINDS[0], "V", folder,
                                           prev if prev and Path(prev).is_dir() else "")
        return {k: j[k] for k in ("docs", "skipped", "problems", "unrecognized")}
    except SystemExit as e:
        return {"docs": [], "skipped": [], "problems": [str(e)], "unrecognized": []}
    except Exception as e:                       # an unreadable folder must not break the page
        return {"docs": [], "skipped": [], "problems": [f"读不了交付文件模板目录：{e}"], "unrecognized": []}


def release_sets(inp: dict[str, Any], settings: dict[str, Any]) -> list[str]:
    """--set arguments of `swit.py release init`: the version fields filled in on the task (the software version
    defaults to the task's version) and the DID lines (F195=0207)."""
    v = inp.get("release_versions") or {}
    out = [f"software={(v.get('software') or settings.get('version') or '').strip()}"]
    out += [f"{k}={str(v[k]).strip()}" for k, _ in VERSION_FIELDS if k != "software" and str(v.get(k) or "").strip()]
    for line in re.split(r"[\n;；]", v.get("dids") or ""):
        if "=" in line or "：" in line or ":" in line:
            k, val = re.split(r"[=：:]", line, maxsplit=1)
            if k.strip() and val.strip():
                out.append(f"did.{k.strip()}={val.strip()}")
    return out


def it_outcome(project_file: Path, rounds: list[str], comps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Failed and not-run cases of the last round, from swit's own files (round_<n>.json, cases.json), with the
    reason class of each not-run case (NOT_RUN_KIND). None when the files cannot be read."""
    try:
        cfg = json.loads(project_file.read_text(encoding="utf-8"))
        ws = project_file.parent / (cfg.get("workspace") or "swit_ws")
        rnd = json.loads((ws / "results" / f"round_{rounds[-1]}.json").read_text(encoding="utf-8"))
        cases = {c["id"]: c for c in json.loads((ws / "cases" / "cases.json").read_text(encoding="utf-8"))["cases"]}
    except (OSError, ValueError, KeyError, IndexError):
        return None
    scope = set((cfg.get("scope") or {}).get("components") or [])
    excluded = {c["short"] for c in comps if c.get("source") == "不在范围"}
    stems = {c["id"].rsplit("-", 1)[0] + "-": c["short"] for c in comps if c.get("id") and "-" in c["id"]}

    def component(case: dict[str, Any]) -> str:
        if case.get("component"):
            return case["component"]
        anchor = case.get("anchor_id") or ""             # a dynamic case: the component whose sequence it is
        return next((short for stem, short in stems.items() if anchor.startswith(stem)), "")
    failed, not_run = [], []
    for cid in rnd.get("selected") or []:
        r, c = (rnd.get("results") or {}).get(cid) or {}, cases.get(cid) or {}
        v = r.get("verdict", "not_run")
        row = {"id": cid, "title": c.get("name", ""), "component": component(c),
               "reason": r.get("reason") or r.get("actual") or ""}
        if v == "fail":
            failed.append(row)
        elif v in ("not_run", "blocked", "skipped"):
            ex, comp = c.get("execution", ""), row["component"]
            kind = ("target" if ex == "target-static" else "review" if ex == "review"
                    else "excluded" if comp in excluded else "unmapped" if comp and comp not in scope else "missing")
            not_run.append({**row, "kind": kind})
    return {"round": rounds[-1], "failed": failed, "not_run": not_run}


def checksums(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    return {"size": len(data), "md5": hashlib.md5(data).hexdigest(), "crc32": f"{zlib.crc32(data) & 0xFFFFFFFF:08X}"}


# ------------------------------------------------------------------ scripts that are replaced in tests
class Scripts:
    """What runs without an agent but touches the outside world (build, swit's gate, Office conversion)."""

    def build(self, wt: Path, command: str, clean: str, timeout_s: float, log: Path) -> gitops.BuildResult:
        return gitops.run_build(wt, command, timeout_s, log, clean_command=clean or None)

    def check(self, project_file: Path, mode: str, rounds: list[str]) -> tuple[int, str]:
        from orchestrator.verify import ScriptRunner
        return ScriptRunner().check(project_file, mode, rounds)

    def convert(self, src: str | Path, out_dir: str | Path) -> tuple[str, str]:
        from orchestrator.verify import ScriptRunner
        return ScriptRunner().convert(src, out_dir)

    def release(self, args: list[str]) -> tuple[int, str]:
        """swit.py release <init|facts|build|check> ... (swit's delivery mode)."""
        from orchestrator.verify import _swit
        return _swit("swit.py", "release", *[str(a) for a in args], timeout=1800)

    def sad_mode(self, h: Home, out: Path, sad: str, comps: list[dict[str, Any]] | None = None) -> tuple[str, str]:
        """(full / execute / sad-change, why) of swit's workspace against the SAD."""
        from orchestrator.verify import detect_mode, sad_model
        return detect_mode(out, sad, sad_model(h, sad).get("model"), comps)

    def push(self, repo: Path, remote: str, branch: str) -> None:
        gitops.push(repo, remote, branch)

    def push_tag(self, repo: Path, remote: str, tag: str) -> None:
        gitops._net(repo, "push", "-q", remote, f"refs/tags/{tag}:refs/tags/{tag}")


# ------------------------------------------------------------------ the flow
class IntegrateFlow(quota.Pausable):
    """The integration board's state machine; shares the processing slot with the other boards."""

    LABELS = STATUS_LABEL

    def __init__(self, store: IntegrateStore, cfg: dict[str, Any], *, runner: Callable | None = None,
                 scripts: Scripts | None = None, on_event: Callable | None = None,
                 reqs: Callable[[], list[dict[str, Any]]] | None = None):
        self.store, self.cfg, self.h = store, cfg, store.h
        self.runs = self.h.runs
        self.runner = runner
        self.scripts = scripts or Scripts()
        self.on_event = on_event
        self.reqs = reqs or (lambda: [])
        self.others: Callable[[], dict[str, Any] | None] | None = None

    # ---------------------------------------------------------- queue
    def active(self) -> dict[str, Any] | None:
        busy = [t for t in self.store.all() if t["status"] in AUTO]
        return busy[0] if busy else None

    @staticmethod
    def queue_key(task: dict[str, Any]) -> tuple:
        return (0 if task.get("resume_to") else 1), task.get("queued_at", ""), task["id"]

    def next_queued(self, ready: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any] | None:
        q = sorted((t for t in self.store.all() if t["status"] == "queued" and (not ready or ready(t))), key=self.queue_key)
        return q[0] if q else None

    def start(self, task: dict[str, Any]) -> str:
        to = task.pop("resume_to", None) or "merging"
        on = self._starting(task)
        p = (self.cfg.get("projects") or {}).get(task.get("project") or "") or {}
        if p.get("target_branch") and not (task.get("work") or {}).get("worktree"):
            task["inputs"]["target"] = p["target_branch"]       # the project's branch as it is now (2026-12-24)
        self.store.transition(task, to, "orchestrator", f"轮到该集成任务，{'接着做' if on else '开始'}{STATUS_LABEL[to]}")
        return f"{task['id']}: queued -> {to}"

    def tick(self) -> str | None:
        task = self.active()
        if task is None:
            if self.others and self.others():
                return None
            nxt = self.next_queued()
            return self.start(nxt) if nxt else None
        before = task["status"]
        self.step(task["id"])
        return f"{task['id']}: {before} -> {self.store.load(task['id'])['status']}"

    def _go(self, task: dict[str, Any], to: str, note: str, actor: str = "human") -> None:
        if to != "merging":
            task["resume_to"] = to
        else:
            task.pop("resume_to", None)
        task["queued_at"] = now_iso()
        self.store.transition(task, "queued", actor, note)

    # ---------------------------------------------------------- helpers
    def project(self, task: dict[str, Any]) -> dict[str, Any]:
        p = (self.cfg.get("projects") or {}).get(task["project"])
        if not p:
            raise ActionError(f"工程 {task['project']} 没有登记")
        return p

    def _wt(self, task: dict[str, Any]) -> Path:
        return Path(task["work"]["worktree"])

    def _remote(self, p: dict[str, Any]) -> str | None:
        remote = p.get("remote") or "origin"
        return remote if p.get("push", True) and gitops.has_remote(p["repo"], remote) else None

    def _note(self, task: dict[str, Any], text: str) -> None:
        task.setdefault("notes", []).append({"time": now_iso(), "text": text})
        print(f"  {task['id']}: {text}", flush=True)

    def _fail(self, task: dict[str, Any], step: str, reason: str) -> None:
        task["failed_step"], task["fail_reason"] = step, reason
        self.store.transition(task, "failed", "orchestrator", reason)

    def _block(self, task: dict[str, Any], step: str, reason: str) -> None:
        task["blocked_step"], task["block_reason"] = step, reason
        self.store.transition(task, "blocked", "orchestrator", reason)

    def _stopped(self, task: dict[str, Any], step: str, discard: bool = False) -> bool:
        ctl = control.pending(self.runs, task["id"])
        if not ctl:
            return False
        control.clear(self.runs, task["id"])
        note = (ctl.get("note") or "") + ("；丢弃本步结果" if discard else "")
        self.store.transition(task, "cancelled", "human", f"取消（在{STATUS_LABEL.get(step, step)}）{note}".rstrip("；"))
        return True

    def _need_fix(self, task: dict[str, Any], kind: str, detail: str, ids: list[str] | None = None) -> None:
        """Send the task to fixing (agent1), unless this kind of problem was fixed MAX_FIX times already."""
        counts = task["work"].setdefault("fix_counts", {})
        counts[kind] = counts.get(kind, 0) + 1
        if counts[kind] > MAX_FIX:
            task["work"]["blocked_fix"] = {"kind": kind, "detail": detail, "ids": ids or []}
            self._block(task, "fixing", f"{FIX_KIND[kind]}：已经自动修改 {MAX_FIX} 次仍未解决，请人工处理。最后一次的情况：\n"
                        + detail[-1500:])
            return
        task["work"]["pending_fix"] = {"kind": kind, "detail": detail, "ids": ids or []}
        self.store.transition(task, "fixing", "orchestrator", f"{FIX_KIND[kind]}，交给 agent 修改（第 {counts[kind]} 次）")

    # ---------------------------------------------------------- one step
    def step(self, iid: str) -> None:
        task = self.store.load(iid)
        step = task["status"]
        if step not in AUTO:
            raise ActionError(f"{iid} 当前是「{STATUS_LABEL.get(step, step)}」，不是自动执行的步骤")
        if self._stopped(task, step):
            return
        quota.begin(self.runs, iid, step)
        try:
            getattr(self, f"_step_{step}")(task)
        except gitops.GitError as e:
            task = self.store.load(iid)
            self._block(task, step, f"git 操作失败：{e}")

    # merging -----------------------------------------------------
    def _step_merging(self, task: dict[str, Any]) -> None:
        p, inp, w = self.project(task), task["inputs"], task.setdefault("work", {})
        repo, target = Path(p["repo"]), inp["target"]
        if not w.get("worktree"):
            remote = self._remote(p)
            if remote:
                try:
                    gitops.fetch(repo, remote)
                except gitops.GitError as e:
                    self._note(task, f"同步远程失败，用本地的分支继续：{e}")
            branch = branch_name(task["settings"]["version"])
            wt = Path(p["worktree_root"]) / task["id"]
            gitops.create_worktree(repo, target, branch, wt)
            w.update(branch=branch, worktree=wt.as_posix(), start=gitops.rev(repo, target), merged=[], shas={})
            self.store.save(task)
        wt = self._wt(task)
        todo = [r for r in list(inp["branches"]) + list(w.get("extra") or []) if r not in w["merged"]]
        for ref in todo:
            sha = gitops.rev(repo, ref)
            conflicts = gitops.merge_in(wt, ref)
            if conflicts:
                w["conflict"] = {"ref": ref, "files": conflicts, "sha": sha}
                self.store.transition(task, "resolving", "orchestrator",
                                      f"合并 {ref} 时有 {len(conflicts)} 个文件冲突：{'、'.join(conflicts[:6])}")
                return
            if gitops.git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
                gitops.git(wt, "commit", "-q", "--no-edit", "-m", f"集成 {task['id']}：合并 {ref}")
                note = f"已合并 {ref}"
            elif gitops.is_ancestor(wt, ref, "HEAD"):
                note = f"{ref} 已经包含在集成分支里，不需要合并"
            else:
                self._block(task, "merging", f"合并 {ref} 没有成功，也没有冲突文件（可能是无关的历史），请人工处理")
                return
            w["merged"].append(ref)
            w["shas"][ref] = sha
            task.setdefault("results", {}).setdefault("merges", []).append({"ref": ref, "sha": sha, "note": note,
                                                                             "time": now_iso()})
            self.store.transition(task, "merging", "orchestrator", note)
        w.pop("conflict", None)
        self.store.transition(task, "build_check", "orchestrator", f"{len(w['merged'])} 个分支已合并到 {w['branch']}")

    # resolving ---------------------------------------------------
    def _step_resolving(self, task: dict[str, Any]) -> None:
        w = task["work"]
        c = w.get("conflict") or {}
        wt, p = self._wt(task), self.project(task)
        if not any(gitops.has_conflict_markers(wt / f) for f in c["files"]) and w.get("resolved_once"):
            # resumed after 需人工介入 with the conflict markers gone: the person (or the agent's resolution the person
            # accepted) resolved it in the worktree -- commit and go on (demo-fw run, 2026-12-21)
            self._commit_resolution(task, c, "冲突已在 worktree 里解决（人工确认后继续）", [])
            return
        tries = w.setdefault("resolve_tries", {})
        if not quota.going_on(self.runs, task["id"]):        # going on after a pause is the same try
            tries[c["ref"]] = tries.get(c["ref"], 0) + 1
            self.store.save(task)                # _agent loads the task again: an unsaved count never reached the limit
        if tries[c["ref"]] > MAX_FIX:
            self._block(task, "resolving", f"合并 {c['ref']} 的冲突已经自动处理 {MAX_FIX} 次仍未解决，请人工处理")
            return
        build = projects.effective_build(p)[0]
        files = "\n".join(f"- `{f}`" for f in c["files"])
        sides = self._conflict_sides(wt, c)
        prompt = (f"你在软件研发工作台的集成任务 {task['id']}（版本 {task['settings']['version']}）里解决合并冲突。\n\n"
                  f"当前目录是集成分支 `{w['branch']}` 的 worktree，正在把分支 `{c['ref']}` 合并进来，"
                  f"下面这些文件有冲突（带 `<<<<<<<` / `=======` / `>>>>>>>` 标记）：\n\n{files}\n\n"
                  "两边各自相对合并基线改了什么（`git diff`，工作台算好的；冲突标记里两边都有、但这里没出现在某一边改动里的"
                  f"内容，只是基线原样）：\n\n{sides}\n\n"
                  "要求：\n"
                  "- 逐个文件解决冲突：两边的改动都是各自分支上验证过的功能或修复，**都要保留**，按两边的意图合在一起；"
                  "某一边没改的地方取另一边的改动。确实不能同时成立时，以不破坏两边功能为准，并在结果里写明取舍。\n"
                  "- 只改冲突文件；不要动其他文件，不要运行 git 命令（编排程序随后提交）。\n"
                  f"- 改完后运行 `{build}` 编译自检，编译错误要修好。全部分支合完后，编排程序还会先 clean 再完整编译一次，"
                  "自检没能真正编译（例如工具认为已是最新）不用请人处理，写进 `notes` 即可。\n"
                  "- 只有两边**都有意**把同一处改成不同的值、而且按需求判断不了哪个对时，才不要硬改，`needs_human` 写明原因；"
                  "一边改了、另一边只是基线原样的，不算矛盾，直接取改了的一边。\n\n"
                  "完成后按要求的 JSON 返回：`summary` 一两句说明；`files` 每个冲突文件怎么解决的（`path`、`how`）；"
                  "`needs_human` **只写必须由人做的取舍**（写了任务会停下等人），没有就写空字符串；"
                  "`notes` 其他需要人知道的事（如自检的情况），没有就写空字符串。")
        res = self._agent(task, "resolving", prompt, RESOLVE_SCHEMA, wt, build)
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        w["resolved_once"] = True
        data = res.data or {}
        left = [f for f in c["files"] if gitops.has_conflict_markers(wt / f)]
        if data.get("needs_human"):
            self._block(task, "resolving", f"合并 {c['ref']} 的冲突需要人决定：{data['needs_human']}"
                        + ("" if left else "。agent 已在 worktree 里给出解决方案：认可就点「处理后继续」直接提交，"
                                           "不认可就先在 worktree 里改好再继续"))
            return
        if left:
            self.store.transition(task, "resolving", "orchestrator", f"冲突标记没有清除：{'、'.join(left)}，再处理一次")
            return
        self._commit_resolution(task, c, data.get("summary", ""), data.get("files") or [], data.get("notes", ""))

    @staticmethod
    def _conflict_sides(wt: Path, c: dict[str, Any], limit: int = 4000) -> str:
        """Per conflicted file, what each side changed since the merge base (so the agent need not guess which side
        kept the base on purpose -- it asked a person exactly that in the demo-fw run, 2026-12-21)."""
        base = gitops.git(wt, "merge-base", "HEAD", c["sha"], check=False).stdout.strip()
        if not base:
            return "（没有找到合并基线）"
        out = []
        for f in c["files"]:
            for who, ref in (("集成分支（已合并的部分）", "HEAD"), (f"`{c['ref']}`", c["sha"])):
                d = gitops.git(wt, "-c", "core.quotepath=false", "diff", "--no-color", base, ref, "--", f, check=False).stdout
                d = d.strip() or "（这一边没有改这个文件）"
                out.append(f"`{f}` · {who}：\n```diff\n{d[:limit]}{'…（截断）' if len(d) > limit else ''}\n```")
        return "\n\n".join(out)

    def _commit_resolution(self, task: dict[str, Any], c: dict[str, Any], summary: str, files: list,
                           notes: str = "") -> None:
        w, wt = task["work"], self._wt(task)
        self._after_build_trial(task)
        gitops.git(wt, "add", "-A")
        gitops.git(wt, "commit", "-q", "--no-edit", "-m",
                   f"集成 {task['id']}：合并 {c['ref']}（解决冲突：{'、'.join(c['files'][:5])}）")
        w["merged"].append(c["ref"])
        w["shas"][c["ref"]] = c["sha"]
        w.pop("resolved_once", None)
        task.setdefault("results", {}).setdefault("merges", []).append(
            {"ref": c["ref"], "sha": c["sha"], "note": f"已合并，解决了 {len(c['files'])} 个文件的冲突：{summary}",
             "conflicts": files, "notes": notes, "time": now_iso()})
        w.pop("conflict", None)
        self.store.transition(task, "merging", "orchestrator", f"{c['ref']} 的冲突已解决并提交")

    # build_check -------------------------------------------------
    def _step_build_check(self, task: dict[str, Any]) -> None:
        p, wt = self.project(task), self._wt(task)
        cmd, clean, _ = projects.effective_build(p)
        n = sum(1 for r in task["runs"] if r.get("step") == "build_check") + 1
        log = self.runs / task["id"] / f"build_check.{n}.log"
        res = self.scripts.build(wt, cmd, clean, float((p.get("build") or {}).get("timeout_s", 300)), log)
        self._after_build_trial(task)
        ok = res.exit_code == 0
        task["runs"].append({"step": "build_check", "ok": ok, "time": now_iso(), "duration_s": res.duration_s,
                             "logs": [res.log.as_posix()]})
        if not ok:
            self._need_fix(task, "build", f"编译命令 `{cmd}` 失败（退出码 {res.exit_code}），输出末尾：\n{res.tail}")
            return
        self.store.transition(task, "code_review", "orchestrator", "编译通过")

    def _after_build_trial(self, task: dict[str, Any]) -> None:
        """Build products left in the worktree never go into a commit: tracked ones are restored, new untracked ones
        are excluded (.git/info/exclude of the repository)."""
        wt = self._wt(task)
        gitops.restore_ignored_tracked(wt)
        new = [f for f in gitops.dirty_files(wt)
               if gitops.git(wt, "ls-files", "--error-unmatch", "--", f, check=False).returncode != 0
               and not self._source_like(f)]
        if new:
            gitops.ensure_excludes(Path(self.project(task)["repo"]), [f"/{f}" for f in new])

    @staticmethod
    def _source_like(path: str) -> bool:
        return Path(path).suffix.lower() in (".c", ".h", ".cpp", ".hpp", ".s", ".asm", ".md", ".json", ".yml", ".py")

    # code_review -------------------------------------------------
    def changed_modules(self, task: dict[str, Any]) -> list[str]:
        """Module folders whose merged content differs from the target at the start and from every merged branch:
        only those are new and have to be checked (user decision 2026-12-21)."""
        p, w = self.project(task), task["work"]
        wt = self._wt(task)
        roots = projects.module_roots(p, wt, "HEAD")
        mods = projects.modules_in(gitops.tracked_files(wt, "HEAD"), roots)
        sources = [w["start"]] + list((w.get("shas") or {}).values())
        out = []
        for m in mods:
            head = tree_of(wt, "HEAD", m)
            if head and head not in {tree_of(wt, s, m) for s in sources}:
                out.append(m)
        return out

    def sad_paths(self, task: dict[str, Any]) -> list[str]:
        """The SAD the integration is checked against: the integration branch's version of the file; one that is not
        committed (an SAD written by the design board and not committed yet) is read where it is, and one the person
        had changed from the review page is the original file (user decision 2026-12-22)."""
        p, w = self.project(task), task["work"]
        repo, wt = Path(p["repo"]), self._wt(task)

        def in_wt(path: str) -> str:
            try:
                cand = wt / Path(path).relative_to(repo)
            except ValueError:
                return Path(path).as_posix()
            return cand.as_posix() if cand.exists() else Path(path).as_posix()
        return [x if w.get("sad_edited") else in_wt(x) for x in project_sad(p, task["inputs"]).get("paths") or []]

    def review_paths(self, task: dict[str, Any]) -> list[str]:
        """What the code review looks at: the changed modules, and the code files outside every module whose content no
        merged branch has (a conflict resolution or an automatic fix wrote them)."""
        p, w, wt = self.project(task), task["work"], self._wt(task)
        docs = p.get("docs") or {}
        skip = [Path(x).as_posix() for x in (docs.get("srs"), docs.get("sad"), projects.trace_list_of(docs.get("srs"))) if x]
        skip += [projects.unit_test_root(p), projects.swdd_dir(p, wt, "HEAD"), "aspice"]
        mods = projects.modules_in(gitops.tracked_files(wt, "HEAD"), projects.module_roots(p, wt, "HEAD"))
        sources = [w["start"]] + list((w.get("shas") or {}).values())
        loose = [f for f in gitops.changed_files(wt, w["start"])
                 if code_review.is_code(f, skip) and not any(f.startswith(m + "/") for m in mods)
                 and (blob := tree_of(wt, "HEAD", f)) and blob not in {tree_of(wt, x, f) for x in sources}]
        return self.changed_modules(task) + loose

    def _step_code_review(self, task: dict[str, Any]) -> None:
        """The merged code is reviewed, in place of the SWDD update and the unit tests (user decision 2026-12-31)."""
        from orchestrator.steps import schema_file
        p, w, wt = self.project(task), task["work"], self._wt(task)
        if w.pop("by_hand", None) and gitops.is_dirty(wt):          # what a person changed in the worktree counts too
            sha = gitops.commit_all(wt, f"集成 {task['id']}：人工处理时的修改")
            self._note(task, f"已提交人工在 worktree 里的修改（{(sha or '')[:10]}）")
        verified = w.setdefault("verified_trees", {})
        res_all = task.setdefault("results", {}).setdefault("review", {})
        res_all["modules"] = [Path(m).name for m in self.changed_modules(task)]
        rounds = res_all.setdefault("rounds", [])
        need = [x for x in self.review_paths(task) if verified.get(x) != tree_of(wt, "HEAD", x)]
        if not need:
            if not rounds:
                res_all["note"] = "合并后没有代码和所有来源分支都不一样，不需要评审"
            self._review_passed(task)
            self.store.transition(task, "gen_it", "orchestrator", res_all.get("note") if not rounds else
                                  "没有需要再评审的代码")
            return
        last = rounds[-1] if rounds and not rounds[-1].get("passed") and not rounds[-1].get("waived") else {}
        who = models.agent_for(self.cfg, "integrate.code_review")
        spec = self._spec("code_review", who)
        reqs = self.reqs()
        branches = []
        for m in (task.get("results") or {}).get("merges") or []:
            item = linked_items(reqs, m["ref"]) or {}
            branches.append(f"- `{m['ref']}`" + (f"：{item.get('id', '')} {item.get('title', '')}" if item else "")
                            + (f"（合并时解决了冲突：{'、'.join(c.get('path', '') for c in m['conflicts'])}）" if m.get("conflicts") else ""))
        fixes = [f"- {FIX_KIND.get(f['kind'], f['kind'])}：{f.get('summary', '')}" for f in task["results"].get("fixes") or []
                 if f.get("commit")]
        context = (f"## 集成任务 {task['id']}（版本 {task['settings']['version']}）\n\n"
                   f"当前目录是集成分支 `{w['branch']}` 的 worktree：下面这些分支已经合并进来，并通过编译。\n\n"
                   + "\n".join(branches)
                   + ("\n\n集成过程中自动修改过代码：\n\n" + "\n".join(fixes) if fixes else "") + "\n")
        focus = ("范围里的代码合并后和每个来源分支都不一样（几个分支都改过、解决冲突时改过，或自动修改过）。重点查这些改动"
                 "**合在一起**有没有问题：某个分支的改动丢了一部分、两边改动互相影响、同一数据或接口的约定不一致、"
                 "解决冲突或自动修改时改错。本集成没有重跑单元测试，逻辑错误要在这里查出来。")
        prompt, rules = code_review.request(
            spec, w["start"], need, context=context, focus=focus,
            previous=code_review.previous_text(code_review.must_fix(last), w.get("review_answers")))
        before = set(quota.state(self.runs, task["id"], "dirty_before", sorted(gitops.dirty_files(wt))))
        head = gitops.rev(wt, "HEAD")
        self.store.save(task)                    # _agent loads the task again
        res = self._agent(task, "code_review", prompt, schema_file("code_review.json"), wt, "", rules=rules or None)
        stray = code_review.discard_changes(wt, before)
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        d = code_review.judge(res.data)
        task["results"]["review"].setdefault("rounds", []).append(
            {**d, "paths": need, "commit": head, "agent": who, "cli": spec.cli, "level": code_review.level_of(spec),
             "stray_discarded": stray, "time": now_iso()})
        w.pop("review_answers", None)
        if not d["passed"]:
            self._need_fix(task, "code_review", code_review.findings_text(code_review.must_fix(d)))
            return
        verified = w.setdefault("verified_trees", {})
        for x in need:
            verified[x] = tree_of(wt, "HEAD", x)
        self._review_passed(task)
        self.store.transition(task, "gen_it", "orchestrator", f"{code_review.verdict(d)}：{'、'.join(Path(x).name for x in need)}")

    @staticmethod
    def _review_passed(task: dict[str, Any]) -> None:
        task["work"].get("fix_counts", {}).pop("code_review", None)
        task["work"].pop("fix_goals", None)

    def _let_go(self, task: dict[str, Any]) -> None:
        """A person let the reviewed code go as it is: the same content is not reviewed again."""
        rounds = ((task.get("results") or {}).get("review") or {}).get("rounds") or []
        if rounds:
            rounds[-1]["waived"] = True
            for x in rounds[-1].get("paths") or []:
                task["work"].setdefault("verified_trees", {})[x] = tree_of(self._wt(task), "HEAD", x)
        self._review_passed(task)

    # gen_it ------------------------------------------------------
    def it_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """The integration test as the 验证板块 describes one (verify.swit_project / build_it_job), on the
        integration worktree: the SAD and the component folders of the repository are read from the worktree."""
        from orchestrator import verify as vz
        p, w, inp, s = self.project(task), task["work"], task["inputs"], task["settings"]
        repo, wt = Path(p["repo"]), self._wt(task)

        def comp_dir(path: str) -> str:
            """A component's source folder on the integration branch only: a folder of the repository's checkout that
            the branch does not have (another branch's code) is not what is integrated -- the component is then not
            integrated (demo-fw run 2026-12-22: src/led_out of main was matched for a release from V0.1)."""
            try:
                cand = wt / Path(path).relative_to(repo)
            except ValueError:
                return Path(path).as_posix()
            return cand.as_posix() if cand.is_dir() else ""
        comps = [{**c, "dir": comp_dir(c["dir"]) if c.get("dir") else "",
                  **{k: [x for x in map(comp_dir, c[k]) if x] for k in ("extra_dirs", "vendor_dirs") if c.get(k)}}
                 for c in inp.get("components") or []]
        # the SAD the person had changed from the review page is the original file (user decision 2026-12-22)
        sad = self.sad_paths(task)
        first = not w.get("it_rounds")
        rec = inp.get("previous_record") or ""
        if first:
            mode = w.get("it_mode") or ""
        elif w.get("next_mode") == "sad-change":   # the SAD was changed: new and changed anchors get cases
            mode = "sad-change"
        else:                                   # after a fix: a regression from the last record
            mode, rec = "regression", w.get("last_record") or rec
        reg_range = f"{(w.get('it_head') if not first else inp.get('base_commit')) or ''}..HEAD".lstrip(".")
        return {"id": task["id"], "kind": "it", "title": task["title"], "project": task["project"], "root": wt.as_posix(),
                "out_dir": vz.project_out(p, "it"),
                "inputs": {"sad": {"paths": sad}, "templates_dir": inp.get("templates_dir") or {}, "map": inp.get("map") or {},
                           "components": comps, "template_files": inp.get("template_files") or {}},
                "settings": {**s, "mode": mode or "full"},
                "regression": {"on": mode == "regression", "previous": rec, "range": reg_range}}

    def _step_gen_it(self, task: dict[str, Any]) -> None:
        from orchestrator import verify as vz
        if (task.get("settings") or {}).get("skip_it"):
            # 跳过集成测试 (user request 2026-12-23): no swit run, the step passes; the delivery documents say so
            task.setdefault("results", {})["it"] = {"skipped": True, "mode": "skipped", "summary": IT_SKIPPED,
                                                    "gate": {"ok": True}, "time": now_iso()}
            self.store.transition(task, "release_build", "orchestrator", "按任务设置跳过集成测试")
            return
        p, w, wt = self.project(task), task["work"], self._wt(task)
        out = Path(vz.project_out(p, "it"))           # 项目信息's 软件集成测试 folder (user request 2026-12-23)
        out.mkdir(parents=True, exist_ok=True)
        if not w.get("it_rounds") and not w.get("it_mode"):
            sad = next(iter(self.it_task(task)["inputs"]["sad"]["paths"]), "")
            detected, why = self.scripts.sad_mode(self.h, out, sad, task["inputs"].get("components"))
            rec = task["inputs"].get("previous_record") or ""
            # the user's rule: with the previous version's record a regression over the changes, unless the SAD's
            # anchors changed (then the architecture-change mode: new and changed anchors get cases too)
            w["it_mode"] = ("sad-change" if detected == "sad-change" else "regression") if rec else detected
            w["it_mode_why"] = why
            self.store.save(task)
        it = self.it_task(task)
        pf = out / "swit_project.json"
        try:
            existing = json.loads(pf.read_text(encoding="utf-8")) if pf.is_file() else {}
        except (OSError, ValueError):
            existing = {}
        cfg = vz.swit_project(it, existing)
        pf.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        ws = out / cfg.get("workspace", "swit_ws")
        mode = vz.build_it_job(it, pf, "")["mode"]
        have, chosen = vz.it_templates(cfg["templates"]["dir"]), it["inputs"].get("template_files") or {}
        due = {k: (chosen.get(k) if chosen.get(k) in have[k] else (have[k] or [""])[0]) for k in vz.IT_DUE.get(mode, ())}
        for problem in vz.convert_templates(self.scripts, due, ws / "templates")[1] + \
                vz.convert_templates(self.scripts, {"sad": cfg["sad"]["path"]}, ws / "sad")[1]:
            self._note(task, problem)
        d = self.runs / task["id"]
        d.mkdir(parents=True, exist_ok=True)
        n = len(w.get("it_rounds") or []) + 1
        job = d / f"it_job.{n}.json"
        job.write_text(json.dumps(vz.build_it_job(it, pf, projects.effective_build(p)[0]), ensure_ascii=False, indent=2),
                       encoding="utf-8")
        prompt = vz.it_prompt({**it, "out_dir": out.as_posix()}, job).replace("的验证任务", "的集成任务", 1)
        if w.get("it_hint"):
            prompt += "\n\n上一轮集成测试的问题经人工审核，以下按人的意见处理（重新测试 / 补充输入后重测）：\n" + w["it_hint"]
        before = set(quota.state(self.runs, task["id"], "dirty_before", sorted(gitops.dirty_files(wt))))
        res = self._agent(task, "gen_it", prompt, vz.IT_SCHEMA, wt, "", add_dirs=[out.as_posix()])
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        stray = sorted(set(gitops.dirty_files(wt)) - before)
        if stray:                                  # the integration test does not change the code under test
            gitops.discard(wt, stray)
        data = dict(res.data or {})
        mode = data.get("mode") or mode
        rounds = [str(r) for r in data.get("rounds") or []] or ["1"]
        docs = vz.it_deliverables(pf, mode, rounds)
        lacking = [vz.IT_DOC[k] for k in vz.IT_DUE.get(mode, ()) if k not in docs]
        if lacking:
            self._fail(task, "gen_it", f"集成测试模式「{mode}」应输出的交付物没有找到：{'、'.join(lacking)}")
            return
        code, gate = self.scripts.check(pf, mode, rounds)
        oc = it_outcome(pf, rounds, task["inputs"].get("components") or [])
        if oc is None:                                  # swit's files unreadable: the agent's word for the failures
            oc = {"round": rounds[-1], "not_run": [],
                  "failed": [{"id": f.get("id", ""), "title": f.get("title", ""), "component": "", "reason": f.get("why", "")}
                             for f in data.get("failures") or []]}
            if (data.get("cases") or {}).get("failed") and not oc["failed"]:
                oc["failed"] = [{"id": "?", "title": "", "component": "", "reason": data.get("summary", "")}]
        why = {f.get("id"): f.get("why", "") for f in data.get("failures") or []}
        for f in oc["failed"]:
            f["reason"] = why.get(f["id"]) or f["reason"]
        accepted = set(w.get("accepted_cases") or [])
        issues = ([{**f, "verdict": "fail", "kind": ""} for f in oc["failed"] if f["id"] not in accepted]
                  + [{**x, "verdict": "not_run"} for x in oc["not_run"] if x["id"] not in accepted])
        round_ = {**data, "mode": mode, "rounds": rounds, "deliverables": docs, "head": gitops.rev(wt, "HEAD"),
                  "gate": {"ok": code == 0, "output": gate[-2000:]}, "stray_discarded": stray, "time": now_iso(),
                  "outcome": oc, "accepted": sorted(accepted & {x["id"] for x in oc["failed"] + oc["not_run"]})}
        w.setdefault("it_rounds", []).append(round_)
        w["last_record"] = docs.get("regression") or docs.get("record") or w.get("last_record", "")
        w["it_head"] = round_["head"]
        task.setdefault("results", {})["it"] = round_
        for k in ("next_mode", "it_hint"):
            w.pop(k, None)
        if issues:
            # whatever the reason, a person decides what to do (user decision 2026-12-22); agent1 groups them first
            w["it_issues"] = issues
            nf, nn = sum(1 for x in issues if x["verdict"] == "fail"), sum(1 for x in issues if x["verdict"] != "fail")
            self.store.transition(task, "it_analysis", "orchestrator",
                                  f"集成测试未通过：失败 {nf} 条，未执行 {nn} 条；先分析原因，再请人审核")
            return
        self.store.transition(task, "release_build", "orchestrator",
                              f"集成测试通过（{vz.MODE_TEXT.get(mode, mode)}）"
                              + ("" if code == 0 else "；发布门禁有待处理项，确认时列出"))

    # it_analysis -------------------------------------------------
    def _step_it_analysis(self, task: dict[str, Any]) -> None:
        from orchestrator import verify as vz
        p, w, wt = self.project(task), task["work"], self._wt(task)
        issues = w.get("it_issues") or []
        out = Path(vz.project_out(p, "it"))
        docs = doc_paths(task, p)
        lines = "\n".join(f"- `{x['id']}` {x.get('title', '')}" + (f"（组件 {x['component']}）" if x.get("component") else "")
                          + ("：**失败**" if x["verdict"] == "fail" else f"：**未执行**，{NOT_RUN_KIND.get(x.get('kind'), '')}")
                          + f"；swit 记录：{x.get('reason') or '无'}" for x in issues)
        rnd = ((w.get("it_rounds") or [{}])[-1].get("outcome") or {}).get("round", "")
        prompt = (f"你在软件研发工作台的集成任务 {task['id']}（版本 {task['settings']['version']}）里分析集成测试的问题，"
                  "供人审核时决定怎么处理。**只分析，不要修改任何文件。**\n\n"
                  f"当前目录是集成分支 `{w['branch']}` 的 worktree（被测代码）。swit 的工作区在 `{out.as_posix()}`："
                  f"用例库 `swit_ws/cases/cases.json`，本轮记录 `swit_ws/results/round_{rnd}.json`，测试代码在 "
                  "`swit_ws/host/`，测试记录在 `" + (w.get("last_record") or "") + "`。"
                  + (f"SAD：`{docs['sad']}`。" if docs.get("sad") else "")
                  + (f"SRS：`{docs['srs']}`。" if docs.get("srs") else "")
                  + f"\n\n本轮没有通过的用例：\n\n{lines}\n\n"
                  "要求：\n"
                  "- 查清每条用例为什么失败或没有执行：看用例、测试代码、被测代码和 SAD。\n"
                  "- 按**根因**把用例归成问题：同一个原因造成的放进一个问题（例如「应用层绕过驱动层直接写 GPIO」"
                  "「代码缺 SAD 定义的 TickHal」「没有提供目标机 map 文件」）。每条用例只归进一个问题，全部用例都要归进去。\n"
                  "- 每个问题给出建议的处理策略 `suggestion`，取值：`code` 改代码（代码没有按 SAD / 需求实现）；"
                  "`sad` 改架构设计（SAD 本身写错、缺失或和需求矛盾）；`srs` 改需求（需求本身有问题）；"
                  "`retest` 重新测试（代码和文档都没问题，是测试一侧的问题，如测试没写、测试写错）；"
                  "`input` 补充输入后重测（缺 map 文件、组件和源码目录的对应不对等）；"
                  "`ignore` 忽略（本版本可以接受，写进遗留问题）。`why` 写建议的理由，"
                  "`cause` 写清原因和依据（代码位置、SAD 章节）。最终由人决定，你的建议只作参考。\n\n"
                  "完成后按要求的 JSON 返回：`summary` 一两句总体结论；`problems` 问题列表（`title` 一句话标题、"
                  "`cases` 用例 ID、`cause`、`suggestion`、`why`）。")
        before = set(quota.state(self.runs, task["id"], "dirty_before", sorted(gitops.dirty_files(wt))))
        res = self._agent(task, "it_analysis", prompt, ANALYSIS_SCHEMA, wt, "",
                          add_dirs=[out.as_posix(), *(str(Path(v).parent) for v in docs.values())])
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        stray = sorted(set(gitops.dirty_files(wt)) - before)
        if stray:
            gitops.discard(wt, stray)
        data = res.data or {}
        known = {x["id"]: x for x in issues}
        problems, placed = [], set()
        for pr in data.get("problems") or []:
            ids = [c for c in pr.get("cases") or [] if c in known and c not in placed]
            if not ids:
                continue
            placed |= set(ids)
            sug = pr.get("suggestion") if pr.get("suggestion") in STRATEGIES else "code"
            problems.append({"title": pr.get("title", ""), "cases": ids, "cause": pr.get("cause", ""),
                             "suggestion": sug, "why": pr.get("why", "")})
        left = [x for x in issues if x["id"] not in placed]
        for kind in dict.fromkeys(("fail" if x["verdict"] == "fail" else x.get("kind", "missing")) for x in left):
            ids = [x["id"] for x in left if ("fail" if x["verdict"] == "fail" else x.get("kind", "missing")) == kind]
            problems.append({"title": "失败的用例（分析没有归类）" if kind == "fail" else NOT_RUN_KIND.get(kind, "未执行的用例"),
                             "cases": ids, "cause": "分析结果里没有这些用例，按 swit 记录归类",
                             "suggestion": "code" if kind == "fail" else SUGGEST_FOR_KIND.get(kind, "code"), "why": ""})
        for i, pr in enumerate(problems, 1):
            pr["id"] = f"P{i}"
        w["it_problems"] = problems
        w["it_summary"] = data.get("summary", "")
        self.store.transition(task, "it_review", "orchestrator",
                              f"集成测试的问题已归成 {len(problems)} 个，等待人工审核处理方式")

    # fixing ------------------------------------------------------
    def _step_fixing(self, task: dict[str, Any]) -> None:
        p, w, wt = self.project(task), task["work"], self._wt(task)
        fix = w.get("pending_fix") or {"kind": "review", "detail": ""}
        build = projects.effective_build(p)[0]
        docs = p.get("docs") or {}
        ut_root, swdd_dir = projects.unit_test_root(p), projects.swdd_dir(p, wt, "HEAD")
        protected = [x for x in (docs.get("srs"), docs.get("sad"), projects.trace_list_of(docs.get("srs"))) if x] + [swdd_dir, ut_root, "aspice"]
        extra = ""
        if fix["kind"] == "code_review":
            extra = code_review.FIX_RULE + "\n\n"
            if w.get("fix_goals"):
                extra += ("评审的代码里有为解决下面的问题改的部分，改评审问题时不要丢掉原来的目的：\n\n"
                          + "\n\n".join(f"{FIX_KIND.get(g['kind'], g['kind'])}：\n{g['detail'][:3000]}" for g in w["fix_goals"]) + "\n\n")
        prompt = (f"你在软件研发工作台的集成任务 {task['id']}（版本 {task['settings']['version']}）里修改代码。\n\n"
                  f"当前目录是集成分支 `{w['branch']}` 的 worktree：多个分支已合并，现在出现了下面的问题"
                  f"（{FIX_KIND[fix['kind']]}）：\n\n{fix['detail']}\n\n{extra}"
                  "要求：\n"
                  "- 找到原因，修改被测源码（或构建文件）解决它。**不要修改测试、测试的期望值、SWDD、SAD、SRS**，"
                  f"不要改 {'、'.join(f'`{x}`' for x in protected)} 下的文件。\n"
                  "- 合并进来的各分支的功能都要保留；修改尽量小，沿用现有代码的分层和风格，符合 MISRA C:2012。\n"
                  f"- 改完后运行 `{build}` 编译自检。不要运行 git 命令（编排程序随后提交）。\n"
                  "- 改过的代码（包括新建的模块）随后由代码评审步骤检查；SWDD 和单元测试不在集成任务里更新，不需要你做。\n"
                  "- 原因不在代码里时不要硬改：例如需求或架构文档（SAD）本身和代码的设计不一致、需要人决定按哪个为准，"
                  "或者是编译环境问题。这时 `needs_human` 写明原因，`changes` 留空。人确认后会附上意见再交给你，"
                  "意见里定了按哪个为准，就照着改，不再请人。\n"
                  + ("- 上面的问题已经过人工审核，人选了「改代码」并附了意见：**照意见改，不要再请人决定按哪个为准**；"
                     "只有意见本身无法执行、或改代码之外还需要人决定时，才写 `needs_human`（任务会回到人工审核）。"
                     "SAD / SRS 如果需要改，人会另选「改架构设计 / 改需求」，你不用管。\n"
                     "- 没有执行的用例：SAD 的组件在 worktree 里已有源码（包括本次新建的）、只是没接入集成测试，"
                     "就在 `components` 里报出组件简称和源码目录（相对 worktree）；代码齐全、只是测试一侧没有执行，"
                     "`retest` 写 true。\n" if fix["kind"] == "it" else "")
                  + "- 为实现 SAD 的组件新建了源码目录时，在 `components` 里报出组件简称和目录，集成测试会把它纳入。\n\n"
                  "完成后按要求的 JSON 返回：`summary` 一两句说明；`cause` 原因；`changes` 改了哪些文件、怎么改的；"
                  "`needs_human` **只写必须由人决定的事**（写了任务会停下等人），没有就写空字符串；"
                  "`notes` 其他需要人知道的事，没有就写空字符串；`components` 组件和源码目录的对应（`component`、`dir`），"
                  "没有就给空数组；`retest` 不改代码、只需重新跑集成测试时为 true，否则 false；"
                  + code_review.ANSWERS_FIELD +
                  "编排程序随后会完整编译和重新测试，不用为此请人。")
        res = self._agent(task, "fixing", prompt, FIX_SCHEMA, wt, build)
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        touched = [c for c in gitops.dirty_files(wt) if any(c == x or c.startswith(x.rstrip("/") + "/") for x in protected)]
        if touched:
            gitops.discard(wt, touched)
        data = res.data or {}
        mapped = self._map_components(task, data.get("components") or [])
        if data.get("needs_human"):
            if fix["kind"] == "it":                # back to the person's review of the same problems
                w.pop("pending_fix", None)
                w["review_note"] = f"改代码时 agent 需要你决定：{data['needs_human']}"
                self.store.transition(task, "it_review", "orchestrator", w["review_note"][:200])
                return
            w["blocked_fix"] = fix
            self._block(task, "fixing", f"{FIX_KIND[fix['kind']]}需要人决定：{data['needs_human']}")
            return
        self._after_build_trial(task)
        sha = gitops.commit_all(wt, f"集成 {task['id']}：修复{FIX_KIND[fix['kind']]}：{data.get('summary', '')}"[:200])
        task.setdefault("results", {}).setdefault("fixes", []).append(
            {"kind": fix["kind"], "summary": data.get("summary", ""), "cause": data.get("cause", ""),
             "changes": data.get("changes") or [], "notes": data.get("notes", ""), "commit": sha or "",
             "mapped": mapped, "retest": bool(data.get("retest")), "discarded": touched, "time": now_iso()})
        w.pop("pending_fix", None)
        if fix["kind"] == "code_review":
            w["review_answers"] = data.get("review_answers") or []
        elif sha:
            w.setdefault("fix_goals", []).append({"kind": fix["kind"], "detail": fix["detail"]})
        if sha:
            self.store.transition(task, "build_check", "orchestrator", f"已修改并提交：{data.get('summary', '')}"[:200])
        elif fix["kind"] == "code_review":
            self.store.transition(task, "code_review", "orchestrator", "没有改代码，已回答评审的问题，再评审一次")
        elif fix["kind"] in ("it", "review") and (mapped or data.get("retest")):
            self.store.transition(task, "gen_it", "orchestrator",
                                  ("组件接入集成测试：" + "、".join(mapped) + "；" if mapped else "")
                                  + "代码不用改，重新跑集成测试")
        elif fix["kind"] == "it":
            w["review_note"] = f"agent 没有改动任何代码：{data.get('summary', '')}"
            self.store.transition(task, "it_review", "orchestrator", w["review_note"][:200])
        else:
            w["blocked_fix"] = fix
            self._block(task, "fixing", f"agent 没有改动任何代码，{FIX_KIND[fix['kind']]}没有解决：{data.get('summary', '')}")

    def _on_branch(self, task: dict[str, Any], path: str) -> bool:
        try:
            return (self._wt(task) / Path(path).relative_to(Path(self.project(task)["repo"]))).is_dir()
        except ValueError:
            return Path(path).is_dir()

    def _map_components(self, task: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
        """Components the fixing agent found (or created) the source folder of: into the task's component table, so
        the next integration test round integrates them (a new LED component stayed "out of scope" in the demo-fw
        run, 2026-12-22). Returns '<component> -> <folder>' for each one taken."""
        p, wt = self.project(task), self._wt(task)
        comps = task["inputs"].get("components") or []
        done = []
        for r in rows:
            short, d = (r.get("component") or "").strip(), (r.get("dir") or "").strip().replace("\\", "/").strip("/")
            row = next((c for c in comps if short and short in (c.get("short"), c.get("id"))), None)
            if not row or not d or not (wt / d).is_dir() or ".." in Path(d).parts:
                if short:
                    self._note(task, f"agent 报的组件对应没有采用：{short} → {d or '（空）'}（组件不在 SAD 组件表里或目录不存在）")
                continue
            if row.get("source") == "不在范围" and row.get("why"):       # the architecture's word, not the agent's
                self._note(task, f"agent 报的组件对应没有采用：{row['short']} → {d}（不在集成测试范围：{row['why']}）")
                continue
            new = (Path(p["repo"]) / d).as_posix()
            have = row.get("dir") or ""
            on_branch = bool(have) and row.get("source") != "不在范围" and self._on_branch(task, have)
            if not on_branch:
                row.update(dir=new, source="集成时补充")
                done.append(f"{row['short']} → {d}")
            elif new != have and new not in (row.get("extra_dirs") or []):
                # one SAD component in several folders (HAL = gpio_hal + tick_hal in the demo-fw run, 2026-12-22):
                # the folder the component already has stays, the new one is added
                row["extra_dirs"] = [*(row.get("extra_dirs") or []), new]
                done.append(f"{row['short']} → {d}（追加）")
        if done:
            self.store.save(task)
        return done

    # doc_fix -----------------------------------------------------
    def _step_doc_fix(self, task: dict[str, Any]) -> None:
        """The SAD / SRS changed as the person decided on the review page: the original files (user decision
        2026-12-22), backed up first, with the generators' incremental mode."""
        p, w, wt = self.project(task), task["work"], self._wt(task)
        job = w.get("doc_fix") or {}
        docs = {k: v for k, v in doc_paths(task, p).items() if job.get(k)}
        if not docs:
            self._fail(task, "doc_fix", "要修改的 SAD / SRS 找不到了（只能改 Markdown 文件）")
            return
        # after a pause: the backup made before the agent changed anything, not one of the half-changed documents
        n = quota.state(self.runs, task["id"], "backup", sum(1 for r in task["runs"] if r.get("step") == "doc_fix") + 1)
        backup = self.runs / task["id"] / f"doc_backup.{n}"
        backup.mkdir(parents=True, exist_ok=True)
        before = {}
        for k, f in docs.items():
            quota.keep_copy(Path(f), backup / Path(f).name)
            before[k] = hashlib.md5((backup / Path(f).name).read_bytes()).hexdigest()
        side = projects.trace_list_of(docs.get("srs"))         # the SRS's 追溯清单 changes with it
        side = side if side and Path(side).is_file() else ""
        extra = srs_check.companions(docs["srs"]) if "srs" in docs else []       # with its Visio figures
        for f in extra:
            quota.keep_copy(Path(f), backup / Path(f).name)
        figs = [f for f in extra if f != side]
        tool = {"sad": "sad-generator", "srs": "srs-generator"}
        steps = "\n".join(f"{i}. 调用 `{tool[k]}` skill，按其中的「增量更新模式」修改 `{f}`，依据是下面标为"
                           f"「{STRATEGIES[k]}」的问题和人的意见。" for i, (k, f) in enumerate(docs.items(), 1))
        prompt = (f"你在软件研发工作台的集成任务 {task['id']}（版本 {task['settings']['version']}）里，按人工审核的决定"
                  "修改设计文档。集成测试发现了下面的问题，人审核后决定改文档：\n\n"
                  + "\n\n".join(job[k] for k in docs) + "\n\n"
                  f"当前目录是集成分支 `{w['branch']}` 的 worktree（被测代码，只读参考）。\n\n{steps}\n\n"
                  "要求：\n- 只改上面列出的文档，直接改原文件（已经备份）；不要改代码、测试和其他文件。\n"
                  + (f"- SRS 的追溯清单 `{side}` 随 SRS 同步更新（也已备份），不算其他文件。\n" if side else "")
                  + (f"- SRS 里的 Visio 图受影响时，`.vsdx` 和同名 PNG 一起改（也已备份）：{'、'.join(figs)}。\n" if figs else "")
                  + ("- SRS 的功能间接口图不用改：工作台按改后的输入输出表重新生成。\n" if "srs" in docs else "") +
                  "- 只改与这些问题有关的内容；修订记录里写明来源是集成任务 " + task["id"] + "。\n"
                  + ("- SRS 和 SAD 都要改时，先改 SRS，SAD 的追溯以改后的 SRS 为准。\n" if len(docs) == 2 else "")
                  + "- 代码随后由「改代码」的决定处理，或者集成测试按改后的 SAD 重新派生用例，你不用管。\n\n"
                  "完成后按要求的 JSON 返回：`summary` 一两句说明；`changes` 改了哪些章节 / 条目；"
                  "`notes` 其他需要人知道的事，没有就写空字符串。")
        res = self._agent(task, "doc_fix", prompt, DOCFIX_SCHEMA, wt, "",
                          add_dirs=sorted({str(Path(f).parent) for f in docs.values()}))
        if res is None:
            return
        task = self.store.load(task["id"])
        w = task["work"]
        stray = gitops.dirty_files(wt)
        if stray:                                   # the code is changed by fixing, never here
            gitops.discard(wt, stray)
        changed = [k for k, f in docs.items() if hashlib.md5(Path(f).read_bytes()).hexdigest() != before[k]]
        data = res.data or {}
        settled, note, undrawn = None, "", ""
        if "srs" in changed:                        # what the change left wrong goes back to the agent (2026-12-28)
            before_srs, unchecked = (backup / Path(docs["srs"]).name).read_text(encoding="utf-8", errors="replace"), ""

            def check() -> list[str] | None:
                nonlocal unchecked, undrawn
                undrawn = srs_check.draw(docs["srs"], before_srs)
                found, unchecked = srs_check.findings(docs["srs"], before_srs)
                return found

            def fix(found: list[str], k: int) -> dict[str, Any] | None:
                r = self._agent(task, "doc_fix", srs_check.fix_prompt(Path(docs["srs"]).as_posix(), extra, found, context=(
                    f"你在软件研发工作台的集成任务 {task['id']} 里，刚按人工审核的决定修改了设计文档（原文件已备份）。")),
                    srs_check.FIX_SCHEMA, wt, "", add_dirs=[str(Path(docs["srs"]).parent)], optional=True)
                return dict(r.data or {}) if r else None
            settled = srs_check.settle(check, fix)
            task = self.store.load(task["id"])
            if task["status"] != "doc_fix":         # stopped meanwhile, or paused at the account's limit
                return
            w = task["work"]
            stray = gitops.dirty_files(wt)
            if stray:
                gitops.discard(wt, stray)
            note = f"SRS 的改动没有核对（检查脚本没有运行成功：{unchecked}）" if unchecked else srs_check.warning(settled)
        task.setdefault("results", {}).setdefault("doc_fixes", []).append(
            {"docs": {k: docs[k] for k in changed}, "unchanged": [docs[k] for k in docs if k not in changed],
             "backup": backup.as_posix(), "summary": data.get("summary", ""), "changes": data.get("changes") or [],
             "notes": data.get("notes", ""), "warnings": [x for x in (undrawn, note) if x],
             **({"srs_check": settled} if settled else {}), "time": now_iso()})
        if not changed:
            w["review_note"] = f"agent 没有改动文档：{data.get('summary', '')}"
            self.store.transition(task, "it_review", "orchestrator", w["review_note"][:200])
            return
        if "sad" in changed:
            w["sad_edited"], w["next_mode"] = True, "sad-change"
        w.pop("doc_fix", None)
        nxt = w.pop("after_docs", "gen_it")
        self.store.transition(task, nxt, "orchestrator",
                              f"已修改 {'、'.join(k.upper() for k in changed)}：{data.get('summary', '')}"[:200]
                              + "".join(f"；{x}" for x in (undrawn, note) if x))

    # release_build -----------------------------------------------
    def _step_release_build(self, task: dict[str, Any]) -> None:
        p, wt = self.project(task), self._wt(task)
        cmd, clean, _ = projects.effective_build(p)
        log = self.runs / task["id"] / "release_build.log"
        started = dt.datetime.now().timestamp()
        res = self.scripts.build(wt, cmd, clean, float((p.get("build") or {}).get("timeout_s", 300)), log)
        self._after_build_trial(task)
        if res.exit_code != 0:
            self._need_fix(task, "build", f"编译发布文件失败（退出码 {res.exit_code}），输出末尾：\n{res.tail}")
            return
        files = self.find_artifacts(task, started)
        if not files:
            self._block(task, "release_build", "编译通过，但没有找到发布文件（.hex / .bin / .s19 / .elf 等）："
                        "请在任务里填写发布文件的位置（如 Debug/*.hex），修改配置后重试")
            return
        out = release_dir(task)
        out.mkdir(parents=True, exist_ok=True)
        rows = []
        for f in files:
            dst = out / f.name
            shutil.copyfile(f, dst)
            rows.append({"name": f.name, "source": f.relative_to(wt).as_posix(), "path": dst.as_posix(), **checksums(dst)})
        task.setdefault("results", {})["release"] = {"dir": out.as_posix(), "files": rows, "commit": gitops.rev(wt, "HEAD")}
        self.store.transition(task, "gen_docs", "orchestrator", f"发布文件 {len(rows)} 个：{'、'.join(r['name'] for r in rows)}")

    def find_artifacts(self, task: dict[str, Any], since: float = 0.0) -> list[Path]:
        wt = self._wt(task)
        patterns = [x.strip() for x in re.split(r"[;；,，\n]", task["inputs"].get("artifact_glob") or "") if x.strip()]
        if patterns:
            hits = {q for pat in patterns for q in wt.glob(pat) if q.is_file()}
            return sorted(hits)
        found = [q for q in wt.rglob("*") if q.is_file() and q.suffix.lower() in ARTIFACT_EXT and ".git" not in q.parts
                 and q.stat().st_mtime >= since - 1]
        if not found:
            return []
        newest = max(q.stat().st_mtime for q in found)
        return sorted(q for q in found if q.stat().st_mtime >= newest - 120)   # the files of this build

    # gen_docs ----------------------------------------------------
    def release_info(self, task: dict[str, Any]) -> dict[str, Any]:
        p, w, inp, s = self.project(task), task["work"], task["inputs"], task["settings"]
        wt = self._wt(task)
        base = inp.get("base_commit") or ""
        log = gitops.git(wt, "log", "--no-merges", "--format=%h%x1f%ad%x1f%an%x1f%s", "--date=short", f"{base}..HEAD",
                         check=False).stdout if base else ""
        commits = [dict(zip(("sha", "date", "author", "subject"), (line.split("\x1f") + [""] * 4)[:4]))
                   for line in log.splitlines() if line]
        reqs = self.reqs()
        branches = []
        for m in (task.get("results") or {}).get("merges") or []:
            item = linked_items(reqs, m["ref"])
            branches.append({"ref": m["ref"], "sha": m["sha"][:10], "note": m.get("note", ""),
                             **({"item": item} if item else {})})
        it = (task.get("results") or {}).get("it") or {}
        rounds = w.get("it_rounds") or []
        return {"project": task["project"], "version": s.get("version", ""), "doc_version": s.get("doc_version", "V0.1"),
                "date": dt.date.today().isoformat(), "target_branch": inp.get("target", ""),
                "integration_branch": w.get("branch", ""), "integration_head": gitops.rev(wt, "HEAD"),
                "previous_version": {"ref": inp.get("base_ref", ""), "commit": base},
                "merged_branches": branches, "commits_since_previous": commits,
                "fixes": (task.get("results") or {}).get("fixes") or [],
                "code_review": review_info(task), "unit_tests": unit_info(task),
                "integration_test": {"mode": it.get("mode", ""), "summary": it.get("summary", ""), "cases": it.get("cases") or {},
                                     "function_coverage": it.get("function_coverage"), "call_coverage": it.get("call_coverage"),
                                     "resources": it.get("resources", ""), "na": it.get("na") or [],
                                     "rounds": len(rounds), "deliverables": it.get("deliverables") or {},
                                     "gate_ok": (it.get("gate") or {}).get("ok"),
                                     "not_run": [{**x, "kind_text": NOT_RUN_KIND.get(x.get("kind"), "")}
                                                 for x in (it.get("outcome") or {}).get("not_run") or []],
                                     "failed": (it.get("outcome") or {}).get("failed") or [],
                                     "accepted": (task.get("results") or {}).get("accepted") or []},
                "release_files": ((task.get("results") or {}).get("release") or {}).get("files") or [],
                "people": s.get("people") or {}}

    def _step_gen_docs(self, task: dict[str, Any]) -> None:
        out = release_dir(task)
        out.mkdir(parents=True, exist_ok=True)
        info = self.release_info(task)
        info_path = out / "release_info.json"
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        it_dir = out / "集成测试"
        it_dir.mkdir(exist_ok=True)
        for key, path in (info["integration_test"]["deliverables"] or {}).items():
            if Path(path).is_file():
                shutil.copyfile(path, it_dir / Path(path).name)
        inp = task["inputs"]
        library = inp.get("deliver_templates") or ""
        if not library:
            files = write_builtin_docs(out, info)
            task.setdefault("results", {})["docs"] = {"files": files, "info": info_path.as_posix(), "builtin": True,
                                                      "tbd": []}
            self.store.transition(task, "pending_confirm", "orchestrator",
                                  "交付文件已整理（没有选模板，用内置的版本发布说明和软件移交单），等待确认")
            return
        # swit's delivery mode (user decision 2026-12-22): each document filled on the previous version's one
        jd = self.runs / task["id"] / "release"
        job_path = jd / "release_job.json"
        kind = inp.get("release_kind") or RELEASE_KINDS[0]
        args = ["init", "--job-dir", jd.as_posix(), "--kind", kind, "--version",
                release_sets(inp, task["settings"])[0].split("=", 1)[1], "--prev-ref", inp.get("base_ref") or "",
                "--prev-commit", inp.get("base_commit") or "", "--templates", library, "--repo", self._wt(task).as_posix(),
                "--out", out.as_posix()]
        if inp.get("prev_deliver"):
            args += ["--prev-dir", inp["prev_deliver"]]
        for f in info["release_files"]:
            args += ["--file", f["path"]]
        for x in release_sets(inp, task["settings"])[1:]:
            args += ["--set", x]
        # after a pause the agent has begun to fill in the draft that `init` makes: not made again
        for step in ("init", "facts") if not (quota.going_on(self.runs, task["id"]) and job_path.is_file()) else ():
            if step == "facts":
                job = json.loads(job_path.read_text(encoding="utf-8"))
                job["integration_test"] = self._release_it(task)
                job["unit_test"] = self._release_ut(task)
                job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
                args = ["facts", "--job", job_path.as_posix()]
            code, log = self.scripts.release(args)
            if code != 0 or not job_path.is_file():
                self._fail(task, "gen_docs", f"交付模式 {step} 没有成功（退出码 {code}）：{log[-800:]}")
                return
        swit = (CODE_ROOT / "skills" / "swit" / "scripts" / "swit.py").as_posix()
        prompt = (f"你在软件研发工作台的集成任务 {task['id']}（{task['project']} 版本 {info['version']}）里整理交付文件（{kind}）。\n\n"
                  "使用 `swit` skill，按其中的「交付模式」执行（详见它的 references/release.md）。工作台已经跑过 "
                  f"`release init` 和 `release facts`：\n- 任务文件：`{job_path.as_posix()}`\n"
                  f"- 事实：`{(jd / 'release_facts.json').as_posix()}`（上一版文档的各栏目、版本、提交和其中的缺陷编号、"
                  "改动的文件、发布文件、设计文档、测试结论）\n"
                  f"- 内容草稿：`{(jd / 'release_content.json').as_posix()}`\n"
                  f"- 本次集成的其他信息：`{info_path.as_posix()}`（合并的分支、自动修改记录、代码评审、遗留问题）\n\n"
                  + (f"**单元测试**：本次集成{info['unit_tests']['summary']}。文档里不要写单元测试已通过。\n\n"
                     if info["unit_tests"].get("done") is False else "") +
                  "你要做的：把内容草稿里所有【待填：…】写成本次的内容，其余已填的值不要改（【TBD-待补充：…】留给人）：\n"
                  "- 修改前 / 修改后内容、版本说明：按上一版的写法写本次变更，APP / BOOT 分组；提交说明里有缺陷编号就带上，"
                  "没有只写内容；双语的文档中英文都写；\n"
                  "- 移交类型按变更内容选；\n"
                  "- 代码评审检查单（有的话）：审查 facts 里提交区间的源码改动，逐项给出结果（取 facts 里的下拉值），"
                  "不通过的写发现并在 defects_add 里加缺陷（发现阶段写预审）；\n"
                  "- 「必须提交」清单按 facts.design_docs 核对版本号；有新增功能时在发布管理表的 functions_add 里追加。\n"
                  f"写完运行 `python \"{swit}\" release build --job \"{job_path.as_posix()}\"` 和 `... release check --job ...`，"
                  "直到 check 通过。只改内容文件和输出目录，不要改代码和其他文件。\n\n"
                  "完成后按要求的 JSON 返回：`summary` 一两句说明；`files` 每份交付文件（`template` 底稿、`output` 输出）；"
                  "`tbd` 留给人补充的项。")
        res = self._agent(task, "gen_docs", prompt, DOCS_SCHEMA, jd, "",
                          add_dirs=[out.as_posix(), jd.as_posix(), library] + ([inp["prev_deliver"]]
                                                                               if inp.get("prev_deliver") else []))
        if res is None:
            return
        task = self.store.load(task["id"])
        for step in ("build", "check"):                 # the workbench's own run decides, not the agent's word
            code, log = self.scripts.release([step, "--job", job_path.as_posix()])
            if step == "build" and code != 0:
                self._fail(task, "gen_docs", f"交付文件生成失败：{log[-800:]}")
                return
        try:
            report = json.loads((jd / "release_check.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {"ok": False, "failures": [f"没有门禁结果：{log[-400:]}"]}
        if code != 0 or not report.get("ok"):
            self._fail(task, "gen_docs", "交付文件没有通过门禁：\n" + "\n".join(f"- {x}" for x in report.get("failures") or [log[-400:]]))
            return
        data = res.data or {}
        task.setdefault("results", {})["docs"] = {
            "files": [o["output"] for o in report.get("outputs") or []], "info": info_path.as_posix(), "builtin": False,
            "release_job": job_path.as_posix(), "kind": kind, "summary": data.get("summary", ""),
            "tbd": [f"{x['where']}：{x['what']}" for x in report.get("tbd") or []],
            "carried": report.get("carried") or [], "skipped": report.get("skipped") or [],
            "notes": (report.get("notes") or []) + (report.get("warnings") or [])}
        self.store.transition(task, "pending_confirm", "orchestrator",
                              f"交付文件已整理（{kind}，{len(task['results']['docs']['files'])} 份），等待确认")

    def _release_it(self, task: dict[str, Any]) -> dict[str, Any]:
        it = (task.get("results") or {}).get("it") or {}
        if not it:
            return {}
        if it.get("skipped"):                   # skipped counts as passed (user request 2026-12-23)
            return {"passed": True, "skipped": True, "mode": "skipped", "summary": IT_SKIPPED, "cases": {}, "accepted": []}
        return {"passed": bool((it.get("gate") or {}).get("ok")), "mode": it.get("mode", ""),
                "summary": it.get("summary", ""), "cases": it.get("cases") or {}, "accepted": it.get("accepted") or []}

    def _release_ut(self, task: dict[str, Any]) -> dict[str, Any]:
        rounds = ((task.get("results") or {}).get("unit") or {}).get("rounds") or []
        if not rounds:
            return {}
        return {"passed": not rounds[-1].get("problems"), "summary": rounds[-1].get("summary", ""),
                "modules": rounds[-1].get("modules") or []}

    def _step_finalizing(self, task: dict[str, Any]) -> None:
        p, w, inp, s = self.project(task), task["work"], task["inputs"], task["settings"]
        repo, wt, target, version = Path(p["repo"]), self._wt(task), inp["target"], s["version"]
        remote = self._remote(p)
        if remote:
            try:
                tip = gitops.remote_branch(repo, remote, target)
            except gitops.GitError as e:
                tip = None
                self._note(task, f"读取远程 {remote}/{target} 失败，按本地分支合入：{e}")
            if tip and tip != gitops.rev(repo, target):
                if gitops.is_ancestor(repo, target, tip):
                    gitops.fast_forward(repo, target, tip)
                elif not gitops.is_ancestor(repo, tip, target):
                    self._block(task, "finalizing", f"本地 {target} 和远程 {remote}/{target} 已经分叉，请先处理后再继续")
                    return
        tip = gitops.rev(repo, target)
        if not gitops.is_ancestor(repo, tip, w["branch"]):
            # the target moved since the integration started: bring it in and check everything again
            w.setdefault("extra", []).append(target)
            w["merged"] = [r for r in w["merged"] if r != target]
            self.store.transition(task, "merging", "orchestrator",
                                  f"目标分支 {target} 在集成期间有新提交：先合进集成分支，重新编译和测试后再确认")
            return
        msg = f"集成 {version}：合入 {w['branch']}（{task['id']}）"
        sha = w.get("merge_commit") or gitops.merge_no_ff(repo, target, w["branch"], msg)
        w["merge_commit"] = sha
        if not tag_exists(repo, version):
            gitops.git(repo, "tag", "-a", version, "-m", f"{task['project']} {version}（{task['id']}）", sha)
        elif gitops.rev(repo, f"{version}^{{commit}}") != sha:
            self._block(task, "finalizing", f"标签 {version} 已经存在且不在本次的合并提交上，请人工处理")
            return
        pushed, errors = [], []
        if remote:
            for what, fn in ((target, lambda: self.scripts.push(repo, remote, target)),
                             (version, lambda: self.scripts.push_tag(repo, remote, version)),
                             (w["branch"], lambda: self.scripts.push(repo, remote, w["branch"]))):
                try:
                    fn()
                    pushed.append(what)
                except gitops.GitError as e:
                    errors.append(f"{what}：{e}")
        warnings = gitops.remove_worktree(repo, wt, w["branch"], delete_branch=False)
        task["push_pending"] = bool(errors)
        task.setdefault("results", {})["final"] = {"merge_commit": sha, "tag": version, "pushed": pushed,
                                                   "push_errors": errors, "remote": remote or "", "warnings": warnings}
        note = f"已合入 {target}（{sha[:10]}）并打标签 {version}" + (
            f"，已推送到 {remote}" if remote and not errors else "；推送失败，可重新推送" if errors else "；没有远程，未推送")
        self.store.transition(task, "done", "orchestrator", note)

    # ---------------------------------------------------------- the agent
    def _agent(self, task: dict[str, Any], step: str, prompt: str, schema: dict[str, Any], workdir: Path, build: str,
               *, rules: str | None = None, add_dirs: list[str] | None = None, optional: bool = False):
        """Run one agent step; None when it was stopped, paused at the account's limit or failed (the task has been moved
        on; an `optional` one that fails leaves the task where it is)."""
        from orchestrator.agents import StepPolicy, run_agent
        agent = models.agent_for(self.cfg, f"integrate.{step}")
        review = step == code_review.STEP
        tools = ["Read", "Glob", "Grep"] if step == "it_analysis" else ["Read", "Glob", "Grep", "Edit", "Write"]
        if step in ("gen_it", "gen_docs", "doc_fix"):
            tools += ["Skill", "Bash", "PowerShell"]
        elif build:
            tools += [f"Bash({build})", f"Bash({build} *)", f"PowerShell({build})", f"PowerShell({build} *)"]
        policy = StepPolicy(allowed_tools=tools, disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"],
                            codex_sandbox="workspace-write", add_dirs=sorted(set(add_dirs or [])))
        if review:
            policy = code_review.policy()
        n = sum(1 for r in task["runs"] if r.get("step") == step) + 1
        log_base = self.runs / task["id"] / f"{step}.{n}"
        log_base.parent.mkdir(parents=True, exist_ok=True)
        timeout = (self.cfg.get("timeouts") or {}).get(f"integrate_{step}", DEFAULT_TIMEOUT_S[step])
        started = now_iso()
        res = quota.call(
            self.runs, task["id"], step + (".fix" if optional else ""), self.runner or run_agent,
            agent, self._spec(step, agent), prompt, once=not optional, again=review,
            workdir=workdir, timeout_s=timeout, schema=schema, log_base=log_base, policy=policy, rules=rules,
            retries=self.cfg.get("agent_retry", 1), on_event=self.on_event,
            stop_requested=lambda: control.pending(self.runs, task["id"]) is not None)
        task = self.store.load(task["id"])
        self._ran(task, res, {"step": step, "agent": agent, "started_at": started, "ended_at": now_iso(), "ok": res.ok,
                             "error": res.error or "", "duration_s": res.duration_s, "cost_usd": res.cost_usd, **run_fields(res),
                             "logs": res.logs})
        self.store.save(task)
        if self._stopped(task, step, discard=True):
            return None
        if self._out_of_quota(task, step, res):
            return None
        if not res.ok and optional:
            return None
        if not res.ok:
            self._fail(task, step, f"{STATUS_LABEL[step]}没有完成：{fail_text(res)}"
                       + (code_review.failed_hint(res.cli) if review else ""))
            return None
        return res

    def _spec(self, step: str, agent: str) -> Any:
        from orchestrator.agents import spec_from_config
        return spec_from_config(self.cfg, agent, f"integrate.{step}")

    # ---------------------------------------------------------- what a person does
    def submit(self, iid: str) -> None:
        task = self.store.load(iid)
        if task["status"] != "draft":
            raise ActionError(f"{iid} 不在待提交状态")
        problems = problems_before_start(task, (self.cfg.get("projects") or {}).get(task["project"]))
        if problems:
            raise ActionError("；".join(problems))
        task["results"], task["work"] = {}, {}
        task_inputs.note(task, input_rows(task), (self.cfg.get("projects") or {}).get(task["project"]))
        self._go(task, "merging", "提交并入队")

    def retry(self, iid: str) -> None:
        task = self.store.load(iid)
        if task["status"] != "failed":
            raise ActionError(f"{iid} 不是执行失败状态")
        task.pop("fail_reason", None)
        self._go(task, task.get("failed_step") or "merging", f"重试：从「{STATUS_LABEL.get(task.get('failed_step', ''), '')}」开始")

    def resume(self, iid: str, note: str = "") -> None:
        """需人工介入 -> the step that stopped, with the person's note (e.g. after resolving it by hand)."""
        task = self.store.load(iid)
        if task["status"] != "blocked":
            raise ActionError(f"{iid} 不在需人工介入状态")
        step = task.pop("blocked_step", None) or "merging"
        task.pop("block_reason", None)               # it is in the history; the task page shows the current state
        w = task.setdefault("work", {})
        if step in ("fixing", "resolving"):
            w["fix_counts"], w["resolve_tries"] = {}, {}
        blocked_fix = w.pop("blocked_fix", None)
        if note.strip():
            if step == "fixing":
                pf = w.get("pending_fix") or blocked_fix or {"kind": "review", "detail": ""}
                w["pending_fix"] = {**pf, "detail": f"{pf.get('detail', '')}\n\n人工确认：{note.strip()}".strip()}
            task.setdefault("notes", []).append({"time": now_iso(), "text": f"人工：{note.strip()}"})
        if step == "fixing" and not w.get("pending_fix"):
            step = "build_check"                 # the person fixed it by hand in the worktree: check it
            if (blocked_fix or {}).get("kind") == "code_review":     # or finds nothing wrong with what the review said
                self._let_go(task)
        w["by_hand"] = True
        self._go(task, step, f"继续：从「{STATUS_LABEL.get(step, step)}」开始" + (f"（{note.strip()}）" if note.strip() else ""))

    def review_it(self, iid: str, decisions: dict[str, dict[str, str]]) -> str:
        """The person's strategy per integration test problem (user decision 2026-12-22): {problem id: {"strategy":
        one of STRATEGIES, "note": ...}}. Documents first, then the code, then the integration test again; what is
        let go is recorded as accepted and goes into the release note's 遗留问题."""
        task = self.store.load(iid)
        if task["status"] != "it_review":
            raise ActionError(f"{iid} 不在待审核测试问题状态")
        w = task["work"]
        problems = w.get("it_problems") or []
        docs = doc_paths(task, self.project(task))
        chosen: dict[str, list[dict[str, Any]]] = {k: [] for k in STRATEGIES}
        missing = []
        for pr in problems:
            d = decisions.get(pr["id"]) or {}
            st = d.get("strategy") or ""
            if st not in STRATEGIES:
                missing.append(pr["id"])
                continue
            if st in ("sad", "srs") and st not in docs:
                raise ActionError(f"{pr['id']}：{STRATEGIES[st]}只能改 Markdown 文件，{st.upper()} 不是或找不到；"
                                  "请手动修改后选「补充输入后重测」")
            if st == "ignore" and not (d.get("note") or "").strip():
                raise ActionError(f"{pr['id']}：选「忽略」请写明理由（写进版本发布说明的遗留问题）")
            chosen[st].append({**pr, "note": (d.get("note") or "").strip()})
        if missing:
            raise ActionError("这些问题还没有选处理方式：" + "、".join(missing))

        def block(rows: list[dict[str, Any]], what: str) -> str:
            return "\n\n".join(f"### {r['id']} {r['title']}（{what}）\n- 用例：{'、'.join(r['cases'])}\n"
                                f"- 原因分析：{r['cause'] or '—'}\n- 人的意见：{r['note'] or '（无）'}" for r in rows)
        if chosen["ignore"]:
            ids = [c for r in chosen["ignore"] for c in r["cases"]]
            w["accepted_cases"] = sorted(set(w.get("accepted_cases") or []) | set(ids))
            for r in chosen["ignore"]:
                task.setdefault("results", {}).setdefault("accepted", []).append(
                    {"ids": r["cases"], "title": r["title"], "detail": r["cause"], "note": r["note"], "time": now_iso()})
        task.setdefault("results", {}).setdefault("it_reviews", []).append(
            {"round": len(w.get("it_rounds") or []), "time": now_iso(),
             "problems": [{"id": r["id"], "title": r["title"], "cases": r["cases"], "strategy": st, "note": r["note"]}
                          for st, rows in chosen.items() for r in rows]})
        w.pop("review_note", None)
        doc_job = {k: block(chosen[k], STRATEGIES[k]) for k in ("sad", "srs") if chosen[k]}
        if chosen["code"]:
            w["pending_fix"] = {"kind": "it", "ids": [c for r in chosen["code"] for c in r["cases"]],
                                "detail": f"集成测试的问题（测试记录：{w.get('last_record', '')}）：\n\n"
                                          + block(chosen["code"], "改代码")}
        hint = [*chosen["retest"], *chosen["input"]]
        if hint:
            w["it_hint"] = block(chosen["retest"], "重新测试") + ("\n\n" if chosen["retest"] and chosen["input"] else "") \
                + block(chosen["input"], "补充输入后重测")
        summary = "；".join(f"{STRATEGIES[k]} {len(v)} 个" for k, v in chosen.items() if v)
        if doc_job:
            w["doc_fix"], w["after_docs"] = doc_job, ("fixing" if chosen["code"] else "gen_it")
            nxt = "doc_fix"
        elif chosen["code"]:
            nxt = "fixing"
        elif hint:
            nxt = "gen_it"
        else:
            nxt = "release_build"
        self._go(task, nxt, f"人工审核集成测试问题：{summary}")
        return f"已按审核决定处理：{summary}"

    def confirm(self, iid: str, note: str = "") -> None:
        task = self.store.load(iid)
        if task["status"] != "pending_confirm":
            raise ActionError(f"{iid} 不在待确认状态")
        self._go(task, "finalizing", "确认：合入目标分支、打标签、推送" + (f"（{note.strip()}）" if note.strip() else ""))

    def return_(self, iid: str, comment: str) -> None:
        task = self.store.load(iid)
        if task["status"] != "pending_confirm":
            raise ActionError(f"{iid} 不在待确认状态")
        if not comment.strip():
            raise ActionError("请写明要修改的地方")
        task["work"]["pending_fix"] = {"kind": "review", "detail": comment.strip()}
        task["work"].setdefault("fix_counts", {})["review"] = task["work"].get("fix_counts", {}).get("review", 0) + 1
        self._go(task, "fixing", f"退回修改：{comment.strip()}")

    def repush(self, iid: str) -> str:
        task = self.store.load(iid)
        fin = (task.get("results") or {}).get("final") or {}
        if task["status"] != "done" or not task.get("push_pending"):
            raise ActionError(f"{iid} 没有待推送的内容")
        p = self.project(task)
        repo, remote = Path(p["repo"]), self._remote(p)
        if not remote:
            raise ActionError("工程没有可推送的远程")
        errors, pushed = [], list(fin.get("pushed") or [])
        target, version, branch = task["inputs"]["target"], task["settings"]["version"], task["work"]["branch"]
        for what, fn in ((target, lambda: self.scripts.push(repo, remote, target)),
                         (version, lambda: self.scripts.push_tag(repo, remote, version)),
                         (branch, lambda: self.scripts.push(repo, remote, branch))):
            if what in pushed:
                continue
            try:
                fn()
                pushed.append(what)
            except gitops.GitError as e:
                errors.append(f"{what}：{e}")
        fin.update(pushed=pushed, push_errors=errors)
        task["push_pending"] = bool(errors)
        done = "已推送" if not errors else "仍有推送失败：" + "；".join(errors)
        self.store.transition(task, "done", "human", f"重新推送：{done}")      # the statistics list it under its 推送失败
        return done

    def cancel(self, iid: str, note: str = "") -> str:
        task = self.store.load(iid)
        if task["status"] in TERMINAL:
            raise ActionError(f"{iid} 已经结束")
        if task["status"] in AUTO:
            control.request(self.runs, iid, "cancel", note)
            control.kill_running(self.runs, iid)
            return "正在停止当前步骤，停下后任务取消（目标分支不受影响，集成分支保留）"
        self.store.transition(task, "cancelled", "human", ("取消；" + note).rstrip("；"))
        return "已取消（目标分支不受影响，集成分支保留）"

    def update_draft(self, iid: str, **changes: Any) -> dict[str, Any]:
        task = self.store.load(iid)
        p = (self.cfg.get("projects") or {}).get(task["project"])
        task_inputs.before_change(task, input_rows(task), p)
        if task["status"] == "it_review":
            # 补充输入后重测: only the integration test inputs a person may add while the task waits
            inp = changes.get("inputs") or {}
            for k in ("map", "components"):
                if k in inp:
                    task["inputs"][k] = inp[k]
            task_inputs.note(task, input_rows(task), p)
            self.store.save(task)
            return task
        if task["status"] not in ("draft", "failed", "cancelled"):
            raise ActionError(f"{iid} 正在排队或执行，不能修改配置")
        task.update(changes)
        if task["status"] != "draft":
            self.store.transition(task, "draft", "human", "修改配置")
        else:
            self.store.save(task)
        return task


# ------------------------------------------------------------------ built-in delivery documents (no templates yet)
def review_info(task: dict[str, Any]) -> dict[str, Any]:
    """The code review for the page and the release documents: {} for a task from before it."""
    r = (task.get("results") or {}).get("review") or {}
    rounds = r.get("rounds") or []
    if not rounds:
        return {"passed": True, "rounds": 0, "summary": r["note"], "findings": []} if r.get("note") else {}
    last = rounds[-1]
    left = code_review.must_fix(last) if last.get("waived") else []
    said = "人工放行，没有修改评审提出的问题" if last.get("waived") else code_review.verdict(last)
    return {"passed": bool(last.get("passed")), "waived": bool(last.get("waived")), "rounds": len(rounds),
            "summary": f"{said}（{len(rounds)} 次评审）", "findings": left}


def unit_info(task: dict[str, Any]) -> dict[str, Any]:
    """The unit tests: not part of an integration since 2026-12-31, which has to be said; an older task's results."""
    res = task.get("results") or {}
    if res.get("unit"):
        return res["unit"]
    mods = (res.get("review") or {}).get("modules") or []
    return {"done": False, "modules": mods, "summary": NO_UT + (
        f"；合并后代码变了的模块：{'、'.join(mods)}，需要时另建详细设计任务和单元测试任务" if mods else "（合并后没有模块的代码需要更新）")}


def write_builtin_docs(out: Path, info: dict[str, Any]) -> list[str]:
    """A release note and a handover sheet in Markdown, from release_info.json, until the user's templates arrive."""
    v, proj = info["version"], info["project"]
    it = info["integration_test"]
    cases = it.get("cases") or {}
    lines = [f"# {proj} {v} 版本发布说明", "",
             f"- 发布日期：{info['date']}", f"- 目标分支：`{info['target_branch']}`（集成分支 `{info['integration_branch']}`，"
             f"提交 `{info['integration_head'][:10]}`）",
             f"- 上个版本：`{info['previous_version']['ref'] or info['previous_version']['commit'][:10]}`"
             f"（`{info['previous_version']['commit'][:10]}`）", "", "## 合入的分支", "",
             "| 分支 | 提交 | 关联任务 | 说明 |", "|---|---|---|---|"]
    for b in info["merged_branches"]:
        item = b.get("item") or {}
        lines.append(f"| `{b['ref']}` | `{b['sha']}` | {item.get('id', '—')} {item.get('title', '')} | {b.get('note', '')} |")
    lines += ["", "## 自上个版本以来的变更", ""]
    lines += [f"- `{c['sha']}` {c['date']} {c['subject']}（{c['author']}）" for c in info["commits_since_previous"]] or ["- （无）"]
    if info["fixes"]:
        lines += ["", "## 集成时的修改", ""]
        lines += [f"- {f['summary']}（原因：{(f.get('cause') or '').rstrip('。')}；提交 `{(f.get('commit') or '')[:10]}`）" for f in info["fixes"]]
    lines += ["", "## 测试结论", ""]
    review, ut = info.get("code_review") or {}, info.get("unit_tests") or {}
    if review:
        lines.append(f"- 代码评审：{review['summary']}")
    if ut.get("done") is False:
        lines.append(f"- 单元测试：{ut['summary']}")
    lines += [f"- 集成测试：{IT_SKIPPED}" if it.get("mode") == "skipped" else
              f"- 集成测试：{it.get('summary', '')}（用例 {cases.get('total', 0)} 条，执行 {cases.get('executed', 0)}，"
              f"通过 {cases.get('passed', 0)}，失败 {cases.get('failed', 0)}，NA {cases.get('na', 0)}）"]
    left = review.get("findings") or []
    if it.get("mode") == "skipped":
        lines.append(f"- 注意：{NOT_RUN_AT_ALL}")
    if left or it.get("accepted") or it.get("not_run") or it.get("na"):
        lines += ["", "## 遗留问题", ""]
        lines += [f"- 代码评审提出、人工放行：`{code_review.where(f)}` {f['summary']}" for f in left]
        # each case once: under the review decision that let it go (demo-fw run 2026-12-22 listed them twice)
        detail = {x["id"]: f"{x['id']} {x.get('title', '')}：失败：{x.get('reason', '')}" for x in it.get("failed") or []}
        detail.update({x["id"]: f"{x['id']} {x.get('title', '')}：未执行（{x.get('kind_text', '')}）：{x.get('reason', '')}"
                       for x in it.get("not_run") or []})
        for a in it.get("accepted") or []:
            lines.append(f"- 人工审核忽略（{a['time'][:10]}）：{a.get('title') or ''}；理由：{a['note']}")
            lines += [f"  - {detail.pop(c, c)}" for c in a.get("ids") or []]
        lines += [f"- {d}" for d in detail.values()]
        lines += [f"- {x.get('id')} {x.get('title')}：转 SWE.6（NA）：{x.get('why')}" for x in it.get("na") or []]
    note = out / f"{safe_filename(proj)}_{safe_filename(v)}_版本发布说明.md"
    note.write_text("\n".join(lines) + "\n", encoding="utf-8")
    people = info.get("people") or {}
    hand = [f"# {proj} {v} 软件移交单", "", "| 项目 | 内容 |", "|---|---|",
            f"| 软件名称 | {proj} |", f"| 软件版本 | {v} |", f"| 移交日期 | {info['date']} |",
            f"| 代码基线 | `{info['target_branch']}` 上的标签 `{v}`（合入后打标签） |",
            f"| 移交人 | {people.get('author') or '【TBD-待补充：移交人】'} |", "| 接收人 | 【TBD-待补充：接收人】 |", "",
            "## 发布文件", "", "| 文件 | 大小（字节） | MD5 | CRC32 |", "|---|---|---|---|"]
    hand += [f"| `{f['name']}` | {f['size']} | `{f['md5']}` | `{f['crc32']}` |" for f in info["release_files"]]
    hand += ["", "## 配套文档", "", "- 版本发布说明：" + note.name, "- 集成测试交付物：`集成测试/`"]
    sheet = out / f"{safe_filename(proj)}_{safe_filename(v)}_软件移交单.md"
    sheet.write_text("\n".join(hand) + "\n", encoding="utf-8")
    return [note.as_posix(), sheet.as_posix()]
