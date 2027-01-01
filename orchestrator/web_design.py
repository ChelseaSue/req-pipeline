"""设计板块 pages (UI v5 pages 19-27, without 28 关联到工程: the user commits the documents himself):
新建设计 (one tab per kind: inputs, 补充说明, 提交并入队 in one step), the task page (progress,
result, failure, with every document it wrote). The task list is the shared 任务列表 of every board
(web_pages.list_page); /design and the old 设计文档 page only lead there. 软件详细设计 (2026-12-19) picks
modules instead of documents and has one result per module.

The building blocks (frame, card, btn, ...) come from web_pages.register_pages, passed in as `w`."""
from __future__ import annotations

import os
import re
import subprocess
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from orchestrator import design as dz
from orchestrator import folder_picker, input_files, placing, projects, srs_update
from orchestrator import webdata as wd
from orchestrator import quota, web_inputs
from orchestrator.agents import reason_short

NONE = "none"                       # 都不用, among the candidates of a row
SOURCE_TONE = {"脚本匹配": "green", "手动选择": "blue", "工程引用": "green", "步骤传递": "blue", "上次使用": "blue"}


def hm(iso: str) -> str:
    try:
        t = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return "—"
    now = datetime.now(t.tzinfo)
    if t.date() == now.date():
        return t.strftime("%H:%M")
    if t.date() == (now - timedelta(days=1)).date():
        return "昨天 " + t.strftime("%H:%M")
    return t.strftime("%m-%d %H:%M")


