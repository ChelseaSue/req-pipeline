"""Real executor: git, build gate and merge (step 3). Agent steps are plugged in through `agent_steps`
(step 4); until then they can be faked with `--fake-agents` while git and the build run for real.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from orchestrator import gitops, projects
from orchestrator.machine import AGENT_STEPS, Outcome
from orchestrator.modules import changed_modules
from orchestrator.store import kind_of, now_iso

def branch_name(req: dict[str, Any]) -> str:
    """feature/REQ-xxx for a requirement, bugfix/BUG-xxx for a bug fix."""
    return f"{'bugfix' if kind_of(req) == 'bug' else 'feature'}/{req['id']}"


COMMAND_NOT_FOUND = {9009, 127}          # cmd.exe in a batch / POSIX shells
# cmd.exe /c returns 1 for an unknown command, so the message is checked too (English and Chinese Windows)
NOT_FOUND_MARKERS = ("is not recognized as an internal or external command", "不是内部或外部命令",
                     ": command not found")

AgentSteps = Callable[[str, dict[str, Any]], Outcome]


class RealExecutor:
    def __init__(self, cfg: dict[str, Any], runs_dir: Path, agent_steps: AgentSteps | None = None):
        self.cfg = cfg
        self.runs_dir = Path(runs_dir)
        self.agent_steps = agent_steps

    # ---------------------------------------------------------- helpers
    def _project(self, req: dict[str, Any]) -> dict[str, Any]:
        return self.cfg["projects"][req["project"]]

    def _paths(self, req: dict[str, Any]) -> tuple[Path, str, str, Path]:
        p = self._project(req)
        repo = Path(p["repo"])
        target = req.get("target_branch") or p["target_branch"]
        feature = req.get("feature_branch") or branch_name(req)
        wt = Path(req["worktree"]) if req.get("worktree") else Path(p["worktree_root"]) / req["id"]
        return repo, target, feature, wt

    def _log(self, req: dict[str, Any], name: str) -> Path:
        return (self.runs_dir / req["id"] / name).resolve()

    def _nth(self, req: dict[str, Any], step: str) -> int:
        return sum(1 for r in req["runs"] if r["step"] == step) + 1

    # ---------------------------------------------------------- Executor interface
    def on_approved(self, req: dict[str, Any]) -> None:
        repo, target, feature, wt = self._paths(req)
        gitops.create_worktree(repo, target, feature, wt)
        req["target_branch"], req["feature_branch"], req["worktree"] = target, feature, wt.as_posix()
        req["artifacts"]["base_commit"] = gitops.rev(repo, target)
        # The design-phase snapshot is no longer needed once the requirement has its own worktree
        # (step 5: it used to linger until the next requirement's design started).
        gitops.remove_snapshots(repo, Path(self._project(req)["worktree_root"]))

    def on_abandoned(self, req: dict[str, Any]) -> list[str]:
        if not req.get("worktree"):
            return []
        repo, _, feature, wt = self._paths(req)
        return gitops.remove_worktree(repo, wt, feature, delete_branch=True)

    def on_rewind(self, req: dict[str, Any], to: str) -> None:
        """Reset the feature branch to just before the first commit made by step `to` (or a later step)."""
        from orchestrator.machine import ActionError
        if to not in ("doc_update", "develop", "build_check", "unit_verify", "merging"):
            if req.get("worktree"):
                raise ActionError("已经建了 worktree 的需求不能回退到审核之前的步骤")
            return
        if not req.get("worktree"):
            raise ActionError(f"还没有 worktree，不能回退到 {to}")
        order = ["doc_update", "develop", "build_check", "unit_verify", "merging"]
        later = set(order[order.index(to):])
        commits = req["artifacts"].get("commits", [])
        idx = next((i for i, c in enumerate(commits) if c["step"] in later), None)
        _, _, _, wt = self._paths(req)
        if idx is not None:
            first = next((c["sha"] for c in commits[idx:] if c.get("sha")), None)
            if first:
                gitops.git(wt, "reset", "-q", "--hard", f"{first}^")
            del commits[idx:]
        gitops.git(wt, "reset", "-q", "--hard")             # drop uncommitted leftovers
        gitops.git(wt, "clean", "-fdq")
        for k in [k for k in req["outputs"] if k in later]:
            del req["outputs"][k]

    def after_step_ok(self, step: str, req: dict[str, Any]) -> None:
        _, _, _, wt = self._paths(req)
        summary = str(req["outputs"].get(step, {}).get("summary", "")).strip().splitlines()
        msg = f"[{req['id']}][{step}] {summary[0] if summary else req['title']}"
        sha = gitops.commit_all(wt, msg)
        req["artifacts"].setdefault("commits", []).append(
            {"step": step, "sha": sha, "time": now_iso(), **({} if sha else {"note": "没有改动，未提交"})})

    def changed_modules(self, req: dict[str, Any]) -> list[str]:
        _, target, _, wt = self._paths(req)
        files = gitops.changed_files(wt, target)
        req["artifacts"]["changed_files"] = files
        return changed_modules(files, self._project(req).get("module_roots", []))

    def run_step(self, step: str, req: dict[str, Any]) -> Outcome:
        if step == "build_check":
            return self._build_check(req)
        if step == "merging":
            return self._merging(req)
        if step not in AGENT_STEPS:
            raise ValueError(f"未知步骤 {step}")
        if self.agent_steps is None:
            return Outcome("agent_error", message=f"{step} 需要真实 agent，步骤 4 才接入（调试 git/编译可加 --fake-agents）")
        return self.agent_steps(step, req)

    # ---------------------------------------------------------- script steps
    def _build(self, req: dict[str, Any], log_name: str) -> gitops.BuildResult | None:
        """Run the build gate; None when there is no build command at all (not configured, and the develop
        step did not recognise one either): the gate is skipped (unit_verify still compiles the changed
        modules on the host)."""
        p = self._project(req)
        command, clean, _ = projects.effective_build(p, req)
        if not command:
            return None
        _, _, _, wt = self._paths(req)
        return gitops.run_build(wt, command, (p.get("build") or {}).get("timeout_s", 300), self._log(req, log_name),
                                clean_command=clean or None)

    def _build_check(self, req: dict[str, Any]) -> Outcome:
        r = self._build(req, f"build_check.{self._nth(req, 'build_check')}.log")
        if r is None:
            return Outcome("ok", {"exit_code": None, "skipped": True},
                           "工程没有编译命令（未配置，开发步骤也没识别出来），跳过编译门禁")
        _, _, source = projects.effective_build(self._project(req), req)
        run = {"attempts": 1, "duration_s": r.duration_s, "logs": [str(r.log)]}
        data = {"exit_code": r.exit_code, "log": str(r.log)}
        if r.exit_code is None:
            return Outcome("timeout", data, f"编译超时，日志 {r.log}", run)
        if r.exit_code == 0:
            return Outcome("ok", data, "编译通过" + ("（编译命令由开发步骤从工程文件识别）" if source == "develop" else ""), run)
        if r.exit_code in COMMAND_NOT_FOUND or any(m in r.tail for m in NOT_FOUND_MARKERS):
            # The tool is missing on this machine: not a code problem, reworking the code cannot fix it.
            return Outcome("agent_error", {**data, "tail": r.tail},
                           f"编译工具不存在（退出码 {r.exit_code}）：请在本机安装编译工具，或在项目信息页改正编译命令，"
                           f"然后 resume --to build_check。日志 {r.log}，末尾：\n{r.tail}", run)
        return Outcome("fail", {**data, "tail": r.tail},
                       f"编译失败（退出码 {r.exit_code}），完整日志 {r.log}，末尾：\n{r.tail}", run)

    def _merging(self, req: dict[str, Any]) -> Outcome:
        repo, target, feature, wt = self._paths(req)
        # Re-entry after a crash between merge and state save: already merged, only clean up.
        if gitops.branch_exists(repo, feature) and gitops.is_ancestor(repo, feature, target):
            warnings = gitops.remove_worktree(repo, wt, feature, delete_branch=True)
            sha = gitops.rev(repo, target)
            return Outcome("ok", {"merge_commit": sha, "rebased": False, "cleanup_warnings": warnings},
                           f"{feature} 已在 {target} 中，只做清理")

        rb = gitops.rebase(wt, target)
        if not rb.ok:
            if rb.conflicts:
                return Outcome("conflict", {"conflict_files": rb.conflicts, "git_output": rb.message},
                               f"rebase 到 {target} 冲突，已中止。冲突文件：{', '.join(rb.conflicts)}")
            return Outcome("agent_error", {"git_output": rb.message}, f"rebase 失败：{rb.message}")

        logs = []
        r = None
        if rb.moved:                     # target got new commits: the rebased code must still build
            r = self._build(req, f"merging.rebuild.{self._nth(req, 'merging')}.log")
        if r is not None:
            logs.append(str(r.log))
            if r.exit_code is None:
                return Outcome("timeout", {"log": str(r.log)}, f"rebase 后重新编译超时，日志 {r.log}",
                               {"logs": logs})
            if r.exit_code != 0:
                return Outcome("conflict", {"rebuild_failed": True, "log": str(r.log), "tail": r.tail},
                               f"rebase 到 {target} 后编译失败（退出码 {r.exit_code}），日志 {r.log}，末尾：\n{r.tail}",
                               {"logs": logs})

        tag = f"[{req['id']}]" + (f"[{req['source_req_id']}]" if req.get("source_req_id") else "")
        sha = gitops.merge_no_ff(repo, target, feature, f"{tag} {req['title']}\n\nMerge {feature} into {target}")
        req["artifacts"]["merge_commit"] = sha
        warnings = gitops.remove_worktree(repo, wt, feature, delete_branch=True)
        msg = f"已合并到 {target}（{sha[:8]}）" + ("；" + "；".join(warnings) if warnings else "")
        return Outcome("ok", {"merge_commit": sha, "rebased": rb.moved, "cleanup_warnings": warnings},
                       msg, {"logs": logs})
