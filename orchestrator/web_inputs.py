"""The 输入文件 card, the same on the task pages of the design, verification and integration boards (user request
2027-01-01): what the task was given, and on top of it what came in later. Which files: task_inputs.py."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestrator import projects, task_inputs
from orchestrator.web_layout import folder_text


def title(found: dict[str, list[dict[str, str]]]) -> str:
    n, later = len(found["given"]) + len(found["added"]), len(found["added"])
    return f"输入文件（{n} 项" + (f"，中途补充 {later} 项" if later else "") + "）"


def about(r: dict[str, str], repo: str, when: str = "") -> str:
    """The second line of a file: what it is for, when it came in, where it is."""
    p = Path(r["path"])
    rel = projects.relative_in(repo, p) if repo else None
    where = r.get("where", p.parent.as_posix() if rel is None else folder_text(rel))     # "": the workbench's own folder
    return " · ".join(x for x in (r["label"], f"{r['how']} {when}".strip() if r.get("how") else r.get("source", ""), where) if x)


def draw(ui: Any, w: Any, task: dict[str, Any], rows: list[dict[str, str]], project: dict[str, Any] | None,
         state: dict[str, Any], *, extra: list[dict[str, str]] | None = None, missing: list[str] | None = None,
         open_: bool = False) -> None:
    """`state` keeps whether the person opened the card while the page is rebuilt; `open_`: until they touch it."""
    from orchestrator.web_design import hm, open_file, open_folder
    found = task_inputs.listing(task, rows, project, extra)
    if not (found["given"] or found["added"] or missing):
        return
    repo, work = task_inputs.repo_of(task, project), task.get("work") or {}

    def act(r: dict[str, str], fn: Any) -> None:
        path, said = task_inputs.to_open(r)
        if said:
            ui.notify(said, type="info" if path else "warning", multi_line=True)
        if path:
            fn(path)

    def files(some: list[dict[str, str]]) -> None:
        with w.rows_box():
            for r in some:
                folder = Path(r.get("used") or r["path"]).is_dir() or Path(r["path"]).is_dir()
                w.doc_file(r["path"], about(r, repo, hm(r.get("when", "")) if r.get("when") else ""),
                           ([] if folder else [("打开", lambda _=None, x=r: act(x, open_file))])
                           + [("打开文件夹", lambda _=None, x=r: act(x, open_folder))])

    with w.card("gap-3"), ui.expansion(title(found), value=state.get("inputs_open", open_),
                                       on_value_change=lambda e: state.update(inputs_open=e.value)).props(
            'header-class="wb-h2"').classes("w-full wb-fold"):
        with w.scroll_box("inputs"):
            if found["added"]:
                w.part("中途补充")
                files(found["added"])
                if found["given"]:
                    w.part("开始时给的")
            if found["given"]:
                files(found["given"])
        if found["removed"]:
            ui.label("修改配置时去掉：" + "、".join(f"{Path(r['path']).name}（{r['label']}）" for r in found["removed"])
                     ).classes("wb-small").style("overflow-wrap:anywhere")
        if missing:
            ui.label("没有提供：" + "、".join(missing)).classes("wb-small")
        if work.get("removed") and work.get("base"):
            ui.label(f"工程里的文件，任务用的是开始时提交 {work['base'][:10]} 里的版本；之后改过的，打开看到的是现在的内容。").classes("wb-small")