def duration_text(seconds: float) -> str:
    """12 分钟, 1 小时 5 分, 不到 1 分钟."""
    m = int(seconds // 60)
    if m < 1:
        return "不到 1 分钟"
    return f"{m} 分钟" if m < 60 else f"{m // 60} 小时" + (f" {m % 60} 分" if m % 60 else "")


def step_clock(runs: Path, t: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """How the step a task is in goes (user request 2026-12-24: a long generation looked stuck): `elapsed` seconds
    since it began (its history), `idle` seconds since the agent's log last grew (None before its first action),
    `running` whether an agent process is there (its .pid file, removed when it ends)."""
    import time as time_
    now = time_.time() if now is None else now
    try:
        began = datetime.fromisoformat(t["history"][-1]["time"]).timestamp()
    except (KeyError, IndexError, TypeError, ValueError):
        began = now
    d = runs / t["id"]
    logs = [p.stat().st_mtime for p in d.glob("*.jsonl")] if d.is_dir() else []
    last = max((m for m in logs if m >= began - 1), default=None)
    return {"elapsed": max(0.0, now - began), "idle": None if last is None else max(0.0, now - last),
            "running": d.is_dir() and any(d.glob("*.pid"))}


def progress_text(t: dict[str, Any]) -> str:
    s = t["status"]
    res = t.get("results") or {}
    if s == "draft":
        probs = dz.problems_before_start(t)
        return f"{len(probs)} 项待处理" if probs else "已配置，未提交"
    if s == "queued":
        return "等待处理位置"
    if s == "gen_swdd":
        mods = dz.module_list(t)
        done = len(((res.get("swdd") or {}).get("modules") or {}))
        return f"模块 {min(done + 1, len(mods))}/{len(mods)} 生成中"
    if s in ("gen_srs", "gen_sad", "gen_trace"):
        what = ("SRS 已生成" if s == "gen_sad" and "srs" in res else "整理追溯关系中" if s == "gen_trace" else "生成中")
        try:
            since = datetime.now().astimezone() - datetime.fromisoformat(t["history"][-1]["time"])
            return f"{what} · 已用 {duration_text(since.total_seconds())}"
        except (KeyError, IndexError, TypeError, ValueError):
            return what
    if s == "export":
        return "校验与输出"
    rounds = len(t.get("feedback") or [])
    if s == "revise":
        return f"按第 {rounds} 轮意见修改中"
    if s == "review":
        return ("提交失败，见任务页" if t.get("accept_error") else "等待人工验收") + (f" · 已修改 {rounds} 轮" if rounds else "")
    if s == "done" and t["kind"] == "swdd":
        mods = list(((res.get("swdd") or {}).get("modules") or {}).values())
        word = bool(mods) and all(m.get("docx") for m in mods)
        trace = " + 追溯矩阵" if (res.get("swdd") or {}).get("trace") else ""
        return f"SWDD {len(mods)} 个模块{' + Word' if word else ''}{trace}"
    if s == "done" and dz.is_trace(t["kind"]):
        return "追溯矩阵" if (res.get(dz.TRACE_KINDS[t["kind"]]) or {}).get("trace") else "—"
    if s == "done":
        docs = [d for d in dz.docs_of(t["kind"]) if d in res]
        return " · ".join(f"{d.upper()}{' + Word' if res[d].get('docx') else ''}{' + 追溯矩阵' if res[d].get('trace') else ''}"
                          for d in docs) or "—"
    if s == "failed":
        return reason_short(t.get("fail_reason") or "", 24)
    if s == "paused":
        return quota.when(t.get("pause") or {})
    return "—"


def new_kind(t: dict[str, Any]) -> str:
    """The kind a new task made from `t` gets: its own, or for an old joint design (no longer offered) its SRS half."""
    return t["kind"] if t["kind"] in dz.CREATABLE + tuple(dz.TRACE_KINDS) else "srs"


def work_info(t: dict[str, Any]) -> list[tuple[str, str]]:
    """开发分支 and 临时工作目录 of a task that works in its own worktree (design / verification, 2026-12-24)."""
    wk = t.get("work") or {}
    if not wk.get("worktree"):
        return []
    where = ((f"已删除；产物副本在 {wk['kept']}" if wk.get("kept") else "已删除") if wk.get("removed")
             else wk["worktree"])
    return [("开发分支", wk.get("branch") or ""), ("临时工作目录", where)]


def work_open_button(w: Any, t: dict[str, Any]) -> None:
    """打开临时工作目录 while the task's worktree is there (running, failed: the generated files are in it).
    `w`: the page building blocks."""
    wk = t.get("work") or {}
    if wk.get("worktree") and not wk.get("removed") and Path(wk["worktree"]).is_dir():
        w.btn("打开临时工作目录", lambda _=None, p=wk["worktree"]: open_folder(p), "link")


def push_text(t: dict[str, Any]) -> str:
    """After 已提交到…: whether the commit went to the remote too (user request 2026-12-24), and what was done to
    catch up with the remote before the task started and before the push."""
    pub = (t.get("results") or {}).get("published") or {}
    if pub.get("pushed"):
        text = f"，已推送到 {pub['pushed']}"
    elif t.get("push_pending"):
        text = f"，推送失败：{pub.get('push_error', '')}"
    elif pub.get("push_declined"):
        text = "，按你的选择没有推送到远程"
    else:
        text = "，没有推送（工程没有远程，或设置了不推送）"
    return text + "".join("；" + n for n in ((t.get("work") or {}).get("sync") or []) + (pub.get("sync") or []))


CANCEL_TEXT = ("取消后任务结束；临时工作目录会删除，里面还没验收的文档不会提交，开发分支不受影响"
               "（没有所属工程的旧任务：已经写到输出目录的文件保留）。")


def open_folder(path: str) -> None:
    """Show the file in Explorer (the workbench runs on the user's own computer)."""
    p = Path(path)
    try:
        if p.is_file():
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            os.startfile(str(p if p.exists() else p.parent))   # type: ignore[attr-defined]
    except (OSError, AttributeError):
        pass


def open_file(path: str) -> None:
    """Open a report or a deliverable with its program (the workbench runs on the user's own computer)."""
    try:
        os.startfile(path)        # type: ignore[attr-defined]
    except (OSError, AttributeError):
        open_folder(path)


def register_design_pages(backend: Any, w: Any) -> None:
    from nicegui import run, ui

    def store() -> dz.DesignStore:
        return backend.design_store()

    def flow() -> dz.DesignFlow:
        return backend.design_flow()

    # ================================================================== 设计任务 -> the shared 任务列表
    @ui.page("/design")
    def design_list(q: str = "", kind: str = "", status: str = "") -> Any:
        """The design task list became part of the shared 任务列表 (user request 2026-12-19); old links land there,
        filtered to the design board."""
        from urllib.parse import urlencode

        from fastapi.responses import RedirectResponse
        return RedirectResponse("/?" + urlencode({k: v for k, v in (("board", "design"), ("q", q), ("kind", kind),
                                                                    ("status", status)) if v}))

    # ================================================================== 新建设计
    @ui.page("/design/new")
    def design_new() -> Any:
        """新建设计 opens on its first tab (user decision 2026-12-19: 软件需求 / 软件架构 / 软件详设 as three tabs, like
        单条录入 / 批量导入, each submitted and queued from its own page, in place of a page of three cards)."""
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/design/new/srs")

    # ================================================================== one tab: configure, decide, submit
    @ui.page("/design/new/{kind}")
    def design_config(kind: str, edit: int = 0, trace: int = 0) -> None:
        base = None
        fid = ui.context.client.request.query_params.get("from", "")      # "from" is a Python keyword
        if fid:
            try:
                base = store().load(fid)
            except KeyError:
                base = None
        # joint design is no longer created; an old joint task can still have its configuration changed
        if kind not in dz.CREATABLE + tuple(dz.TRACE_KINDS) and not (kind in dz.KINDS and base and edit and base["kind"] == kind):
            ui.navigate.to("/design/new")
            return
        w.frame(dz.KIND_TITLE[kind], "/design/new")
        # the task's project (user request 2026-12-23): its 项目信息 gives the root, the SRS / SAD and the output
        # folders, read-only here; an older task made for any folder is matched to a project by its root
        own_project = (base or {}).get("project") or (backend.project_by_repo(base["root"]) if base and base.get("root")
                                                       else "") or ""
        filled = w.kept({x: base.get(x) for x in ("title", "inputs", "decisions", "note", "trace", "prefix", "version")} if base
                   else None)
        pname = w.page_project(filled.project or own_project)
        cur = backend.cfg()["projects"].get(pname or "") or {}
        st: dict[str, Any] = {
            "root": base["root"] if base else "", "title": base["title"] if base else "",
            "output": {d: dz.out_dir(base, d) for d in dz.docs_of(kind)} if base else {d: "" for d in dz.docs_of(kind)},
            # documents are delivered in Word, with their Markdown source; matrices in Excel (user rule 2026-12-25):
            # no 交付格式 choice any more
            "word": not dz.is_trace(kind), "trace": bool(base.get("trace")) if base else bool(trace),
            "inputs": projects.page_inputs(base, backend.cfg()["projects"].get(own_project)), "error": "", "autosar": "", "busy": False,
            "prefix": base.get("prefix", "") if base else "", "fold": {},
            "ids": projects.id_scheme(base) if base else {},
            "version": (base.get("version") or "V0.1") if base else "V0.1",
            "targets": {}, "auto": {"title": "", "prefix": ""}}   # what the page filled in itself
        trace_only = dz.is_trace(kind)                    # 只生成追溯矩阵 (SRS 2026-12-24, SAD / SWDD 2026-12-25)
        base_doc = dz.TRACE_KINDS.get(kind, kind)         # the tab: 软件需求 / 软件架构 / 软件详细设计
        if trace_only:
            st["word"], st["trace"] = False, True
        st["root"] = Path(cur["repo"]).as_posix() if cur.get("repo") else ""
        st["ids"] = projects.id_scheme(cur)            # the ID rule of the task's project (项目信息)
        editing = base if (base and edit and base["kind"] == kind and base["status"] in ("draft", "failed", "paused", "cancelled", "review")) else None
        # how a missing optional file is handled, and 补充说明 (an older task's scope decisions are read into it)
        st["decisions"] = {k: v for k, v in ((base or {}).get("decisions") or {}).items() if k not in dz.OLD_DECISIONS}
        st["note"] = dz.task_note(base) if base else ""
        old = (filled.take(pname or "", cur) or {}).get("st")
        if old:                                           # 返回: as it was left; what 项目信息 gives is read again
            st = {**old, "root": st["root"], "ids": st["ids"], "busy": False}
        filled.hold(st=st)
        note_label: dict[str, Any] = {}                   # the line beside the inputs' title (not kept: a widget)
        submit_text = "保存并入队" if editing else "提交并入队"
        sending: dict[str, Any] = {}                      # 提交并入队 runs once (w.submit_button)

        def bind() -> None:
            """Root, output folders, the registered SRS / SAD it updates and its inputs from 项目信息."""
            t = {"kind": kind, "inputs": st["inputs"]}
            dz.bind_project(t, cur)
            st["inputs"], st["targets"] = t["inputs"], t.get("targets") or {}
            st["output"].update(t.get("output_dirs") or {})

        def draft() -> dict[str, Any]:
            """The task as configured so far: what problems_before_start checks before it may be queued."""
            return {"kind": kind, "root": st["root"], "word": st["word"], "trace": st["trace"], "prefix": st["prefix"],
                    "project": pname or "", "targets": st["targets"],
                    "inputs": {k: v for k, v in st["inputs"].items() if k in dz.input_keys(kind)},
                    "decisions": st["decisions"],
                    "output_dirs": {d: v.strip() for d, v in st["output"].items() if (v or "").strip()}}

        def problems() -> list[str]:
            out = [] if st["root"] and Path(st["root"]).is_dir() else ["请先在「项目信息」登记工程，并在「所属工程」里选它"]
            for key, doc in dz.PROJECT_INPUTS.items():     # 只生成追溯矩阵 may pick another SRS: not only 项目信息's
                if not trace_only and key in dz.required_inputs(kind, st["word"], st["trace"]) \
                        and not (st["inputs"].get(key) or {}).get("paths"):
                    out.append(f"项目信息里没有登记{projects.DOC_KINDS[doc]['label']}：请先到「项目信息」登记")
            if not projects.doc_version(st["version"]):
                out.append("文档版本要写成 V0.1 这样的格式（草稿用 0.Y，正式发布用 X.Y）")
            if not trace_only and not projects.id_ready({"ids": st["ids"]}):
                out.append("所属工程还没有设置 ID 规则：请先到「项目信息」填写产品英文名缩写和平台/客户+项目名称")
            return out + dz.problems_before_start(draft())

        async def do_scan() -> None:
            if not st["root"]:
                ui.notify("先在「项目信息」登记工程", type="warning")
                return
            st["busy"] = True
            inputs_table.refresh()
            res = await run.io_bound(dz.scan, kind, st["root"], cur)
            st["busy"], st["error"], st["autosar"], st["scanned"] = False, res["error"], res["autosar"], True
            st["vendor"] = res.get("vendor") or {}
            st["inputs"] = dz.merge_scan(st["inputs"], res["inputs"], res.get("notes"))
            bind()                                    # the SRS / SAD rows: 项目信息's, not what the scan found
            for key, path in dz.remembered_templates(backend.home).items():   # company forms live outside the project
                row = st["inputs"].get(key)
                if row is not None and not row.get("paths") and len(row.get("candidates") or []) <= 1 and not row.get("none"):
                    row.update(paths=[path], source="上次使用")
            # name and output folder follow the root unless the user typed them (a scan of another root once kept
            # the first project's output folder)
            # default name: the project + the kind, e.g. "demo软件需求设计" (user rule 2026-12-19); the folder name
            # when no project is registered
            title = f"{pname or Path(st['root']).name}{dz.KIND_TITLE[kind]}"
            if not (title_in.value or "").strip() or title_in.value == st["auto"]["title"]:
                title_in.value = st["title"] = st["auto"]["title"] = title
            if prefix_in is not None:                # SWDD file prefix: the project's name, like the workflow's SWDD
                prefix = pname or Path(st["root"]).name
                if not (prefix_in.value or "").strip() or prefix_in.value == st["auto"]["prefix"]:
                    prefix_in.value = st["prefix"] = st["auto"]["prefix"] = prefix
            inputs_table.refresh()
            outputs.refresh()

        def templates() -> list[tuple[str, str]]:
            """(document, chosen company form) of what will be written in Word."""
            out = [(d, next(iter((st["inputs"].get(dz.TEMPLATE_KEY[d]) or {}).get("paths") or []), ""))
                   for d in dz.docs_of(kind)] if st["word"] else []
            return [x for x in out if x[1]]

        async def pick_input(key: str, add: bool = False) -> None:
            spec = dz.INPUTS[key]
            if spec.get("dir"):
                chosen = await w.native_pick(folder_picker.pick_folder, f"选择{spec['label']}", st["root"] or None)
            else:
                exts = spec.get("exts") or ()
                types = ((spec["label"], " ".join(f"*{e}" for e in exts)),) if exts else ()
                chosen = await w.native_pick(folder_picker.pick_file, f"选择{spec['label']}", st["root"] or None,
                                             types + (("所有文件", "*.*"),))
            if not chosen:
                return
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            p = Path(chosen).as_posix()
            if spec.get("pick"):                      # a module folder the scan did not find: add it to the choices
                row["candidates"] = list(dict.fromkeys((row.get("candidates") or []) + [p]))
                row["paths"] = list(dict.fromkeys((row.get("paths") or []) + [p]))
            elif add and spec.get("multi"):
                st["inputs"][key], said = await run.io_bound(input_files.add, row, p)
                if said:
                    ui.notify(said, type="info")
                st["fold"][key] = True
                inputs_table.refresh()
                return
            else:                                     # 替换所有: this one file, nothing left of the scan's versions
                row = st["inputs"][key] = {"paths": [p], "candidates": row.get("candidates") or [],
                                                 "removed": row.get("removed") or []}
            row["source"] = "手动选择"
            inputs_table.refresh()

        def set_picked(key: str, value: Any) -> None:
            """The modules chosen in the multiple choice (not refreshing the table keeps its menu open)."""
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            row["paths"], row["source"] = list(value or []), "手动选择"
            pick_chip.refresh()
            required = set(dz.required_inputs(kind, st["word"], st["trace"]))
            input_note(sum(left_in(k, required) for _, _, keys in input_groups() for k in keys))
            actions.refresh()

        def choose_candidate(key: str, value: str) -> None:
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            if value == NONE:
                update(key, input_files.use_none(row))
                return
            row["paths"], row["source"] = ([value] if value else []), ("脚本匹配" if value else "")
            inputs_table.refresh()

        def remove_input(key: str, path: str) -> None:
            st["inputs"][key] = dz.remove_path(st["inputs"].get(key) or {}, path)
            inputs_table.refresh()

        def set_choice(key: str, choice: str) -> None:
            """处理方式 of a missing optional file (a row of the input table)."""
            st["decisions"].setdefault(key, {})["choice"] = choice
            inputs_table.refresh()

        async def submit() -> bool:
            root = st["root"]
            bind()                                    # 项目信息 as it is now
            st["title"] = (title_in.value or "").strip()
            st["prefix"] = (prefix_in.value or "").strip() if prefix_in is not None else ""
            probs = problems()
            if probs:
                ui.notify("；".join(probs), type="warning", multi_line=True)
                actions.refresh()
                return False
            stale = await run.io_bound(projects.uncommitted_inputs, draft()["inputs"], cur)
            if stale and not await w.ask_uncommitted(stale, cur.get("target_branch") or ""):
                return False
            if st["word"]:                            # a company form must be the version the skill is aligned with
                for doc, tpl in templates():
                    if dz.unconverted(tpl):           # needs Word first: the task does it (user request 2026-12-30)
                        continue
                    bad = await run.io_bound(dz.check_template, doc, tpl)
                    if bad:
                        ui.notify("；".join(bad), type="warning", multi_line=True, timeout=0, close_button="知道了")
                        return False
                dz.remember_templates(backend.home, st["inputs"])
            outs = {d: Path(v).as_posix() for d, v in draft()["output_dirs"].items()}
            extra = {**({"prefix": st["prefix"]} if prefix_in is not None else {}),
                     **({"note": (st["note"] or "").strip()} if dz.takes_note(kind) else {})}
            inputs, decisions = draft()["inputs"], dict(st["decisions"])
            if editing:
                t = flow().update_draft(editing["id"], title=st["title"] or Path(root).name, project=pname or "",
                                        targets=st["targets"], root=st["root"], output_dirs=outs, output_dir="", word=st["word"],
                                        trace=st["trace"], inputs=inputs, decisions=decisions, ids=st["ids"],
                                        version=projects.doc_version(st["version"]), **extra)
            else:                                     # the source is just the folder (user decision 2026-12-19)
                t = store().create(kind=kind, title=st["title"], project=pname or "", root=st["root"], output_dirs=outs,
                                   word=st["word"], trace=st["trace"], inputs=inputs, decisions=decisions,
                                   ids=st["ids"], version=st["version"], **extra)
                t["targets"] = st["targets"]
                store().save(t)
            filled.done()
            try:
                flow().confirm(t["id"], decisions)
            except dz.ActionError as e:               # e.g. a file removed meanwhile: the task stays a draft
                ui.notify(str(e), type="warning", multi_line=True)
                ui.navigate.to(f"/design/new/{kind}?from={t['id']}&edit=1")
                return True
            ui.notify(f"{t['id']} 已提交，开始排队生成；" + backend._kick(backend.home), type="positive", multi_line=True)
            ui.navigate.to(f"/design/{t['id']}")
            return True

        def rel(p: str) -> str:
            """A path under the root, relative to it (the full path is the tooltip)."""
            try:
                r = Path(p).relative_to(Path(st["root"])).as_posix() if st["root"] else p
            except ValueError:
                return p
            return "项目根目录" if r == "." else r           # the code root when the code has no build marker

        @ui.refreshable
        def actions() -> None:
            """提交并入队, disabled while something is missing; how many things are left, listed on hover."""
            probs = problems()
            tip = "\n".join(f"· {p}" for p in probs)
            with ui.row().classes("items-center gap-3 no-wrap"):
                if probs:
                    with ui.label(f"还有 {len(probs)} 项待处理").classes("wb-small wb-warn wb-nowrap"):
                        ui.tooltip(tip).classes("wb-pre text-sm")
                with ui.element("div"):                  # a disabled button gets no hover: the tooltip sits on this
                    w.submit_button(submit_text, submit, sending, not probs)
                    if probs:
                        ui.tooltip(tip).classes("wb-pre text-sm")

        def go_project() -> None:
            ui.navigate.to("/project")

        def update(key: str, new_row: dict[str, Any], keep_open: bool = True) -> None:
            st["inputs"][key] = new_row
            if keep_open:
                st["fold"][key] = True
            inputs_table.refresh()

        def row_files(key: str, row: dict[str, Any]) -> None:
            """The files of a row: what still has to be chosen first, then what is used, then what was left out."""
            left = input_files.open_groups(row)
            copies = row.get("copies") or {}
            for g, files in left.items():
                w.ask_version(input_files.group_text(files), [(rel(p), p, [rel(c) for c in copies.get(p, [])]) for p in files],
                              lambda p, k=key, g=g: update(k, input_files.choose(st["inputs"][k], g, p)),
                              lambda k=key, g=g: update(k, input_files.use_all(st["inputs"][k], g)),
                              lambda k=key, g=g: update(k, input_files.use_none(st["inputs"][k], g)))
            waiting = {p for files in left.values() for p in files}
            for p in row.get("paths") or []:
                if p in waiting:
                    continue
                g, files = input_files.group_of(row, p)

                def again(g: str = g, n: int = len(files)) -> None:
                    w.btn("改选版本", lambda _=None: update(key, input_files.reopen(st["inputs"][key], g)), "link").tooltip(
                        f"这份文档有 {n} 个版本")
                w.file_line(rel(p), p, [rel(c) for c in copies.get(p, [])], lambda k=key, q=p: remove_input(k, q),
                            again if g else None)
            for g, files in (row.get("none") or {}).items():
                with ui.element("div").classes("wb-left-out"):
                    ui.label(f"没有采用：{Path(files[0]).name} 等 {len(files)} 份（选了都不用）").tooltip("\n".join(files)).classes("wb-pre")
                    w.btn("重新选择", lambda _=None, k=key, g=g: update(k, input_files.reopen(st["inputs"][k], g)), "link")
            for p in row.get("left_out") or []:
                with ui.element("div").classes("wb-left-out"):
                    ui.label(f"没有采用：{Path(p).name}（评审检查单）").tooltip(p)
                    w.btn("仍要采用", lambda _=None, k=key, q=p: update(k, input_files.take(st["inputs"][k], q)), "link")

        def input_item(key: str, required: set[str]) -> None:
            spec, row = dz.INPUTS[key], st["inputs"].get(key) or {}
            paths, cands = row.get("paths") or [], row.get("candidates") or []
            needed = key in required
            if spec.get("pick"):
                pick_row(key, spec, row, paths, cands, needed)
                return
            # read-only: 项目信息's (user request 2026-12-23); 只生成追溯矩阵 starts from it, may change it
            if key in dz.PROJECT_INPUTS and not trace_only:
                project_row(key, spec, paths, needed)
                return
            # optional, nothing found, no fixed consequence: TBD or 本期不涉及, chosen per row (user decision 2026-12-19)
            choosable = (not paths and len(cands) <= 1 and not needed and not dz.missing_text(kind, key) and kind != "swdd")
            choice = dz.input_choice(st["decisions"], key)       # 功能安全设计要求: HARA decided here
            left = input_files.open_groups(row)
            absent = "找到的都不用" if row.get("none") else "未找到"
            hint, summary, state = spec.get("hint", "") if not trace_only else "", "", None
            if paths:
                src_ = row.get("source") or "手动选择"
                state = ((f"{len(left)} 处待确认", "amber") if left else
                         (src_ if len(paths) == 1 else f"已选 {len(paths)} 份", SOURCE_TONE.get(src_, "blue")))
                asked = sum(len(v) for v in left.values())
                summary = (f"找到 {len(paths)} 份不同的文件，其中 {asked} 份需要选版本" if left else
                           Path(paths[0]).name if len(paths) == 1 else f"采用 {len(paths)} 份")
            elif len(cands) > 1:
                summary = lambda: ui.select(
                    {"": f"{len(cands)} 个候选，请选择", **{c: rel(c) for c in cands}, NONE: "都不用"}, value="",
                    on_change=lambda e: choose_candidate(key, e.value)).props("outlined dense").classes("w-full")
                state = ("待选择", "amber") if needed else ("多个候选", "grey")
            elif choosable:
                summary = lambda: ui.select(
                    {"tbd": f"{absent} · 标 TBD（相关内容待补充）", "na": f"{absent} · 本期不涉及"}, value=choice,
                    on_change=lambda e: set_choice(key, e.value)).props("outlined dense").classes("w-full")
                state = ("标 TBD", "amber") if choice == "tbd" else ("本期不涉及", "grey")
            elif dz.missing_text(kind, key) and not needed:
                summary, state = f"{absent}：{dz.missing_text(kind, key)}", ("可选", "grey")
            else:
                summary = "项目信息里没有登记，请选择文件" if key in dz.PROJECT_INPUTS and trace_only else absent
                state = ("缺少必需", "red") if needed else ("可选", "grey")
            multi = bool(spec.get("multi"))
            what = "选择目录" if spec.get("dir") else ("替换所有" if paths else "选择文件")
            actions = ([("添加", lambda _=None: pick_input(key, add=True))] if multi and paths else []) + [
                (what, lambda _=None: pick_input(key),
                 "清空这一行，换成新选的一份；只加一份请点「添加」" if multi and paths else "")]
            has_files = bool(paths or row.get("left_out") or row.get("none"))
            w.item(spec["label"], required=needed, summary=summary, chip_=state, actions=actions, hint=hint,
                   body=(lambda: row_files(key, row)) if has_files else None, open_=bool(left),
                   todo=bool(left) or (needed and not paths), fold=st["fold"], key=key)

        def input_groups() -> list[tuple[str, str, list[str]]]:
            """(key, title, rows): what must be there, what may be, and the company forms."""
            shown = dz.shown_inputs(kind, st["trace"], st["word"])
            required = set(dz.required_inputs(kind, st["word"], st["trace"]))
            forms = [k for k in shown if dz.INPUTS[k].get("word_only") or dz.INPUTS[k].get("trace_only")]
            rest = [k for k in shown if k not in forms]
            return [("must", "必选资料", [k for k in rest if k in required]),
                    ("may", "可选资料", [k for k in rest if k not in required]), ("forms", "模板", forms)]

        def left_in(key: str, required: set[str]) -> bool:
            """Something in this row is still up to the person before the task can be submitted."""
            row = st["inputs"].get(key) or {}
            return bool(input_files.open_groups(row)) or (key in required and not row.get("paths"))

        @ui.refreshable
        def inputs_table() -> None:
            if st["busy"]:
                input_note("")
                with ui.row().classes("items-center gap-3"):
                    ui.spinner()
                    ui.label("正在用脚本扫描目录…").classes("wb-muted")
                return
            if st["error"]:
                w.banner("脚本识别失败", st["error"] + "。可以重试，或逐项手动选择文件。", "red")
            required = set(dz.required_inputs(kind, st["word"], st["trace"]))
            groups = input_groups()
            input_note(sum(left_in(k, required) for _, _, keys in groups for k in keys))
            with ui.element("div").classes("wb-inputs"):
                for gkey, title, keys in groups:
                    if not keys and not (gkey == "must" and kind == "joint"):
                        continue
                    n = sum(left_in(k, required) for k in keys)
                    without = sum(1 for k in keys if not (st["inputs"].get(k) or {}).get("paths"))
                    note = f"{len(keys)} 项 · " + (f"{n} 项需要你处理" if n else "已就绪" if not without else
                                                  f"{without} 项按内置版式生成" if gkey == "forms" else f"{without} 项没有选择文件")
                    # forms are folded while nothing is left to do there
                    with w.group(title, note, st["fold"], f"group-{gkey}" + ("-todo" if n else ""), bool(n) or gkey != "forms"):
                        if gkey == "must" and kind == "joint":
                            w.item("软件需求规范 SRS", required=True, summary="自动引用本次生成的 SRS", chip_=("步骤传递", "blue"))
                        for key in keys:
                            input_item(key, required)
            if st["autosar"]:
                ui.label(f"脚本发现 AUTOSAR 迹象：{st['autosar']}（是否采用由 agent 按软件需求等输入确定，结论在验收时可以看到；要指定就写在补充说明里）"
                         ).classes("wb-small")
            actions.refresh()

        def input_note(n: Any) -> None:
            """What is left to do, beside the title 输入文档."""
            label = note_label.get("it")
            if label is None:
                return
            label.text = "" if n == "" else f"{n} 项需要你处理" if n else "已就绪"
            label.classes(add="wb-warn") if n else label.classes(remove="wb-warn")

        def project_row(key: str, spec: dict[str, Any], paths: list[str], required_: bool) -> None:
            """An input taken from 项目信息 (the registered SRS / SAD): shown, changed only there."""
            w.item(spec["label"], required=required_, todo=required_ and not paths, hint=spec.get("hint", ""),
                   summary=(lambda: w.file_text(rel(paths[0]), paths[0])) if paths else
                   "项目信息里没有登记" + ("" if required_ else "：不核对"),
                   chip_=("项目信息", "blue") if paths else ("缺少必需", "red") if required_ else ("可选", "grey"),
                   actions=[("在项目信息里修改" if paths else "去项目信息登记", lambda _=None: go_project())])

        def on_branch(path: str) -> bool:
            """A file of the project as the development branch has it (the repository folder may be elsewhere)."""
            branch = cur.get("target_branch") or ""
            if branch and cur.get("repo"):
                from orchestrator import gitops
                try:
                    return gitops.exists_in(cur["repo"], branch, rel(path))
                except Exception:
                    pass
            return Path(path).is_file()

        @ui.refreshable
        def outputs() -> None:
            """The files the task writes (user decision 2026-12-29: one line each); where they go is 项目信息's
            (read-only, user decisions 2026-12-23)."""
            branch = cur.get("target_branch") or ""
            d_ = {**draft(), "title": st["title"] or dz.KIND_TITLE[kind]}

            def xlsx() -> None:
                p = dz.trace_path(d_, base_doc).as_posix()
                named = {"srs": "文件名跟随软件需求文档", "sad": "文件名跟随软件架构文档", "swdd": "文件名用文档前缀"}[base_doc]
                w.out_file(rel(p), f"追溯矩阵，按模板生成，{named}", *state(on_branch(p)))

            def state(there: bool) -> tuple[str, str]:
                return ("更新已有文件，改前备份", "blue") if there else ("新建", "grey")
            with ui.element("div").classes("wb-outs"):
                for d in () if trace_only else dz.docs_of(kind):
                    out = st["output"].get(d) or ""
                    target = st["targets"].get(d)
                    if d == "swdd":
                        base_ = rel(out) or out
                        prefix = st["prefix"] or pname or "<前缀>"
                        name = f"{base_}/<模块>/{prefix}_<模块>_Software_Detailed_Design_Document_EN"
                        w.out_file(f"{name}.docx", "每个模块一份，项目信息的软件详细设计目录", "已有的更新，改前备份", "blue")
                        w.out_file(f"{name}.md", "Word 由它生成，改文档改它", "已有的更新，改前备份", "blue")
                        continue
                    names = dz.out_names(d_, d)
                    folder = Path(target).parent.as_posix() if target else out
                    md, docx = (f"{folder}/{names[x]}" for x in ("md", "docx"))
                    # a document already there is updated, a Word file converted first (user decision 2026-12-26);
                    # judged on the development branch, which the task checks out
                    has_md, has_docx = bool(target) or on_branch(md), on_branch(docx)
                    w.out_file(rel(docx), dz.DOC_NAME[d], *(("由 Markdown 重新生成，改前备份", "blue") if has_docx else state(False)))
                    w.out_file(rel(md), "Word 由它生成，改文档改它", *(
                        state(True) if has_md else ("由已有 Word 转换后更新", "blue") if has_docx else state(False)))
                    if not target:
                        ui.label("项目信息里还没有登记；工程写在 projects.yaml 里，生成后不自动登记，请手动更新"
                                 if pname in backend.handwritten() else "项目信息里还没有登记，生成后自动登记").classes("wb-small")
                if st["trace"]:
                    xlsx()
                listed = dz.conflict_list_path(d_)
                if listed:
                    w.out_file(rel(listed), "输入之间的冲突，验收时逐条确认", *state(on_branch(listed)))
            with ui.row().classes("items-center gap-1"):
                ui.label((f"验收通过后提交到开发分支 {branch}，工程有远程时推送；备份在任务的运行目录。" if branch else "")
                         + "输出位置在").classes("wb-small")
                w.btn("项目信息", lambda _=None: go_project(), "link")
                ui.label("里修改。").classes("wb-small")

        @ui.refreshable
        def pick_chip(key: str = "modules") -> None:
            row = st["inputs"].get(key) or {}
            n, cands = len(row.get("paths") or []), row.get("candidates") or []
            if n:
                w.chip(f"已选 {n} 个", "blue")
            else:
                w.chip("待选择" if cands else "缺少必需", "amber" if cands else "red")

        def pick_row(key: str, spec: dict[str, Any], row: dict[str, Any], paths: list[str], cands: list[str],
                     required_: bool) -> None:
            """软件详细设计's modules: a multiple choice of the module folders found, plus 添加目录 and 清空."""
            vendor = st.get("vendor") or {}
            listed = dict.fromkeys(cands + paths + (list(vendor) if st.get("show_vendor") else []))
            w.module_row(spec["label"], {c: rel(c) for c in listed}, paths, required=required_, hint=spec.get("hint", ""),
                         vendor=vendor, shown=bool(st.get("show_vendor")),
                         show=lambda on: (st.update(show_vendor=on), inputs_table.refresh()),
                         picked=lambda v, k=key: set_picked(k, v), state=lambda k=key: pick_chip(k),
                         add=lambda _=None, k=key: pick_input(k, add=True),
                         clear=lambda _=None, k=key: (set_picked(k, []), inputs_table.refresh()),
                         closed=lambda: inputs_table.refresh())

        scanned = any(x not in dz.PROJECT_INPUTS for x in st["inputs"])     # before bind() adds the 项目信息 rows
        if old:                                       # 返回: left before the scan ended, or 项目信息 changed since
            scanned = bool(base or st.get("scanned")) and not (filled.changed and not base)
        bind()
        skills = " → ".join(f"/{dz.DOC_SKILL[d]}" for d in dz.docs_of(kind))
        back_to = f"/design/{base['id']}" if base else ""
        with w.page("form"):
            with ui.row().classes("w-full items-center gap-4 wb-taskbar"):     # stays in view (position: sticky)
                if base:                              # a task's configuration: back to it, no switching kinds
                    w.btn(f"返回 {base['id']}", lambda: ui.navigate.to(back_to), icon="chevron_left")
                    with ui.column().classes("gap-0"):
                        ui.label(dz.KIND_TITLE[kind] + ("（修改配置）" if editing else "")).classes("wb-h2")
                        ui.label(f"{dz.KIND_SWE[kind]} · {skills}").classes("wb-muted")
                else:
                    with ui.tabs(value=base_doc,
                                 on_change=lambda e: ui.navigate.to(f"/design/new/{e.value}")).classes(
                            "wb-tabs wb-kind-tabs").props("align=left no-caps inline-label"):
                        for k in dz.CREATABLE:
                            ui.tab(k, dz.KIND_TITLE[k])     # no "SWE.x · /skill" beside them (user request 2026-12-19)
            prefix_in = None
            with w.step("任务"):
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                    with w.labeled("所属工程", hint="默认上次使用的工程；换工程会按它的项目信息重新加载"):
                        w.project_picker(pname, locked=bool(editing))
                    with w.labeled("项目根目录",
                                   hint="所属工程的仓库，" + ("从这里识别模块" if kind == "swdd" else "脚本从这里开始识别输入文件")):
                        w.readonly_box(st["root"] or "未设置工程")
                    with w.labeled("任务名称", hint="用作文档标题和文件名"):
                        title_in = ui.input(placeholder="例如：诊断服务", value=st["title"],
                                            on_change=lambda e: st.update(title=e.value or "")).props(
                            "outlined dense").classes("w-full").on("blur", lambda: outputs.refresh())
                    # the 追溯矩阵 gets no document version (only its revision history line)
                    with w.labeled("文档版本", "w-full hidden" if trace_only else "w-full",
                                   hint="写进 Word 的页眉和修订记录；草稿用 0.Y，如 V0.1"):
                        ui.input(placeholder="V0.1", value=st["version"],
                                 on_change=lambda e: (st.update(version=(e.value or "").strip()), actions.refresh())
                                 ).props("outlined dense").classes("w-full")
                    if kind in ("swdd", dz.SWDD_TRACE):
                        with w.labeled("文档前缀",
                                       hint="文件名：前缀_模块_Software_Detailed_Design_Document_EN.md" if kind == "swdd"
                                       else "追溯矩阵的文件名：前缀_SWDD_追溯矩阵.xlsx"):
                            prefix_in = ui.input(placeholder="默认用工程名", value=st["prefix"],
                                                 on_change=lambda e: st.update(prefix=e.value or "")).props(
                                "outlined dense").classes("w-full").on("blur", lambda: outputs.refresh())
                if base_doc in ("srs", "sad", "swdd"):
                    # 生成内容 (user request 2026-12-25): the document, the 追溯矩阵 or both, at least one. Only
                    # the matrix is its own kind (<doc>_trace, from the existing document); both is the document
                    # with trace=True
                    what = {"srs": "只勾追溯矩阵时，用已有的软件需求文档生成它与系统需求、系统架构的追溯矩阵",
                            "sad": "只勾追溯矩阵时，用已有的软件架构文档生成它与软件需求的追溯矩阵",
                            "swdd": "只勾追溯矩阵时，用已有的详细设计文档生成它们与软件架构的追溯矩阵"}[base_doc]
                    with w.labeled("生成内容", hint="至少选一项；两项都勾时先生成文档，再按它生成追溯矩阵。" + what):
                        with ui.element("div").classes("wb-tiles"):
                            doc_box = w.tile(dz.DOC_NAME[base_doc], "Word 文档，附 Markdown 源文件", not trace_only)
                            trace_box = w.tile("追溯矩阵（.xlsx）", {
                                "srs": "Excel，与系统需求、系统架构双向追溯", "sad": "Excel，与软件需求双向追溯",
                                "swdd": "Excel，与软件架构双向追溯"}[base_doc], trace_only or st["trace"])

                        def pick_content(_=None) -> None:
                            d, tr = bool(doc_box.value), bool(trace_box.value)
                            if not d and not tr:          # at least one: undo the untick
                                ui.notify("生成内容至少选一项", type="warning")
                                (trace_box if trace_only else doc_box).set_value(True)
                                return
                            if d and not trace_only:      # the same kind: the matrix on or off
                                st["trace"] = tr
                                inputs_table.refresh()
                                outputs.refresh()
                                return
                            to = base_doc if d else f"{base_doc}_trace"
                            if to == kind:                # the box ticked back above: nothing changes
                                return
                            ui.navigate.to(f"/design/new/{to}" + ("?trace=1" if d and tr else ""))
                        doc_box.on_value_change(pick_content)
                        trace_box.on_value_change(pick_content)
                        if editing or base:              # a task's configuration keeps its kind
                            doc_box.disable()
                            if trace_only:
                                trace_box.disable()
                if not trace_only:                       # a matrix gets no new IDs
                    with w.labeled("ID 规则", hint="新文档里的编号格式，在「项目信息」里设置"):
                        ids = st["ids"]
                        w.id_line(f"{ids.get('product')}-{dz.ID_AREA[kind]}-{ids.get('project')}-"
                                  f"{'<组件>' if kind == 'sad' else '<模块>'}-00001", projects.id_ready({"ids": ids}), go_project)
            with w.step("模块与资料" if kind == "swdd" else "输入文档", help=(
                    "模块按模块根目录识别（项目信息里设置，没设置时自动识别），每个模块单独生成一份 SWDD" if kind == "swdd" else
                    "自动识别仅用本地脚本，也可以直接选择文件；没找到的可选资料逐行选择处理方式。内容相同的副本只算一份，"
                    "评审检查单不采用；同一份文档有几个版本时由你选")) as part:
                note_label["it"] = part.note
                with part.head:
                    w.btn("脚本扫描目录", do_scan, icon="search")   # the submit is at the bottom right only (user 2026-12-20)
                inputs_table()
                if dz.takes_note(kind):              # in place of 范围决定 (user decision 2026-12-29)
                    with w.labeled("补充说明（可选）", hint=(
                            "对这份文档的特别要求，例如采用哪种架构平台、哪些内容本期不做。它优先于各输入文件；不写时都由输入文件确定。"
                            "需要给文件时，加到上面的「补充资料」")):
                        ui.textarea(placeholder="例如：本期不做 Bootloader" if kind == "srs" else
                                    "例如：采用平台组的 AUTOSAR 方案；调度用裸机前后台", value=st["note"],
                                    on_change=lambda e: st.update(note=e.value or "")).props(
                            "outlined dense autogrow").classes("w-full")
            with w.step("输出", help="追溯矩阵以 Excel 交付，按追溯矩阵模板生成" if trace_only else
                        "文档以 Word 交付，同时生成 Markdown 源文件（Word 由它生成，改文档改它）；选了公司模板时套用"
                        "模板的封面、修订页和样式，不选按内置版式生成。追溯矩阵以 Excel 交付，需要对应的追溯矩阵模板"):
                outputs()
                if not trace_only:
                    tools = [x for x in dz.tools_status(backend.home, backend.cfg(), kind) if not x[1]]
                    if tools:
                        w.banner("Word 输出缺少工具", "；".join(f"{t}：{n}" for t, _, n in tools), "amber")
                tried = {"said": ""}

                @ui.refreshable
                def needed() -> None:                 # cscope for a SWDD: required, installed here or when the task starts
                    for t_, ok_, n_ in dz.gen_tools_status(kind):
                        if ok_:
                            continue
                        with w.banner(f"缺少 {t_}", tried["said"] or n_, "red" if tried["said"] else "amber"):
                            if os.name != "nt":
                                continue

                            async def install() -> None:
                                from orchestrator import cscope_tool
                                now.props("loading")
                                done, said = await run.io_bound(cscope_tool.ensure)
                                tried["said"] = "" if done else said          # stays on the page: it says what to do
                                ui.notify(f"已装好，可以用了：{said}" if done else "没有装上，原因见页面上的提示",
                                          type="positive" if done else "negative")
                                needed.refresh()
                            now = w.btn("再试一次" if tried["said"] else "现在安装", install, "primary", "download")
                needed()
            ui.label(("追溯矩阵覆盖输出目录下的全部模块。提交后按顺序为每个模块生成一份 SWDD，已有的原地更新。")
                     if kind == "swdd" else
                     (f"提交后 agent 只整理{dz.TRACE_SKILL_TEXT.get(kind, '')}里已经写明的追溯关系（不推断、不改文档），"
                      "工作台再到原文核对编号、按模板生成追溯矩阵；没有写追溯关系的条目在矩阵里列为未追溯。") if trace_only
                     else "提交前核对 Word 模板的版本。提交后直接排队生成；生成中发现的新缺口标 TBD，在结果里列出。"
                     ).classes("wb-muted")
            with w.action_bar():                      # always in view, like the other new-task pages
                if base:
                    w.btn(f"返回 {base['id']}", lambda: ui.navigate.to(back_to))
                actions()
        if st["root"] and not scanned:
            ui.timer(0.1, do_scan, once=True)

    @ui.page("/design/docs")
    def design_docs(q: str = "", doc: str = "") -> Any:
        """The 设计文档 page was removed (user decision 2026-12-19: it repeated the task list, one row per task's
        file, the same file once per task that wrote it); every document is on its task's page."""
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/?tab=history&board=design")

    # ================================================================== the task
    def at_step(t: dict[str, Any]) -> str:
        """The step the task is at, or where it goes on: failed / paused there, or in the queue for it (重试, 按意见修改)."""
        s = t["status"]
        return {"failed": t.get("failed_step") or "", "paused": (t.get("pause") or {}).get("step", ""),
                "queued": t.get("resume_to") or s}.get(s, s)

    def stage_bar(t: dict[str, Any]) -> None:
        steps = [("输入检查", ("draft",))]
        if dz.is_trace(t["kind"]):
            steps.append(("整理追溯关系", ("gen_trace",)))
        else:
            if "srs" in dz.docs_of(t["kind"]):
                steps.append(("生成需求", ("gen_srs",)))
            if "sad" in dz.docs_of(t["kind"]):
                steps.append(("生成架构", ("gen_sad",)))
            if "swdd" in dz.docs_of(t["kind"]):
                steps.append(("生成详设", ("gen_swdd",)))
        steps.append(("校验与输出", ("export",)))
        steps.append(("人工验收", ("review",)))
        s = t["status"]
        cur = at_step(t)
        if cur == "revise":                             # the document is being written again (user request 2026-12-30)
            steps[-3] = (f"{steps[-3][0]}（第 {len(t.get('feedback') or [])} 轮修改）", (*steps[-3][1], "revise"))
        idx = len(steps) if s == "done" else next((i for i, (_, st_) in enumerate(steps) if cur in st_),
                                                    1 if s == "queued" else 0)
        html = ['<div class="wb-stages">']
        for i, (name, _) in enumerate(steps):
            cls = "done" if i < idx else "current" if i == idx and s not in ("cancelled",) else ""
            tone = (" tone-red" if s == "failed" and i == idx else " tone-purple" if s == "paused" and i == idx else
                    " tone-amber" if s in ("draft", "review") and i == idx else "")
            dot = "✓" if cls == "done" else ""
            html.append(f'<div class="wb-stage {cls}{tone}"><div class="dot">{dot}</div><div class="name">{name}</div></div>')
        html.append("</div>")
        ui.html("".join(html), sanitize=False).classes("w-full")

    def live_block(t: dict[str, Any]) -> None:
        """While a step runs: how long it has taken, when the agent last did something and whether it is there
        (user request 2026-12-24: a long generation looked stuck). What it did is in the box below (activity_log)."""
        from orchestrator.lock import InstanceLock
        s = t["status"]
        c = step_clock(backend.home.runs, t)
        agent_step = s in dz.AGENT_STEPS
        bits = [f"{dz.STATUS_LABEL.get(s, s)} · 已用 {duration_text(c['elapsed'])}"]
        if agent_step:
            if c["idle"] is not None:
                bits.append(f"最近一次动作：{duration_text(c['idle'])}前")
            said = "" if c["running"] else own_step(t)
            bits.append("agent 运行中" if c["running"] else said or "agent 未在运行")
        ui.label(" · ".join(bits)).classes("font-bold wb-small")
        if s == "export":
            ui.label("这一步由脚本自动执行，不用你处理：核对追溯、分层和章节，渲染图，生成 Word、追溯矩阵和冲突清单；"
                     "图多时要几分钟，完成后进入人工验收。").classes("wb-small")
        quiet = c["idle"] if c["idle"] is not None else c["elapsed"]
        timeout = (backend.cfg().get("timeouts") or {}).get(s, dz.DEFAULT_TIMEOUT_S)
        if agent_step and c["running"] and quiet >= 180:
            ui.label("agent 一次写出较长的内容（整份文档或生成脚本）时，这段时间不会有新动作；进程仍在运行，不是卡住。"
                     f"本步超过 {duration_text(timeout)}没有结束会被停止。").classes("wb-small wb-warn")
        elif agent_step and not c["running"] and c["elapsed"] > 60 and not InstanceLock.holder(backend.home.lock):
            ui.label("后台编排程序没有在运行，任务不会继续：回到任务列表按提示启动。").classes("wb-small wb-warn")

    def own_step(t: dict[str, Any]) -> str:
        """What the workbench itself is doing before the agent starts (checking the template), "" for nothing."""
        rows = backend.task_log(t["id"], t.get("created_at", ""), t["status"])
        return rows[-1]["target"] if rows and rows[-1].get("who") == "工作台" else ""

    def preview(path: str) -> None:
        p = Path(path)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            ui.notify(f"打不开 {p.name}：{e}", type="negative")
            return
        cut = len(text) > 200_000
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style("max-width:1100px;width:94vw"):
            w.dialog_head(p.name, dlg)
            if cut:
                ui.label("文档较长，只显示前 20 万字符；完整内容请打开文件。").classes("wb-small")
            ui.markdown(text[:200_000]).classes("w-full")
        dlg.open()

    @ui.page("/design/{did}")
    def design_task(did: str) -> None:
        w.frame(did, "/")
        try:
            store().load(did)
        except KeyError:
            with w.page("loose"):
                w.error_box(f"没有这个设计任务：{did}")
            return
        seen: dict[str, Any] = {"sig": None}            # what the page shows: rebuilt only when the task changed
        live: dict[str, Any] = {}                       # the parts of 执行动态 that go on between two changes
        words: dict[str, Any] = {"open": False, "text": ""}      # 继续修改: kept when the page is rebuilt

        def kick_note() -> str:
            return backend._kick(backend.home)

        def retry() -> None:
            try:
                flow().retry(did)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify("已重新排队；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def go_on() -> None:
            try:
                flow().go_on(did)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning")
                return
            ui.notify("已重新排队，接着做；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def cancel() -> None:
            w.confirm_dialog(f"取消 {did}", [CANCEL_TEXT, "放在项目文件夹里、还没提交的文档也会撤回，你手动改过的保留。",
                                              "正在生成时会先结束 agent。"],
                             "确认取消", lambda: (ui.notify(flow().cancel(did), type="info"), body.refresh()), "danger")

        def publishes(t: dict[str, Any]) -> tuple[str, str]:
            """Where 验收通过 can put the documents: the branch and the remote, "" when there is none (without a
            repository the task is just closed, with a remote the person chooses whether to push, 2026-12-30)."""
            p = flow().project(t)
            branch = ((t.get("work") or {}).get("branch") or p.get("target_branch") or "") if p else ""
            return branch, (projects.project_remote(p) or "") if branch else ""

        def accept() -> None:
            t = store().load(did)
            branch, remote = publishes(t)
            to = "" if remote else "（工程没有远程仓库，或设置了不推送：只提交到本地）"
            what = (f"文档提交到本地开发分支 {branch}{to}；新的 SRS / SAD 登记到项目信息。任务随后关闭。" if branch
                    else "任务直接关闭（没有所属工程：文档已在输出目录，不提交）。")
            ask = ([f"请选择是否同时推送到远程 {remote}。推送时，本地 {branch} 上其他还没推送的提交也会一起推送；"
                    "现在不推送，以后可以在任务页点「推送到远程」。"] if remote else [])

            async def go(push: bool = False) -> None:
                live["hold"] = True                    # the 5 s check must not redraw this dialog's place meanwhile
                said = ui.notification("正在提交并推送…" if push else "正在提交…" if branch else "正在关闭任务…", spinner=True, timeout=None,
                                       type="ongoing")
                try:
                    ui.notify(await run.io_bound(flow().accept, did, "", push), type="positive", multi_line=True)
                except dz.ActionError as e:
                    ui.notify(str(e), type="warning", multi_line=True)
                finally:
                    said.dismiss()
                    live.pop("hold", None)
                body.refresh()
            news = flow().srs_news(t)
            older = [f"注意：软件需求已有新版本（{srs_update.names(news)}），这份架构文档还是按原来的版本写的。"
                     "要跟上新版，先点「按新版更新」。"] if news and news["changes"] else []
            lines = ["确认文档没有问题？", *older, what, *ask]
            if remote:
                w.confirm_dialog(f"验收通过 {did}", lines, "提交并推送", lambda: go(True), other=("只提交，不推送", go))
            else:
                w.confirm_dialog(f"验收通过 {did}", lines, "验收通过", go)

        async def push_now() -> None:
            live["hold"] = True
            said = ui.notification("正在推送…", spinner=True, timeout=None, type="ongoing")
            try:
                ui.notify(await run.io_bound(flow().repush, did), type="info", multi_line=True)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
            finally:
                said.dismiss()
                live.pop("hold", None)
            body.refresh()

        def place_again() -> None:
            try:
                ui.notify(flow().place_again(did), type="positive", multi_line=True)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
            body.refresh()

        def send_feedback(text: str, files: list[tuple[str, bytes]]) -> None:
            try:
                said = flow().feedback(did, text, files)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            words.update(open=False, text="")
            ui.notify(said + "；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def srs_news(t: dict[str, Any]) -> None:
            """软件需求已有新版本 (user request 2026-12-30): what changed, and 按新版更新."""
            news = flow().srs_news(t)
            if not news:
                return
            mine = "项目文件夹里的软件需求有还没提交的修改：先提交到开发分支，才能按它更新。"
            if not news["changes"]:
                w.banner("软件需求有未提交的修改", mine, "blue")
                return

            def ask() -> None:
                with ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style("max-width:860px;width:94vw"):
                    w.dialog_head(f"按新版软件需求更新（{srs_update.names(news)}）", dlg)
                    ui.label("agent 在现有架构文档上只改受影响的部分，组件 ID 不变；改完重新校验、输出，再请你验收。"
                             "冲突和设计建议会重新核对：不再成立的去掉，内容变了的和新增的再请你确认，其余保留确认结果。").classes("wb-small")
                    if news["uncommitted"]:
                        ui.label("⚠ " + mine + "这次按已提交的版本更新。").classes("wb-small wb-warn")
                    ui.label("变化：" + srs_update.summary(news["changes"])).classes("font-bold")
                    with w.scroll_box("srs-changes", lines=True):
                        for key, word in (("added", "新增"), ("removed", "去掉"), ("changed", "修改")):
                            for r in news["changes"][key]:
                                fields = ("：" + "、".join(k for k in r["fields"] if not srs_update.MANAGED.search(k))
                                          ) if key == "changed" else ""
                                ui.label(f"{word}　{r['id']} {r['title']}{fields}").classes("wb-small")
                        for c in news["changes"]["chapters"]:
                            ui.label(f"章节　{c['title']}").classes("wb-small")
                    note = ui.textarea(placeholder="可选：另外要一起改的地方").props("outlined autogrow").classes("w-full")

                    def go() -> None:
                        try:
                            said = flow().update_srs(did, note.value or "")
                        except dz.ActionError as e:
                            ui.notify(str(e), type="warning", multi_line=True)
                            return
                        dlg.close()
                        ui.notify(said + "；" + kick_note(), type="positive", multi_line=True)
                        body.refresh()
                    with ui.row().classes("w-full justify-end gap-3"):
                        w.btn("取消", dlg.close)
                        w.btn("开始更新", go, "primary")
                dlg.open()
            with w.banner("软件需求已有新版本", f"{srs_update.names(news)}：{srs_update.summary(news['changes'])}。\n"
                          "这份架构文档还是按原来的版本写的。点「按新版更新」，agent 在现有文档上只改受影响的部分。"
                          + ("\n" + mine if news["uncommitted"] else ""), "amber"):
                w.btn("按新版更新", ask, "primary")

        def conflicts_card(t: dict[str, Any]) -> None:
            """需要确认的冲突 (user request 2026-12-25): every place where the inputs
            disagree is confirmed here before acceptance -- kept as written, or changed (a round of feedback). Below them
            the design the agent suggested because no input says it (2026-12-29); one 提交确认 for both."""
            items, props = dz.conflict_items(t), dz.proposal_items(t)
            if not items and not props:
                return
            editable = t["status"] == "review"
            picks = {c["key"]: {"choice": c["choice"], "text": c["text"]} for c in items + props}

            def heading(text: str, rows: list[dict[str, Any]]) -> None:
                open_ = sum(1 for c in rows if not c["choice"])
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label(text).classes("wb-h2")
                    ui.space()
                    w.chip(*((f"{open_} 处待确认", "amber") if open_ else ("已全部确认", "green")))

            def decide(c: dict[str, Any], options: dict[str, str], said: dict[str, tuple[str, str]], hints: dict[str, str]) -> None:
                """The choice of one row, or what was decided (`said`: choice -> chip) once it cannot be changed."""
                if c["applied"]:
                    w.chip(f"已在第 {c['applied']} 轮按确认修改：{c['text']}", "blue")
                    return
                if not editable or c.get("written"):
                    if c["choice"]:
                        text, tone = said[c["choice"]]
                        w.chip(text + (f"：{c['text']}" if c["text"] else ""), tone)
                    return
                held: dict[str, Any] = {}                    # the text box comes under the choice

                def pick(choice: str, k: str = c["key"]) -> None:
                    picks[k].update(choice=choice)
                    held["box"].set_visibility(choice in hints)
                    held["box"].props(f'placeholder="{hints.get(choice, "")}"')
                ui.radio(options, value=c["choice"] or None, on_change=lambda e: pick(e.value or "")).props("inline")
                held["box"] = ui.input(placeholder=hints.get(c["choice"], ""), value=c["text"],
                                       on_change=lambda e, k=c["key"]: picks[k].update(text=e.value or "")
                                       ).props("outlined dense").classes("w-full")
                held["box"].set_visibility(c["choice"] in hints)

            several = len({c["label"] for c in items + props}) > 1         # one document: its name need not be on every point

            def row(c: dict[str, Any], lines: tuple[tuple[str, str], ...]) -> None:
                ui.label(f"{c['label']} · {c['item']}" if several else c["item"]).classes("wb-point-title")
                with ui.element("div").classes("wb-facts small mb-1"):
                    for k, v in lines:
                        if v:
                            ui.label(k).classes("k")
                            ui.label(v).classes("v")

            def suggestions() -> None:
                heading(f"需要确认的设计建议（{len(props)} 条）", props)
                ui.label("输入文件里没有依据、由 agent 提出的设计。「采用」后去掉正文里的【待评审】标记，成为正式结论；「需要修改」的由 "
                         "agent 按你写的改；暂时定不了的选「保留待定」，正文改标 TBD。全部确认后才能验收通过。").classes("wb-small")
                with w.scroll_box("proposals"):
                    for c in props:
                        with ui.element("div").classes("wb-point"):
                            row(c, (("所在章节", c["section"]), ("建议", c["proposal"]), ("理由", c["reason"])))
                            decide(c, {"ok": "采用", "change": "需要修改", "hold": "保留待定"},
                                   {"ok": ("已采用", "green"), "change": ("需要修改", "amber"), "hold": ("保留待定", "amber")},
                                   {"change": "要改成什么，例如：用 RTOS，任务周期 5 ms / 10 ms", "hold": "还缺什么（可以不填），例如：等平台组确定"})
            waiting = editable and any(not c["choice"] for c in items + props)
            head = "、".join(f"{len(x)} {unit}" for x, unit in ((items, "处冲突"), (props, "条设计建议")) if x)
            # nothing to do here now: one line, the points behind it (user request 2026-12-30)
            done = "已确认" if all(c["choice"] for c in items + props) else "待确认"
            with w.card("gap-3"), nullcontext() if waiting else ui.expansion(f"{done}的事项：{head}").props(
                    'header-class="wb-h2"').classes("w-full wb-fold"):
                if at_step(t) == "revise":
                    ui.label("下面是这一轮修改之前的清单。agent 正按新的输入和修改意见重新核对，改完后更新：不再成立的去掉，"
                             "内容变了的和新增的再请你确认。").classes("wb-small wb-warn")
                if items:
                    heading(f"需要确认的冲突（{len(items)} 处）", items)
                    ui.label({"sad": "输入之间说法不一致的地方，架构文档都以软件需求为准，软件需求没写到的按其他输入文件写。设计和代码不同不在这里确认，由测试发现。逐条确认现在的写法，",
                              "srs": "输入之间说法不一致的地方，需求按系统需求等依据文档写，同一级的文档互相矛盾时采用其中一种。需求和代码不同不在这里确认，由测试发现。逐条确认现在的写法，",
                              }.get(t["kind"], "输入之间说法不一致的地方，文档采用了其中一种。逐条确认现在的写法，") +
                             "或选「需要修改」并写明改成什么，再点「提交确认」：有需要修改的，agent 按确认结果修改后再请你验收；"
                             "全部确认后才能验收通过。").classes("wb-small")
                with w.scroll_box("conflicts"):
                    for c in items:
                        with ui.element("div").classes("wb-point"):
                            row(c, (("软件需求", c["srs"]), ("其他文档", c["document"]), ("文档采用", c["adopted"])))
                            decide(c, {"ok": "确认（保持现在的写法）", "change": "需要修改"},
                                   {"ok": ("确认保持", "green"), "change": ("需要修改", "amber")},
                                   {"change": "要改成什么，例如：超时按系统需求写 300 ms"})
                if props:
                    if items:
                        ui.element("div").classes("w-full mt-4")
                    suggestions()
                if editable:
                    with ui.row().classes("w-full justify-end gap-3"):
                        w.btn("提交确认", lambda: save_conflicts(picks), "primary")

        def save_conflicts(picks: dict[str, dict[str, str]]) -> None:
            try:
                said = flow().confirm_conflicts(did, picks)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify(said + ("；" + kick_note() if "排队" in said else ""), type="positive", multi_line=True)
            body.refresh()

        def feedback_form() -> Any:
            """继续修改: what is wrong and how to change it, with files or pasted screenshots (user request 2026-12-25);
            right under the two choices, opened by 继续修改 (2026-12-29: below 53 conflicts nobody found it)."""
            with ui.column().classes("w-full") as holder:
                with w.card("gap-3"):
                    ui.label("继续修改：填写修改建议").classes("wb-h2")
                    ui.label("写明哪份文档、哪一节或哪个编号有问题，希望怎么改。agent 会在现有文档上只改这些地方，"
                             "改完重新出图、生成 Word 和追溯矩阵，更新同一目录里的文件；冲突和设计建议也会重新核对，再请你验收。").classes("wb-small")
                    text = ui.textarea(placeholder="例如：3.2 节 SWR-012 的超时时间应为 500 ms；删除 4.1 节重复的 CAN 报文表",
                                       value=words["text"], on_change=lambda e: words.update(text=e.value or "")
                                       ).props("outlined autogrow").classes("w-full")
                    files = w.attachment_box({"label": "附件（可选：截图、批注过的文档、补充资料）"})
                    with ui.row().classes("w-full justify-end gap-3"):
                        w.btn("收起", lambda: (words.update(open=False), holder.set_visibility(False)))
                        w.btn("提交修改建议", lambda: send_feedback(text.value or "", files), "primary")
            holder.set_visibility(words["open"])
            return holder

        def review_block(t: dict[str, Any], shown: dict[str, Any]) -> None:
            """待人工验收: two choices, 验收通过 or 继续修改 (user request 2026-12-29: 修改配置 is no answer here)."""
            branch, remote = publishes(t)
            folders = "、".join(dict.fromkeys(dz.out_dir(shown, d) for d in dz.docs_of(t["kind"])))
            in_project = placing.is_placed(t)
            where = (f"文档已放到 {folders}{'，还没有提交' if branch else ''}。" if in_project or not placing.worktree(t)
                     else f"文档还在临时工作目录 {folders}，没有放进项目文件夹。")
            open_ = sum(1 for c in dz.conflict_items(t) if not c["choice"]), sum(1 for c in dz.proposal_items(t) if not c["choice"])
            first = "、".join(f"{n} {unit}" for n, unit in zip(open_, ("处冲突", "条设计建议")) if n)
            with w.banner("待人工验收", where + "请打开文档检查。\n没问题：点「验收通过」"
                          + ("，选择是否推送，然后关闭任务" if remote else "，提交到本地分支并关闭任务" if branch else "，关闭任务")
                          + (f"（先在下面确认 {first}）" if first else "")
                          + "。\n有问题：点「继续修改」填写修改建议，agent 在这份文档上改，改完再请你验收。", "amber"):
                w.btn("验收通过", accept, "primary")
                w.btn("继续修改", lambda: (words.update(open=True), form.set_visibility(True)))
            srs_news(t)
            if placing.worktree(t) and not in_project:
                why = (t.get("placed") or {}).get("problems") or ["这个任务生成时还没有这项功能：点右边的按钮，把文档放到项目文件夹的同一位置（不提交）。"]
                with w.banner("文档没有放进项目文件夹", "\n".join(why), "amber"):
                    w.btn("放到项目文件夹", place_again)
            if t.get("accept_error"):
                with w.banner("没有提交", t["accept_error"], "red"):
                    w.btn("按最新内容重新生成", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
            form = feedback_form()

        def feedback_history(t: dict[str, Any]) -> None:
            """验收记录: every round's feedback, its files and what the agent changed or did not."""
            rounds = t.get("feedback") or []
            if not rounds:
                return
            with w.card("gap-2"):
                ui.label(f"验收记录（{len(rounds)} 轮意见）").classes("wb-h2")
                with w.scroll_box("rounds"):
                    for fb in reversed(rounds):
                        with ui.column().classes("wb-point gap-1"):
                            ui.label(f"第 {fb['round']} 轮意见 · {hm(fb.get('time', ''))}").classes("wb-point-title")
                            ui.label(fb.get("text", "")).classes("wb-pre")
                            for f in fb.get("files") or []:
                                with ui.row().classes("items-center gap-2 no-wrap w-full wb-actions"):
                                    ui.label(Path(f).name).classes("grow wb-small").style("overflow-wrap:anywhere;min-width:0")
                                    w.btn("下载", lambda _=None, p=f: ui.download(p), "link")
                            reply = fb.get("reply")
                            if not reply:
                                ui.label("修改中" if t["status"] in ("queued", "revise") else "还没有修改").classes("wb-muted")
                            else:
                                if reply.get("summary"):
                                    ui.label("修改：" + reply["summary"]).classes("wb-small")
                                for x in reply.get("changes") or []:
                                    ui.label(f"· {x}").classes("wb-small")
                                for x in reply.get("items") or []:
                                    ui.label(f"冲突和建议 · {x}").classes("wb-small")
                                for x in reply.get("not_done") or []:
                                    ui.label(f"⚠ 没有照做：{x}").classes("wb-small wb-warn")
                                if reply.get("notes"):
                                    ui.label(reply["notes"]).classes("wb-small")

        def doc_cards(t: dict[str, Any]) -> None:
            res = t.get("results") or {}
            if dz.is_trace(t["kind"]):
                trace_card(t, res.get(dz.TRACE_KINDS[t["kind"]]) or {})
                return
            # the first summary counts what was there then: after a round of changes, what that round did
            last = next((fb for fb in reversed(t.get("feedback") or []) if (fb.get("reply") or {}).get("summary")), None)
            said = f"第 {last['round']} 轮修改：{last['reply']['summary']}" if last else ""
            for doc in dz.docs_of(t["kind"]):
                if doc != "swdd":
                    doc_card(dz.DOC_NAME[doc], res.get(doc) or {}, said=said)
                    continue
                mods = (res.get("swdd") or {}).get("modules") or {}
                for name, src in dz.module_list(t):
                    doc_card(f"SWDD · {name}", mods.get(name) or {}, src)
                if (res.get("swdd") or {}).get("trace"):
                    with w.card("gap-2"):
                        ui.label("SWDD 追溯矩阵（输出目录下全部模块）").classes("wb-h2")
                        trace_block(res["swdd"]["trace"])

        def trace_card(t: dict[str, Any], r: dict[str, Any]) -> None:
            """只生成追溯矩阵: the matrix, and the 追溯整理 it was filled from (to check what the agent copied)."""
            key, what = {dz.TRACE_ONLY: ("srs", "软件需求文档"), dz.SAD_TRACE: ("sad_doc", "软件架构文档"),
                         dz.SWDD_TRACE: ("swdd_docs", "软件详细设计文档")}[t["kind"]]
            docs = ((t.get("inputs") or {}).get(key) or {}).get("paths") or []
            with w.card("gap-2"):
                ui.label(dz.KIND_TITLE[t["kind"]]).classes("wb-h2")
                if docs:
                    ui.label(f"{what}：" + (docs[0] if len(docs) == 1 else f"{len(docs)} 份")).classes(
                        "wb-small").style("overflow-wrap:anywhere")
                if not r.get("trace_source"):
                    ui.label("等待整理追溯关系").classes("wb-muted")
                    return
                if r.get("summary"):
                    ui.label(r["summary"]).classes("wb-pre")
                with w.rows_box():
                    for d in dz.written_docs(t):            # SWDD: one 追溯整理 per module
                        file_row(d["md"], "追溯整理", look=True, load=False)
                if r.get("trace"):
                    trace_block(r["trace"])
                else:
                    for x in r.get("source_warnings") or []:
                        ui.label(f"⚠ {x}").classes("wb-small wb-warn")
                if r.get("notes"):
                    ui.label(r["notes"]).classes("wb-small")

        def file_row(path: str, kind: str, chip_: tuple[str, str] | None = None, look: bool = False, load: bool = True) -> None:
            w.doc_file(path, kind, [*([("预览", lambda _=None: preview(path))] if look else []),
                                    *([("下载", lambda _=None: ui.download(path))] if load else []),
                                    ("打开文件夹", lambda _=None: open_folder(path))], chip_)

        def remarks(title: str, lines: list[str], key: str, warn: bool = False, open_: bool = False) -> None:
            with w.fold(title, open_, warn), w.scroll_box(key, lines=True):
                for x in lines:
                    ui.label(x).classes("wb-small wb-pre")

        def tbd_list(res: dict[str, Any]) -> dict[str, Any]:
            """What is still open in the document; of a task from before 2026-12-31 read from the document itself."""
            if "tbds" not in res:
                try:
                    text = Path(res["md"]).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                return dz.tbds.listing(text, res.get("new_gaps") or [])
            return res["tbds"]

        def tbd_remarks(found: dict[str, Any], title: str) -> None:
            """The TBDs by who has to answer them, so that they can be asked for (user request 2026-12-31)."""
            n = sum(len(es) for _, es in found["groups"])
            who = "、".join(f"{k} {len(es)}" for k, es in found["groups"])
            with w.fold(f"等别人提供的信息 {n} 项，正文标 TBD {found['count']} 处（{who}）", warn=True), w.scroll_box(f"{title} tbds"):
                for k, entries in found["groups"]:
                    ui.label(f"{k} · {len(entries)} 项").classes("wb-part")
                    for e in entries:
                        with ui.element("div").classes("wb-point"):
                            ui.label(e["item"]).classes("wb-point-title")
                            w.facts([(a, b) for a, b in (
                                ("位置", "；".join(e["places"])), ("影响", e["impact"]), ("查过", e["searched"]),
                                ("原文", e["tbd"] if e["item"] not in e["tbd"] else "")) if b], small=True)

        def trace_check(tr: dict[str, Any]) -> None:
            """The coverage of a 追溯矩阵 as one of the checks."""
            if tr.get("lines") or tr.get("gap_count"):
                w.check_row("追溯覆盖", not tr.get("gap_count"), "\n".join(tr.get("lines") or []) or f"未追溯 {tr['gap_count']} 项")

        def trace_remarks(tr: dict[str, Any]) -> None:
            """What is not traced, to fix in the Markdown."""
            if tr.get("gap_count"):
                remarks(f"未追溯 {tr['gap_count']} 项（回到文档补追溯关系后重新生成）", tr.get("gaps") or [], tr["xlsx"], warn=True)
            if tr.get("warnings"):
                remarks(f"追溯矩阵的提示 {len(tr['warnings'])} 条", tr["warnings"], tr["xlsx"] + " warnings", warn=True, open_=True)

        def trace_block(tr: dict[str, Any]) -> None:
            with w.rows_box():
                file_row(tr["xlsx"], "追溯矩阵")
                trace_check(tr)
                trace_remarks(tr)

        def doc_card(title: str, res: dict[str, Any], source: str = "", said: str = "") -> None:
            """A document of the task (user request 2026-12-30, 整洁一点): what it is, its files, the checks one per line,
            and what the agent and the scripts remarked, folded. `said`: what the last round of changes did."""
            with w.card("gap-3"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label(title).classes("wb-h2")
                    ui.space()
                    if res.get("md") and res.get("units"):
                        w.chip(f"{res['units']} 个单元", "blue")
                    if res.get("tbd") is not None and res.get("md"):
                        w.chip(f"TBD {res.get('tbd', 0)} 处", "amber" if res.get("tbd") else "green")
                if source:
                    ui.label(f"源码：{source}").classes("wb-small").style("overflow-wrap:anywhere")
                if not res.get("md"):
                    ui.label("等待生成").classes("wb-muted")
                    return
                if said or res.get("summary"):
                    ui.label(said or res["summary"]).classes("wb-pre")
                tr = res.get("trace") or {}
                w.part("文件")
                with w.rows_box():
                    file_row(res["md"], "Markdown 源文件", look=True)
                    if res.get("docx"):
                        file_row(res["docx"], "Word 交付文档")
                    if res.get("conflict_list"):
                        n = sum(1 for c in res.get("conflicts") or [] if not dz.review_items.code_only(c))
                        file_row(res["conflict_list"], "冲突清单", (f"{n} 处冲突", "amber") if n else ("没有冲突", "green"))
                    if tr:
                        file_row(tr["xlsx"], "追溯矩阵")
                if res.get("conflict_list_error"):
                    ui.label(res["conflict_list_error"]).classes("wb-small wb-warn")
                gates = res.get("gates") or []
                no_deviation = res.get("deviations") == [] and t_sad_checked()
                if gates or tr.get("lines") or no_deviation:
                    w.part("检查结果")
                    with w.rows_box():
                        trace_check(tr)
                        for g in gates:                      # failed, or not run: with the reason
                            out = "" if g["ok"] is True else g.get("output") or ""
                            w.check_row(g["name"], g["ok"], g.get("text", ""), detail=out if g.get("full") else out[-600:])
                        if no_deviation:
                            w.check_row("与 SAD 核对", True, "没有偏差")
                fixed, open_points = res.get("autofix") or {}, tbd_list(res)
                notes = res.get("docx_notes") or []          # Word differs from the Markdown here: never silent
                hints = [(g["name"], g["hints"]) for g in gates if g.get("hints")]      # what the automatic correction left
                if not (fixed or open_points["groups"] or open_points["others"] or notes or hints or tr.get("gap_count") or tr.get("warnings") or res.get("render_warnings")
                        or res.get("notes")):
                    return
                w.part("核对与说明")
                with w.rows_box():
                    trace_remarks(tr)
                    for name, left in hints:
                        remarks(f"需求、输入输出表、接口图和硬件环境图还有 {len(left)} 处问题", [f"· {x}" for x in left], f"{title} {name}", warn=True)
                    if fixed.get("figure"):
                        remarks("功能间接口图", [fixed["figure"]], f"{title} figure", warn=True, open_=True)
                    if fixed.get("stopped"):
                        remarks("自动核对没有做完", [fixed["stopped"]], f"{title} stopped", warn=True, open_=True)
                    if fixed.get("not_done"):
                        remarks(f"agent 没有改的问题 {len(fixed['not_done'])} 处", [f"· {x}" for x in fixed["not_done"]], f"{title} not_done", warn=True)
                    if notes:
                        remarks(f"Word 按所选模板排版，有 {len(notes)} 处和模板对不上，请核对" if "deviations" in res
                                else f"Word 按所选模板做了 {len(notes)} 处调整，请核对", [f"· {x}" for x in notes], f"{title} docx", warn=True)
                    if open_points["groups"]:
                        tbd_remarks(open_points, title)
                    if open_points["others"]:
                        remarks(f"其他缺口 {len(open_points['others'])} 项（正文没有标 TBD）",
                                [f"· {g['item']}{' —— ' + g['impact'] if g['impact'] else ''}" for g in open_points["others"]], f"{title} gaps", warn=True)
                    if fixed.get("changes"):
                        remarks(f"自动核对时改了 {len(fixed['changes'])} 处", [f"· {x}" for x in fixed["changes"]], f"{title} changes")
                    if res.get("render_warnings"):
                        remarks(f"出图提示 {len(res['render_warnings'])} 条", res["render_warnings"], f"{title} render")
                    if res.get("notes"):
                        remarks("agent 的说明", [res["notes"]], f"{title} notes", open_=True)

        def t_sad_checked() -> bool:
            return bool(((store().load(did).get("inputs") or {}).get("sad_doc") or {}).get("paths"))

        @ui.refreshable
        def body() -> None:
            t = store().load(did)
            s = t["status"]
            seen["sig"] = (s, t.get("updated_at"))
            shown = placing.view(t) if s not in dz.TERMINAL else t       # paths in the project folder once they are there
            with ui.row().classes("w-full items-center wb-taskbar"):
                w.btn("返回任务列表", lambda: ui.navigate.to("/"), icon="chevron_left")
                ui.label(f"{t['id']} {t['title']}").classes("wb-h2 text-2xl")
                w.chip(dz.STATUS_LABEL.get(s, s), dz.STATUS_TONE.get(s, "grey"))
                ui.space()
                if s in ("draft", "queued", "review", "failed", "paused") + dz.AUTO:
                    w.btn("取消任务", cancel, "danger")
            ui.label(f"{t['project'] or t['root']} / {dz.KIND_TITLE[t['kind']]} · 输出到 "
                     + "、".join(dict.fromkeys(dz.out_dir(shown, d) for d in dz.docs_of(t["kind"])))
                     + ("（临时工作目录，待验收时放进项目文件夹的同一位置）" if s in ("queued", "paused") + dz.AUTO and placing.worktree(t)
                        and shown is t else "")).classes("wb-muted")
            with w.card():
                stage_bar(t)
            if s == "draft":                          # configured but not submitted (tasks from before 2026-12-19)
                with w.banner("尚未提交", "配置还没有提交排队。打开配置检查输入，再点「保存并入队」。", "amber"):
                    w.btn("继续配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"), "primary")
            elif s == "paused":
                w.paused_banner(t, dz.STATUS_LABEL.get((t.get("pause") or {}).get("step", ""), ""), go_on,
                                lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
            elif s == "queued" and (why := backend.held(t)):
                w.banner("排队中", why + "，恢复后自动开始。", "blue")
            elif s == "failed":
                with w.banner(*w.stop_reason("生成失败", t.get("fail_reason", "")), "red"):
                    w.btn("重试", retry, "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
                ui.label(f"重试从「{dz.STATUS_LABEL.get(t.get('failed_step', ''), '')}」开始，已生成的文档不重做。"
                         ).classes("wb-small")
            elif s == "cancelled":
                with w.banner("任务已取消", "临时工作目录已删除，开发分支没有改动。" if t.get("work")
                              else "已经写到输出目录的文档保留。", "blue"):
                    w.btn("用这份配置重新生成", lambda: ui.navigate.to(f"/design/new/{new_kind(t)}?from={did}"), "primary")
            elif s == "review":
                review_block(t, shown)
            elif s == "done":
                pub = (t.get("results") or {}).get("published")
                if pub is None:                       # a task from before 2026-12-23 (or for a folder, not a project)
                    text = ("文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"])))
                            + "，不会自动提交；需要时放进仓库提交，再到项目信息里选用。")
                else:
                    where = (("文档在项目文件夹里，" if placing.is_placed(t) else "") + f"副本在 {t['work']['kept']}" if (t.get("work") or {}).get("kept")
                             else "文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"]))))
                    text = (where
                            + (f"，已提交到开发分支 {pub['branch']}（{pub['commit'][:10]}）" + push_text(t) if pub.get("commit")
                               else "，内容和开发分支里的一样，没有新提交"
                               + (push_text(t) if pub.get("pushed") or t.get("push_pending") or pub.get("push_declined") else ""))
                            + ("；已登记到项目信息：" + "、".join(pub["registered"]) if pub.get("registered") else "")
                            + (f"；改前的版本备份在 {pub['backup']}" if pub.get("backup") else "")
                            + (f"\n{pub['note']}" if pub.get("note") else "") + "。")
                with w.banner("已完成" + ("，推送失败" if t.get("push_pending") else ""), text,
                              "amber" if t.get("push_pending") else "blue"):
                    if t.get("push_pending"):
                        w.btn("重新推送", push_now, "primary")
                    elif pub and pub.get("push_declined"):   # none for a task without a project
                        w.btn("推送到远程", push_now)
                    w.btn("重新生成", lambda: ui.navigate.to(f"/design/new/{new_kind(t)}?from={did}"))
            if s != "draft":
                with ui.row().classes("w-full gap-5 wb-cols no-wrap items-start"):
                    with ui.column().classes("gap-5").style("flex:1.4;min-width:0"):
                        conflicts_card(t)              # confirmed one by one before acceptance (2026-12-25)
                        web_inputs.draw(ui, w, t, dz.input_rows(t), flow().project(t), words, extra=dz.updated_rows(t),
                                        missing=dz.missing_labels(t), open_=not t.get("results"))
                        doc_cards(shown)
                        feedback_history(t)
                    with ui.column().classes("gap-5").style("flex:1;min-width:0"):
                        with w.card():
                            ui.label("执行动态").classes("wb-h2")
                            live.clear()
                            if s in dz.AUTO:
                                @ui.refreshable
                                def head() -> None:
                                    live_block(t)
                                head()
                                live["head"] = head.refresh
                            live["log"] = w.activity_log(
                                lambda: backend.task_log(did, t.get("created_at", ""), s if s in dz.AUTO else ""),
                                lambda x: dz.STATUS_LABEL.get(x, x))
                            w.timeline([(f"{hm(h['time'])} {dz.STATUS_LABEL.get(h['to'], h['to'])}", h.get("note", ""))
                                        for h in reversed(t["history"][-8:])])
                            w.models_used(t.get("runs") or [], lambda s: dz.STATUS_LABEL.get(s, s))
                        with w.card():
                            ui.label("任务信息").classes("wb-h2")
                            info = [("当前技能", " → ".join(f"/{dz.DOC_SKILL[d]}" for d in dz.docs_of(t["kind"]))
                                     + ("（追溯整理）" if dz.is_trace(t["kind"]) else "")),
                                    ("所属工程", t.get("project") or "（未绑定工程）"),
                                    *(work_info(t) or [("项目根目录", t["root"] or t["project"])]),
                                    ("交付格式", "追溯矩阵" if dz.is_trace(t["kind"]) else
                                     " + ".join(["Markdown"] + (["Word"] if t.get("word") else [])
                                                + (["追溯矩阵"] if t.get("trace") else [])))]
                            if t["kind"] == "swdd":
                                sad = ((t.get("inputs") or {}).get("sad_doc") or {}).get("paths") or []
                                info += [("文档前缀", dz.doc_prefix(t)), ("模块", f"{len(dz.module_list(t))} 个"),
                                         ("核对 SAD", Path(sad[0]).name if sad else "不核对")]
                            info.append(("文档版本", t.get("version") or "V0.1"))
                            if projects.id_ready(t):
                                info.append(("ID 规则", " / ".join(projects.id_scheme(t).values())))
                            platform = ((t.get("results") or {}).get("sad") or {}).get("platform")
                            if platform:                  # settled by the agent from the inputs: with its grounds
                                info.append(("架构平台", platform))
                            if dz.task_note(t):
                                info.append(("补充说明", dz.task_note(t)))
                            if dz.code_roots(t):
                                info.append(("补充代码", "、".join(Path(p).name or p for p in dz.code_roots(t))))
                            if t["kind"] != "swdd" and not dz.is_trace(t["kind"]):
                                info.append(("TBD 缺口", f"{sum(1 for r in dz.gap_rows(t) if r['choice'] == 'tbd')} 项"))
                            w.facts(info)
                            work_open_button(w, t)

        with w.page("loose"):
            body()

        def tick() -> None:
            if live.get("hold"):
                return
            t = store().load(did)
            if (t["status"], t.get("updated_at")) != seen["sig"]:
                body.refresh()
            elif t["status"] in dz.AUTO:             # the box is added to, not redrawn: it stays where it was scrolled
                for go in live.values():
                    go()
        ui.timer(5.0, tick)
