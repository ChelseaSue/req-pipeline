"""验证板块 pages (UI v5 pages 29-37, user request 2026-12-19): 新建验证 with three tabs in the sticky bar —
软件单元测试 (swuv), 软件集成测试 (swit), 软件合格性测试 (a placeholder) — each configured and queued with one 提交并入队;
the task page (progress, per-module results / the integration test report, failure). The task list is the shared
任务列表 (/verify leads there, filtered to this board).

The building blocks (frame, card, btn, ...) come from web_pages.register_pages, passed in as `w`."""
from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from orchestrator import folder_picker, projects
from orchestrator import verify as vz
from orchestrator import quota
from orchestrator.agents import reason_short
from orchestrator.design import ActionError
from orchestrator.web_design import CANCEL_TEXT, hm, open_folder, push_text, work_info, work_open_button

SOURCE_TONE = {"脚本匹配": "green", "手动选择": "blue", "上次使用": "blue", "不在范围": "grey"}


def progress_text(t: dict[str, Any]) -> str:
    """The 任务列表 note of a verification task."""
    s, res = t["status"], t.get("results") or {}
    if s == "draft":
        probs = vz.problems_before_start(t)
        return f"{len(probs)} 项待处理" if probs else "已配置，未提交"
    if s == "queued":
        return "等待处理位置"
    if s == "gen_ut":
        mods = vz.module_list(t)
        return f"模块 {min(len(res.get('modules') or {}) + 1, len(mods))}/{len(mods)} 测试中"
    if s == "gen_it":
        return vz.MODE_TEXT.get(_mode(t), "").split("（")[0] + "执行中"
    if s == "export":
        return "核验结果"
    if s == "done":
        return res.get("verdict", "")
    if s == "failed":
        return reason_short(t.get("fail_reason") or "", 24)
    if s == "paused":
        return quota.when(t.get("pause") or {})
    return ""


def _mode(t: dict[str, Any]) -> str:
    return "regression" if (t.get("regression") or {}).get("on") else (t.get("settings") or {}).get("mode") or "full"


def open_file(path: str) -> None:
    """Open a report or a deliverable with its program (the workbench runs on the user's own computer)."""
    try:
        os.startfile(path)        # type: ignore[attr-defined]
    except (OSError, AttributeError):
        open_folder(path)


def tool_problems(kind: str) -> list[str]:
    """Missing tools a test run needs (Ceedling with Ruby, gcc, gcovr, cppcheck)."""
    need = {"ceedling": "Ceedling（gem install ceedling）", "ruby": "Ruby", "gcc": "gcc（MinGW-w64）",
            "gcovr": "gcovr（pip install gcovr）"}
    if kind == "ut":
        need["cppcheck"] = "cppcheck（MISRA 静态检查）"
    return [text for exe, text in need.items() if not shutil.which(exe)]


