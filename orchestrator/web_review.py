"""The result of a code review on the pages of a development item and of an integration (user request 2026-12-31): the
verdict, who reviewed at which level, what must change first, the rest folded."""
from __future__ import annotations

from typing import Any, Callable

from orchestrator import code_review
from orchestrator.webdata import CLI_NAMES

TONE = {"must_fix": "red", "pre_existing": "grey", "nit": "grey"}


def verdict_chip(d: dict[str, Any]) -> tuple[str, str]:
    if d.get("skipped"):
        return "未评审", "grey"
    if d.get("waived"):
        return "人工放行", "amber"
    return ("通过", "green") if d.get("passed") else ("未通过", "red")


def draw(ui: Any, chip: Callable, d: dict[str, Any], title: str = "") -> None:
    """One review."""
    must = code_review.must_fix(d)
    rest = [f for f in d.get("findings") or [] if f not in must]
    with ui.row().classes("w-full items-center gap-2"):
        chip(*verdict_chip(d))
        if title:
            ui.label(title).classes("font-bold")
        if d.get("agent") and not d.get("skipped"):
            ui.label(f"{CLI_NAMES.get(d.get('cli', ''), d.get('cli', ''))}（{d['agent']}）· 检查强度 {d.get('level', '')}"
                     ).classes("wb-small")
    if d.get("summary"):
        ui.label(d["summary"]).classes("wb-pre")
    if d.get("unchanged"):
        ui.label("之后代码没有再改，沿用这次的结论").classes("wb-small")
    for x in d.get("warnings") or []:
        ui.label(x).classes("wb-small wb-warn")
    for f in must:
        finding(ui, chip, f)
    if rest:
        with ui.expansion(f"原有问题和小建议（{len(rest)} 条，不影响通过）").props("dense").classes("w-full"):
            for f in rest:
                finding(ui, chip, f)


def finding(ui: Any, chip: Callable, f: dict[str, Any]) -> None:
    with ui.column().classes("w-full gap-1").style("border-top:1px solid var(--line);padding:10px 0"):
        with ui.row().classes("items-center gap-2"):
            chip(code_review.SEVERITY.get(f.get("severity"), ""), TONE.get(f.get("severity"), "grey"))
            ui.label(f"{f.get('id', '')} {code_review.where(f)}").classes("wb-mono")
        ui.label(f.get("summary", "")).classes("wb-pre")
        if f.get("scenario"):
            ui.label(f"触发条件：{f['scenario']}").classes("wb-small wb-pre")
        if f.get("suggestion"):
            ui.label(f"建议：{f['suggestion']}").classes("wb-small wb-pre")
