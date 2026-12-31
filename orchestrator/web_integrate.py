"""集成板块的页面 (user request 2026-12-21): 新建集成 (/integrate/new) and the task page (/integrate/{id}).

One page configures a task and queues it: the target branch, the branches to merge in order, the previous version
(a tag or branch and one of its commits), the version number, the integration test inputs (as on the 验证 page) and
the delivery templates. The task page follows it to the one human step, 确认合入."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestrator import folder_picker, projects
from orchestrator import integrate as iz
from orchestrator import verify as vz
from orchestrator import quota, web_review
from orchestrator.agents import reason_short
from orchestrator.design import ActionError
from orchestrator.web_design import SOURCE_TONE, hm, open_folder
from orchestrator.web_verify import open_file


def progress_text(t: dict[str, Any]) -> str:
    """One line for the 任务列表."""
    s, w = t["status"], t.get("work") or {}
    if s == "merging":
        return f"已合并 {len(w.get('merged') or [])}/{len((t.get('inputs') or {}).get('branches') or [])} 个分支"
    if s == "resolving":
        return f"解决 {(w.get('conflict') or {}).get('ref', '')} 的冲突"
    if s == "fixing":
        return iz.FIX_KIND.get((w.get("pending_fix") or {}).get("kind", ""), "自动修改")
    if s == "it_review":
        return f"待审核 {len(w.get('it_problems') or [])} 个集成测试问题"
    if s == "pending_confirm":
        return f"等待确认合入 {(t.get('inputs') or {}).get('target', '')}"
    if s == "blocked":
        return reason_short(t.get("block_reason") or "", 60)
    if s == "failed":
        return reason_short(t.get("fail_reason") or "", 60)
    if s == "paused":
        return quota.when(t.get("pause") or {})
    if s == "done":
        fin = (t.get("results") or {}).get("final") or {}
        return f"已合入并打标签 {fin.get('tag', '')}" + ("（未推送）" if t.get("push_pending") else "")
    return ""


def register_integrate_pages(backend: Any, w: Any) -> None:
    from nicegui import run, ui

    def store() -> iz.IntegrateStore:
        return backend.integrate_store()

    def flow() -> iz.IntegrateFlow:
        return backend.integrate_flow()

    @ui.page("/integrate")
    def integrate_list() -> Any:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/?board=integrate")

    # ================================================================== configure, submit
    @ui.page("/integrate/new")
    def integrate_new(edit: int = 0) -> None:
        base = None
        fid = ui.context.client.request.query_params.get("from", "")
        if fid:
            try:
                base = store().load(fid)
            except KeyError:
                base = None
        w.frame("新建集成", "/integrate/new")
        editing = base if (base and edit and base["status"] in ("draft", "failed", "cancelled", "it_review")) else None
        # 补充输入后重测: while the task waits for the review, only the map file and the component folders are saved
        inputs_only = bool(editing and editing["status"] == "it_review")
        # the task's project (user request 2026-12-23): the last one used by default, another one from 所属工程
        filled = w.kept({x: base.get(x) for x in ("inputs", "settings")} if base else None)
        name = w.page_project(filled.project or (base or {}).get("project") or "") or ""
        project = backend.cfg()["projects"].get(name) or {}
        repo = project.get("repo") or ""
        h = backend.home
        inp: dict[str, Any] = dict(base.get("inputs") or {}) if base else {}
        s: dict[str, Any] = dict(base.get("settings") or {}) if base else {}
        old = filled.take(name, project)
        if old:                                           # 返回: as it was left; what 项目信息 gives is read again
            inp, s = old["inp"], old["s"]
            if not base:
                s.pop("ids", None)
        filled.hold(inp=inp, s=s)
        s.setdefault("doc_version", "V0.1")
        s.setdefault("language", vz.remembered(h, "it_language", "zh"))
        s.setdefault("people", (vz.remembered(h, "people", {}) or {}).get(vz.root_key(repo), {}))
        if not projects.id_ready({"ids": s.get("ids")}):
            s["ids"] = projects.id_scheme(project)
        if not ((base or {}).get("work") or {}).get("worktree"):
            # the project's branch, read-only (a project is one branch of a repository, 2026-12-24); once merging
            # began the task keeps the branch it merges into
            inp["target"] = project.get("target_branch") or ""
        inp.setdefault("branches", [])
        st: dict[str, Any] = {"refs": {"local": [], "remote": [], "tags": []}, "commits": [], "preview": None,
                              "scan": {}, "busy": False, "comp_busy": False, "comp_error": ""}
        submit_text = "保存输入，回到审核" if inputs_only else "保存并入队" if editing else "提交并入队"
        sending: dict[str, Any] = {}                      # 提交并入队 runs once (w.submit_button)

        def draft() -> dict[str, Any]:
            return {"inputs": inp, "settings": s, "project": name, "status": "draft"}

        def problems() -> list[str]:
            if inputs_only:
                return []
            out = []
            if not s.get("skip_it") and not projects.id_ready({"ids": s.get("ids")}):   # IDs of new IT cases
                out.append("所属工程还没有设置 ID 规则：请先到「项目信息」填写产品英文名缩写和平台/客户+项目名称")
            return out + iz.problems_before_start(draft(), project or None)

        def row(key: str) -> dict[str, Any]:
            return inp.setdefault(key, {"paths": [], "candidates": [], "source": ""})

        def rel(p: str) -> str:
            try:
                return Path(p).relative_to(Path(repo)).as_posix() if repo else p
            except ValueError:
                return p

        # ---------------------------------------------------------- scanning
        async def load() -> None:
            if not repo:
                return
            st["busy"] = True
            body.refresh()
            st["refs"] = await run.io_bound(iz.refs, repo)
            if not inp.get("base_ref") and st["refs"]["tags"]:
                inp["base_ref"] = st["refs"]["tags"][0]          # the latest version tag
            await load_commits()
            res = await run.io_bound(vz.scan_it, h, repo, project)
            st["scan"] = res
            inp["sad"] = iz.project_sad(project, inp)          # 项目信息's SAD, read-only here
            r = row("templates_dir")
            r["candidates"] = res["templates_dir"]
            if not (r.get("paths") and (r.get("source") == "手动选择" or old and r["paths"][0] in r["candidates"])):
                r["paths"], r["source"] = ((res["templates_dir"][:1], "脚本匹配") if len(res["templates_dir"]) == 1
                                           else ([], ""))
            row("map")["candidates"] = res["map"]
            if not inp.get("components"):
                await refresh_components()
            st["busy"] = False
            body.refresh()

        async def load_commits() -> None:
            ref = inp.get("base_ref") or ""
            st["commits"] = await run.io_bound(iz.commits_of, repo, ref) if ref else []
            if st["commits"] and inp.get("base_commit") not in {c["sha"] for c in st["commits"]}:
                inp["base_commit"] = st["commits"][0]["sha"]

        async def refresh_components() -> None:
            sad = next(iter(row("sad").get("paths") or []), "")
            if not sad:
                inp["components"], st["comp_error"] = [], ""
                return
            st["comp_busy"] = True
            body.refresh()
            model = await run.io_bound(vz.sad_model, h, sad)
            scan = st["scan"] or {}
            inp["components"] = vz.match_components(model["components"], scan.get("modules") or [], inp.get("components"),
                                                    sad, scan.get("vendor"))
            st["comp_error"], st["comp_busy"] = model.get("error", ""), False

        async def do_preview() -> None:
            st["preview"] = await run.io_bound(iz.preview, repo, inp.get("target") or "", inp.get("branches") or [],
                                               inp.get("base_commit") or "")
            body.refresh()

        # ---------------------------------------------------------- choosing
        async def pick_into(key: str, title: str, folder: bool = False, types: tuple = ()) -> None:
            start = next(iter(row(key).get("paths") or []), "") or repo or None
            chosen = await (w.native_pick(folder_picker.pick_folder, title, start) if folder else
                            w.native_pick(folder_picker.pick_file, title, start, types + (("所有文件", "*.*"),)))
            if not chosen:
                return
            r = row(key)
            r["paths"], r["source"] = [Path(chosen).as_posix()], "手动选择"
            if key == "sad":
                inp["components"] = []
                await refresh_components()
            body.refresh()

        async def pick_plain(key: str, title: str, folder: bool, types: tuple = ()) -> None:
            start = inp.get(key) or repo or None
            chosen = await (w.native_pick(folder_picker.pick_folder, title, start) if folder else
                            w.native_pick(folder_picker.pick_file, title, start, types + (("所有文件", "*.*"),)))
            if chosen:
                inp[key] = Path(chosen).as_posix()
                body.refresh()

        async def pick_component_dir(short: str, add: bool = False) -> None:
            chosen = await w.native_pick(folder_picker.pick_folder, f"选择组件 {short} 的源码目录", repo or None)
            if chosen:
                for c in inp.get("components") or []:
                    if c["short"] == short:
                        vz.choose_dir(c, chosen, add)
                body.refresh()

        def set_out_of_scope(short: str, on: bool) -> None:
            for c in inp.get("components") or []:
                if c["short"] == short:
                    vz.set_scope(c, not on)
            body.refresh()

        def move(ref: str, d: int) -> None:
            b = inp["branches"]
            i = b.index(ref)
            j = max(0, min(len(b) - 1, i + d))
            b[i], b[j] = b[j], b[i]
            st["preview"] = None
            body.refresh()

        def add_branch(ref: str) -> None:
            if ref and ref not in inp["branches"]:
                inp["branches"].append(ref)
                st["preview"] = None
            body.refresh()

        def remove_branch(ref: str) -> None:
            inp["branches"] = [b for b in inp["branches"] if b != ref]
            st["preview"] = None
            body.refresh()

        # ---------------------------------------------------------- submit
        def submit() -> bool:
            probs = problems()
            if probs:
                ui.notify("；".join(probs), type="warning", multi_line=True)
                actions.refresh()
                return False
            vz.remember(h, "it_templates_dir", next(iter(row("templates_dir").get("paths") or []), ""))
            vz.remember(h, "it_language", s.get("language", "zh"))
            people = vz.remembered(h, "people", {}) or {}
            people[vz.root_key(repo)] = s.get("people") or {}
            vz.remember(h, "people", people)
            s["doc_version"] = projects.doc_version(s.get("doc_version", "")) or "V0.1"
            title = f"{name} {s.get('version', '')} 软件集成".strip()
            if inputs_only:
                flow().update_draft(editing["id"], inputs=inp)
                filled.done()
                ui.notify("已保存目标机 map 和组件对应；回到任务页选择处理方式并提交", type="positive")
                ui.navigate.to(f"/integrate/{editing['id']}")
                return True
            if editing:
                t = flow().update_draft(editing["id"], title=title, inputs=inp, settings=s)
            else:
                t = store().create(title=title, project=name, root=repo, inputs=inp, settings=s)
            filled.done()
            try:
                flow().submit(t["id"])
            except ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                ui.navigate.to(f"/integrate/new?from={t['id']}&edit=1")
                return True
            ui.notify(f"{t['id']} 已提交，开始排队；" + backend._kick(backend.home), type="positive", multi_line=True)
            ui.navigate.to(f"/integrate/{t['id']}")
            return True

        @ui.refreshable
        def actions() -> None:
            probs = problems()
            tip = "\n".join(f"· {p}" for p in probs)
            with ui.row().classes("items-center gap-3 no-wrap"):
                if probs:
                    with ui.label(f"还有 {len(probs)} 项待处理").classes("wb-small wb-warn wb-nowrap"):
                        ui.tooltip(tip).classes("wb-pre text-sm")
                with ui.element("div"):
                    w.submit_button(submit_text, submit, sending, not probs)
                    if probs:
                        ui.tooltip(tip).classes("wb-pre text-sm")

        # ---------------------------------------------------------- pieces
        def table(headers: tuple[str, ...]) -> Any:
            with ui.element("div").classes("w-full overflow-auto"):
                t = ui.element("table").classes("wb-table")
                with t:
                    with ui.element("tr"):
                        for x in headers:
                            with ui.element("th"):
                                ui.label(x)
            return t

        def sad_row() -> None:
            """The SAD: 项目信息's, read-only (user request 2026-12-23)."""
            paths = row("sad").get("paths") or []
            w.item("软件架构设计", required=True, hint="按集成分支上的版本读取", todo=not paths,
                   summary=(lambda: w.file_text(rel(paths[0]), paths[0])) if paths else "项目信息里没有登记",
                   chip_=("项目信息", "blue") if paths else ("缺少必需", "red"),
                   actions=[("在项目信息里修改" if paths else "去项目信息登记", lambda _=None: ui.navigate.to("/project"))])

        def file_row(key: str, label: str, *, required: bool, folder: bool = False, types: tuple = (),
                     missing: str = "未找到", hint: str = "") -> None:
            r = inp.get(key) or {}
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

        def plain_row(key: str, label: str, folder: bool, missing: str, hint: str, types: tuple = ()) -> None:
            v = inp.get(key) or ""
            actions = [("选择目录" if folder else "选择文件", lambda _=None: pick_plain(key, f"选择{label}", folder, types))]
            if v:
                actions.append(("不用", lambda _=None: (inp.update({key: ""}), body.refresh())))
            w.item(label, summary=(lambda: w.file_text(rel(v), v)) if v else missing, hint=hint, actions=actions,
                   chip_=("手动选择", "blue") if v else ("可选", "grey"))

        def merge_card() -> None:
            refs_ = st["refs"]
            target = inp.get("target") or ""
            with w.step("本次版本"):
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                    with w.labeled("所属工程", hint="默认上次使用的工程；换工程会按它的项目信息重新加载"):
                        w.project_picker(name, locked=bool(editing))
                    with w.labeled("工程仓库", hint="SAD 和集成测试目录取自这个工程的项目信息"):
                        w.readonly_box(repo or "未设置工程")
                    with w.labeled("目标分支", hint="合并进所属工程的开发分支；要合进别的分支，请把那个分支登记为工程"):
                        w.readonly_box(target or "所属工程没有设置开发分支")
                    with w.labeled("本次版本号 *", hint="合入后打成标签"):
                        ui.input(placeholder="例如 V1.2.0", value=s.get("version", ""),
                                 on_change=lambda e: (s.update(version=(e.value or "").strip()), actions.refresh())
                                 ).props("outlined dense").classes("w-full")
                    with w.labeled("文档版本", hint="写进页眉和修订记录"):
                        ui.input(placeholder="V0.1", value=s.get("doc_version", "V0.1"),
                                 on_change=lambda e: (s.update(doc_version=(e.value or "").strip()), actions.refresh())
                                 ).props("outlined dense").classes("w-full")
            with w.step("上个版本", help="变更范围、回归测试和交付文件都从这里算起"):
                # the same columns as 本次版本, so the two parts line up
                with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                    with w.labeled("标签或分支 *"):
                        async def set_base_ref(e: Any) -> None:
                            inp["base_ref"] = e.value or ""
                            inp["base_commit"] = ""
                            await load_commits()
                            body.refresh()
                        cur = [inp["base_ref"]] if inp.get("base_ref") else []
                        ui.select({r: r for r in cur + refs_["tags"] + refs_["local"] + refs_["remote"]},
                                  value=inp.get("base_ref") or None, with_input=True, on_change=set_base_ref
                                  ).props("outlined dense").classes("w-full")
                    with w.labeled("提交 *"):
                        opts_c = {c["sha"]: f"{c['short']} {c['date']} {c['subject'][:50]}" for c in st["commits"]}
                        if inp.get("base_commit") and inp["base_commit"] not in opts_c:
                            opts_c = {inp["base_commit"]: inp["base_commit"][:10], **opts_c}
                        ui.select(opts_c,
                                  value=inp.get("base_commit") or None,
                                  on_change=lambda e: (inp.update(base_commit=e.value or ""), actions.refresh())
                                  ).props("outlined dense").classes("w-full")
            reqs = backend.store().all()
            with w.step("要合并的分支", help="按顺序合并；预检逐个和目标分支试合并，不改动任何分支，分支之间的冲突在合并时由 agent 自动解决") as part:
                with part.head:
                    w.btn("预检", do_preview, icon="fact_check")
                if inp["branches"]:
                    pv = {r["ref"]: r for r in st["preview"] or []}
                    with table(("顺序", "分支", "关联任务", "预检", "操作")):
                        for i, ref in enumerate(inp["branches"]):
                            it = iz.linked_items(reqs, ref)
                            p = pv.get(ref)
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(str(i + 1))
                                with ui.element("td"):
                                    ui.label(ref).classes("font-bold wb-nowrap")
                                with ui.element("td"):
                                    ui.label(f"{it['id']} {it['title']}" if it else "—").classes("wb-small")
                                with ui.element("td"):
                                    if p is None:
                                        ui.label("点「预检」查看").classes("wb-muted")
                                    elif not p["ok"]:
                                        w.chip("分支不存在", "red")
                                    else:
                                        ui.label(f"比目标多 {p['ahead']} 个提交，上个版本以来 {p['since_base']} 个"
                                                 ).classes("wb-small")
                                        if p["conflicts"]:
                                            w.chip(f"与目标冲突 {len(p['conflicts'])} 个文件", "amber")
                                            ui.label("、".join(p["conflicts"][:5])).classes("wb-small")
                                        else:
                                            w.chip("与目标无冲突", "green")
                                with ui.element("td"):
                                    with ui.row().classes("gap-1 no-wrap wb-actions"):
                                        w.btn("上移", lambda _=None, r=ref: move(r, -1), "link")
                                        w.btn("下移", lambda _=None, r=ref: move(r, 1), "link")
                                        w.btn("移除", lambda _=None, r=ref: remove_branch(r), "link")
                else:
                    ui.label("还没有选择分支。工作台开发任务留下的临时分支会标出对应的需求 / 问题。").classes("wb-empty")
                opts = {r: r + (f"（{it['id']} {it['title'][:20]}）" if (it := iz.linked_items(reqs, r)) else "")
                        for r in refs_["local"] + refs_["remote"] if r != target and r not in inp["branches"]}
                with ui.select({"": "添加分支…", **opts}, value="", with_input=True,
                               on_change=lambda e: add_branch(e.value)).props("outlined dense").classes("w-full"
                                                                                                     ).add_slot("prepend"):
                    ui.icon("add").classes("text-primary")

        def it_card() -> None:
            with w.step("集成测试（swit）") as part:
                with part.head:
                    # 跳过集成测试 (user request 2026-12-23): the step passes without running swit
                    ui.switch(iz.FLOW_OPTIONS["skip_it"], value=bool(s.get("skip_it")),
                              on_change=lambda e: (s.update(skip_it=bool(e.value)), body.refresh()))
                if s.get("skip_it"):
                    ui.label("不做集成测试：代码评审之后直接编译发布文件；交付文件里集成测试的结论写「"
                             + iz.IT_SKIPPED + "」。").classes("wb-muted")
                    ui.label(iz.NOT_RUN_AT_ALL + "。").classes("wb-warn")
                    return
                with w.section("输入资料", "有上个版本的测试记录：只对变更点做回归（SAD 有变化时走架构变更）；没有：全部用例都跑", first=True):
                    with ui.element("div").classes("wb-items"):
                        sad_row()
                        file_row("templates_dir", "SWE.5 模板目录", required=True, folder=True,
                                 hint="测试策略、用例、追溯矩阵、测试记录、回归测试记录、测试报告等模板（按文档名称识别）")
                        file_row("map", "目标机 map", required=False, types=(("map", "*.map"),),
                                 missing="未选：ROM / RAM / 栈等目标机用例记为未执行，确认时列出")
                        plain_row("previous_record", "上个版本的测试记录", False, "未选：全部用例都跑",
                                  "上个版本的集成测试记录或回归测试记录（xlsx）", (("Excel", "*.xlsx"),))
                comps = inp.get("components") or []
                if st["comp_busy"] or st["comp_error"] or comps:
                    with w.section("组件与源码目录", "SAD 里的组件逐个对应到源码目录；不在本次范围的组件打桩"):
                        if st["comp_busy"]:
                            with ui.row().classes("items-center gap-3"):
                                ui.spinner()
                                ui.label("正在用 swit 解析 SAD…").classes("wb-muted")
                        elif st["comp_error"]:
                            w.banner("SAD 解析", st["comp_error"], "amber")
                        if comps and not st["comp_busy"]:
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
                                                    w.btn("不在本次范围", lambda _=None, sh=c["short"]: set_out_of_scope(sh, True),
                                                          "link")
                people = s.setdefault("people", {})
                ids = s.get("ids") or {}
                note = (f"新的集成测试用例按 ID 规则编号，如 {ids['product']}-SWIT-{ids['project']}-<组件>-00001"
                        if projects.id_ready({"ids": ids}) else "")
                with w.section("文档信息", note):
                    with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                        with w.labeled("交付语言"):
                            ui.select(vz.LANGUAGES, value=s.get("language", "zh"), on_change=lambda e: s.update(language=e.value)
                                      ).props("outlined dense").classes("w-full")
                        for k, label in vz.PEOPLE.items():
                            with w.labeled(label):
                                ui.input(placeholder="不填时写【TBD】", value=people.get(k, ""),
                                         on_change=lambda e, k=k: people.update({k: (e.value or "").strip()})
                                         ).props("outlined dense").classes("w-full")

        def deliver_card() -> None:
            folder = inp.get("deliver_templates") or ""
            with w.step("发布与交付"):
                with w.section("交付文件", first=True):
                    with ui.element("div").classes("wb-items"):
                        plain_row("deliver_templates", "交付文件模板目录", True, "未选：用内置的版本发布说明和软件移交单（Markdown）",
                                  "含「大版本」「小版本」两个子目录，各放一套交付文件（软件移交单、提测检查单、版本发布管理表……），"
                                  "由 swit 的交付模式填写")
                        if folder:
                            plain_row("prev_deliver", "上个版本的交付文件目录", True, "未选：用模板库里的那份作底稿",
                                      "上个版本实际交付的文件：同类文档以它为底稿（版本发布管理表的履历逐版累积）")
                if folder:
                    kind = inp.get("release_kind") or iz.RELEASE_KINDS[0]
                    with w.section("版本类型", "按版本类型取模板库里对应子目录的那套文档"):
                        ui.toggle(list(iz.RELEASE_KINDS), value=kind,
                                  on_change=lambda e: (inp.update(release_kind=e.value), body.refresh()))
                        pv = iz.release_preview(folder, kind, inp.get("prev_deliver") or "")
                        for x in pv["problems"]:
                            ui.label(x).classes("wb-small wb-warn")
                        if pv["docs"]:
                            with ui.column().classes("gap-1"):
                                ui.label("将整理").classes("wb-label")
                                for d in pv["docs"]:
                                    ui.label(f"{d['title']} — 底稿 {Path(d['base']).name}"
                                             f"（{'上个版本' if d['base_from'] == 'previous' else '模板库'}）").classes("wb-small")
                        if pv["skipped"]:
                            with ui.column().classes("gap-1"):
                                ui.label("不处理").classes("wb-label")
                                for x in pv["skipped"]:
                                    ui.label(f"{Path(x['file']).name}（{x['why']}）").classes("wb-small wb-muted")
                    rv = inp.setdefault("release_versions", {})
                    with w.section("版本信息", "只填有变化的项，空着的沿用上个版本交付文件里的值（列进待确认）"):
                        with ui.element("div").classes("w-full wb-fields").style("grid-template-columns:repeat(2,1fr)"):
                            for k, label in iz.VERSION_FIELDS:
                                with w.labeled(label):
                                    ui.input(placeholder=(f"默认等于版本号 {s.get('version') or ''}" if k == "software"
                                                          else "沿用上个版本"),
                                             value=rv.get(k, ""), on_change=lambda e, k=k: rv.update({k: (e.value or "").strip()})
                                             ).props("outlined dense").classes("w-full")
                            with w.labeled("其他版本键值", "w-full col-span-full", hint="如 DID，每行一个：F195=0207"):
                                ui.textarea(value=rv.get("dids", ""), on_change=lambda e: rv.update(dids=e.value or "")
                                            ).props("outlined dense autogrow").classes("w-full")
                out_dir = ((Path(repo) / iz.RELEASE_DIR / (s.get("version") or "<版本号>")).as_posix() if repo
                           else "<工程>/aspice/release/<版本号>")
                with w.section("发布文件", f"发布文件（附 MD5 / CRC32）、交付文件和集成测试交付物的副本放在 {out_dir}，不会提交"):
                    with w.labeled("文件位置（可选）", "w-full",
                                   hint="相对仓库根目录，多个用分号隔开；不填时取编译后最新的 hex / bin / s19 / elf"):
                        ui.input(placeholder="例如 Debug/*.hex; Debug/*.s19",
                                 value=inp.get("artifact_glob", ""), on_change=lambda e: inp.update(artifact_glob=e.value or "")
                                 ).props("outlined dense").classes("w-full")

        @ui.refreshable
        def body() -> None:
            if not repo:
                w.banner("没有登记工程", "集成在登记过的工程上进行：请先在「项目信息」保存工程，再在「所属工程」里选它。", "red")
                return
            if st["busy"]:
                with ui.row().classes("items-center gap-3"):
                    ui.spinner()
                    ui.label("正在读取分支和扫描集成测试输入…").classes("wb-muted")
                return
            with ui.column().classes("w-full wb-steps"):     # the refreshable has no gap of its own
                merge_card()
                it_card()
                deliver_card()
            actions.refresh()

        with w.page("form"):
            if base:                    # no page title: the tab above says it (user request 2026-12-23)
                with ui.row().classes("w-full items-center gap-4 wb-taskbar"):
                    w.btn(f"返回 {base['id']}", lambda: ui.navigate.to(f"/integrate/{base['id']}"), icon="chevron_left")
            body()
            ui.label("提交后自动按顺序合并（冲突由 agent 解决）→ 编译 → 代码评审（只看合并后代码变了的模块，代替更新 SWDD 和单元测试）→ 集成测试 → "
                     "编译发布文件 → 整理交付文件，然后等你确认；确认后才合入目标分支、打版本标签并推送。目标分支在确认前不受影响。"
                     ).classes("wb-muted")
            with w.action_bar():
                actions()
        ui.timer(0.1, load, once=True)

    # ================================================================== the task
    def stage_bar(t: dict[str, Any]) -> None:
        s = t["status"]
        cur = {"failed": t.get("failed_step"), "blocked": t.get("blocked_step"),
               "paused": (t.get("pause") or {}).get("step")}.get(s, s)
        idx = len(iz.STAGES) if s == "done" else next((i for i, (_, sts) in enumerate(iz.STAGES) if cur in sts), 0)
        html = ['<div class="wb-stages">']
        for i, (n, _) in enumerate(iz.STAGES):
            cls = "done" if i < idx else "current" if i == idx and s != "cancelled" else ""
            tone = {"failed": " tone-red", "blocked": " tone-red", "paused": " tone-purple"}.get(s, "") if i == idx else ""
            html.append(f'<div class="wb-stage {cls}{tone}"><div class="dot">{"✓" if cls == "done" else ""}</div>'
                        f'<div class="name">{n}</div></div>')
        html.append("</div>")
        ui.html("".join(html), sanitize=False).classes("w-full")

    @ui.page("/integrate/{iid}")
    def integrate_task(iid: str) -> None:
        w.frame(iid, "/")
        seen: dict[str, Any] = {"sig": None}            # what the page shows: rebuilt only when the task changed
        try:
            store().load(iid)
        except KeyError:
            with w.page("loose"):
                w.error_box(f"没有这个集成任务：{iid}")
            return

        def act(fn: Any, ok: str) -> None:
            try:
                fn()
            except ActionError as e:
                ui.notify(str(e), type="warning", multi_line=True)
                return
            ui.notify(ok + backend._kick(backend.home), type="positive", multi_line=True)
            body.refresh()

        def ask(title: str, lines: list[str], ok: str, fn: Any, label: str, required: bool = False) -> None:
            note = {"text": ""}

            def go() -> None:
                if required and not note["text"].strip():
                    ui.notify(f"请填写{label}", type="warning")
                    return
                act(lambda: fn(note["text"]), "已重新排队；")
            w.confirm_dialog(title, lines, ok, go, note=note, note_label=label)

        @ui.refreshable
        def body() -> None:
            t = store().load(iid)
            s, res, inp, work = t["status"], t.get("results") or {}, t.get("inputs") or {}, t.get("work") or {}
            seen["sig"] = (s, t.get("updated_at"))
            with ui.row().classes("w-full items-center wb-taskbar"):
                w.btn("返回任务列表", lambda: ui.navigate.to("/"), icon="chevron_left")
                ui.label(f"{t['id']} {t['title']}").classes("wb-h2 text-2xl")
                w.chip(iz.STATUS_LABEL.get(s, s), iz.STATUS_TONE.get(s, "grey"))
                ui.space()
                if s in ("draft", "queued", "pending_confirm", "blocked", "failed", "paused") + iz.AUTO:
                    w.btn("取消任务", lambda: w.confirm_dialog(
                        f"取消 {iid}", ["取消后任务结束；目标分支不受影响，集成分支保留。", "正在执行时会先结束 agent。"],
                        "确认取消", lambda: (ui.notify(flow().cancel(iid), type="info"), body.refresh()), "danger"), "danger")
            ui.label(f"{t['project']} · 把 {len(inp.get('branches') or [])} 个分支合入 {inp.get('target', '')} · "
                     f"版本 {t['settings'].get('version', '')}").classes("wb-muted")
            with w.card():
                stage_bar(t)
            if s == "draft":
                with w.banner("尚未提交", "配置还没有提交排队。", "amber"):
                    w.btn("继续配置", lambda: ui.navigate.to(f"/integrate/new?from={iid}&edit=1"), "primary")
            elif s == "paused":
                w.paused_banner(t, iz.STATUS_LABEL.get((t.get("pause") or {}).get("step", ""), ""),
                                lambda: act(lambda: flow().go_on(iid), "已重新排队，接着做；"))
            elif s == "queued" and (why := backend.held(t)):
                w.banner("排队中", why + "，恢复后自动开始。", "blue")
            elif s == "failed":
                with w.banner(*w.stop_reason("执行失败", t.get("fail_reason", "")), "red"):
                    w.btn("重试", lambda: act(lambda: flow().retry(iid), "已重新排队；"), "primary")
                    w.btn("修改配置", lambda: ui.navigate.to(f"/integrate/new?from={iid}&edit=1"))
            elif s == "it_review":
                review_card(t)
            elif s == "blocked":
                hand = f"可以先在集成分支的 worktree（{work.get('worktree', '')}）里手动处理"
                if (work.get("blocked_fix") or {}).get("kind") == "code_review":
                    lines = ["写说明：agent 按说明继续修改。",
                             "不写说明：接受现在的代码，从编译检查继续；同样的代码不再评审，没有改的问题写进版本发布说明的遗留问题。",
                             hand + "，再不写说明继续：手动改过的代码会重新评审。"]
                else:
                    lines = [f"从「{iz.STATUS_LABEL.get(t.get('blocked_step', ''), '')}」继续。", hand + "，再写一句说明交给 agent。"]
                with w.banner("需要人工介入", t.get("block_reason", ""), "red"):
                    w.btn("处理后继续", lambda: ask(
                        f"继续 {iid}", lines,
                        "继续", lambda n: flow().resume(iid, n), "说明（可选）"), "primary")
                    if work.get("worktree"):
                        w.btn("打开 worktree", lambda: open_folder(work["worktree"]))
            elif s == "pending_confirm":
                with w.banner("等待确认", f"交付文件已整理好。确认后合入 {inp.get('target', '')}、打标签 "
                              f"{t['settings'].get('version', '')} 并推送；有问题就退回，agent 按意见修改后重新验证。", "amber"):
                    w.btn("确认合入", lambda: w.confirm_dialog(
                        f"确认合入 {iid}", [f"把 {work.get('branch', '')} 合入 {inp.get('target', '')}，打标签 "
                                           f"{t['settings'].get('version', '')}，并推送到远程。",
                                           "目标分支在集成期间有新提交时，会先合进集成分支，重新编译和测试后再请你确认。"],
                        "确认合入", lambda: act(lambda: flow().confirm(iid), "已排队合入；")), "primary")
                    w.btn("退回修改", lambda: ask(f"退回 {iid}", ["写明要修改的地方，agent 修改后重新编译、测试、整理交付文件。"],
                                              "退回", lambda n: flow().return_(iid, n), "修改意见", required=True))
                if (res.get("it") or {}).get("skipped") and not res.get("unit"):
                    w.banner("这次集成没有运行过测试", iz.NOT_RUN_AT_ALL + "，请评估后再确认合入。", "amber")
            elif s == "cancelled":
                with w.banner("任务已取消", "目标分支不受影响，集成分支保留。", "blue"):
                    w.btn("用这份配置重新集成", lambda: ui.navigate.to(f"/integrate/new?from={iid}"), "primary")
            elif s == "done":
                fin = res.get("final") or {}
                if t.get("push_pending"):
                    with w.banner("已合入，推送失败", "；".join(fin.get("push_errors") or []), "amber"):
                        w.btn("重新推送", lambda: (ui.notify(flow().repush(iid), type="info"), body.refresh()), "primary")
                else:
                    w.banner("集成完成", f"已合入 {inp.get('target', '')}（{(fin.get('merge_commit') or '')[:10]}），"
                             f"标签 {fin.get('tag', '')}" + (f"，已推送到 {fin['remote']}" if fin.get("remote") else "，没有远程，未推送"),
                             "green")
            for n in t.get("notes") or []:
                ui.label(f"{hm(n['time'])} {n['text']}").classes("wb-small wb-warn")
            with ui.row().classes("w-full gap-5 wb-cols no-wrap items-start"):
                with ui.column().classes("gap-5").style("flex:1.6;min-width:0"):
                    results(t)
                with ui.column().classes("gap-5").style("flex:1;min-width:0"):
                    with w.card():
                        ui.label("执行动态").classes("wb-h2")
                        seen["log"] = w.activity_log(
                            lambda: backend.task_log(iid, t.get("created_at", ""), s if s in iz.AUTO else ""),
                            lambda x: iz.STATUS_LABEL.get(x, x), who=True)
                        w.timeline([(f"{hm(x['time'])} {iz.STATUS_LABEL.get(x['to'], x['to'])}", x.get("note", ""))
                                    for x in reversed(t["history"][-12:])])
                        w.models_used(t.get("runs") or [], lambda s: iz.STATUS_LABEL.get(s, s))
                    with w.card():
                        ui.label("任务信息").classes("wb-h2")
                        st_ = t.get("settings") or {}
                        w.facts([("目标分支", inp.get("target", "")), ("集成分支", work.get("branch", "（开始后创建）")),
                                 ("要合并的分支", "、".join(inp.get("branches") or [])),
                                 ("上个版本", f"{inp.get('base_ref', '')}（{(inp.get('base_commit') or '')[:10]}）"),
                                 ("版本号", st_.get("version", "")), ("文档版本", st_.get("doc_version", "V0.1")),
                                 ("测试记录", "跳过集成测试" if st_.get("skip_it") else
                                  Path(inp.get("previous_record") or "").name or "未选（全部用例）"),
                                 ("交付模板", (f"{inp.get('release_kind') or iz.RELEASE_KINDS[0]}：{inp['deliver_templates']}"
                                              if inp.get("deliver_templates") else "内置版式")),
                                 ("上版交付", inp.get("prev_deliver") or ("—" if not inp.get("deliver_templates") else "未选（用模板库）")),
                                 ("worktree", work.get("worktree", ""))])

        def review_card(t: dict[str, Any]) -> None:
            """集成测试没有通过：每个问题选处理方式（user decision 2026-12-22)."""
            work = t.get("work") or {}
            problems = work.get("it_problems") or []
            issues = {x["id"]: x for x in work.get("it_issues") or []}
            docs = iz.doc_paths(t, flow().project(t))
            choice = {pr["id"]: {"strategy": pr.get("suggestion", "code"), "note": ""} for pr in problems}
            opts = {k: v for k, v in iz.STRATEGIES.items() if k not in ("sad", "srs") or k in docs}
            w.banner("集成测试没有通过，等待审核",
                     (work.get("it_summary") or "") + " 逐个问题选择处理方式：先改 SAD / SRS（直接改原文件，改前备份），"
                     "再改代码，然后重新跑集成测试；选「忽略」的写进版本发布说明的遗留问题，之后不再提出。", "amber")
            if work.get("review_note"):
                ui.label(work["review_note"]).classes("wb-small wb-warn")
            if not ({"sad", "srs"} <= set(docs)):
                ui.label("SAD / SRS 不是 Markdown 文件或没有登记时，不能在这里选「改架构设计 / 改需求」："
                         "请手动修改后选「补充输入后重测」。").classes("wb-small wb-muted")
            with w.card("gap-3"):
                ui.label(f"集成测试问题（{len(problems)} 个）").classes("wb-h2")
                for pr in problems:
                    with ui.element("div").classes("w-full").style("border-top:1px solid #eee;padding-top:10px"):
                        with ui.row().classes("w-full items-center gap-2 no-wrap"):
                            ui.label(f"{pr['id']} {pr['title']}").classes("font-bold")
                            ui.space()
                            w.chip(f"建议：{iz.STRATEGIES.get(pr.get('suggestion'), '')}", "blue")
                        if pr.get("cause"):
                            ui.label(f"原因：{pr['cause']}").classes("wb-small")
                        if pr.get("why"):
                            ui.label(f"建议理由：{pr['why']}").classes("wb-small wb-muted")
                        for cid in pr["cases"]:
                            x = issues.get(cid) or {}
                            ui.label(f"· {'失败' if x.get('verdict') == 'fail' else '未执行'} {cid} {x.get('title', '')}"
                                     + (f"：{x['reason']}" if x.get("reason") else "")).classes("wb-small")
                        with ui.row().classes("w-full items-center gap-3 no-wrap"):
                            ui.select(opts, value=choice[pr["id"]]["strategy"] if choice[pr["id"]]["strategy"] in opts
                                      else "code", label="处理方式",
                                      on_change=lambda e, k=pr["id"]: choice[k].update(strategy=e.value)
                                      ).props("outlined dense").style("min-width:200px")
                            ui.input(placeholder="意见（改代码 / 改文档时写按什么为准；忽略时写理由）",
                                     on_change=lambda e, k=pr["id"]: choice[k].update(note=e.value or "")
                                     ).props("outlined dense").classes("w-full")
                with ui.row().classes("w-full justify-end gap-3"):
                    w.btn("补充输入（map / 组件对应）",
                          lambda: ui.navigate.to(f"/integrate/new?from={t['id']}&edit=1"))
                    w.btn("提交处理决定", lambda: act(lambda: flow().review_it(t["id"], choice), "已排队处理；"),
                          "primary")

        def results(t: dict[str, Any]) -> None:
            res, work = t.get("results") or {}, t.get("work") or {}
            merges = res.get("merges") or []
            with w.card("gap-2"):
                ui.label("合并").classes("wb-h2")
                if not merges:
                    ui.label("还没有开始").classes("wb-muted")
                for m in merges:
                    ui.label(f"{m['ref']}（{m['sha'][:10]}）：{m.get('note', '')}").classes("wb-small")
                    for c in m.get("conflicts") or []:
                        ui.label(f"  · {c.get('path')}：{c.get('how')}").classes("wb-small")
            fixes = res.get("fixes") or []
            if fixes:
                with w.card("gap-2"):
                    ui.label(f"自动修改（{len(fixes)} 次）").classes("wb-h2")
                    for f in fixes:
                        ui.label(f"{iz.FIX_KIND.get(f['kind'], f['kind'])}：{f.get('summary', '')}"
                                 f"（{(f.get('commit') or '')[:10] or '未提交'}）").classes("font-bold")
                        if f.get("cause"):
                            ui.label(f"原因：{f['cause']}").classes("wb-small")
                        for c in f.get("changes") or []:
                            ui.label(f"· {c}").classes("wb-small")
            review = res.get("review") or {}
            if review.get("rounds") or review.get("note"):
                with w.card("gap-2"):
                    ui.label("代码评审（合并后代码变了的模块）").classes("wb-h2")
                    rounds_ = review.get("rounds") or []
                    if not rounds_:
                        ui.label(review["note"]).classes("wb-muted")
                    for i, r in reversed(list(enumerate(rounds_, 1))):
                        if i == len(rounds_):
                            web_review.draw(ui, w.chip, r, f"第 {i} 次 · {'、'.join(Path(x).name for x in r.get('paths') or [])}")
                        elif i == len(rounds_) - 1:
                            before = ui.expansion(f"之前的评审（{i} 次）").props("dense").classes("w-full")
                        if i < len(rounds_):
                            with before:
                                web_review.draw(ui, w.chip, r, f"第 {i} 次")
                    if review.get("modules"):
                        ui.label("SWDD 和单元测试：" + iz.unit_info(t)["summary"]).classes("wb-small wb-warn")
            unit = res.get("unit") or {}
            if unit:
                with w.card("gap-2"):
                    ui.label("SWDD 与单元验证（合并后代码变了的模块）").classes("wb-h2")
                    if unit.get("note") and not unit.get("rounds"):
                        ui.label(unit["note"]).classes("wb-muted")
                    for r in unit.get("rounds") or []:
                        ok = not r.get("problems")
                        with ui.row().classes("items-center gap-2"):
                            w.chip("通过" if ok else "未通过", "green" if ok else "red")
                            ui.label("、".join(r.get("modules") or [])).classes("font-bold")
                        for p in r.get("problems") or []:
                            ui.label(f"· {p}").classes("wb-small")
                        for x in r.get("design_deviation") or []:
                            ui.label(f"· SWDD 与 SAD 不一致（提醒）：{x}").classes("wb-small wb-muted")
                        for x in r.get("graph_notes") or []:
                            ui.label(f"· {x}").classes("wb-small wb-warn")
            rounds = work.get("it_rounds") or []
            if (res.get("it") or {}).get("skipped"):
                with w.card("gap-2"):
                    ui.label("集成测试").classes("wb-h2")
                    with ui.row().classes("items-center gap-2"):
                        w.chip("已跳过", "grey")
                        ui.label(iz.IT_SKIPPED).classes("wb-small")
            if rounds:
                with w.card("gap-2"):
                    ui.label(f"集成测试（{len(rounds)} 轮）").classes("wb-h2")
                    for i, r in enumerate(rounds, 1):
                        c = r.get("cases") or {}
                        with ui.row().classes("items-center gap-2"):
                            w.chip("通过" if not c.get("failed") else f"失败 {c.get('failed')} 条",
                                   "green" if not c.get("failed") else "red")
                            ui.label(f"第 {i} 轮 · {vz.MODE_TEXT.get(r.get('mode'), r.get('mode'))}").classes("font-bold")
                        ui.label(f"用例 {c.get('total', 0)}，执行 {c.get('executed', 0)}，通过 {c.get('passed', 0)}，"
                                 f"NA {c.get('na', 0)}；{r.get('summary', '')}").classes("wb-small")
                        oc = r.get("outcome")
                        acc = set(r.get("accepted") or []) | set(work.get("accepted_cases") or [])
                        if oc is None:
                            for f in r.get("failures") or []:
                                ui.label(f"· {f.get('id')} {f.get('title')}：{f.get('why')}").classes("wb-small")
                        for f in (oc or {}).get("failed") or []:
                            ui.label(f"· 失败{'（已忽略）' if f['id'] in acc else ''} {f['id']} {f.get('title', '')}："
                                     f"{f.get('reason', '')}").classes("wb-small")
                        for x in (oc or {}).get("not_run") or []:
                            ui.label(f"· 未执行{'（已忽略）' if x['id'] in acc else ''} {x['id']} {x.get('title', '')}："
                                     f"{iz.NOT_RUN_KIND.get(x.get('kind'), '')}" + (f"；{x['reason']}" if x.get("reason") else "")
                                     ).classes("wb-small" + ("" if x["id"] in acc else " wb-warn"))
                    for rv in res.get("it_reviews") or []:
                        ui.label(f"第 {rv['round']} 轮后人工审核：" + "；".join(
                            f"{p['id']} {p['title']} → {iz.STRATEGIES.get(p['strategy'], p['strategy'])}"
                            + (f"（{p['note']}）" if p.get("note") else "") for p in rv["problems"])).classes("wb-small")
                        if not (r.get("gate") or {}).get("ok", True):
                            ui.label("发布门禁（swit check）有待处理项：" + (r["gate"].get("output") or "")[-300:]
                                     ).classes("wb-small wb-warn")
            rel = res.get("release") or {}
            if rel:
                with w.card("gap-2"):
                    with ui.row().classes("w-full items-center"):
                        ui.label("发布文件").classes("wb-h2")
                        ui.space()
                        w.btn("打开文件夹", lambda: open_folder(rel["dir"]), "link")
                    for f in rel.get("files") or []:
                        ui.label(f"{f['name']}（{f['size']} 字节）MD5 {f['md5']}  CRC32 {f['crc32']}").classes("wb-small")
            docs = res.get("docs") or {}
            if docs:
                with w.card("gap-2"):
                    ui.label("交付文件" + ("（内置版式）" if docs.get("builtin") else
                                         f"（{docs['kind']}）" if docs.get("kind") else "")).classes("wb-h2")
                    if docs.get("summary"):
                        ui.label(docs["summary"]).classes("wb-small")
                    for f in docs.get("files") or []:
                        with ui.row().classes("items-center gap-2"):
                            ui.label(Path(f).name).classes("font-bold")
                            w.btn("打开", lambda _=None, p=f: open_file(p), "link")
                    for x in docs.get("skipped") or []:
                        ui.label(f"未处理：{Path(x['file']).name}（{x['why']}）").classes("wb-small wb-muted")
                    for a in res.get("accepted") or []:
                        ui.label(f"人工审核忽略：{a.get('title', '')}：{a['note']}（{'、'.join(a.get('ids') or [])}）"
                                 ).classes("wb-small wb-warn")
                    if docs.get("carried"):
                        ui.label("沿用上个版本、请确认：" + "；".join(
                            f"{c.get('label', c.get('field'))}" + (f"＝{c['value']}" if isinstance(c.get("value"), str) and c["value"] else "")
                            for c in docs["carried"])).classes("wb-small")
                    if docs.get("tbd"):
                        ui.label("留给人补充：" + "；".join(docs["tbd"])).classes("wb-small wb-warn")
                    for n in docs.get("notes") or []:
                        ui.label(n).classes("wb-small wb-muted")

        with w.page("loose"):
            body()

        def tick() -> None:
            t = store().load(iid)
            if (t["status"], t.get("updated_at")) != seen["sig"]:
                body.refresh()
            elif t["status"] in iz.AUTO:
                seen["log"]()                        # added to, not redrawn: the box stays where it was scrolled
        ui.timer(5.0, tick)
