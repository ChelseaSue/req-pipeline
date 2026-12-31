"""软件研发工作台 pages, UI v4 (req-pipeline-ui-design-v4): 任务列表 · 新建任务 · 任务详情 · 项目信息 · 数据统计.

Only widgets live here; what is shown comes from web.Backend, webdata (item -> display data) and stats.
Routes: /  任务列表 · /new 新建任务（单条录入 | 批量导入）· /upload -> /new?tab=batch · /req/<id> 任务详情 ·
/project 项目信息 · /stats 数据统计
"""
from __future__ import annotations

import base64
import html
import inspect
import json
import secrets
from contextlib import contextmanager, nullcontext
from functools import partial
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Header

from orchestrator import control, docconv, folder_picker, gitops, launcher, models, projects, reqsheet, stats, version, web_review
from orchestrator import webdata as wd
from orchestrator.report import reviewer_names
from orchestrator.steps import IMAGE_EXTS
from orchestrator.store import (KIND_LABEL, MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS, SKIP_KEYS, SKIP_LABEL, kind_of, merges,
                                normalize_skip, skip_text)
from orchestrator.web_style import CSS, PRIMARY

# The four blocks in the side bar (UI v5); a block without a target is not built yet and shows greyed out
# 任务列表 is shared by every board (user request 2026-12-19: they share one processing slot, so one list shows
# who holds it and who comes next); the blocks keep their own pages (new task, statistics, documents)
# in the order the work happens: 设计 → 开发 → 验证 → 集成 (user request 2026-12-23)
BLOCKS = (("design", "设计", "account_tree", "/design/new"), ("dev", "开发", "code", "/new"),
          ("verify", "验证", "task_alt", "/verify/new"),
          ("integrate", "集成", "merge_type", "/integrate/new"))
# the pages of each block, as tabs at the top; a page not listed here (task details) belongs to the block of its tab
BLOCK_TABS = {"tasks": (("任务列表", "/"),),
              "dev": (("新建任务", "/new"), ("数据统计", "/stats")),
              "design": (("新建设计", "/design/new"),),       # 设计文档 removed: documents are on the task pages
              "verify": (("新建验证", "/verify/new"),),       # 单元测试 / 集成测试 / 合格性测试 are tabs of that page
              "integrate": (("新建集成", "/integrate/new"),),  # 软件集成 (2026-12-21)
              "project": (("项目信息", "/project"),),
              "models": (("模型设置", "/models"),)}
BOARD_TEXT = {"design": "设计", "dev": "开发", "verify": "验证", "integrate": "集成"}
# fields shown outside "其他…属性" on the entry form and in 修改任务信息 (the rest is folded away)
PRIMARY_FIELDS = {"requirement": ("type", "nfr_category", "function_module"),
                  "bug": ()}
OPEN_TEXTAREAS = {"requirement": ("description", "verification_criteria"),
                  "bug": ("description", "expected", "steps", "verification_criteria")}
CURRENT_STATUS = {"": "全部状态", "running": "执行中", "new": "排队中", "pending_approval": "待审核",
                  "paused": "已暂停", "blocked": "阻塞", "pending_acceptance": "待验收",
                  "draft": "待确认（设计）", "failed": "失败"}
HISTORY_STATUS = {"": "全部状态", "done": "已完成", "push_pending": "未推送", "rejected": "已拒绝",
                  "cancelled": "已取消", "unrelated": "与软件无关"}
PAGE_SIZE = 20


def esc(s: Any) -> str:
    return html.escape(str(s or ""))


def chip_html(text: str, tone: str) -> str:
    return f'<span class="chip chip-{tone}">{esc(text)}</span>'


def impact_text(impact: dict[str, Any]) -> str:
    if not impact:
        return ""
    yes = lambda k: "需更新" if impact.get(k) else "无需更新"
    return f"SRS {yes('srs')} · SAD {yes('sad')}"


