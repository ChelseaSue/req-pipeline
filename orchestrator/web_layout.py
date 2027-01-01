"""Building blocks of the roomy pages (user request 2026-12-29: the pages read crowded): numbered cards, folding input
items, files on two lines (name, folder), tick cards, and the bar with the submit button that stays in view.

The task list and the statistics keep the dense look; everything here is styled under `.wb-loose` (web_style.py)."""
from __future__ import annotations

import asyncio
import inspect
from contextlib import contextmanager
from html import escape
from pathlib import Path
from typing import Any, Callable

FILE_MARK = {".docx": ("W", "word"), ".doc": ("W", "word"), ".xlsx": ("X", "excel"), ".xls": ("X", "excel"),
             ".pdf": ("PDF", "pdf"), ".md": ("MD", "text")}


def folder_text(rel: str) -> str:
    """The folder of a relative path as it is shown under the file name."""
    parent = Path(rel).parent.as_posix()
    return "项目根目录" if parent in (".", "") else parent.replace("/", " / ") if ":" not in parent else parent


# a .wb-log stays at its newest line until the person scrolls up, and follows again once they are back at the end
LOG_SCRIPT = """<script>(()=>{
document.addEventListener('scroll',e=>{const b=e.target;if(b.classList&&b.classList.contains('wb-log'))
  b.dataset.free=(b.scrollHeight-b.scrollTop-b.clientHeight>30)?'1':''},true);
new MutationObserver(()=>{for(const b of document.querySelectorAll('.wb-log'))if(!b.dataset.free)b.scrollTop=b.scrollHeight})
  .observe(document.documentElement,{childList:true,subtree:true})})()</script>"""
# html.wb-online while the page is connected to the server; the CSS shows 重启服务 only then (user request 2026-12-31).
# A tab or computer that slept comes back with a dead connection and reloads itself, and a click in that moment reaches
# neither the old page nor the new one. The page still counts as connected for an instant after waking, so it is trusted
# again only after a second without a gap in the timer.
ONLINE_SCRIPT = """<script>(()=>{const el=document.documentElement;let last=Date.now(),hold=0;
  const off=()=>{hold=Date.now()+1000;el.classList.remove('wb-online')};
  for(const e of ['freeze','resume','pagehide'])document.addEventListener(e,off,true);
  addEventListener('beforeunload',off);addEventListener('pagehide',off);
  setInterval(()=>{const now=Date.now();if(now-last>5000)off();last=now;
    el.classList.toggle('wb-online',!!(window.did_handshake&&window.socket&&window.socket.connected&&now>=hold))},200)
  })()</script>"""
# 返回 / 前进 in the top bar are grey while there is no page to go to (Navigation API; without it both stay usable)
HISTORY_SCRIPT = """<script>(()=>{const el=document.documentElement,n=window.navigation;if(!n)return;
  const show=()=>{el.classList.toggle('wb-no-back',!n.canGoBack);el.classList.toggle('wb-no-forward',!n.canGoForward)};
  show();n.addEventListener('currententrychange',show);addEventListener('pageshow',show)})()</script>"""
# a .wb-scroll drawn again (its page part was redrawn after 提交确认) stands where the person had scrolled it to
KEEP_SCRIPT = """<script>(()=>{const at={};
document.addEventListener('scroll',e=>{const b=e.target;if(b.dataset&&b.dataset.keep&&b.dataset.set)at[b.dataset.keep]=b.scrollTop},true);
new MutationObserver(()=>{for(const b of document.querySelectorAll('.wb-scroll[data-keep]:not([data-set])'))
  {b.dataset.set='1';b.scrollTop=at[b.dataset.keep]||0}})
  .observe(document.documentElement,{childList:true,subtree:true})})()</script>"""


