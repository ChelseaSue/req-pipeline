"""模型设置 (/models, user request 2026-12-27): which agent runs every stage of every kind of task, with which model and
reasoning effort, and bringing the installed CLIs up to the versions inside the VS Code extensions. Rules: models.py and
cli_update.py; this file only draws them."""
from __future__ import annotations

import contextlib
from typing import Any

from orchestrator import cli_update as cu
from orchestrator import code_review
from orchestrator import models as md

AGENTS = ("agent1", "agent2")
REVIEW_HINT = {"dev": "代码评审：写完代码后自动进行，有必须修改的问题就退回编码；最后一列是检查强度。",
               "integrate": "代码评审：代替 SWDD 更新和单元测试，只看合并后代码变了的模块，不能关闭；最后一列是检查强度。"}
LEVEL_HINT = "强度越高，查得越广，不确定的问题也越多，更慢、更费额度。"


def used_models(runs: list[dict[str, Any]], label_of: Any, names: dict[str, str]) -> list[tuple[str, str]]:
    """(stage, Claude Code · Opus 5.6 · high) of each stage's latest run, in the order the stages first ran; stages
    that ran before the model was recorded are left out."""
    out: dict[str, str] = {}
    for r in runs or []:
        text = md.run_text(r, names)
        if text:
            out[str(label_of(r.get("step", "")))] = text
    return list(out.items())