def register_pages(backend: Any) -> None:
    from nicegui import app, run, ui

    @app.get(launcher.PING_PATH)
    def ping() -> str:                          # lets `open` know the server is up, and which code it runs
        return launcher.ping_text(backend.code_version)

    @app.post("/api/shutdown")
    def shutdown(x_req_token: str = Header("")):     # the desktop shortcut restarting an outdated server
        from fastapi.responses import PlainTextResponse
        if not backend.token or not secrets.compare_digest(x_req_token, backend.token):
            return PlainTextResponse("forbidden", status_code=403)
        backend.shutdown_soon()
        return PlainTextResponse("ok")

    @app.get("/attachments/{rid}/{name}")
    def attachment(rid: str, name: str):        # only files inside attachments/<id>/ are served
        from fastapi.responses import FileResponse, PlainTextResponse
        path = backend.store().attachment_path(f"{rid}/{name}")
        return FileResponse(path) if path else PlainTextResponse("not found", status_code=404)

    # ================================================================== building blocks
    def frame(title: str, active: str) -> Any:
        """Every page: the side bar with the four blocks, the update notice and 项目信息, the top bar with the
        block's pages. No 当前工程 any more (user request 2026-12-23): each new task chooses its 所属工程.
        Returns the top bar: a page adds there, at the right, the buttons that must stay in view."""
        ui.page_title(f"{title} · 软件研发工作台")
        ui.colors(primary=PRIMARY)
        ui.add_css(CSS)
        ui.add_body_html(LOG_SCRIPT + KEEP_SCRIPT + ONLINE_SCRIPT + HISTORY_SCRIPT)
        block = next((b for b, tabs in BLOCK_TABS.items() if any(t == active for _, t in tabs)), "tasks")
        # no value: open on wide screens, folded behind the ☰ button below 900 px
        with ui.left_drawer(fixed=True).props("width=224 breakpoint=900 bordered").classes(
                "wb-side") as drawer:
            with ui.column().classes("w-full h-full no-wrap gap-0"):
                with ui.row().classes("wb-brand items-center no-wrap"):
                    with ui.element("div").classes("wb-logo"):
                        ui.icon("bar_chart").classes("text-xl")
                    ui.label("软件研发工作台")
                with ui.column().classes("w-full gap-1 wb-blocks"):
                    side_item("任务列表", "format_list_bulleted", "/", block == "tasks")
                    ui.element("div").classes("wb-side-sep")
                    for key, text, icon, target in BLOCKS:
                        side_item(text, icon, target, key == block)
                ui.space()
                marks = update_notice()
                with ui.column().classes("w-full gap-1 wb-blocks wb-side-foot"):
                    side_item("项目信息", "tune", "/project", block == "project")
                    side_item("模型设置", "psychology", "/models", block == "models")
        # after the drawer, which sets its own view: the side bar runs the full height, the top bar starts beside it
        ui.context.client.layout.props('view="lHh Lpr lFf"')
        with ui.header().classes("wb-header items-center no-wrap") as top:
            with ui.button(icon="menu", on_click=drawer.toggle).props("flat round").classes("wb-menu-btn"):
                dot = ui.badge().props("floating rounded color=orange")       # the notice is out of sight in a folded bar
                dot.set_visibility(backend.code_changed())
                marks.append(dot)
            # the workbench window has no browser bar (user request 2026-12-31); done in the page, without the server
            with ui.row().classes("wb-history items-center no-wrap gap-0"):
                for icon, tip, name, go in (("arrow_back", "返回上一页", "back", "back"),
                                            ("arrow_forward", "前进到下一页", "forward", "forward")):
                    with ui.button(icon=icon).props(f'flat round aria-label="{tip}"').classes(f"wb-{name}").on(
                            "click", js_handler=f"() => history.{go}()"):
                        ui.tooltip(tip)
            with ui.row().classes("wb-nav items-center no-wrap gap-0"):
                for text, target in BLOCK_TABS[block]:
                    ui.link(text, target).classes("active" if target == active else "")
            ui.space()
        return top

    def side_item(text: str, icon: str, target: str, on: bool) -> None:
        if not target:                          # a block that is not built yet
            with ui.row().classes("wb-block off items-center no-wrap"):
                ui.icon(icon).classes("text-2xl")
                ui.label(text)
                ui.tooltip("建设中，后续版本提供")
            return
        with ui.link(target=target).classes("wb-block items-center no-wrap" + (" on" if on else "")):
            ui.icon(icon).classes("text-2xl")
            ui.label(text)

    def goto_project(name: str) -> None:
        """Reload a new-task page for another project (?project= of the address), keeping its other choices; the
        next new task starts with it too."""
        backend.use_project(name)
        ui.run_javascript("const u = new URL(location.href); u.searchParams.set('project', %s); u.searchParams.delete('keep'); "
                          "location.href = u.toString();" % json.dumps(name))

    def kept(stamp: Any = None) -> Any:
        """What was filled in on this 新建 page (web_keep.py): its id goes into the address, so 返回 finds it again."""
        req = ui.context.client.request
        q = dict(req.query_params)
        kid = q.pop("keep", "")
        page_ = backend.keeper.open(kid, f"{req.url.path}?{urlencode(sorted(q.items()))}", stamp)
        if page_.id != kid:
            ui.add_body_html("<script>(()=>{const u=new URL(location.href);u.searchParams.set('keep','%s');"
                             "history.replaceState(history.state,'',u)})()</script>" % page_.id)
        return page_

    def page_project(own: str = "") -> str | None:
        """The project a new-task page works on: ?project= of the address, else the task's own (修改配置), else the
        last one used (user request 2026-12-23)."""
        names = backend.cfg()["projects"]
        q = ui.context.client.request.query_params.get("project", "")
        return next((n for n in (q, own) if n and n in names), None) or backend.default_project()

    def project_picker(name: str | None, locked: bool = False) -> None:
        """所属工程 of a new task: the last one used by default, another registered one reloads the page for it after saying
        that what was typed is lost (user request 2026-12-23: tasks of different projects each use their own
        project's documents). `locked`: a task's own project when its configuration is changed."""
        names = list(backend.cfg()["projects"])
        if locked or not names:
            readonly_box(name or "未设置工程")
            return

        def changed(e: Any) -> None:
            if not e.value or e.value == name:
                return
            with ui.dialog() as dlg, ui.card().classes("wb-card gap-4").style("max-width:640px;width:92vw"):
                ui.label(f"改为工程 {e.value}").classes("wb-h2 text-2xl")
                ui.label("页面会按这个工程的项目信息重新加载，这里还没提交的输入会丢失。").classes("wb-pre")
                with ui.row().classes("w-full justify-end gap-3"):
                    btn("返回", lambda: (dlg.close(), sel.set_value(name)))
                    btn("切换", lambda: (dlg.close(), goto_project(e.value)), "primary")
            dlg.props("persistent")
            dlg.open()
        sel = ui.select({n: n for n in names}, value=name, on_change=changed).props("outlined dense").classes("w-full")

    def update_notice() -> list[Any]:
        """程序已更新 · 重启服务 in the side bar, above 项目信息 (user request 2026-12-27), while the code on disk differs
        from the code this server runs. Returns the elements to show along with it."""
        holder = ui.element("div")              # the dialogs live here
        # one button for the life of the page, shown or hidden: redrawn every 10 s, it lost a click that fell on the
        # redraw (user, 2026-12-31: sometimes it took two clicks)
        marks: list[Any] = [
            ui.button("程序已更新 · 重启服务", icon="system_update", on_click=lambda: ask_restart(holder)
                      ).props("unelevated no-caps no-wrap").classes("wb-update")]

        def show() -> None:
            changed = backend.code_changed()
            for m in marks:
                m.set_visibility(changed)
        show()
        ui.timer(10.0, show)
        return marks

    def redraw_on_change(part: Any, data: Any) -> None:
        """Every 5 s, redraw a part of the page only when what it shows has changed: a click on a part that is
        redrawn at that moment is lost."""
        seen = {"data": data()}

        def tick() -> None:
            now = data()
            if now != seen["data"]:
                seen["data"] = now
                part.refresh()
        ui.timer(5.0, tick)

    def ask_restart(holder: Any) -> None:
        with holder:
            confirm_dialog("重启软件研发工作台", [
                "程序代码已更新，重启网页服务后新版本才生效。",
                "重启需要几秒：所有打开的工作台窗口会断开，随后自动刷新；其他窗口里还没提交的输入会丢失。",
                "后台处理不受影响：正在执行的步骤照常做完，之后自动换用新代码继续。"], "确认重启",
                lambda: ui.timer(0.05, partial(do_restart, holder), once=True))

    async def do_restart(holder: Any) -> None:
        expected = version.fingerprint()
        with holder:
            with ui.dialog().props("persistent") as wait, ui.card().classes("wb-card items-center gap-3 p-8"):
                ui.spinner(size="xl")
                ui.label("正在重启软件研发工作台…").classes("wb-h2 text-2xl")
                ui.label("先检查新代码能否正常加载，新版本启动后页面自动刷新。").classes("wb-muted")
            wait.open()
        problem = await run.io_bound(backend.restart_server)     # loading the new code takes a few seconds
        with holder:
            if problem:
                wait.close()
                with ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style("max-width:860px;width:92vw"):
                    ui.label("没有重启").classes("wb-h2 text-2xl")
                    ui.label("软件研发工作台继续使用当前版本。修正后再点「重启服务」。").classes("wb-muted")
                    ui.label(problem).classes("wb-pre text-red-700")
                    btn("关闭", dlg.close)
                dlg.open()
                return
            # plain fetch keeps working while the page's connection to the old server is gone
            ui.run_javascript(f"""
                (async () => {{
                  const until = Date.now() + 90000;
                  while (Date.now() < until) {{
                    await new Promise(r => setTimeout(r, 1000));
                    try {{
                      const t = await (await fetch('{launcher.PING_PATH}', {{cache: 'no-store'}})).text();
                      if (t.includes('{expected}')) {{ location.reload(); return; }}
                    }} catch (e) {{}}
                  }}
                  alert('软件研发工作台 90 秒内没有重新启动，请看工作目录 runs/serve.log');
                }})();""")

    @contextmanager
    def page(look: str = ""):
        """look: "" the dense look (task list, statistics); "loose" task details and 项目信息; "form" a new-task page
        (user decision 2026-12-29)."""
        with ui.column().classes("wb-page" + {"loose": " wb-loose", "form": " wb-loose wb-form"}.get(look, "")) as col:
            yield col

    @contextmanager
    def card(classes: str = "", style: str = ""):
        with ui.column().classes(f"wb-card gap-3 {classes}").style(style) as c:
            yield c

    def chip(text: str, tone: str) -> None:
        ui.html(chip_html(text, tone), sanitize=False)

    def btn(text: str, on_click: Any = None, kind: str = "outline", icon: str | None = None) -> Any:
        # no Quasar colour except for the primary button: its bg-* class would win over the outline / danger style
        b = ui.button(text, on_click=on_click, icon=icon, color="primary" if kind == "primary" else None
                      ).props("unelevated no-caps").classes(f"wb-{kind}")
        return b

    from orchestrator.web_layout import HISTORY_SCRIPT, KEEP_SCRIPT, LOG_SCRIPT, ONLINE_SCRIPT, register_layout
    layout = register_layout(ui, chip, btn, lambda *a: banner(*a))
    help_icon, step, tile, action_bar = (layout[k] for k in ("help_icon", "step", "tile", "action_bar"))
    submit_button, activity_log, stop_reason = layout["submit_button"], layout["activity_log"], layout["stop_reason"]

    @contextmanager
    def labeled(text: str, classes: str = "w-full", hint: str = ""):
        """A field: the label above (its explanation behind ?, user request 2026-12-29: a grey line under every box read
        crowded) and the control; in a `wb-fields` grid the two rows line up across the columns."""
        with ui.column().classes(f"gap-0 wb-field {classes}") as c:
            with ui.element("div").classes("wb-label-row"):
                ui.label(text).classes("wb-label")
                help_icon(hint)
            yield c

    @contextmanager
    def section(title: str, note: str = "", first: bool = False):
        """A part of a card: a small heading, an optional note behind ?, and a line above unless it is the card's first
        part. Said by the caller, not found by a CSS sibling rule: a part inside a ui.refreshable sits in a container
        of its own and has no sibling."""
        with ui.column().classes("wb-section w-full gap-3" + ("" if first else " wb-section-line")) as c:
            with ui.row().classes("items-center gap-2 no-wrap"):
                ui.label(title).classes("wb-section-title")
                help_icon(note)
            yield c

    @contextmanager
    def form_row(text: str, help_text: str = "", tag: bool = False):
        """One setting per line: label (explanation behind the ? icon) | control | optional status chip. Yields the
        chip (None without `tag`)."""
        with ui.element("div").classes("wb-frow" + (" has-tag" if tag else "")) as row:
            with ui.row().classes("wb-frow-label gap-1 no-wrap"):
                ui.label(text)
                help_icon(help_text)
            body = ui.column().classes("w-full gap-1 min-w-0")
            chip_box = ui.html("", sanitize=False).classes("wb-frow-tag") if tag else None
        row.chip = chip_box
        with body:
            yield row

    def set_status(row: Any, text: str, tone: str, sentence: str, line: Any) -> None:
        """The chip says it once; the sentence is its tooltip, and a visible line only when something is wrong."""
        row.chip.content = chip_html(text, tone)
        row.chip._props["title"] = sentence
        row.chip.update()
        line.text = sentence if tone == "red" else ""
        line.set_visibility(tone == "red")

    def models_used(runs: list[dict[str, Any]], label_of: Any) -> None:
        """使用的模型: what each stage's latest run used (recorded since 2026-12-27)."""
        from orchestrator.web_models import used_models
        lines = used_models(runs, label_of, backend.agent_names())
        if lines:
            ui.label("使用的模型").classes("wb-label mt-2")
            with ui.element("div").classes("wb-facts small"):
                for stage, text in lines:
                    ui.label(stage).classes("k")
                    ui.label(text).classes("v")

    def readonly_box(text: str) -> None:
        ui.label(text or "—").classes("wb-readonly")

    def banner(title: str, text: str = "", tone: str = "amber") -> Any:
        with ui.row().classes(f"wb-banner wb-banner-{tone} items-center no-wrap gap-4") as row:
            with ui.column().classes("gap-1 grow"):
                ui.label(title).classes("wb-banner-title")
                if text:
                    ui.label(text).classes("wb-pre")
        return row

    def stall_banner() -> None:
        """Red bar when items wait but the background loop is not running (lesson 29), with 启动后台处理."""
        @ui.refreshable
        def bar() -> None:
            why = backend.pipeline_stall()
            if not why:
                return
            with banner("后台处理没有在运行", why, "red"):
                def resume() -> None:
                    ui.notify(backend.resume_pipeline(), type="positive", multi_line=True)
                    bar.refresh()
                btn("启动后台处理", resume, "primary", "restart_alt")
        bar()
        redraw_on_change(bar, backend.pipeline_stall)

    def error_box(text: str) -> None:
        banner("出错了", text, "red")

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

    def confirm_dialog(title: str, lines: list[str], ok: str, on_ok: Any, tone: str = "primary",
                       note: dict[str, str] | None = None, note_label: str = "备注",
                       other: tuple[str, Any] | None = None) -> None:
        """A confirmation: title, explanation, optional note field, 返回 / ok. `other`: a second way to go on, as
        (button, action), beside ok."""
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-4").style("max-width:720px;width:92vw"):
            ui.label(title).classes("wb-h2 text-2xl")
            for i, line in enumerate(lines):
                ui.label(line).classes("wb-pre" + (" font-bold text-lg" if i == 0 else " wb-muted"))
            if note is not None:
                with labeled(note_label):
                    ui.textarea(placeholder="填写需传给后续步骤的信息").props("outlined autogrow").classes(
                        "w-full").bind_value(note, "text")
            ui.separator()
            with ui.row().classes("w-full justify-end gap-3"):
                btn("返回", dlg.close)

                async def go(action: Any = on_ok) -> None:
                    dlg.close()
                    r = action()
                    if inspect.isawaitable(r):
                        await r
                if other:
                    btn(other[0], lambda: go(other[1]))
                btn(ok, lambda: go(), "danger" if tone == "danger" else "primary")
        dlg.open()

    # ---------------------------------------------------------- form fields (entry and 修改任务信息)
    def field_widgets(fields: list[dict[str, Any]], kind: str, values: dict[str, str] | None = None,
                      extra: Any = None) -> dict[str, Any]:
        """Widgets for the configured fields (attachments excluded): primary fields and textareas in the open,
        the rest under "其他需求属性 / 其他问题属性". `extra(grid)` may add a widget next to the primary ones."""
        values = values or {}
        widgets: dict[str, Any] = {}
        fields = [f for f in fields if f["type"] != "attachments"]
        by_key = {f["key"]: f for f in fields}
        primary = [by_key[k] for k in PRIMARY_FIELDS[kind] if k in by_key]
        texts = [by_key[k] for k in OPEN_TEXTAREAS[kind] if k in by_key]
        shown = {f["key"] for f in primary + texts} | {"source_req_id"}
        others = [f for f in fields if f["key"] not in shown]

        def make(f: dict[str, Any]) -> Any:
            with labeled(f["label"] + (" *" if f.get("required") else "")) as box:
                if f["type"] == "select":
                    w = ui.select(f.get("options", []), value=f.get("default"), with_input=True,
                                  new_value_mode="add-unique", clearable=True).props("outlined dense")
                elif f["type"] == "textarea":
                    w = ui.textarea().props("outlined autogrow")
                else:
                    w = ui.input().props("outlined dense")
                w.classes("w-full")
                if f.get("hint"):
                    w._props["hint"] = str(f["hint"])
                v = values.get(f["key"])
                if v:
                    if f["type"] == "select" and v not in (f.get("options") or []):
                        w.set_options(list(f.get("options") or []) + [v])
                    w.value = v
            widgets[f["key"]] = w
            w.box = box
            return w

        if primary or extra:
            with ui.element("div").classes("wb-grid-4") as grid:
                for f in primary:
                    make(f)
                if extra:
                    extra(grid)
        with ui.element("div").classes("wb-grid-2"):
            for f in texts:
                make(f)
        if others:
            name = "其他问题属性" if kind == "bug" else "其他需求属性"
            hint = "、".join(f["label"] for f in others[:3]) + ("等" if len(others) > 3 else "")
            with ui.expansion(f"{name}　{hint}").classes("w-full text-primary").props("dense header-class=text-primary"):
                with ui.element("div").classes("wb-grid-4"):
                    for f in others:
                        if f["type"] != "textarea":
                            make(f)
                with ui.element("div").classes("wb-grid-2"):
                    for f in others:
                        if f["type"] == "textarea":
                            make(f)

        def refresh_visibility(*_: Any) -> None:
            vals = {k: (w.value or "") for k, w in widgets.items()}
            for f in fields:
                if f["key"] in widgets:
                    widgets[f["key"]].box.set_visibility(reqsheet.visible(f, vals))
        for f in fields:
            for dep in (f.get("show_if") or {}):
                if dep in widgets:
                    widgets[dep].on_value_change(refresh_visibility)
        refresh_visibility()
        return widgets

    def skip_box(current: list[str] | None = None, label: str = "选择要跳过的流程") -> dict[str, Any]:
        """跳过的流程: one checkbox per ASPICE process, none ticked by default. Ticking SWE.3 also ticks and locks
        SWE.4: swuv derives its test cases from the SWDD."""
        boxes: dict[str, Any] = {}
        cur = set(normalize_skip(current or []))

        def sync(*_: Any) -> None:
            if len(boxes) < len(SKIP_KEYS):
                return
            if boxes["swe3"].value:
                boxes["swe4"].value = True
                boxes["swe4"].disable()
            else:
                boxes["swe4"].enable()
        with labeled(label) if label else nullcontext():      # none under a card already titled 跳过的流程
            with ui.row().classes("gap-x-8 gap-y-1 items-center flex-wrap"):
                for k in SKIP_KEYS:
                    boxes[k] = ui.checkbox(f"跳过 {SKIP_LABEL[k]}", value=k in cur, on_change=sync)
        sync()
        return boxes

    def dialog_head(title: str, dlg: Any, close: str = "关闭") -> None:
        """Title and 关闭 of a long dialog: stays at the top while its content scrolls."""
        with ui.row().classes("wb-dlg-head w-full items-center no-wrap gap-4"):
            ui.label(title).classes("wb-h2 text-2xl grow")
            btn(close, dlg.close)

    def skip_values(boxes: dict[str, Any]) -> list[str]:
        return [k for k in SKIP_KEYS if boxes[k].value]

    def field_values(widgets: dict[str, Any]) -> dict[str, str]:
        return {k: str(w.value or "") for k, w in widgets.items() if w.box.visible}

    def attachment_box(f: dict[str, Any], existing: list[dict[str, Any]] | None = None,
                       label: bool = True, files: list[tuple[str, bytes]] | None = None) -> list[tuple[str, bytes]]:
        """Attachments: drop / pick several files, or paste screenshots anywhere on the page (Ctrl+V). `files`: those
        added before the page was left."""
        files = files if files is not None else []
        names = "、".join(a["name"] for a in existing or [])
        if label:
            ui.label(f["label"] + (f" · {names}" if names else "")).classes("wb-label")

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
            if len(files) + len(existing or []) >= MAX_ATTACHMENTS:
                ui.notify(f"附件最多 {MAX_ATTACHMENTS} 个", type="warning")
                return
            files.append((e.file.name, await e.file.read()))
            listing.refresh()

        up = ui.upload(label=("追加附件 · " if existing else "") + "拖入文件，或粘贴截图（Ctrl+V）；点右侧 + 选择文件",
                       multiple=True, auto_upload=True, max_file_size=MAX_ATTACHMENT_BYTES, on_upload=on_upload,
                       on_rejected=lambda: ui.notify(f"有文件超过 {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB，未加入",
                                                     type="warning")
                       ).props("flat bordered").classes("w-full drop-zone")
        ui.add_body_html("<script>document.addEventListener('paste', (ev) => {"
                         " const files = ev.clipboardData && ev.clipboardData.files; if (!files || !files.length) return;"
                         f" const up = getElement({up.id}); if (!up) return;"
                         " const t = new Date().toTimeString().slice(0, 8).replaceAll(':', '');"
                         " const named = Array.from(files).map((f, i) => (f.name && f.name !== 'image.png') ? f :"
                         "   new File([f], '截图-' + t + (i ? '-' + i : '') + '.' + ((f.type.split('/')[1]) || 'png'), {type: f.type}));"
                         " up.$refs.qRef.addFiles(named); ev.preventDefault(); });</script>")
        listing()
        return files

    def tabs(options: dict[str, str], value: str, on_change: Any) -> Any:
        t = ui.tabs(value=value, on_change=lambda e: on_change(e.value)).classes("wb-tabs w-full").props(
            "align=left no-caps inline-label")
        with t:
            for key, text in options.items():
                ui.tab(key, text)
        return t

    # ================================================================== 任务列表
    @ui.page("/")
    def list_page(tab: str = "current", q: str = "", project: str = "", kind: str = "", status: str = "",
                  page_no: int = 1, board: str = "") -> None:
        """The 任务列表 of every board: processing first, then the queue in the order it runs, then the rest."""
        frame("任务列表", "/")
        st = {"tab": tab if tab in ("current", "history") else "current", "q": q, "project": project,
              "board": board if board in BOARD_TEXT else "", "kind": kind, "status": status, "page": max(1, page_no)}

        def kinds() -> dict[str, str]:
            from orchestrator.design import KIND_TITLE
            from orchestrator.verify import CREATABLE, KIND_TITLE as VERIFY_TITLE
            per_board = {"dev": {"requirement": "需求", "bug": "问题"}, "design": dict(KIND_TITLE),
                         "verify": {k: VERIFY_TITLE[k] for k in CREATABLE}, "integrate": {"integrate": "软件集成"}}
            out = {"": "全部类型"}
            for b, ks in per_board.items():
                if not st["board"] or st["board"] == b:
                    out.update(ks)
            return out

        def remember() -> None:              # the filters live in the address, so 返回 brings them back
            ui.navigate.history.replace("/?" + urlencode({k if k != "page" else "page_no": v
                                                          for k, v in st.items() if v not in ("", 1, "current")}))

        def filtered() -> list[dict[str, Any]]:
            q = st["q"].strip().lower()
            out = []
            for r in backend.task_rows():
                if r["history"] != (st["tab"] == "history"):
                    continue
                if q and q not in (r["id"] + " " + r["source_req_id"] + " " + r["title"]).lower():
                    continue
                if st["project"] and r["project"] != st["project"]:
                    continue
                if st["board"] and r["board"] != st["board"]:
                    continue
                if st["kind"] and r["raw_kind"] != st["kind"]:
                    continue
                s = st["status"]
                if s == "running" and not r["running"]:
                    continue
                if s == "new" and not r["queue_no"]:          # 排队中: development "new", design "queued"
                    continue
                if s == "push_pending" and not r["push_pending"]:
                    continue
                if s not in ("", "running", "new", "push_pending") and r["status"] != s:
                    continue
                out.append(r)
            return out

        with page():
            with ui.row().classes("w-full items-center gap-3"):
                ui.label("开发、设计、验证、集成任务共用一个处理位置，同一时间只处理一个；排队的按实际执行顺序标出第几位。"
                         ).classes("wb-muted")        # no page title: the tab above says it (user request 2026-12-19)
                # no 新建… buttons here (user request 2026-12-23): each board's new-task page is its side bar entry
            stall_banner()
            with card("gap-5"):
                def set_tab(v: str) -> None:
                    st.update(tab=v, status="", page=1)
                    status_sel.set_options(CURRENT_STATUS if v == "current" else HISTORY_STATUS, value="")
                    refresh()
                tabs({"current": "当前任务", "history": "历史任务"}, st["tab"], set_tab)
                with ui.element("div").classes("w-full").style(
                        "display:grid;grid-template-columns:2fr .8fr 1.1fr 1fr 1fr;gap:16px 24px") as filters:
                    filters.classes("wb-grid-filters")
                    with labeled("搜索"):
                        ui.input(placeholder="搜索任务编号、来源 ID 或标题", value=st["q"],
                                 on_change=lambda e: (st.update(q=e.value or "", page=1), refresh())
                                 ).props("outlined dense clearable").classes("w-full")

                    def set_board(v: str) -> None:
                        st.update(board=v or "", page=1)
                        if st["kind"] not in kinds():
                            st["kind"] = ""
                        kind_sel.set_options(kinds(), value=st["kind"])
                        refresh()
                    with labeled("板块"):
                        ui.select({"": "全部板块", **BOARD_TEXT}, value=st["board"], on_change=lambda e: set_board(e.value)
                                  ).props("outlined dense").classes("w-full")
                    with labeled("工程"):
                        ui.select({"": "全部工程", **{n: n for n in backend.cfg()["projects"]}}, value=st["project"],
                                  on_change=lambda e: (st.update(project=e.value or "", page=1), refresh())
                                  ).props("outlined dense").classes("w-full")
                    with labeled("类型"):
                        kind_sel = ui.select(kinds(), value=st["kind"] if st["kind"] in kinds() else "",
                                             on_change=lambda e: (st.update(kind=e.value or "", page=1), refresh())
                                             ).props("outlined dense").classes("w-full")
                    with labeled("状态"):
                        status_sel = ui.select(CURRENT_STATUS if st["tab"] == "current" else HISTORY_STATUS,
                                               value=st["status"],
                                               on_change=lambda e: (st.update(status=e.value or "", page=1), refresh())
                                               ).props("outlined dense").classes("w-full")
                ui.add_css("@media (max-width:900px){.wb-grid-filters{grid-template-columns:1fr!important}}")

                @ui.refreshable
                def todo() -> None:
                    if st["tab"] != "current":
                        return
                    def board_of(url: str) -> str:
                        return ("design" if url.startswith("/design/") else "verify" if url.startswith("/verify/")
                                else "integrate" if url.startswith("/integrate/") else "dev")
                    items = [it for it in backend.attention()      # the board chosen in the filter only
                             if not st["board"] or board_of(it["url"]) == st["board"]]
                    if not items:
                        return
                    counts: dict[str, int] = {}
                    for it in items:                        # 待审核 / 阻塞 / 待验收 / 未推送 / 待确认 / 生成失败
                        counts[it["label"]] = counts.get(it["label"], 0) + 1
                    first = items[0]                        # oldest first: 处理 opens it, the banner then moves on
                    what = "、".join(f"{k} {n} 项" for k, n in counts.items() if n)
                    hint = (f"{what}；先处理 {first['id']} {first['title']}" if len(items) > 1
                            else f"{first['id']} {first['title']}（{what.split(' ')[0]}）")
                    with banner(f"{len(items)} 项需要人工处理", hint, "amber"):
                        btn("处理", lambda: ui.navigate.to(first["url"]), "primary")
                        btn("忽略", dismiss_todo).tooltip("这次不再提醒；任务之后又需要处理时会重新提醒")

                def dismiss_todo() -> None:              # defined before todo() first draws the banner (lesson 41)
                    n = backend.dismiss_attention()
                    ui.notify(f"已忽略 {n} 项提醒，任务仍在列表里；之后又需要处理时会重新提醒", type="info")
                    todo.refresh()
                todo()

                @ui.refreshable
                def table() -> None:
                    rows = filtered()
                    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
                    st["page"] = min(st["page"], pages)
                    shown = rows[(st["page"] - 1) * PAGE_SIZE: st["page"] * PAGE_SIZE]
                    with ui.element("div").classes("w-full overflow-auto"):
                        with ui.element("table").classes("wb-table"):
                            with ui.element("tr"):
                                for h in ("编号", "标题", "板块", "类型", "工程", "状态 / 当前阶段", "评审 / 编译 / 单元验证失败", "更新时间"):
                                    with ui.element("th"):
                                        ui.label(h)
                            for r in shown:
                                with ui.element("tr").classes("clickable").on(
                                        "click", lambda _=None, u=r["url"]: ui.navigate.to(u)):
                                    with ui.element("td"):
                                        ui.label(r["id"]).classes("id")
                                    with ui.element("td"):
                                        ui.label(r["title"])
                                    with ui.element("td"):
                                        ui.label(BOARD_TEXT[r["board"]]).classes("wb-nowrap")
                                    with ui.element("td"):
                                        ui.label(r["kind"])
                                    with ui.element("td"):
                                        ui.label(r["project"])
                                    with ui.element("td"):
                                        with ui.row().classes("gap-2 no-wrap items-center"):
                                            chip(r["status_text"], "green" if r["status"] == "done" else r["tone"])
                                            if r["push_pending"]:
                                                chip("未推送", "amber")
                                            if r["queue_no"]:
                                                ui.label(f"第 {r['queue_no']} 位").classes("wb-small wb-nowrap")
                                            elif r["running"]:
                                                ui.label("处理中").classes("wb-small wb-nowrap text-primary")
                                        if r["note"]:
                                            ui.label(r["note"]).classes("wb-small")
                                    with ui.element("td"):
                                        ui.label(r["fails"])
                                    with ui.element("td"):
                                        ui.label(r["updated"])
                    if not rows:
                        ui.label("没有符合条件的任务").classes("wb-muted w-full text-center p-6")
                    with ui.row().classes("w-full items-center"):
                        ui.label(f"共 {len(rows)} 项").classes("wb-muted")
                        ui.space()
                        if pages > 1:
                            ui.pagination(1, pages, value=st["page"],
                                          on_change=lambda e: (st.update(page=e.value), refresh())).props("direction-links")
                        ui.label(f"每页 {PAGE_SIZE} 项 · 第 {st['page']} 页").classes("wb-muted")
                table()

        def refresh() -> None:
            remember()
            todo.refresh()
            table.refresh()

        redraw_on_change(todo, backend.attention)
        redraw_on_change(table, backend.task_rows)

    # ================================================================== 新建任务
    @ui.page("/upload")
    def upload_redirect(kind: str = "requirement") -> None:
        ui.navigate.to(f"/new?tab=batch&kind={kind}")

    @ui.page("/new")
    def new_page(tab: str = "single", kind: str = "requirement") -> None:
        kind = kind if kind in KIND_LABEL else "requirement"
        tab = tab if tab in ("single", "batch") else "single"
        frame("新建任务", "/new")
        filled = kept()
        project = page_project(filled.project)
        old = filled.take(project or "", backend.cfg()["projects"].get(project or "")) or {}
        problems = backend.project_problems(project) if project else ["未设置工程"]
        keep = f"&{urlencode({'project': project})}" if project else ""
        with page("form"):
            with ui.row().classes("w-full items-center gap-4 wb-taskbar"):
                tabs({"single": "单条录入", "batch": "批量导入"}, tab,
                     lambda v: ui.navigate.to(f"/new?tab={v}&kind={kind}{keep}"))
            if not project or problems:
                with banner("未设置工程" if not project else f"工程 {project} 不可用",
                            "在左下角「项目信息」登记工程，再在「所属工程」里选它。" if not project
                            else "；".join(problems), "amber"):
                    btn("项目信息", lambda: ui.navigate.to("/project"))
            if tab == "single":
                single_form(kind, project, bool(problems), filled, old)
            else:
                batch_form(kind, project, bool(problems), filled, old)

    def type_toggle(options: dict[str, str], value: str, on_change: Any) -> None:
        with ui.row().classes("gap-3 no-wrap"):
            for key, text in options.items():
                b = btn(text, lambda _=None, k=key: on_change(k), "soft" if key == value else "outline")
                b.style("min-width:130px")

    def single_form(kind: str, project: str | None, blocked: bool, filled: Any, old: dict[str, Any]) -> None:
        """`old`: what was filled in before the page was left (kept)."""
        typed = old.get("typed") or {}
        fields = backend.fields(kind)
        id_field = next((f for f in fields if f["key"] == "source_req_id"), None)
        id_w = None
        with step("任务"):
            with ui.element("div").classes("wb-grid-2"):
                with labeled("所属工程", "w-full"):
                    project_picker(project)
                with labeled("任务类型", "w-full"):
                    type_toggle({"requirement": "需求", "bug": "问题"}, kind,
                                lambda k: ui.navigate.to(f"/new?tab=single&kind={k}" + (
                                    f"&{urlencode({'project': project})}" if project else "")))
                with labeled("标题", "w-full"):
                    title = ui.input(placeholder="留空时取" + ("问题现象" if kind == "bug" else "描述") + "的第一句",
                                     value=typed.get("title", "")).props("outlined dense").classes("w-full")
                if id_field:
                    with labeled(id_field["label"].replace("ID", " ID"), "w-full"):
                        id_w = ui.input(value=typed.get("id", "")).props("outlined dense").classes("w-full")
        with step("问题内容" if kind == "bug" else "需求内容"):
            widgets = field_widgets([f for f in fields if f["key"] != "source_req_id"], kind, typed.get("fields"))
            for key, v in (typed.get("fields") or {}).items():       # emptied by hand: not the default again
                if not v and key in widgets:
                    widgets[key].value = v
        files: list[tuple[str, bytes]] = []
        att = next((f for f in fields if f["type"] == "attachments"), None)
        if att:
            with step("附件"), ui.column().classes("w-full gap-3"):
                files = attachment_box(att, label=False, files=old.get("files"))
        with step("跳过的流程"):
            skip = skip_box(old.get("skip"), label="")
        now: dict[str, Any] = {"typed": {}, "skip": []}

        def note(*_: Any) -> None:
            now["typed"].update(title=title.value or "", id=(id_w.value or "") if id_w is not None else "",
                                fields={key: x.value for key, x in widgets.items()})
            now["skip"][:] = skip_values(skip)
        for x in (title, *([id_w] if id_w is not None else []), *widgets.values(), *skip.values()):
            x.on_value_change(note)
        note()
        filled.hold(files=files, **now)

        def submit() -> bool:
            values = field_values(widgets)
            if id_w is not None:
                values["source_req_id"] = id_w.value or ""
            rid, check = backend.submit(values, project or "", title.value or "", kind, list(files),
                                        skip=skip_values(skip))
            if not rid:
                ui.notify("不能提交：" + "；".join(check.errors), type="negative", multi_line=True)
                return False
            filled.done()
            ui.notify(f"已提交 {rid}，已加入队列", type="positive")
            for w in check.warnings[:-1]:
                ui.notify(w, type="warning")
            ui.navigate.to(f"/req/{rid}")
            return True
        with action_bar():
            ui.label(f"附件随此任务保存。每个文件最多 {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB，最多 {MAX_ATTACHMENTS} 个。"
                     if att else "提交后生成任务编号，并按提交顺序入队。").classes("wb-muted")
            ui.space()
            submit_button("提交并入队", submit, {}, not blocked)

    def batch_form(kind: str, project: str | None, blocked: bool, filled: Any, old: dict[str, Any]) -> None:
        label = KIND_LABEL[kind]
        state: dict[str, Any] = old.get("state") or {"rows": [], "chosen": set(), "file": "", "problems": []}
        sending: dict[str, Any] = {}
        with step("任务") as part:
            with part.head:
                btn("下载表格模板", lambda: ui.download.content(backend.template(kind), f"{label}表模板.xlsx"))
            with ui.element("div").classes("wb-grid-2"):
                with labeled("所属工程", "w-full"):
                    project_picker(project)
                with labeled("表格类型", "w-full"):
                    type_toggle({"requirement": "需求表", "bug": "问题表"}, kind,
                                lambda k: ui.navigate.to(f"/new?tab=batch&kind={k}" + (
                                    f"&{urlencode({'project': project})}" if project else "")))
            if any(f["type"] == "attachments" for f in backend.fields(kind)):
                ui.label(f"表格导入不含附件：需要带截图、文件等附件的{label}，请用「单条录入」提交。").classes("wb-muted")
        with step("跳过的流程", help="这里的跳过设置对本次导入的全部条目生效。"):
            skip = skip_box(old.get("skip"), label="")
        skipped = skip_values(skip)
        for x in skip.values():
            x.on_value_change(lambda _: skipped.__setitem__(slice(None), skip_values(skip)))
        filled.hold(state=state, skip=skipped)

        async def on_upload(e: Any) -> None:
            data = await e.file.read()
            rows, problems = backend.parse_upload(data, e.file.name, kind)
            state.update(rows=rows, problems=problems, file=e.file.name,
                         chosen={r.row for r in rows if not r.check.errors and not r.example})
            body.refresh()

        @ui.refreshable
        def body() -> None:
            rows = state["rows"]
            if not state["file"]:
                with ui.column().classes("w-full items-center gap-2 p-6 rounded-xl").style(
                        "background:#EAF0FE;border:1px dashed #9DB4E8"):
                    ui.icon("upload").classes("text-4xl text-primary")
                    ui.label("拖入 Excel 文件").classes("text-2xl font-bold")
                    ui.label("支持 .xlsx。按中英文表头识别列，列顺序不限。").classes("wb-muted")
                    ui.upload(label="拖到这里，或点右侧 + 选择文件", auto_upload=True, on_upload=on_upload
                              ).props("accept=.xlsx,.xls flat bordered").classes("drop-zone w-[480px] max-w-full")
                ui.label("上传后先预览校验结果，再选择要导入的行。").classes("wb-muted")
            else:
                with ui.row().classes("w-full items-center rounded-xl p-4 no-wrap").style("background:#EEF2F8"):
                    chip("XLSX", "green")
                    ui.label(state["file"]).classes("text-lg font-bold grow")
                    ui.upload(label="更换文件", auto_upload=True, on_upload=on_upload
                              ).props("accept=.xlsx,.xls flat bordered").classes("drop-zone w-64")
                for p in state["problems"]:
                    banner("表格有问题", p, "red")
                errors = sum(1 for r in rows if r.check.errors)
                examples = sum(1 for r in rows if r.example)
                with ui.row().classes("items-baseline gap-6"):
                    ui.label("识别预览").classes("wb-h2 text-2xl")
                    ui.label(f"识别 {len(rows)} 行 · 已选 {len(state['chosen'])} 行 · {errors} 行有错误 · {examples} 行为示例"
                             ).classes("wb-muted")
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("", "行号", reqsheet.ID_LABEL[kind], "问题现象" if kind == "bug" else "描述", "校验结果"):
                            with ui.element("th"):
                                ui.label(h)
                    for r in rows:
                        with ui.element("tr"):
                            with ui.element("td"):
                                cb = ui.checkbox(value=r.row in state["chosen"],
                                                 on_change=lambda e, n=r.row: toggle(n, e.value))
                                if r.check.errors:
                                    cb.disable()
                            for v in (r.row, r.values.get("source_req_id", ""), r.values.get("description", "")[:60]):
                                with ui.element("td"):
                                    ui.label(str(v))
                            with ui.element("td"):
                                with ui.row().classes("items-center gap-3 no-wrap"):
                                    if r.check.errors:
                                        dup = any("重复" in x for x in r.check.errors)
                                        chip("ID 重复" if dup else "有错误", "red")
                                        ui.label("；".join(r.check.errors)).classes("text-red-700")
                                    elif r.example:
                                        chip("默认跳过", "grey")
                                    else:
                                        chip("通过", "green")
                                        if r.check.warnings:
                                            ui.label("；".join(r.check.warnings)).classes("wb-small")
                if errors:
                    ui.label("请在原表更正错误行，再重新上传。").classes("wb-muted")
            submit_bar.refresh()

        @ui.refreshable
        def submit_bar() -> None:
            n = len(state["chosen"])
            submit_button(f"导入所选 {n} 条" if n else "导入所选条目", do_import, sending, bool(n) and not blocked)

        def toggle(row: int, on: bool) -> None:
            (state["chosen"].add if on else state["chosen"].discard)(row)
            body.refresh()

        def do_import() -> bool:
            rows = [r.values for r in state["rows"] if r.row in state["chosen"]]
            created, messages = backend.import_rows(rows, project or "", kind, skip=skip_values(skip))
            if not created:
                ui.notify(f"没有导入任何{label}：" + "；".join(messages), type="negative", multi_line=True)
                return False
            filled.done()
            ui.notify(f"已导入 {len(created)} 条：{', '.join(created)}，已按表格顺序入队", type="positive", multi_line=True)
            for m in messages[:-1]:
                ui.notify(m, type="warning", multi_line=True)
            ui.navigate.to("/")
            return True
        with step("表格文件"):
            body()
        with action_bar():
            submit_bar()

    # ================================================================== 任务详情
    @ui.page("/req/{rid}")
    def detail_page(rid: str) -> None:
        frame(rid, "/")
        dialogs = ui.element("div")          # outside the refreshing body: an open dialog survives the refresh
        drafts: dict[str, Any] = {"comment": "", "selected": None, "sel_init": False, "to": None, "reset": None,
                                  "resume_note": "", "accept_comment": ""}

        def act(action: str, note: str = "") -> None:
            from orchestrator.machine import ActionError
            try:
                msg = backend.control(rid, action, note)
            except (ActionError, KeyError) as e:
                ui.notify(str(e), type="negative", multi_line=True)
            else:
                ui.notify(msg, type="positive", multi_line=True)
            body.refresh()

        def do_decide(action: str, comment: str = "", **kw: Any) -> None:
            from orchestrator.gitops import GitError
            from orchestrator.machine import ActionError
            try:
                msg = backend.decide(rid, action, comment=comment, **kw)
            except (ActionError, GitError, KeyError) as e:
                ui.notify(f"操作失败：{e}", type="negative", multi_line=True)
                body.refresh()
                return
            drafts.update(comment="", selected=None, sel_init=False, to=None, reset=None, resume_note="")
            ui.notify(msg, type="positive", multi_line=True)
            body.refresh()

        def show_text(title: str, text: str, markdown: bool = True) -> None:
            dialogs.clear()
            with dialogs, ui.dialog().props("maximized") as dlg, ui.card().classes("w-full"):
                dialog_head(title, dlg)
                if not text:
                    ui.label("内容不存在或无法读取").classes("text-red-700")
                elif markdown:
                    ui.markdown(text).classes("w-full max-w-5xl mx-auto")
                else:
                    ui.label(text).classes("wb-pre w-full max-w-5xl mx-auto")
            dlg.open()

        def all_timeline(items: list[dict[str, str]]) -> None:
            dialogs.clear()
            with dialogs, ui.dialog() as dlg, ui.card().classes("wb-card").style("max-width:900px;width:94vw;max-height:88vh"):
                dialog_head(f"{rid} 状态时间线（共 {len(items)} 条）", dlg)
                with ui.scroll_area().classes("w-full").style("height:70vh"):
                    timeline_items(items, full=True)
            dlg.open()

        def timeline_items(items: list[dict[str, str]], full: bool = False) -> None:
            for i, t in enumerate(items):
                with ui.column().classes("wb-tl-item gap-1 w-full" + (" first" if i == 0 else "")):
                    ui.label(f"{t['full_time'] if full else t['time']}  {t['from']} → {t['to']}").classes("head")
                    note = t["note"] if full else t["note"][:160] + ("…" if len(t["note"]) > 160 else "")
                    if note:
                        ui.label(note + (f"（{t['actor']}）" if full else "")).classes("note")

        def timeline_card(d: dict[str, Any], n: int = 4) -> None:
            with card("gap-4"):
                with ui.row().classes("w-full items-center"):
                    ui.label("状态时间线").classes("wb-h2 text-2xl grow")
                    btn("查看全部", lambda: all_timeline(d["timeline"]))
                ui.separator()
                timeline_items(d["timeline"][:n])

        def content_dialog(r: dict[str, Any]) -> None:
            kind = kind_of(r)
            fields = {f["key"]: f for f in backend.fields(kind)}
            dialogs.clear()
            with dialogs, ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style(
                    "max-width:960px;width:94vw;max-height:88vh;overflow:auto"):
                dialog_head(("问题内容" if kind == "bug" else "需求内容") + f" · {rid}", dlg)
                content_body(r, fields)
            dlg.open()

        def content_body(r: dict[str, Any], fields: dict[str, Any]) -> None:
            kind = kind_of(r)
            ui.label(fields.get("description", {}).get("label", "问题现象" if kind == "bug" else "描述")).classes("wb-label")
            ui.label(r["description"]).classes("wb-pre")
            attrs = r.get("attributes") or {}
            for k, v in attrs.items():
                if fields.get(k, {}).get("type") == "textarea":
                    ui.label(fields[k]["label"]).classes("wb-label mt-2")
                    ui.label(v).classes("wb-pre")
            for i, c in enumerate(r["acceptance_criteria"], 1):
                ui.label(f"验证准则 {i}：{c}")
            if r.get("source_req_id"):
                ui.label(f"{reqsheet.ID_LABEL[kind]}：{r['source_req_id']}").classes("wb-muted")
            for k, v in attrs.items():
                if fields.get(k, {}).get("type") != "textarea":
                    ui.label(f"{fields.get(k, {}).get('label', k)}：{v}").classes("wb-muted")
            if r.get("attachments"):
                ui.label(f"附件（{len(r['attachments'])}）").classes("wb-label mt-2")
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

        # ---------------------------------------------------------- header actions
        def ask_continue(r: dict[str, Any]) -> None:
            restart = backend.workflow().would_restart(r)
            frm = r.get("paused_from") or "new"
            note = {"text": ""}
            if restart:
                lines = ["任务信息或影响流程的工程设置已修改，将从设计阶段重新开始。",
                         "继续后删除 worktree、临时分支和已有方案，重新排队后从设计方案 A 开始。"]
            elif r.get("pause"):
                lines = [f"回到「{wd.label(frm)}」，从停下的地方接着做，已完成的部分不重做。",
                         "用量还没有恢复时会再次暂停。"]
            else:
                lines = [f"回到「{wd.label(frm)}」并从步骤开头重做。" if frm != "new" else "回到队列，按顺序处理。",
                         "任务信息和影响重跑的工程设置未修改。"]
            confirm_dialog(f"继续 {rid}", lines, "确认继续", lambda: act("continue", note["text"]), note=note)

        def ask_cancel() -> None:
            confirm_dialog(f"取消 {rid}", ["取消后任务结束，不能再继续。",
                                         "将结束正在进行的工作，并清理该任务的 worktree 和临时分支。"],
                           "确认取消", lambda: act("cancel"), tone="danger")

        def ask_repush(r: dict[str, Any]) -> None:
            note = {"text": ""}
            if not merges(r):
                confirm_dialog(f"重新推送 {rid}", [f"把临时分支 {r.get('feature_branch') or ''} 推送到远程。",
                                               "没有合并：不动开发分支，临时分支保留。"],
                               "确认推送", lambda: do_decide("push", note["text"]), note=note)
                return
            confirm_dialog(f"重新推送 {rid}", [f"把临时分支 {r.get('feature_branch') or ''} 和开发分支推送到远程。",
                                           "推送前会先和远程开发分支同步；推送成功后删除本地临时分支，清除「未推送」标记。"],
                           "确认推送", lambda: do_decide("push", note["text"]), note=note)

        def header(d: dict[str, Any], ctl: dict[str, Any] | None) -> None:
            r = d["req"]
            s = r["status"]
            with ui.row().classes("wb-taskbar w-full items-center gap-4"):      # always in view (position: sticky)
                btn("返回任务列表", lambda: ui.navigate.back(), icon="chevron_left")
                ui.label(r["id"]).classes("wb-h2")
                chip(wd.label_of(r, s), "green" if s == "done" else d["tone"])
                if r.get("push_pending"):
                    chip("未推送", "amber")
                ui.space()
                with ui.row().classes("gap-3"):
                    buttons = []
                    if s == "paused":
                        buttons += [btn("修改信息", lambda: open_edit()), btn("继续", lambda: ask_continue(r), "primary")]
                    elif s not in wd.HISTORY and s != "pending_acceptance":     # merged: accept or reopen only
                        if s == "new" and not r.get("resume_to"):     # started already: pause first
                            buttons.append(btn("修改信息", lambda: open_edit()))
                        buttons.append(btn("暂停", lambda: act("pause")))
                    if s not in wd.HISTORY and s != "pending_acceptance":
                        buttons.append(btn("取消任务", ask_cancel, "danger"))
                    if s in ("done", "pending_acceptance") and r.get("push_pending"):
                        buttons.append(btn("重新推送", lambda: ask_repush(r), "primary"))
                    if ctl:
                        for x in buttons:
                            x.disable()
            with ui.column().classes("gap-3 w-full"):
                ui.label(f"{r['id']} {r['title']}").classes("wb-title")
                sub = subtitle(d)
                if sub:
                    ui.label(sub).classes("wb-muted text-base")
                with ui.row().classes("items-center gap-x-12 gap-y-1 wb-muted text-base"):
                    ui.label(f"工程 {r['project']} · 类型 {KIND_LABEL[kind_of(r)]}")
                    if skip_text(r):
                        ui.label(f"跳过 {skip_text(r)}")
                m = d["merge"]
                with ui.element("div").classes("wb-branches"):
                    ui.label("临时分支").classes("k")
                    with ui.row().classes("items-center gap-3"):
                        if m["temp"]:
                            ui.label(m["temp"]).classes("wb-branch")
                        if m["temp_note"]:
                            ui.label(m["temp_note"])
                    ui.label("合并进开发分支").classes("k")
                    with ui.row().classes("items-center gap-3"):
                        if m["merge"]:
                            ui.label(m["target"]).classes("wb-branch")
                            ui.label(m["source"])
                        else:
                            ui.label(m["decision"]).classes("font-bold")
                            ui.label(f"从 {m['target']} 拉出（{m['source']}）")
            if ctl:
                with banner(f"正在{control.LABEL[ctl['action']]}，等待后台确认…",
                            f"当前步骤（{wd.label(s)}）结束后完成；完成前不能进行其他任务操作。", "blue"):
                    ui.spinner(size="lg")

        def subtitle(d: dict[str, Any]) -> str:
            r, s = d["req"], d["req"]["status"]
            if s == "pending_approval":
                return f"第 {r['design']['round']} 轮"
            if s in ("paused", "blocked"):
                return f"停在{wd.label(d['where'])}" if d["where"] != "new" else "停在排队中"
            if s == "new" and r.get("resume_to"):          # approved / resumed while another item ran
                return f"等当前任务走到等待点后，接着从「{wd.label(r['resume_to'])}」继续"
            if s == "develop":
                frm = (r.get("feedback") or {}).get("from")
                return {"code_review": "代码评审后返工", "build_check": "编译失败后返工", "unit_verify": "单元验证失败后返工",
                        "merging": "合并冲突后返工"}.get(frm, "")
            return ""

        def stage_bar(d: dict[str, Any]) -> None:
            parts = []
            for st in d["stages"]:
                mark = "✓" if st["state"] == "done" else ""
                notes = "".join(f'<div class="note">{esc(n)}</div>' for n in st["notes"])
                parts.append(f'<div class="wb-stage {st["state"]} tone-{st["tone"] or "blue"}"><div class="dot">{mark}</div>'
                             f'<div class="name">{esc(st["name"])}</div>{notes}</div>')
            with card():
                ui.html(f'<div class="wb-stages">{"".join(parts)}</div>', sanitize=False).classes("w-full")

        # ---------------------------------------------------------- panels per state
        def activity_card(r: dict[str, Any]) -> None:
            with card("gap-3 grow"):
                with ui.row().classes("w-full items-center"):
                    ui.label("最近执行动作").classes("wb-h2 text-2xl grow")
                    stamp = ui.label().classes("wb-small")
                ui.separator()

                more = activity_log(lambda: backend.task_log(rid, r.get("created_at", ""), r["status"]), wd.label, who=True)

                def refresh() -> None:
                    stamp.text = "每 5 秒刷新 · " + datetime.now().strftime("%H:%M:%S")
                    more()
                refresh()
                who = backend.agent_names().get(models.agent_for(backend.cfg(), f"dev.{r['status']}") or "", "")
                ui.label(f"当前步骤由 {who} 执行。" if who else
                         "编译门禁和合并由编排程序执行，以记录的步骤状态与结果为准。" if r["status"] in ("build_check", "merging")
                         else "").classes("wb-muted")
                models_used(r.get("runs") or [], wd.label)
                ui.timer(5.0, refresh)

        def code_review_card(r: dict[str, Any]) -> None:
            """代码评审 (user request 2026-12-31): the latest one; nothing before the first."""
            res = (r.get("outputs") or {}).get("code_review")
            if not res:
                return
            n = sum(1 for x in r.get("runs") or [] if x.get("step") == "code_review" and x.get("outcome") in ("ok", "fail"))
            with card("gap-2"):
                ui.label("代码评审").classes("wb-h2")
                web_review.draw(ui, chip, res, f"第 {n} 次" if n > 1 else "")

        def failure_card(d: dict[str, Any]) -> None:
            r, f = d["req"], d["failure"]
            c = r.get("counters") or {}
            with card("gap-3"):
                open_ = {"v": bool(f) and f["step"] != "code_review"}      # its findings are in the card above
                with ui.row().classes("w-full items-center gap-4 no-wrap wb-cols"):
                    with ui.row().classes("items-center gap-1 grow cursor-pointer") as head:
                        ui.label("最近一次失败详情").classes("wb-h2 text-xl")
                        arrow = ui.icon("expand_less" if open_["v"] else "expand_more").classes("text-xl wb-muted")
                    chip(f"代码评审 {c.get('review_fail', 0)} / 3", "amber" if c.get("review_fail") else "grey")
                    chip(f"编译门禁 {c.get('build_fail', 0)} / 3", "amber" if c.get("build_fail") else "grey")
                    chip(f"单元验证 {c.get('unit_verify_fail', 0)} / 3", "amber" if c.get("unit_verify_fail") else "grey")
                    btn("查看需求内容", lambda: content_dialog(r))
                exp = ui.column().classes("w-full gap-2")
                exp.set_visibility(open_["v"])

                def flip() -> None:
                    open_["v"] = not open_["v"]
                    exp.set_visibility(open_["v"])
                    arrow.name = "expand_less" if open_["v"] else "expand_more"
                head.on("click", flip)
                with exp:
                    if not f:
                        ui.label("还没有失败记录").classes("wb-muted")
                    else:
                        meta = [wd.short_time(f["time"]), f["step_label"]]
                        if f["exit_code"]:
                            meta.append(f"退出码 {f['exit_code']}")
                        if f["log"]:
                            meta.append(f["log"])
                        ui.label(" · ".join(meta)).classes("wb-muted")
                        ui.label(f["detail"][-1500:]).classes("wb-mono w-full")

        def review_panel(d: dict[str, Any]) -> None:
            data = backend.review_data(rid)
            names = reviewer_names(d["req"], backend.agent_names())
            bug = kind_of(d["req"]) == "bug"
            if data["previous"]:
                with card():
                    with ui.row().classes("w-full items-center no-wrap gap-8"):
                        ui.label("历轮退回意见").classes("wb-h2")
                        last = data["previous"][-1]
                        ui.label(f"第 {last['round']} 轮 · {last['comment']}").classes("wb-muted grow wb-pre")

                        def show_all() -> None:
                            show_text("历轮退回意见", "\n\n".join(f"第 {p['round']} 轮：{p['comment']}"
                                                                for p in data["previous"]), markdown=False)
                        btn("查看历轮意见", show_all)
            recs = {v["recommend"] for v in data["reviews"]}
            with ui.row().classes("w-full gap-6 no-wrap wb-cols"):
                for side in ("A", "B"):
                    p = data["proposals"][side]
                    with card("gap-2", style="flex:1;min-width:0"):
                        with ui.row().classes("w-full items-center no-wrap"):
                            ui.label(f"方案 {side}" + (" 根因分析 + 修复方案" if bug else "")).classes("wb-h2 text-2xl grow")
                            backers = [v for v in data["reviews"] if v["recommend"] == side]
                            if len(backers) == len(data["reviews"]) and backers:
                                chip("一致推荐", "blue")
                            elif backers:
                                chip(" / ".join(names.get(v["who"], v["who"]) for v in backers) + " 推荐", "blue")
                        ui.label(p["summary"]).classes("wb-pre text-base")
                        ui.label("涉及模块 " + ("、".join(p["modules"]) or "无")).classes("wb-muted")
                        if not p["software_related"]:
                            with ui.row().classes("items-center gap-3 no-wrap"):
                                chip("判断：与软件无关", "amber")
                                ui.label(p["software_reason"]).classes("wb-muted")
                        imp = p.get("impact") or {}
                        if imp:
                            ui.label("文档影响 " + impact_text(imp)).classes("font-bold")
                            if imp.get("reason"):
                                ui.label(imp["reason"]).classes("wb-muted")
                        with ui.row().classes("w-full"):
                            ui.space()
                            btn("查看全文", lambda _=None, s=side: show_text(f"{rid} 方案 {s} 全文", backend.proposal_text(rid, s)))
            with card("gap-2"):
                ui.label("双方评审 · 必须处理").classes("wb-h2")
                with ui.row().classes("w-full gap-8 no-wrap wb-cols"):
                    for v in data["reviews"]:
                        with ui.column().classes("gap-1").style("flex:1;min-width:0"):
                            ui.label(f"{names.get(v['who'], v['who'])} 推荐 {v['recommend']} · A {v['A']}/50 B {v['B']}/50"
                                     ).classes("font-bold text-base")
                            if v["software_opinion"]:
                                ui.label("对「与软件无关」的意见：" + v["software_opinion"]).classes("wb-pre")
                            items = v["must_fix"]
                            if not items:
                                ui.label("没有必须处理的事项").classes("wb-muted")
                            for i, m in enumerate(items[:3], 1):
                                ui.label(f"{i}. {m}").classes("wb-pre")
                            if len(items) > 3:
                                with ui.expansion(f"展开其余 {len(items) - 3} 条").props("dense"):
                                    for i, m in enumerate(items[3:], 4):
                                        ui.label(f"{i}. {m}").classes("wb-pre")
            div = data["divergence"]
            if div:
                with card("gap-3"):
                    with ui.row().classes("w-full items-center no-wrap gap-4"):
                        ui.label("评审分歧 · 双方推荐理由对比").classes("wb-h2 grow")
                        if div["combined"]:
                            c = div["combined"]
                            ui.label(f"两份评审合计 A {c['A']} / B {c['B']}（满分 100）").classes("font-bold")
                    with ui.row().classes("w-full gap-8 no-wrap wb-cols"):
                        for s in div["sides"]:
                            with ui.column().classes("gap-1").style("flex:1;min-width:0"):
                                t = s["totals"]
                                ui.label(f"{names.get(s['who'], s['who'])} 推荐方案 {s['recommend']}"
                                         f" · A {t.get('A')}/50 B {t.get('B')}/50").classes("font-bold text-base")
                                ui.markdown(s["reason"] or "（没有写推荐理由）").classes("w-full")
                    if div["dims"]:
                        who = [s["who"] for s in div["sides"]]
                        head = "".join(f"<th>{esc(names.get(w, w))}：A / B</th>" for w in who)
                        rows = "".join(
                            f"<tr><td>{esc(x['label'])}</td>"
                            + "".join(f"<td>{esc(x[w]['A'])} / {esc(x[w]['B'])}</td>" for w in who)
                            + f"<td>{chip_html('看法相反', 'amber') if x['split'] else ''}</td></tr>"
                            for x in div["dims"])
                        ui.html(f'<table class="wb-table"><tr><th>评分维度</th>{head}<th></th></tr>{rows}</table>',
                                sanitize=False).classes("w-full")
            if not drafts["sel_init"]:
                drafts["selected"], drafts["sel_init"] = data["suggested"], True
            with card():
                with ui.row().classes("w-full gap-8 no-wrap wb-cols"):
                    with labeled("审核意见（退回时必填）", "grow"):
                        ui.textarea(placeholder="填写审核决定或需要确认的事项").props("outlined autogrow").classes(
                            "w-full").bind_value(drafts, "comment")
                    with ui.column().classes("gap-3").style("min-width:420px"):
                        hint = ("双方一致推荐 " + data["suggested"]) if data["consensus"] else "双方推荐不一致，请选择"
                        if data["combined"] and not data["consensus"]:
                            c = data["combined"]
                            hint += f"（合计 A {c['A']} / B {c['B']}）"
                        ui.label(f"选定方案 · {hint}").classes("wb-label")

                        @ui.refreshable
                        def picker() -> None:
                            with ui.row().classes("gap-3"):
                                for s in ("A", "B"):
                                    btn(f"方案 {s}", lambda _=None, s=s: (drafts.update(selected=s), picker.refresh()),
                                        "soft" if drafts["selected"] == s else "outline").style("min-width:130px")
                        picker()
                        with ui.row().classes("gap-3 no-wrap"):
                            btn("退回", ask_return)
                            btn("拒绝", ask_reject, "danger")
                            btn("通过并开始开发", ask_approve, "primary").classes("grow")
                        if data["unrelated"]:
                            btn("确认与软件无关，结束任务", lambda: ask_unrelated(data["unrelated"]))
                        if data["auto_approve"]:
                            ui.label("⏱ " + data["auto_approve"]).classes(
                                "text-amber-800 font-bold" if data["auto_due"] else "wb-muted")

        def ask_approve() -> None:
            s = drafts["selected"]
            if s not in ("A", "B"):
                ui.notify("请先选定方案 A 或 B", type="warning")
                return
            lines = [f"通过 {rid}，选定方案 {s}。", f"之后自动执行：{' → '.join(backend.approval_plan(rid, s))}。"]
            if drafts["comment"].strip():
                lines.append("审核意见：" + drafts["comment"].strip())
            confirm_dialog("确认通过", lines, "通过并开始开发", lambda: do_decide("approve", drafts["comment"], selected=s))

        def ask_return() -> None:
            if not drafts["comment"].strip():
                ui.notify("退回必须填写审核意见：说明要怎么改", type="warning")
                return
            confirm_dialog("确认退回", [f"退回 {rid}：两份方案作废，两个 agent 按你的意见重新设计和评审（约 10 分钟）。",
                                        "审核意见：" + drafts["comment"].strip()], "确认退回",
                           lambda: do_decide("return", drafts["comment"]))

        def ask_unrelated(sides: list[str]) -> None:
            lines = [f"结束 {rid}：方案 {' / '.join(sides)} 判断这项任务与本工程软件无关，你同意后任务结束，不建分支、不改代码。",
                     "需要硬件、结构或其他方面处理的，请按方案里的建议另行安排。"]
            if drafts["comment"].strip():
                lines.append("审核意见：" + drafts["comment"].strip())
            confirm_dialog("确认与软件无关", lines, "确认结束", lambda: do_decide("unrelated", drafts["comment"]))

        def ask_reject() -> None:
            confirm_dialog("确认拒绝", [f"拒绝 {rid}：不做这项任务，流程结束，不能再继续。"], "确认拒绝",
                           lambda: do_decide("reject", drafts["comment"]), tone="danger")

        def blocked_panel(d: dict[str, Any]) -> None:
            r = d["req"]
            choices, origin = backend.resume_choices(rid)
            choices = {k: v.replace(wd.STATUS_TEXT.get(k, k), wd.label(k), 1) for k, v in choices.items()}
            if drafts["to"] not in choices:
                drafts["to"] = origin
            if drafts["reset"] is None:
                drafts["reset"] = any(r["counters"].values())
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
                with card("gap-4", style="flex:1.4;min-width:0"):
                    banner(*stop_reason("需要人工处理", r.get("block_reason") or "（未记录原因）"), "red")
                    if r.get("defect_report"):
                        with ui.expansion("缺陷报告摘要").classes("w-full").props("dense"):
                            ui.label(r["defect_report"]).classes("wb-pre wb-small")
                    with ui.row().classes("w-full items-center no-wrap"):
                        ui.label("在项目信息补充参考脚本或编译说明，再恢复任务。" if d["where"] in ("build_setup", "build_check")
                                 else "先处理好原因（如额度恢复、网络、工具安装），再选择从哪一步恢复；方向不对时放弃。"
                                 ).classes("wb-muted grow")
                        if d["where"] in ("build_setup", "build_check"):
                            btn("项目信息", lambda: ui.navigate.to(f"/project?name={r['project']}"))
                    with ui.row().classes("w-full items-end gap-6 wb-cols"):
                        with labeled("恢复到", "w-[400px] max-w-full"):
                            ui.select(choices).props("outlined dense").classes("w-full").bind_value(drafts, "to")
                        ui.checkbox("清零代码评审、编译和单元验证失败计数").bind_value(drafts, "reset")
                    with labeled("备注"):
                        ui.textarea(placeholder="记入时间线，后续步骤也会看到").props("outlined autogrow").classes(
                            "w-full").bind_value(drafts, "resume_note")
                    ui.separator()

                    def resume() -> None:
                        to, reset = drafts["to"], bool(drafts["reset"])
                        confirm_dialog(f"恢复 {rid}", [f"恢复到「{wd.label(to)}」并继续流程" + ("，失败计数清零" if reset else "") + "。"],
                                       "确认恢复", lambda: do_decide("resume", drafts["resume_note"], to=to, reset_counters=reset))

                    def abandon() -> None:
                        confirm_dialog(f"放弃 {rid}", ["放弃后删除它的 worktree 和临时分支，状态改为已拒绝，不能再继续。"],
                                       "确认放弃", lambda: do_decide("abandon", drafts["resume_note"]), tone="danger")
                    with ui.row().classes("w-full justify-end gap-3"):
                        btn("放弃", abandon, "danger")
                        btn("确认恢复", resume, "primary")
                with ui.column().style("flex:1;min-width:0").classes("gap-0"):
                    timeline_card(d)

        def push_panel(d: dict[str, Any]) -> None:
            r = d["req"]
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
                with ui.column().classes("gap-6").style("flex:1.4;min-width:0"):
                    if merges(r):
                        banner("已合并到本地开发分支", "推送到远程失败。任务已结束，本地临时分支仍保留。", "amber")
                    else:
                        banner(f"临时分支 {r.get('feature_branch') or ''} 还没有推送到远程",
                               "任务已结束，没有合并，本地临时分支保留。", "amber")
                    with card():
                        ui.label("推送失败详情").classes("wb-h2 text-2xl")
                        merged = next((h for h in reversed(r["history"]) if h.get("from") == "merging"), {})
                        ui.label(f"{wd.short_time(merged.get('time', ''))} 合并与推送").classes("text-base")
                        ui.label(r.get("push_problem") or "（未记录原因）").classes("wb-pre wb-muted")
                        ui.label("检查网络 / VPN 和 ssh 密钥（命令行 git ls-remote origin 能通即可）；远程开发分支和本地冲突时，"
                                 "先在开发分支上手动合并远程，再点「重新推送」。").classes("wb-small")
                with ui.column().style("flex:1;min-width:0"):
                    timeline_card(d)

        def acceptance_panel(d: dict[str, Any]) -> None:
            """待验收: what was merged (or stays on the temporary branch), and 验收通过 / 退回重新分析 (the comment describes the problem)."""
            r = d["req"]
            out = r.get("outputs") or {}
            files = (r.get("artifacts") or {}).get("changed_files") or []
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
                with ui.column().classes("gap-6").style("flex:1.4;min-width:0"):
                    with card("gap-2"):
                        ui.label("待验收：已合入开发分支" if merges(r) else "待验收：已完成开发，改动在临时分支上").classes("wb-h2 text-2xl")
                        ui.label(delivered(r) + ("，推送到远程失败（未推送）" if r.get("push_pending") else pushed_text(r))
                                 ).classes("text-base")
                        if r.get("push_pending"):
                            banner("还没有推送到远程", (r.get("push_problem") or "（未记录原因）")
                                   + "\n可以先验收；要退回重新分析，需先点右上角「重新推送」。", "amber")
                        ui.label("改动的模块：" + ("、".join(r.get("changed_modules") or []) or "无")).classes("wb-muted")
                        if files:
                            with ui.expansion(f"改动的文件（{len(files)}）").props("dense").classes("w-full"):
                                ui.label("\n".join(files)).classes("wb-mono")
                        for key, name in (("doc_update", "文档更新"), ("develop", "编码"), ("code_review", "代码评审"),
                                          ("unit_verify", "单元验证")):
                            if (out.get(key) or {}).get("summary"):
                                ui.label(f"{name}：{out[key]['summary']}").classes("wb-pre")
                    with card():
                        with labeled("验收意见（退回必填：补充描述发现的问题）"):
                            ui.textarea(placeholder="例如：长按 2 秒后 LED 熄灭了，但松开后又亮起").props(
                                "outlined autogrow").classes("w-full").bind_value(drafts, "accept_comment")
                        with ui.row().classes("w-full justify-end gap-3"):
                            btn("退回重新分析", lambda: ask_reopen(r))
                            if merges(r):                      # merged before acceptance (items created before 12-17)
                                btn("验收通过，关闭任务", lambda: ask_accept(r), "primary")
                            else:                              # lesson 62: whether to merge is decided here
                                btn("验收通过，不合并", lambda: ask_accept(r))
                                btn(f"验收通过并合并进 {r.get('target_branch') or '开发分支'}",
                                    lambda: ask_accept(r, merge=True), "primary")
                with ui.column().style("flex:1;min-width:0"):
                    timeline_card(d)

        def delivered(r: dict[str, Any]) -> str:
            art = r.get("artifacts") or {}
            if merges(r):
                return f"已合入 {r.get('target_branch') or ''}（合并提交 {art.get('merge_commit', '')[:8]}）"
            return (("没有合并，" if r["status"] == "done" else "")
                    + f"改动在临时分支 {r.get('feature_branch') or ''}（提交 {art.get('delivered_commit', '')[:8]}）")

        def pushed_text(r: dict[str, Any]) -> str:
            how = ((r.get("outputs") or {}).get("merging") or {}).get("pushed")
            return "" if r.get("push_pending") or how is False else "，已推送到远程"

        def ask_accept(r: dict[str, Any], merge: bool = False) -> None:
            feature, target = r.get("feature_branch") or "", r.get("target_branch") or "开发分支"
            if merges(r):
                lines = [f"关闭 {rid}：确认合入的改动符合要求，任务结束，并删除临时分支。"]
            elif merge:
                lines = [f"合并 {rid}：先把 {target} 和远程同步，临时分支 rebase 到它上面（{target} 有新提交时重新编译），"
                         f"以一个 --no-ff 合并提交合入 {target}，再推送两个分支。",
                         "合并成功后任务关闭，本地和远程的临时分支都删除。",
                         "rebase 有冲突或重新编译失败时，退回编码解决，合并后回到待验收，请你再确认一次。"]
            else:
                lines = [f"关闭 {rid}：确认改动符合要求，任务结束。不合并进开发分支，临时分支 {feature} 保留。"]
            if r.get("push_pending") and not merge:
                lines.append("推送还没成功，关闭后仍可在详情页「重新推送」。")
            if drafts["accept_comment"].strip():
                lines.append("验收意见：" + drafts["accept_comment"].strip())
            confirm_dialog("确认验收通过", lines, "验收通过并合并" if merge else "验收通过",
                           lambda: do_decide("accept", drafts["accept_comment"], merge=merge))

        def ask_reopen(r: dict[str, Any]) -> None:
            if r.get("push_pending"):
                ui.notify("还没有推送成功：请先点「重新推送」，再退回", type="warning")
                return
            if not drafts["accept_comment"].strip():
                ui.notify("退回必须在验收意见里补充描述发现的问题", type="warning")
                return
            confirm_dialog("确认退回重新分析", [
                f"退回 {rid}：" + ("已合入的改动保留在开发分支上" if merges(r) else "这次的改动保留在临时分支上，下一轮从它接着改")
                + "，任务重新排队；轮到时两个 agent 在现有代码基础上分析问题、"
                "重新设计和评审，之后再次人工审核。",
                "补充的问题描述：" + drafts["accept_comment"].strip()], "确认退回",
                lambda: do_decide("reopen", drafts["accept_comment"]), tone="danger")

        def result_panel(d: dict[str, Any]) -> None:
            r = d["req"]
            s = r["status"]
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
                with card("gap-3", style="flex:1.4;min-width:0"):
                    ui.label("结果").classes("wb-h2 text-2xl")
                    if s == "done":
                        ui.label(delivered(r) + pushed_text(r)).classes("text-base")
                    elif s == "rejected":
                        ui.label(r.get("review_comment") or "已拒绝").classes("wb-pre")
                    elif s == "unrelated":
                        ui.label("审核确认与本工程软件无关，任务结束，没有改动代码。"
                                 + (f"\n审核意见：{r['review_comment']}" if r.get("review_comment") else "")).classes("wb-pre")
                    elif s == "cancelled":
                        ui.label("已取消，worktree 和临时分支已清理。").classes("wb-pre")
                    with ui.expansion("需求内容" if kind_of(r) != "bug" else "问题内容").classes("w-full").props("dense"):
                        content_body(r, {f["key"]: f for f in backend.fields(kind_of(r))})
                with ui.column().style("flex:1;min-width:0"):
                    timeline_card(d)

        def paused_panel(d: dict[str, Any]) -> None:
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
                with ui.column().classes("gap-6").style("flex:1.4;min-width:0"):
                    if d["req"].get("pause"):
                        r = d["req"]
                        layout["paused_banner"](r, wd.label_of(r, r["pause"].get("step")), lambda: act("continue"))
                        if r.get("info_changed"):
                            ui.label("任务信息已修改：不会自动继续，点「继续」后从设计阶段重新开始。").classes("wb-warn")
                    else:
                        banner("任务已暂停", "继续后将重新排队。暂停期间仍可修改任务信息。", "purple")
                    code_review_card(d["req"])
                    failure_card(d)
                with ui.column().style("flex:1;min-width:0"):
                    timeline_card(d)

        def running_panel(d: dict[str, Any]) -> None:
            with ui.row().classes("w-full gap-6 no-wrap wb-cols items-stretch"):
                with ui.column().style("flex:1.4;min-width:0"):
                    activity_card(d["req"])
                with ui.column().style("flex:1;min-width:0"):
                    timeline_card(d)
            code_review_card(d["req"])
            failure_card(d)

        # ---------------------------------------------------------- 修改任务信息
        def open_edit() -> None:
            req = backend.store().load(rid)
            kind = kind_of(req)
            fields = backend.fields(kind)
            title0, values = backend.edit_values(rid)
            dialogs.clear()
            with dialogs, ui.dialog().props("persistent") as dlg, ui.card().classes("wb-card gap-4").style(
                    "max-width:1100px;width:94vw;max-height:92vh;overflow:auto"):
                dialog_head(f"修改任务信息 · {rid}", dlg, "返回")
                with ui.row().classes("w-full items-center"):
                    if req["status"] == "paused":
                        ui.label("暂停期间保存任务信息后，任务在继续时从设计阶段重新开始（只改「完成后合并进开发分支」时不会）。").style("color:var(--purple)")
                    ui.space()
                    ui.label(f"工程 {req['project']} · 类型 {KIND_LABEL[kind]}").classes("wb-muted")
                id_field = next((f for f in fields if f["key"] == "source_req_id"), None)
                with ui.element("div").classes("wb-grid-2"):
                    with labeled("标题"):
                        title = ui.input(value=title0).props("outlined dense").classes("w-full")
                    id_w = None
                    if id_field:
                        with labeled(id_field["label"].replace("ID", " ID")):
                            id_w = ui.input(value=values.get("source_req_id", "")).props("outlined dense").classes("w-full")
                holder: dict[str, Any] = {}

                def branch_widget(grid: Any) -> None:
                    # read-only: a project is one branch of a repository, another branch is another project
                    # (user decision 2026-12-24); an item that chose its own branch earlier keeps it
                    b = wd.branch_info(req, backend.cfg()["projects"].get(req["project"]) or {})
                    with labeled("开发分支", hint=("本任务早前指定的分支，继续使用" if req.get("dev_branch")
                                                  else "取自所属工程；要用别的分支，请在项目信息里把那个分支登记为工程")):
                        readonly_box(b["branch"])
                widgets = field_widgets([f for f in fields if f["key"] != "source_req_id"], kind, values, extra=branch_widget)
                files: list[tuple[str, bytes]] = []
                att = next((f for f in fields if f["type"] == "attachments"), None)
                if att:
                    files = attachment_box(att, req.get("attachments") or [])
                ui.separator()
                skip = skip_box(req.get("skip"))

                def save() -> None:
                    vals = field_values(widgets)
                    if id_w is not None:
                        vals["source_req_id"] = id_w.value or ""
                    ok, msgs = backend.update_item(rid, vals, title.value or "", list(files), skip=skip_values(skip))
                    if not ok:
                        ui.notify("不能保存：" + "；".join(msgs), type="negative", multi_line=True)
                        return
                    dlg.close()
                    ui.notify("已保存修改", type="positive")
                    body.refresh()
                with ui.row().classes("w-full justify-end gap-3"):
                    btn("返回", dlg.close)
                    btn("保存修改", save, "primary")
            dlg.open()

        @ui.refreshable
        def body() -> None:
            try:
                d = backend.detail(rid)
            except KeyError:
                ui.label(f"没有这个任务：{rid}").classes("wb-title")
                return
            r = d["req"]
            ctl = backend.pending_control(rid) if r["status"] not in wd.HISTORY else None
            header(d, ctl)
            stage_bar(d)
            s = r["status"]
            if s == "pending_approval":
                review_panel(d)
            elif s == "blocked":
                blocked_panel(d)
            elif s == "paused":
                paused_panel(d)
            elif s == "pending_acceptance":
                acceptance_panel(d)
            elif s == "done" and r.get("push_pending"):
                push_panel(d)
            elif s in wd.HISTORY:
                result_panel(d)
            else:
                running_panel(d)

        def signature() -> tuple:
            """Rebuild the page only when something visible changed (a blind refresh wiped a half-typed comment)."""
            try:
                r = backend.store().load(rid)
            except KeyError:
                return ()
            return (r["updated_at"], r["status"], bool(control.pending(backend.home.runs, rid)))

        seen = {"sig": None}

        def tick() -> None:
            s = signature()
            if s != seen["sig"]:
                seen["sig"] = s
                body.refresh()

        with page("loose"):
            stall_banner()
            body()
        seen["sig"] = signature()
        ui.timer(5.0, tick)

    # ================================================================== 项目信息
    @ui.page("/project")
    def project_page(name: str = "", new: int = 0) -> None:
        frame("项目信息", "/project")
        st: dict[str, Any] = {"view": None, "uploads": {}, "w": {}, "new": bool(new)}
        registered = list(backend.cfg()["projects"])
        if backend.saved_note:
            ui.notify(backend.saved_note, type="positive", multi_line=True, timeout=8000)
            backend.saved_note = ""
        if not name and not new:
            name = backend.default_project() or ""
        with page("loose"):
            with ui.row().classes("w-full items-center wb-taskbar gap-3"):
                ui.space()                       # no page title: the tab above says it (user request 2026-12-19)
                # one primary button (保存项目); four-character labels keep the buttons one size (user request 2026-12-24)
                if new:                          # leave 新建项目 without saving
                    btn("取消新建", lambda: cancel_new())
                else:
                    btn("新建项目", lambda: confirm_dialog(
                        "新建项目", ["即将新建工程，当前未保存的项目信息会丢失。",
                                    "要保留这个工程的修改，请先点「返回」，再点「保存项目」。"],
                        "继续", lambda: ui.navigate.to("/project?new=1")))
                save_top = btn("保存项目", lambda: save(), "primary")
            problems_box = ui.column().classes("w-full wb-box")
            with card():
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    ui.label("查看或编辑工程").classes("wb-inline-label")
                    ui.select({n: n for n in registered}, value=name if name in registered else None,
                              on_change=lambda e: ui.navigate.to(f"/project?name={e.value}") if e.value != name else None
                              ).props("outlined dense").classes("grow").style("max-width:520px")
                    if new:
                        ui.label("正在新建项目：填好后点「保存项目」登记，或点「取消新建」放弃。").classes("wb-muted")
            notice = ui.column().classes("w-full gap-3 wb-box")
            with card("gap-4"):
                ui.label("工程与分支").classes("wb-h2 text-2xl")
                with form_row("工程目录 *", "可以选任意目录：会在它所在的仓库、或下面 3 层子目录里查找 git 仓库，并识别文档、编译方式和模块目录。"):
                    with ui.row().classes("w-full items-center gap-3 no-wrap"):
                        path = ui.input(placeholder=r"例如 D:\work\fw", value="" if name else
                                        (backend.ui_state().get("last_folder", "") if new else "")
                                        ).props("outlined dense").classes("grow")
                        path.on("keydown.enter", lambda: do_scan())
                        btn("选择目录", lambda: choose_dir())
                repo_box = ui.column().classes("w-full gap-4")
            docs_card = ui.column().classes("w-full")
            build_card = ui.column().classes("w-full")

        async def choose_dir() -> None:
            chosen = await native_pick(folder_picker.pick_folder, "选择工程目录",
                                       path.value or backend.ui_state().get("last_folder") or None)
            if chosen:
                path.value = chosen
                await do_scan()

        def clear() -> None:
            for box in (notice, repo_box, docs_card, build_card, problems_box):
                box.clear()

        def loading(text: str) -> int:
            """Empty page with a spinner; returns the number of this load (a later one makes it out of date)."""
            clear()
            st["view"] = None
            save_top.disable()
            with docs_card, card():
                with ui.row().classes("w-full items-center justify-center gap-3"):
                    ui.spinner(size="lg")
                    ui.label(text).classes("wb-muted")
            st["load"] = st.get("load", 0) + 1
            return st["load"]

        async def do_scan() -> None:
            load = loading("正在查找 git 仓库…")
            s = await run.io_bound(backend.scan_folder, path.value or "")
            if load != st["load"]:
                return
            docs_card.clear()
            if path.value and Path(path.value.strip().strip('"')).is_dir():
                backend.set_ui_state(last_folder=path.value.strip().strip('"'))
            if s["fatal"]:
                with notice:
                    error_box(s["fatal"])
                return
            with repo_box:
                if s["note"]:
                    ui.label(s["note"]).classes("wb-small")
                if len(s["repos"]) > 1:
                    with form_row("选择仓库 *", "这个目录下识别到多个 git 仓库，请选一个。"):
                        ui.radio(s["repos"], value=s["repos"][0], on_change=lambda e: open_repo(e.value, keep_choice=True))
                st["repo_choice_box"] = ui.column().classes("w-full gap-4")
            await open_repo(s["repos"][0], keep_choice=True)

        def cancel_new() -> None:
            """Nothing is saved: back to the project shown before (or the empty page when none is registered)."""
            back = backend.cancel_new_project()
            ui.navigate.to(f"/project?name={back}" if back else "/project")

        async def open_repo(repo: str, keep_choice: bool = False, open_name: str = "", target: str = "") -> None:
            """Read the repository in a worker thread (many git calls: seconds on a slow start), then draw the page.
            `open_name`: that registered project (a project is one branch of a repository, 2026-12-24); `target`: the
            development branch chosen for a new project."""
            choice = st.get("repo_choice_box") if keep_choice else None
            if choice is None:
                load = loading("正在读取仓库信息…")
            else:                                   # the list of repositories stays
                for box in (notice, docs_card, build_card, problems_box, choice):
                    box.clear()
                st["view"] = None
                save_top.disable()
                with choice, ui.row().classes("items-center gap-3"):
                    ui.spinner(size="lg")
                    ui.label("正在读取仓库信息…").classes("wb-muted")
                load = st["load"] = st.get("load", 0) + 1
            results: dict = {}
            view = await run.io_bound(partial(backend.project_view, repo, target or None, results, name=open_name,
                                              new=st["new"]))
            if load != st["load"]:                  # another repository was chosen meanwhile
                return
            st["uploads"] = {}
            st["view"] = view
            backend.remember_view(view)
            with gitops.reuse(results):             # only while drawing: later changes on the page read afresh
                render()

        def roots_list() -> list[str]:
            typed = (st["w"]["roots"].value or "").replace("，", ",").split(",")
            return [r for r in (projects.repo_dir(st["view"]["repo"], t) for t in typed) if r]

        async def pick_in_repo(title: str, current: str) -> str | None:
            """A folder inside the repository (relative path) from the native dialog, opened at `current`."""
            repo = st["view"]["repo"]
            start = Path(repo, current)
            while not start.is_dir() and start != start.parent:
                start = start.parent
            chosen = await native_pick(folder_picker.pick_folder, title, str(start))
            if not chosen:
                return None
            rel = projects.repo_dir(repo, chosen)
            if projects.dir_state(repo, "", rel) == "bad":
                ui.notify(f"请选择仓库 {repo} 里面的子目录", type="negative", multi_line=True)
                return None
            return rel

        def render() -> None:
            v, w = st["view"], {}
            st["w"] = w
            for box in (notice, docs_card, build_card, problems_box):
                box.clear()
            box = st.get("repo_choice_box") or repo_box
            box.clear()
            if v["fatal"]:
                with notice:
                    error_box(v["fatal"])
                return
            path.value = v["repo"]
            if v.get("branch_unset"):
                render_pick_branch(v, w, box)
                return
            with notice:
                if v["readonly"]:
                    banner(f"工程 {v['registered']} 写在 projects.yaml 里", "页面只展示、不修改，请直接编辑该文件。", "blue")
                elif not v["registered"]:
                    with banner("这个工程还没有登记", "检查下面识别出的信息（可以修改），然后点「保存项目」，"
                                "保存后才能在新建任务的「所属工程」里选它。", "amber"):
                        btn("保存项目", lambda: save(), "primary")
            save_top.set_enabled(not v["readonly"])
            with box:
                info = ("当前检出：" + (v["current_branch"] or "（游离 HEAD）")
                        + (f"，有 {v['dirty']} 个未提交的文件（不影响工作流）" if v["dirty"] else "，工作区干净")
                        + (f"；远程 origin：{v['remote']}" if v["remote"] else ""))
                with form_row("开发分支 *", "用于读取项目文档及合入任务改动。一个分支登记为一个工程，同一仓库的其他分支"
                              f"点「新建项目」另外登记。{info}"):
                    taken = v.get("taken") or {}
                    w["branch"] = ui.select({b: (f"{b}（已登记为工程 {taken[b]}）" if b in taken else b)
                                             for b in v["branches"]}, value=v["target_branch"],
                                            on_change=lambda e: change_branch(e.value)).props("outlined dense").classes("w-full")
                    w["last"] = ui.label(f"最新提交：{v['last_commit']}").classes("wb-small")
                    w["branch_note"] = ui.column().classes("w-full gap-2")
                with form_row("工程名", "点「改名」修改：所有任务记的工程名一起改；有排队或执行中的设计、验证任务时不能改。"
                              if v["registered"] else "默认是「仓库名-分支名」，可以改；登记后点「改名」修改。"):
                    with ui.row().classes("w-full items-center gap-3 no-wrap"):
                        w["name"] = ui.input(value=v["name"]).props("outlined dense").classes("grow")
                        if v["registered"]:          # as wide as the name, 改名 right next to it (user request 2026-12-24)
                            w["name"].props("readonly borderless").props(remove="outlined").classes(remove="grow").style(
                                f"width:calc({len(v['name'])}ch + 24px)")
                            if not v["readonly"]:
                                btn("改名", lambda: rename_dialog(v["registered"]))
                ids_row(v)
            render_docs()
            render_build()

        def rename_dialog(old: str) -> None:
            """改名 (user request 2026-12-24): refused while the project's design / verification tasks are queued or
            running; unsaved changes on the page are not kept (the page opens again under the new name)."""
            busy = backend.rename_blockers(old)
            with ui.dialog() as dlg, ui.card().classes("wb-card gap-4").style("max-width:720px;width:92vw"):
                ui.label(f"工程 {old} 改名").classes("wb-h2 text-2xl")
                if busy:
                    ui.label("这些任务正在排队或执行，等它们结束、失败或取消后再改名：").classes("font-bold")
                    for line in busy:
                        ui.label(line)
                    ui.separator()
                    with ui.row().classes("w-full justify-end gap-3"):
                        btn("返回", dlg.close)
                    dlg.open()
                    return
                new = ui.input("新的工程名", value=old).props("outlined dense").classes("w-full")
                ui.label("所有任务记的工程名会一起改。worktree 根目录不变，已有的临时目录、快照和编译脚本照常使用。"
                         "页面上还没保存的修改不会保留，请先保存。").classes("wb-muted wb-pre")
                err = ui.label("").classes("wb-small").style("color:var(--red)")

                def go() -> None:
                    name, problems = backend.rename_project(old, new.value or "")
                    if problems:
                        err.text = "；".join(problems)
                        return
                    dlg.close()
                    ui.navigate.to(f"/project?name={name}")
                ui.separator()
                with ui.row().classes("w-full justify-end gap-3"):
                    btn("返回", dlg.close)
                    btn("确认改名", go, "primary")
            dlg.open()

        def ids_row(v: dict[str, Any]) -> None:
            """The two project parts of the ID rule (configuration management guide): new SRS / SAD / SWDD and test
            cases are numbered <产品英文名缩写>-<过程域>-<平台/客户+项目名称>-<需求名>-00001."""
            w, ids = st["w"], projects.id_scheme(v)
            with form_row("ID 规则", "公司配置管理指南的 ID 命名：<产品英文名缩写>-<过程域>-<平台/客户+项目名称>-<需求名>-<5 位数>。"
                                    "新生成的软件需求、架构、详细设计和测试用例按它编号，已有文档保持原来的编号。"
                                    "设计和验证任务需要先填好。", tag=True) as row:
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    w["id_product"] = ui.input(projects.ID_LABELS["product"], value=ids["product"], placeholder="如 HODM").props(
                        "outlined dense debounce=300").classes("w-48")
                    w["id_project"] = ui.input(projects.ID_LABELS["project"], value=ids["project"], placeholder="如 GEN-PLATA1.0").props(
                        "outlined dense debounce=300").classes("grow")
                line = ui.label().classes("wb-small wb-error")
            if v["readonly"]:
                w["id_product"].props("readonly")
                w["id_project"].props("readonly")

            def update(*_: Any) -> None:
                e = {"ids": gather_ids()}
                bad = projects.id_problems(e)
                if bad:
                    set_status(row, "格式不对", "red", "；".join(bad), line)
                elif projects.id_ready(e):
                    set_status(row, "已设置", "green", "例：" + projects.id_prefix(e, "SWRD", "BTN") + "00001", line)
                else:
                    set_status(row, "未设置", "grey", "两项都填好后，设计和验证任务才能提交。", line)
            w["id_product"].on_value_change(update)
            w["id_project"].on_value_change(update)
            update()

        def gather_ids() -> dict[str, str]:
            w = st["w"]
            return {k: (w[f"id_{k}"].value or "").strip().upper() for k in projects.ID_LABELS}

        def render_docs() -> None:
            v = st["view"]
            docs_card.clear()
            with docs_card:
                with card("gap-4"):
                    with ui.row().classes("w-full items-center"):
                        ui.label("项目文档").classes("wb-h2 text-2xl grow")
                        if not v["readonly"]:
                            ui.label("软件需求规范、软件架构设计可以把 .md 或 .docx 文件直接拖到那一行").classes("wb-small")
                    for kind, d in v["docs"].items():
                        doc_block(kind, d)
                    st["w"]["swdd"] = dir_block(projects.SWDD_LABEL, v["swdd_dir"], v["swdd_default"])
                    st["w"]["ut"] = dir_block(projects.SWUV_LABEL, (v.get("unit_test") or {}).get("root", ""),
                                              projects.DEFAULT_UNIT_TEST["root"])
                    st["w"]["it"] = dir_block(projects.SWIT_LABEL, (v.get("integration_test") or {}).get("root", ""),
                                              projects.DEFAULT_IT_ROOT, per_module=False)
                    ui.label("设计、开发、验证、集成各板块都直接使用这里登记的文档和目录（在那些页面上只读）；要换，只能在这里改。"
                             ).classes("wb-small")

        def dir_block(label: str, value: str, default: str, per_module: bool = True) -> Any:
            """Folder inside the repository: typed or picked; a missing one is created when the project is saved."""
            v = st["view"]
            what = "仓库里的目录，每个模块一个子目录。" if per_module else "仓库里的目录（swit 的工作区和集成测试交付物）。"
            with form_row(label, f"{what}可以手写或选择，不存在时保存后自动新建。留空时用 {default}，流程需要时再建。"
                                 "改这个目录不会让任务从头开始。", tag=True) as row:
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    box = ui.input(value=value, placeholder="未填写").props("outlined dense debounce=300").classes("grow")
                    pick = btn("选择目录", lambda: pick_dir())
                line = ui.label().classes("wb-small wb-error")
            if v["readonly"]:
                pick.disable()

            def update(*_: Any) -> None:
                rel = projects.repo_dir(v["repo"], box.value or "")
                if not rel:
                    set_status(row, "默认", "grey", f"没有填写：用默认目录 {default}，流程需要时再建。", line)
                    return
                state = projects.dir_state(v["repo"], st["w"]["branch"].value, rel)
                set_status(row, *{
                    "exists": ("目录已存在", "green", f"使用仓库里的 {rel}。"),
                    "new": ("保存时新建", "blue", f"{rel} 还不存在，保存项目时自动新建。"),
                    "file": ("不能使用", "red", f"{rel}（或它的上一级）已经是一个文件，请换一个目录。"),
                }.get(state, ("不能使用", "red", f"目录要在仓库里面，例如 {default}。")), line)
            box.on_value_change(update)
            update()

            async def pick_dir() -> None:
                chosen = await pick_in_repo(f"选择 {label} 的目录", projects.repo_dir(v["repo"], box.value or ""))
                if chosen:
                    box.value = chosen
            return box

        def doc_block(kind: str, d: dict[str, Any]) -> None:
            v = st["view"]
            uploads: dict[str, bytes] = st["uploads"]

            opts = {c["path"]: c["path"] for c in d["candidates"]}
            with form_row(d["label"], "Markdown（.md）或 Word（.docx）文件，Word 在保存时转换成 Markdown。不选时，设计和开发以需求本身"
                                      "和现有代码为依据，流程中不更新这份文档。", tag=True) as row:
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    sel = ui.select(opts, value=d["value"] or None, clearable=True).props("outlined dense").classes("grow")
                    pick = btn("选择文件", lambda: pick_doc())
                line = ui.label().classes("wb-small wb-error")
                if v["readonly"]:
                    pick.disable()
                else:
                    async def on_upload(e: Any) -> None:
                        add_doc(e.file.name, await e.file.read(), None)
                        up.reset()
                    up = ui.upload(auto_upload=True, on_upload=on_upload,
                                   on_rejected=lambda: ui.notify("只支持 Markdown（.md）或 Word（.docx）文件", type="negative")
                                   ).props("accept=.md,.docx").style("display:none")
                    # the whole row takes a dropped file and hands it to the hidden uploader
                    mark = "e.currentTarget.classList.%s('wb-drop')"
                    row.on("dragover", js_handler="(e) => { e.preventDefault(); " + mark % "add" + " }")
                    row.on("dragleave", js_handler="(e) => { if (!e.currentTarget.contains(e.relatedTarget)) " + mark % "remove" + " }")
                    row.on("drop", js_handler="(e) => { e.preventDefault(); " + mark % "remove" + "; "
                                              f"getElement({up.id}).$refs.qRef.addFiles(e.dataTransfer.files) }}")

            def update_status(*_: Any) -> None:
                p = sel.value or ""
                branch = st["w"]["branch"].value
                state = projects.doc_state(v["repo"], branch, p, uploads)
                set_status(row, *doc_chip(state), doc_sentence(state, p, branch), line)
                if not p and opts:
                    sel.props(f'display-value="未选择（识别到 {len(opts)} 个文件，可点开选择）"').classes(add="wb-unset")
                else:
                    sel.props(remove="display-value").classes(remove="wb-unset")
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
                    if gitops.exists_in(v["repo"], st["w"]["branch"].value, rel):
                        ui.notify(f"开发分支里已经有 {rel}，保存时会用新文件覆盖（旧版本仍在 git 历史里）",
                                  type="warning", multi_line=True)
                opts[rel] = rel
                sel.set_options(opts, value=rel)
                update_status()

            async def pick_doc() -> None:
                start = v["repo"] + "/docs" if Path(v["repo"], "docs").is_dir() else v["repo"]
                chosen = await native_pick(folder_picker.pick_file, f"选择 {d['label']}（.md / .docx）", start,
                                           (("Markdown / Word", "*.md *.docx"), ("所有文件", "*.*")))
                if chosen:
                    inside = projects.relative_in(v["repo"], chosen)
                    add_doc(Path(chosen).name, None if inside else Path(chosen).read_bytes(), chosen)

        def render_build() -> None:
            v, w = st["view"], st["w"]
            build_card.clear()
            with build_card:
                with card("gap-2"), ui.expansion().classes("w-full wb-fold") as fold:
                    with fold.add_slot("header"):
                        with ui.row().classes("grow items-center no-wrap"):
                            ui.label("编译与模块").classes("wb-h2 text-2xl grow")
                            ui.label().classes("wb-muted").style("white-space:nowrap").bind_text_from(
                                fold, "value", lambda o: "点击收起" if o else "点击展开")
                    with form_row("编译命令", "编译门禁执行此命令。留空时由流程按需进入编译适配。"):
                        w["build"] = ui.input(value=v["build"]["command"]).props("outlined dense").classes("w-full")
                        adapted = v["build"].get("adapted") or {}
                        if adapted:
                            ui.label(f"由编译适配生成（{adapted.get('by', '')}，"
                                     f"{str(adapted.get('at', ''))[:16].replace('T', ' ')}）：{adapted.get('summary', '')}"
                                     ).classes("wb-small")
                        if v.get("builds"):
                            ui.label("识别到的编译方式，点一下填入：").classes("wb-small")
                            for b in v["builds"]:
                                def use(_: Any = None, b: dict[str, str] = b) -> None:
                                    w["build"].value, w["clean"].value = b["command"], b["clean_command"]
                                btn(b["label"], use, "link")
                            for note in dict.fromkeys(b["note"] for b in v["builds"] if b["note"]):     # each note once
                                ui.label(note).classes("wb-small wb-warn")
                    with form_row("清理命令"):
                        w["clean"] = ui.input(value=v["build"].get("clean_command", "")).props("outlined dense").classes("w-full")
                    with form_row("参考编译脚本", "没有填编译命令时，编译适配会参考这个脚本和下面的编译说明（原文件不会被改动）。"):
                        with ui.row().classes("w-full items-center gap-3 no-wrap"):
                            w["ref"] = ui.input(value=v["build"].get("reference", "")).props("outlined dense").classes("grow")

                            async def pick_ref() -> None:
                                chosen = await native_pick(folder_picker.pick_file, "选择参考编译脚本 / 程序", v["repo"],
                                                           (("脚本 / 程序", "*.bat *.cmd *.ps1 *.sh *.py *.exe"), ("所有文件", "*.*")))
                                if chosen:
                                    w["ref"].value = chosen
                            btn("选择文件", pick_ref)
                    with form_row("编译说明"):
                        w["build_notes"] = ui.textarea(value=v["build"].get("notes", "")).props(
                            "outlined dense autogrow").classes("w-full")
                    with form_row("模块根目录", "根目录下每个文件夹是一个模块，SWDD 更新和单元验证按模块进行。有多个根目录时手写，用逗号分隔；留空时自动识别。"):
                        with ui.row().classes("w-full items-center gap-3 no-wrap"):
                            w["roots"] = ui.input(value=", ".join(v["module_roots"]), placeholder="留空时自动识别"
                                                  ).props("outlined dense debounce=300").classes("grow")

                            async def pick_root() -> None:
                                chosen = await pick_in_repo("选择模块根目录", (roots_list() or [""])[0])
                                if chosen:
                                    w["roots"].value = chosen
                            pick = btn("选择目录", pick_root)
                            if v["readonly"]:
                                pick.disable()
                        mods = ui.label().classes("wb-small")
                    with form_row("worktree 根目录", "每个任务在这里有一个自己的工作目录；留空时用默认目录。"):
                        w["wt"] = ui.input(value=v["worktree_root"], placeholder="留空时用默认目录").props("outlined dense").classes("w-full")
                    ui.label("只改这一栏不会让进行中或已暂停的任务从头开始，后续步骤直接用新设置。").classes("wb-small")

                    def show_mods(*_: Any) -> None:
                        typed = roots_list()
                        roots = projects.module_roots({"module_roots": typed}, v["repo"], w["branch"].value)
                        found = projects.modules_under(v["repo"], w["branch"].value, roots)
                        if found:
                            mods.text = (("" if typed else f"自动识别的模块根目录：{'、'.join(roots)}。")
                                         + "开发分支里识别到的模块：" + "、".join(m.split("/")[-1] for m in found))
                        else:
                            mods.text = (("开发分支里，这个目录下没有子文件夹。" if typed else "没有自动识别到模块根目录，请填写。")
                                         + "SWDD 更新和单元验证会被跳过。")
                        mods.classes(**({"remove": "wb-warn"} if found else {"add": "wb-warn"}))
                    w["roots"].on_value_change(show_mods)
                    st["show_mods"] = show_mods
                    show_mods()

        def render_pick_branch(v: dict[str, Any], w: dict[str, Any], box: Any) -> None:
            """A new project: the development branch is chosen by hand (user request 2026-12-24); its documents, build
            and modules are recognised once it is chosen. A branch registered already is marked and not opened."""
            save_top.disable()
            with notice:
                banner("请选择开发分支", "这个工程还没有登记。选好开发分支后，再识别这个分支里的项目文档、编译方式和模块目录。"
                       + (f"只在远程 {v['remote_name']} 上的分支也列出来了，选了会先在本地新建同名分支。"
                          if v.get("remote_only") else ""), "amber")
                if v.get("fetch_note"):
                    banner("没能读取远程分支", v["fetch_note"], "amber")
            info = ("当前检出：" + (v["current_branch"] or "（游离 HEAD）")
                    + (f"；远程 origin：{v['remote']}" if v["remote"] else ""))
            options = {b: (f"{b}（已登记为工程 {v['taken'][b]}）" if b in v["taken"] else b) for b in v["branches"]}
            options.update({b: f"{b}（仅远程 {v['remote_name']}，选择后在本地新建）" for b in v.get("remote_only") or []})

            async def chosen(branch: str | None) -> None:
                if not branch:
                    return
                if branch in v["taken"]:
                    branch_taken(branch)
                    return
                if branch in (v.get("remote_only") or []):
                    problem = await run.io_bound(backend.track_branch, v["repo"], v["remote_name"], branch)
                    if problem:
                        ui.notify(problem, type="negative", multi_line=True)
                        return
                # awaited here, not from a ui.timer in this box: open_repo clears the box, and a deleted timer
                # cancels what it runs (the page stayed at 正在读取仓库信息…)
                await open_repo(v["repo"], keep_choice=True, target=branch)
            with box:
                with form_row("开发分支 *", "用于读取项目文档及合入任务改动。一个分支登记为一个工程，已登记的分支不能再选。"
                              f"{info}"):
                    w["branch"] = ui.select(options, value=None, label="请选择开发分支",
                                            on_change=lambda e: chosen(e.value)).props("outlined dense").classes("w-full")
                    w["branch_note"] = ui.column().classes("w-full gap-2")

        def branch_taken(branch: str) -> None:
            """Another project already registered for this branch of the repository: say so, offer to open it."""
            v, box = st["view"], st["w"]["branch_note"]
            box.clear()
            other = projects.registered_as(backend.cfg()["projects"], v["repo"], branch, but=v.get("registered") or "")
            if other:
                with box, banner(f"分支 {branch} 已经登记为工程 {other}", "一个分支只能登记一个工程。请换一个分支，"
                                 "或打开那个工程修改。", "amber"):
                    btn(f"打开工程 {other}", lambda: ui.navigate.to(f"/project?name={other}"))

        def change_branch(branch: str) -> None:
            v = st["view"]
            old, w = v["target_branch"], st["w"]
            if not v.get("registered"):          # follow the branch while the suggested name / folder are untouched
                if (w["name"].value or "") in ("", projects.default_name(v["repo"], old)):
                    w["name"].value = projects.default_name(v["repo"], branch)
                old_wt = projects.default_worktree_root(projects.default_name(v["repo"], old)).as_posix()
                if (w["wt"].value or "") == old_wt:
                    w["wt"].value = projects.default_worktree_root(projects.default_name(v["repo"], branch)).as_posix()
            branch_taken(branch)
            current = {k: (st["w"][f"doc_{k}"].value or "") for k in v["docs"] if st["w"].get(f"doc_{k}")}
            v["target_branch"] = branch
            v["docs"] = projects.doc_info(v["repo"], branch, current)
            v["swdd_default"] = projects.swdd_dir({}, v["repo"], branch)
            st["w"]["last"].text = f"最新提交：{projects.last_commit(v['repo'], branch)}"
            v["swdd_dir"], ut = st["w"]["swdd"].value or "", st["w"]["ut"].value or ""      # keep what was typed
            v["unit_test"] = {**projects.DEFAULT_UNIT_TEST, **(v.get("unit_test") or {}), "root": ut}
            v["integration_test"] = {**(v.get("integration_test") or {}), "root": st["w"]["it"].value or ""}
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
                              **({"adapted": v["build"]["adapted"]} if v["build"].get("adapted") and
                                 (w["build"].value or "").strip() == v["build"].get("command") else {})},
                    "docs": {"srs": w["doc_srs"].value or "", "sad": w["doc_sad"].value or "",
                             "swdd_dir": (w["swdd"].value or "").strip()},
                    "module_roots": roots_list(),
                    "unit_test": {**projects.DEFAULT_UNIT_TEST, **(v.get("unit_test") or {}),
                                  "root": (w["ut"].value or "").strip()},
                    "integration_test": {**(v.get("integration_test") or {}), "root": (w["it"].value or "").strip()},
                    **({"ids": ids} if any((ids := gather_ids()).values()) else {})}

        def show_problems(problems: list[str]) -> None:
            problems_box.clear()
            if problems:
                with problems_box:
                    banner("还不能保存", "\n".join(problems), "red")
                ui.run_javascript("window.scrollTo({top: 0, behavior: 'smooth'})")       # the list is at the top

        def save() -> None:
            if not st["view"] or st["view"].get("fatal"):
                ui.notify("请先选择工程目录", type="warning")
                return
            entry = gather()
            try:
                converted, files = backend.doc_files(entry, st["uploads"])
            except docconv.ConversionError as e:
                show_problems([str(e)])
                return
            problems = projects.validate_project(converted, pending=set(files)) + backend.project_clashes(converted)
            show_problems(problems)
            if problems:
                ui.notify("还不能保存，请先处理红色的问题", type="negative")
                return
            impact = backend.restart_preview(converted, bool(files))
            old = (backend.cfg()["projects"].get(st["view"].get("registered") or "") or {}).get("target_branch")
            if not files and not impact["restart"] and not impact["paused"]:
                do_save(entry)
                return
            with ui.dialog() as dlg, ui.card().classes("wb-card gap-4").style("max-width:820px;width:94vw;max-height:88vh;overflow:auto"):
                ui.label("确认保存项目").classes("wb-h2 text-2xl")
                if old and old != entry["target_branch"]:
                    ui.label(f"开发分支将从 {old} 改为 {entry['target_branch']}。").classes("font-bold text-lg")
                if files:
                    ui.separator()
                    ui.label(f"保存时提交到开发分支 {entry['target_branch']} 的文件").classes("font-bold")
                    converted_md = [converted["docs"].get(k) for k in projects.DOC_KINDS if converted["docs"].get(f"{k}_source")]
                    for k in projects.DOC_KINDS:
                        src = converted["docs"].get(f"{k}_source")
                        if src:
                            ui.label(f"{converted['docs'][k]}（由 Word 源文件 {Path(src).name} 转换）")
                    for f in files:
                        if f.lower().endswith(".md") and f not in converted_md:
                            ui.label(f)
                    media = [f for f in files if not f.lower().endswith(".md")]
                    if media:
                        ui.label(f"转换生成的 {len(media)} 个附件（{Path(media[0]).parent.as_posix()}/）")
                    ui.label("只提交这些文件，不动工作区里的其他改动。").classes("wb-small")
                if impact["restart"]:
                    ui.separator()
                    ui.label("保存后将重新开始").classes("font-bold").style("color:var(--amber)")
                    for line in impact["restart"]:
                        ui.label(line)
                if impact["paused"]:
                    ui.label("继续任务时将重新开始").classes("font-bold").style("color:var(--purple)")
                    for line in impact["paused"]:
                        ui.label(line)
                ui.separator()
                with ui.row().classes("w-full justify-end gap-3"):
                    btn("返回", dlg.close)
                    btn("确认保存", lambda: (dlg.close(), do_save(entry)), "primary")
            dlg.open()

        def do_save(entry: dict[str, Any]) -> None:
            saved, problems, sha = backend.save_project_info(entry, st["uploads"])
            show_problems(problems)
            if problems:
                ui.notify("保存失败：" + "；".join(problems), type="negative", multi_line=True)
                return
            # shown by the page that opens next: a notification of this page would vanish with it
            backend.saved_note = (f"已保存工程 {saved}" + (f"，文档已提交到 {entry['target_branch']}（{sha[:8]}）" if sha else "")
                      + (f"，已新建目录 {'、'.join(backend.created_dirs)}" if backend.created_dirs else "")
                      + ("；" + "；".join(backend.restart_notes) if backend.restart_notes else ""))
            ui.navigate.to(f"/project?name={saved}")

        if name and not new:
            entry = backend.cfg()["projects"].get(name)
            if entry and entry.get("repo"):
                path.value = entry["repo"]
                loading("正在读取仓库信息…")
                ui.timer(0.01, lambda: open_repo(entry["repo"], open_name=name), once=True)   # the page is shown first
        elif path.value:
            ui.timer(0.01, do_scan, once=True)

    def doc_chip(state: str) -> tuple[str, str]:
        return {"branch": ("已在开发分支", "green"), "commit": ("待提交", "blue"), "convert": ("Word 版待转换", "amber"),
                "none": ("不使用", "grey"), "missing": ("找不到文件", "red")}.get(state, ("格式不支持", "red"))

    def doc_sentence(state: str, path: str, branch: str) -> str:
        if state == "branch":
            return f"已存在于 {branch} 分支。"
        if state == "commit":
            return f"保存时提交到 {branch}。"
        if state == "convert":
            return f"保存时转换为 {docconv.md_path_for(path)} 并提交到 {branch}。"
        if state == "none":
            return "不使用：设计和开发以需求本身和现有代码为依据，流程中不更新这份文档。"
        if state == "missing":
            return "没有找到这个文件。"
        return "只支持 Markdown（.md）或 Word（.docx）。"

    # ================================================================== 数据统计
    @ui.page("/stats")
    def stats_page(tab: str = "overall", start: str = "", end: str = "", project: str = "", kind: str = "",
                   end_status: str = "", task: str = "") -> None:
        frame("数据统计", "/stats")
        today = date.today()
        st = {"start": start or (today - timedelta(days=29)).isoformat(), "end": end or today.isoformat(),
              "project": project, "kind": kind, "end_status": end_status, "task": task}
        with page():
            tabs({"overall": "综合统计", "single": "单任务明细"}, tab if tab in ("overall", "single") else "overall",
                 lambda v: ui.navigate.to(f"/stats?tab={v}"))
            if tab == "single":
                single_stats(st)
            else:
                overall_stats(st)

    def bar(value: float | None, maximum: float, color: str = "blue") -> None:
        pct = 0 if not value or not maximum else max(2, min(100, value / maximum * 100))
        ui.html(f'<div class="wb-bar"><span class="bar-{color}" style="width:{pct:.1f}%"></span></div>',
                sanitize=False).classes("w-full")

    def kpi(title: str, value: str, sub: str) -> None:
        with card("wb-kpi gap-0", style="flex:1;min-width:220px"):
            ui.label(title).classes("k")
            ui.label(value).classes("v")
            ui.label(sub).classes("wb-small")

    KIND_COLOR = {"人为中断": "purple", "失败返工": "blue", "阻塞": "red", "推送失败": "amber"}

    def coverage_dialog(res: dict[str, Any] | None) -> None:
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-2").style("max-width:860px;width:94vw;max-height:88vh;overflow:auto"):
            ui.label("口径与数据覆盖").classes("wb-h2 text-2xl")
            for line in (stats.__doc__ or "").split("\n\n")[1:]:
                ui.label(" ".join(line.split())).classes("wb-pre")
            if res:
                cov = res["coverage"]
                ui.separator()
                if cov["first_end"]:
                    ui.label(f"当前样本的结束时间：{cov['first_end']:%Y-%m-%d} 至 {cov['last_end']:%Y-%m-%d}")
                ui.label("缺少有效耗时记录的任务：" + ("、".join(cov["missing_time_tasks"]) or "无"))
                ui.label(f"原因未知的中断：{cov['unknown_reason']} 次")
            btn("关闭", dlg.close)
        dlg.open()

    def overall_stats(st: dict[str, Any]) -> None:
        def go() -> None:
            ui.navigate.to("/stats?" + urlencode({k: v for k, v in st.items() if v and k != "task"}))
        with card():
            with ui.row().classes("w-full items-end gap-6 wb-cols"):
                with labeled("任务结束日期", "w-auto"):
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        ui.input(value=st["start"]).props("outlined dense type=date").bind_value(st, "start")
                        ui.label("至")
                        ui.input(value=st["end"]).props("outlined dense type=date").bind_value(st, "end")
                with labeled("工程", "w-48"):
                    ui.select({"": "全部工程", **{n: n for n in backend.cfg()["projects"]}}).props(
                        "outlined dense").classes("w-full").bind_value(st, "project")
                with labeled("任务类型", "w-40"):
                    ui.select({"": "需求与问题", "requirement": "需求", "bug": "问题"}).props(
                        "outlined dense").classes("w-full").bind_value(st, "kind")
                with labeled("结束状态", "w-44"):
                    ui.select({"": "全部结束状态", "done": "已完成", "rejected": "已拒绝", "cancelled": "已取消",
                               "unrelated": "与软件无关"}).props(
                        "outlined dense").classes("w-full").bind_value(st, "end_status")
                ui.space()
                btn("重置", lambda: ui.navigate.to("/stats"))
                btn("查询", go, "primary")
        try:
            start, end = date.fromisoformat(st["start"]), date.fromisoformat(st["end"])
        except ValueError:
            start = end = None
        res = stats.overall(backend.store().all(), start, end, st["project"], st["kind"], st["end_status"])
        with ui.row().classes("w-full gap-6 wb-cols"):
            kpi("已结束任务", f"{res['count']} 项", "完成、拒绝与取消")
            kpi("平均总历时", stats.duration_text(res["avg_total_s"]),
                f"总历时中位数 {stats.duration_text(res['median_total_s'])}")
            kpi("任务中断次数", f"{res['interrupts']} 次", f"需人工处理的中断数 {res['human_interrupts']} 次")
            pct = f"{res['interrupted_tasks'] / res['count'] * 100:.1f}%" if res["count"] else "—"
            kpi("发生中断的任务", f"{res['interrupted_tasks']} / {res['count']} 项", f"占当前样本 {pct}")
        if not res["count"]:
            with card():
                ui.label("当前筛选范围内没有已结束的任务。").classes("wb-muted")
        with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
            with card("gap-3", style="flex:1.3;min-width:0"):
                ui.label("各步骤耗时").classes("wb-h2 text-2xl")
                ui.label("按任务累计每一步，再对有有效记录的任务统计。").classes("wb-muted")
                # scale by the automatic steps: the review wait (often hours) would flatten every other bar
                top = max([s["avg_s"] or 0 for s in res["steps"] if s["key"] != "pending_approval"] + [1])
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("工作流步骤", "任务数", "平均耗时（分钟）", "", "P90（分钟）"):
                            with ui.element("th"):
                                ui.label(h)
                    for s in res["steps"]:
                        with ui.element("tr"):
                            with ui.element("td").classes("wb-nowrap"):
                                ui.label(s["label"])
                            with ui.element("td"):
                                ui.label(str(s["n"]))
                            with ui.element("td").style("width:45%"):
                                bar(s["avg_s"], top, "brown" if s["key"] == "pending_approval" else "blue")
                            with ui.element("td"):
                                ui.label(stats.minutes(s["avg_s"])).classes("font-bold")
                            with ui.element("td"):
                                ui.label(stats.minutes(s["p90_s"]))
                ui.label("P90 为 90% 的有效样本在该值以内。人工审核一行统计等待时间。").classes("wb-small")
            with card("gap-3", style="flex:1;min-width:0"):
                ui.label("各步骤任务中断次数").classes("wb-h2 text-2xl")
                with ui.row().classes("gap-6"):
                    for k, c in KIND_COLOR.items():
                        ui.html(f'<span class="wb-legend"><i class="bar-{c}"></i>{k}</span>', sanitize=False)
                top = max([r["total"] for r in res["interrupt_steps"]] + [1])
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("工作流步骤", "中断次数", ""):
                            with ui.element("th"):
                                ui.label(h)
                    for row in res["interrupt_steps"]:
                        segs = "".join(f'<span class="bar-{KIND_COLOR[k]}" style="width:{n / top * 100:.1f}%"></span>'
                                       for k, n in row["by_kind"].items() if n)
                        tr = ui.element("tr").classes("clickable" if row["total"] else "")
                        with tr:
                            with ui.element("td"):
                                ui.label(row["label"])
                            with ui.element("td").style("width:55%"):
                                ui.html(f'<div class="wb-bar">{segs}</div>', sanitize=False).classes("w-full")
                            with ui.element("td"):
                                ui.label(str(row["total"])).classes("font-bold")
                        if row["total"]:
                            tr.on("click", lambda _=None, k=row["key"], lbl=row["label"]: drill_dialog(res, k, lbl))
                with ui.row().classes("w-full items-center"):
                    ui.label("点击柱条查看相关任务和中断记录。").classes("wb-small grow")
                    btn("口径与数据覆盖 ›", lambda: coverage_dialog(res), "link")

    def drill_dialog(res: dict[str, Any], key: str, title: str) -> None:
        rows = stats.drill(res, key)
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style("max-width:1000px;width:94vw;max-height:88vh;overflow:auto"):
            ui.label(f"{title} · 中断记录（{len(rows)} 次）").classes("wb-h2 text-2xl")
            with ui.element("table").classes("wb-table"):
                with ui.element("tr"):
                    for h in ("任务", "时间", "分类", "原因", "处置"):
                        with ui.element("th"):
                            ui.label(h)
                for r in rows:
                    with ui.element("tr").classes("clickable").on("click", lambda _=None, i=r["id"]: ui.navigate.to(f"/req/{i}")):
                        with ui.element("td"):
                            ui.label(f"{r['id']} {r['title']}").classes("id")
                        with ui.element("td"):
                            ui.label(wd.short_time(r["time"]))
                        with ui.element("td"):
                            chip(r["kind"], {"人为中断": "purple", "失败返工": "blue", "阻塞": "red", "推送失败": "amber"}[r["kind"]])
                        with ui.element("td"):
                            ui.label(r["reason"]).classes("wb-pre")
                        with ui.element("td"):
                            ui.label("、".join(x["action"] for x in r["handlings"]) or "—")
            btn("关闭", dlg.close)
        dlg.open()

    def single_stats(st: dict[str, Any]) -> None:
        res = stats.overall(backend.store().all())
        tasks = {t["id"]: t for t in res["tasks"]}
        options = {t["id"]: f"{t['id']} {t['title']}" for t in sorted(res["tasks"], key=lambda t: t["end"], reverse=True)}
        current = st["task"] if st["task"] in tasks else next(iter(options), "")
        t = tasks.get(current)
        with card():
            with ui.row().classes("w-full items-end gap-6 wb-cols"):
                with labeled("任务编号或标题", "w-[560px] max-w-full"):
                    sel = ui.select(options, value=current or None, with_input=True).props("outlined dense").classes("w-full")
                if t:
                    ui.label(f"工程 {t['project']} · 结束于 {t['end']:%m-%d %H:%M}").classes("wb-muted text-base")
                ui.space()
                btn("查询", lambda: ui.navigate.to("/stats?" + urlencode({"tab": "single", "task": sel.value or ""})), "primary")
                b = btn("查看任务详情", lambda: ui.navigate.to(f"/req/{sel.value}"))
                if not current:
                    b.disable()
        if not t:
            with card():
                ui.label("还没有已结束的任务。").classes("wb-muted")
            return
        steps = t["steps"]
        multi = [stats.STEP_LABEL[k] for k, v in steps.items() if k != "pending_approval" and len(v["segments"]) > 1]
        review = steps["pending_approval"]["segments"]
        with ui.row().classes("w-full gap-6 wb-cols"):
            kpi("任务总历时", stats.duration_text(t["total_s"]), f"{t['created']:%H:%M} 录入 · {t['end']:%H:%M} 结束")
            kpi("自动步骤耗时", stats.duration_text(t["auto_s"]), ("含" + "、".join(multi) + "多次执行") if multi else "各步骤均执行一次")
            kpi("人工审核等待", stats.duration_text(t["review_s"]),
                f"{_hm(review[0]['start'])} 至 {_hm(review[-1]['end'])}" if review else "没有经过人工审核")
            human = sum(1 for e in t["interruptions"] if e["kind"] != "失败返工")
            kpi("任务中断次数", f"{len(t['interruptions'])} 次", f"需人工处理 {human} 次")
        with ui.row().classes("w-full gap-6 no-wrap wb-cols items-start"):
            with card("gap-3", style="flex:1.3;min-width:0"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label("步骤耗时明细").classes("wb-h2 text-2xl grow")
                    chip(wd.label(t["status"]), "green" if t["status"] == "done" else "grey")
                    if t["push_pending"]:
                        chip("未推送", "amber")
                ui.label("按工作流顺序展示多次执行的累计耗时；点有多段的步骤查看各段起止时间。").classes("wb-muted")
                top = max([v["seconds"] for k, v in steps.items() if k != "pending_approval"] + [1])
                per_step = {k: sum(1 for e in t["interruptions"] if e["step"] == k) for k in stats.STEP_ROWS}
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("工作流步骤", "时段数", "累计耗时（分钟）", "", "中断"):
                            with ui.element("th"):
                                ui.label(h)
                    for k in stats.STEP_ROWS:
                        v = steps[k]
                        segs = v["segments"]
                        tr = ui.element("tr").classes("clickable" if len(segs) > 1 else "")
                        with tr:
                            with ui.element("td"):
                                ui.label(stats.STEP_LABEL[k]).classes("font-bold" if per_step[k] else "")
                            with ui.element("td"):
                                ui.label(str(len(segs)) if segs else "—")
                            with ui.element("td").style("width:45%"):
                                if k in t["skipped"]:
                                    ui.label("已跳过").classes("wb-muted")
                                elif not segs:
                                    ui.label("未执行").classes("wb-muted")
                                else:
                                    bar(v["seconds"], top, "brown" if k == "pending_approval" else "blue")
                            with ui.element("td"):
                                ui.label(stats.minutes(v["seconds"]) if v["known"] else "—").classes("font-bold")
                            with ui.element("td"):
                                ui.label(str(per_step[k])).style("color:var(--purple)" if per_step[k] else "")
                        if len(segs) > 1:
                            text = f"{stats.STEP_LABEL[k]}执行 {len(segs)} 段 · " + " · ".join(
                                f"{_hm(s['start'])}–{_hm(s['end'])}（{stats.minutes(s['seconds'])} 分，{s['outcome'] or '—'}）"
                                for s in segs)
                            tr.on("click", lambda _=None, x=text: ui.notify(x, multi_line=True, timeout=12000))
            with card("gap-3", style="flex:1;min-width:0"):
                with ui.row().classes("w-full items-center"):
                    ui.label("中断记录").classes("wb-h2 text-2xl grow")
                    chip(f"{len(t['interruptions'])} 次", "purple")
                ui.separator()
                if not t["interruptions"]:
                    ui.label("记录完整，没有中断。").classes("wb-muted")
                for e in t["interruptions"]:
                    with ui.row().classes("w-full no-wrap gap-6 items-start"):
                        ui.label(_hm(e["time"])).classes("text-primary font-bold text-lg").style("min-width:56px")
                        with ui.column().classes("gap-1"):
                            with ui.row().classes("items-center gap-2"):
                                chip(e["kind"], KIND_COLOR[e["kind"]])
                                ui.label(f"{e['step_label']} · {e['reason']}").classes("font-bold")
                            for x in e["handlings"]:
                                ui.label(f"{_hm(x['time'])} {x['action']}" + (f"：{x['note'][:80]}" if x["note"] else "")
                                         ).classes("wb-muted")
                ui.separator()
                ui.label("其他等待时间").classes("wb-h2 text-xl")
                for key, text in (("new", "排队"), ("paused", "暂停"), ("blocked", "阻塞")):
                    with ui.row().classes("w-full"):
                        ui.label(text).classes("wb-muted grow")
                        ui.label(stats.duration_text(t["waits"][key]))
                btn("口径与数据覆盖 ›", lambda: coverage_dialog(None), "link")

    # ================================================================== 设计板块 (web_design.py)
    from types import SimpleNamespace

    from orchestrator.web_design import register_design_pages
    blocks = SimpleNamespace(
        frame=frame, page=page, card=card, chip=chip, btn=btn, banner=banner, labeled=labeled, section=section, tabs=tabs,
        confirm_dialog=confirm_dialog, error_box=error_box, dialog_head=dialog_head, native_pick=native_pick,
        stall_banner=stall_banner, readonly_box=readonly_box, project_picker=project_picker, page_project=page_project, kept=kept,
        attachment_box=attachment_box, models_used=models_used, **layout)
    register_design_pages(backend, blocks)

    # ================================================================== 验证板块 (web_verify.py)
    from orchestrator.web_verify import register_verify_pages
    register_verify_pages(backend, blocks)

    # ================================================================== 集成板块 (web_integrate.py)
    from orchestrator.web_integrate import register_integrate_pages
    register_integrate_pages(backend, blocks)

    # ================================================================== 模型设置 (web_models.py)
    from orchestrator.web_models import register_models_page
    register_models_page(backend, blocks)

def _hm(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except (TypeError, ValueError):
        return "—"
