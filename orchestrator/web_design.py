"""设计板块 pages (UI v5 pages 19-27, without 28 关联到工程: the user commits the documents himself):
新建设计 (one tab per kind: inputs, scope decisions folded, 提交并入队 in one step), the task page (progress,
result, failure, with every document it wrote). The task list is the shared 任务列表 of every board
(web_pages.list_page); /design and the old 设计文档 page only lead there. 软件详细设计 (2026-12-19) picks
modules instead of documents and has one result per module.

The building blocks (frame, card, btn, ...) come from web_pages.register_pages, passed in as `w`."""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from orchestrator import design as dz
from orchestrator import folder_picker, projects
from orchestrator import webdata as wd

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
        return (t.get("fail_reason") or "")[:24]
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

    def remembered(root: str) -> dict[str, Any]:
        """The scope decisions last made for this root folder."""
        got = dz.load_decisions(backend.home, dz.scope_key({"root": root})) if root else {}
        return {k: v for k, v in got.items() if k in dz.DECISIONS}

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
        pname = w.page_project(own_project)
        cur = backend.cfg()["projects"].get(pname or "") or {}
        st: dict[str, Any] = {
            "root": base["root"] if base else "", "title": base["title"] if base else "",
            "output": {d: dz.out_dir(base, d) for d in dz.docs_of(kind)} if base else {d: "" for d in dz.docs_of(kind)},
            # documents are delivered in Word, with their Markdown source; matrices in Excel (user rule 2026-12-25):
            # no 交付格式 choice any more
            "word": not dz.is_trace(kind), "trace": bool(base.get("trace")) if base else bool(trace),
            "inputs": dict(base.get("inputs") or {}) if base else {}, "error": "", "autosar": "", "busy": False,
            "prefix": base.get("prefix", "") if base else "", "remember": True, "scope_box": None,
            "ids": projects.id_scheme(base) if base else {},
            "version": (base.get("version") or "V0.1") if base else "V0.1",
            "targets": {}, "auto": {"title": "", "prefix": ""}}   # what the page filled in itself
        trace_only = dz.is_trace(kind)                    # 只生成追溯矩阵 (SRS 2026-12-24, SAD / SWDD 2026-12-25)
        base_doc = dz.TRACE_KINDS.get(kind, kind)         # the tab: 软件需求 / 软件架构 / 软件详细设计
        if trace_only:
            st["word"], st["trace"] = False, True
        st["root"] = Path(cur["repo"]).as_posix() if cur.get("repo") else ""
        st["ids"] = projects.id_scheme(cur)            # the ID rule of the task's project (项目信息)
        editing = base if (base and edit and base["kind"] == kind and base["status"] in ("draft", "failed", "cancelled", "review")) else None
        # scope decisions: the ones remembered for the root, under the task's own; the ones changed on this page
        # survive a scan of another root
        own = dict(base.get("decisions") or {}) if base else {}
        st["touched"] = set(own)
        st["decisions"] = {**remembered(st["root"]), **own}
        has_scope = bool(dz.decision_keys(kind, {"code_root": {"paths": ["*"]}}))
        submit_text = "保存并入队" if editing else "提交并入队"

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
            st["busy"], st["error"], st["autosar"] = False, res["error"], res["autosar"]
            st["inputs"] = dz.merge_scan(st["inputs"], res["inputs"])
            bind()                                    # the SRS / SAD rows: 项目信息's, not what the scan found
            for key, path in dz.remembered_templates(backend.home).items():   # company forms live outside the project
                row = st["inputs"].get(key)
                if row is not None and not row.get("paths") and len(row.get("candidates") or []) <= 1:
                    row.update(paths=[path], source="上次使用")
            st["decisions"] = {**remembered(st["root"]),
                               **{k: v for k, v in st["decisions"].items() if k not in dz.DECISIONS or k in st["touched"]}}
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
            else:
                row["paths"] = (row.get("paths") or []) + [p] if add and spec.get("multi") else [p]
            row["source"] = "手动选择"
            inputs_table.refresh()

        def set_picked(key: str, value: Any) -> None:
            """The modules chosen in the multiple choice (not refreshing the table keeps its menu open)."""
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            row["paths"], row["source"] = list(value or []), "手动选择"
            pick_chip.refresh()
            actions.refresh()

        def choose_candidate(key: str, value: str) -> None:
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            row["paths"], row["source"] = ([value] if value else []), ("脚本匹配" if value else "")
            inputs_table.refresh()

        def remove_input(key: str, path: str) -> None:
            st["inputs"][key] = dz.remove_path(st["inputs"].get(key) or {}, path)
            inputs_table.refresh()

        def set_choice(key: str, choice: str, table: bool = False) -> None:
            """处理方式 of a missing optional file (a row of the input table) or of a scope decision."""
            st["decisions"].setdefault(key, {})["choice"] = choice
            st["touched"].add(key)
            if table:
                inputs_table.refresh()
            else:
                scope.refresh()

        def set_text(key: str, text: str) -> None:
            st["decisions"].setdefault(key, {})["text"] = text
            st["touched"].add(key)
            scope_head()
            actions.refresh()

        async def submit() -> None:
            root = st["root"]
            bind()                                    # 项目信息 as it is now
            st["title"] = (title_in.value or "").strip()
            st["prefix"] = (prefix_in.value or "").strip() if prefix_in is not None else ""
            probs = problems()
            if probs:
                ui.notify("；".join(probs), type="warning", multi_line=True)
                actions.refresh()
                return
            if st["word"]:                            # a company form must be the version the skill is aligned with
                for doc in dz.docs_of(kind):
                    tpl = next(iter((st["inputs"].get(dz.TEMPLATE_KEY[doc]) or {}).get("paths") or []), "")
                    if tpl:
                        bad = await run.io_bound(dz.check_template, doc, tpl)
                        if bad:
                            ui.notify("；".join(bad), type="warning", multi_line=True, timeout=0, close_button="知道了")
                            return
                dz.remember_templates(backend.home, st["inputs"])
            outs = {d: Path(v).as_posix() for d, v in draft()["output_dirs"].items()}
            extra = {"prefix": st["prefix"]} if prefix_in is not None else {}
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
            try:
                flow().confirm(t["id"], decisions, st["remember"])
            except dz.ActionError as e:               # e.g. a file removed meanwhile: the task stays a draft
                ui.notify(str(e), type="warning", multi_line=True)
                ui.navigate.to(f"/design/new/{kind}?from={t['id']}&edit=1")
                return
            ui.notify(f"{t['id']} 已提交，开始排队生成；" + backend._kick(backend.home), type="positive", multi_line=True)
            ui.navigate.to(f"/design/{t['id']}")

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
                    b = w.btn(submit_text, submit, "primary")
                    b.set_enabled(not probs)
                    if probs:
                        ui.tooltip(tip).classes("wb-pre text-sm")

        @ui.refreshable
        def inputs_table() -> None:
            if st["busy"]:
                with ui.row().classes("items-center gap-3"):
                    ui.spinner()
                    ui.label("正在用脚本扫描目录…").classes("wb-muted")
                return
            if st["error"]:
                w.banner("脚本识别失败", st["error"] + "。可以重试，或逐项手动选择文件。", "red")
            required = set(dz.required_inputs(kind, st["word"], st["trace"]))
            with ui.element("div").classes("w-full overflow-auto"):
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("资料名称", "文件或目录", "来源 / 状态", "操作"):
                            with ui.element("th"):
                                ui.label(h)
                    if kind == "joint":
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label("软件需求规范 SRS *").classes("font-bold")
                            with ui.element("td"):
                                ui.label("自动引用本次生成的 SRS")
                            with ui.element("td"):
                                w.chip("步骤传递", "blue")
                            with ui.element("td"):
                                ui.label("—")
                    for key in dz.shown_inputs(kind, st["trace"], st["word"]):
                        spec, row = dz.INPUTS[key], st["inputs"].get(key) or {}
                        paths, cands = row.get("paths") or [], row.get("candidates") or []
                        if spec.get("pick"):
                            pick_row(key, spec, row, paths, cands, key in required)
                            continue
                        # read-only: 项目信息's (user request 2026-12-23); 只生成追溯矩阵 starts from it, may change it
                        if key in dz.PROJECT_INPUTS and not trace_only:
                            project_row(key, spec, paths, key in required)
                            continue
                        # optional, nothing found, no fixed consequence: TBD or 本期不涉及, chosen per row (user
                        # decision 2026-12-19)
                        choosable = (not paths and len(cands) <= 1 and key not in required
                                     and not dz.missing_text(kind, key) and kind != "swdd")
                        choice = dz.input_choice(st["decisions"], key)   # 功能安全设计要求: HARA decided here
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(spec["label"] + (" *" if key in required else "")).classes("font-bold wb-nowrap")
                            with ui.element("td"):
                                if paths:
                                    for p in paths:
                                        with ui.row().classes("items-center gap-1 no-wrap"):
                                            ui.label(rel(p)).classes("wb-small").style(
                                                "color:var(--text);overflow-wrap:anywhere").tooltip(p)
                                            ui.button(icon="close", on_click=lambda _=None, k=key, q=p: remove_input(k, q)
                                                      ).props("flat round dense size=xs").classes("wb-remove").tooltip("移除这个文件")
                                elif len(cands) > 1:
                                    ui.select({"": f"{len(cands)} 个候选，请选择", **{c: c for c in cands}}, value="",
                                              on_change=lambda e, k=key: choose_candidate(k, e.value)).props(
                                        "outlined dense").classes("w-full")
                                elif choosable:
                                    ui.select({"tbd": "未找到 · 标 TBD（相关内容待补充）", "na": "未找到 · 本期不涉及"},
                                              value=choice, on_change=lambda e, k=key: set_choice(k, e.value, table=True)
                                              ).props("outlined dense").classes("w-full").style("min-width:260px")
                                    if spec.get("hint"):
                                        ui.label(spec["hint"]).classes("wb-small")
                                elif dz.missing_text(kind, key) and key not in required:
                                    ui.label(f"未找到：{dz.missing_text(kind, key)}").classes("wb-muted")
                                    if spec.get("hint") and not trace_only:   # the text above says it
                                        ui.label(spec["hint"]).classes("wb-small")
                                elif trace_only:      # the hints are about generating (the SAD of an SWDD: a deviation check)
                                    ui.label("项目信息里没有登记，请选择文件" if key in dz.PROJECT_INPUTS else "未找到"
                                             ).classes("wb-muted")
                                else:
                                    ui.label(spec.get("hint") or "未找到").classes("wb-muted")
                            with ui.element("td"):
                                if paths:
                                    src_ = row.get("source") or "手动选择"
                                    w.chip(src_ if not spec.get("multi") or len(paths) == 1 else f"已选 {len(paths)} 份",
                                           SOURCE_TONE.get(src_, "blue"))
                                elif len(cands) > 1:
                                    w.chip("多个候选", "amber")
                                elif choosable:
                                    w.chip("标 TBD" if choice == "tbd" else "本期不涉及",
                                           "amber" if choice == "tbd" else "grey")
                                elif key not in required:
                                    w.chip("可选", "grey")
                                else:
                                    w.chip("缺少必需", "red")
                            with ui.element("td"):
                                with ui.row().classes("gap-1 no-wrap wb-actions"):
                                    what = "选择目录" if spec.get("dir") else ("更换文件" if paths else "选择文件")
                                    w.btn(what, lambda _=None, k=key: pick_input(k), "link")
                                    if spec.get("multi") and paths:
                                        w.btn("添加", lambda _=None, k=key: pick_input(k, add=True), "link")
            if st["autosar"]:
                ui.label(f"脚本发现 AUTOSAR 迹象：{st['autosar']}（在下方「范围决定」里确认是否采用 AUTOSAR）"
                         ).classes("wb-small")
            scope.refresh()
            actions.refresh()

        def project_row(key: str, spec: dict[str, Any], paths: list[str], required_: bool) -> None:
            """An input taken from 项目信息 (the registered SRS / SAD): shown, changed only there."""
            with ui.element("tr"):
                with ui.element("td"):
                    ui.label(spec["label"] + (" *" if required_ else "")).classes("font-bold wb-nowrap")
                with ui.element("td"):
                    if paths:
                        ui.label(rel(paths[0])).classes("wb-small").style("color:var(--text);overflow-wrap:anywhere"
                                                                           ).tooltip(paths[0])
                    else:
                        ui.label("项目信息里没有登记" + ("" if required_ else "：不核对")).classes(
                            "wb-warn" if required_ else "wb-muted")
                with ui.element("td"):
                    w.chip("项目信息" if paths else ("缺少必需" if required_ else "可选"),
                           "blue" if paths else ("red" if required_ else "grey"))
                with ui.element("td"):
                    with ui.row().classes("gap-1 no-wrap wb-actions"):
                        w.btn("在项目信息里修改" if paths else "去项目信息登记", lambda: ui.navigate.to("/project"), "link")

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
            """Where the documents go: 项目信息's (read-only, user decisions 2026-12-23)."""
            branch = cur.get("target_branch") or ""
            if trace_only:
                xlsx = dz.trace_path({**draft(), "title": st["title"] or dz.KIND_TITLE[kind]}, base_doc).as_posix()
                named = {"srs": "文件名跟随所选的软件需求文档", "sad": "文件名跟随所选的软件架构文档",
                         "swdd": "放在项目信息的软件详细设计目录，文件名用文档前缀"}[base_doc]
                with w.labeled(dz.KIND_TITLE[kind]):
                    w.readonly_box(f"{rel(xlsx)}：按追溯矩阵模板生成，{named}；已有的改前备份")
            for d in () if trace_only else dz.docs_of(kind):
                out = st["output"].get(d) or ""
                if d == "swdd":
                    text = f"{rel(out) or out}/<模块>/：项目信息的软件详细设计目录；已有的原地更新，改前备份"
                elif st["targets"].get(d):
                    text = f"{rel(st['targets'][d])}：更新项目信息登记的这份文档，改前备份；同名 Word 覆盖"
                else:
                    names = dz.out_names({'title': st['title'] or dz.KIND_TITLE[kind]}, d)
                    # a document already there is updated, a Word file converted first (user decision 2026-12-26);
                    # judged on the development branch, which the task checks out
                    there = ("已有这份文档：在它的基础上更新，改前备份；" if on_branch(f"{out}/{names['md']}") else
                             "已有同名 Word 文档：先转成 Markdown，再在它的基础上更新，Word 重新生成（改前备份）；"
                             if on_branch(f"{out}/{names['docx']}") else "")
                    text = (f"{rel(out) or out}/{names['md']}（和同名 .docx）：" + there
                            + ("项目信息里还没有登记；工程写在 projects.yaml 里，生成后不自动登记，请手动更新"
                               if pname in backend.handwritten() else "项目信息里还没有登记，生成后自动登记"))
                with w.labeled(dz.DOC_NAME[d]):
                    w.readonly_box(text)
            ui.label(f"完成后提交到开发分支 {branch}，工程有远程时推送；备份在任务的运行目录。路径要改请到「项目信息」。"
                     if branch else "路径要改请到「项目信息」。").classes("wb-small")

        @ui.refreshable
        def pick_chip(key: str = "modules") -> None:
            row = st["inputs"].get(key) or {}
            n, cands = len(row.get("paths") or []), row.get("candidates") or []
            if n:
                w.chip(f"已选 {n} 个", "blue")
            else:
                w.chip(f"识别到 {len(cands)} 个，请选择" if cands else "缺少必需", "amber" if cands else "red")

        def pick_row(key: str, spec: dict[str, Any], row: dict[str, Any], paths: list[str], cands: list[str],
                     required_: bool) -> None:
            """软件详细设计's modules: a multiple choice of the module folders found, plus 添加目录."""
            with ui.element("tr"):
                with ui.element("td"):
                    ui.label(spec["label"] + (" *" if required_ else "")).classes("font-bold wb-nowrap")
                with ui.element("td").style("min-width:360px"):
                    opts = {c: rel(c) for c in dict.fromkeys(cands + paths)}
                    if opts:
                        ui.select(opts, multiple=True, value=paths, with_input=True,
                                  on_change=lambda e, k=key: set_picked(k, e.value)).props(
                            'outlined dense use-chips placeholder="选择模块"').classes("w-full")
                    else:
                        ui.label("没有识别到模块，可以手动添加模块目录").classes("wb-muted")
                with ui.element("td"):
                    pick_chip(key)
                with ui.element("td"):
                    with ui.row().classes("gap-1 no-wrap wb-actions"):
                        w.btn("添加目录", lambda _=None, k=key: pick_input(k, add=True), "link")

        def scope_rows() -> list[dict[str, Any]]:
            return [r for r in dz.gap_rows(draft()) if r["kind"] == "decision"]

        def scope_head() -> None:
            """The folded section's title: how many decisions, how many still to settle."""
            box = st["scope_box"]
            if box is None:
                return
            rows = scope_rows()
            left = [r for r in rows if not r["choice"] or (r["choice"] == "decision" and not (r["text"] or "").strip())]
            box.text = f"范围决定（{len(rows)} 项" + (f"，{len(left)} 项待确认）" if left else "，已全部指定）")
            box.props(f'header-class="{"wb-warn font-bold" if left else "font-bold"}"')

        @ui.refreshable
        def scope() -> None:
            """Scope decisions (功能安全、NVM、AUTOSAR …) on the same page, folded (user decision 2026-12-19); prefilled
            with the ones last made for this root."""
            if not has_scope:
                return
            scope_head()
            ui.label("标 TBD 的内容会在文档里注明待补充，选「本期不涉及」的记为 NA，决策写进架构决策记录。"
                     "预填的是这个根目录上次的选择。").classes("wb-small")
            with ui.element("div").classes("w-full overflow-auto"):
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("决策项", "处理方式", "说明"):
                            with ui.element("th"):
                                ui.label(h)
                    for r in scope_rows():
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(r["label"]).classes("font-bold wb-nowrap")
                            with ui.element("td").style("min-width:300px"):
                                opts = {"tbd": "标 TBD", "na": "本期不涉及", "decision": "填写决策"}
                                ui.select({"": "请选择", **opts} if not r["choice"] else opts, value=r["choice"],
                                          on_change=lambda e, k=r["key"]: set_choice(k, e.value)).props(
                                    "outlined dense").classes("w-full")
                                if r["choice"] == "decision":
                                    ui.input(placeholder="、".join(r.get("examples") or ()) or "写下决定",
                                             value=r["text"], on_change=lambda e, k=r["key"]: set_text(k, e.value or "")
                                             ).props("outlined dense").classes("w-full mt-1")
                            with ui.element("td"):
                                ui.label(r.get("hint") or "").classes("wb-small")
            ui.checkbox("记录本次范围决定，在同一根目录的后续设计中复用", value=st["remember"],
                        on_change=lambda e: st.update(remember=bool(e.value)))
            actions.refresh()

        scanned = any(k not in dz.PROJECT_INPUTS for k in st["inputs"])     # before bind() adds the 项目信息 rows
        bind()
        skills = " → ".join(f"/{dz.DOC_SKILL[d]}" for d in dz.docs_of(kind))
        back_to = f"/design/{base['id']}" if base else ""
        with w.page():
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
                ui.space()
                w.btn("脚本扫描目录", do_scan, icon="search")   # the submit is at the bottom right only (user 2026-12-20)
            with w.card("gap-5"):
                prefix_in = None
                with w.section("任务", first=True):
                    with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(3,1fr)"):
                        with w.labeled("所属工程", hint="默认上次使用的工程；换工程会按它的项目信息重新加载"):
                            w.project_picker(pname, locked=bool(editing))
                        with w.labeled("项目根目录", "w-full col-span-2",
                                       hint="所属工程的仓库，" + ("从这里识别模块" if kind == "swdd" else "脚本从这里开始识别输入文件")):
                            w.readonly_box(st["root"] or "未设置工程")
                        with w.labeled("任务名称", hint="用作文档标题和文件名"):
                            title_in = ui.input(placeholder="例如：诊断服务", value=st["title"],
                                                on_change=lambda e: st.update(title=e.value or "")).props(
                                "outlined dense").classes("w-full")
                        # the 追溯矩阵 gets no document version (only its revision history line)
                        with w.labeled("文档版本", "w-full hidden" if trace_only else "w-full",
                                       hint="写进 Word 的页眉和修订记录；草稿用 0.Y，如 V0.1"):
                            ui.input(placeholder="V0.1", value=st["version"],
                                     on_change=lambda e: (st.update(version=(e.value or "").strip()), actions.refresh())
                                     ).props("outlined dense").classes("w-full")
                        if kind in ("swdd", dz.SWDD_TRACE):
                            with w.labeled("文档前缀", "w-full col-span-2",
                                           hint="文件名：前缀_模块_Software_Detailed_Design_Document_EN.md" if kind == "swdd"
                                           else "追溯矩阵的文件名：前缀_SWDD_追溯矩阵.xlsx"):
                                prefix_in = ui.input(placeholder="默认用工程名", value=st["prefix"],
                                                     on_change=lambda e: st.update(prefix=e.value or "")).props(
                                    "outlined dense").classes("w-full")
                    if base_doc in ("srs", "sad", "swdd"):
                        # 生成内容 (user request 2026-12-25): the document, the 追溯矩阵 or both, at least one. Only
                        # the matrix is its own kind (<doc>_trace, from the existing document); both is the document
                        # with trace=True
                        what = {"srs": "只勾追溯矩阵时，用已有的软件需求文档生成它与系统需求、系统架构的追溯矩阵",
                                "sad": "只勾追溯矩阵时，用已有的软件架构文档生成它与软件需求的追溯矩阵",
                                "swdd": "只勾追溯矩阵时，用已有的详细设计文档生成它们与软件架构的追溯矩阵"}[base_doc]
                        with w.labeled("生成内容", hint="至少选一项；两项都勾时先生成文档，再按它生成追溯矩阵。" + what):
                            with ui.row().classes("items-center gap-6"):
                                doc_box = ui.checkbox(dz.DOC_NAME[base_doc], value=not trace_only)
                                trace_box = ui.checkbox("追溯矩阵（.xlsx）", value=trace_only or st["trace"])

                            def pick_content(_=None) -> None:
                                d, tr = bool(doc_box.value), bool(trace_box.value)
                                if not d and not tr:          # at least one: undo the untick
                                    ui.notify("生成内容至少选一项", type="warning")
                                    (trace_box if trace_only else doc_box).set_value(True)
                                    return
                                if d and not trace_only:      # the same kind: the matrix on or off
                                    st["trace"] = tr
                                    inputs_table.refresh()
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
                    with w.labeled("ID 规则", "w-full hidden" if trace_only else "w-full"):   # no new IDs
                        ids_text = (f"{st['ids']['product']} / {st['ids']['project']}，新文档的编号如 "
                                    f"{st['ids']['product']}-{dz.ID_AREA[kind]}-{st['ids']['project']}-"
                                    f"{'<组件>' if kind == 'sad' else '<模块>'}-00001；在「项目信息」里修改"
                                    if projects.id_ready({"ids": st["ids"]}) else
                                    "所属工程还没有设置 ID 规则（产品英文名缩写、平台/客户+项目名称），请先到「项目信息」填写")
                        ui.label(ids_text).classes("wb-small" if projects.id_ready({"ids": st["ids"]}) else "wb-small wb-warn")
                with w.section("模块与资料" if kind == "swdd" else "输入文档",
                               "模块按模块根目录识别（项目信息里设置，没设置时自动识别），每个模块单独生成一份 SWDD"
                               if kind == "swdd" else "自动识别仅用本地脚本，也可以直接选择文件；没找到的可选资料逐行选择处理方式"):
                    inputs_table()
                    if has_scope:
                        st["scope_box"] = ui.expansion("范围决定").classes("w-full wb-scope")
                        with st["scope_box"]:
                            scope()
                with w.section("输出", "追溯矩阵以 Excel 交付，按追溯矩阵模板生成" if trace_only else
                               "文档以 Word 交付，同时生成 Markdown 源文件（Word 由它生成，改文档改它）；选了公司模板时套用"
                               "模板的封面、修订页和样式，不选按内置版式生成。追溯矩阵以 Excel 交付，需要对应的追溯矩阵模板"):
                    outputs()
                    if not trace_only:
                        tools = [x for x in dz.tools_status(backend.home, backend.cfg(), kind) if not x[1]]
                        if tools:
                            w.banner("Word 输出缺少工具", "；".join(f"{t}：{n}" for t, _, n in tools), "amber")
                    for t_, ok_, n_ in dz.gen_tools_status(kind):
                        if not ok_:
                            w.banner(f"缺少 {t_}", n_, "amber")
                ui.separator()
                ui.label(("追溯矩阵覆盖输出目录下的全部模块。提交后按顺序为每个模块生成一份 SWDD，已有的原地更新。")
                         if kind == "swdd" else
                         (f"提交后 agent 只整理{dz.TRACE_SKILL_TEXT.get(kind, '')}里已经写明的追溯关系（不推断、不改文档），"
                          "工作台再到原文核对编号、按模板生成追溯矩阵；没有写追溯关系的条目在矩阵里列为未追溯。") if trace_only
                         else "提交前核对 Word 模板的版本。提交后直接排队生成；生成中发现的新缺口标 TBD，在结果里列出。"
                         ).classes("wb-muted")
                with ui.row().classes("w-full justify-end items-center gap-3"):      # like the development pages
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
        steps.append(("人工验收", ("review", "revise")))
        s = t["status"]
        cur = s if s not in ("failed",) else (t.get("failed_step") or "")
        if s == "queued" and t.get("resume_to"):        # back in the queue for a later step (重试, 按意见修改)
            cur = t["resume_to"]
        order = [x for _, states in steps for x in states]
        idx = len(steps) if s == "done" else next((i for i, (_, st_) in enumerate(steps) if cur in st_),
                                                    1 if s == "queued" else 0)
        html = ['<div class="wb-stages">']
        for i, (name, _) in enumerate(steps):
            cls = "done" if i < idx else "current" if i == idx and s not in ("cancelled",) else ""
            tone = (" tone-red" if s == "failed" and i == idx else
                    " tone-amber" if s in ("draft", "review") and i == idx else "")
            dot = "✓" if cls == "done" else ""
            html.append(f'<div class="wb-stage {cls}{tone}"><div class="dot">{dot}</div><div class="name">{name}</div></div>')
        html.append("</div>")
        del order
        ui.html("".join(html), sanitize=False).classes("w-full")

    def activity(did: str, lines: int = 6) -> list[str]:
        """The agent's latest actions while the task is in an agent step (from the running loop's log)."""
        from orchestrator.lock import InstanceLock
        logs = sorted(backend.home.runs.glob("loop-*.log"))
        if not logs or not InstanceLock.holder(backend.home.lock):
            return []
        text = logs[-1].read_text(encoding="utf-8", errors="replace").splitlines()
        start = max((i for i, x in enumerate(text) if did in x), default=-1)
        if start < 0:
            return []
        return [x.strip() for x in text[start + 1:] if re.match(r"\s+\d\d:\d\d:\d\d agent\d ", x)][-lines:]

    def short_paths(text: str) -> str:
        """A file's name for its full path (the worktree paths filled the line)."""
        return re.sub(r"\b[A-Za-z]:(?:[\\/][^\s\\/（]+)*[\\/]([^\s\\/（]+)", r"\1", text)

    def live_block(t: dict[str, Any]) -> None:
        """While a step runs: how long it has taken, when the agent last did something and whether it is there, then
        its latest actions in words (user request 2026-12-24: a long generation looked stuck)."""
        from orchestrator.lock import InstanceLock
        s = t["status"]
        c = step_clock(backend.home.runs, t)
        agent_step = s in dz.AGENT_STEPS
        bits = [f"{dz.STATUS_LABEL.get(s, s)} · 已用 {duration_text(c['elapsed'])}"]
        if agent_step:
            if c["idle"] is not None:
                bits.append(f"最近一次动作：{duration_text(c['idle'])}前")
            bits.append("agent 运行中" if c["running"] else "agent 未在运行")
        ui.label(" · ".join(bits)).classes("font-bold wb-small")
        quiet = c["idle"] if c["idle"] is not None else c["elapsed"]
        timeout = (backend.cfg().get("timeouts") or {}).get(s, dz.DEFAULT_TIMEOUT_S)
        if agent_step and c["running"] and quiet >= 180:
            ui.label("agent 一次写出较长的内容（整份文档或生成脚本）时，这段时间不会有新动作；进程仍在运行，不是卡住。"
                     f"本步超过 {duration_text(timeout)}没有结束会被停止。").classes("wb-small wb-warn")
        elif agent_step and not c["running"] and c["elapsed"] > 60 and not InstanceLock.holder(backend.home.lock):
            ui.label("后台编排程序没有在运行，任务不会继续：回到任务列表按提示启动。").classes("wb-small wb-warn")
        for r in wd.parse_activity(activity(t["id"], lines=40), backend.agent_names(), keep=8):
            ui.label(f"{r['time']} {r['verb']} {short_paths(r['target'])}".rstrip()).classes("wb-small").style(
                "overflow-wrap:anywhere")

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
            with w.page():
                w.error_box(f"没有这个设计任务：{did}")
            return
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

        def cancel() -> None:
            w.confirm_dialog(f"取消 {did}", [CANCEL_TEXT, "正在生成时会先结束 agent。"],
                             "确认取消", lambda: (ui.notify(flow().cancel(did), type="info"), body.refresh()), "danger")

        def accept() -> None:
            t = store().load(did)
            branch = (t.get("work") or {}).get("branch") or ""
            what = (f"文档提交到开发分支 {branch}，并推送到远程；新的 SRS / SAD 登记到项目信息。任务随后关闭。" if branch
                    else "任务随后关闭（没有所属工程：文档已在输出目录，不提交）。")
            def go() -> None:
                try:
                    ui.notify(flow().accept(did), type="positive", multi_line=True)
                except dz.ActionError as e:
                    ui.notify(str(e), type="warning", multi_line=True)
                body.refresh()
            w.confirm_dialog(f"验收通过 {did}", ["确认文档没有问题？", what], "验收通过", go)

        def send_feedback(text: str, files: list[tuple[str, bytes]]) -> None:
            try:
                said = flow().feedback(did, text, files)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify(said + "；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def conflicts_card(t: dict[str, Any]) -> None:
            """需要确认的冲突 (user request 2026-12-25): the documents follow the code; every place where the inputs
            disagree is confirmed here before acceptance -- kept as written, or changed (a round of feedback)."""
            items = dz.conflict_items(t)
            if not items:
                return
            editable = t["status"] == "review"
            picks = {c["key"]: {"choice": c["choice"], "text": c["text"]} for c in items}
            open_ = sum(1 for c in items if not c["choice"])
            with w.card("gap-3"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label(f"需要确认的冲突（{len(items)} 处）").classes("wb-h2")
                    ui.space()
                    if open_:
                        w.chip(f"{open_} 处待确认", "amber")
                    else:
                        w.chip("已全部确认", "green")
                ui.label("输入之间说法不一致的地方：SRS 按系统需求等依据文档写，SAD 有代码时按代码写，文档之间矛盾时采用其中一种。逐条确认现在的写法，"
                         "或选「需要修改」并写明改成什么，再点「提交确认」：有需要修改的，agent 按确认结果修改后再请你验收；"
                         "全部确认后才能验收通过。").classes("wb-small")
                for c in items:
                    with ui.element("div").classes("w-full").style(
                            "border-top:1px solid var(--line);padding-top:10px"):
                        ui.label(f"{c['label']} · {c['item']}").classes("font-bold").style("overflow-wrap:anywhere")
                        for k, v in (("代码", c["code"]), ("其他文档", c["document"]), ("文档采用", c["adopted"])):
                            if v:
                                ui.label(f"{k}：{v}").classes("wb-small").style("overflow-wrap:anywhere")
                        if c["applied"]:
                            w.chip(f"已在第 {c['applied']} 轮按确认修改：{c['text']}", "blue")
                            continue
                        if not editable:
                            if c["choice"]:
                                w.chip("确认保持" if c["choice"] == "ok" else f"需要修改：{c['text']}",
                                       "green" if c["choice"] == "ok" else "amber")
                            continue
                        held: dict[str, Any] = {}            # the text box comes under the choice
                        ui.radio({"ok": "确认（保持现在的写法）", "change": "需要修改"}, value=c["choice"] or None,
                                 on_change=lambda e, k=c["key"], b=held: (picks[k].update(choice=e.value or ""),
                                                                         b["box"].set_visibility(e.value == "change"))
                                 ).props("inline")
                        held["box"] = ui.input(placeholder="要改成什么，例如：超时按系统需求写 300 ms", value=c["text"],
                                               on_change=lambda e, k=c["key"]: picks[k].update(text=e.value or "")
                                               ).props("outlined dense").classes("w-full")
                        held["box"].set_visibility(c["choice"] == "change")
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

        def feedback_form() -> None:
            """验收不通过: what is wrong and how to change it, with files or pasted screenshots (user request 2026-12-25)."""
            with w.card("gap-3"):
                ui.label("有问题：填写反馈意见").classes("wb-h2")
                ui.label("写明哪份文档、哪一节或哪个编号有问题，希望怎么改。agent 会在现有文档上只改这些地方，"
                         "改完重新出图、生成 Word 和追溯矩阵，再回到待验收。").classes("wb-small")
                text = ui.textarea(placeholder="例如：3.2 节 SWR-012 的超时时间应为 500 ms；删除 4.1 节重复的 CAN 报文表"
                                   ).props("outlined autogrow").classes("w-full")
                files = w.attachment_box({"label": "附件（可选：截图、批注过的文档、补充资料）"})
                with ui.row().classes("w-full justify-end"):
                    w.btn("提交意见并修改", lambda: send_feedback(text.value or "", files), "primary")

        def feedback_history(t: dict[str, Any]) -> None:
            """验收记录: every round's feedback, its files and what the agent changed or did not."""
            rounds = t.get("feedback") or []
            if not rounds:
                return
            with w.card("gap-2"):
                ui.label(f"验收记录（{len(rounds)} 轮意见）").classes("wb-h2")
                for fb in reversed(rounds):
                    ui.label(f"第 {fb['round']} 轮意见 · {hm(fb.get('time', ''))}").classes("font-bold")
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
                        for x in reply.get("not_done") or []:
                            ui.label(f"⚠ 没有照做：{x}").classes("wb-small wb-warn")
                        if reply.get("notes"):
                            ui.label(reply["notes"]).classes("wb-small")
                    ui.separator()

        def doc_cards(t: dict[str, Any]) -> None:
            res = t.get("results") or {}
            if dz.is_trace(t["kind"]):
                trace_card(t, res.get(dz.TRACE_KINDS[t["kind"]]) or {})
                return
            for doc in dz.docs_of(t["kind"]):
                if doc != "swdd":
                    doc_card(dz.DOC_NAME[doc], res.get(doc) or {})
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
                for d in dz.written_docs(t):            # SWDD: one 追溯整理 per module
                    with ui.row().classes("items-center gap-2 no-wrap w-full wb-actions"):
                        ui.label("追溯整理").classes("wb-inline-label").style("min-width:80px")
                        ui.label(Path(d["md"]).name).classes("grow").style("overflow-wrap:anywhere;min-width:0"
                                                                           ).tooltip(d["md"])
                        w.btn("预览", lambda _=None, p=d["md"]: preview(p), "link")
                        w.btn("打开文件夹", lambda _=None, p=d["md"]: open_folder(p), "link")
                if r.get("trace"):
                    trace_block(r["trace"])
                else:
                    for x in r.get("source_warnings") or []:
                        ui.label(f"⚠ {x}").classes("wb-small wb-warn")
                if r.get("notes"):
                    ui.label(r["notes"]).classes("wb-small")

        def trace_block(tr: dict[str, Any]) -> None:
            """The 追溯矩阵 of a document: the file, the coverage, and what is not traced (to fix in the Markdown)."""
            with ui.row().classes("items-center gap-2 no-wrap w-full wb-actions"):
                ui.label("追溯矩阵").classes("wb-inline-label").style("min-width:80px")
                ui.label(Path(tr["xlsx"]).name).classes("grow").style("overflow-wrap:anywhere;min-width:0").tooltip(tr["xlsx"])
                w.btn("下载", lambda _=None, p=tr["xlsx"]: ui.download(p), "link")
                w.btn("打开文件夹", lambda _=None, p=tr["xlsx"]: open_folder(p), "link")
            for line in tr.get("lines") or []:
                ui.label(line).classes("wb-small")
            if tr.get("gap_count"):
                with ui.expansion(f"未追溯 {tr['gap_count']} 项（回到文档补追溯关系后重新生成）").classes("w-full"):
                    for x in tr.get("gaps") or []:
                        ui.label(f"· {x}").classes("wb-small")
            elif tr.get("lines"):
                w.chip("双向追溯完整", "green")
            for x in tr.get("warnings") or []:
                ui.label(f"⚠ {x}").classes("wb-small wb-warn")

        def doc_card(title: str, res: dict[str, Any], source: str = "") -> None:
            with w.card("gap-2"):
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
                if res.get("summary"):
                    ui.label(res["summary"]).classes("wb-pre")
                for label, key in (("Markdown", "md"), ("Word", "docx")):
                    if res.get(key):
                        with ui.row().classes("items-center gap-2 no-wrap w-full wb-actions"):
                            ui.label(label).classes("wb-inline-label").style("min-width:80px")
                            ui.label(Path(res[key]).name).classes("grow").style(
                                "overflow-wrap:anywhere;min-width:0").tooltip(res[key])
                            if key == "md":
                                w.btn("预览", lambda _=None, p=res[key]: preview(p), "link")
                            w.btn("下载", lambda _=None, p=res[key]: ui.download(p), "link")
                            w.btn("打开文件夹", lambda _=None, p=res[key]: open_folder(p), "link")
                if res.get("trace"):
                    trace_block(res["trace"])
                for g in res.get("gates") or []:
                    with ui.row().classes("items-center gap-2"):
                        w.chip(g["name"] + ("：通过" if g["ok"] else "：未运行" if g["ok"] is None else "：未通过"),
                               "green" if g["ok"] else "grey" if g["ok"] is None else "red")
                    if g["ok"] is not True and g.get("output"):   # failed, or not run and why
                        ui.label(g["output"] if g.get("full") else g["output"][-600:]).classes("wb-mono")
                    if g.get("hints"):                   # what the automatic correction left
                        ui.label(f"输入输出表、接口图和硬件环境图还有 {len(g['hints'])} 处问题").classes("wb-label mt-2 wb-warn")
                        for x in g["hints"]:
                            ui.label(f"· {x}").classes("wb-small")
                fixed = res.get("autofix") or {}
                if fixed.get("figure"):
                    ui.label(fixed["figure"]).classes("wb-small wb-warn")
                if fixed.get("changes"):
                    with ui.expansion(f"自动核对时改了 {len(fixed['changes'])} 处").classes("w-full"):
                        for x in fixed["changes"]:
                            ui.label(f"· {x}").classes("wb-small")
                if fixed.get("not_done"):
                    ui.label("agent 对没有改的问题的说明").classes("wb-label mt-2")
                    for x in fixed["not_done"]:
                        ui.label(f"· {x}").classes("wb-small")
                if res.get("docx_notes"):                # Word differs from the Markdown here: never silent
                    ui.label(f"Word 按所选模板做了 {len(res['docx_notes'])} 处调整，请核对").classes("wb-label mt-2 wb-warn")
                    for x in res["docx_notes"]:
                        ui.label(f"· {x}").classes("wb-small")
                if res.get("conflicts"):                 # confirmed in 需要确认的冲突 above (2026-12-25)
                    ui.label(f"输入冲突 {len(res['conflicts'])} 处，见上方「需要确认的冲突」").classes("wb-small wb-warn")
                if "deviations" in res:
                    if res["deviations"]:
                        ui.label(f"与 SAD 的设计偏差 {len(res['deviations'])} 项，见上方「需要确认的冲突」"
                                 ).classes("wb-small wb-warn")
                    elif t_sad_checked():
                        w.chip("与 SAD 核对：无偏差", "green")
                if res.get("new_gaps"):
                    ui.label("生成中发现的新缺口（已标 TBD）").classes("wb-label mt-2")
                    for gp in res["new_gaps"]:
                        ui.label(f"· {gp.get('item', '')} —— {gp.get('impact', '')}").classes("wb-small")
                if res.get("render_warnings"):
                    with ui.expansion("出图提示").classes("w-full"):
                        for x in res["render_warnings"]:
                            ui.label(x).classes("wb-small")
                if res.get("notes"):
                    ui.label(res["notes"]).classes("wb-small")

        def t_sad_checked() -> bool:
            return bool(((store().load(did).get("inputs") or {}).get("sad_doc") or {}).get("paths"))

        @ui.refreshable
        def body() -> None:
            t = store().load(did)
            s = t["status"]
            with ui.row().classes("w-full items-center wb-taskbar"):
                w.btn("返回任务列表", lambda: ui.navigate.to("/"), icon="chevron_left")
                ui.label(f"{t['id']} {t['title']}").classes("wb-h2 text-2xl")
                w.chip(dz.STATUS_LABEL.get(s, s), dz.STATUS_TONE.get(s, "grey"))
                ui.space()
                if s in ("draft", "queued", "review") + dz.AUTO:
                    w.btn("取消任务", cancel, "danger")
            ui.label(f"{t['root'] or t['project']} / {dz.KIND_TITLE[t['kind']]} · 输出到 "
                     + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"])))
                     ).classes("wb-muted")
            with w.card():
                stage_bar(t)
            if s == "draft":                          # configured but not submitted (tasks from before 2026-12-19)
                with w.banner("尚未提交", "配置还没有提交排队。打开配置检查输入和范围决定，再点「保存并入队」。", "amber"):
                    w.btn("继续配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"), "primary")
            elif s == "failed":
                with w.banner("生成失败", t.get("fail_reason", ""), "red"):
                    w.btn("重试", retry, "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
                ui.label(f"重试从「{dz.STATUS_LABEL.get(t.get('failed_step', ''), '')}」开始，已生成的文档不重做。"
                         ).classes("wb-small")
            elif s == "cancelled":
                with w.banner("任务已取消", "临时工作目录已删除，开发分支没有改动。" if t.get("work")
                              else "已经写到输出目录的文档保留。", "blue"):
                    w.btn("用这份配置重新生成", lambda: ui.navigate.to(f"/design/new/{new_kind(t)}?from={did}"), "primary")
            elif s == "review":
                wk = t.get("work") or {}
                where = (f"文档在临时工作目录 {wk['worktree']}，还没有提交到开发分支 {wk.get('branch', '')}。"
                         if wk.get("worktree") and not wk.get("removed")
                         else "文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"]))) + "。")
                with w.banner("待验收", where + "请预览或下载文档检查：没问题点「验收通过」，提交、推送并关闭任务；"
                              "有问题在下面填写反馈意见，agent 会按意见修改后再请你验收。", "amber"):
                    w.btn("验收通过", accept, "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
                if t.get("accept_error"):
                    with w.banner("没有提交", t["accept_error"], "red"):
                        pass
            elif s == "done":
                pub = (t.get("results") or {}).get("published")
                if pub is None:                       # a task from before 2026-12-23 (or for a folder, not a project)
                    text = ("文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"])))
                            + "，不会自动提交；需要时放进仓库提交，再到项目信息里选用。")
                else:
                    where = (f"在临时工作目录生成，副本在 {t['work']['kept']}" if (t.get("work") or {}).get("kept")
                             else "文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"]))))
                    text = (where
                            + (f"，已提交到开发分支 {pub['branch']}（{pub['commit'][:10]}）" + push_text(t) if pub.get("commit")
                               else "，内容和开发分支里的一样，没有新提交")
                            + ("；已登记到项目信息：" + "、".join(pub["registered"]) if pub.get("registered") else "")
                            + (f"；改前的版本备份在 {pub['backup']}" if pub.get("backup") else "")
                            + (f"\n{pub['note']}" if pub.get("note") else "") + "。")
                with w.banner("已完成" + ("，推送失败" if t.get("push_pending") else ""), text,
                              "amber" if t.get("push_pending") else "blue"):
                    if t.get("push_pending"):
                        w.btn("重新推送", lambda: (ui.notify(flow().repush(did), type="info", multi_line=True),
                                                body.refresh()), "primary")
                    w.btn("重新生成", lambda: ui.navigate.to(f"/design/new/{new_kind(t)}?from={did}"))
            if s != "draft":
                with ui.row().classes("w-full gap-5 wb-cols no-wrap items-start"):
                    with ui.column().classes("gap-5").style("flex:1.4;min-width:0"):
                        conflicts_card(t)              # confirmed one by one before acceptance (2026-12-25)
                        if s == "review":
                            feedback_form()
                        doc_cards(t)
                        feedback_history(t)
                    with ui.column().classes("gap-5").style("flex:1;min-width:0"):
                        with w.card():
                            ui.label("执行动态").classes("wb-h2")
                            if s in dz.AUTO:
                                live_block(t)
                            for h in reversed(t["history"][-8:]):
                                with ui.element("div").classes("wb-tl-item"):
                                    ui.label(f"{hm(h['time'])} {dz.STATUS_LABEL.get(h['to'], h['to'])}").classes("head")
                                    if h.get("note"):
                                        ui.label(h["note"]).classes("note")
                            w.models_used(t.get("runs") or [], lambda s: dz.STATUS_LABEL.get(s, s))
                        with w.card():
                            ui.label("任务信息").classes("wb-h2")
                            dec = t.get("decisions") or {}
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
                            if "autosar" in dec:
                                info.append(("架构平台", dec["autosar"].get("text") or dz.CHOICES.get(dec["autosar"].get("choice"), "")))
                            if dz.code_roots(t):
                                info.append(("只作补充的代码" if t["kind"] == "srs" else "参考代码", "、".join(Path(p).name or p for p in dz.code_roots(t))))
                            if t["kind"] != "swdd" and not dz.is_trace(t["kind"]):
                                info.append(("标 TBD 的缺口", f"{sum(1 for r in dz.gap_rows(t) if r['choice'] == 'tbd')} 项"))
                            for k, v in info:
                                with ui.row().classes("gap-3 no-wrap"):
                                    ui.label(k).classes("wb-muted").style("min-width:96px")
                                    ui.label(v).classes("font-bold").style("overflow-wrap:anywhere")
                            work_open_button(w, t)

        with w.page():
            body()

        def tick() -> None:
            if store().load(did)["status"] in ("queued",) + dz.AUTO:
                body.refresh()
        ui.timer(5.0, tick)