def register_models_page(backend: Any, w: Any) -> None:
    from nicegui import run, ui

    def effort_text(e: str) -> str:
        return "不指定" if e in ("", md.NO_EFFORT) else md.EFFORT_LABEL.get(e, e)

    @ui.page("/models", response_timeout=60)
    async def models_page() -> None:
        cfg = backend.cfg()
        agents = [a for a in AGENTS if isinstance((cfg.get("agents") or {}).get(a), dict)]
        cli = {a: cfg["agents"][a].get("cli", "claude") for a in agents}
        names = backend.agent_names()
        cats: dict[str, md.Catalog] = await run.io_bound(lambda: {a: md.catalog(cfg, a) for a in agents})
        # after the CLIs have answered: the frame's timers would send the page off before it is complete
        top = w.frame("模型设置", "/models")
        saved = cfg["models"]
        st: dict[str, Any] = {"who": {k: md.agent_for(cfg, k) or md.OFF for k in md.STAGES}, "dirty": False,
                              "latest": bool(saved.get("latest")), "latest_saved": bool(saved.get("latest"))}
        st["set"] = {"agents": {a: dict(md.chosen(cfg, "agents", a, cli[a])) for a in agents},
                     "stages": {k: {f: v for f, v in md.chosen(cfg, "stages", k, cli.get(a, "")).items() if f in ("model", "effort")}
                                for k, a in st["who"].items()}}
        st["was"] = dict(st["who"])
        usual = {k: md.agent_for({**cfg, "models": {}}, k) for k in md.STAGES}       # nothing chosen

        def agent_at(group: str, name: str) -> str:
            """The agent a setting is for; of a stage that is not done, the one it would be."""
            who = name if group == "agents" else st["who"][name]
            return usual[name] if who == md.OFF else who

        def settings() -> dict[str, Any]:
            """The page's choices in the form models.save takes; a model chosen for the agent's other CLI stays as it is."""
            out: dict[str, Any] = {"agents": dict(saved.get("agents") or {}), "stages": {}}
            for g, entries in st["set"].items():
                for n, v in entries.items():
                    own, was = cli.get(agent_at(g, n), ""), (saved.get(g) or {}).get(n) or {}
                    if v.get("model") or v.get("effort"):
                        e = {"cli": own, **{k: v[k] for k in ("model", "effort") if v.get(k)}}
                    elif was.get("cli", own) != own and (g == "agents" or st["who"][n] == st["was"][n]):
                        e = {k: was[k] for k in ("cli", "model", "effort") if was.get(k)}
                    else:
                        e = {}
                    if g == "stages" and st["who"][n] != usual[n]:
                        e = {"agent": st["who"][n], **e}
                    out[g].pop(n, None)
                    if e:
                        out[g][n] = e
            return {**out, "latest": st["latest"]}

        def spec(agent: str, key: str | None = None, without: bool = False) -> Any:
            """What would run with the choices on the page; `without`: as if this stage followed the default."""
            from orchestrator.agents import spec_from_config
            s = settings()
            if without:
                (s["stages"] if key else s["agents"]).pop(key or agent, None)
            return spec_from_config({**cfg, "models": s, "catalogs": cats}, agent, key)

        def shown(cat: md.Catalog, model: str | None) -> str:
            m = cat.get(model)
            return "CLI 自己的设置" if not model else m.name if m else md.model_name(model)

        def efforts_of(m: Any, key: str | None) -> list[str]:
            """What the model offers; of a code review the levels /code-review has (its `ultra` is billed separately)."""
            have = m.efforts if m else list(md.EFFORT_LABEL)
            return [e for e in have if e in code_review.LEVELS] if md.is_review(key) else list(have)

        def pick(group: str, name: str, field: str, value: str) -> None:
            if quiet["on"]:
                return
            e, key, agent = st["set"][group][name], name if group == "stages" else None, agent_at(group, name)
            e[field] = value or ""
            if field == "model":                       # an effort the new model does not have cannot stay
                m = cats[agent].get(spec(agent, key).model)
                old = e.get("effort")
                word = "检查强度" if md.is_review(key) else "推理深度"
                if m and not m.efforts:
                    e["effort"] = md.NO_EFFORT
                elif m and old and old not in efforts_of(m, key):
                    e["effort"] = ""
                    if old != md.NO_EFFORT:
                        ui.notify(f"{m.name} 没有{word}「{effort_text(old)}」，已改为「"
                                  f"{effort_text(spec(agent, key).effort or '')}」，请按需重选", type="warning")
            changed()

        cells: dict[tuple[str, str], tuple[Any, Any]] = {}           # (group, name) -> model select, effort select
        quiet = {"on": False}                          # selects being brought up to date, not used by a person

        def options(group: str, name: str) -> list[tuple[dict[str, str], str]]:
            """(options, value) of the model and the effort select of one place now. A stage can follow the default: ""
            is that choice, with what it means. An agent's default has nothing on the page to follow: one never chosen
            shows the value in use (projects.yaml or built in), and stays unsaved until a person picks another."""
            agent = agent_at(group, name)
            cat, e, key = cats[agent], st["set"][group][name], name if group == "stages" else None
            base, now = spec(agent, key, without=True), spec(agent, key)
            m = cat.get(now.model)
            efforts = efforts_of(m, key)
            # an alias (opus) names a model that is listed anyway: shown only where one is already set
            opts = {x.id: x.name + ("（即将停用）" if x.retiring else "") for x in cat.models if not x.alias}
            eopts = {x: effort_text(x) for x in efforts}
            if key:
                opts = {"": f"默认：{shown(cat, base.model)}", **opts}
                eopts = {"": f"默认：{effort_text(base.effort or '')}", **eopts}
                model = (now.model if st["latest"] else e["model"]) if e.get("model") else ""
                effort = (now.effort or md.NO_EFFORT) if e.get("effort") else ""
            else:
                if not base.model:
                    opts = {"": shown(cat, None), **opts}
                model, effort = now.model or "", now.effort or md.NO_EFFORT
            if model not in opts:
                known = cat.get(model)
                opts[model] = known.name if known else f"{md.model_name(model)}（当前 CLI 未列出）"
            if not efforts or effort == md.NO_EFFORT or not (key or base.effort):
                eopts[md.NO_EFFORT] = "不指定"
            if effort not in eopts:
                eopts[effort] = f"{effort_text(effort)}（该型号不支持）"
            if md.is_review(key):
                if eopts.get(md.NO_EFFORT):              # the command still takes a level
                    eopts[md.NO_EFFORT] = f"{effort_text(code_review.DEFAULT_LEVEL)}（该型号固定）"
                eopts = {k: f"强度{t}" if t.startswith("默认") else f"强度：{t}" for k, t in eopts.items()}
            return [(opts, model), (eopts, effort)]

        def enable(name: str, sm: Any, se: Any) -> None:
            on = st["who"].get(name) != md.OFF
            sm.set_enabled(on and not st["latest"])
            se.set_enabled(on)

        def run_by(name: str, who: str) -> None:
            """Another agent for this stage: the model chosen for the one before does not go with it."""
            if quiet["on"]:
                return
            st["who"][name], st["set"]["stages"][name] = who, {}
            changed()

        whos: dict[str, Any] = {}                      # stage -> its agent select

        def agent_select(name: str) -> None:
            opts = {a: f"{a} · {names.get(a, a)}" for a in agents}
            if name in md.CAN_SKIP:
                opts[md.OFF] = "不评审"
            whos[name] = ui.select(opts, value=st["who"][name], on_change=lambda ev: run_by(name, ev.value)
                                   ).props("outlined dense options-dense")

        def selects(group: str, name: str, cell: Any) -> None:
            """Model and effort of one place (an agent's default, or a stage), each in its own `cell`."""
            made = []
            for field, (opts, value) in zip(("model", "effort"), options(group, name)):
                with cell():
                    made.append(ui.select(opts, value=value, on_change=lambda ev, f=field: pick(group, name, f, ev.value)
                                          ).props("outlined dense options-dense"))
            cells[group, name] = (made[0], made[1])
            enable(name, *made)
            grey(group, name)

        def grey(group: str, name: str) -> None:
            """A stage that follows the default is drawn lighter than one with its own choice."""
            if group == "agents":
                return
            for field, sel in zip(("model", "effort"), cells[group, name]):
                sel.classes(remove="wb-unset") if st["set"][group][name].get(field) else sel.classes(add="wb-unset")

        def changed(dirty: bool = True) -> None:
            """Bring every select up to date where it is: a default shows in all the stages that follow it. The page is
            not redrawn, it would jump away from the row just changed."""
            quiet["on"] = True
            try:
                for (group, name), (sm, se) in cells.items():
                    for sel, (opts, value) in zip((sm, se), options(group, name)):
                        if sel.options != opts or sel.value != value:
                            sel.set_options(opts, value=value)
                    enable(name, sm, se)
                    grey(group, name)
            finally:
                quiet["on"] = False
            st["dirty"] = st["dirty"] or dirty
            hints.refresh()
            pairs.refresh()
            foot.refresh()

        # ---------------------------------------------------------- the CLIs
        @ui.refreshable
        def clis() -> None:
            busy = backend.upgrade_running()
            for a in agents:
                c = cli[a]
                if a != next(x for x in agents if cli[x] == c):
                    continue                            # both agents on one CLI: one row
                cat, status, up = cats[a], backend.cli_status.get(c), backend.upgrades.get(c)
                with ui.element("div").classes("w-full").style("border-top:1px solid var(--line);padding-top:14px"):
                    with ui.row().classes("w-full items-center gap-4 no-wrap wb-actions"):
                        with ui.column().classes("gap-0 grow min-w-0"):
                            who = " / ".join(x for x in agents if cli[x] == c)
                            ui.label(f"{cu.NAMES.get(c, c)}（{who}）").classes("font-bold")
                            ui.label(f"当前版本 {cat.version or '未知'}" + (f" · {status.path}" if status and status.path else "")
                                     ).classes("wb-small")
                            if status and status.text:
                                ui.label(status.text).classes("wb-small" + (" wb-warn" if status.state != "current" else ""))
                            if cat.error:
                                ui.label(cat.error).classes("wb-small wb-warn")
                        if status and status.state == "newer":
                            w.chip("有新版本", "amber")
                        elif status and status.state == "current":
                            w.chip("已是最新", "green")
                        if up and up.running:
                            if up.can_cancel:
                                w.btn("取消", lambda _=None, u=up: (u.cancel(), clis.refresh()))
                        elif status:
                            if status.state == "newer":
                                b = w.btn("升级", lambda _=None, c=c, s=status: ask_upgrade(c, s), "primary", icon="upgrade")
                                b.set_enabled(not busy)
                            if status.previous and cu.version_key(status.previous) < cu.version_key(status.installed):
                                b = w.btn(f"退回 {status.previous}", lambda _=None, c=c, s=status: ask_back(c, s))
                                b.set_enabled(not busy)
                    if up:
                        progress(up)

        def progress(up: Any) -> None:
            if up.running:
                mb = f"{up.done_bytes / 1e6:.0f} / {up.total_bytes / 1e6:.0f} MB · {up.fraction:.0%}" if up.phase == "copy" else ""
                with ui.column().classes("w-full gap-1 mt-2"):
                    ui.linear_progress(up.fraction if up.phase == "copy" else 1.0, show_value=False).props(
                        "rounded size=8px" + ("" if up.phase == "copy" else " indeterminate"))
                    ui.label(" · ".join(x for x in (cu.PHASES[up.phase], mb) if x)).classes("wb-small")
            elif up.phase == "failed":
                w.banner("升级没有完成，现有的程序没有变" if not up.back else "没有退回", up.error, "red")
            elif up.message:
                ui.label(up.message).classes("wb-small")

        def ask_upgrade(c: str, s: Any) -> None:
            w.confirm_dialog(f"升级 {cu.NAMES[c]}", [
                f"{s.installed or '现有的不能运行'} → {s.available}",
                f"把 VS Code 扩展里的程序复制到 {s.path}，工作台和终端都用新版，环境变量不用改。\n"
                "有任务在跑时先复制，等当前步骤结束再替换；终端里开着的会话继续用旧版，下次启动是新版。\n"
                "旧版保留一份，可以退回。"], "升级", lambda: begin(c, False))

        def ask_back(c: str, s: Any) -> None:
            w.confirm_dialog(f"退回 {cu.NAMES[c]} {s.previous}", [f"{s.installed} → {s.previous}",
                             "只有新版支持的型号会用不了，请同时检查下面的模型设置。"], "退回", lambda: begin(c, True))

        def begin(c: str, back: bool) -> None:
            said = backend.start_upgrade(c, back)
            if said:
                ui.notify(said, type="warning", multi_line=True)
            watched["on"] = True
            clis.refresh()

        async def detect() -> None:
            check_btn.props("loading")
            await run.io_bound(backend.check_clis)
            check_btn.props(remove="loading")
            clis.refresh()

        watched = {"on": backend.upgrade_running()}

        async def watch() -> None:
            """While an upgrade runs: its progress; when it ends: the new CLI's models."""
            if not watched["on"]:
                return
            clis.refresh()
            if not backend.upgrade_running():
                watched["on"] = False
                cats.update(await run.io_bound(lambda: {a: md.catalog(cfg, a) for a in agents}))
                await run.io_bound(backend.check_clis)
                clis.refresh()
                changed(dirty=False)

        # ---------------------------------------------------------- models
        @ui.refreshable
        def hints() -> None:
            for h in md.newer_models({**cfg, "models": settings()}, cats):
                where = [f"{h.agent} 的默认设置" if x.startswith("agents.") else
                         f"{md.BOARDS[x.split('.')[1]][0]} · {md.STAGES[x.split('.', 1)[1]].label}" for x in h.where]
                title = (f"{md.model_name(h.old)} 即将停用" if h.why == "retiring" else f"{md.model_name(h.old)} 有新版本")
                with w.banner(f"{title}：{md.model_name(h.new)}", "用到的地方：" + "、".join(where)):
                    w.btn("换成新版", lambda _=None, h=h, x=where: w.confirm_dialog(
                        f"{md.model_name(h.old)} → {md.model_name(h.new)}",
                        ["会改下面这些设置，保存后生效：", "\n".join(f"· {i}" for i in x)], "换成新版", lambda: swap_model(h)))

        @ui.refreshable
        def pairs() -> None:
            """Why it cannot be saved now, seen before 保存设置 is pressed."""
            if len(agents) > 1:
                for p in md.same_agent(settings()):
                    ui.label(f"{md.pair_text(p)}，否则不能保存。").classes("wb-small wb-warn")

        def adopt(new: dict[str, Any]) -> None:
            for g in ("agents", "stages"):
                for n in st["set"][g]:
                    e = new[g].get(n) or {}
                    if e.get("cli") == cli.get(agent_at(g, n)):
                        st["set"][g][n] = {k: e[k] for k in ("model", "effort") if e.get(k)}
            changed()

        def swap_model(h: Any) -> None:
            adopt(md.replace_model(settings(), cli[h.agent], h, cats))

        def follow(on: bool) -> None:
            """始终选择最新 ticked or unticked. Unticked after it was in use: the models stay what they had become."""
            if quiet["on"]:
                return
            kept = md.stop_following(settings(), cfg, cats) if not on and st["latest_saved"] else None
            st["latest"] = on
            adopt(kept) if kept else changed()

        latest_box: list[Any] = []

        def choices() -> None:
            hints()
            with w.card("gap-4"):
                with w.section("默认设置", "没有单独设置的阶段用这里的值", first=True):
                    latest_box.append(ui.checkbox("始终选择最新", value=st["latest"], on_change=lambda ev: follow(bool(ev.value))))
                    ui.label("勾选后，这个页面上的型号都自动用同系列里最新的一版（如 Opus 用最新的 Opus），升级 CLI 后自动跟着换，"
                             "不能手动改；推理深度可以改。").classes("wb-small")
                    with ui.element("div").classes("w-full wb-fields").style(
                            "grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))"):
                        for a in agents:
                            with w.labeled(f"{a} · {names.get(a, a)}"), ui.element("div").classes("wb-mset-pick"):
                                selects("agents", a, contextlib.nullcontext)
            for board, (title, table) in md.BOARDS.items():
                with w.card("gap-3"):
                    ui.label(title).classes("wb-h2")
                    with ui.element("table").classes("wb-table wb-mset"):
                        with ui.element("tr"):
                            for text in ("阶段", "执行 agent", "型号", "推理深度"):
                                with ui.element("th"):
                                    ui.label(text)
                        for stage in table:
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(stage.label).classes("font-bold")
                                with ui.element("td"):
                                    agent_select(stage.key)
                                selects("stages", stage.key, lambda: ui.element("td"))
                    if board == "dev":
                        pairs()
                    if board in REVIEW_HINT:
                        ui.label(REVIEW_HINT[board] + LEVEL_HINT).classes("wb-small")

        def save() -> None:
            new = settings()
            bad = md.problems(new, cfg, cats)
            if bad:
                ui.notify("不能保存：\n" + "\n".join(bad), type="warning", multi_line=True, timeout=12000)
                return
            md.save(backend.home, new)
            st["dirty"], st["latest_saved"] = False, st["latest"]
            ui.notify("已保存。正在执行的步骤不变，从下一步起按新设置", type="positive")
            foot.refresh()

        def reset() -> None:
            for g in ("agents", "stages"):
                for n in st["set"][g]:
                    st["set"][g][n] = {}
            st["latest"], quiet["on"] = False, True          # the box is brought up to date, not used by a person
            latest_box[0].value = False
            for n, sel in whos.items():
                st["who"][n] = sel.value = usual[n]
            changed()

        @ui.refreshable
        def foot() -> None:
            """In the top bar, in view however far the page is scrolled (user request 2026-12-27)."""
            with ui.row().classes("items-center no-wrap gap-3"):
                if st["dirty"]:
                    ui.label("有未保存的修改").classes("wb-small wb-warn wb-nowrap")
                w.btn("恢复默认", lambda: w.confirm_dialog(
                    "恢复默认", ["清除这个页面上的全部选择", "改用 projects.yaml 里 agents 的设置和内置默认；保存后生效。"], "恢复默认", reset))
                b = w.btn("保存设置", save, "primary")
                b.set_enabled(st["dirty"])

        with w.page():
            with w.card("gap-3"):
                with ui.row().classes("w-full items-center gap-4 no-wrap"):
                    with ui.column().classes("gap-0 grow min-w-0"):
                        ui.label("命令行程序（CLI）").classes("wb-h2")
                        ui.label("可选的型号由 CLI 的版本决定。先在 VS Code 里更新 Claude Code / Codex 扩展，再从这里把扩展里的新版复制到本机安装的位置。"
                                 ).classes("wb-small")
                    check_btn = w.btn("检测新版本", detect, icon="search").classes("wb-nowrap").style("flex:none")
                clis()
            choices()
        with top:
            foot()
        ui.timer(0.7, watch)
