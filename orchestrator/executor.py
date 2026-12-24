"""Real executor: git, build gate and merge (step 3). Agent steps are plugged in through `agent_steps`
(step 4); until then they can be faked with `--fake-agents` while git and the build run for real.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from orchestrator import gitops, projects
from orchestrator.machine import AGENT_STEPS, Outcome
from orchestrator.modules import changed_modules
from orchestrator.store import kind_of, merges, now_iso


def slug(text: str, limit: int = 40) -> str:
    """Lower-case ASCII words joined by '-', cut at a word boundary."""
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    if len(s) > limit:
        s = s[:limit].rsplit("-", 1)[0] if "-" in s[:limit] else s[:limit]
    return s


def branch_name(req: dict[str, Any], day: str | None = None, target: str = "") -> str:
    """bugfix-YYYYMMDD-<slug> for a bug fix, req-YYYYMMDD-<slug> for a requirement (lesson 38). The slug is the
    short English phrase the chosen design gave (`branch_slug`), else the item's ID; the date is the approval day.
    It goes next to the development branch `target`: p100/main -> p100/bugfix-…, main -> bugfix-… (lesson 59)."""
    chosen = (req.get("design") or {}).get(req.get("selected_proposal") or "") or {}
    words = slug(chosen.get("branch_slug") or "") or slug(req["id"])
    folder = target.rpartition("/")[0]
    return (f"{folder}/" if folder else "") + f"{'bugfix' if kind_of(req) == 'bug' else 'req'}-{day or datetime.now().strftime('%Y%m%d')}-{words}"


def removable_branches(req: dict[str, Any]) -> list[str]:
    """Temporary branches whose work is on the development branch: this round's and the earlier rounds' of a merged
    item. Of an item that is not merged, only those of rounds that were merged before the choice was changed."""
    old = [d for d in req.get("deliveries") or [] if merges(req) or d.get("merged") is not False]
    names = ([req.get("feature_branch")] if merges(req) else []) + [d.get("feature_branch") for d in old]
    return [b for b in dict.fromkeys(names) if b]


COMMAND_NOT_FOUND = {9009, 127}          # cmd.exe in a batch / POSIX shells
# cmd.exe /c returns 1 for an unknown command, so the message is checked too (English and Chinese Windows)
# "The system cannot find the path specified": cmd.exe for a quoted tool path that does not exist (exit code 1).
# Lesson 35: it was taken for a code failure and sent back to develop four times, which "fixed" the build by
# rewriting the IAR project and adding scripts, while the IarBuild path itself was wrong.
NOT_FOUND_MARKERS = ("is not recognized as an internal or external command", "不是内部或外部命令",
                     ": command not found", "The system cannot find the path specified", "系统找不到指定的路径",
                     "The filename, directory name, or volume label syntax is incorrect", "文件名、目录名或卷标语法不正确")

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
        target = projects.item_branch(req, p)          # the item's own branch, else the project's
        feature = req.get("feature_branch") or branch_name(req, target=target)
        wt = Path(req["worktree"]) if req.get("worktree") else Path(p["worktree_root"]) / req["id"]
        return repo, target, feature, wt

    def _log(self, req: dict[str, Any], name: str) -> Path:
        return (self.runs_dir / req["id"] / name).resolve()

    def _nth(self, req: dict[str, Any], step: str) -> int:
        return sum(1 for r in req["runs"] if r["step"] == step) + 1

    # ---------------------------------------------------------- Executor interface
    def _remote(self, req: dict[str, Any]) -> str | None:
        """Where the branches are pushed: the project's `remote` (default origin); None when pushing is switched
        off (`push: false`) or the repository has no such remote."""
        p = self._project(req)
        remote = p.get("remote") or "origin"
        return remote if p.get("push", True) and gitops.has_remote(p["repo"], remote) else None

    def _new_branch(self, repo: Path, req: dict[str, Any], wt: Path, target: str) -> str:
        base = branch_name(req, target=target)
        name, n = base, 1
        while gitops.branch_exists(repo, name):
            at = gitops.checked_out_at(repo, name)
            if at is not None and gitops._same(at, wt):
                break                                       # ours: approval retried after a crash
            n += 1
            name = f"{base}-{n}"
        return name

    def on_approved(self, req: dict[str, Any]) -> None:
        repo, target, feature, wt = self._paths(req)
        feature = req.get("feature_branch") or self._new_branch(repo, req, wt, target)
        # what is under worktree_root before this task works there (prune_root removes only what was added)
        req["root_before"] = gitops.root_entries(Path(self._project(req)["worktree_root"]))
        start, req["start_branch"] = projects.start_point(req, self._project(req))
        gitops.create_worktree(repo, target, feature, wt, start)
        req["target_branch"], req["feature_branch"], req["worktree"] = target, feature, wt.as_posix()
        req["artifacts"]["base_commit"] = gitops.rev(repo, start)
        # Design snapshots are removed by the Workflow (_drop_snapshots): only when no other item of the project is
        # designing at the moment (an approval while another item designs removed the snapshot it was reading).

    def discard_uncommitted(self, req: dict[str, Any]) -> None:
        """Pause: throw away what the stopped step left uncommitted in the worktree (an unfinished merge too),
        so the step can be redone from a clean state. Files excluded from git (attachments, tool output) stay."""
        if not req.get("worktree"):
            return
        _, _, _, wt = self._paths(req)
        if wt.exists():
            gitops.git(wt, "reset", "--hard", "-q", "HEAD", check=False)
            gitops.git(wt, "clean", "-fdq", check=False)

    def cleanup_snapshots(self, req: dict[str, Any]) -> None:
        p = self._project(req)
        repo = Path(p.get("repo") or "")
        if p.get("repo") and (repo / ".git").exists():
            # not the snapshots of the repository's other projects (other branches, 2026-12-24)
            others = [Path(e["worktree_root"]) for n, e in self.cfg["projects"].items()
                      if n != req["project"] and e.get("worktree_root") and e.get("repo")
                      and projects.same_path(e["repo"], repo)]
            gitops.remove_snapshots(repo, Path(p.get("worktree_root") or repo), others)

    def on_abandoned(self, req: dict[str, Any]) -> list[str]:
        if not req.get("worktree"):
            return []
        repo, _, feature, wt = self._paths(req)
        # a merge requested at acceptance that could not be finished: the accepted work is still only on its branch
        warnings = gitops.remove_worktree(repo, wt, feature, delete_branch=not req.get("merge_at_accept"))
        self._prune_root(req)
        return warnings

    def _prune_root(self, req: dict[str, Any]) -> list[str]:
        """Build output a task left next to its worktree (outside it), e.g. 03_VRM_Output from a postbuild script."""
        p = self._project(req)
        if not p.get("repo") or not p.get("worktree_root"):
            return []
        return gitops.prune_root(Path(p["repo"]), Path(p["worktree_root"]), req.get("root_before"))

    def prepare_merge(self, req: dict[str, Any]) -> None:
        """验收通过并合并 (lesson 62): check the kept temporary branch out again, so that the merging step can rebase
        it (and develop can resolve a conflict there). The branch is taken from the remote when only that has it.
        The record of how it was kept moves aside: the rebased branch is pushed again."""
        repo, target, feature, wt = self._paths(req)
        if not gitops.branch_exists(repo, feature):
            remote = self._remote(req)
            if remote and gitops.remote_branch(repo, remote, feature):
                gitops.git(repo, "branch", feature, f"refs/remotes/{remote}/{feature}")
            else:
                raise gitops.GitError(f"本地和远程都找不到临时分支 {feature}")
        gitops.create_worktree(repo, target, feature, wt)
        art = req["artifacts"]
        art["kept"] = {"commit": art.get("delivered_commit", ""), "publish": art.pop("publish", {})}

    def after_accept(self, req: dict[str, Any]) -> list[str]:
        """验收通过: the change is on the development branch, so the temporary branches have served their purpose.
        Delete them locally and on the remote, for this delivery and for earlier rounds of a reopened item
        (user request 2026-12-14). Not while the push is pending: 重新推送 still needs the local branch; it cleans
        up once it succeeds. An item that is not merged keeps its branch: the work is nowhere else.
        Returns notes for the timeline (failures included, never raises)."""
        kept = [] if merges(req) else [f"没有合并，临时分支 {req.get('feature_branch')} 保留"]
        if kept and req.get("push_pending"):
            return [kept[0] + "（还没有推送）"]
        if req.get("push_pending"):
            return ["未推送：临时分支保留，重新推送成功后删除"]
        p = self._project(req)
        repo = Path(p.get("repo") or "")
        if not (repo / ".git").exists():
            return []
        remote = self._remote(req)
        notes, done = [], []
        for b in removable_branches(req):
            if gitops.checked_out_at(repo, b) is None and gitops.branch_exists(repo, b):
                gitops.git(repo, "branch", "-D", b, check=False)
            if remote:
                try:
                    gitops.delete_remote_branch(repo, remote, b)
                except gitops.GitError as e:
                    notes.append(f"远程临时分支 {b} 没有删除：{e}")
                    continue
            done.append(b)
        if done:
            notes.insert(0, f"已删除临时分支 {'、'.join(done)}" + (f"（含 {remote} 上的）" if remote else ""))
        removed = self._prune_root(req)
        if removed:
            notes.append(f"已清理工作目录外的编译输出：{'、'.join(removed)}")
        return kept + notes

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
        return changed_modules(files, projects.module_roots(self._project(req), wt, "HEAD"))

    def needs_build_setup(self, req: dict[str, Any]) -> bool:
        """No build command yet (none configured, none adapted): 编译适配 works one out before the build gate."""
        return not projects.effective_build(self._project(req), req)[0]

    def run_step(self, step: str, req: dict[str, Any]) -> Outcome:
        if step == "build_check":
            return self._build_check(req)
        if step == "merging":
            return self._merging(req) if merges(req) else self._keep_branch(req)
        if step not in AGENT_STEPS:
            raise ValueError(f"未知步骤 {step}")
        if self.agent_steps is None:
            return Outcome("agent_error", message=f"{step} 需要真实 agent，步骤 4 才接入（调试 git/编译可加 --fake-agents）")
        return self.agent_steps(step, req)

    # ---------------------------------------------------------- script steps
    def _build(self, req: dict[str, Any], log_name: str) -> gitops.BuildResult | None:
        """Run the project's build command in the worktree; None when there is none yet (编译适配 makes one)."""
        p = self._project(req)
        command, clean, _ = projects.effective_build(p, req)
        if not command:
            return None
        _, _, _, wt = self._paths(req)
        try:
            return gitops.run_build(wt, command, (p.get("build") or {}).get("timeout_s", 300),
                                    self._log(req, log_name), clean_command=clean or None)
        finally:
            gitops.restore_ignored_tracked(wt)          # tracked build products: back to their committed state

    def _build_check(self, req: dict[str, Any]) -> Outcome:
        r = self._build(req, f"build_check.{self._nth(req, 'build_check')}.log")
        if r is None:
            return Outcome("env", {"exit_code": None}, "工程还没有编译命令")
        command, _, source = projects.effective_build(self._project(req), req)
        run = {"attempts": 1, "duration_s": r.duration_s, "logs": [str(r.log)]}
        data = {"exit_code": r.exit_code, "log": str(r.log)}
        if r.exit_code is None:
            return Outcome("timeout", data, f"编译超时，日志 {r.log}", run)
        if r.exit_code == 0:
            return Outcome("ok", data, "编译通过" + ("（编译命令由编译适配生成）" if source == "build_setup" else ""), run)
        if r.exit_code in COMMAND_NOT_FOUND or any(m in r.tail for m in NOT_FOUND_MARKERS):
            # A tool or path is missing: not a code problem, reworking the code cannot fix it (编译适配 / a person).
            return Outcome("env", {**data, "tail": r.tail},
                           f"编译工具或路径不存在（退出码 {r.exit_code}，编译命令 `{command}`），日志 {r.log}，末尾：\n{r.tail}", run)
        return Outcome("fail", {**data, "tail": r.tail},
                       f"编译失败（退出码 {r.exit_code}），完整日志 {r.log}，末尾：\n{r.tail}", run)

    def _tag(self, req: dict[str, Any]) -> str:
        return f"[{req['id']}]" + (f"[{req['source_req_id']}]" if req.get("source_req_id") else "")

    def _commit_message(self, req: dict[str, Any]) -> str:
        """The one commit the temporary branch is squashed into: ID and title, then design, change and verification."""
        chosen = (req.get("design") or {}).get(req.get("selected_proposal") or "") or {}
        first = lambda step: (str(req["outputs"].get(step, {}).get("summary", "")).strip().splitlines() or [""])[0]
        body = [("根因与修复：" if kind_of(req) == "bug" else "方案：") + chosen["summary"] if chosen.get("summary") else "",
                "改动：" + first("develop") if first("develop") else "",
                "单元验证：" + first("unit_verify") if first("unit_verify") else ""]
        return "\n\n".join([f"{self._tag(req)} {req['title']}", *[b for b in body if b]])

    def _merging(self, req: dict[str, Any]) -> Outcome:
        """Lesson 38: sync the development branch with the remote, rebase, squash the temporary branch into one
        commit, merge it into the development branch (--no-ff), then push both branches. Commits already on the
        local development branch but not pushed go up with them. When the remote cannot be reached or refuses a
        push, the work is still finished locally: the item ends done, marked 未推送, and keeps its local temporary
        branch until 重新推送 (repush) succeeds. Local git problems block; resuming skips the parts already done."""
        repo, target, feature, wt = self._paths(req)
        remote = self._remote(req)
        pub = req["artifacts"].setdefault("publish", {})
        notes: list[str] = []
        try:
            merged = bool(pub.get("merge_commit")) and gitops.is_ancestor(repo, pub["merge_commit"], target)
            if not merged and gitops.branch_exists(repo, feature) and gitops.is_ancestor(repo, feature, target) \
                    and gitops.rev(repo, feature) != req["artifacts"].get("base_commit"):
                merged = True                    # merged before a crash, state not saved
                pub["merge_commit"] = gitops.rev(repo, target)
            if not merged:
                if remote:
                    self._sync_target(repo, remote, target, notes, pub)
                out = self._rebase_and_squash(req, repo, target, feature, wt, pub)
                if out is not None:
                    return out
                pub["merge_commit"] = gitops.merge_no_ff(repo, target, feature,
                                                         f"{self._tag(req)} {req['title']}\n\nMerge {feature} into {target}")
        except gitops.GitError as e:
            return Outcome("blocked", {"git_error": str(e), **pub},
                           f"合并没有完成：{e}。处理后点恢复，会从没完成的地方接着做")

        sha = pub["merge_commit"]
        req["artifacts"]["merge_commit"] = sha
        problems = self._push_both(repo, remote, target, feature, pub) if remote else []
        warnings = gitops.remove_worktree(repo, wt, feature, delete_branch=not problems)
        removed = self._prune_root(req)
        if removed:
            warnings.append(f"已清理工作目录外的编译输出：{'、'.join(removed)}")
        self._mark_pending(req, problems)
        if not remote:
            msg = (f"已合并到 {target}（{sha[:8]}）；没有推送（工程设置了不推送，或仓库没有远程 "
                   f"{self._project(req).get('remote') or 'origin'}）")
        elif problems:
            msg = (f"已在本地合并到 {target}（{sha[:8]}），{self._pushed_text(pub)}未推送到远程：{'；'.join(problems)}。"
                   f"本地临时分支 {feature} 保留；能连上远程后在详情页点「重新推送」")
        else:
            msg = f"临时分支 {feature} 已整理成一个提交，已合并到 {target}（{sha[:8]}），两个分支都已推送到 {remote}"
        msg += "".join("；" + x for x in notes + self._carried(pub, target) + warnings)
        return Outcome("ok", {"merge_commit": sha, "feature_branch": feature, "rebased": bool(pub.get("rebased")),
                              "pushed": bool(remote) and not problems, "push_problems": problems,
                              "cleanup_warnings": warnings}, msg, {"logs": pub.get("logs", [])})

    def _keep_branch(self, req: dict[str, Any]) -> Outcome:
        """Before acceptance (user rules 2026-12-16 / 2026-12-17; whether to merge is decided at acceptance): squash its commits into one, remove the worktree (so
        that the branch can be checked out elsewhere) and keep the temporary branch, pushed like any temporary branch
        when the project pushes. The development branch is neither read from the remote nor changed, and there is no
        rebase: a person decides when and how to merge."""
        repo, target, feature, wt = self._paths(req)
        remote = self._remote(req)
        pub = req["artifacts"].setdefault("publish", {})
        base = req["artifacts"].get("base_commit")
        try:
            if not pub.get("delivered"):
                if wt.exists():
                    head = gitops.rev(wt, "HEAD")
                    if pub.get("squashed") != head:
                        pub["pre_squash"] = head
                        pub["squashed"] = gitops.squash(wt, gitops.own_base(wt, target, base)[:12],
                                                        self._commit_message(req))
                    pub["delivered"] = pub["squashed"]
                else:                                        # finished before a crash, state not saved
                    pub["delivered"] = gitops.rev(repo, feature)
        except gitops.GitError as e:
            return Outcome("blocked", {"git_error": str(e), **pub}, f"整理临时分支没有完成：{e}。处理后点恢复，会接着做")
        sha = req["artifacts"]["delivered_commit"] = pub["delivered"]
        problems = self._push_both(repo, remote, target, feature, pub, merged=False) if remote else []
        warnings = gitops.remove_worktree(repo, wt, feature, delete_branch=False)
        removed = self._prune_root(req)
        if removed:
            warnings.append(f"已清理工作目录外的编译输出：{'、'.join(removed)}")
        self._mark_pending(req, problems)
        msg = f"改动已整理成一个提交（{sha[:8]}），在临时分支 {feature}，开发分支没有改动；验收时决定是否合并"
        if not remote:
            msg += "（只在本地：工程设置了不推送，或仓库没有远程）"
        elif problems:
            msg += f"；未推送到远程：{'；'.join(problems)}。能连上远程后在详情页点「重新推送」"
        else:
            msg += f"，已推送到 {remote}"
        msg += "".join("；" + x for x in warnings)
        return Outcome("ok", {"merged": False, "commit": sha, "feature_branch": feature,
                              "pushed": bool(remote) and not problems, "push_problems": problems,
                              "cleanup_warnings": warnings}, msg)

    def repush(self, req: dict[str, Any]) -> tuple[bool, str]:
        """重新推送 an item that finished with 未推送: sync with the remote again (it may have moved meanwhile), then
        push what is still missing. The local temporary branch is deleted once both branches are pushed."""
        repo, target, feature, _ = self._paths(req)
        remote = self._remote(req)
        if not remote:
            return False, "工程设置了不推送，或仓库没有远程，无法推送"
        pub = req["artifacts"].setdefault("publish", {})
        if not merges(req):
            problems = self._push_both(repo, remote, target, feature, pub, merged=False)
            self._mark_pending(req, problems)
            return ((False, f"仍未推送：{'；'.join(problems)}") if problems
                    else (True, f"已推送 {feature} 到 {remote}，临时分支保留"))
        if req.get("status") == "done":           # accepted: the temporary branch is deleted next, do not push it
            pub.setdefault("feature_pushed", "（验收已通过，不再推送）")
        notes: list[str] = []
        if not pub.get("target_pushed"):
            self._sync_target(repo, remote, target, notes, pub)
            if any("合并进本地" in n for n in notes):
                notes.append("合并远程的新提交之后没有重新编译，请留意")
        problems = self._push_both(repo, remote, target, feature, pub)
        self._mark_pending(req, problems)
        if problems:
            return False, f"{self._pushed_text(pub)}仍未推送：{'；'.join(problems)}" + "".join("；" + x for x in notes)
        gitops.git(repo, "branch", "-D", feature, check=False)
        return True, (f"已推送 {feature} 和 {target} 到 {remote}，本地临时分支已删除"
                      + "".join("；" + x for x in notes + self._carried(pub, target)))

    def _push_both(self, repo: Path, remote: str, target: str, feature: str, pub: dict[str, Any],
                   merged: bool = True) -> list[str]:
        """Push the temporary branch, then (when the work was merged) the development branch; what fails is returned,
        not raised."""
        problems = []
        for branch, key, force in ((feature, "feature_pushed", True), (target, "target_pushed", False))[:2 if merged else 1]:
            if pub.get(key):
                continue
            try:
                gitops.push(repo, remote, branch, force=force)
                pub[key] = f"{remote}/{branch}"
            except gitops.GitError as e:
                problems.append(f"{branch}：{e}")
        return problems

    @staticmethod
    def _mark_pending(req: dict[str, Any], problems: list[str]) -> None:
        req["push_pending"] = bool(problems)
        if problems:
            req["push_problem"] = "；".join(problems)
        else:
            req.pop("push_problem", None)

    @staticmethod
    def _pushed_text(pub: dict[str, Any]) -> str:
        done = [pub[k] for k in ("feature_pushed", "target_pushed") if pub.get(k)]
        return f"已推送 {'、'.join(done)}，" if done else ""

    @staticmethod
    def _carried(pub: dict[str, Any], target: str) -> list[str]:
        """Which unpushed commits of the development branch went up with this item (listed in the timeline)."""
        own = pub.get("local_commits") or []
        if not own or not pub.get("target_pushed"):
            return []
        return [f"本地 {target} 上原有的 {len(own)} 个未推送提交一起推送了：" + "，".join(own)]

    def _sync_target(self, repo: Path, remote: str, target: str, notes: list[str], pub: dict[str, Any]) -> None:
        """Bring the local development branch up to the remote one before the merge: fast-forward when only the
        remote moved; merge the remote in when both moved (git decides, a conflict changes nothing). Records the
        local commits the remote does not have, which are pushed along. Problems (no connection, conflicts) only go
        into `notes`: the work then goes on with the local branch, and pushing it later shows what is missing."""
        try:
            tip = gitops.remote_branch(repo, remote, target)
            local = gitops.rev(repo, target)
            if tip is None:
                gitops.fetch(repo, remote)                 # to tell which local commits the remote has on no branch
                span = [local, "--not", f"--remotes={remote}"]
                notes.append(f"远程还没有 {target}，推送时新建")
            elif local == tip or gitops.is_ancestor(repo, local, tip):
                if local != tip:
                    gitops.fast_forward(repo, target, tip)
                    notes.append(f"合并前已把本地 {target} 快进到 {remote}/{target}")
                return
            else:
                span = [f"{tip}..{local}"]
            pub["local_commits"] = gitops.out(repo, "-c", "core.quotepath=false", "log", "--oneline", "-20",
                                              *span).splitlines()
            if tip is not None and not gitops.is_ancestor(repo, tip, local):
                gitops.merge_into(repo, target, f"refs/remotes/{remote}/{target}", f"Merge {remote}/{target} into {target}")
                notes.append(f"本地 {target} 和 {remote}/{target} 分叉，已先把远程的新提交合并进本地 {target}")
        except gitops.GitError as e:
            notes.append(f"没能和远程 {target} 同步，这次用本地的 {target}：{e}")

    def _rebase_and_squash(self, req: dict[str, Any], repo: Path, target: str, feature: str, wt: Path,
                           pub: dict[str, Any]) -> Outcome | None:
        rb = gitops.rebase(wt, target)
        if not rb.ok:
            if rb.conflicts:
                return Outcome("conflict", {"conflict_files": rb.conflicts, "git_output": rb.message},
                               f"rebase 到 {target} 冲突，已中止。冲突文件：{', '.join(rb.conflicts)}")
            return Outcome("agent_error", {"git_output": rb.message}, f"rebase 失败：{rb.message}")

        r = None
        if rb.moved:                     # target got new commits: the rebased code must still build
            pub["rebased"] = True
            r = self._build(req, f"merging.rebuild.{self._nth(req, 'merging')}.log")
        if r is not None:
            logs = [str(r.log)]
            pub["logs"] = logs
            if r.exit_code is None:
                return Outcome("timeout", {"log": str(r.log)}, f"rebase 后重新编译超时，日志 {r.log}",
                               {"logs": logs})
            if r.exit_code != 0:
                return Outcome("conflict", {"rebuild_failed": True, "log": str(r.log), "tail": r.tail},
                               f"rebase 到 {target} 后编译失败（退出码 {r.exit_code}），日志 {r.log}，末尾：\n{r.tail}",
                               {"logs": logs})

        head = gitops.rev(wt, "HEAD")
        if pub.get("squashed") != head:                   # a retry finds it already squashed (and maybe pushed)
            pub["pre_squash"] = head                      # for the record; each step's run stays in the timeline
            pub["squashed"] = gitops.squash(wt, target, self._commit_message(req))
        return None
