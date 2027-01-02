"""软件研发工作台: web pages for entering requirements and bugs, uploading requirement sheets, project settings,
and following progress.

`Backend` holds all logic (testable without a browser); the pages (web_pages.py, UI v4) only build widgets.
Pages: /  任务列表 · /new 新建任务 · /new?tab=batch 批量导入 · /req/<id> 任务详情 · /project 项目信息 · /stats 数据统计
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import time
import json
import re
from functools import partial

import yaml

from orchestrator import control, docconv, gitops, launcher, projects, reqsheet, version
from orchestrator.config import Home, load_config
from orchestrator.report import STATUS_TEXT
from orchestrator.store import KIND_LABEL, Store, _atomic_write, kind_of, merges, normalize_skip


KICK_GRACE_S = 30                    # after a kick, the loop gets this long to take the lock


class Backend:
    def __init__(self, home: Home, kick=launcher.kick, port: int = launcher.DEFAULT_PORT, code_version: str = ""):
        self.home = home
        self._kick = kick                       # tests pass a stub
        self.port = port
        self.code_version = code_version        # the code this server runs (version.py); "" outside a server
        self.token = ""                         # accepted by /api/shutdown (launcher.new_token)
        from orchestrator.web_keep import Keeper
        self.keeper = Keeper()                  # what is filled in on the 新建 pages, for 返回
        self.shutdown_soon = lambda: None       # set by serve(): stop this server a moment later
        self.upgrades: dict[str, Any] = {}      # cli -> the latest cli_update.Upgrade of this server
        self.cli_status: dict[str, Any] = {}    # cli -> cli_update.Status of the last 检测新版本

    # ---------------------------------------------------------- 模型设置: the agents' programs
    def check_clis(self) -> None:
        """检测新版本: only when asked for (user decision 2026-12-27), and only this machine is looked at."""
        from orchestrator import cli_update
        cfg = self.cfg()
        for cli in dict.fromkeys(a.get("cli", "claude") for a in (cfg.get("agents") or {}).values() if isinstance(a, dict)):
            self.cli_status[cli] = cli_update.check(cli, cfg)

    def upgrade_running(self) -> bool:
        return any(u.running for u in self.upgrades.values())

    def start_upgrade(self, cli: str, back: bool = False) -> str:
        """Start an upgrade from the VS Code extension (back: 退回上一版) in the background; "" or why not."""
        from orchestrator import cli_update
        if self.upgrade_running():
            return "另一个升级还没有结束"
        try:
            inst = cli_update.installed_program(cli, self.cfg())
        except cli_update.UpdateError as e:
            return str(e)
        source = cli_update.extension_program(cli)
        if inst is None or not (back or source):
            return f"没有找到本机的 {cli}" if inst is None else f"没有找到 VS Code 扩展里的 {cli}"

        def after() -> None:                    # a kick during the swap found the lock taken and started nothing
            if (self.home.runs / "kick.flag").exists():
                self._kick(self.home)
        self.upgrades[cli] = cli_update.Upgrade(self.home, cli, inst, source, back=back, after=after).start()
        return ""

    # ---------------------------------------------------------- program updates (程序已更新 · 重启服务)
    def code_changed(self) -> bool:
        """The Python code on disk differs from the code this server runs."""
        return bool(self.code_version) and version.fingerprint() != self.code_version

    def restart_server(self) -> str:
        """Hand over to a server running the code on disk: '' when the new one is on its way and this one stops in
        a moment, else why not (the new code does not load; this server keeps running)."""
        problem = launcher.restart_in_background(self.home, self.port)
        if not problem:
            self.shutdown_soon()
        return problem

    # ---------------------------------------------------------- data
    def cfg(self) -> dict[str, Any]:
        return load_config(self.home.config)

    def store(self) -> Store:
        from orchestrator.notify import Notifier
        from orchestrator.machine import auto_approve_minutes
        cfg = self.cfg()
        n = Notifier(cfg.get("notify"), self.home.runs / "notify.log", auto_minutes=auto_approve_minutes(cfg))
        return Store(self.home.requirements, self.home.events, listeners=[n] if n.enabled else [],
                     attach_dir=self.home.attachments)

    def fields(self, kind: str = "requirement") -> list[dict[str, Any]]:
        return reqsheet.load_fields(self.home, kind)

    # ---------------------------------------------------------- page conveniences (last folder, ...)
    def ui_state(self) -> dict[str, Any]:
        try:
            return json.loads(self.home.ui_state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def set_ui_state(self, **values: Any) -> None:
        state = {**self.ui_state(), **values}
        try:
            self.home.ui_state.parent.mkdir(parents=True, exist_ok=True)
            self.home.ui_state.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass                                   # a convenience only

    def project_choices(self) -> dict[str, str]:
        """name -> label shown in the select; broken projects are marked."""
        out = {}
        for name, entry in self.cfg()["projects"].items():
            problems = projects.validate_project(entry)
            out[name] = f"{name}  （{entry.get('repo', '')}）" + ("  ⚠ " + problems[0] if problems else "")
        return out

    # ---------------------------------------------------------- is the background loop doing its job?
    def pipeline_stall(self) -> str:
        """Why items wait although nothing processes them ("" when all is fine). Items in the queue or in an
        automatic step need a running loop; when none holds the lock, it has ended or crashed (lesson 29: it
        crashed silently and BUG-001 sat in 排队中 with no hint)."""
        from orchestrator.lock import InstanceLock
        from orchestrator.machine import AUTO_STEPS, QUEUED
        from orchestrator.design import AUTO as DESIGN_AUTO
        waiting = [r["id"] for r in self.store().all() if r["status"] == QUEUED or r["status"] in AUTO_STEPS]
        waiting += [t["id"] for t in self.design_store().all() if t["status"] == "queued" or t["status"] in DESIGN_AUTO]
        from orchestrator.verify import AUTO as VERIFY_AUTO
        waiting += [t["id"] for t in self.verify_store().all() if t["status"] == "queued" or t["status"] in VERIFY_AUTO]
        from orchestrator.integrate import AUTO as INTEGRATE_AUTO
        waiting += [t["id"] for t in self.integrate_store().all() if t["status"] == "queued" or t["status"] in INTEGRATE_AUTO]
        if not waiting or InstanceLock.holder(self.home.lock):
            return ""
        flag = self.home.runs / "kick.flag"           # just kicked: the loop is starting up
        if flag.exists() and time.time() - flag.stat().st_mtime < KICK_GRACE_S:
            return ""
        last = ""
        logs = sorted(self.home.runs.glob("loop-*.log"))
        if logs:
            lines = logs[-1].read_text(encoding="utf-8", errors="replace").strip().splitlines()
            errs = [x.strip() for x in lines if "Error" in x or "出错" in x]
            last = errs[-1][:200] if errs else ""
        return (f"{'、'.join(waiting[:5])} 在等待处理，但后台编排程序没有在运行"
                + (f"（它上次退出时的错误：{last}）" if last else "") + "。")

    def live_activity(self, rid: str, lines: int = 4) -> list[str]:
        """The agent's latest actions while `rid` is in an agent step (from the running loop's log), so a long
        design step does not look stuck."""
        from orchestrator.lock import InstanceLock
        from orchestrator.machine import AGENT_STEPS
        try:
            status = self.store().load(rid)["status"]
        except KeyError:
            return []
        logs = sorted(self.home.runs.glob("loop-*.log"))
        if status not in AGENT_STEPS or not logs or not InstanceLock.holder(self.home.lock):
            return []
        recent = [x.strip() for x in logs[-1].read_text(encoding="utf-8", errors="replace").splitlines()
                  if re.match(r"\s+\d\d:\d\d:\d\d agent\d ", x)]
        return [re.sub(r"[A-Za-z]:\\\S*?(_snapshot-\w+|BUG-\d+|REQ-\d+)\\", "", x) for x in recent[-lines:]]

    # ---------------------------------------------------------- pause / continue / cancel / edit
    def workflow(self):
        from orchestrator.executor import RealExecutor
        from orchestrator.machine import Workflow, auto_approve_minutes
        cfg = self.cfg()
        wf = Workflow(self.store(), RealExecutor(cfg, self.home.runs), cfg.get("max_failures", 3),
                      runs_dir=self.home.runs, project_fp=projects.project_fp_reader(self.home.config),
                      auto_approve_minutes=auto_approve_minutes(cfg))
        from orchestrator.scheduler import link
        link(wf, self.design_flow(), self.verify_flow(), self.integrate_flow())   # the boards share the processing slot
        return wf

    def design_store(self):
        from orchestrator.design import DesignStore
        return DesignStore(self.home)

    def design_flow(self):
        from orchestrator.design import DesignFlow
        flow = DesignFlow(self.design_store(), self.cfg())
        return flow

    def verify_store(self):
        from orchestrator.verify import VerifyStore
        return VerifyStore(self.home)

    def verify_flow(self):
        from orchestrator.verify import VerifyFlow
        return VerifyFlow(self.verify_store(), self.cfg())

    def integrate_store(self):
        from orchestrator.integrate import IntegrateStore
        return IntegrateStore(self.home)

    def integrate_flow(self):
        from orchestrator.integrate import IntegrateFlow
        return IntegrateFlow(self.integrate_store(), self.cfg(), reqs=lambda: self.store().all())

    def loop_running(self) -> bool:
        from orchestrator.lock import InstanceLock
        return InstanceLock.holder(self.home.lock) is not None

    def pending_control(self, rid: str) -> dict[str, Any] | None:
        """A pause / cancel of `rid` that is still being carried out (the page locks its buttons meanwhile).
        When no loop runs, nobody else will finish it: it is carried out here, so the buttons never stay locked."""
        ctl = control.pending(self.home.runs, rid)
        if ctl and not self.loop_running():
            wf = self.workflow()
            wf.apply_control(wf.store.load(rid), ctl)
            return None
        return ctl

    def control(self, rid: str, action: str, note: str = "") -> str:
        """pause / continue / cancel. A step the loop is running is stopped by request (control.py); anything
        else is changed directly. Raises ActionError when not allowed (also while a request is pending)."""
        from orchestrator.machine import AGENT_STEPS, AUTO_STEPS, ActionError
        ctl = self.pending_control(rid)
        if ctl:
            raise ActionError(f"{rid} 正在{control.LABEL[ctl['action']]}，请等处理完成后再操作")
        wf = self.workflow()
        req = wf.store.load(rid)
        if action in control.ACTIONS and self.loop_running() and req["status"] in AUTO_STEPS:
            control.request(self.home.runs, rid, action, note)
            kill = (req["status"] in AGENT_STEPS if action == "pause"
                    else req["status"] not in control.NEVER_KILLED)
            if kill:
                control.kill_running(self.home.runs, rid)
            label = control.LABEL[action]
            return (f"正在{label}：已结束正在运行的 agent，几秒后完成" if kill
                    else f"正在{label}：等当前步骤（{req['status']}）结束后完成")
        if action == "pause":
            wf.pause(rid, note)
            return "已暂停"
        if action == "cancel":
            wf.cancel(rid, note)
            return "已取消"
        if action == "continue":
            restart = wf.continue_(rid, note)
            self.set_ui_state(last_project=req["project"])
            kicked = self._kick(self.home)
            return ("信息已修改，从头开始：" if restart else "从中断处继续：") + kicked
        raise ActionError(f"未知操作 {action}")

    def edit_values(self, rid: str) -> tuple[str, dict[str, str]]:
        """(title, form values) to pre-fill the 修改信息 dialog (project / development branch: see the item itself)."""
        r = self.store().load(rid)
        values = {"description": r["description"], "verification_criteria": "\n".join(r["acceptance_criteria"]),
                  "source_req_id": r.get("source_req_id", ""), **(r.get("attributes") or {})}
        return r["title"], values

    def update_item(self, rid: str, values: dict[str, str], title: str = "",
                    attachments: list[tuple[str, bytes]] | None = None, project: str | None = None,
                    skip: list[str] | None = None) -> tuple[bool, list[str]]:
        """Change a paused / queued item's information, incl. its project and the processes it skips. Returns (done,
        errors or warnings). The development branch is the project's (a project is one branch of a repository, user
        decision 2026-12-24); an item that chose its own branch (dev_branch) before keeps it."""
        from orchestrator.machine import ActionError
        ctl = self.pending_control(rid)
        if ctl:
            return False, [f"{rid} 正在{control.LABEL[ctl['action']]}，请等处理完成后再修改"]
        req = self.store().load(rid)
        kind = kind_of(req)
        fields = self.fields(kind)
        existing = self.existing_ids(kind) - {req.get("source_req_id")}
        check = reqsheet.validate(values, fields, existing, kind)
        errors = check.errors + Store.check_attachments(
            [(a["name"], b"") for a in req.get("attachments") or []] + list(attachments or []))
        if errors:
            return False, errors
        kw = reqsheet.to_requirement(values, fields, title, kind)
        kw.pop("kind", None)
        if project is not None and project != req["project"]:
            problems = self.project_problems(project)
            if problems:
                return False, [f"工程 {project}：" + "；".join(problems)]
            kw["project"] = project
        if skip is not None and normalize_skip(skip) != normalize_skip(req.get("skip")):
            kw["skip"] = skip
        try:
            self.workflow().edit(rid, kw, attachments or [])
        except ActionError as e:
            return False, [str(e)]
        return True, check.warnings

    def resume_pipeline(self) -> str:
        return self._kick(self.home)

    # ---------------------------------------------------------- human decisions (审核 / blocked 处理)
    def review_data(self, rid: str) -> dict[str, Any]:
        """What the 审核 panel shows for a pending_approval item: both proposals, both reviews, earlier rounds."""
        from orchestrator.machine import unrelated_sides
        from orchestrator.steps import doc_impact_text
        r = self.store().load(rid)
        sides = {}
        for side in ("A", "B"):
            d = r["design"].get(side) or {}
            sides[side] = {"summary": d.get("summary", ""), "modules": d.get("modules") or [],
                           "chars": d.get("chars"), "file": d.get("file", ""),
                           "doc_impact": doc_impact_text(d["doc_impact"]) if d.get("doc_impact") else "",
                           "impact": d.get("doc_impact") or {},
                           "software_related": d.get("software_related") is not False,
                           "software_reason": d.get("software_reason", "")}
        reviews = []
        for key, who in (("by_agent1", "agent1"), ("by_agent2", "agent2")):
            v = r["reviews"].get(key)
            if v:
                t = v.get("totals", {})
                reviews.append({"who": who, "recommend": v.get("recommend"), "A": t.get("A"), "B": t.get("B"),
                                "must_fix": list(v.get("must_fix") or []),
                                "software_opinion": v.get("software_opinion", "")})
        recs = {v["recommend"] for v in reviews if v["recommend"] in ("A", "B")}
        try:
            auto = self.workflow().auto_approve_plan(r)
        except Exception:
            auto = None
        from orchestrator.machine import combined_totals
        from orchestrator.report import divergence
        return {"round": r["design"]["round"], "proposals": sides, "reviews": reviews, "consensus": r.get("consensus"),
                "combined": combined_totals(r), "divergence": divergence(r),
                "auto_approve": auto["reason"] if auto else "", "auto_due": bool(auto and auto["due"]),
                "suggested": recs.pop() if len(recs) == 1 else None, "unrelated": unrelated_sides(r),
                "previous": [{"round": p["round"], "comment": p.get("comment", "")} for p in r.get("previous_rounds") or []]}

    def approval_plan(self, rid: str, side: str) -> list[str]:
        """The steps that run after approving proposal `side`, with this item's settings."""
        from orchestrator.steps import plan_after_approval
        r = self.store().load(rid)
        return plan_after_approval((self.cfg().get("projects") or {}).get(r["project"]) or {}, r, side)

    def proposal_text(self, rid: str, side: str) -> str:
        """Full text of proposal A / B of the current design round ("" when the file is gone)."""
        f = (self.store().load(rid)["design"].get(side) or {}).get("file") or ""
        try:
            return Path(f).read_text(encoding="utf-8") if f else ""
        except OSError:
            return ""

    def resume_choices(self, rid: str) -> tuple[dict[str, str], str]:
        """(step -> label for the 恢复到 select, the step the item was blocked in) for a blocked item."""
        from orchestrator.machine import ON_OK, RESUMABLE, blocked_step
        order = list(ON_OK)                               # pipeline order: design_a, ..., review_b, doc_update, ...
        order.insert(order.index("review_b") + 1, "pending_approval")
        steps = [s for s in order if s in RESUMABLE]
        r = self.store().load(rid)
        origin = blocked_step(r)                          # lesson 39: blocked -> blocked notes are skipped
        return ({s: STATUS_TEXT.get(s, s) + ("（卡住的步骤）" if s == origin else "") for s in steps},
                origin if origin in steps and origin != "code_review" else "develop")      # the same code would fail again

    def _queued_note(self, rid: str, what: str) -> str:
        """After approve / return / resume: the item waits first in the queue when another one is running (user rule
        2026-12-07: the running item is not interrupted). "" when it went on at once."""
        from orchestrator.machine import QUEUED
        r = self.store().load(rid)
        if r["status"] != QUEUED or not r.get("resume_to"):
            return ""
        busy = self.workflow().active()
        who = f"{busy['id']} {busy['title']}" if busy else "另一个任务"
        return f"当前在处理 {who}，它走到等待点（待审核、卡住、待验收或完成）后接着{what}；"

    def decide(self, rid: str, action: str, comment: str = "", selected: str = "", to: str = "",
               reset_counters: bool = False, merge: bool = False) -> str:
        """A human decision from the detail page: approve / return / reject (待审核), resume / abandon (blocked).
        Same rules as the CLI (machine.Workflow); the pipeline is started again where work follows.
        Raises ActionError / GitError / KeyError with a message for the page."""
        from orchestrator.machine import ActionError
        wf = self.workflow()
        comment = (comment or "").strip()
        if action == "approve":
            wf.approve(rid, selected, comment)
            return f"已通过，选定方案 {selected}；" + self._queued_note(rid, "开发") + self._kick(self.home)
        if action == "return":
            wf.return_(rid, comment)
            return "已退回，两个 agent 将按意见重新设计；" + self._queued_note(rid, "重新设计") + self._kick(self.home)
        if action == "reject":
            wf.reject(rid, comment)
            return "已拒绝"
        if action == "accept":                      # 验收通过, merging or keeping the temporary branch (lesson 62)
            wf.accept(rid, comment, merge)
            if self.store().load(rid)["status"] != "done":
                return ("已验收通过，开始合并进开发分支；合并成功后任务关闭，并删除临时分支；"
                        + self._queued_note(rid, "合并") + self._kick(self.home))
            return "已验收通过，任务关闭" + ("" if merge else "，临时分支保留")
        if action == "reopen":                      # 验收退回: back into the queue, analysed again on top of the merge
            wf.reopen(rid, comment)
            return "已退回，任务重新排队，轮到时重新分析；" + self._kick(self.home)
        if action == "unrelated":                   # the analysis says no software change is needed, and the human agrees
            wf.close_unrelated(rid, comment)
            return "已结束：与软件无关"
        if action == "resume":
            wf.resume(rid, to, comment, reset_counters)
            return f"已恢复到「{STATUS_TEXT.get(to, to)}」；" + self._queued_note(rid, "处理") + self._kick(self.home)
        if action == "abandon":
            wf.abandon(rid, comment)
            return "已放弃（worktree 和分支已删除）"
        if action == "push":                        # 重新推送 an item that finished 未推送 (lesson 38)
            return wf.repush(rid, comment)
        raise ActionError(f"未知操作 {action}")

    def attention(self, include_dismissed: bool = False) -> list[dict[str, str]]:
        """Items waiting for a person, oldest first, for the 任务列表 banner: development items (待审核 / 需要人工处理 /
        待验收 / 未推送) and design tasks (待确认 / 生成失败 / 待验收). Reminders a person dismissed (忽略) are left out until the
        item needs attention again (see attention_key). `label` counts them, `url` opens them."""
        from orchestrator import design as dz
        from orchestrator import webdata as wd
        dismissed = set(self.ui_state().get("attention_dismissed") or [])
        items = [{"id": r["id"], "title": r["title"], "status": r["status"],
                  "text": STATUS_TEXT.get(r["status"], r["status"]) + ("（未推送）" if r.get("push_pending") else ""),
                  "label": "未推送" if r["status"] == "done" else wd.label(r["status"]), "url": f"/req/{r['id']}",
                  "time": r.get("created_at", ""), "key": self.attention_key(r)}
                 for r in self.store().all()
                 if r["status"] in ("pending_approval", "blocked", "pending_acceptance")
                 or (r["status"] == "done" and r.get("push_pending"))]
        unpushed = lambda t, labels: (labels[t["status"]] + "（未推送）", "未推送") if t["status"] == "done" \
            else (labels[t["status"]], labels[t["status"]])            # design / verification commits pushed (2026-12-24)
        items += [{"id": t["id"], "title": t["title"], "status": t["status"], "text": unpushed(t, dz.STATUS_LABEL)[0],
                   "label": unpushed(t, dz.STATUS_LABEL)[1], "url": f"/design/{t['id']}", "time": t.get("created_at", ""),
                   "key": self.attention_key(t)}
                  for t in self.design_store().all()
                  if t["status"] in ("draft", "failed", "review") or (t["status"] == "done" and t.get("push_pending"))]
        from orchestrator import verify as vz
        items += [{"id": t["id"], "title": t["title"], "status": t["status"], "text": unpushed(t, vz.STATUS_LABEL)[0],
                   "label": unpushed(t, vz.STATUS_LABEL)[1], "url": f"/verify/{t['id']}", "time": t.get("created_at", ""),
                   "key": self.attention_key(t)}
                  for t in self.verify_store().all()
                  if t["status"] in ("draft", "failed") or (t["status"] == "done" and t.get("push_pending"))]
        from orchestrator import integrate as iz
        items += [{"id": t["id"], "title": t["title"], "status": t["status"],
                   "text": iz.STATUS_LABEL[t["status"]] + ("（未推送）" if t.get("push_pending") else ""),
                   "label": "未推送" if t["status"] == "done" else iz.STATUS_LABEL[t["status"]],
                   "url": f"/integrate/{t['id']}", "time": t.get("created_at", ""), "key": self.attention_key(t)}
                  for t in self.integrate_store().all()
                  if t["status"] in ("draft", "failed", "blocked", "it_review", "pending_confirm")
                  or (t["status"] == "done" and t.get("push_pending"))]
        items.sort(key=lambda it: it["time"])
        return items if include_dismissed else [it for it in items if it["key"] not in dismissed]

    @staticmethod
    def attention_key(r: dict[str, Any]) -> str:
        """One reminder: the item, its state and when it got there. A new review round, blocking again or another
        failed push changes the time, so a dismissed item comes back when it needs attention again."""
        last = (r.get("history") or [{}])[-1].get("time", "")
        return f"{r['id']}|{r['status']}|{int(bool(r.get('push_pending')))}|{last}"

    def dismiss_attention(self) -> int:
        """忽略: stop showing the reminders shown now. Returns how many; keys of reminders that are gone are dropped."""
        current = {it["key"] for it in self.attention(include_dismissed=True)}
        shown = [it["key"] for it in self.attention()]
        kept = [k for k in self.ui_state().get("attention_dismissed") or [] if k in current]
        self.set_ui_state(attention_dismissed=sorted(set(kept) | set(shown)))
        return len(shown)

    # ---------------------------------------------------------- which project the pages pre-select
    def remember_view(self, view: dict[str, Any]) -> None:
        """Called when the 项目信息 page shows a repository: a registered one becomes the default project of the
        entry pages; an unregistered one is remembered so the entry pages can say it still needs saving."""
        if view.get("fatal"):
            return
        if view.get("registered"):
            self.set_ui_state(last_project=view["registered"], unsaved_repo="", unsaved_branch="")
        else:                                   # a project is one branch of a repository (2026-12-24)
            self.set_ui_state(unsaved_repo=view["repo"], unsaved_branch=view.get("target_branch") or "")

    def default_project(self) -> str | None:
        """The 所属工程 a new task starts with: the last one used (chosen on a new-task page, a task submitted, the
        项目信息 page saved), else the first registered. The 当前工程 of the top bar was removed (user request
        2026-12-23): every task has its own project."""
        names = list(self.cfg()["projects"])
        last = self.ui_state().get("last_project")
        return last if last in names else (names[0] if names else None)

    def track_branch(self, repo: str, remote: str, branch: str) -> str:
        """新建项目 chose a branch only the remote has: make the local branch that follows it. A problem, or ""."""
        try:
            gitops.track_remote_branch(repo, remote, branch)
        except gitops.GitError as e:
            return f"不能在本地新建分支 {branch}（跟踪 {remote}/{branch}）：{e}"
        return ""

    def cancel_new_project(self) -> str | None:
        """取消新建 on the 项目信息 page (user request 2026-12-24): forget the unregistered repository it showed (the
        entry pages would still say it needs saving) and return the project to show instead."""
        self.set_ui_state(unsaved_repo="", unsaved_branch="")
        return self.default_project()

    def use_project(self, name: str) -> None:
        """Remember the project chosen on a new-task page as the default of the next one."""
        if name in self.cfg()["projects"]:
            self.set_ui_state(last_project=name)

    # ---------------------------------------------------------- UI v4 data (see webdata.py)
    def agent_names(self) -> dict[str, str]:
        from orchestrator.webdata import agent_names
        return agent_names(self.cfg())

    def task_rows(self) -> list[dict[str, Any]]:
        """Every task of every board for the shared 任务列表 (user request 2026-12-19: the boards share one processing
        slot, so one list shows who holds it and who comes next): processing first, then the queue in the order the
        scheduler starts it (`queue_no`), then the rest newest first. The page filters by tab / board / search /
        project / kind / status."""
        from orchestrator import design as dz
        from orchestrator import quota
        from orchestrator import webdata as wd
        from orchestrator.machine import AUTO_STEPS
        from orchestrator.scheduler import queue_order
        from orchestrator.web_design import progress_text
        from orchestrator import verify as vz
        from orchestrator.web_verify import progress_text as verify_progress
        from orchestrator import integrate as iz
        from orchestrator.web_integrate import progress_text as integrate_progress
        reqs, tasks, checks = self.store().all(), self.design_store().all(), self.verify_store().all()
        merges_ = self.integrate_store().all()
        everything = [*reqs, *tasks, *checks, *merges_]
        held = {t["id"]: why for t in everything if t["status"] in ("new", "queued") and (why := self.held(t, everything))}
        order = {rid: i + 1 for i, rid in enumerate(queue_order(reqs, tasks, checks, merges_))}
        registered = [(n, p.get("repo")) for n, p in self.cfg()["projects"].items() if p.get("repo")]

        def project_of(t: dict[str, Any]) -> str:
            """A design task's 工程: the registered project whose folder is its root, else the root folder's name."""
            root = t.get("root") or ""
            hit = next((n for n, repo in registered if root and projects.same_path(repo, root)), "")
            return t.get("project") or hit or Path(root).name
        rows = []
        for r in reqs:
            c = r["counters"]
            rows.append({"id": r["id"], "title": r["title"], "board": "dev", "kind": KIND_LABEL[kind_of(r)],
                         "raw_kind": kind_of(r), "source_req_id": r.get("source_req_id", ""), "project": r["project"],
                         "status": r["status"], "status_text": wd.status_text(r), "tone": wd.tone(r),
                         "push_pending": bool(r.get("push_pending")), "history": wd.is_history(r),
                         "fails": f"{c.get('review_fail', 0)} / {c.get('build_fail', 0)} / {c.get('unit_verify_fail', 0)}",
                         "note": quota.when(r["pause"]) if r["status"] == "paused" and r.get("pause") else "",
                         "updated": wd.short_time(r.get("updated_at", "")), "created": r.get("created_at", ""),
                         "running": r["status"] in AUTO_STEPS, "queue_no": order.get(r["id"]), "url": f"/req/{r['id']}"})
        for t in tasks:
            rows.append({"id": t["id"], "title": t["title"], "board": "design", "kind": dz.KIND_TITLE[t["kind"]],
                         "raw_kind": t["kind"], "source_req_id": "",
                         "project": project_of(t),
                         "status": t["status"], "status_text": dz.STATUS_LABEL.get(t["status"], t["status"]),
                         "tone": dz.STATUS_TONE.get(t["status"], "grey"), "push_pending": bool(t.get("push_pending")),
                         "history": t["status"] in dz.TERMINAL, "fails": "—",
                         "note": progress_text(t) if t["status"] in ("draft", "failed", "paused", "review") + dz.AUTO else "",
                         "updated": wd.short_time(t.get("updated_at", "")), "created": t.get("created_at", ""),
                         "running": t["status"] in dz.AUTO, "queue_no": order.get(t["id"]), "url": f"/design/{t['id']}"})
        for t in checks:
            rows.append({"id": t["id"], "title": t["title"], "board": "verify", "kind": vz.KIND_TITLE[t["kind"]],
                         "raw_kind": t["kind"], "source_req_id": "", "project": project_of(t),
                         "status": t["status"], "status_text": vz.STATUS_LABEL.get(t["status"], t["status"]),
                         "tone": vz.STATUS_TONE.get(t["status"], "grey"), "push_pending": bool(t.get("push_pending")),
                         "history": t["status"] in vz.TERMINAL, "fails": "—", "note": verify_progress(t),
                         "updated": wd.short_time(t.get("updated_at", "")), "created": t.get("created_at", ""),
                         "running": t["status"] in vz.AUTO, "queue_no": order.get(t["id"]), "url": f"/verify/{t['id']}"})
        for t in merges_:
            rows.append({"id": t["id"], "title": t["title"], "board": "integrate", "kind": iz.KIND_TITLE["integrate"],
                         "raw_kind": "integrate", "source_req_id": "", "project": t.get("project") or project_of(t),
                         "status": t["status"], "status_text": iz.STATUS_LABEL.get(t["status"], t["status"]),
                         "tone": iz.STATUS_TONE.get(t["status"], "grey"), "push_pending": bool(t.get("push_pending")),
                         "history": t["status"] in iz.TERMINAL, "fails": "—", "note": integrate_progress(t),
                         "updated": wd.short_time(t.get("updated_at", "")), "created": t.get("created_at", ""),
                         "running": t["status"] in iz.AUTO, "queue_no": order.get(t["id"]), "url": f"/integrate/{t['id']}"})
        for r in rows:
            r["note"] = held.get(r["id"]) or r["note"]
        rows.sort(key=lambda x: x["created"], reverse=True)
        rows.sort(key=lambda x: (0 if x["running"] else 1 if x["queue_no"] else 2, x["queue_no"] or 0))   # stable
        return rows

    def every_task(self) -> list[dict[str, Any]]:
        """The items of all four boards."""
        return [t for s in (self.store(), self.design_store(), self.verify_store(), self.integrate_store()) for t in s.all()]

    def held(self, task: dict[str, Any], everything: list[dict[str, Any]] | None = None) -> str:
        """What a queued task waits for when it is not its turn alone: the agent's limit ("" when nothing holds it)."""
        from orchestrator import quota
        p = quota.held_by(task, self.cfg(), quota.limits(everything if everything is not None else self.every_task()))
        return f"等 agent 的用量恢复（{quota.when(p)}）" if p else ""

    def task_log(self, tid: str, since: str = "", running: str = "") -> list[dict[str, str]]:
        """What was done for a task of any board, oldest first, for 执行动态 (webdata.task_log)."""
        from orchestrator.webdata import task_log
        return task_log(self.home.runs, tid, self.agent_names(), since, running)

    def detail(self, rid: str) -> dict[str, Any]:
        """Everything the task page shows besides the panels' own data."""
        from orchestrator import webdata as wd
        r = self.store().load(rid)
        entry = self.cfg()["projects"].get(r["project"]) or {}
        return {"req": r, "status_text": wd.status_text(r), "tone": wd.tone(r), "stages": wd.stages(r),
                "branch": wd.branch_info(r, entry), "merge": wd.merge_info(r, entry), "failure": wd.last_failure(r), "timeline": wd.timeline(r),
                "where": wd.where(r)}

    def unsaved_repo(self) -> str:
        """A repository (branch) recognised on the 项目信息 page but not saved as a project yet ("" when none)."""
        state = self.ui_state()
        repo, branch = state.get("unsaved_repo") or "", state.get("unsaved_branch") or ""
        if not repo or not Path(repo).is_dir():
            return ""
        saved = projects.registered_as(self.cfg()["projects"], repo, branch) if branch else self.project_by_repo(repo)
        return "" if saved else repo

    def existing_ids(self, kind: str = "requirement") -> set[str]:
        """External IDs already used by work items of this kind (requirement IDs and bug IDs are separate)."""
        return {r.get("source_req_id") for r in self.store().all() if r.get("source_req_id") and kind_of(r) == kind}

    def requirements(self) -> list[dict[str, Any]]:
        rows = []
        for r in reversed(self.store().all()):
            c = r["counters"]
            rows.append({"id": r["id"], "kind": KIND_LABEL[kind_of(r)], "raw_kind": kind_of(r),
                         "source_req_id": r.get("source_req_id", ""), "title": r["title"],
                         "project": r["project"],
                         "status": STATUS_TEXT.get(r["status"], r["status"]) + ("（未推送）" if r.get("push_pending") else ""),
                         "raw_status": "push_pending" if r.get("push_pending") else r["status"], "fails": f"评审 {c.get('review_fail', 0)} / 门禁 {c['build_fail']} / 单元验证 {c['unit_verify_fail']}",
                         "updated": r["updated_at"][5:16].replace("T", " ")})
        return rows

    # ---------------------------------------------------------- actions
    def project_problems(self, project: str) -> list[str]:
        entry = self.cfg()["projects"].get(project)
        return ["请选择或登记一个工程"] if not entry else projects.validate_project(entry)

    # ---------------------------------------------------------- 项目信息
    def handwritten(self) -> set[str]:
        """Projects written by hand in projects.yaml: the page shows them but does not edit them."""
        data = yaml.safe_load(self.home.config.read_text(encoding="utf-8")) or {}
        return set((data.get("projects") or {}).keys())

    def project_rows(self) -> list[dict[str, str]]:
        hand = self.handwritten()
        rows = []
        for name, e in self.cfg()["projects"].items():
            problems = projects.validate_project(e)
            rows.append({"name": name, "repo": e.get("repo", ""), "branch": e.get("target_branch", ""),
                         "source": "projects.yaml（手写）" if name in hand else "页面登记",
                         "status": ("⚠ " + "；".join(problems)) if problems else "✔ 可用"})
        return rows

    def project_by_repo(self, repo: str) -> str | None:
        """Name of the first registered project whose repository is `repo` (same folder, case-insensitive on Windows).
        A repository may have several (one per branch, 2026-12-24): for tasks made before projects were chosen."""
        for name, entry in self.cfg()["projects"].items():
            if entry.get("repo") and projects.same_path(entry["repo"], repo):
                return name
        return None

    def scan_folder(self, path: str) -> dict[str, Any]:
        return projects.scan(path)

    def project_view(self, repo: str, target: str | None = None, results: dict | None = None, *, name: str = "",
                     new: bool = False) -> dict[str, Any]:
        """What the page shows for one branch of a repository: recognised contents, overlaid with the registered
        settings when that branch is registered ("registered": its project; "readonly": written in projects.yaml).
        A project is one branch of a repository (user decision 2026-12-24): `name` opens that project; else the branch
        `target`; else the repository's first project. A repository with no project yet, or `new` (新建项目) without a
        `target`, shows the branches only ("branch_unset"): the user chooses the development branch (user request
        2026-12-24), the page then asks again with that `target`.
        `results`: filled with the git results read here, for drawing the page with gitops.reuse(results)."""
        with gitops.reuse({} if results is None else results):
            info = self._project_view(repo, target, name, new)
            if not info["fatal"] and not info.get("branch_unset"):     # what the page asks while it is drawn
                r, b = info["repo"], info["target_branch"]
                gitops.ahead(*(partial(projects.doc_state, r, b, d["value"]) for d in info["docs"].values()),
                             partial(projects.dir_state, r, b, info["swdd_dir"]),
                             partial(projects.dir_state, r, b, info["unit_test"].get("root") or ""),
                             partial(projects.dir_state, r, b, info["integration_test"].get("root") or ""))
            return info

    def _project_view(self, repo: str, target: str | None, name: str = "", new: bool = False) -> dict[str, Any]:
        projs = self.cfg()["projects"]
        if not (name in projs and projects.same_path(projs[name].get("repo") or "", repo)):
            name = ((projects.registered_as(projs, repo, target) if target else "")
                    or ("" if new or target else self.project_by_repo(repo) or ""))
        entry = projs.get(name) if name else None
        if not entry and not target:            # a new project: the user chooses its development branch
            info = projects.inspect_repo(repo, self.home, pick=True)
            info.update(registered="", readonly=False, branch_unset=not info["fatal"],
                        taken={b: n for b in info["branches"] if (n := projects.registered_as(projs, repo, b))})
            return info
        info = projects.inspect_repo(repo, self.home, target or (entry or {}).get("target_branch"))
        if not entry and not info["fatal"]:     # the chosen branch may be registered already
            name = projects.registered_as(projs, repo, info["target_branch"])
            entry = projs.get(name) if name else None
        info["registered"], info["readonly"] = name or "", bool(name and name in self.handwritten())
        # the branch list of the loaded page marks the branches other projects use, as the list of a new one does
        info["taken"] = {b: n for b in info.get("branches") or []
                         if (n := projects.registered_as(projs, repo, b, but=name or ""))}
        if entry and not info["fatal"]:
            info["name"] = name
            for k in ("build", "worktree_root", "unit_test", "integration_test", "ids"):
                if entry.get(k):
                    info[k] = entry[k]
            if "module_roots" in entry:               # may be left empty on purpose: recognised automatically
                info["module_roots"] = entry["module_roots"] or []
            docs = entry.get("docs") or {}
            info["swdd_dir"] = docs.get("swdd_dir") or ""
            # Earlier versions stored the default folder when nothing was typed: show it as empty until it exists.
            branch = info["target_branch"]
            if info["swdd_dir"] == info["swdd_default"] and projects.dir_state(repo, branch, info["swdd_dir"]) == "new":
                info["swdd_dir"] = ""
            root = info["unit_test"].get("root") or ""
            if root == projects.DEFAULT_UNIT_TEST["root"] and projects.dir_state(repo, branch, root) == "new":
                info["unit_test"] = {**info["unit_test"], "root": ""}
            info["docs"] = projects.doc_info(repo, info["target_branch"], {k: docs.get(k, "") for k in projects.DOC_KINDS})
        return info

    def project_clashes(self, entry: dict[str, Any]) -> list[str]:
        """The same branch of the same repository, or the same worktree root, as another registered project."""
        name = projects.safe_name(entry.get("name") or projects.default_name(entry["repo"], entry.get("target_branch") or ""))
        return projects.clash_problems(name, entry, self.cfg()["projects"])

    # ---------------------------------------------------------- 改名 (user request 2026-12-24)
    def _project_tasks(self) -> list[tuple[str, Any, list[dict[str, Any]]]]:
        """(board, store, records) of every board whose records name their project."""
        return [("dev", self.store(), self.store().all()), ("design", self.design_store(), self.design_store().all()),
                ("verify", self.verify_store(), self.verify_store().all()),
                ("integrate", self.integrate_store(), self.integrate_store().all())]

    def rename_blockers(self, old: str) -> list[str]:
        """Why `old` cannot be renamed now: tasks that read or write their record while running would write the old
        name back. Design and verification tasks queued or running (user rule 2026-12-24); development and
        integration tasks in an automatic step (the step saves the item it holds when it ends)."""
        from orchestrator import design, integrate, verify
        from orchestrator.machine import AUTO_STEPS
        running = {"design": ("queued", *design.AUTO), "verify": ("queued", *verify.AUTO),
                   "integrate": ("queued", *integrate.AUTO), "dev": tuple(AUTO_STEPS)}
        label = {"design": design.STATUS_LABEL, "verify": verify.STATUS_LABEL}
        out = []
        for board, _, records in self._project_tasks():
            for t in records:
                if t.get("project") == old and t.get("status") in running[board]:
                    text = (label.get(board) or {}).get(t["status"]) or STATUS_TEXT.get(t["status"], t["status"])
                    out.append(f"{t['id']} {t.get('title', '')}（{text}）")
        return out

    def rename_problems(self, old: str, new: str) -> list[str]:
        projs = self.cfg()["projects"]
        name = projects.safe_name(new.strip()) if (new or "").strip() else ""
        if old not in projs:
            return [f"没有登记工程 {old}"]
        if old in self.handwritten():
            return [f"工程 {old} 写在 projects.yaml 里，页面不修改它；请直接编辑该文件"]
        if not name:
            return ["请填写新的工程名"]
        if name == old:
            return ["新名字和现在的相同"]
        if name in projs or (self.home.projects_dir / f"{name}.yaml").exists():
            return [f"工程名 {name} 已被另一个工程使用，请换一个名字"]
        busy = self.rename_blockers(old)
        if busy:
            return ["这些任务正在排队或执行，等它们结束、失败或取消后再改名：" + "；".join(busy)]
        return []

    def rename_project(self, old: str, new: str) -> tuple[str | None, list[str]]:
        """Rename a project registered on the page: its file, and the project name every task of every board records.
        The worktree root is written down as it is now: left empty it follows the name, and the worktrees, snapshots
        and build wrapper of the project's tasks are in the folder named after the old one."""
        problems = self.rename_problems(old, new)
        if problems:
            return None, problems
        name = projects.safe_name(new)
        entry = dict(self.cfg()["projects"][old])          # worktree_root filled in by load_config when left empty
        old_file = self.home.projects_dir / f"{projects.safe_name(old)}.yaml"
        raw = (yaml.safe_load(old_file.read_text(encoding="utf-8")) or {}) if old_file.is_file() else {}
        projects.save_project(self.home, name, {**raw, "worktree_root": raw.get("worktree_root") or entry["worktree_root"]})
        renamed = []
        for _, store, records in self._project_tasks():
            for t in records:
                if t.get("project") == old:             # written as is: 更新时间 stays (a rename is not work on it)
                    t["project"] = name
                    with store._lock:
                        _atomic_write(store.path(t["id"]), json.dumps(t, ensure_ascii=False, indent=2))
                    renamed.append(t["id"])
        old_file.unlink(missing_ok=True)                   # last: a failure above leaves the old name working
        state = self.ui_state()
        self.set_ui_state(last_project=name if state.get("last_project") == old else state.get("last_project", ""))
        self.saved_note = f"已把工程 {old} 改名为 {name}" + (f"，{len(renamed)} 个任务随之更新" if renamed else "")
        return name, []

    def doc_files(self, entry: dict[str, Any], uploads: dict[str, bytes]) -> tuple[dict[str, Any], dict[str, bytes]]:
        """(entry as it will be saved, files to commit to the development branch first).

        Markdown that is dropped in / picked / only in the working copy is committed as is. A Word document is
        converted to Markdown (same folder and name, pictures in <name>_media/); the entry then points at the
        Markdown and remembers the Word file in docs.<kind>_source. Raises docconv.ConversionError.
        """
        entry = {**entry, "docs": dict(entry.get("docs") or {})}
        if entry["docs"].get("swdd_dir"):             # a full path inside the repository is stored as a relative one
            entry["docs"]["swdd_dir"] = projects.repo_dir(entry["repo"], entry["docs"]["swdd_dir"])
        for key in ("unit_test", "integration_test"):
            if (entry.get(key) or {}).get("root"):
                entry[key] = {**entry[key], "root": projects.repo_dir(entry["repo"], entry[key]["root"])}
        repo, branch, files = entry["repo"], entry.get("target_branch", ""), {}
        for kind in projects.DOC_KINDS:
            p = entry["docs"].get(kind) or ""
            state = projects.doc_state(repo, branch, p, uploads)
            if state == "commit":
                files[p] = projects.read_doc(repo, branch, p, uploads)
            elif state == "convert":
                md = docconv.md_path_for(p)
                files.update(docconv.docx_to_md(projects.read_doc(repo, branch, p, uploads), md, Path(p).name))
                entry["docs"][kind] = md
                entry["docs"][f"{kind}_source"] = p
        return entry, files

    def save_project_info(self, entry: dict[str, Any], uploads: dict[str, bytes] | None = None
                          ) -> tuple[str | None, list[str], str]:
        """Validate, create the missing SWDD / SWUV folders, commit the new documents to the development branch,
        register. Returns (name, problems, commit)."""
        self.created_dirs = []
        name = projects.safe_name(entry.get("name") or projects.default_name(entry["repo"], entry.get("target_branch") or ""))
        if name in self.handwritten():
            return None, [f"工程 {name} 写在 projects.yaml 里，页面不修改它；请直接编辑该文件"], ""
        existing = self.cfg()["projects"].get(name)
        if existing and not projects.same_path(existing.get("repo", ""), entry["repo"]):
            return None, [f"工程名 {name} 已被另一个工程使用（{existing.get('repo')}），请换一个名字"], ""
        clashes = self.project_clashes(entry)
        if clashes:
            return None, clashes, ""
        try:
            entry, files = self.doc_files(entry, uploads or {})
        except docconv.ConversionError as e:
            return None, [str(e)], ""
        problems = projects.validate_project(entry, pending=set(files))
        if problems:
            return None, problems, ""
        self.created_dirs, problems = projects.create_output_dirs(entry)
        if problems:
            return None, problems, ""
        sha = ""
        if files:
            try:
                sha = gitops.commit_files(Path(entry["repo"]), entry["target_branch"], files,
                                          "[req-pipeline] 加入项目文档：" + "、".join(files))
            except gitops.GitError as e:
                return None, [f"提交文档到开发分支失败：{e}"], ""
            problems = projects.validate_project(entry)
            if problems:
                return None, problems, sha
        entry["docs"]["commit"] = self._docs_commit(existing, sha)
        projects.save_project(self.home, name, entry)
        self.set_ui_state(last_project=name, unsaved_repo="", unsaved_branch="")
        if existing and projects.fingerprint(existing) != projects.fingerprint(entry):
            self.restart_notes = self._restart_items(name)
        else:
            self.restart_notes = []
        return name, [], sha

    # ---------------------------------------------------------- project settings changed under items in progress
    saved_note = ""                   # "已保存…", shown once by the next 项目信息 page
    created_dirs: list[str] = []      # folders the last save_project_info created (for the page)
    restart_notes: list[str] = []     # what the last save_project_info did to items in progress (for the page)

    @staticmethod
    def _docs_commit(existing: dict[str, Any] | None, sha: str) -> str:
        """docs.commit: the commit that last added documents (part of the fingerprint, so new SRS / SAD content under
        the same file name counts as a change); kept as it was when nothing was committed."""
        return sha[:12] if sha else ((existing or {}).get("docs") or {}).get("commit") or ""

    def _started_items(self, project: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """(items in progress, paused items) of a project. Queued items that never started are in neither: they
        will use the new settings anyway."""
        from orchestrator.machine import ACCEPTANCE, PAUSED, QUEUED, TERMINAL
        busy, paused = [], []
        for r in self.store().all():
            if r["project"] != project or r["status"] in TERMINAL or r["status"] == ACCEPTANCE:
                continue                          # merged already: changed settings do not concern it
            if r["status"] == PAUSED:
                paused.append(r)
            elif r["status"] != QUEUED or r.get("resume_to"):
                busy.append(r)
        return busy, paused

    def restart_preview(self, entry: dict[str, Any], docs_committed: bool = False) -> dict[str, list[str]]:
        """What saving `entry` on the 项目信息 page would do to the project's items: {"restart": in progress, start
        over now; "paused": start over when continued}. Empty when only 编译与模块 changed (or nothing)."""
        name = projects.safe_name(entry.get("name") or projects.default_name(entry["repo"], entry.get("target_branch") or ""))
        existing = self.cfg()["projects"].get(name)
        new = {**entry, "docs": {**(entry.get("docs") or {}),
                                 "commit": self._docs_commit(existing, "pending" if docs_committed else "")}}
        if not existing or projects.fingerprint(existing) == projects.fingerprint(new):
            return {"restart": [], "paused": []}
        busy, paused = self._started_items(name)
        label = lambda r: f"{r['id']} {r['title']}（{STATUS_TEXT.get(r['status'], r['status'])}）"
        return {"restart": [label(r) for r in busy], "paused": [label(r) for r in paused]}

    def _restart_items(self, project: str) -> list[str]:
        """The project's settings changed (not only the 编译与模块 card): items in progress start over (user rule). A step the
        loop is running is ended through a restart request, like a pause; merging is left to finish."""
        from orchestrator.machine import AGENT_STEPS, AUTO_STEPS, ActionError
        why = "项目信息已修改（仓库 / 开发分支 / SRS·SAD）"
        wf, running, notes = self.workflow(), self.loop_running(), []
        busy, paused = self._started_items(project)
        for r in busy:
            rid = r["id"]
            if r["status"] == "merging":
                notes.append(f"{rid} 正在合入，不重新开始")
                continue
            ctl = control.pending(self.home.runs, rid)
            if ctl:
                notes.append(f"{rid} 正在{control.LABEL[ctl['action']]}，未重新开始")
                continue
            if running and r["status"] in AUTO_STEPS:
                control.request(self.home.runs, rid, "restart", why)
                if r["status"] in AGENT_STEPS or r["status"] == "build_check":
                    control.kill_running(self.home.runs, rid)
                notes.append(f"{rid} 已停止当前步骤，从头开始")
                continue
            try:
                wf.restart(rid, why)
                notes.append(f"{rid} 已从头开始")
            except ActionError as e:
                notes.append(str(e))
        notes += [f"{r['id']} 已暂停：点继续时从头开始" for r in paused]
        if busy:
            self._kick(self.home)
        return notes

    def register_project(self, entry: dict[str, Any]) -> tuple[str | None, list[str]]:
        name, problems, _ = self.save_project_info(entry)
        return name, problems

    def submit(self, values: dict[str, str], project: str, title: str = "", kind: str = "requirement",
               attachments: list[tuple[str, bytes]] | None = None,
               skip: list[str] | None = None) -> tuple[str | None, reqsheet.Check]:
        """Create one requirement or bug and start the pipeline. Returns (REQ-/BUG- id or None, check).
        `skip`: the ASPICE processes it leaves out (store.SKIP_KEYS), none by default. Whether the work is merged
        into the development branch is decided at acceptance (lesson 62)."""
        fields = self.fields(kind)
        check = reqsheet.validate(values, fields, self.existing_ids(kind), kind)
        check.errors = self.project_problems(project) + check.errors + Store.check_attachments(attachments or [])
        if check.errors:
            return None, check
        req = self.store().create(project=project, attachments=attachments or [], skip=skip,
                                  **reqsheet.to_requirement(values, fields, title, kind))
        self.set_ui_state(last_project=project)
        check.warnings.append(self._kick(self.home))
        return req["id"], check

    def parse_upload(self, data: bytes, filename: str, kind: str = "requirement") -> tuple[list[reqsheet.SheetRow], list[str]]:
        """Rows of an uploaded requirement or bug sheet; tells the user when the sheet looks like the other kind."""
        fields = self.fields(kind)
        rows, problems = reqsheet.parse_sheet(data, filename, fields, self.existing_ids(kind), kind)
        other = "bug" if kind == "requirement" else "requirement"
        if problems and not filename.lower().endswith(".xls") \
                and reqsheet.header_match(data, self.fields(other)) > reqsheet.header_match(data, fields):
            problems.insert(0, f"这张表看起来是{KIND_LABEL[other]}表：请把上方切换到“{KIND_LABEL[other]}表”再上传")
        return rows, problems

    def template(self, kind: str = "requirement") -> bytes:
        return reqsheet.template_xlsx(self.fields(kind), kind)

    def import_rows(self, rows: list[dict[str, str]], project: str, kind: str = "requirement",
                    skip: list[str] | None = None) -> tuple[list[str], list[str]]:
        """Create several requirements or bugs in sheet order, then start the pipeline once. `skip` applies to
        every row (the page has one set of these choices for the import)."""
        problems = self.project_problems(project)
        if problems:
            return [], problems
        fields, store, created, errors = self.fields(kind), self.store(), [], []
        existing = self.existing_ids(kind)
        for values in rows:
            check = reqsheet.validate(values, fields, existing, kind)
            if check.errors:
                errors.append(f"{values.get('source_req_id') or values.get('description', '')[:20]}：{'；'.join(check.errors)}")
                continue
            req = store.create(project=project, skip=skip, **reqsheet.to_requirement(values, fields, kind=kind))
            created.append(req["id"])
            if req["source_req_id"]:
                existing.add(req["source_req_id"])
        if created:
            self.set_ui_state(last_project=project)
            errors.append(self._kick(self.home))
        return created, errors


def doc_status_text(state: str, path: str) -> tuple[str, str]:
    """(text, colour class) shown under a document on the 项目信息 page, for every projects.doc_state value.
    Only the text for `state` is built (a path-dependent text for another state must not be computed: an empty
    path broke the whole page once)."""
    if state == "none":
        return "— 不使用：设计和开发以需求本身和现有代码为依据，流程中不更新这份文档", "text-gray-600"
    if state == "branch":
        return "✔ 已在开发分支里；流程中按需求增量更新它", "text-green-800"
    if state == "commit":
        return "⬆ 保存时提交到开发分支（工作流只看开发分支里的文档）", "text-blue-800"
    if state == "convert":
        return (f"⟳ Word 版：保存时转换成 Markdown（{docconv.md_path_for(path)}）并提交到开发分支，"
                "流程中更新的是 Markdown 版", "text-blue-800")
    if state == "missing":
        return "✖ 没有找到这个文件", "text-red-700"
    return "✖ 只支持 Markdown（.md）或 Word（.docx）", "text-red-700"



AUTO_APPROVE_WATCH_S = 600


def auto_approve_kick(backend: Backend) -> str:
    """Start the background loop when a review will be approved automatically or a task paused at an account's limit goes
    on by itself, and no loop is waiting for it (the computer restarted, the loop ended): the loop does it at its time.
    Returns kick's message, "" when nothing was needed."""
    try:
        from orchestrator import quota
        waiting = backend.workflow().next_auto_approve_s() is not None or quota.next_resume_s(backend.every_task()) is not None
        if not waiting or backend.loop_running():
            return ""
        return backend._kick(backend.home)
    except Exception:                            # a watchdog must never take the server down
        return ""


def prune_old_logs(backend: Backend) -> list[str]:
    """Step logs of items finished more than log_retention_days ago (housekeeping.prune_logs); never raises."""
    try:
        from orchestrator import housekeeping
        return housekeeping.prune_logs(backend.home, backend.store(), housekeeping.log_retention_days(backend.cfg()))
    except Exception:                            # a watchdog must never take the server down
        return []


def watch_auto_approve(backend: Backend, every_s: float = AUTO_APPROVE_WATCH_S) -> None:
    """Background chores of the web server: kick the loop for reviews due for automatic approval (every 10 min),
    prune old logs (at start, then once a day)."""
    last_prune = 0.0
    while True:
        auto_approve_kick(backend)
        if time.time() - last_prune >= 24 * 3600:
            prune_old_logs(backend)
            last_prune = time.time()
        time.sleep(every_s)


def serve(home: Home, port: int = launcher.DEFAULT_PORT, open_window: bool = False, wait_free: float = 0) -> None:
    """Run the workbench server. wait_free: seconds to wait for the port, when this server replaces one that is
    shutting down (重启服务)."""
    import os
    import threading

    from nicegui import app, ui

    code_version = version.started()            # before anything else: the code this process loads
    from orchestrator.web_pages import register_pages          # the pages (UI v4); this module holds the logic
    from orchestrator.web_style import LOGO
    backend = Backend(home, port=port, code_version=code_version)

    def shutdown_soon(delay_s: float = 1.0) -> None:
        def go() -> None:
            time.sleep(delay_s)                 # let the page's last reply go out first
            app.shutdown()
            time.sleep(15)
            os._exit(0)                         # open connections must not keep the port busy
        threading.Thread(target=go, daemon=True).start()
    backend.shutdown_soon = shutdown_soon
    register_pages(backend)
    app.on_startup(lambda: threading.Thread(target=watch_auto_approve, args=(backend,), daemon=True).start())
    if wait_free and not launcher.wait_port_free(port, wait_free):
        raise RuntimeError(f"端口 {port} 在 {wait_free:.0f} 秒内没有空出来：旧的软件研发工作台还在运行")
    backend.token = launcher.new_token(home, port)
    if open_window:
        app.on_startup(lambda: launcher.open_app(port))
    ui.run(host="127.0.0.1", port=port, title="软件研发工作台", reload=False, show=False, language="zh-CN",
           show_welcome_message=False, favicon=LOGO)