def register_layout(ui: Any, chip: Callable, btn: Callable, banner: Callable) -> dict[str, Any]:
    def scroll_box(key: str, lines: bool = False) -> Any:
        """A box for a list that can get long: only as high as its content, from a limit on it scrolls. `key` names the
        list on its page; `lines`: one-line remarks, a lower box."""
        box = ui.element("div").classes("wb-scroll" + (" lines" if lines else ""))
        box.props.update({"data-keep": key, "tabindex": "0"})
        return box

    # ---- the document card of a task page (user request 2026-12-30: 整洁一点): files, checks, then what is to be read
    def part(title: str) -> None:
        ui.label(title).classes("wb-part")

    @contextmanager
    def rows_box():
        with ui.element("div").classes("wb-rows") as box:
            yield box

    def doc_file(path: str, kind: str, acts: Any, chip_: tuple[str, str] | None = None) -> None:
        """A produced file: mark of its type | name, what it is | state | actions. acts: (text, function)."""
        text, cls = FILE_MARK.get(Path(path).suffix.lower(), ("▤", "text"))
        with ui.element("div").classes("wb-row wb-docfile"):
            ui.label(text).classes(f"wb-out-mark {cls}")
            with ui.element("div").classes("wb-file-text"):
                ui.label(Path(path).name).classes("wb-file-name").tooltip(path)
                ui.label(kind).classes("wb-file-dir")
            if chip_:
                chip(*chip_)
            with ui.element("div").classes("wb-item-acts wb-actions"):
                for name, fn in acts:
                    btn(name, fn, "link")

    def check_row(name: str, ok: bool | None, text: str = "", detail: str = "") -> None:
        """One check: mark | name | result, and what is wrong below it. ok None: it was not run."""
        icon, tone = {True: ("check_circle", "green"), None: ("remove_circle", "grey")}.get(ok, ("cancel", "red"))
        with ui.element("div").classes("wb-row wb-check"):
            ui.icon(icon).classes(f"wb-check-{tone}")
            ui.label(name).classes("wb-check-name")
            ui.label(text or {True: "通过", None: "未运行"}.get(ok, "未通过")).classes("wb-check-text" + (" bad" if ok is False else ""))
            if detail:
                ui.label(detail).classes("wb-check-detail")

    @contextmanager
    def fold(title: str, open_: bool = False, warn: bool = False):
        """Remarks behind their title (with the count in it): the card shows what there is, a click shows the text."""
        with ui.expansion(title, value=open_).classes("wb-row wb-remarks" + (" warn" if warn else "")) as box:
            yield box

    def facts(rows: Any, small: bool = False) -> None:
        """任务信息: names in one column as wide as the longest, values in the other."""
        with ui.element("div").classes("wb-facts" + (" small" if small else "")):
            for k, v in rows:
                ui.label(k).classes("k")
                ui.label(str(v)).classes("v")

    def timeline(items: list[tuple[str, str]]) -> None:
        """(heading, note) from the newest on, in one unbroken line."""
        with ui.element("div").classes("w-full"):
            for head, note in items:
                with ui.element("div").classes("wb-tl-item"):
                    ui.label(head).classes("head")
                    if note:
                        ui.label(note).classes("note")

    def help_icon(text: str) -> None:
        """An explanation behind a ? next to a label or a title."""
        if text:
            with ui.icon("help_outline").classes("wb-help"):
                ui.tooltip(text).classes("wb-tip")

    @contextmanager
    def step(title: str, note: str = "", help: str = "", fold: bool | None = None):
        """A part of a new-task page: its own card with a number (counted by CSS in the order shown), a title, a short
        note beside it and the long explanation behind ?. Yields the card's body; `.note` is the note's label, `.head`
        the title row (for a button at its right). fold=False: starts folded, the title row opens it."""
        with ui.column().classes("wb-card wb-step wb-section w-full") as card:
            head = ui.row().classes("wb-step-head w-full items-center no-wrap")
            with head:
                ui.element("span").classes("wb-step-no")
                ui.label(title).classes("wb-step-title")
                help_icon(help)
                label = ui.label(note).classes("wb-step-note grow")
            body = ui.column().classes("wb-step-body w-full")
            if fold is not None:
                body.set_visibility(fold)
                with head:
                    more = btn("收起" if fold else "展开", kind="link")

                def turn() -> None:
                    body.set_visibility(not body.visible)
                    more.text = "收起" if body.visible else "展开"
                more.on_click(turn)
        body.head, body.note, body.card = head, label, card
        with body:
            yield body

    @contextmanager
    def group(title: str, note: str, fold: dict[str, bool], key: str, open_: bool = True):
        """必选资料 / 可选资料 / 模板: a heading that folds its items; `fold` remembers it across redraws."""
        with ui.element("div").classes("wb-group"):
            is_open = fold.get(key, open_)
            with ui.element("button").props('type="button"').classes("wb-group-head") as head:
                arrow = ui.icon("chevron_right").classes("wb-arrow" + (" open" if is_open else ""))
                ui.label(title).classes("wb-group-title")
                ui.label(note).classes("wb-group-note")
            box = ui.element("div").classes("wb-items")
            box.set_visibility(is_open)

            def turn() -> None:
                fold[key] = not box.visible
                box.set_visibility(fold[key])
                arrow.classes(add="open") if fold[key] else arrow.classes(remove="open")
            head.on("click", turn)
        with box:
            yield box

    def item(label: str, *, required: bool = False, summary: Any = "", chip_: Any = None,
             actions: Any = (), body: Callable | None = None, open_: bool = False, todo: bool = False,
             fold: dict[str, bool] | None = None, key: str = "", hint: str = "") -> Any:
        """One input: name | what is used (a text, or a function drawing a control) | state ((text, tone), or a function
        drawing it) | actions, and its files folded below. `actions`: (text, function[, tooltip]). `todo`: something is left for the person (orange edge)."""
        fold = {} if fold is None else fold
        key = key or label
        is_open = bool(body) and fold.get(key, open_)
        with ui.element("div").classes("wb-item" + (" todo" if todo else "")) as whole:
            with ui.element("div").classes("wb-item-head"):
                arrow = (ui.button(icon="chevron_right").props(f'flat round dense aria-label="展开或收起 {label}"').classes(
                    "wb-arrow" + (" open" if is_open else "")) if body else ui.element("span").classes("wb-arrow"))
                with ui.element("div").classes("wb-item-name") as name:
                    ui.label(label + (" *" if required else ""))
                    help_icon(hint)
                with ui.element("div").classes("wb-item-sum") as line:
                    summary() if callable(summary) else ui.label(summary)
                with ui.element("div").classes("wb-item-state"):
                    if callable(chip_):
                        chip_()
                    elif chip_:
                        chip(*chip_)
                with ui.element("div").classes("wb-item-acts wb-actions"):
                    for text, fn, *tip in actions:
                        b = btn(text, fn, "link")
                        if tip and tip[0]:
                            b.tooltip(tip[0])
            if body:
                box = ui.element("div").classes("wb-item-body")
                box.set_visibility(is_open)
                with box:
                    body()

                def turn() -> None:
                    fold[key] = not box.visible
                    box.set_visibility(fold[key])
                    arrow.classes(add="open") if fold[key] else arrow.classes(remove="open")
                arrow.on("click", turn)
                for part in (name, *(() if callable(summary) else (line,))):
                    part.classes("cursor-pointer")
                    part.on("click", turn)
        return whole

    def module_row(label: str, opts: dict[str, str], chosen: list[str], *, picked: Callable, add: Callable,
                   clear: Callable, state: Callable, hint: str = "", required: bool = True, listed: bool = False,
                   closed: Callable | None = None, vendor: dict[str, str] | None = None, shown: bool = False,
                   show: Callable | None = None) -> None:
        """The modules of a task (软件详细设计, 软件单元测试): a search box to choose from the folders found, 添加目录 and
        清空, all on one line. The box holds the search text only (user, 2026-12-31: chosen modules among it read as a
        muddle); the chosen ones are listed below it, or by the page itself (`listed`).
        `closed`: the menu closed after the first module was chosen or the last one dropped (what is left to do changed).
        `vendor`: {folder: 供应商代码 / 工具生成}, not among the choices until `show`n (user decision 2026-12-31: such code
        gets no detailed design and no unit test)."""
        row: dict[str, Any] = {"now": list(chosen)}
        vendor = vendor or {}
        left_out = [p for p in vendor if p not in opts]
        names = {p: f"{t}（{vendor[p]}）" if p in vendor else t for p, t in opts.items()}

        def choose() -> None:
            def change(e: Any) -> None:
                value = row["now"] = list(e.value or [])
                row["box"].classes(remove="todo") if value else row["box"].classes(add="todo")
                picked(value)
                if not listed:
                    chosen_list.refresh()
            sel = row["sel"] = ui.select(names, multiple=True, value=chosen, with_input=True, on_change=change).props(
                f'outlined dense placeholder="识别到 {len(opts)} 个，搜索或选择模块" '
                'hide-selected').classes("w-full wb-modules")
            # the search text stays after a choice, to go on choosing among its matches; ✕ clears it (user, 2026-12-31)
            with sel.add_slot("append"):
                wipe = ui.icon("close").classes("wb-wipe").tooltip("清除搜索文字")
            wipe.set_visibility(False)
            wipe.on("mousedown.prevent", js_handler="() => {}")      # the box keeps the focus, its menu stays open
            # .prevent: the field is a <label>, a click in it would click the box as well and close the menu
            wipe.on("click.stop.prevent", lambda: (sel.run_method("updateInputValue", ""), sel.run_method("focus")))
            sel.on("input-value", lambda e: wipe.set_visibility(bool(e.args)))
            if closed:
                sel.on("popup-hide", lambda: closed() if bool(row["now"]) != bool(chosen) else None)

        def drop(path: str) -> None:
            row["sel"].set_value([x for x in row["now"] if x != path])
            if closed and not row["now"]:
                closed()

        @ui.refreshable
        def chosen_list() -> None:
            if not row["now"]:
                return
            with ui.element("div").classes("wb-picked"):
                for path in row["now"]:
                    text = opts.get(path, path)
                    with ui.element("div").classes("wb-picked-one"):
                        with ui.element("div").classes("wb-file-text"):
                            ui.label(Path(text).name).classes("wb-file-name")
                            ui.label(folder_text(text)).classes("wb-file-dir")
                        ui.button(icon="close", on_click=lambda _=None, q=path: drop(q)).props(
                            f'flat round dense size=sm aria-label="移除 {text}"').tooltip("移除")
        row["box"] = item(label, required=required, hint=hint, todo=not chosen, chip_=state,
                          summary=choose if opts else "没有识别到模块，可以手动添加模块目录",
                          actions=[("添加目录", add), ("清空", clear, "移除所有已选的模块")])
        if opts and not listed:
            with row["box"]:
                chosen_list()
        if show and vendor and (left_out or shown):
            with row["box"], ui.element("div").classes("wb-not-listed"):
                ui.label(f"已列出 {len(vendor)} 个供应商代码、工具生成的目录" if shown else
                         f"另有 {len(left_out)} 个供应商代码、工具生成的目录没有列出：不做详细设计和单元测试"
                         ).classes("wb-small")
                btn("不列出" if shown else "显示", lambda _=None: show(not shown), "link")

    def component_dirs(c: dict[str, Any], rel: Callable) -> None:
        """The source folders of a SAD component, one line each, and the modules its SAD names that have no folder."""
        dirs = [d for d in (c.get("dir"), *(c.get("extra_dirs") or [])) if d]
        for d in dirs:
            ui.label(rel(d)).classes("wb-small").tooltip(d)
        if not dirs:
            ui.label("—" if c.get("source") == "不在范围" else "未匹配").classes("wb-muted")
        if c.get("vendor_dirs") and c.get("source") != "不在范围":
            ui.label("不纳入供应商代码：" + "、".join(Path(d).name for d in c["vendor_dirs"])).classes("wb-small").tooltip(
                "\n".join(rel(d) for d in c["vendor_dirs"]))
        if c.get("missing") and c.get("source") != "不在范围":
            ui.label("SAD 还写了 " + "、".join(c["missing"]) + "：没有单独的目录，或有几个同名目录").classes("wb-small wb-warn").tooltip(
                "有目录的点「添加目录」补上；是公共目录下的单独文件时不用处理，测试时由 agent 找到后一起编译")

    def component_table(comps: list[dict[str, Any]], rel: Callable, table: Callable, state: dict[str, Any], *,
                        pick: Callable, scope: Callable, redraw: Callable, tests: dict[str, str] | None) -> None:
        """The SAD's components of an integration test (软件集成测试, 新建集成任务): the ones taken in with their folders;
        the ones left out (the architecture only configures them, or a person said so) folded below; and a reminder of
        the requirements nobody would test. pick(short, add), scope(short, out); tests: verify.srs_tests."""
        from orchestrator import verify as vz
        out = vz.left_out(comps)
        taken = [c for c in comps if c not in out]

        def rows(some: list[dict[str, Any]], gone: bool) -> None:
            with table(("组件", "SAD 名称", "对应的软件需求" if gone else "源码目录", "原因" if gone else "来源 / 状态", "操作")):
                for c in some:
                    with ui.element("tr"):
                        with ui.element("td"):
                            ui.label(c["short"]).classes("font-bold wb-nowrap")
                        with ui.element("td"):
                            ui.label(c.get("name") or "—").classes("wb-small")
                        with ui.element("td"):
                            if gone:
                                reqs = c.get("requirements") or []
                                ui.label(f"{len(reqs)} 条" if reqs else "—").classes("wb-small").tooltip("\n".join(reqs) or "架构文档没有写")
                            else:
                                component_dirs(c, rel)
                        with ui.element("td"):
                            if gone:
                                chip(f"{c.get('why') or '人工排除'}（打桩）", "grey")
                            else:
                                if c.get("dir"):
                                    chip(c.get("source") or "手动选择", "green" if c.get("source") == "脚本匹配" else "blue")
                                else:
                                    chip("未匹配", "red")
                                part = vz.architecture_scope(c)[1] if c.get("design") == "changed" else ""
                                if part:
                                    ui.label(part).classes("wb-small")
                        with ui.element("td"):
                            with ui.row().classes("gap-1 no-wrap wb-actions"):
                                if gone:
                                    btn("纳入", lambda _=None, sh=c["short"]: scope(sh, False), "link")
                                    continue
                                btn("更换目录" if c.get("dir") else "选择目录", lambda _=None, sh=c["short"]: pick(sh, False), "link")
                                if c.get("dir"):
                                    btn("添加目录", lambda _=None, sh=c["short"]: pick(sh, True), "link")
                                btn("不在本次范围", lambda _=None, sh=c["short"]: scope(sh, True), "link")
        if taken:
            rows(taken, False)
        gaps = vz.untested(comps, tests)
        if gaps:
            lines = [f"{g['id']}（{'、'.join(g['components'])}）：" + ("软件需求文档里没有找到这一条" if g["test"] is None else
                     f"「测试」栏写的是 {g['test']}" if g["test"] else "「测试」栏没有写") for g in gaps]
            banner(f"{len(gaps)} 条软件需求可能没有测试覆盖",
                   "只由不纳入的组件实现，「测试」栏也没有写软件合格性测试（SWE.6）。请在软件需求里补上，或把对应组件纳入。不影响提交。\n"
                   + "\n".join(lines[:8]) + (f"\n…… 另有 {len(lines) - 8} 条" if len(lines) > 8 else ""), "amber")
        elif out and tests is None:
            ui.label("所属工程没有登记软件需求文档，或文档里没有识别到需求：没有核对不纳入的组件对应的需求是否有软件合格性测试"
                     ).classes("wb-small")
        if out:
            def turn() -> None:
                state["left_out"] = not state.get("left_out")
                redraw()
            with ui.row().classes("items-center gap-3"):
                ui.label(f"不纳入集成测试的组件 {len(out)} 个，在边界打桩").classes("wb-small")
                btn("收起" if state.get("left_out") else "显示", turn, "link")
            if state.get("left_out"):
                rows(out, True)

    def file_text(rel: str, full: str = "", copies: list[str] | None = None) -> None:
        """A file on two lines: its name, then its folder in grey (the full path is the tooltip)."""
        with ui.element("div").classes("wb-file-text") as box:
            ui.label(Path(rel).name or rel).classes("wb-file-name")
            with ui.element("div").classes("wb-file-dir"):
                ui.label(folder_text(rel))
                if copies:
                    with ui.label(f"另有 {len(copies)} 份相同副本，已合并").classes("wb-copies"):
                        ui.tooltip("\n".join(copies)).classes("wb-pre wb-tip")
            if full:
                box.tooltip(full)

    def file_line(rel: str, full: str = "", copies: list[str] | None = None, on_remove: Callable | None = None,
                  extra: Callable | None = None) -> None:
        with ui.element("div").classes("wb-file"):
            ui.icon("description").classes("wb-file-icon")
            file_text(rel, full, copies)
            if extra:
                extra()
            if on_remove:
                ui.button(icon="close", on_click=lambda _=None: on_remove()).props(
                    'flat round dense aria-label="移除这个文件"').classes("wb-remove").tooltip("移除这个文件")

    def ask_version(text: str, files: list[tuple[str, str, list[str]]], on_choose: Callable, on_all: Callable,
                    on_none: Callable) -> None:
        """Several versions of one document: choose one, use them all, or none of them. files: (relative, full, copies)."""
        with ui.element("div").classes("wb-ask"):
            with ui.element("div").classes("wb-ask-head"):
                ui.icon("error").classes("text-xl")
                ui.label(text).classes("grow")
                btn("两份都用" if len(files) == 2 else "全部都用", lambda _=None: on_all(), "link")
                btn("都不用", lambda _=None: on_none(), "link")
            for rel, full, copies in files:
                with ui.element("button").props('type="button"').classes("wb-file wb-pick").on(
                        "click", lambda _=None, p=full: on_choose(p)):
                    ui.icon("radio_button_unchecked").classes("wb-pick-dot")
                    file_text(rel, full, copies)

    def out_file(rel: str, note: str = "", state: str = "", tone: str = "grey") -> None:
        """A file the task writes: a mark for its type, name, folder, and whether it updates an existing one."""
        text, cls = FILE_MARK.get(Path(rel).suffix.lower(), ("▤", "text"))
        with ui.element("div").classes("wb-out"):
            ui.label(text).classes(f"wb-out-mark {cls}")
            with ui.element("div").classes("wb-file-text"):
                ui.label(Path(rel).name).classes("wb-file-name")
                ui.label(folder_text(rel) + (f" · {note}" if note else "")).classes("wb-file-dir")
            if state:
                chip(state, tone)

    def tile(title: str, note: str, value: bool) -> Any:
        """A tick box as a card: what it is, and one short line under it."""
        with ui.checkbox(title, value=value).classes("wb-tile") as box:
            ui.label(note).classes("wb-tile-note")
        return box

    @contextmanager
    def action_bar():
        """What is left to do and the submit button, always at the bottom of the window."""
        with ui.element("div").classes("wb-actionbar"):
            yield

    def submit_button(text: str, handler: Callable, state: dict[str, Any], enabled: bool = True) -> Any:
        """A button that starts something once (user report 2026-12-29: 提交并入队 took 41 s without a sign, the second
        click made a second task). It turns while `handler` runs and takes no other click; handler returns True when
        it is done with the page (it leads elsewhere), else the button can be used again. `state`: the page's own
        dict, so that a redrawn button knows too."""
        async def click() -> None:
            if state.get("sending"):
                return
            state["sending"], done = True, None
            show()
            try:
                await asyncio.sleep(0.05)              # the turning button reaches the browser first
                done = handler()
                if inspect.isawaitable(done):
                    done = await done
            finally:
                if done is not True:
                    state["sending"] = False
                    show()

        def show() -> None:
            b, on = state["button"]
            if b.is_deleted:
                return
            b.set_enabled(on and not state.get("sending"))
            b.props("loading") if state.get("sending") else b.props(remove="loading")
        b = btn(text, click, "primary")
        state["button"] = (b, enabled)
        show()
        return b

    async def ask_uncommitted(files: list[str], branch: str) -> bool:
        """Inputs with uncommitted changes: the task would not see them. True: go on with the committed version."""
        with ui.dialog().props("persistent") as dlg, ui.card().classes("wb-card gap-4").style("max-width:760px;width:92vw"):
            ui.label("输入文件有未提交的修改").classes("wb-h2 text-2xl")
            ui.label(f"任务读的是开发分支 {branch} 上已提交的版本，看不到下面这些文件在项目文件夹里的修改：").classes("wb-pre")
            for f in files[:12]:
                ui.label(f"· {f}").classes("wb-small").style("overflow-wrap:anywhere")
            if len(files) > 12:
                ui.label(f"…… 共 {len(files)} 个").classes("wb-small")
            ui.label("要用修改后的内容，请返回，先提交这些文件，再提交任务。").classes("font-bold")
            with ui.row().classes("w-full justify-end gap-3"):
                btn("仍用已提交的版本", lambda: dlg.submit(True))
                btn("返回", lambda: dlg.submit(False), "primary")
        return bool(await dlg)

    def activity_log(rows: Callable[[], list[dict[str, str]]], label: Callable[[str], str] = str,
                     who: bool = False) -> Callable[[], None]:
        """执行动态 of the whole task in a box that scrolls and keeps to the newest line (user request 2026-12-29).
        `rows`: webdata.task_log. Returns the function that adds what is new; what is there is not redrawn."""
        box = ui.element("div").classes("wb-log")
        state = {"n": 0, "empty": False}

        def line(r: dict[str, str]) -> str:
            if "head" in r:
                return f'<div class="wb-log-head">{escape(label(r["head"]))}</div>'
            by = f'<b>{escape(r["who"])}</b> ' if who and r["who"] != r["verb"] else ""
            bad = r["verb"] == "失败" or r["target"].startswith("任务停止")
            return (f'<div{" class=wb-log-bad" if bad else ""}><span class="wb-log-time">{r["time"]}</span> {by}<b>{escape(r["verb"])}</b> '
                    f'{escape(r["target"])}</div>')

        def update() -> None:
            got = rows()
            if len(got) < state["n"] or (got and state["empty"]):
                box.clear()
                state.update(n=0, empty=False)
            new = got[state["n"]:]
            with box:
                if new:
                    ui.html("".join(map(line, new)), sanitize=False)
                elif not got and not state["empty"]:
                    ui.label("还没有动作记录").classes("wb-muted")
                    state["empty"] = True
            state["n"] = len(got)
        update()
        return update

    def stop_reason(title: str, reason: str) -> tuple[str, str]:
        """Title and text of the banner of a task that stopped: the account's limit is not a failure of the task."""
        from orchestrator.agents import interrupted, reason_text
        return "任务已中断：agent 的用量用完了" if interrupted(reason) else title, reason_text(reason)

    def paused_banner(t: dict[str, Any], label: str, go: Callable[[], None], edit: Callable[[], None] | None = None) -> None:
        """A task paused at the account's limit (quota.py): when it goes on, from where, and 现在继续."""
        from orchestrator import quota
        from orchestrator.webdata import CLI_NAMES
        p = t.get("pause") or {}
        who = CLI_NAMES.get(p.get("cli", ""), "agent")
        with banner(f"任务已暂停：{who} 的用量用完了，{quota.when(p)}",
                    f"到时自动从「{label}」停下的地方接着做，已经完成的部分不重做，也不会跳到下一个阶段。\n"
                    "额度提前恢复了，或在「模型设置」里换了型号，可以点「现在继续」。"
                    + ("「修改配置」保存后会从头开始。" if edit else ""), "purple"):
            btn("现在继续", go, "primary")
            if edit:
                btn("修改配置", edit)

    def id_line(sample: str, ready: bool, go: Callable) -> None:
        """ID 规则: a sample number and the way to change it."""
        with ui.row().classes("items-center gap-4"):
            if ready:
                ui.label(sample).classes("wb-code")
                btn("在项目信息里修改", go, "link")
            else:
                ui.label("所属工程还没有设置 ID 规则（产品英文名缩写、平台/客户+项目名称）").classes("wb-warn")
                btn("去项目信息填写", go, "link")

    return dict(help_icon=help_icon, step=step, group=group, item=item, module_row=module_row, component_dirs=component_dirs, component_table=component_table, file_text=file_text, file_line=file_line,
                ask_version=ask_version, out_file=out_file, tile=tile, action_bar=action_bar, id_line=id_line,
                submit_button=submit_button, ask_uncommitted=ask_uncommitted, activity_log=activity_log, stop_reason=stop_reason,
                paused_banner=paused_banner, scroll_box=scroll_box,
                part=part, rows_box=rows_box, doc_file=doc_file, check_row=check_row, fold=fold, facts=facts, timeline=timeline)
