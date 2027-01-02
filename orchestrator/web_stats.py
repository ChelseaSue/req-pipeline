"""数据统计 of the 开发 board (/stats) and of the 集成 board (/integrate/stats, user request 2027-01-02): one page for both;
what differs is in stats.Board. 综合统计 over the tasks that ended in a period, 单任务明细 for one of them.

The building blocks (frame, card, btn, ...) come from web_pages.register_pages, passed in as `w`."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable
from urllib.parse import urlencode

from orchestrator import stats, stats_integrate
from orchestrator import webdata as wd


def clock(start: datetime, end: datetime) -> Callable[[str], str]:
    """How the times of one task are written: only the hour when it ended on the day it began, else with the date."""
    form = "%H:%M" if start.date() == end.date() else "%m-%d %H:%M"

    def text(iso: str) -> str:
        try:
            return datetime.fromisoformat(iso).strftime(form)
        except (TypeError, ValueError):
            return "—"
    return text


def register_stats_pages(backend: Any, w: Any) -> None:
    from nicegui import ui

    @ui.page("/stats")
    def dev_stats(tab: str = "overall", start: str = "", end: str = "", project: str = "", kind: str = "",
                  end_status: str = "", task: str = "") -> None:
        show(stats.DEV, lambda: backend.store().all(), tab, start=start, end=end, project=project, kind=kind,
             end_status=end_status, task=task)

    @ui.page("/integrate/stats")
    def integrate_stats(tab: str = "overall", start: str = "", end: str = "", project: str = "", end_status: str = "",
                        task: str = "") -> None:
        show(stats_integrate.BOARD, lambda: backend.integrate_store().all(), tab, start=start, end=end, project=project,
             kind="", end_status=end_status, task=task)

    def show(board: stats.Board, items: Any, tab: str, **st: str) -> None:
        w.frame("数据统计", board.url)
        today = date.today()
        st["start"] = st["start"] or (today - timedelta(days=board.days - 1)).isoformat()
        st["end"] = st["end"] or today.isoformat()
        tab = tab if tab in ("overall", "single") else "overall"
        with w.page():
            w.tabs({"overall": "综合统计", "single": "单任务明细"}, tab, lambda v: ui.navigate.to(f"{board.url}?tab={v}"))
            (single_stats if tab == "single" else overall_stats)(board, items, st)

    def bar(value: float | None, maximum: float, color: str = "blue") -> None:
        pct = 0 if not value or not maximum else max(2, min(100, value / maximum * 100))
        ui.html(f'<div class="wb-bar"><span class="bar-{color}" style="width:{pct:.1f}%"></span></div>',
                sanitize=False).classes("w-full")

    def kpi(title: str, value: str, sub: str) -> None:
        with w.card("wb-kpi gap-0"):
            ui.label(title).classes("k")
            ui.label(value).classes("v")
            ui.label(sub).classes("wb-small")

    KIND_COLOR = {"人为中断": "purple", "失败返工": "blue", "阻塞": "red", "推送失败": "amber"}

    def coverage_dialog(board: stats.Board, res: dict[str, Any] | None) -> None:
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-2").style("max-width:860px;width:94vw;max-height:88vh;overflow:auto"):
            ui.label("口径与数据覆盖").classes("wb-h2 text-2xl")
            for line in board.rules:
                ui.label(line).classes("wb-pre")
            if res:
                cov = res["coverage"]
                ui.separator()
                if cov["first_end"]:
                    ui.label(f"当前样本的结束时间：{cov['first_end']:%Y-%m-%d} 至 {cov['last_end']:%Y-%m-%d}")
                ui.label("缺少有效耗时记录的任务：" + ("、".join(cov["missing_time_tasks"]) or "无"))
                ui.label(f"原因未知的中断：{cov['unknown_reason']} 次")
            w.btn("关闭", dlg.close)
        dlg.open()

    def overall_stats(board: stats.Board, items: Any, st: dict[str, Any]) -> None:
        def go() -> None:
            ui.navigate.to(f"{board.url}?" + urlencode({k: v for k, v in st.items() if v and k != "task"}))
        with w.card():
            with ui.row().classes("w-full items-end gap-6 wb-cols"):
                with w.labeled("任务结束日期", "w-auto"):
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        ui.input(value=st["start"]).props("outlined dense type=date").bind_value(st, "start")
                        ui.label("至")
                        ui.input(value=st["end"]).props("outlined dense type=date").bind_value(st, "end")
                with w.labeled("工程", "w-48"):
                    ui.select({"": "全部工程", **{n: n for n in backend.cfg()["projects"]}}).props(
                        "outlined dense").classes("w-full").bind_value(st, "project")
                if board.kinds:
                    with w.labeled("任务类型", "w-40"):
                        ui.select(board.kinds).props("outlined dense").classes("w-full").bind_value(st, "kind")
                with w.labeled("结束状态", "w-44"):
                    ui.select({"": "全部结束状态", **board.end_states}).props(
                        "outlined dense").classes("w-full").bind_value(st, "end_status")
                with ui.row().classes("ml-auto gap-3 no-wrap"):   # one group: they move to the next line together
                    w.btn("重置", lambda: ui.navigate.to(board.url))
                    w.btn("查询", go, "primary")
        try:
            start, end = date.fromisoformat(st["start"]), date.fromisoformat(st["end"])
        except ValueError:
            start = end = None
        res = stats.overall(items(), start, end, st["project"], st["kind"], st["end_status"], board)
        with ui.element("div").classes("wb-figures"):
            kpi("已结束任务", f"{res['count']} 项", board.ended_text)
            kpi("平均总历时", stats.duration_text(res["avg_total_s"]),
                f"总历时中位数 {stats.duration_text(res['median_total_s'])}")
            kpi("任务中断次数", f"{res['interrupts']} 次", f"需人工处理的中断数 {res['human_interrupts']} 次")
            pct = f"{res['interrupted_tasks'] / res['count'] * 100:.1f}%" if res["count"] else "—"
            kpi("发生中断的任务", f"{res['interrupted_tasks']} / {res['count']} 项", f"占当前样本 {pct}")
        if not res["count"]:
            with w.card():
                ui.label("当前筛选范围内没有已结束的任务。").classes("wb-muted")
        with ui.element("div").classes("wb-figure-cols"):
            with w.card("gap-3", style="min-width:0"):
                ui.label("各步骤耗时").classes("wb-h2 text-2xl")
                ui.label("按任务累计每一步，再对有有效记录的任务统计。").classes("wb-muted")
                # scale by the automatic steps: the waits for a person (often hours) would flatten every other bar
                top = max([s["avg_s"] or 0 for s in res["steps"] if s["key"] not in board.waits] + [1])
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
                                bar(s["avg_s"], top, "brown" if s["key"] in board.waits else "blue")
                            with ui.element("td"):
                                ui.label(stats.minutes(s["avg_s"])).classes("font-bold")
                            with ui.element("td"):
                                ui.label(stats.minutes(s["p90_s"]))
                ui.label("P90 为 90% 的有效样本在该值以内。棕色的行是等待人处理的时间，不参与柱条比例。").classes("wb-small")
            with w.card("gap-3", style="min-width:0"):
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
                            with ui.element("td").classes("wb-nowrap"):
                                ui.label(row["label"])
                            with ui.element("td").style("width:55%"):
                                ui.html(f'<div class="wb-bar">{segs}</div>', sanitize=False).classes("w-full")
                            with ui.element("td"):
                                ui.label(str(row["total"])).classes("font-bold")
                        if row["total"]:
                            tr.on("click", lambda _=None, k=row["key"], lbl=row["label"]: drill_dialog(board, res, k, lbl))
                with ui.row().classes("w-full items-center"):
                    ui.label("点击柱条查看相关任务和中断记录。").classes("wb-small grow")
                    w.btn("口径与数据覆盖 ›", lambda: coverage_dialog(board, res), "link")

    def drill_dialog(board: stats.Board, res: dict[str, Any], key: str, title: str) -> None:
        rows = stats.drill(res, key)
        with ui.dialog() as dlg, ui.card().classes("wb-card gap-3").style("max-width:1000px;width:94vw;max-height:88vh;overflow:auto"):
            ui.label(f"{title} · 中断记录（{len(rows)} 次）").classes("wb-h2 text-2xl")
            with ui.element("table").classes("wb-table"):
                with ui.element("tr"):
                    for h in ("任务", "时间", "分类", "原因", "处置"):
                        with ui.element("th"):
                            ui.label(h)
                for r in rows:
                    with ui.element("tr").classes("clickable").on("click", lambda _=None, i=r["id"]: ui.navigate.to(f"{board.item_url}{i}")):
                        with ui.element("td"):
                            ui.label(f"{r['id']} {r['title']}").classes("id")
                        with ui.element("td"):
                            ui.label(wd.short_time(r["time"]))
                        with ui.element("td"):
                            w.chip(r["kind"], KIND_COLOR[r["kind"]])
                        with ui.element("td"):
                            ui.label(r["reason"]).classes("wb-pre")
                        with ui.element("td"):
                            ui.label("、".join(x["action"] for x in r["handlings"]) or "—")
            w.btn("关闭", dlg.close)
        dlg.open()

    def single_stats(board: stats.Board, items: Any, st: dict[str, Any]) -> None:
        res = stats.overall(items(), board=board)
        tasks = {t["id"]: t for t in res["tasks"]}
        options = {t["id"]: f"{t['id']} {t['title']}" for t in sorted(res["tasks"], key=lambda t: t["end"], reverse=True)}
        current = st["task"] if st["task"] in tasks else next(iter(options), "")
        t = tasks.get(current)
        with w.card():
            with ui.row().classes("w-full items-end gap-6 wb-cols"):
                with w.labeled("任务编号或标题", "w-[560px] max-w-full"):
                    sel = ui.select(options, value=current or None, with_input=True).props("outlined dense").classes("w-full")
                if t:
                    ui.label(f"工程 {t['project']} · 结束于 {t['end']:%m-%d %H:%M}").classes("wb-muted text-base")
                with ui.row().classes("ml-auto gap-3 no-wrap"):
                    w.btn("查询", lambda: ui.navigate.to(f"{board.url}?" + urlencode({"tab": "single", "task": sel.value or ""})), "primary")
                    b = w.btn("查看任务详情", lambda: ui.navigate.to(f"{board.item_url}{sel.value}"))
                    if not current:
                        b.disable()
        if not t:
            with w.card():
                ui.label("还没有已结束的任务。").classes("wb-muted")
            return
        steps = t["steps"]
        when = clock(t["created"], t["end"])
        multi = [board.labels[k] for k, v in steps.items() if k not in board.waits and len(v["segments"]) > 1]
        waited = [(k, steps[k]) for k in board.wait_steps if steps[k]["segments"]]
        if len(waited) == 1:
            segs = waited[0][1]["segments"]
            about = f"{when(segs[0]['start'])} 至 {when(segs[-1]['end'])}"
        else:
            about = " · ".join(f"{board.labels[k]} {stats.duration_text(v['seconds'])}" for k, v in waited) or f"没有{board.wait_title}"
        with ui.element("div").classes("wb-figures"):
            kpi("任务总历时", stats.duration_text(t["total_s"]),
                f"{when(t['created'].isoformat())} {board.started} · {when(t['end'].isoformat())} 结束")
            kpi("自动步骤耗时", stats.duration_text(t["auto_s"]), ("含" + "、".join(multi) + "多次执行") if multi else "各步骤均执行一次")
            kpi(board.wait_title, stats.duration_text(sum(v["seconds"] for _, v in waited)), about)
            human = sum(1 for e in t["interruptions"] if stats.needs_person(e))
            kpi("任务中断次数", f"{len(t['interruptions'])} 次", f"需人工处理 {human} 次")
        with ui.element("div").classes("wb-figure-cols"):
            with w.card("gap-3", style="min-width:0"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label("步骤耗时明细").classes("wb-h2 text-2xl grow")
                    w.chip(board.status_label(t["status"]), "green" if t["status"] == "done" else "grey")
                    if t["push_pending"]:
                        w.chip("未推送", "amber")
                ui.label("按工作流顺序展示多次执行的累计耗时；点有多段的步骤查看各段起止时间。").classes("wb-muted")
                top = max([v["seconds"] for k, v in steps.items() if k not in board.waits] + [1])
                per_step = {k: sum(1 for e in t["interruptions"] if e["step"] == k) for k in board.steps}
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for h in ("工作流步骤", "时段数", "累计耗时（分钟）", "", "中断"):
                            with ui.element("th"):
                                ui.label(h)
                    for k in board.steps:
                        v = steps[k]
                        segs = v["segments"]
                        if k in board.optional and not segs:
                            continue
                        tr = ui.element("tr").classes("clickable" if len(segs) > 1 else "")
                        with tr:
                            with ui.element("td").classes("wb-nowrap"):
                                ui.label(board.labels[k]).classes("font-bold" if per_step[k] else "")
                            with ui.element("td"):
                                ui.label(str(len(segs)) if segs else "—")
                            with ui.element("td").style("width:45%"):
                                if k in t["skipped"]:
                                    ui.label("已跳过").classes("wb-muted")
                                elif not segs:
                                    ui.label("未执行").classes("wb-muted")
                                else:
                                    bar(v["seconds"], top, "brown" if k in board.waits else "blue")
                            with ui.element("td"):
                                ui.label(stats.minutes(v["seconds"]) if v["known"] else "—").classes("font-bold")
                            with ui.element("td"):
                                ui.label(str(per_step[k])).style("color:var(--purple)" if per_step[k] else "")
                        if len(segs) > 1:
                            text = f"{board.labels[k]}执行 {len(segs)} 段 · " + " · ".join(
                                f"{when(s['start'])}–{when(s['end'])}（{stats.minutes(s['seconds'])} 分" + (f"，{s['outcome']}）" if s["outcome"] else "）")
                                for s in segs)
                            tr.on("click", lambda _=None, x=text: ui.notify(x, multi_line=True, timeout=12000))
            with w.card("gap-3", style="min-width:0"):
                with ui.row().classes("w-full items-center"):
                    ui.label("中断记录").classes("wb-h2 text-2xl grow")
                    w.chip(f"{len(t['interruptions'])} 次", "purple")
                ui.separator()
                if not t["interruptions"]:
                    ui.label("记录完整，没有中断。").classes("wb-muted")
                for e in t["interruptions"]:
                    with ui.row().classes("w-full no-wrap gap-6 items-start"):
                        ui.label(when(e["time"])).classes("text-primary font-bold text-lg wb-nowrap").style("min-width:56px;flex:none")
                        with ui.column().classes("gap-1"):
                            with ui.row().classes("items-center gap-2"):
                                w.chip(e["kind"], KIND_COLOR[e["kind"]])
                                ui.label(f"{e['step_label']} · {e['reason']}").classes("font-bold")
                            for x in e["handlings"]:
                                ui.label(f"{when(x['time'])} {x['action']}" + (f"：{x['note'][:80]}" if x["note"] else "")
                                         ).classes("wb-muted")
                ui.separator()
                ui.label("其他等待时间").classes("wb-h2 text-xl")
                for key, text in board.idle:
                    with ui.row().classes("w-full"):
                        ui.label(text).classes("wb-muted grow")
                        ui.label(stats.duration_text(t["waits"][key]))
                w.btn("口径与数据覆盖 ›", lambda: coverage_dialog(board, None), "link")
