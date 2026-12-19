"""设计板块 pages (UI v5 pages 19-27, without 28 关联到工程: the user commits the documents himself):
新建设计 (choose the kind, recent materials), the configuration page per kind, the task page (gap confirmation,
progress, result, failure) and 设计文档 (every generated document). The task list is the shared 任务列表 of every
board (web_pages.list_page); /design only leads there. 软件详细设计 (2026-12-19) picks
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
from orchestrator import folder_picker

STATE_TEXT = {"found": ("已找到", "green"), "passed": ("自动传递", "blue"), "missing": ("缺失", "amber"),
              "required": ("缺少必需", "red"), "several": ("多个候选", "amber"), "decision": ("已定", "green"),
              "decide": ("待确认", "amber")}
SOURCE_TONE = {"脚本匹配": "green", "手动选择": "blue", "工程引用": "green", "步骤传递": "blue"}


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


def progress_text(t: dict[str, Any]) -> str:
    s = t["status"]
    res = t.get("results") or {}
    if s == "draft":
        probs = dz.problems_before_start(t)
        gaps = [r for r in dz.gap_rows(t) if r["state"] in ("missing", "required", "several", "decide")]
        return f"{len(probs)} 项待处理" if probs else (f"{len(gaps)} 项输入缺口" if gaps else "输入齐全，待确认")
    if s == "queued":
        return "等待处理位置"
    if s == "gen_swdd":
        mods = dz.module_list(t)
        done = len(((res.get("swdd") or {}).get("modules") or {}))
        return f"模块 {min(done + 1, len(mods))}/{len(mods)} 生成中"
    if s in ("gen_srs", "gen_sad"):
        return "SRS 已生成" if s == "gen_sad" and "srs" in res else "生成中"
    if s == "export":
        return "校验与输出"
    if s == "done" and t["kind"] == "swdd":
        mods = list(((res.get("swdd") or {}).get("modules") or {}).values())
        word = bool(mods) and all(m.get("docx") for m in mods)
        trace = " + 追溯矩阵" if (res.get("swdd") or {}).get("trace") else ""
        return f"SWDD {len(mods)} 个模块{' + Word' if word else ''}{trace}"
    if s == "done":
        docs = [d for d in dz.docs_of(t["kind"]) if d in res]
        return " · ".join(f"{d.upper()}{' + Word' if res[d].get('docx') else ''}{' + 追溯矩阵' if res[d].get('trace') else ''}"
                          for d in docs) or "—"
    if s == "failed":
        return (t.get("fail_reason") or "")[:24]
    return "—"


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
    def design_new() -> None:
        w.frame("新建设计", "/design/new")
        with w.page():
            ui.label("新建设计").classes("wb-title")
            ui.label("按现有资料选择起点。联合设计会把本次生成的需求规范传给架构设计；"
                     "软件详细设计按模块读源码生成。").classes("wb-muted")
            with ui.element("div").classes("w-full wb-grid-3").style(
                    "display:grid;grid-template-columns:repeat(4,1fr);gap:24px"):
                for kind, note in (("srs", "从系统需求提取功能、接口和验证准则。"),
                                   ("sad", "基于现有需求划分组件并建立追溯关系。"),
                                   ("joint", "共享项目资料，按顺序生成两份设计文档。"),
                                   ("swdd", "选择模块，按源码生成函数级设计，可与 SAD 核对偏差。")):
                    with w.card("gap-4"):
                        w.chip(dz.KIND_SWE[kind], "blue")
                        ui.label(dz.KIND_TITLE[kind]).classes("wb-h2 text-2xl")
                        ui.label(dz.KIND_FLOW[kind]).classes("text-primary font-bold text-lg")
                        ui.label(note).classes("wb-muted grow")
                        w.btn("配置输入 ›", lambda _=None, k=kind: ui.navigate.to(f"/design/new/{k}"),
                              "primary" if kind == "joint" else "outline").classes("w-full")
            ui.add_css("@media (max-width:1280px){.wb-grid-3{grid-template-columns:repeat(2,1fr)!important}}"
                       "@media (max-width:900px){.wb-grid-3{grid-template-columns:1fr!important}}")
            recent: dict[str, dict[str, Any]] = {}
            for t in reversed(store().all()):
                key = dz.scope_key(t)
                if key not in recent:
                    recent[key] = t
            if recent:
                with w.card():
                    ui.label("最近使用的资料").classes("wb-h2")
                    with ui.element("div").classes("w-full overflow-auto"):
                        with ui.element("table").classes("wb-table"):
                            with ui.element("tr"):
                                for h in ("项目根目录", "可用主输入", "上次使用", "操作"):
                                    with ui.element("th"):
                                        ui.label(h)
                            for t in list(recent.values())[:8]:
                                found = [dz.INPUTS[k]["label"] for k in ("system_req", "srs")
                                         if ((t.get("inputs") or {}).get(k) or {}).get("paths")]
                                if t.get("results", {}).get("srs"):
                                    found.append("本次生成的 SRS")
                                if dz.module_list(t):
                                    found.append(f"模块 {len(dz.module_list(t))} 个")
                                with ui.element("tr"):
                                    with ui.element("td"):
                                        ui.label(t["root"] or t["project"]).classes("font-bold")
                                    with ui.element("td"):
                                        ui.label("、".join(found) or "—")
                                    with ui.element("td"):
                                        ui.label(hm(t.get("updated_at") or t["created_at"]))
                                    with ui.element("td"):
                                        ui.link("继续设计", f"/design/new/{t['kind']}?from={t['id']}").classes("wb-nowrap")

    # ================================================================== 配置输入
    @ui.page("/design/new/{kind}")
    def design_config(kind: str, edit: int = 0) -> None:
        if kind not in dz.KINDS:
            ui.navigate.to("/design/new")
            return
        w.frame(dz.KIND_TITLE[kind], "/design/new")
        base = None
        fid = ui.context.client.request.query_params.get("from", "")      # "from" is a Python keyword
        if fid:
            try:
                base = store().load(fid)
            except KeyError:
                base = None
        st: dict[str, Any] = {
            "root": base["root"] if base else "", "title": base["title"] if base else "",
            "output": {d: dz.out_dir(base, d) for d in dz.docs_of(kind)} if base else {d: "" for d in dz.docs_of(kind)},
            "word": base["word"] if base else False, "trace": bool(base.get("trace")) if base else False,
            "inputs": dict(base.get("inputs") or {}) if base else {}, "error": "", "autosar": "", "busy": False,
            "prefix": base.get("prefix", "") if base else "",
            "auto": {"title": "", "prefix": "", **{d: "" for d in dz.docs_of(kind)}}}   # what the page filled in itself
        if not st["root"]:                            # default: the 当前工程's folder (user decision 2026-12-19)
            cur = backend.cfg()["projects"].get(backend.default_project() or "") or {}
            st["root"] = Path(cur["repo"]).as_posix() if cur.get("repo") else ""
        editing = base if (base and edit and base["kind"] == kind and base["status"] in ("draft", "failed", "cancelled")) else None

        async def do_scan() -> None:
            root = (root_in.value or "").strip()
            if not root:
                ui.notify("先选择项目根目录", type="warning")
                return
            st["root"], st["busy"] = Path(root).as_posix(), True
            inputs_table.refresh()
            cur = backend.cfg()["projects"].get(backend.default_project() or "") or {}
            res = await run.io_bound(dz.scan, kind, st["root"], cur)
            st["busy"], st["error"], st["autosar"] = False, res["error"], res["autosar"]
            st["inputs"] = dz.merge_scan(st["inputs"], res["inputs"])
            # name and output folder follow the root unless the user typed them (a scan of another root once kept
            # the first project's output folder)
            # default name: 当前工程 + the kind, e.g. "demo软件需求设计" (user rule 2026-12-19); the folder name
            # when no project is registered
            title = f"{backend.default_project() or Path(st['root']).name}{dz.KIND_TITLE[kind]}"
            if not (title_in.value or "").strip() or title_in.value == st["auto"]["title"]:
                title_in.value = st["title"] = st["auto"]["title"] = title
            if prefix_in is not None:                # SWDD file prefix: the project's name, like the workflow's SWDD
                prefix = backend.default_project() or Path(st["root"]).name
                if not (prefix_in.value or "").strip() or prefix_in.value == st["auto"]["prefix"]:
                    prefix_in.value = st["prefix"] = st["auto"]["prefix"] = prefix
            # default output: <当前工程目录>/aspice/swe.1 (SRS) / swe.2 (SAD) / swe.3 (SWDD); the root without a project
            for d in dz.docs_of(kind):
                output = dz.default_out(cur.get("repo") or st["root"], d)
                box = out_ins[d]
                if not (box.value or "").strip() or box.value == st["auto"][d]:
                    box.value = st["output"][d] = st["auto"][d] = output
            inputs_table.refresh()

        async def pick_root() -> None:
            chosen = await w.native_pick(folder_picker.pick_folder, "选择项目根目录", root_in.value or None)
            if chosen:
                root_in.value = Path(chosen).as_posix()
                await do_scan()

        async def pick_output(doc: str) -> None:
            chosen = await w.native_pick(folder_picker.pick_folder, f"选择{dz.DOC_NAME[doc]}的输出目录",
                                         out_ins[doc].value or root_in.value or None)
            if chosen:
                out_ins[doc].value = Path(chosen).as_posix()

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

        def choose_candidate(key: str, value: str) -> None:
            row = st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})
            row["paths"], row["source"] = ([value] if value else []), ("脚本匹配" if value else "")
            inputs_table.refresh()

        def remove_input(key: str, path: str) -> None:
            st["inputs"][key] = dz.remove_path(st["inputs"].get(key) or {}, path)
            inputs_table.refresh()

        def submit() -> None:
            root = (root_in.value or "").strip()
            outs = {d: Path(out_ins[d].value.strip()).as_posix() for d in dz.docs_of(kind) if (out_ins[d].value or "").strip()}
            title = (title_in.value or "").strip()
            if not root or not Path(root).is_dir():
                ui.notify("请先选择存在的项目根目录", type="warning")
                return
            if len(outs) < len(dz.docs_of(kind)):
                ui.notify("请填写输出目录", type="warning")
                return
            extra = {"prefix": (prefix_in.value or "").strip()} if prefix_in is not None else {}
            project = ""                              # the source is just the folder (user decision 2026-12-19)
            inputs = {k: v for k, v in st["inputs"].items() if k in dz.input_keys(kind)}
            if editing:
                t = flow().update_draft(editing["id"], title=title or Path(root).name, project=project,
                                        root=Path(root).as_posix(), output_dirs=outs, output_dir="",
                                        word=bool(word_box.value), trace=bool(st["trace"]), inputs=inputs, **extra)
            else:
                remembered = dz.load_decisions(backend.home, dz.scope_key({"root": root}))
                decisions = dict(base.get("decisions") or {}) if base else {}
                decisions = {**{k: v for k, v in remembered.items() if k in dz.DECISIONS}, **decisions}
                t = store().create(kind=kind, title=title, project=project, root=root, output_dirs=outs,
                                   word=bool(word_box.value), trace=bool(st["trace"]), inputs=inputs,
                                   decisions=decisions, **extra)
            ui.navigate.to(f"/design/{t['id']}")

        def rel(p: str) -> str:
            """A path under the root, relative to it (the full path is the tooltip)."""
            try:
                return Path(p).relative_to(Path(st["root"])).as_posix() if st["root"] else p
            except ValueError:
                return p

        skills = " → ".join(f"/{dz.DOC_SKILL[d]}" for d in dz.docs_of(kind))
        # back to where this page was opened from: the task being edited, the task it starts from, or 新建设计
        back_to, back_text = ((f"/design/{base['id']}", f"返回 {base['id']}") if base else ("/design/new", "返回选择生成方式"))
        with w.page():
            w.btn(back_text, lambda: ui.navigate.to(back_to), icon="chevron_left")
            with ui.row().classes("w-full items-center"):
                with ui.column().classes("gap-1"):
                    ui.label(dz.KIND_TITLE[kind] + ("（修改配置）" if editing else "")).classes("wb-title")
                    ui.label(f"新建设计 / {dz.KIND_SWE[kind]} · {skills}").classes("wb-muted")
                ui.space()
                w.btn("脚本扫描目录", do_scan, "primary", "search")
            with w.card("gap-5"):
                with w.labeled("项目根目录（从这里识别模块和 SAD）" if kind == "swdd" else "项目根目录（脚本从这里开始识别输入文件）"):
                    with ui.row().classes("w-full items-center gap-3 no-wrap").style("max-width:900px"):
                        root_in = ui.input(placeholder=r"例如 D:\work\fw\docs", value=st["root"]).props(
                            "outlined dense").classes("grow")
                        root_in.on("keydown.enter", do_scan)
                        w.btn("选择目录", pick_root)
                with w.labeled("任务名称"):
                    title_in = ui.input(placeholder="例如：诊断服务（用作文档标题和文件名）", value=st["title"],
                                        on_change=lambda e: st.update(title=e.value or "")).props(
                        "outlined dense").classes("w-full").style("max-width:520px")
                prefix_in = None
                if kind == "swdd":
                    with w.labeled("文档前缀（文件名：前缀_模块_Software_Detailed_Design_Document_EN.md）"):
                        prefix_in = ui.input(placeholder="默认用当前工程名", value=st["prefix"],
                                             on_change=lambda e: st.update(prefix=e.value or "")).props(
                            "outlined dense").classes("w-full").style("max-width:520px")
                ui.separator()
                with ui.row().classes("w-full items-center"):
                    ui.label("模块与资料" if kind == "swdd" else "输入文档").classes("wb-h2")
                    ui.space()
                    ui.label("模块按模块根目录识别（项目信息里设置，没设置时自动识别），每个模块单独生成一份 SWDD。"
                             if kind == "swdd" else "自动识别仅用本地脚本，也可以直接选择文件；重新扫描会保留手动选择。"
                             ).classes("wb-small")

                @ui.refreshable
                def inputs_table() -> None:
                    if st["busy"]:
                        with ui.row().classes("items-center gap-3"):
                            ui.spinner()
                            ui.label("正在用脚本扫描目录…").classes("wb-muted")
                        return
                    if st["error"]:
                        w.banner("脚本识别失败", st["error"] + "。可以重试，或逐项手动选择文件。", "red")
                    required = set(dz.required_inputs(kind, bool(word_box.value) if "word_box" in st else st["word"],
                                                      st["trace"]))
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
                            for key in dz.shown_inputs(kind, st["trace"]):
                                spec, row = dz.INPUTS[key], st["inputs"].get(key) or {}
                                paths, cands = row.get("paths") or [], row.get("candidates") or []
                                if spec.get("pick"):
                                    pick_row(key, spec, row, paths, cands, key in required)
                                    continue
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
                                        else:
                                            ui.label(spec.get("hint") or "未找到").classes("wb-muted")
                                    with ui.element("td"):
                                        if paths:
                                            src_ = row.get("source") or "手动选择"
                                            w.chip(src_ if not spec.get("multi") or len(paths) == 1 else f"已选 {len(paths)} 份",
                                                   SOURCE_TONE.get(src_, "blue"))
                                        elif len(cands) > 1:
                                            w.chip("多个候选", "amber")
                                        elif spec.get("missing_text") or (kind == "swdd" and key not in required):
                                            w.chip("可选", "grey")
                                        else:
                                            w.chip("缺少必需" if key in required else "待补充", "red" if key in required else "amber")
                                    with ui.element("td"):
                                        with ui.row().classes("gap-1 no-wrap wb-actions"):
                                            what = "选择目录" if spec.get("dir") else ("更换文件" if paths else "选择文件")
                                            w.btn(what, lambda _=None, k=key: pick_input(k), "link")
                                            if spec.get("multi") and paths:
                                                w.btn("添加", lambda _=None, k=key: pick_input(k, add=True), "link")
                    if st["autosar"]:
                        ui.label(f"脚本发现 AUTOSAR 迹象：{st['autosar']}（下一步确认是否采用 AUTOSAR）").classes("wb-small")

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
                inputs_table()
                ui.separator()
                out_ins: dict[str, Any] = {}
                for d in dz.docs_of(kind):
                    label = "输出目录" if len(dz.docs_of(kind)) == 1 else f"{d.upper()} 输出目录"
                    where = "每个模块写到其下的同名子目录，不会提交" if d == "swdd" else "生成的文档直接写到这里，不会提交"
                    with w.labeled(f"{label}（{where}）"):
                        with ui.row().classes("w-full items-center gap-3 no-wrap").style("max-width:900px"):
                            out_ins[d] = ui.input(placeholder=f"例如 D:/work/fw/{dz.DOC_OUT[d]}", value=st["output"][d],
                                                  on_change=lambda e, d=d: st["output"].update({d: e.value or ""})).props(
                                "outlined dense").classes("grow")
                            w.btn("选择目录", lambda _=None, d=d: pick_output(d))
                with ui.element("div").classes("w-full wb-grid-2"):
                    with w.labeled("交付格式"):
                        with ui.row().classes("items-center gap-6"):
                            ui.checkbox("Markdown", value=True).props("disable")
                            word_box = ui.checkbox("Word（.docx）", value=st["word"],
                                                   on_change=lambda e: (st.update(word=bool(e.value)), inputs_table.refresh()))
                            ui.checkbox("追溯矩阵（.xlsx）",
                                        value=st["trace"],
                                        on_change=lambda e: (st.update(trace=bool(e.value)), inputs_table.refresh()))
                        st["word_box"] = True
                tools = [x for x in dz.tools_status(backend.home, backend.cfg(), kind) if not x[1]]

                @ui.refreshable
                def tool_note() -> None:
                    if word_box.value and tools:
                        w.banner("Word 输出缺少工具", "；".join(f"{t}：{n}" for t, _, n in tools), "amber")
                tool_note()
                word_box.on_value_change(lambda _: tool_note.refresh())
                for t_, ok_, n_ in dz.gen_tools_status(kind):
                    if not ok_:
                        w.banner(f"缺少 {t_}", n_, "amber")
                ui.separator()
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label(("Word 由 swdd-generator 自带脚本生成，不需要模板。追溯矩阵需要 042 模板，覆盖输出目录下的全部模块。"
                              "下一步确认模块和资料。") if kind == "swdd"
                             else "Word 输出需要对应的文档模板，追溯矩阵需要对应的追溯矩阵模板。下一步确认资料缺口和设计范围。"
                             ).classes("wb-muted grow")
                    w.btn(back_text, lambda: ui.navigate.to(back_to))
                    w.btn("保存配置" if editing else "检查输入缺口", submit, "primary")
        if st["root"] and not st["inputs"]:
            ui.timer(0.1, do_scan, once=True)

    # ================================================================== 设计文档
    @ui.page("/design/docs")
    def design_docs(q: str = "", doc: str = "") -> None:
        w.frame("设计文档", "/design/docs")
        st = {"q": q, "doc": doc}

        def rows() -> list[dict[str, Any]]:
            out = []
            for t in reversed(store().all()):
                for d, _, res in dz.doc_results(t):
                    if not res.get("md") or (st["doc"] and d != st["doc"]):
                        continue
                    if st["q"] and st["q"].strip().lower() not in f"{t['id']} {t['title']}".lower():
                        continue
                    when = next((h["time"] for h in reversed(t["history"]) if h["to"] == "done"),
                                t.get("updated_at", ""))
                    for fmt in ("md", "docx"):
                        if res.get(fmt):
                            out.append({"task": t, "doc": d, "fmt": fmt, "path": res[fmt], "when": when,
                                        "done": t["status"] == "done"})
                    if (res.get("trace") or {}).get("xlsx"):
                        out.append({"task": t, "doc": d, "fmt": "xlsx", "path": res["trace"]["xlsx"], "when": when,
                                    "done": t["status"] == "done"})
                tr = ((t.get("results") or {}).get("swdd") or {}).get("trace") or {}
                if tr.get("xlsx") and (not st["doc"] or st["doc"] == "swdd") and (
                        not st["q"] or st["q"].strip().lower() in f"{t['id']} {t['title']}".lower()):
                    out.append({"task": t, "doc": "swdd", "fmt": "xlsx", "path": tr["xlsx"], "done": t["status"] == "done",
                                "when": next((h["time"] for h in reversed(t["history"]) if h["to"] == "done"),
                                             t.get("updated_at", ""))})
            return out

        with w.page():
            with ui.row().classes("w-full items-center"):
                with ui.column().classes("gap-1"):
                    ui.label("设计文档").classes("wb-title")
                    ui.label("设计任务生成的文档，按生成时间排列。文档直接写在输出目录，需要时自己提交进仓库，"
                             "再到项目信息里选用。").classes("wb-muted")
                ui.space()
                w.btn("新建设计", lambda: ui.navigate.to("/design/new"), "primary", "add")
            with w.card("gap-5"):
                with ui.element("div").classes("w-full wb-grid-filters").style(
                        "display:grid;grid-template-columns:2fr 1fr;gap:16px 24px"):
                    with w.labeled("搜索"):
                        ui.input(placeholder="请输入任务编号或名称", value=st["q"],
                                 on_change=lambda e: (st.update(q=e.value or ""), table.refresh())
                                 ).props("outlined dense clearable").classes("w-full")
                    with w.labeled("类型"):
                        ui.select({"": "全部类型", "srs": "SRS", "sad": "SAD", "swdd": "SWDD"}, value=st["doc"],
                                  on_change=lambda e: (st.update(doc=e.value or ""), table.refresh())
                                  ).props("outlined dense").classes("w-full")

                @ui.refreshable
                def table() -> None:
                    data = rows()
                    with ui.element("div").classes("w-full overflow-auto"):
                        with ui.element("table").classes("wb-table"):
                            with ui.element("tr"):
                                for h in ("来源任务", "类型", "文档", "格式", "状态", "生成时间", "操作"):
                                    with ui.element("th"):
                                        ui.label(h)
                            for r in data:
                                with ui.element("tr"):
                                    with ui.element("td"):
                                        ui.link(r["task"]["id"], f"/design/{r['task']['id']}").classes("id")
                                    with ui.element("td"):
                                        ui.label(r["doc"].upper())
                                    with ui.element("td"):
                                        ui.label(f"{r['task']['title']} · {Path(r['path']).name}")
                                    with ui.element("td"):
                                        ui.label({"md": "Markdown", "docx": "Word", "xlsx": "追溯矩阵"}[r["fmt"]])
                                    with ui.element("td"):
                                        w.chip("已输出" if r["done"] else "部分", "green" if r["done"] else "amber")
                                    with ui.element("td"):
                                        ui.label(hm(r["when"])).classes("wb-nowrap")
                                    with ui.element("td"):
                                        with ui.row().classes("gap-1 no-wrap wb-actions"):
                                            if r["fmt"] == "md":
                                                w.btn("预览", lambda _=None, p=r["path"]: preview(p), "link")
                                            w.btn("下载", lambda _=None, p=r["path"]: ui.download(p), "link")
                                            w.btn("打开文件夹", lambda _=None, p=r["path"]: open_folder(p), "link")
                    if not data:
                        ui.label("还没有生成的设计文档").classes("wb-muted w-full text-center p-6")
                    ui.label(f"共 {len(data)} 项").classes("wb-muted")
                table()

    # ================================================================== the task
    def stage_bar(t: dict[str, Any]) -> None:
        steps = [("输入检查", ("draft",))]
        if "srs" in dz.docs_of(t["kind"]):
            steps.append(("生成需求", ("gen_srs",)))
        if "sad" in dz.docs_of(t["kind"]):
            steps.append(("生成架构", ("gen_sad",)))
        if "swdd" in dz.docs_of(t["kind"]):
            steps.append(("生成详设", ("gen_swdd",)))
        steps.append(("校验与输出", ("export",)))
        s = t["status"]
        cur = s if s not in ("failed",) else (t.get("failed_step") or "")
        order = [x for _, states in steps for x in states]
        idx = len(steps) if s == "done" else next((i for i, (_, st_) in enumerate(steps) if cur in st_),
                                                    1 if s == "queued" else 0)
        html = ['<div class="wb-stages">']
        for i, (name, _) in enumerate(steps):
            cls = "done" if i < idx else "current" if i == idx and s not in ("cancelled",) else ""
            tone = " tone-red" if s == "failed" and i == idx else " tone-amber" if s == "draft" and i == idx else ""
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
        st: dict[str, Any] = {"decisions": None, "remember": True}

        def kick_note() -> str:
            return backend._kick(backend.home)

        def confirm() -> None:
            try:
                flow().confirm(did, st["decisions"], st["remember"])
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify("已确认，开始排队生成；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def retry() -> None:
            try:
                flow().retry(did)
            except dz.ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify("已重新排队；" + kick_note(), type="positive", multi_line=True)
            body.refresh()

        def cancel() -> None:
            w.confirm_dialog(f"取消 {did}", ["取消后任务结束；已经写到输出目录的文档保留。", "正在生成时会先结束 agent。"],
                             "确认取消", lambda: (ui.notify(flow().cancel(did), type="info"), body.refresh()), "danger")

        def set_choice(key: str, choice: str) -> None:
            st["decisions"].setdefault(key, {})["choice"] = choice
            gaps.refresh()

        def set_text(key: str, text: str) -> None:
            st["decisions"].setdefault(key, {})["text"] = text
            gaps_footer.refresh()

        @ui.refreshable
        def gaps() -> None:
            t = store().load(did)
            t["decisions"] = st["decisions"]
            rows = dz.gap_rows(t)
            todo = [r for r in rows if r["state"] in ("required", "several", "decide")]
            with ui.element("div").classes("w-full overflow-auto"):
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("资料或决策", "适用阶段", "检查结果", "处理方式", "操作"):
                            with ui.element("th"):
                                ui.label(h)
                    for r in rows:
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(r["label"] + (" *" if r.get("required") else "")).classes("font-bold wb-nowrap")
                            with ui.element("td"):
                                ui.label(r["stage"])
                            with ui.element("td"):
                                text, tone = STATE_TEXT[r["state"]]
                                if r["kind"] == "input" and r["state"] == "missing" and r.get("text"):
                                    text, tone = "可选", "grey"           # optional, with a fixed consequence
                                if r["kind"] == "decision" and r["choice"]:
                                    text, tone = (dz.CHOICES[r["choice"]], "green" if r["choice"] == "decision" else "grey")
                                w.chip(text, tone)
                            with ui.element("td").style("min-width:320px"):
                                if r["kind"] == "input" and r["state"] in ("found", "passed"):
                                    ui.label(r.get("text") or " · ".join(Path(p).name for p in r.get("paths") or [])
                                             ).style("overflow-wrap:anywhere")
                                elif r["kind"] == "input" and r["state"] == "required":
                                    ui.label("必需，请回到配置补充").classes("wb-small wb-error")
                                elif r["kind"] == "input" and r["state"] == "several":
                                    ui.label("请回到配置选择模块" if dz.INPUTS[r["key"]].get("pick")
                                             else "有多个候选，请回到配置选定").classes("wb-small wb-warn")
                                elif r["kind"] == "input" and r.get("text"):
                                    ui.label(r["text"]).classes("wb-muted")      # optional, fixed consequence
                                elif r["kind"] == "input":
                                    ui.select({"tbd": "标 TBD（相关内容待补充）", "na": "本期不涉及"}, value=r["choice"],
                                              on_change=lambda e, k=r["key"]: set_choice(k, e.value)).props(
                                        "outlined dense").classes("w-full")
                                else:
                                    opts = {"tbd": "标 TBD", "na": "本期不涉及", "decision": "填写决策"}
                                    ui.select({"": "请选择", **opts} if not r["choice"] else opts, value=r["choice"],
                                              on_change=lambda e, k=r["key"]: set_choice(k, e.value)).props(
                                        "outlined dense").classes("w-full")
                                    if r["choice"] == "decision":
                                        ui.input(placeholder="、".join(r.get("examples") or ()) or "写下决定",
                                                 value=r["text"], on_change=lambda e, k=r["key"]: set_text(k, e.value or "")
                                                 ).props("outlined dense").classes("w-full mt-1")
                                    if r.get("hint"):
                                        ui.label(r["hint"]).classes("wb-small")
                            with ui.element("td"):
                                if r["kind"] == "input" and r.get("paths"):
                                    w.btn("查看文件", lambda _=None, p=r["paths"][0]: open_folder(p), "link")
                                elif r["kind"] == "input" and r["state"] != "passed":
                                    w.btn("补充文件", lambda: ui.navigate.to(
                                        f"/design/new/{t['kind']}?from={did}&edit=1"), "link")
            if todo:
                ui.label(f"还有 {len(todo)} 项要处理。").classes("wb-small wb-warn")
            gaps_footer.refresh()

        @ui.refreshable
        def gaps_footer() -> None:
            t = store().load(did)
            t["decisions"] = st["decisions"]
            probs = dz.problems_before_start(t)
            with ui.row().classes("w-full items-center gap-3"):
                ui.label("；".join(probs) if probs else "已指定全部处理方式。生成中出现的新缺口会标 TBD 并在结果里列出。"
                         ).classes("grow " + ("wb-small wb-warn" if probs else "wb-muted"))
                w.btn("返回配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
                w.btn("取消任务", cancel, "danger")
                b = w.btn("确认并生成", confirm, "primary")
                b.set_enabled(not probs)

        def doc_cards(t: dict[str, Any]) -> None:
            res = t.get("results") or {}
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
                    if g["ok"] is False and g.get("output"):
                        ui.label(g["output"][-600:]).classes("wb-mono")
                if "deviations" in res:
                    if res["deviations"]:
                        ui.label(f"与 SAD 的设计偏差（{len(res['deviations'])} 项）").classes("wb-label mt-2")
                        for x in res["deviations"]:
                            ui.label(f"· {x}").classes("wb-small")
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
            if st["decisions"] is None:
                remembered = dz.load_decisions(backend.home, dz.scope_key(t))
                st["decisions"] = {**{k: v for k, v in remembered.items() if k in dz.DECISIONS},
                                   **(t.get("decisions") or {})}
            with ui.row().classes("w-full items-center wb-taskbar"):
                w.btn("返回任务列表", lambda: ui.navigate.to("/"), icon="chevron_left")
                ui.label(f"{t['id']} {t['title']}").classes("wb-h2 text-2xl")
                w.chip(dz.STATUS_LABEL.get(s, s), dz.STATUS_TONE.get(s, "grey"))
                ui.space()
                if s in ("queued",) + dz.AUTO:
                    w.btn("取消任务", cancel, "danger")
            ui.label(f"{t['root'] or t['project']} / {dz.KIND_TITLE[t['kind']]} · 输出到 "
                     + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"])))
                     ).classes("wb-muted")
            with w.card():
                stage_bar(t)
            if s == "draft":
                with w.card("gap-4"):
                    ui.label("输入缺口确认").classes("wb-h2 text-2xl")
                    if t["kind"] == "swdd":
                        mods = dz.module_list(t)
                        w.banner("确认模块和资料", f"将按顺序为 {len(mods)} 个模块各生成一份 SWDD"
                                 + (f"（{'、'.join(n for n, _ in mods[:6])}{' 等' if len(mods) > 6 else ''}）" if mods else "")
                                 + "，输出目录里已有的 SWDD 原地更新。源码里推不出的信息标 TBD。", "amber")
                    else:
                        w.banner("确认每一项的处理方式", "标 TBD 的内容会在文档里注明待补充，选「本期不涉及」的会记为 NA；"
                                 "决策会写进架构决策记录。", "amber")
                    gaps()
                    if dz.decision_keys(t["kind"], t.get("inputs")):
                        ui.checkbox("记录本次范围决定，在同一根目录的后续设计中复用", value=st["remember"],
                                    on_change=lambda e: st.update(remember=bool(e.value)))
                    gaps_footer()
            elif s == "failed":
                with w.banner("生成失败", t.get("fail_reason", ""), "red"):
                    w.btn("重试", retry, "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}&edit=1"))
                ui.label(f"重试从「{dz.STATUS_LABEL.get(t.get('failed_step', ''), '')}」开始，已生成的文档不重做。"
                         ).classes("wb-small")
            elif s == "cancelled":
                with w.banner("任务已取消", "已经写到输出目录的文档保留。", "blue"):
                    w.btn("用这份配置重新生成", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}"), "primary")
            elif s == "done":
                with w.banner("已完成", "文档已写到 " + "、".join(dict.fromkeys(dz.out_dir(t, d) for d in dz.docs_of(t["kind"])))
                              + "，不会自动提交；需要时放进仓库提交，再到项目信息里选用。",
                              "blue"):
                    w.btn("重新生成", lambda: ui.navigate.to(f"/design/new/{t['kind']}?from={did}"))
            if s != "draft":
                with ui.row().classes("w-full gap-5 wb-cols no-wrap items-start"):
                    with ui.column().classes("gap-5").style("flex:1.4;min-width:0"):
                        doc_cards(t)
                    with ui.column().classes("gap-5").style("flex:1;min-width:0"):
                        with w.card():
                            ui.label("执行动态").classes("wb-h2")
                            acts = activity(did) if s in dz.GEN.values() else []
                            for a in acts:
                                ui.label(a).classes("wb-small")
                            for h in reversed(t["history"][-8:]):
                                with ui.element("div").classes("wb-tl-item"):
                                    ui.label(f"{hm(h['time'])} {dz.STATUS_LABEL.get(h['to'], h['to'])}").classes("head")
                                    if h.get("note"):
                                        ui.label(h["note"]).classes("note")
                        with w.card():
                            ui.label("任务信息").classes("wb-h2")
                            dec = t.get("decisions") or {}
                            info = [("当前技能", " → ".join(f"/{dz.DOC_SKILL[d]}" for d in dz.docs_of(t["kind"]))),
                                    ("项目根目录", t["root"] or t["project"]),
                                    ("交付格式", " + ".join(["Markdown"] + (["Word"] if t.get("word") else [])
                                                            + (["追溯矩阵"] if t.get("trace") else [])))]
                            if t["kind"] == "swdd":
                                sad = ((t.get("inputs") or {}).get("sad_doc") or {}).get("paths") or []
                                info += [("文档前缀", dz.doc_prefix(t)), ("模块", f"{len(dz.module_list(t))} 个"),
                                         ("核对 SAD", Path(sad[0]).name if sad else "不核对")]
                            if "autosar" in dec:
                                info.append(("架构平台", dec["autosar"].get("text") or dz.CHOICES.get(dec["autosar"].get("choice"), "")))
                            if t["kind"] != "swdd":
                                info.append(("标 TBD 的缺口", f"{sum(1 for r in dz.gap_rows(t) if r['choice'] == 'tbd')} 项"))
                            for k, v in info:
                                with ui.row().classes("gap-3 no-wrap"):
                                    ui.label(k).classes("wb-muted").style("min-width:96px")
                                    ui.label(v).classes("font-bold").style("overflow-wrap:anywhere")

        with w.page():
            body()

        def tick() -> None:
            if store().load(did)["status"] in ("queued",) + dz.AUTO:
                body.refresh()
        ui.timer(5.0, tick)