def register_verify_pages(backend: Any, w: Any) -> None:
    from nicegui import run, ui

    def store() -> vz.VerifyStore:
        return backend.verify_store()

    def flow() -> vz.VerifyFlow:
        return backend.verify_flow()

    @ui.page("/verify")
    def verify_list() -> Any:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/?board=verify")

    @ui.page("/verify/new")
    def verify_new() -> Any:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/verify/new/ut")

    # ================================================================== one tab: configure, submit
    @ui.page("/verify/new/{kind}")
    def verify_config(kind: str, edit: int = 0) -> None:
        base = None
        fid = ui.context.client.request.query_params.get("from", "")
        if fid:
            try:
                base = store().load(fid)
            except KeyError:
                base = None
        if kind not in vz.KIND_TITLE or (base and base["kind"] != kind):
            ui.navigate.to("/verify/new")
            return
        w.frame(vz.KIND_TITLE[kind], "/verify/new")
        editing = base if (base and edit and base["status"] in ("draft", "failed", "paused", "cancelled")) else None
        # the task's project (user request 2026-12-23): its 项目信息 gives the root, the SAD, the SWDD folder and the
        # output folder, read-only here; an older task made for any folder is matched to a project by its root
        own_project = (base or {}).get("project") or (backend.project_by_repo(base["root"]) if base and base.get("root")
                                                       else "") or ""
        filled = w.kept({x: base.get(x) for x in ("title", "inputs", "settings", "regression")} if base else None)
        pname = w.page_project(filled.project or own_project)
        cur = backend.cfg()["projects"].get(pname or "") or {}
        root0 = Path(cur["repo"]).as_posix() if cur.get("repo") else ""
        st: dict[str, Any] = {
            "root": root0, "title": base["title"] if base else "", "out": vz.out_dir(base) if base else "",
            "inputs": projects.page_inputs(base, backend.cfg()["projects"].get(own_project)),
            "settings": dict(base.get("settings") or {}) if base else {},
            "regression": dict(base.get("regression") or {}) if base else {},
            "scan": {}, "busy": False, "error": "", "auto": {"title": "", "out": ""}, "mode_why": "",
            "scanned": False}
        old = (filled.take(pname or "", cur) or {}).get("st")
        if old:                                           # 返回: as it was left; what 项目信息 gives is read again below
            old.pop("swdd_base", None)
            st = {**old, "root": root0, "busy": False, "comp_busy": False}
            found = st["inputs"].get("swdd") or {}        # a SWDD made meanwhile (去生成) is looked for again
            for name in [n for n, x in found.items() if not x.get("path")]:
                del found[name]
        filled.hold(st=st)
        h = backend.home
        if kind == "ut":
            st["settings"] = {"asil": "QM", "statement": 100, "branch": 100, "deliverables": True, **st["settings"]}
        elif kind == "it":
            people = (vz.remembered(h, "people", {}) or {}).get(vz.root_key(root0), {})
            st["settings"] = {"language": vz.remembered(h, "it_language", "zh"), "version": "", "doc_version": "V0.1",
                              "people": people,
                              **st["settings"]}
            st["mode_why"] = st["mode_why"] or st["settings"].get("mode_why", "")
        if kind in ("ut", "it"):
            st["settings"]["ids"] = projects.id_scheme(cur)   # the ID rule of the task's project (项目信息 page)
            bound = vz.bind_project({"kind": kind, "inputs": st["inputs"]}, cur)
            st["out"], st["inputs"] = bound.get("out_dir", ""), bound["inputs"]
        submit_text = "保存并入队" if editing else "提交并入队"
        sending: dict[str, Any] = {}                      # 提交并入队 runs once (w.submit_button)
        skill = vz.KIND_SKILL.get(kind, "")

        # ---------------------------------------------------------- the task as configured so far
        def draft() -> dict[str, Any]:
            return {"kind": kind, "root": st["root"], "out_dir": st["out"], "inputs": st["inputs"],
                    "settings": st["settings"], "regression": st["regression"]}

        def problems() -> list[str]:
            if kind == "qt":
                return ["软件合格性测试功能建设中"]
            out = [] if st["root"] and Path(st["root"]).is_dir() else ["请先在「项目信息」登记工程，并在「所属工程」里选它"]
            if kind == "it" and not row("sad").get("paths"):
                out.append("项目信息里没有登记软件架构设计：请先到「项目信息」登记")
            if kind == "it" and not projects.doc_version(st["settings"].get("doc_version", "V0.1")):
                out.append("文档版本要写成 V0.1 这样的格式（草稿用 0.Y，正式发布用 X.Y）")
            if not projects.id_ready({"ids": st["settings"].get("ids")}):
                out.append("所属工程还没有设置 ID 规则：请先到「项目信息」填写产品英文名缩写和平台/客户+项目名称")
            return out + vz.problems_before_start(draft())

        def row(key: str) -> dict[str, Any]:
            return st["inputs"].setdefault(key, {"paths": [], "candidates": [], "source": ""})

        def set_found(key: str, cands: list[str], last_source: str = "脚本匹配") -> None:
            """A scan's candidates for one input; a hand-picked file stays (rule: a rescan keeps manual choices)."""
            r = row(key)
            r["candidates"] = cands
            if r.get("source") == "手动选择" and r.get("paths"):
                return
            r["paths"], r["source"] = (cands[:1], last_source) if len(cands) == 1 else ([], "")

        # ---------------------------------------------------------- scanning
        async def do_scan() -> None:
            if not st["root"]:
                ui.notify("先在「项目信息」登记工程", type="warning")
                return
            st["busy"] = True
            body.refresh()
            project = cur
            if kind == "ut":
                res = await run.io_bound(vz.scan_ut, h, st["root"], project)
                apply_ut(res)
            else:
                res = await run.io_bound(vz.scan_it, h, st["root"], project)
                st["scan"] = res
                vz.bind_project({"kind": kind, "inputs": st["inputs"]}, cur)      # the SAD: 项目信息's
                set_found("templates_dir", res["templates_dir"],
                          "上次使用" if res["templates_dir"] and not str(res["templates_dir"][0]).startswith(st["root"])
                          else "脚本匹配")
                r = row("map")
                r["candidates"] = res["map"]
                if people_root() and not any((st["settings"].get("people") or {}).values()):
                    st["settings"]["people"] = people_root()
                await refresh_components()
            st["busy"], st["error"], st["scanned"] = False, res.get("error", ""), True
            title = f"{pname or Path(st['root']).name}{vz.KIND_TITLE[kind]}"
            if not (title_in.value or "").strip() or title_in.value == st["auto"]["title"]:
                title_in.value = st["title"] = st["auto"]["title"] = title
            if kind == "it" and st["regression"].get("on") and not st["regression"].get("previous"):
                fill_previous()
            body.refresh()

        def apply_ut(res: dict[str, Any]) -> None:
            mods = row("modules")
            mods["candidates"], st["vendor"] = res["modules"], res.get("vendor") or {}
            if not (mods.get("source") == "手动选择"):
                mods["paths"] = res["modules"][:1] if len(res["modules"]) == 1 else [p for p in mods.get("paths") or []
                                                                                    if p in res["modules"]]
            sw = st["inputs"].setdefault("swdd", {})
            for name, cands in res["swdd"].items():
                prev = sw.get(name) or {}
                if prev.get("source") == "手动选择" and prev.get("path"):
                    sw[name] = {**prev, "candidates": cands}
                else:
                    sw[name] = {"path": cands[0] if len(cands) == 1 else "", "candidates": cands,
                                "source": "脚本匹配" if len(cands) == 1 else ""}
            for key in vz.UT_TEMPLATES:
                cands = res["templates"].get(key) or []
                set_found(f"tpl_{key}", cands, "上次使用" if cands and not cands[0].startswith(st["root"]) else "脚本匹配")
            set_found("strategy", res["strategy"])

        def people_root() -> dict[str, str]:
            return (vz.remembered(h, "people", {}) or {}).get(vz.root_key(st["root"]), {})

        async def refresh_components() -> None:
            """The SAD's components by swit's ingest, matched to the module folders; and the mode."""
            sad = next(iter(row("sad").get("paths") or []), "")
            if not sad:
                st["inputs"]["components"], st["comp_error"] = [], ""
                return
            st["comp_busy"] = True
            comps_view.refresh()
            model = await run.io_bound(vz.sad_model, h, sad)
            scan = st["scan"] or {}
            st["inputs"]["components"] = vz.match_components(model["components"], scan.get("modules") or [],
                                                             st["inputs"].get("components"), sad, scan.get("vendor"))
            st["comp_error"], st["comp_busy"] = model.get("error", ""), False
            mode, why = await run.io_bound(vz.detect_mode, st["out"] or vz.default_out(st["root"], "it"), sad,
                                           model.get("model"))
            st["settings"]["mode"], st["mode_why"] = mode, why
            st["settings"]["mode_why"] = why

        def fill_previous() -> None:
            rec, head = vz.previous_records(store(), st["root"])
            if rec:
                st["regression"]["previous"] = rec
                st["regression"].setdefault("range", f"{head}..HEAD" if head else "")

        # ---------------------------------------------------------- choosing files
        async def pick_into(key: str, title: str, folder: bool = False, types: tuple = ()) -> None:
            start = next(iter(row(key).get("paths") or []), "") or st["root"] or None
            if folder:
                chosen = await w.native_pick(folder_picker.pick_folder, title, start)
            else:
                chosen = await w.native_pick(folder_picker.pick_file, title, start, types + (("所有文件", "*.*"),))
            if not chosen:
                return
            r = row(key)
            r["paths"], r["source"] = [Path(chosen).as_posix()], "手动选择"
            if key == "sad":
                st["inputs"]["components"] = []
                await refresh_components()
            body.refresh()

        async def add_module() -> None:
            chosen = await w.native_pick(folder_picker.pick_folder, "添加模块目录", st["root"] or None)
            if not chosen:
                return
            p = Path(chosen).as_posix()
            mods = row("modules")
            mods["candidates"] = list(dict.fromkeys((mods.get("candidates") or []) + [p]))
            mods["paths"], mods["source"] = list(dict.fromkeys((mods.get("paths") or []) + [p])), "手动选择"
            body.refresh()

        def swdd_folder() -> str:
            if "swdd_base" not in st:
                st["swdd_base"] = vz.swdd_base(cur)
            return st["swdd_base"]

        def swdd_of(name: str) -> dict[str, Any]:
            """The SWDD of a module; looked for when the scan has not (a folder added by hand)."""
            known = st["inputs"].setdefault("swdd", {})
            if name not in known:
                cands = vz.find_swdd(st["root"], name, cur, swdd_folder())
                one = len(cands) == 1
                known[name] = {"path": cands[0] if one else "", "candidates": cands, "source": "脚本匹配" if one else ""}
            return known[name]

        async def pick_swdd(name: str) -> None:
            """The SWDD of one module by hand: none found, or not the right one (user request 2026-12-31)."""
            now, base_ = swdd_of(name).get("path") or "", swdd_folder()
            start = now or (str(Path(base_) / name) if base_ and Path(base_).is_dir() else st["root"]) or None
            chosen = await w.native_pick(folder_picker.pick_file, f"选择模块 {name} 的详细设计", start,
                                         (("Markdown", "*.md"),))
            if not chosen:
                return
            why = vz.swdd_unusable(chosen)
            if why:
                ui.notify(why, type="warning", multi_line=True)
                return
            swdd_of(name).update(path=Path(chosen).as_posix(), source="手动选择")
            module_table.refresh()
            actions.refresh()

        def set_modules(paths: list[str]) -> None:
            """The modules chosen in the multiple choice; only the table is redrawn, so its menu stays open."""
            mods = row("modules")
            mods["paths"], mods["source"] = paths, "手动选择"
            module_table.refresh()
            module_state.refresh()
            actions.refresh()

        def drop_modules(paths: list[str]) -> None:
            mods = row("modules")
            mods["paths"], mods["source"] = [p for p in mods.get("paths") or [] if p not in paths], "手动选择"
            body.refresh()                                # the choice box shows the ticks: drawn again too

        async def pick_component_dir(short: str, add: bool = False) -> None:
            chosen = await w.native_pick(folder_picker.pick_folder, f"选择组件 {short} 的源码目录", st["root"] or None)
            if chosen:
                for c in st["inputs"].get("components") or []:
                    if c["short"] == short:
                        vz.choose_dir(c, chosen, add)
                comps_view.refresh()
                actions.refresh()

        def set_out_of_scope(short: str, on: bool) -> None:
            for c in st["inputs"].get("components") or []:
                if c["short"] == short:
                    vz.set_scope(c, not on)
            comps_view.refresh()
            actions.refresh()

        def rel(p: str) -> str:
            try:
                return Path(p).relative_to(Path(st["root"])).as_posix() if st["root"] else p
            except ValueError:
                return p

        # ---------------------------------------------------------- submit
        async def submit() -> bool:
            root = st["root"]
            st["title"] = (title_in.value or "").strip()
            probs = problems()
            if probs:
                ui.notify("；".join(probs), type="warning", multi_line=True)
                actions.refresh()
                return False
            stale = await run.io_bound(projects.uncommitted_inputs, st["inputs"], cur)
            if stale and not await w.ask_uncommitted(stale, cur.get("target_branch") or ""):
                return False
            if kind == "ut":
                vz.remember(h, "ut_templates", {k: next(iter(row(f"tpl_{k}").get("paths") or []), "")
                                                for k in vz.UT_TEMPLATES})
            else:
                vz.remember(h, "it_templates_dir", next(iter(row("templates_dir").get("paths") or []), ""))
                vz.remember(h, "it_language", st["settings"].get("language", "zh"))
                people = vz.remembered(h, "people", {}) or {}
                people[vz.root_key(st["root"])] = st["settings"].get("people") or {}
                vz.remember(h, "people", people)
            fields = dict(title=st["title"] or Path(root).name, root=st["root"], out_dir=st["out"], inputs=st["inputs"],
                          settings=st["settings"], regression=st["regression"], project=pname or "")
            if editing:
                t = flow().update_draft(editing["id"], **fields)
            else:
                t = store().create(kind=kind, **{**fields, "title": st["title"]})
            filled.done()
            try:
                flow().submit(t["id"])
            except ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                ui.navigate.to(f"/verify/new/{kind}?from={t['id']}&edit=1")
                return True
            ui.notify(f"{t['id']} 已提交，开始排队；" + backend._kick(backend.home), type="positive", multi_line=True)
            ui.navigate.to(f"/verify/{t['id']}")
            return True

        @ui.refreshable
        def actions() -> None:
            probs = problems()
            tip = "\n".join(f"· {p}" for p in probs)
            with ui.row().classes("items-center gap-3 no-wrap"):
                if probs and kind != "qt":
                    with ui.label(f"还有 {len(probs)} 项待处理").classes("wb-small wb-warn wb-nowrap"):
                        ui.tooltip(tip).classes("wb-pre text-sm")
                with ui.element("div"):
                    w.submit_button(submit_text, submit, sending, not probs)
                    if probs:
                        ui.tooltip(tip).classes("wb-pre text-sm")

        # ---------------------------------------------------------- pieces of the page
        def file_row(key: str, label: str, *, required: bool, folder: bool = False, types: tuple = (),
                     missing: str = "未找到", hint: str = "") -> None:
            r = st["inputs"].get(key) or {}
            paths, cands = r.get("paths") or [], r.get("candidates") or []

            async def chose(e: Any) -> None:
                rr = row(key)
                rr["paths"], rr["source"] = ([e.value] if e.value else []), ("脚本匹配" if e.value else "")
                body.refresh()
            if paths:
                src_ = r.get("source") or "手动选择"
                summary, state = (lambda: w.file_text(rel(paths[0]), paths[0])), (src_, SOURCE_TONE.get(src_, "blue"))
            elif len(cands) > 1:
                summary = lambda: ui.select({"": f"{len(cands)} 个候选，请选择", **{c: rel(c) for c in cands}}, value="",
                                            on_change=chose).props("outlined dense").classes("w-full")
                state = ("待选择", "amber") if required else ("多个候选", "grey")
            else:
                summary, state = missing, ("缺少必需", "red") if required else ("可选", "grey")
            actions = [("选择目录" if folder else ("替换所有" if paths else "选择文件"),
                        lambda _=None: pick_into(key, f"选择{label}", folder, types))]
            if paths and not required:
                actions.append(("不用", lambda _=None: (row(key).update(paths=[], source=""), body.refresh())))
            w.item(label, required=required, summary=summary, chip_=state, actions=actions, hint=hint,
                   todo=required and not paths)

        def project_row(key: str, label: str, hint: str = "") -> None:
            """An input taken from 项目信息 (the registered SAD): shown, changed only there (user request 2026-12-23)."""
            paths = row(key).get("paths") or []
            w.item(label, required=True, hint=hint, todo=not paths,
                   summary=(lambda: w.file_text(rel(paths[0]), paths[0])) if paths else "项目信息里没有登记",
                   chip_=("项目信息", "blue") if paths else ("缺少必需", "red"),
                   actions=[("在项目信息里修改" if paths else "去项目信息登记", lambda _=None: ui.navigate.to("/project"))])

        def template_choices() -> None:
            """Several templates of one kind in the SWE.5 folder (two versions side by side): a person picks the one
            swit uses (templates are recognised by name; no guessing between versions, user 2026-12-20)."""
            folder = next(iter(row("templates_dir").get("paths") or []), "")
            chosen = st["inputs"].setdefault("template_files", {})
            for key, files in vz.it_templates(folder).items():
                if len(files) < 2:
                    continue
                def pick(e: Any, k: str = key) -> None:
                    if e.value:
                        chosen[k] = e.value
                    else:
                        chosen.pop(k, None)
                    body.refresh()
                now = chosen.get(key) if chosen.get(key) in files else ""

                def choose(files: list[str] = files, now: str = now, pick: Any = pick) -> None:
                    ui.select({"": f"{len(files)} 份，请选择", **{f: Path(f).name for f in files}}, value=now, on_change=pick
                              ).props("outlined dense").classes("w-full")
                w.item(f"{vz.IT_DOC[key]}模板", summary=choose, hint="模板目录里同一类模板有多份", todo=not now,
                       chip_=("手动选择", "blue") if now else ("待选择", "amber"))

        def table(headers: tuple[str, ...]) -> Any:
            wrap = ui.element("div").classes("w-full overflow-auto")
            with wrap:
                t = ui.element("table").classes("wb-table")
                with t:
                    with ui.element("tr"):
                        for x in headers:
                            with ui.element("th"):
                                ui.label(x)
            return t

        @contextmanager
        def scan_step(title: str, help_: str):
            """The card of the inputs, with the scan button in its title row."""
            with w.step(title, help=help_) as part:
                with part.head:
                    w.btn("脚本扫描目录", do_scan, icon="search")   # the submit is at the bottom right only (user 2026-12-20)
                yield part

        @ui.refreshable
        def module_state() -> None:
            mods = row("modules")
            n = len(mods.get("paths") or [])
            w.chip(*((f"已选 {n} 个", "blue") if n else ("待选择", "amber") if mods.get("candidates") else ("缺少必需", "red")))

        @ui.refreshable
        def module_table() -> None:
            """The chosen modules, one row each (user request 2026-12-31: not every folder of the project)."""
            chosen = row("modules").get("paths") or []
            if not chosen:
                ui.label("在上面选择模块后，这里列出每个模块的详细设计").classes("wb-empty")
                return
            with table(("模块", "源码目录", "SWDD", "状态", "操作")):
                for p in chosen:
                    name = Path(p).name
                    sw = swdd_of(name)
                    with ui.element("tr"):
                        with ui.element("td"):
                            ui.label(name).classes("font-bold wb-nowrap")
                        with ui.element("td"):
                            ui.label(rel(p)).classes("wb-small").tooltip(p)
                        with ui.element("td"):
                            if sw.get("path"):
                                w.file_text(rel(sw["path"]), sw["path"])
                            elif len(sw.get("candidates") or []) > 1:
                                ui.select({"": f"{len(sw['candidates'])} 份，请选择", **{c: rel(c) for c in sw["candidates"]}},
                                          value="", on_change=lambda e, n=name: (
                                              st["inputs"]["swdd"][n].update(path=e.value or "", source="手动选择"),
                                              module_table.refresh(), actions.refresh())
                                          ).props("outlined dense").classes("w-full")
                            else:
                                ui.label("项目信息的软件详细设计目录里没有").classes("wb-muted")
                        with ui.element("td"):
                            if sw.get("path"):
                                w.chip(sw.get("source") or "手动选择", SOURCE_TONE.get(sw.get("source"), "blue"))
                            else:
                                w.chip("缺少详设", "red")
                        with ui.element("td"):
                            with ui.row().classes("gap-3 no-wrap wb-actions"):
                                w.btn("选择详设", lambda _=None, n=name: pick_swdd(n), "link")
                                if not sw.get("path"):
                                    w.btn("去生成", lambda: ui.navigate.to("/design/new/swdd"), "link")
                                w.btn("移除", lambda _=None, q=p: drop_modules([q]), "link")

        def ut_body() -> None:
            mods = row("modules")
            chosen = list(mods.get("paths") or [])
            with scan_step("模块与详细设计", "SWDD 取自项目信息的软件详细设计目录（" + (rel(swdd_folder()) if cur else "未设置")
                           + "/<模块>/），没有找到或找到的不对时点「选择详设」自己选，还没有的先到「设计 → 软件详细设计」生成；每个模块单独跑一次 agent"):
                with ui.element("div").classes("wb-items"):
                    vendor = st.get("vendor") or {}
                    listed = (mods.get("candidates") or []) + chosen + (list(vendor) if st.get("show_vendor") else [])
                    w.module_row("模块（源码目录）", {c: rel(c) for c in dict.fromkeys(listed)},
                                 chosen, vendor=vendor, shown=bool(st.get("show_vendor")),
                                 show=lambda on: (st.update(show_vendor=on), body.refresh()),
                                 picked=set_modules, state=module_state, listed=True, add=add_module,
                                 clear=lambda _=None: drop_modules(list(row("modules").get("paths") or [])),
                                 hint="按「项目信息 → 编译与模块」的模块根目录识别，没设置时自动识别；没有列出的点「添加目录」")
                module_table()
            s = st["settings"]
            with w.step("覆盖目标", help="模块已有 ut_spec.json 时沿用其中的安全等级和覆盖目标；这里的值用于新建的 ut_spec.json"):
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(3,1fr)"):
                    with w.labeled("安全等级", hint="决定是否做 MC/DC"):
                        ui.select({a: a if a == "QM" else f"ASIL {a}" for a in vz.ASIL}, value=s.get("asil", "QM"),
                                  on_change=lambda e: s.update(asil=e.value)).props("outlined dense").classes("w-full")
                    with w.labeled("语句覆盖目标（%）"):
                        ui.number(value=s.get("statement", 100), min=0, max=100, step=5, format="%.0f",
                                  on_change=lambda e: s.update(statement=e.value or 0)).props("outlined dense").classes("w-full")
                    with w.labeled("分支覆盖目标（%）"):
                        ui.number(value=s.get("branch", 100), min=0, max=100, step=5, format="%.0f",
                                  on_change=lambda e: s.update(branch=e.value or 0)).props("outlined dense").classes("w-full")
            with w.step("策略与交付物", help="HTML 报告总会生成；勾选 Excel 交付物时需要三份模板"):
                with ui.element("div").classes("wb-tiles"):
                    w.tile("HTML 报告", "单元验证、静态验证，总会生成", True).props("disable")
                    w.tile("Excel 交付物", "测试用例、测试报告、追溯矩阵，需要三份模板", bool(s.get("deliverables"))
                           ).on_value_change(lambda e: (s.update(deliverables=bool(e.value)), body.refresh()))
                with ui.element("div").classes("wb-items"):
                    file_row("strategy", "软件单元验证策略", required=False, types=(("Word", "*.doc *.docx"),),
                             missing="未找到：按上面的安全等级和覆盖目标", hint="有策略文档时 agent 从中读取安全等级和覆盖目标")
                    if s.get("deliverables"):
                        for key, (_, label) in vz.UT_TEMPLATES.items():
                            file_row(f"tpl_{key}", label, required=True, types=(("Excel", "*.xls *.xlsx"),))

        def it_body() -> None:
            with scan_step("输入", "自动识别只用本地脚本，也可以直接选择"):
                with ui.element("div").classes("wb-items"):
                    project_row("sad", "软件架构设计", hint="swit 从中识别组件、接口、时序和状态机")
                    file_row("templates_dir", "SWE.5 模板目录", required=True, folder=True,
                             hint="放测试策略、用例、追溯矩阵、测试记录、回归测试记录、测试报告等模板的目录（按文档名称识别）")
                    template_choices()
                    file_row("map", "目标机 map", required=False, types=(("map", "*.map"),),
                             missing="未选：资源类用例（ROM / RAM）标 TBD", hint="被测软件版本的目标机构建产物")
            comps_view()
            s = st["settings"]
            with w.step("测试模式", help="回归测试只输出回归测试记录和测试报告；检测到架构锚点变化时，agent 会提示改走架构变更"):
                with ui.row().classes("w-full items-center gap-4"):
                    if row("sad").get("paths"):
                        w.chip(vz.MODE_TEXT.get(_mode(draft()), ""), "blue")
                        if not st["regression"].get("on") and st["mode_why"]:
                            ui.label(st["mode_why"]).classes("wb-small")
                    else:
                        ui.label("选好 SAD 后由脚本判断").classes("wb-muted")
                    ui.space()

                    def set_regression(on: bool) -> None:
                        st["regression"]["on"] = on
                        if on and not st["regression"].get("previous"):
                            fill_previous()
                        body.refresh()
                    ui.switch("回归测试", value=bool(st["regression"].get("on")),
                              on_change=lambda e: set_regression(bool(e.value)))
                if st["regression"].get("on"):
                    reg = st["regression"]
                    with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(3,1fr)"):
                        with w.labeled("上一轮测试记录 *", hint="xlsx"):
                            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                                ui.label(Path(reg.get("previous", "")).name or "未选择").classes(
                                    "grow wb-small" if reg.get("previous") else "grow wb-muted").tooltip(reg.get("previous", ""))

                                async def pick_prev() -> None:
                                    c = await w.native_pick(folder_picker.pick_file, "选择上一轮测试记录", st["out"] or None,
                                                            (("Excel", "*.xlsx"), ("所有文件", "*.*")))
                                    if c:
                                        reg["previous"] = Path(c).as_posix()
                                        body.refresh()
                                w.btn("选择文件", pick_prev, "link")
                        with w.labeled("变更范围", hint="可选，git 区间"):
                            ui.input(placeholder="例如 83ad41e..HEAD", value=reg.get("range", ""),
                                     on_change=lambda e: reg.update(range=e.value or "")).props("outlined dense").classes("w-full")
                        with w.labeled("缺陷清单", hint="可选"):
                            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                                ui.label(Path(reg.get("defects", "")).name or "未选择").classes("grow wb-small")

                                async def pick_defects() -> None:
                                    c = await w.native_pick(folder_picker.pick_file, "选择缺陷清单", st["root"] or None,
                                                            (("缺陷清单", "*.xlsx *.json *.csv"), ("所有文件", "*.*")))
                                    if c:
                                        reg["defects"] = Path(c).as_posix()
                                        body.refresh()
                                w.btn("选择文件", pick_defects, "link")
            with w.step("文档信息", help="作者、测试人员、评审人、批准人按项目根目录记住，下次预填"):
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(3,1fr)"):
                    with w.labeled("被测软件版本 *"):
                        ui.input(placeholder="例如 V1.4.2", value=s.get("version", ""),
                                 on_change=lambda e: (s.update(version=(e.value or "").strip()), actions.refresh())
                                 ).props("outlined dense").classes("w-full")
                    with w.labeled("文档版本", hint="策略、指南的页眉和修订记录"):
                        ui.input(placeholder="V0.1", value=s.get("doc_version", "V0.1"),
                                 on_change=lambda e: (s.update(doc_version=(e.value or "").strip()), actions.refresh())
                                 ).props("outlined dense").classes("w-full")
                    with w.labeled("交付语言"):
                        ui.select(vz.LANGUAGES, value=s.get("language", "zh"), on_change=lambda e: s.update(language=e.value)
                                  ).props("outlined dense").classes("w-full")
                people = s.setdefault("people", {})
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                    for k, label in vz.PEOPLE.items():
                        with w.labeled(label):
                            ui.input(placeholder="不填时文档里写【TBD】", value=people.get(k, ""),
                                     on_change=lambda e, k=k: people.update({k: (e.value or "").strip()})
                                     ).props("outlined dense").classes("w-full")

        @ui.refreshable
        def comps_view() -> None:
            comps = st["inputs"].get("components") or []
            matched = sum(1 for c in comps if c.get("source") == "脚本匹配")
            left = sum(1 for c in comps if not c.get("dir") and c.get("source") != "不在范围")
            with w.step("组件与源码目录", help=
                           "先用 SAD 组件表写明的模块目录（可以有多个），没有写的按名字匹配。匹配不上的选择源码目录；没有源码或本次不测的"
                           "选「不在本次范围」，测试时在边界打桩；只有供应商代码或工具生成代码的组件自动打桩"):
                if comps:
                    stubbed = sum(1 for c in comps if c.get("why") and c.get("source") == "不在范围")
                    ui.label(f"{len(comps)} 个组件：脚本匹配 {matched} 个" + (f"，供应商代码自动打桩 {stubbed} 个" if stubbed else "")
                             + (f"，{left} 个未匹配" if left else "")
                             ).classes("wb-small" + (" wb-warn" if left else ""))
                if st.get("comp_busy"):
                    with ui.row().classes("items-center gap-3"):
                        ui.spinner()
                        ui.label("正在用 swit 解析 SAD…").classes("wb-muted")
                    return
                if st.get("comp_error"):
                    w.banner("SAD 解析", st["comp_error"], "amber")
                if not comps:
                    ui.label("选好 SAD 后，脚本按组件名匹配源码目录；匹配不上的再手动选择。").classes("wb-empty")
                    return
                with table(("组件", "SAD 名称", "源码目录", "来源 / 状态", "操作")):
                    for c in comps:
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(c["short"]).classes("font-bold wb-nowrap")
                            with ui.element("td"):
                                ui.label(c.get("name") or "—").classes("wb-small")
                            with ui.element("td"):
                                w.component_dirs(c, rel)
                            with ui.element("td"):
                                if c.get("source") == "不在范围":
                                    w.chip(f"{c.get('why') or '不在本次范围'}（打桩）", "grey")
                                elif c.get("dir"):
                                    w.chip(c.get("source") or "手动选择", SOURCE_TONE.get(c.get("source"), "blue"))
                                else:
                                    w.chip("未匹配", "red")
                            with ui.element("td"):
                                with ui.row().classes("gap-1 no-wrap wb-actions"):
                                    w.btn("更换目录" if c.get("dir") else "选择目录",
                                          lambda _=None, sh=c["short"]: pick_component_dir(sh), "link")
                                    if c.get("dir") and c.get("source") != "不在范围":
                                        w.btn("添加目录", lambda _=None, sh=c["short"]: pick_component_dir(sh, True), "link")
                                    if c.get("source") == "不在范围":
                                        w.btn("纳入", lambda _=None, sh=c["short"]: set_out_of_scope(sh, False), "link")
                                    else:
                                        w.btn("不在本次范围", lambda _=None, sh=c["short"]: set_out_of_scope(sh, True), "link")

        @ui.refreshable
        def body() -> None:
            if st["busy"]:
                with ui.row().classes("items-center gap-3"):
                    ui.spinner()
                    ui.label("正在用脚本扫描目录…").classes("wb-muted")
                return
            if st["error"]:
                w.banner("脚本识别失败", st["error"] + "。可以重试，或逐项手动选择。", "red")
            with ui.column().classes("w-full wb-steps"):     # the refreshable's own container has no gap of its own
                ut_body() if kind == "ut" else it_body()
            actions.refresh()

        # ---------------------------------------------------------- the page
        with w.page("form"):
            with ui.row().classes("w-full items-center gap-4 wb-taskbar"):
                if base:
                    w.btn(f"返回 {base['id']}", lambda: ui.navigate.to(f"/verify/{base['id']}"), icon="chevron_left")
                    with ui.column().classes("gap-0"):
                        ui.label(vz.KIND_TITLE[kind] + ("（修改配置）" if editing else "")).classes("wb-h2")
                        ui.label(f"{vz.KIND_SWE[kind]} · /{skill}").classes("wb-muted")
                else:
                    with ui.tabs(value=kind, on_change=lambda e: ui.navigate.to(f"/verify/new/{e.value}")).classes(
                            "wb-tabs wb-kind-tabs").props("align=left no-caps inline-label"):
                        for k in ("ut", "it", "qt"):
                            ui.tab(k, vz.KIND_TITLE[k])
            if kind == "qt":
                qt_page()
                return
            with w.step("任务"):
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                    with w.labeled("所属工程", hint="默认上次使用的工程；换工程会按它的项目信息重新加载"):
                        w.project_picker(pname, locked=bool(editing))
                    with w.labeled("项目根目录",
                                   hint="所属工程的仓库，" + ("脚本从这里识别模块和模板" if kind == "ut"
                                                              else "脚本从这里识别模板、map 和源码目录")):
                        w.readonly_box(st["root"] or "未设置工程")
                    with w.labeled("任务名称"):
                        title_in = ui.input(placeholder="例如：诊断模块", value=st["title"],
                                            on_change=lambda e: st.update(title=e.value or "")).props(
                            "outlined dense").classes("w-full")
                    ids = st["settings"].get("ids") or {}
                    with w.labeled("ID 规则", hint="新用例的编号格式，在「项目信息」里设置；已有用例保持原编号"):
                        w.id_line(f"{ids.get('product')}-{'SWUT' if kind == 'ut' else 'SWIT'}-{ids.get('project')}-"
                                  f"{'<模块>' if kind == 'ut' else '<组件>'}-00001", projects.id_ready({"ids": ids}),
                                  lambda _=None: ui.navigate.to("/project"))
            body()
            where = ("项目信息的软件单元测试目录；每个模块一个子目录：ut_spec.json、测试代码、报告和交付物都在里面，不会提交"
                     if kind == "ut" else "项目信息的软件集成测试目录；swit_project.json、工作区 swit_ws/ 和交付物都在这里，不会提交")
            with w.step("输出"):
                with w.labeled("输出目录", hint=where + "。路径要改请到「项目信息」"):
                    w.readonly_box(st["out"] or "未设置工程")
                missing = tool_problems(kind)
                if missing:
                    w.banner("缺少测试工具", "、".join(missing) + "。agent 运行时会失败，请先安装。", "amber")
            ui.label(("提交后按顺序给每个模块跑一次 agent；判定按整个模块。测试失败不算任务失败，结论记「未通过」并列出缺陷。")
                     if kind == "ut" else
                     "提交后 agent 按 swit 的流程跑到出交付物和发布门禁；转 SWE.6 的用例判 NA，不计入通过率。"
                     ).classes("wb-muted")
            with w.action_bar():
                if base:
                    w.btn(f"返回 {base['id']}", lambda: ui.navigate.to(f"/verify/{base['id']}"))
                actions()
        if st["root"] and not base and (filled.changed or not st["scanned"]):
            ui.timer(0.1, do_scan, once=True)

    def qt_page() -> None:
        """软件合格性测试: a placeholder (user decision 2026-12-19); lists the integration test cases moved to SWE.6."""
        w.banner("功能建设中", "软件合格性测试（SWE.6）这一版只占位：不执行测试，也不生成报告。", "amber")
        rows = []
        for t in store().all():
            if t["kind"] == "it" and t["status"] == "done":
                rows += [(t["id"], x) for x in (t.get("results") or {}).get("na") or []]
        with w.card("gap-3"):
            ui.label("集成测试转到 SWE.6 的用例").classes("wb-h2")
            if not rows:
                ui.label("还没有：集成测试里依赖目标硬件的用例（执行时间、CPU 负载、中断延迟等）判 NA 后会列在这里。"
                         ).classes("wb-muted")
                return
            with ui.element("div").classes("w-full overflow-auto"):
                with ui.element("table").classes("wb-table"):
                    with ui.element("tr"):
                        for x in ("来源任务", "用例", "验证项", "原因", "执行状态"):
                            with ui.element("th"):
                                ui.label(x)
                    for vid, x in rows[-50:]:
                        with ui.element("tr"):
                            for v in (vid, x.get("id", ""), x.get("title", ""), x.get("why", "")):
                                with ui.element("td"):
                                    ui.label(v)
                            with ui.element("td"):
                                w.chip("未执行", "grey")

    # ================================================================== the task
    def stage_bar(t: dict[str, Any]) -> None:
        steps = [("输入检查", ("draft", "queued")),
                 ("执行单元测试（逐模块）" if t["kind"] == "ut" else "执行集成测试", (vz.GEN[t["kind"]],)),
                 ("核验结果" if t["kind"] == "ut" else "交付物与发布门禁", ("export",))]
        s = t["status"]
        cur = {"failed": t.get("failed_step"), "paused": (t.get("pause") or {}).get("step")}.get(s, s)
        idx = len(steps) if s == "done" else next((i for i, (_, sts) in enumerate(steps) if cur in sts), 0)
        html = ['<div class="wb-stages">']
        for i, (name, _) in enumerate(steps):
            cls = "done" if i < idx else "current" if i == idx and s != "cancelled" else ""
            tone = {"failed": " tone-red", "paused": " tone-purple"}.get(s, "") if i == idx else ""
            html.append(f'<div class="wb-stage {cls}{tone}"><div class="dot">{"✓" if cls == "done" else ""}</div>'
                        f'<div class="name">{name}</div></div>')
        html.append("</div>")
        ui.html("".join(html), sanitize=False).classes("w-full")

    def pct(x: Any) -> str:
        return "—" if x is None else f"{x:.1%}".replace(".0%", "%")

    def metric(title: str, big: str, small: str, tone: str = "") -> None:
        with ui.element("div").style("flex:1;min-width:180px"):        # w.card is a context manager: no .style
            with w.card("gap-1"):
                ui.label(title).classes("wb-muted")
                ui.label(big).classes("text-3xl font-bold" + (f" text-{tone}" if tone else ""))
                ui.label(small).classes("wb-small")

    def file_line(label: str, path: str) -> None:
        with ui.row().classes("items-center gap-2 no-wrap w-full wb-actions"):
            ui.label(label).classes("wb-inline-label").style("min-width:120px")
            ui.label(Path(path).name).classes("grow").style("overflow-wrap:anywhere;min-width:0").tooltip(path)
            w.btn("打开", lambda _=None, p=path: open_file(p), "link")
            w.btn("打开文件夹", lambda _=None, p=path: open_folder(p), "link")

    def ut_results(t: dict[str, Any], part: str) -> None:
        """part "metrics": the row of four figures (full width, above the columns); "detail": a card per module."""
        mods = (t.get("results") or {}).get("modules") or {}
        if not mods:
            return
        runs = sum(m.get("tests_run") or 0 for m in mods.values())
        failed = sum(m.get("failed") or 0 for m in mods.values())
        st_min = min((m.get("statement") for m in mods.values() if m.get("statement") is not None), default=None)
        br_min = min((m.get("branch") for m in mods.values() if m.get("branch") is not None), default=None)
        ok = sum(1 for m in mods.values() if m.get("passed"))
        if part == "metrics":
            with ui.row().classes("w-full gap-4"):
                metric("模块", f"{ok} / {len(mods)}", "通过的模块 / 已测试的模块", "positive" if ok == len(mods) else "negative")
                metric("测试", f"{runs} 个", f"失败 {failed} 个；用例 {sum(m.get('cases') or 0 for m in mods.values())} 条",
                       "negative" if failed else "")
                metric("语句覆盖率", pct(st_min), "各模块中最低的")
                metric("分支覆盖率", pct(br_min), "各模块中最低的")
            return
        for name, m in mods.items():
            with w.card("gap-2"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label(f"模块 {name}").classes("wb-h2")
                    w.chip("通过" if m.get("passed") else "未通过", "green" if m.get("passed") else "red")
                    ui.space()
                    ui.label(m.get("workspace", "")).classes("wb-small").style("overflow-wrap:anywhere")
                tg = m.get("targets") or {}
                lines = [f"用例 {m.get('cases', 0)} 条，测试 {m.get('tests_run', 0)} 个，失败 {m.get('failed', 0)} 个",
                         f"语句覆盖 {pct(m.get('statement'))}（目标 {pct(tg.get('statement', 1.0))}），"
                         f"分支覆盖 {pct(m.get('branch'))}（目标 {pct(tg.get('branch', 1.0))}）",
                         f"MISRA mandatory：{'无违规' if m.get('misra_ok') is not False else '有违规'}；"
                         f"最大圈复杂度 {m.get('ccn_max', '—')}（限值 {m.get('ccn_limit', '—')}）"]
                for x in lines:
                    ui.label(x).classes("wb-small")
                if m.get("summary"):
                    ui.label(m["summary"]).classes("wb-pre")
                for x in m.get("reasons") or []:
                    ui.label(f"✗ {x}").classes("wb-small wb-error")
                if m.get("defects"):
                    ui.label("缺陷").classes("wb-label mt-2")
                    for d in m["defects"]:
                        ui.label(f"· {d.get('case')}：期望 {d.get('expected')}，实际 {d.get('actual')}"
                                 f"（怀疑位置：{d.get('location')}）").classes("wb-small")
                if m.get("coverage_gaps"):
                    with ui.expansion(f"覆盖缺口说明（{len(m['coverage_gaps'])} 条）").classes("w-full"):
                        for x in m["coverage_gaps"]:
                            ui.label(f"· {x}").classes("wb-small")
                files = m.get("files") or {}
                for key, label in (("unit_report", "单元验证报告"), ("static_report", "静态验证报告"),
                                   ("case_xlsx", "测试用例"), ("report_xlsx", "测试报告"),
                                   ("trace_xlsx", "追溯矩阵")):
                    if files.get(key):
                        file_line(label, files[key])
                if m.get("stray"):
                    ui.label("⚠ agent 改动了工作区以外的文件（没有撤销，请检查）：" + "、".join(m["stray"])).classes("wb-small wb-warn")
                if m.get("notes"):
                    ui.label(m["notes"]).classes("wb-small")

    def it_results(t: dict[str, Any], part: str) -> None:
        r = t.get("results") or {}
        if not r.get("cases"):
            return
        c = r["cases"]
        rate = (c.get("passed", 0) / c["executed"]) if c.get("executed") else None
        if part == "metrics":
            with ui.row().classes("w-full gap-4"):
                metric("测试用例", f"{c.get('total', 0)} 条", f"已执行 {c.get('executed', 0)} 条 · NA {c.get('na', 0)} 条")
                metric("用例通过率", pct(rate), f"{c.get('passed', 0)} 条通过 · {c.get('failed', 0)} 条失败",
                       "negative" if c.get("failed") else "positive")
                metric("函数覆盖率", pct(r.get("function_coverage")), "被测组件的函数")
                metric("跨组件调用覆盖率", pct(r.get("call_coverage")), "SAD 定义的跨组件调用")
            return
        with w.card("gap-3"):
            rows = [(x, "失败", "red") for x in r.get("failures") or []] + [(x, "NA（转 SWE.6）", "grey") for x in r.get("na") or []]
            ui.label("异常与不适用项").classes("wb-h2")
            if rows:
                with ui.element("div").classes("w-full overflow-auto"):
                    with ui.element("table").classes("wb-table"):
                        with ui.element("tr"):
                            for x in ("用例编号", "检查内容", "结果", "依据"):
                                with ui.element("th"):
                                    ui.label(x)
                        for x, text, tone in rows:
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(x.get("id", "")).classes("font-bold")
                                with ui.element("td"):
                                    ui.label(x.get("title", ""))
                                with ui.element("td"):
                                    w.chip(text, tone)
                                with ui.element("td"):
                                    ui.label(x.get("why", "")).classes("wb-small")
            else:
                ui.label("没有失败或不适用的用例").classes("wb-muted")
            if r.get("resources"):
                ui.label(f"资源核算：{r['resources']}").classes("wb-small")
            gate = r.get("gate") or {}
            if gate:
                w.chip("发布门禁（swit check）：" + ("通过" if gate.get("ok") else "未通过"), "green" if gate.get("ok") else "red")
                if gate.get("output"):
                    with ui.expansion("门禁输出").classes("w-full"):
                        ui.label(gate["output"]).classes("wb-mono")
            docs = r.get("deliverables") or {}
            if docs:
                ui.label("交付物").classes("wb-label mt-2")
                for key, path in docs.items():
                    file_line(vz.IT_DOC.get(key, key), path)
            if r.get("stray"):
                ui.label("⚠ agent 改动了工作区以外的文件（没有撤销，请检查）：" + "、".join(r["stray"])).classes("wb-small wb-warn")
            if r.get("notes"):
                ui.label(r["notes"]).classes("wb-small")

    @ui.page("/verify/{vid}")
    def verify_task(vid: str) -> None:
        w.frame(vid, "/")
        seen: dict[str, Any] = {"sig": None}            # what the page shows: rebuilt only when the task changed
        try:
            store().load(vid)
        except KeyError:
            with w.page("loose"):
                w.error_box(f"没有这个验证任务：{vid}")
            return

        def retry() -> None:
            try:
                flow().retry(vid)
            except ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify("已重新排队；" + backend._kick(backend.home), type="positive", multi_line=True)
            body.refresh()

        def go_on() -> None:
            try:
                flow().go_on(vid)
            except vz.ActionError as e:
                ui.notify(str(e), type="warning")
                return
            ui.notify("已重新排队，接着做；" + backend._kick(backend.home), type="positive", multi_line=True)
            body.refresh()

        def cancel() -> None:
            w.confirm_dialog(f"取消 {vid}", [CANCEL_TEXT, "正在执行时会先结束 agent。"],
                             "确认取消", lambda: (ui.notify(flow().cancel(vid), type="info"), body.refresh()), "danger")

        def regression_from(t: dict[str, Any]) -> None:
            """发起回归测试: a new integration test of the same configuration with the regression switch on and this
            task's record as the previous one."""
            docs = (t.get("results") or {}).get("deliverables") or {}
            reg = {"on": True, "previous": docs.get("regression") or docs.get("record") or "",
                   "range": f"{(t.get('results') or {}).get('head', '')}..HEAD" if (t.get("results") or {}).get("head") else ""}
            new = store().create(kind="it", title=t["title"], root=t["root"], out_dir=vz.out_dir(t),
                                 inputs=t.get("inputs") or {}, settings=t.get("settings") or {}, regression=reg)
            ui.navigate.to(f"/verify/new/it?from={new['id']}&edit=1")

        @ui.refreshable
        def body() -> None:
            t = store().load(vid)
            s = t["status"]
            seen["sig"] = (s, t.get("updated_at"))
            res = t.get("results") or {}
            with ui.row().classes("w-full items-center wb-taskbar"):
                w.btn("返回任务列表", lambda: ui.navigate.to("/"), icon="chevron_left")
                ui.label(f"{t['id']} {t['title']}").classes("wb-h2 text-2xl")
                w.chip(vz.STATUS_LABEL.get(s, s), vz.STATUS_TONE.get(s, "grey"))
                if s == "done" and res.get("verdict"):
                    w.chip(res["verdict"][:30], "green" if res.get("passed") else "red")
                ui.space()
                if s in ("draft", "queued", "paused") + vz.AUTO:
                    w.btn("取消任务", cancel, "danger")
            ui.label(f"{t['root']} / {vz.KIND_TITLE[t['kind']]} · 输出到 {vz.out_dir(t)}").classes("wb-muted")
            with w.card():
                stage_bar(t)
            if s == "draft":
                with w.banner("尚未提交", "配置还没有提交排队。打开配置检查后点「保存并入队」。", "amber"):
                    w.btn("继续配置", lambda: ui.navigate.to(f"/verify/new/{t['kind']}?from={vid}&edit=1"), "primary")
            elif s == "paused":
                w.paused_banner(t, vz.STATUS_LABEL.get((t.get("pause") or {}).get("step", ""), ""), go_on,
                                lambda: ui.navigate.to(f"/verify/new/{t['kind']}?from={vid}&edit=1"))
            elif s == "queued" and (why := backend.held(t)):
                w.banner("排队中", why + "，恢复后自动开始。", "blue")
            elif s == "failed":
                with w.banner(*w.stop_reason("执行失败", t.get("fail_reason", "")), "red"):
                    w.btn("重试", retry, "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/verify/new/{t['kind']}?from={vid}&edit=1"))
                if t["kind"] == "ut":
                    ui.label("重试只做还没有结果的模块。").classes("wb-small")
            elif s == "cancelled":
                with w.banner("任务已取消", "临时工作目录已删除，开发分支没有改动。" if t.get("work")
                              else "已经写到输出目录的文件保留。", "blue"):
                    w.btn("用这份配置重新执行", lambda: ui.navigate.to(f"/verify/new/{t['kind']}?from={vid}"), "primary")
            elif s == "done":
                ok = res.get("passed")
                pub = res.get("published") or {}
                where = (f"。交付物已提交到分支 {pub['branch']}（{pub['commit'][:10]}）{push_text(t)}；副本在 {vz.out_dir(t)}"
                         if pub.get("commit") else
                         f"。结果在 {vz.out_dir(t)}" + ("" if pub else "，不会自动提交") + "。")
                with w.banner("测试通过" if ok else "测试未通过", (res.get("verdict") or "") + where,
                              "green" if ok else "red"):
                    if t.get("push_pending"):
                        w.btn("重新推送", lambda: (ui.notify(flow().repush(vid), type="info", multi_line=True),
                                                body.refresh()), "primary")
                    w.btn("重新执行", lambda: ui.navigate.to(f"/verify/new/{t['kind']}?from={vid}"))
                    if t["kind"] == "it":
                        w.btn("发起回归测试", lambda: regression_from(t), "primary")
            for note in t.get("prep_notes") or []:      # an old-format template the workbench could not convert
                w.banner("模板转换", note, "amber")
            results = ut_results if t["kind"] == "ut" else it_results
            results(t, "metrics")
            with ui.row().classes("w-full gap-5 wb-cols no-wrap items-start"):
                with ui.column().classes("gap-5").style("flex:1.6;min-width:0"):
                    results(t, "detail")
                    if s in ("queued", "paused") + vz.AUTO and not res:
                        with w.card():
                            ui.label("等待结果").classes("wb-muted")
                with ui.column().classes("gap-5").style("flex:1;min-width:0"):
                    with w.card():
                        ui.label("执行动态").classes("wb-h2")
                        seen["log"] = w.activity_log(
                            lambda: backend.task_log(vid, t.get("created_at", ""), s if s in vz.AUTO else ""),
                            lambda x: vz.STATUS_LABEL.get(x, x), who=True)
                        w.timeline([(f"{hm(x['time'])} {vz.STATUS_LABEL.get(x['to'], x['to'])}", x.get("note", ""))
                                    for x in reversed(t["history"][-10:])])
                        w.models_used(t.get("runs") or [], lambda s: vz.STATUS_LABEL.get(s, s))
                    with w.card():
                        ui.label("任务信息").classes("wb-h2")
                        st_ = t.get("settings") or {}
                        info = [("当前技能", f"/{vz.KIND_SKILL[t['kind']]}（{vz.KIND_SWE[t['kind']]}）"),
                                *(work_info(t) or [("项目根目录", t["root"])]), ("输出目录", vz.out_dir(t))]
                        if t["kind"] == "ut":
                            info += [("模块", "、".join(n for n, _ in vz.module_list(t))),
                                     ("安全等级", st_.get("asil", "QM")),
                                     ("覆盖目标", f"语句 {st_.get('statement', 100):.0f}% / 分支 {st_.get('branch', 100):.0f}%"),
                                     ("Excel 交付物", "输出" if st_.get("deliverables") else "不输出")]
                        else:
                            sad = next(iter(((t.get("inputs") or {}).get("sad") or {}).get("paths") or []), "")
                            comps = (t.get("inputs") or {}).get("components") or []
                            info += [("模式", vz.MODE_TEXT.get(res.get("mode") or _mode(t), "")),
                                     ("SAD", Path(sad).name), ("被测版本", st_.get("version", "")),
                                     ("文档版本", projects.doc_version(st_.get("doc_version", "")) or "V0.1"),
                                     ("组件", f"纳入 {sum(1 for c in comps if c.get('dir') and c.get('source') != '不在范围')} 个，"
                                             f"不在范围 {sum(1 for c in comps if c.get('source') == '不在范围')} 个"),
                                     ("交付语言", vz.LANGUAGES.get(st_.get("language", "zh"), ""))]
                            if (t.get("regression") or {}).get("on"):
                                info.append(("上一轮记录", Path(t["regression"].get("previous", "")).name))
                        if projects.id_ready({"ids": st_.get("ids")}):
                            info.append(("ID 规则", " / ".join(projects.id_scheme({"ids": st_.get("ids")}).values())))
                        w.facts(info)
                        work_open_button(w, t)

        with w.page("loose"):
            body()

        def tick() -> None:
            t = store().load(vid)
            if (t["status"], t.get("updated_at")) != seen["sig"]:
                body.refresh()
            elif t["status"] in vz.AUTO:
                seen["log"]()                        # added to, not redrawn: the box stays where it was scrolled
        ui.timer(5.0, tick)
