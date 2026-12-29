"""Building blocks of the roomy pages (user request 2026-12-29: the pages read crowded): numbered cards, folding input
items, files on two lines (name, folder), tick cards, and the bar with the submit button that stays in view.

The task list and the statistics keep the dense look; everything here is styled under `.wb-loose` (web_style.py)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

FILE_MARK = {".docx": ("W", "word"), ".doc": ("W", "word"), ".xlsx": ("X", "excel"), ".xls": ("X", "excel"),
             ".pdf": ("PDF", "pdf"), ".md": ("MD", "text")}


def folder_text(rel: str) -> str:
    """The folder of a relative path as it is shown under the file name."""
    parent = Path(rel).parent.as_posix()
    return "项目根目录" if parent in (".", "") else parent.replace("/", " / ") if ":" not in parent else parent


def register_layout(ui: Any, chip: Callable, btn: Callable) -> dict[str, Any]:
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

    def item(label: str, *, required: bool = False, summary: Any = "", chip_: tuple[str, str] | None = None,
             actions: Any = (), body: Callable | None = None, open_: bool = False, todo: bool = False,
             fold: dict[str, bool] | None = None, key: str = "", hint: str = "") -> None:
        """One input: name | what is used (a text, or a function drawing a control) | state | actions, and its files
        folded below. `actions`: (text, function[, tooltip]). `todo`: something is left for the person (orange edge)."""
        fold = {} if fold is None else fold
        key = key or label
        is_open = bool(body) and fold.get(key, open_)
        with ui.element("div").classes("wb-item" + (" todo" if todo else "")):
            with ui.element("div").classes("wb-item-head"):
                arrow = (ui.button(icon="chevron_right").props(f'flat round dense aria-label="展开或收起 {label}"').classes(
                    "wb-arrow" + (" open" if is_open else "")) if body else ui.element("span").classes("wb-arrow"))
                with ui.element("div").classes("wb-item-name") as name:
                    ui.label(label + (" *" if required else ""))
                    help_icon(hint)
                with ui.element("div").classes("wb-item-sum") as line:
                    summary() if callable(summary) else ui.label(summary)
                with ui.element("div").classes("wb-item-state"):
                    if chip_:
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

    def id_line(sample: str, ready: bool, go: Callable) -> None:
        """ID 规则: a sample number and the way to change it."""
        with ui.row().classes("items-center gap-4"):
            if ready:
                ui.label(sample).classes("wb-code")
                btn("在项目信息里修改", go, "link")
            else:
                ui.label("所属工程还没有设置 ID 规则（产品英文名缩写、平台/客户+项目名称）").classes("wb-warn")
                btn("去项目信息填写", go, "link")

    return dict(help_icon=help_icon, step=step, group=group, item=item, file_text=file_text, file_line=file_line,
                ask_version=ask_version, out_file=out_file, tile=tile, action_bar=action_bar, id_line=id_line)
