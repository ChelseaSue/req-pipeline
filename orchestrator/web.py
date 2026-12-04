"""研发工作台: web pages for entering requirements and bugs, uploading requirement sheets, project settings,
and following progress.

`Backend` holds all logic (testable without a browser); the NiceGUI page functions only build widgets.
Pages: /  研发列表 · /new 录入（需求 | 问题） · /upload 上传需求表 · /project 项目信息 · /req/<id> 详情
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any

import base64
import time
import json
import re

import yaml

from orchestrator import control, docconv, folder_picker, gitops, launcher, projects, reqsheet
from orchestrator.config import Home, load_config
from orchestrator.report import STATUS_TEXT, review_lines
from orchestrator.steps import IMAGE_EXTS
from orchestrator.store import KIND_LABEL, MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS, Store, kind_of


KICK_GRACE_S = 30                    # after a kick, the loop gets this long to take the lock


class Backend:
    def __init__(self, home: Home, kick=launcher.kick):
        self.home = home
        self._kick = kick                       # tests pass a stub

    # ---------------------------------------------------------- data
    def cfg(self) -> dict[str, Any]:
        return load_config(self.home.config)

    def store(self) -> Store:
        from orchestrator.notify import Notifier
        n = Notifier(self.cfg().get("notify"), self.home.runs / "notify.log")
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
        waiting = [r["id"] for r in self.store().all() if r["status"] == QUEUED or r["status"] in AUTO_STEPS]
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
        from orchestrator.machine import Workflow
        cfg = self.cfg()
        return Workflow(self.store(), RealExecutor(cfg, self.home.runs), cfg.get("max_failures", 3),
                        runs_dir=self.home.runs, project_fp=projects.project_fp_reader(self.home.config))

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
        """(title, form values) to pre-fill the 修改信息 dialog (project / dev_branch: see the item itself)."""
        r = self.store().load(rid)
        values = {"description": r["description"], "verification_criteria": "\n".join(r["acceptance_criteria"]),
                  "source_req_id": r.get("source_req_id", ""), **(r.get("attributes") or {})}
        return r["title"], values

    def branch_choices(self, project: str) -> dict[str, str]:
        """Options of the item's 开发分支 select: "" = follow the project's setting, then the repo's local branches."""
        entry = self.cfg()["projects"].get(project) or {}
        out = {"": f"跟随工程设置（{entry.get('target_branch') or '未设置'}）"}
        out.update({b: b for b in projects.local_branches(entry.get("repo", ""))})
        return out

    def update_item(self, rid: str, values: dict[str, str], title: str = "",
                    attachments: list[tuple[str, bytes]] | None = None, project: str | None = None,
                    dev_branch: str | None = None) -> tuple[bool, list[str]]:
        """Change a paused / queued item's information, incl. its project and its own development branch.
        Returns (done, errors or warnings)."""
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
        if dev_branch is not None:
            repo = (self.cfg()["projects"].get(project or req["project"]) or {}).get("repo", "")
            if dev_branch and dev_branch not in projects.local_branches(repo):
                return False, [f"仓库里没有本地分支 {dev_branch}，请先在仓库里创建"]
            if dev_branch != (req.get("dev_branch") or ""):
                kw["dev_branch"] = dev_branch
        try:
            self.workflow().edit(rid, kw, attachments or [])
        except ActionError as e:
            return False, [str(e)]
        return True, check.warnings

    def resume_pipeline(self) -> str:
        return self._kick(self.home)

    # ---------------------------------------------------------- which project the pages pre-select
    def remember_view(self, view: dict[str, Any]) -> None:
        """Called when the 项目信息 page shows a repository: a registered one becomes the default project of the
        entry pages; an unregistered one is remembered so the entry pages can say it still needs saving."""
        if view.get("fatal"):
            return
        if view.get("registered"):
            self.set_ui_state(last_project=view["registered"], unsaved_repo="")
        else:
            self.set_ui_state(unsaved_repo=view["repo"])

    def default_project(self) -> str | None:
        """The project the entry / upload pages pre-select: the last one used, else the first registered."""
        names = list(self.cfg()["projects"])
        last = self.ui_state().get("last_project")
        return last if last in names else (names[0] if names else None)

    def unsaved_repo(self) -> str:
        """A repository recognised on the 项目信息 page but not saved as a project yet ("" when none)."""
        repo = self.ui_state().get("unsaved_repo") or ""
        return repo if repo and not self.project_by_repo(repo) and Path(repo).is_dir() else ""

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
                         "raw_status": "push_pending" if r.get("push_pending") else r["status"], "fails": f"门禁 {c['build_fail']} / 单元验证 {c['unit_verify_fail']}",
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
        """Name of the registered project whose repository is `repo` (same folder, case-insensitive on Windows)."""
        for name, entry in self.cfg()["projects"].items():
            if entry.get("repo") and projects.same_path(entry["repo"], repo):
                return name
        return None

    def scan_folder(self, path: str) -> dict[str, Any]:
        return projects.scan(path)

    def project_view(self, repo: str, target: str | None = None) -> dict[str, Any]:
        """What the page shows for one repository: recognised contents, overlaid with the registered settings
        when the repository is already registered ("registered": its name; "readonly": written in projects.yaml)."""
        name = self.project_by_repo(repo)
        entry = self.cfg()["projects"].get(name) if name else None
        info = projects.inspect_repo(repo, self.home, target or (entry or {}).get("target_branch"))
        info["registered"], info["readonly"] = name or "", bool(name and name in self.handwritten())
        if entry and not info["fatal"]:
            info["name"] = name
            for k in ("build", "module_roots", "worktree_root", "unit_test"):
                if entry.get(k):
                    info[k] = entry[k]
            docs = entry.get("docs") or {}
            info["swdd_dir"] = docs.get("swdd_dir") or info["swdd_dir"]
            info["docs"] = projects.doc_info(repo, info["target_branch"], {k: docs.get(k, "") for k in projects.DOC_KINDS})
        return info

    def doc_files(self, entry: dict[str, Any], uploads: dict[str, bytes]) -> tuple[dict[str, Any], dict[str, bytes]]:
        """(entry as it will be saved, files to commit to the development branch first).

        Markdown that is dropped in / picked / only in the working copy is committed as is. A Word document is
        converted to Markdown (same folder and name, pictures in <name>_media/); the entry then points at the
        Markdown and remembers the Word file in docs.<kind>_source. Raises docconv.ConversionError.
        """
        entry = {**entry, "docs": dict(entry.get("docs") or {})}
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
        """Validate, commit the new documents to the development branch, register. Returns (name, problems, commit)."""
        name = projects.safe_name(entry.get("name") or Path(entry["repo"]).name)
        if name in self.handwritten():
            return None, [f"工程 {name} 写在 projects.yaml 里，页面不修改它；请直接编辑该文件"], ""
        existing = self.cfg()["projects"].get(name)
        if existing and not projects.same_path(existing.get("repo", ""), entry["repo"]):
            return None, [f"工程名 {name} 已被另一个工程使用（{existing.get('repo')}），请换一个名字"], ""
        other = self.project_by_repo(entry["repo"])
        if other and other != name:
            return None, [f"这个仓库已经登记为工程 {other}，请在上面的列表里点它修改"], ""
        try:
            entry, files = self.doc_files(entry, uploads or {})
        except docconv.ConversionError as e:
            return None, [str(e)], ""
        problems = projects.validate_project(entry, pending=set(files))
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
        self.set_ui_state(last_project=name, unsaved_repo="")
        if existing and projects.fingerprint(existing) != projects.fingerprint(entry):
            self.restart_notes = self._restart_items(name)
        else:
            self.restart_notes = []
        return name, [], sha

    # ---------------------------------------------------------- project settings changed under items in progress
    restart_notes: list[str] = []     # what the last save_project_info did to items in progress (for the page)

    @staticmethod
    def _docs_commit(existing: dict[str, Any] | None, sha: str) -> str:
        """docs.commit: the commit that last added documents (part of the fingerprint, so new SRS / SAD content under
        the same file name counts as a change); kept as it was when nothing was committed."""
        return sha[:12] if sha else ((existing or {}).get("docs") or {}).get("commit") or ""

    def _started_items(self, project: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """(items in progress, paused items) of a project. Queued items that never started are in neither: they
        will use the new settings anyway."""
        from orchestrator.machine import PAUSED, QUEUED, TERMINAL
        busy, paused = [], []
        for r in self.store().all():
            if r["project"] != project or r["status"] in TERMINAL:
                continue
            if r["status"] == PAUSED:
                paused.append(r)
            elif r["status"] != QUEUED or r.get("resume_to"):
                busy.append(r)
        return busy, paused

    def restart_preview(self, entry: dict[str, Any], docs_committed: bool = False) -> dict[str, list[str]]:
        """What saving `entry` on the 项目信息 page would do to the project's items: {"restart": in progress, start
        over now; "paused": start over when continued}. Empty when only 编译与模块 changed (or nothing)."""
        name = projects.safe_name(entry.get("name") or Path(entry["repo"]).name)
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
               attachments: list[tuple[str, bytes]] | None = None) -> tuple[str | None, reqsheet.Check]:
        """Create one requirement or bug and start the pipeline. Returns (REQ-/BUG- id or None, check)."""
        fields = self.fields(kind)
        check = reqsheet.validate(values, fields, self.existing_ids(kind), kind)
        check.errors = self.project_problems(project) + check.errors + Store.check_attachments(attachments or [])
        if check.errors:
            return None, check
        req = self.store().create(project=project, attachments=attachments or [],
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

    def import_rows(self, rows: list[dict[str, str]], project: str,
                    kind: str = "requirement") -> tuple[list[str], list[str]]:
        """Create several requirements or bugs in sheet order, then start the pipeline once."""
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
            req = store.create(project=project, **reqsheet.to_requirement(values, fields, kind=kind))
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


# ------------------------------------------------------------------ pages

def register_pages(backend: Backend) -> None:
    from nicegui import app, run, ui

    @app.get(launcher.PING_PATH)
    def ping() -> str:                          # lets `open` know the server is up
        return launcher.PING_TEXT

    def frame(title: str) -> None:
        ui.page_title(f"{title} · 研发工作台")
        # compact drop zone: header only, no empty file list underneath; dashed border shows it accepts drops
        ui.add_css(".drop-zone .q-uploader__list{display:none} .drop-zone{border:2px dashed #94a3b8}"
                   ".drop-zone .q-uploader__subtitle{display:none}")
        with ui.header().classes("items-center gap-6 bg-slate-800"):
            ui.label("研发工作台").classes("text-lg font-bold")
            for text, target in (("研发列表", "/"), ("录入", "/new"), ("上传表格", "/upload"), ("项目信息", "/project")):
                ui.link(text, target).classes("text-white no-underline")

    def project_picker() -> Any:
        """Select among the registered projects; choosing / registering a project is done on the 项目信息 page."""
        choices = backend.project_choices()
        with ui.row().classes("w-full items-end gap-2 no-wrap"):
            sel = ui.select(choices, label="工程（开发和验证都在该工程里进行）",
                            value=backend.default_project()).classes("grow min-w-0")      # the last one used
            ui.button("项目信息", icon="folder_open",
                      on_click=lambda: ui.navigate.to(f"/project?name={sel.value}" if sel.value else "/project")
                      ).props("outline")
        unsaved = backend.unsaved_repo()
        if unsaved:            # recognised on the 项目信息 page, but "保存项目信息" was never clicked (step 8 feedback)
            with ui.row().classes("w-full items-center gap-2 p-2 rounded bg-amber-50 text-amber-900"):
                ui.icon("warning")
                ui.label(f"项目信息页识别的 {unsaved} 还没有保存登记，所以这里选不到它。").classes("grow")
                ui.button("去保存", on_click=lambda: ui.navigate.to("/project")).props("flat dense no-caps")
        elif not choices:
            ui.label("还没有登记任何工程：请先到“项目信息”页选择工程目录。").classes("text-orange-700")
        return sel

    @contextmanager
    def card(title: str, icon: str):
        with ui.card().classes("w-full gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon(icon).classes("text-xl text-slate-600")
                ui.label(title).classes("text-base font-bold")
            yield

    def stall_banner() -> None:
        """A red bar when items wait but the background loop is not running, with a button to start it again.
        Refreshes itself, so it disappears once the loop has picked the work up."""
        @ui.refreshable
        def bar() -> None:
            why = backend.pipeline_stall()
            if not why:
                return
            with ui.row().classes("w-full items-center gap-3 p-3 rounded bg-red-50 text-red-800"):
                ui.icon("error").classes("text-xl")
                ui.label(why + "点「启动后台处理」重新启动它。").classes("grow whitespace-pre-wrap")

                def resume() -> None:
                    ui.notify(backend.resume_pipeline(), type="positive", multi_line=True)
                    bar.refresh()
                ui.button("启动后台处理", icon="restart_alt", on_click=resume).props("color=negative")
        bar()
        ui.timer(5.0, bar.refresh)

    def error_box(text: str) -> None:
        with ui.row().classes("w-full items-start no-wrap gap-2 p-3 rounded bg-red-50 text-red-800"):
            ui.icon("error").classes("text-xl")
            ui.label(text).classes("whitespace-pre-wrap")

    async def native_pick(fn: Any, *args: Any) -> str | None:
        """Run a native dialog in a worker thread; None when unavailable, busy or cancelled."""
        if not folder_picker.available():
            ui.notify("本机无法弹出选择框，请直接填写路径", type="warning")
            return None
        chosen = await run.io_bound(fn, *args)
        if chosen == folder_picker.BUSY:
            ui.notify("选择框已经打开了，请在那个窗口里选择（可能被其他窗口挡住）", type="warning")
            return None
        return chosen or None

    @ui.page("/project")
    def project_page(name: str = "") -> None:
        frame("项目信息")
        st: dict[str, Any] = {"view": None, "uploads": {}, "w": {}}
        with ui.column().classes("w-full max-w-5xl mx-auto p-4 gap-3"):
            ui.label("已登记的工程").classes("text-lg font-bold")
            columns = [{"name": "name", "label": "工程", "field": "name", "align": "left"},
                       {"name": "repo", "label": "仓库", "field": "repo", "align": "left",
                        "style": "white-space: normal; word-break: break-all; min-width: 240px"},
                       {"name": "branch", "label": "开发分支", "field": "branch", "align": "left"},
                       {"name": "source", "label": "来源", "field": "source", "align": "left"},
                       {"name": "status", "label": "状态", "field": "status", "align": "left",
                        "style": "white-space: normal; min-width: 220px"}]
            table = ui.table(columns=columns, rows=backend.project_rows(), row_key="name").classes("w-full")
            table.on("rowClick", lambda e: show_registered(e.args[1]["repo"]))
            ui.label("点一行查看或修改；登记新工程请在下面选择目录。").classes("text-gray-600 text-sm")
            ui.separator()
            ui.label("选择工程目录").classes("text-lg font-bold")
            ui.label("选任意目录即可，不必是 git 仓库本身：会在它所在的仓库、或它下面 3 层子目录里查找 git 仓库，"
                     "并识别需求文档、架构文档、编译方式和模块目录。").classes("text-gray-600")
            with ui.row().classes("w-full items-end gap-2 no-wrap"):
                last = "" if name else backend.ui_state().get("last_folder", "")     # remembered from last time
                path = ui.input("目录", value=last, placeholder=r"例如 D:\work").classes("grow min-w-0")
                path.on("keydown.enter", lambda: do_scan())
                ui.button("选择目录…", icon="folder_open", on_click=lambda: choose_dir())
                ui.button("识别", icon="search", on_click=lambda: do_scan()).props("outline")
            msg = ui.column().classes("w-full")
            detail = ui.column().classes("w-full gap-3")

        async def choose_dir() -> None:
            chosen = await native_pick(folder_picker.pick_folder, "选择工程目录",
                                       path.value or backend.ui_state().get("last_folder") or None)
            if chosen:
                path.value = chosen
                do_scan()

        def do_scan() -> None:
            msg.clear()
            detail.clear()
            st["view"] = None
            s = backend.scan_folder(path.value or "")
            if path.value and Path(path.value.strip().strip('"')).is_dir():
                backend.set_ui_state(last_folder=path.value.strip().strip('"'))
            with msg:
                if s["fatal"]:
                    error_box(s["fatal"])
                    ui.notify("没有找到可用的 git 仓库，请重新选择", type="negative")
                    return
                if s["note"]:
                    ui.label("ℹ " + s["note"]).classes("text-blue-800")
                if len(s["repos"]) > 1:
                    ui.radio(s["repos"], value=s["repos"][0], on_change=lambda e: open_repo(e.value))
            open_repo(s["repos"][0])

        def show_registered(repo: str) -> None:
            path.value = repo
            msg.clear()
            open_repo(repo)

        def open_repo(repo: str, target: str | None = None) -> None:
            st["uploads"] = {}
            st["view"] = backend.project_view(repo, target)
            backend.remember_view(st["view"])
            render()

        def roots_list() -> list[str]:
            return [r.strip() for r in (st["w"]["roots"].value or "").split(",") if r.strip()]

        def render() -> None:
            v, w = st["view"], {}
            st["w"] = w
            detail.clear()
            with detail:
                if v["fatal"]:
                    error_box(v["fatal"])
                    return
                if v["registered"]:
                    ui.label(f"该仓库已登记为工程 {v['registered']}" +
                             ("。它写在 projects.yaml 里，页面只展示、不修改，请直接编辑该文件。" if v["readonly"]
                              else "，可以在下面修改后保存。")).classes("text-blue-800")
                else:                       # recognising is not registering: say so where it cannot be missed
                    with ui.row().classes("w-full items-center gap-3 p-3 rounded bg-amber-50 text-amber-900"):
                        ui.icon("info").classes("text-xl")
                        ui.label("这个工程还没有登记。检查下面识别出的信息（可以修改），然后点「保存项目信息」，"
                                 "保存后才能在录入、上传页选择它。").classes("grow")
                        ui.button("保存项目信息", icon="save", on_click=lambda: save()).props("color=positive")
                with card("Git 仓库", "account_tree"):
                    ui.label(f"仓库：{v['repo']}")
                    ui.label("当前检出：" + (v["current_branch"] or "（游离 HEAD）")
                             + (f"，有 {v['dirty']} 个未提交的文件（不影响工作流，工作流在单独的 worktree 里开发）"
                                if v["dirty"] else "，工作区干净")).classes("text-gray-700")
                    if v["remote"]:
                        ui.label(f"远程 origin：{v['remote']}").classes("text-gray-700")
                    w["branch"] = ui.select(v["branches"], value=v["target_branch"], label="开发分支（需求在它上面开发，完成后合入它）",
                                            on_change=lambda e: change_branch(e.value)).classes("w-full")
                    w["last"] = ui.label(f"开发分支最新提交：{v['last_commit']}").classes("text-gray-600 text-sm")
                    w["name"] = ui.input("工程名", value=v["name"]).classes("w-full")
                    if v["registered"]:
                        w["name"].props("readonly hint='已登记的工程不能改名（已有需求在用这个名字）'")
                st["docs_box"] = ui.column().classes("w-full gap-3")
                render_docs()
                with card("编译与模块", "build"):
                    ui.label("这一栏随时可以改：进行中或已暂停的条目不会因此从头开始，后续编译和单元验证直接用新设置。"
                             ).classes("text-gray-600 text-sm")
                    w["build"] = ui.input("编译命令（可选）", value=v["build"]["command"]).classes("w-full").props(
                        "hint='不填时，开发完成后由「编译适配」步骤按下面的参考脚本和说明写出编译脚本，编译通过后自动填到这里'")
                    adapted = v["build"].get("adapted") or {}
                    if adapted:
                        ui.label(f"ℹ 当前编译命令由编译适配生成（{adapted.get('by', '')}，"
                                 f"{str(adapted.get('at', ''))[:16].replace('T', ' ')}）：{adapted.get('summary', '')}"
                                 ).classes("text-gray-700 text-sm")
                    w["clean"] = ui.input("清理命令（可选，编译门禁先执行它，保证全量编译）",
                                          value=v["build"].get("clean_command", "")).classes("w-full")
                    if v.get("builds"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label("识别到的编译方式（点一下填入）：").classes("text-gray-700 text-sm")
                            for b in v["builds"]:
                                def use(_: Any = None, b: dict[str, str] = b) -> None:
                                    w["build"].value, w["clean"].value = b["command"], b["clean_command"]
                                ui.button(b["label"], on_click=use).props("dense flat no-caps color=primary")
                        for b in v["builds"]:
                            if b["note"]:
                                ui.label(f"⚠ {b['label']}：{b['note']}").classes("text-orange-700 text-sm")
                    else:
                        ui.label("ℹ 开发分支里没找到 Makefile / IAR / Keil / CMake 工程文件；可以手动填写，"
                                 "或留空由编译适配步骤确定。").classes("text-gray-600 text-sm")
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        w["ref"] = ui.input("参考编译脚本 / 程序（可选，可以在仓库外）",
                                            value=v["build"].get("reference", "")).classes("grow").props(
                            "hint='编译适配会读它（以及它调用的脚本），写出能在需求 worktree 里编译的脚本；原文件不会被改动'")

                        async def pick_ref() -> None:
                            chosen = await native_pick(folder_picker.pick_file, "选择参考编译脚本 / 程序", v["repo"],
                                                       (("脚本 / 程序", "*.bat *.cmd *.ps1 *.sh *.py *.exe"), ("所有文件", "*.*")))
                            if chosen:
                                w["ref"].value = chosen
                        ui.button("选择文件…", icon="attach_file", on_click=pick_ref).props("outline")
                    w["build_notes"] = ui.textarea("编译说明（可选）", value=v["build"].get("notes", "")).classes(
                        "w-full").props("autogrow hint='例如：只编 APP、用 Debug 配置。编译不通过时在这里补充，再恢复到「编译适配」'")
                    w["roots"] = ui.input("模块根目录 *（逗号分隔；根目录下每个文件夹是一个模块）",
                                          value=", ".join(v["module_roots"])).classes("w-full")
                    mods = ui.label().classes("text-gray-600 text-sm")

                    def show_mods(*_: Any) -> None:
                        found = projects.modules_under(v["repo"], w["branch"].value, roots_list())
                        mods.text = ("开发分支里识别到的模块：" + "、".join(m.split("/")[-1] for m in found)) if found \
                            else "⚠ 开发分支里，模块根目录下没有子文件夹"
                    w["roots"].on_value_change(show_mods)
                    st["show_mods"] = show_mods
                    show_mods()
                    w["swdd"] = ui.input("SWDD 目录（单元验证时写入，没有会自动新建）", value=v["swdd_dir"]).classes("w-full")
                    w["wt"] = ui.input("worktree 根目录（每个需求一个工作目录）", value=v["worktree_root"]).classes("w-full")
                st["problems_box"] = ui.column().classes("w-full")
                with ui.row().classes("gap-2"):
                    save_btn = ui.button("保存项目信息", icon="save", on_click=lambda: save()).props("color=positive")
                    if v["readonly"]:
                        save_btn.disable()
                    if v["registered"]:
                        ui.button("去录入", icon="edit_note", on_click=lambda: ui.navigate.to("/new")).props("flat")

        def render_docs() -> None:
            v, box = st["view"], st["docs_box"]
            box.clear()
            with box:
                for kind, d in v["docs"].items():
                    doc_card(kind, d)

        def doc_card(kind: str, d: dict[str, Any]) -> None:
            v = st["view"]
            uploads: dict[str, bytes] = st["uploads"]

            def option_label(p: str) -> str:
                word = p.lower().endswith(".docx")
                if word:
                    return f"{p}（Word 版，保存时转换成 {docconv.md_path_for(p)}）"
                if p in uploads:
                    return f"{p}（新加入，保存时提交到开发分支）"
                hit = next((c for c in d["candidates"] if c["path"] == p), None)
                return p if hit and hit["in_branch"] else f"{p}（开发分支里没有，保存时提交）"

            with card(d["label"] + "（可选）", "description"):
                opts = {c["path"]: option_label(c["path"]) for c in d["candidates"]}
                sel = ui.select(opts, value=d["value"] or None, label="使用的文件（相对仓库根目录；Markdown 或 Word）",
                                clearable=True).classes("w-full")
                status = ui.label()

                def update_status(*_: Any) -> None:
                    p = sel.value or ""
                    text, color = doc_status_text(projects.doc_state(v["repo"], st["w"]["branch"].value, p, uploads), p)
                    status.text = text
                    status.classes(replace=color)
                sel.on_value_change(update_status)
                st["w"][f"doc_{kind}"] = sel
                update_status()

                def add_doc(filename: str, data: bytes | None, source: str | None) -> None:
                    if not filename.lower().endswith(projects.DOC_EXTS):
                        ui.notify("只支持 Markdown（.md）或 Word（.docx）文件；旧版 .doc 请先另存为 .docx",
                                  type="negative", multi_line=True)
                        return
                    others = [st["w"][f"doc_{k}"].value for k in v["docs"] if k != kind and st["w"].get(f"doc_{k}")]
                    rel = projects.doc_target(v["repo"], filename, source, [o for o in others if o])
                    if data is not None:
                        uploads[rel] = data
                        branch = st["w"]["branch"].value
                        if gitops.exists_in(v["repo"], branch, rel):
                            ui.notify(f"开发分支里已经有 {rel}，保存时会用新文件覆盖（旧版本仍在 git 历史里）",
                                      type="warning", multi_line=True)
                    opts[rel] = option_label(rel)
                    sel.set_options(opts, value=rel)
                    update_status()

                async def pick_doc() -> None:
                    start = v["repo"] + "/docs" if Path(v["repo"], "docs").is_dir() else v["repo"]
                    chosen = await native_pick(folder_picker.pick_file, f"选择 {d['label']}（.md / .docx）", start,
                                               (("Markdown / Word", "*.md *.docx"), ("所有文件", "*.*")))
                    if chosen:
                        inside = projects.relative_in(v["repo"], chosen)
                        add_doc(Path(chosen).name, None if inside else Path(chosen).read_bytes(), chosen)

                async def on_upload(e: Any) -> None:
                    add_doc(e.file.name, await e.file.read(), None)
                    up.reset()

                if v["readonly"]:
                    return
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    ui.button("选择文件…", icon="attach_file", on_click=pick_doc).props("outline")
                    up = ui.upload(label=f"或把 {kind.upper()} 文件（.md / .docx）拖到这里（也可点右侧 +）", auto_upload=True,
                                   on_upload=on_upload).props("accept=.md,.docx flat bordered color=grey-2 text-color=grey-9"
                                                              ).classes("grow drop-zone")

        def change_branch(branch: str) -> None:
            v = st["view"]
            current = {k: (st["w"][f"doc_{k}"].value or "") for k in v["docs"] if st["w"].get(f"doc_{k}")}
            v["target_branch"] = branch
            v["docs"] = projects.doc_info(v["repo"], branch, current)
            st["w"]["last"].text = f"开发分支最新提交：{projects.last_commit(v['repo'], branch)}"
            render_docs()
            st["show_mods"]()

        def gather() -> dict[str, Any]:
            v, w = st["view"], st["w"]
            return {"name": w["name"].value, "repo": v["repo"], "target_branch": w["branch"].value,
                    "worktree_root": (w["wt"].value or "").strip(),
                    "build": {"command": (w["build"].value or "").strip(), "clean_command": (w["clean"].value or "").strip(),
                              "timeout_s": v["build"].get("timeout_s", 300),
                              "reference": (w["ref"].value or "").strip().strip('"'),
                              "notes": (w["build_notes"].value or "").strip(),
                              # where the command came from, while it is still the adapted one
                              **({"adapted": v["build"]["adapted"]} if v["build"].get("adapted") and
                                 (w["build"].value or "").strip() == v["build"].get("command") else {})},
                    "docs": {"srs": w["doc_srs"].value or "", "sad": w["doc_sad"].value or "",
                             "swdd_dir": (w["swdd"].value or "").strip()},
                    "module_roots": roots_list(),
                    "unit_test": v.get("unit_test") or {"root": "unit_test", "deliverables": False}}

        def show_problems(problems: list[str]) -> None:
            box = st["problems_box"]
            box.clear()
            with box:
                for p in problems:
                    ui.label(f"✖ {p}").classes("text-red-700")

        def save() -> None:
            entry = gather()
            try:
                converted, files = backend.doc_files(entry, st["uploads"])
            except docconv.ConversionError as e:
                show_problems([str(e)])
                return
            problems = projects.validate_project(converted, pending=set(files))
            show_problems(problems)
            if problems:
                ui.notify("还不能保存，请先处理红色的问题", type="negative")
                return
            impact = backend.restart_preview(converted, bool(files))
            if not files and not impact["restart"] and not impact["paused"]:
                do_save(entry)
                return
            with ui.dialog() as dlg, ui.card().classes("max-w-3xl"):
                if files:
                    ui.label(f"保存时会把下面的文件提交到开发分支 {entry['target_branch']}：").classes("font-bold")
                    media = [f for f in files if not f.lower().endswith(".md")]
                    for kind in projects.DOC_KINDS:
                        src = converted["docs"].get(f"{kind}_source")
                        if src:
                            ui.label(f"• {converted['docs'][kind]}（由 Word 版 {Path(src).name} 转换）")
                    for f in files:
                        if f.lower().endswith(".md") and f not in [converted["docs"].get(k) for k in projects.DOC_KINDS
                                                                   if converted["docs"].get(f"{k}_source")]:
                            ui.label(f"• {f}")
                    if media:
                        ui.label(f"• 文档里的 {len(media)} 张图片（{Path(media[0]).parent.parent.as_posix()}/）")
                    ui.label("只提交这些文件，不动工作区里的其他改动。工作流在开发分支上建 worktree，"
                             "文档必须在开发分支里才能被用到。").classes("text-gray-600 text-sm")
                if impact["restart"]:
                    ui.label("保存后，下面进行中的条目会从头开始（已做的方案、代码作废，按新设置重新做）：").classes(
                        "font-bold text-orange-800")
                    for line in impact["restart"]:
                        ui.label(f"• {line}")
                if impact["paused"]:
                    ui.label("下面已暂停的条目，点「继续」时会从头开始：").classes("font-bold text-orange-800")
                    for line in impact["paused"]:
                        ui.label(f"• {line}")
                if impact["restart"] or impact["paused"]:
                    ui.label("只改「编译与模块」这一栏不会让条目重新开始；仓库、开发分支、SRS/SAD 改了才会。").classes(
                        "text-gray-600 text-sm")
                with ui.row():
                    ui.button("提交并保存" if files else "保存", on_click=lambda: (dlg.close(), do_save(entry))
                              ).props("color=positive")
                    ui.button("取消", on_click=dlg.close).props("flat")
            dlg.open()

        def do_save(entry: dict[str, Any]) -> None:
            saved, problems, sha = backend.save_project_info(entry, st["uploads"])
            show_problems(problems)
            if problems:
                ui.notify("保存失败：" + "；".join(problems), type="negative", multi_line=True)
                return
            table.update_rows(backend.project_rows())
            ui.notify(f"已保存工程 {saved}" + (f"，文档已提交到 {entry['target_branch']}（{sha[:8]}）" if sha else "")
                      + ("；" + "；".join(backend.restart_notes) if backend.restart_notes else ""),
                      type="positive", multi_line=bool(backend.restart_notes))
            open_repo(entry["repo"])

        if name:
            entry = backend.cfg()["projects"].get(name)
            if entry and entry.get("repo"):
                show_registered(entry["repo"])
        elif path.value:            # the remembered folder: show what it is (registered or not) right away
            do_scan()

    def field_widgets(fields: list[dict[str, Any]]) -> dict[str, Any]:
        """Form widgets for text / textarea / select fields (attachments are handled by attachment_box)."""
        widgets: dict[str, Any] = {}
        grid = ui.grid().classes("w-full grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-1")
        fields = [f for f in fields if f["type"] != "attachments"]
        for f in fields:
            label = f["label"] + (" *" if f.get("required") else "")
            if f["type"] == "select":
                # with_input + add-unique: values outside the (draft) option list can still be typed in
                w = ui.select(f.get("options", []), label=label, value=f.get("default"),
                              with_input=True, new_value_mode="add-unique", clearable=True)
            elif f["type"] == "textarea":       # the hint is shown below the field, not as a placeholder
                w = ui.textarea(label).props("autogrow")   # (a placeholder looked like an entered value)
            else:
                w = ui.input(label)
            w.classes("w-full" + (" md:col-span-2" if f["type"] == "textarea" or f["key"] == "source_req_id" else ""))
            if f.get("hint"):                   # set the prop value directly: a hint with quotes broke props("hint=...")
                w._props["hint"] = str(f["hint"])
            w.move(grid)
            widgets[f["key"]] = w

        def refresh_visibility(*_: Any) -> None:
            values = {k: (w.value or "") for k, w in widgets.items()}
            for f in fields:
                widgets[f["key"]].set_visibility(reqsheet.visible(f, values))
        for f in fields:
            for dep in (f.get("show_if") or {}):
                widgets[dep].on_value_change(refresh_visibility)
        refresh_visibility()
        return widgets

    def attachment_box(f: dict[str, Any]) -> list[tuple[str, bytes]]:
        """Attachments field: drop / pick several files, or paste images anywhere on the page (Ctrl+V).
        Pasted files are handed to the same uploader (HTTP upload, no websocket size limit)."""
        files: list[tuple[str, bytes]] = []
        ui.label(f["label"]).classes("text-base font-bold mt-2")
        if f.get("hint"):
            ui.label(f["hint"]).classes("text-gray-600 text-sm")

        @ui.refreshable
        def listing() -> None:
            for i, (name, data) in enumerate(files):
                with ui.row().classes("items-center gap-3 w-full"):
                    if Path(name).suffix.lower() in IMAGE_EXTS:
                        ui.image(f"data:image/{Path(name).suffix[1:]};base64,{base64.b64encode(data).decode()}"
                                 ).classes("w-24 h-16 object-contain border rounded")
                    else:
                        ui.icon("description").classes("text-3xl text-slate-500")
                    ui.label(f"{name}（{len(data) // 1024 + 1} KB）").classes("grow")
                    ui.button(icon="delete", on_click=lambda _=None, i=i: (files.pop(i), listing.refresh())
                              ).props("flat dense color=negative")

        async def on_upload(e: Any) -> None:
            if len(files) >= MAX_ATTACHMENTS:
                ui.notify(f"附件最多 {MAX_ATTACHMENTS} 个", type="warning")
                return
            files.append((e.file.name, await e.file.read()))
            listing.refresh()

        up = ui.upload(label="把文件拖到这里，点右侧 + 选择，或直接在页面上粘贴截图（Ctrl+V）", multiple=True, auto_upload=True,
                       max_file_size=MAX_ATTACHMENT_BYTES, on_upload=on_upload,
                       on_rejected=lambda: ui.notify(f"有文件超过 {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB，未加入", type="warning")
                       ).props("flat bordered color=grey-2 text-color=grey-9").classes("w-full drop-zone")
        ui.add_body_html("<script>document.addEventListener('paste', (ev) => {"
                         " const files = ev.clipboardData && ev.clipboardData.files; if (!files || !files.length) return;"
                         f" const up = getElement({up.id}); if (!up) return;"
                         " const t = new Date().toTimeString().slice(0, 8).replaceAll(':', '');"
                         " const named = Array.from(files).map((f, i) => (f.name && f.name !== 'image.png') ? f :"
                         "   new File([f], '截图-' + t + (i ? '-' + i : '') + '.' + ((f.type.split('/')[1]) || 'png'), {type: f.type}));"
                         " up.$refs.qRef.addFiles(named); ev.preventDefault(); });</script>")
        listing()
        return files

    @app.get("/attachments/{rid}/{name}")
    def attachment(rid: str, name: str):                    # only files inside attachments/<id>/ are served
        from fastapi.responses import FileResponse, PlainTextResponse
        path = backend.store().attachment_path(f"{rid}/{name}")
        return FileResponse(path) if path else PlainTextResponse("not found", status_code=404)

    @ui.page("/")
    def index() -> None:
        frame("研发列表")
        columns = [{"name": "id", "label": "编号", "field": "id", "sortable": True, "align": "left"},
                   {"name": "kind", "label": "类型", "field": "kind", "align": "left"},
                   {"name": "source_req_id", "label": "需求/问题ID", "field": "source_req_id", "align": "left"},
                   {"name": "title", "label": "标题", "field": "title", "align": "left"},
                   {"name": "project", "label": "工程", "field": "project", "align": "left"},
                   {"name": "status", "label": "状态", "field": "status", "align": "left"},
                   {"name": "fails", "label": "失败计数", "field": "fails", "align": "left"},
                   {"name": "updated", "label": "更新时间", "field": "updated", "align": "left"}]
        with ui.column().classes("w-full p-4"):
            ui.label("需求和问题按提交顺序逐个处理；待审核、需要人工处理的会高亮。审核请在 Claude Code 里用 req-pipeline skill 操作。"
                     ).classes("text-gray-600")
            stall_banner()
            table = ui.table(columns=columns, rows=backend.requirements(), row_key="id").classes("w-full")
            table.add_slot("body-cell-status", r'''
                <q-td :props="props">
                  <q-badge :color="{pending_approval:'orange', blocked:'red', done:'green', push_pending:'amber', rejected:'grey', paused:'purple', cancelled:'grey-6'}[props.row.raw_status] || 'blue'">
                    {{ props.value }}</q-badge>
                </q-td>''')
            table.add_slot("body-cell-kind", r'''
                <q-td :props="props">
                  <q-badge outline :color="props.row.raw_kind === 'bug' ? 'deep-orange' : 'teal'">{{ props.value }}</q-badge>
                </q-td>''')
            table.on("rowClick", lambda e: ui.navigate.to(f"/req/{e.args[1]['id']}"))
            ui.timer(5.0, lambda: table.update_rows(backend.requirements()))

    @ui.page("/new")
    def new_page(kind: str = "requirement") -> None:
        kind = kind if kind in KIND_LABEL else "requirement"
        frame(f"录入{KIND_LABEL[kind]}")
        fields = backend.fields(kind)
        with ui.column().classes("w-full max-w-4xl mx-auto p-4 gap-2"):
            with ui.row().classes("items-center gap-3"):
                ui.label("录入类型：").classes("text-base")
                ui.toggle({"requirement": "需求", "bug": "问题"}, value=kind,
                          on_change=lambda e: ui.navigate.to(f"/new?kind={e.value}")).props("no-caps")
                ui.label("需求：新功能开发；问题：缺陷修复（先分析根因，不涉及需求/架构变更时不更新 SRS/SAD）"
                         ).classes("text-gray-600 text-sm")
            sel = project_picker()
            title = ui.input("标题（可选，默认取" + ("问题现象" if kind == "bug" else "描述") + "的第一句）").classes("w-full")
            widgets = field_widgets(fields)
            files: list[tuple[str, bytes]] = []
            for f in fields:
                if f["type"] == "attachments":
                    files = attachment_box(f)

            def submit() -> None:
                values = {k: str(w.value or "") for k, w in widgets.items() if w.visible}
                rid, check = backend.submit(values, sel.value, title.value or "", kind, list(files))
                if not rid:
                    ui.notify("不能提交：" + "；".join(check.errors), type="negative", multi_line=True)
                    return
                ui.notify(f"已提交 {rid}，工作流已触发", type="positive")
                for w in check.warnings[:-1]:
                    ui.notify(w, type="warning")
                ui.navigate.to(f"/req/{rid}")
            ui.button("提交并触发工作流", on_click=submit).props("color=primary size=lg")

    @ui.page("/upload")
    def upload_page(kind: str = "requirement") -> None:
        kind = kind if kind in KIND_LABEL else "requirement"
        label = KIND_LABEL[kind]
        frame(f"上传{label}表")
        state: dict[str, Any] = {"rows": []}
        with ui.column().classes("w-full p-4 gap-2"):
            with ui.row().classes("items-center gap-3"):
                ui.label("表格类型：").classes("text-base")
                ui.toggle({"requirement": "需求表", "bug": "问题表"}, value=kind,
                          on_change=lambda e: ui.navigate.to(f"/upload?kind={e.value}")).props("no-caps")
                ui.button(f"下载{label}表模板", icon="download",
                          on_click=lambda: ui.download.content(backend.template(kind), f"{label}表模板.xlsx")
                          ).props("flat no-caps")
            sel = project_picker()
            ui.label(f"上传 .xlsx {label}表：按表头识别列（列的顺序不限），示例行默认不导入；解析后先预览，勾选要导入的行再提交。"
                     + ("表格导入不含附件，需要截图、日志等附件的问题请在“录入”页提交。" if kind == "bug" else "")
                     ).classes("text-gray-700")

            async def on_upload(e: Any) -> None:
                data = await e.file.read()
                rows, sheet_problems = backend.parse_upload(data, e.file.name, kind)
                state["rows"] = rows
                problems_box.clear()
                with problems_box:
                    for p in sheet_problems:
                        ui.label(f"⚠ {p}").classes("text-orange-700")
                table.rows = [{"row": r.row, "source_req_id": r.values.get("source_req_id", ""),
                               "type": r.values.get("severity" if kind == "bug" else "type", ""),
                               "description": r.values.get("description", "")[:60],
                               "criteria": len(reqsheet.criteria_lines(r.values.get("verification_criteria", "")))
                               or ("自动生成" if kind == "bug" else 0),
                               "check": "；".join(["✖ " + x for x in r.check.errors] + ["⚠ " + x for x in r.check.warnings]) or "✔"}
                              for r in rows]
                table.selected = [t for t, r in zip(table.rows, rows) if not r.check.errors and not r.example]
                table.update()
                ui.notify(f"解析出 {len(rows)} 行，已勾选 {len(table.selected)} 行", type="info")

            ui.upload(label="选择或拖入 .xlsx 文件", auto_upload=True, on_upload=on_upload).props("accept=.xlsx,.xls").classes("w-full max-w-xl")
            problems_box = ui.column()
            columns = [{"name": "row", "label": "行", "field": "row"},
                       {"name": "source_req_id", "label": reqsheet.ID_LABEL[kind], "field": "source_req_id", "align": "left"},
                       {"name": "type", "label": "严重程度" if kind == "bug" else "类型", "field": "type", "align": "left"},
                       {"name": "description", "label": "问题现象" if kind == "bug" else "描述", "field": "description", "align": "left",
                        "style": "white-space: normal; min-width: 200px"},
                       {"name": "criteria", "label": "验证准则", "field": "criteria"},
                       {"name": "check", "label": "校验", "field": "check", "align": "left",
                        "style": "white-space: normal; min-width: 260px"}]
            table = ui.table(columns=columns, rows=[], row_key="row", selection="multiple").classes("w-full")


            def do_import() -> None:
                chosen = {t["row"] for t in table.selected}
                rows = [r.values for r in state["rows"] if r.row in chosen]
                if not rows:
                    ui.notify("没有勾选任何行", type="warning")
                    return
                created, messages = backend.import_rows(rows, sel.value, kind)
                if not created:
                    ui.notify(f"没有导入任何{label}：" + "；".join(messages), type="negative", multi_line=True)
                    return
                ui.notify(f"已导入 {len(created)} 条：{', '.join(created)}，工作流已触发（按顺序处理）", type="positive")
                for m in messages[:-1]:
                    ui.notify(m, type="warning", multi_line=True)
                ui.navigate.to("/")
            ui.button("导入勾选的行并触发工作流", on_click=do_import).props("color=primary size=lg")

    @ui.page("/req/{rid}")
    def detail_page(rid: str) -> None:
        frame(rid)
        dialogs = ui.element("div")          # outside the refreshing body: an open dialog survives the 5 s refresh

        def act(action: str) -> None:
            from orchestrator.machine import ActionError
            try:
                msg = backend.control(rid, action)
            except (ActionError, KeyError) as e:
                ui.notify(str(e), type="negative", multi_line=True)
            else:
                ui.notify(msg, type="positive", multi_line=True)
            body.refresh()

        def confirm(text: str, action: str, label: str, color: str = "primary") -> None:
            dialogs.clear()
            with dialogs, ui.dialog() as dlg, ui.card():
                ui.label(text).classes("whitespace-pre-wrap max-w-xl")
                with ui.row():
                    ui.button(label, on_click=lambda: (dlg.close(), act(action))).props(f"color={color}")
                    ui.button("返回", on_click=dlg.close).props("flat")
            dlg.open()

        def open_edit() -> None:
            req = backend.store().load(rid)
            kind = kind_of(req)
            fields = backend.fields(kind)
            title0, values = backend.edit_values(rid)
            dialogs.clear()
            with dialogs, ui.dialog().props("persistent") as dlg, ui.card().classes("w-[900px] max-w-full max-h-[90vh] overflow-auto"):
                ui.label(f"修改信息：{rid}").classes("text-lg font-bold")
                if req["status"] == "paused":
                    ui.label("保存修改后再点「继续」，会从头开始（和取消后重新提交的效果一样）。").classes("text-amber-800")
                with ui.row().classes("w-full items-end gap-3 no-wrap"):
                    proj = ui.select(backend.project_choices(), value=req["project"],
                                     label="工程（开发和验证都在该工程里进行）").classes("grow min-w-0")
                    branch = ui.select(backend.branch_choices(req["project"]), value=req.get("dev_branch") or "",
                                       label="开发分支（本条目）").classes("w-80")
                proj.on_value_change(lambda e: branch.set_options(backend.branch_choices(e.value), value=""))
                ui.label("分支列表是仓库里的本地分支；新分支请先在仓库里创建。工程本身的目录和默认开发分支在「项目信息」页修改。"
                         ).classes("text-gray-600 text-sm")
                title = ui.input("标题", value=title0).classes("w-full")
                widgets = field_widgets(fields)
                for k, w in widgets.items():
                    v = values.get(k)
                    if v:
                        if isinstance(w, ui.select) and v not in (w.options or []):
                            w.set_options(list(w.options or []) + [v])
                        w.value = v
                files: list[tuple[str, bytes]] = []
                if any(f["type"] == "attachments" for f in fields):
                    if req.get("attachments"):
                        ui.label("已有附件：" + "、".join(a["name"] for a in req["attachments"])).classes("text-gray-600")
                    files = attachment_box(next(f for f in fields if f["type"] == "attachments"))

                def save() -> None:
                    vals = {k: str(w.value or "") for k, w in widgets.items() if w.visible}
                    ok, msgs = backend.update_item(rid, vals, title.value or "", list(files),
                                                   project=proj.value, dev_branch=branch.value or "")
                    if not ok:
                        ui.notify("不能保存：" + "；".join(msgs), type="negative", multi_line=True)
                        return
                    dlg.close()
                    ui.notify("已保存修改", type="positive")
                    body.refresh()
                with ui.row():
                    ui.button("保存修改", icon="save", on_click=save).props("color=positive")
                    ui.button("放弃", on_click=dlg.close).props("flat")
            dlg.open()

        def control_bar(r: dict[str, Any]) -> None:
            """Pause / continue / cancel / edit. Locked while a pause or cancel is still being carried out."""
            status = r["status"]
            if status in ("done", "rejected", "cancelled"):
                return
            ctl = backend.pending_control(rid)
            with ui.row().classes("items-center gap-2"):
                if ctl:
                    ui.spinner(size="sm")
                    ui.label(f"正在{control.LABEL[ctl['action']]}，等待当前步骤停止…（完成前不能进行其他操作）"
                             ).classes("text-amber-800")
                buttons = []
                if status == "paused":
                    buttons.append(ui.button("修改信息", icon="edit", on_click=open_edit).props("outline"))
                    restart = backend.workflow().would_restart(r)
                    text = ("暂停期间修改过信息（这个条目的信息或工程设置），继续将**从头开始**：删除 worktree 和分支，"
                            "作废已有方案，从设计重新做。" if restart else
                            f"暂停期间没有修改信息，将从中断处（{STATUS_TEXT.get(r.get('paused_from') or '', r.get('paused_from') or '排队')}）继续，"
                            "这一步从头重做。").replace("**", "")
                    buttons.append(ui.button("继续", icon="play_arrow",
                                             on_click=lambda: confirm(text, "continue", "继续")).props("color=primary"))
                else:
                    if status == "new":
                        buttons.append(ui.button("修改信息", icon="edit", on_click=open_edit).props("outline"))
                    buttons.append(ui.button("暂停", icon="pause",
                                             on_click=lambda: act("pause")).props("outline color=primary"))
                buttons.append(ui.button("取消", icon="stop", on_click=lambda: confirm(
                    f"取消 {rid}：结束正在进行的工作，删除它的 worktree 和分支。取消后不能再继续。", "cancel",
                    "确认取消", "negative")).props("outline color=negative"))
                if ctl:
                    for b in buttons:
                        b.disable()

        @ui.refreshable
        def body() -> None:
            try:
                r = backend.store().load(rid)
            except KeyError:
                ui.label(f"没有这个需求或问题：{rid}")
                return
            kind = kind_of(r)
            fields = {f["key"]: f for f in backend.fields(kind)}
            with ui.row().classes("items-center gap-3"):
                ui.badge(KIND_LABEL[kind], color="deep-orange" if kind == "bug" else "teal").props("outline")
                ui.label(f"{r['id']}  {r['title']}").classes("text-xl font-bold")
            entry = backend.cfg()["projects"].get(r["project"]) or {}
            eff = projects.item_branch(r, entry)
            why = "本条目指定" if r.get("dev_branch") and not r.get("target_branch") else (
                "开发中" if r.get("target_branch") else "跟随工程设置")
            ui.label(f"状态：{STATUS_TEXT.get(r['status'], r['status'])}{'（未推送）' if r.get('push_pending') else ''}    工程：{r['project']}    开发分支：{eff}（{why}）"
                     + (f"    {reqsheet.ID_LABEL[kind]}：{r['source_req_id']}" if r.get("source_req_id") else "")
                     ).classes("text-base")
            if r.get("block_reason"):
                ui.label(f"blocked 原因：{r['block_reason']}").classes("text-red-700")
            control_bar(r)
            activity = backend.live_activity(rid)
            if activity:
                with ui.column().classes("w-full gap-0 p-2 rounded bg-slate-50 text-slate-700"):
                    ui.label("正在进行（agent 最近的动作，每 5 秒刷新；设计、编码、单元验证每步通常 5～30 分钟）"
                             ).classes("text-sm font-bold")
                    for line in activity:
                        ui.label(line).classes("text-sm font-mono")
            with ui.expansion("问题内容" if kind == "bug" else "需求内容", value=True).classes("w-full"):
                if kind == "bug":
                    ui.label(fields.get("description", {}).get("label", "问题现象")).classes("font-bold")
                ui.label(r["description"]).classes("whitespace-pre-wrap")
                attrs = r.get("attributes") or {}
                for k, v in attrs.items():
                    if fields.get(k, {}).get("type") == "textarea":
                        ui.label(fields[k]["label"]).classes("font-bold mt-2")
                        ui.label(v).classes("whitespace-pre-wrap")
                for i, c in enumerate(r["acceptance_criteria"], 1):
                    ui.label(f"验证准则 {i}：{c}")
                for k, v in attrs.items():
                    if fields.get(k, {}).get("type") != "textarea":
                        ui.label(f"{fields.get(k, {}).get('label', k)}：{v}").classes("text-gray-700")
            if r.get("attachments"):
                with ui.expansion(f"附件（{len(r['attachments'])}）", value=True).classes("w-full"):
                    with ui.row().classes("gap-4 flex-wrap"):
                        for a in r["attachments"]:
                            url = f"/attachments/{a['file']}"
                            with ui.column().classes("items-center gap-1"):
                                if Path(a["name"]).suffix.lower() in IMAGE_EXTS:
                                    with ui.link(target=url, new_tab=True):
                                        ui.image(url).classes("w-48 h-32 object-contain border rounded")
                                else:
                                    ui.icon("description").classes("text-5xl text-slate-500")
                                ui.link(a["name"], url, new_tab=True).classes("text-sm")
            if r["status"] == "pending_approval":
                with ui.expansion("审核摘要（请在 Claude Code 里用 req-pipeline skill 审核）", value=True).classes("w-full"):
                    ui.label("\n".join(review_lines(r))).classes("whitespace-pre-wrap")
            with ui.expansion("时间线", value=True).classes("w-full"):
                for h in reversed(r["history"]):
                    ui.label(f"{h['time'][5:19].replace('T', ' ')}  {h['actor']}  "
                             f"{STATUS_TEXT.get(h['from'] or '', h['from'] or '-')} → {STATUS_TEXT.get(h['to'], h['to'])}  {h['note'][:300]}")
        with ui.column().classes("w-full max-w-5xl mx-auto p-4 gap-2"):
            stall_banner()
            body()
        ui.timer(5.0, body.refresh)


def serve(home: Home, port: int = launcher.DEFAULT_PORT, open_window: bool = False) -> None:
    from nicegui import app, ui
    register_pages(Backend(home))
    if open_window:
        app.on_startup(lambda: launcher.open_app(port))
    ui.run(host="127.0.0.1", port=port, title="研发工作台", reload=False, show=False, language="zh-CN",
           show_welcome_message=False, favicon="📋")
