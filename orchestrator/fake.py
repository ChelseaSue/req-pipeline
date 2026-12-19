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
                "| 覆盖需求 | SR-01-001 |", "| 覆盖系统架构 | NA（未提供系统架构） |", "",
                "| 系统需求 ID | 系统需求名称 | 软件需求 | 状态 |", "|---|---|---|---|",
                "| SR-01-001 | 假系统需求 | FAKE_SRS_APP_001 | ✅ |"]
    if job["doc"] == "sad":
        return ["| 组件ID | 组件名 | 层 | 实现需求 |", "|---|---|---|---|", "| C-APP | 假组件 | APP | FAKE_SRS_APP_001 |", "",
                "| 需求 ID | 标题 | 实现组件ID | 状态 |", "|---|---|---|---|", "| FAKE_SRS_APP_001 | 假需求 | C-APP | ✅ |"]
    if job["doc"] == "swdd":
        m = job["module"]["name"]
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
    job_path = Path(re.search(r"任务文件：(\S+?)。", prompt).group(1))
    job = json.loads(job_path.read_text(encoding="utf-8"))
    out = Path(job["output"]["dir"]) / job["output"]["md"]
    out.parent.mkdir(parents=True, exist_ok=True)
    tbd = [d for d in job["decisions"] if d["choice"] == "tbd"]
    body = [f"# {job['title']} {job['doc'].upper()}（假）", "", "## 输入", *[f"- {i['label']}：{i['path']}" for i in job["inputs"]],
            "", "## 待补充", *[f"- {d['label']}：【TBD-待补充：{d['label']}】" for d in tbd], "", *_fake_trace(job)]
    out.write_text("\n".join(body) + "\n", encoding="utf-8")
    data = {"md_path": out.as_posix(), "summary": f"（假）生成 {job['doc'].upper()}", "tbd_count": len(tbd),
            "new_gaps": [], "gates": "（假）通过" if job["doc"] == "sad" else "", "notes": ""}
    if job["doc"] == "swdd":                       # one module per run: SWDD_SCHEMA
        data = {k: v for k, v in data.items() if k != "gates"}
        data.update(summary=f"（假）生成模块 {job['module']['name']} 的 SWDD", units=1, deviations=[])
    return AgentResult(ok=True, data=data, attempts=1, duration_s=1.0, logs=[])
