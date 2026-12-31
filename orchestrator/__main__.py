"""Command line entry: python -m orchestrator <command> ...

Executor modes for commands that run steps:
    --fake         everything simulated (no git, no build, no agents)
    --fake-agents  git, build gate and merge run for real; agent steps return canned results (step 3 debugging)
    (neither)      real agents
"""
from __future__ import annotations

import argparse
import os
import json
import sys
import time
from pathlib import Path

from orchestrator.config import config_refresher, home, init_home, load_config
from orchestrator.gitops import GitError
from orchestrator.lock import InstanceLock
from orchestrator.machine import ActionError, Workflow
from orchestrator.store import Store


def make_store() -> Store:
    from orchestrator.notify import Notifier
    h = home()
    from orchestrator.machine import auto_approve_minutes
    cfg = load_config()
    notifier = Notifier(cfg.get("notify"), h.runs / "notify.log", auto_minutes=auto_approve_minutes(cfg))
    return Store(h.requirements, h.events, listeners=[notifier] if notifier.enabled else [])


def print_progress(agent: str, evt: dict) -> None:
    from orchestrator.progress import describe
    line = describe(agent, evt)
    if line:
        print(f"    {time.strftime('%H:%M:%S')} {line}", flush=True)


def print_outcome(out) -> None:
    run = out.run
    extra = f"，{run['duration_s']}s" if run.get("duration_s") is not None else ""
    if run.get("cost_usd"):
        extra += f"，${run['cost_usd']:.2f}"
    print(f"结果：{out.kind}{extra}  {out.message[:500]}")
    for w in run.get("isolation_warnings", []):
        print(f"  隔离警告：{w}")


def make_workflow(fake: bool, fake_agents: bool = False) -> Workflow:
    cfg = load_config()
    if fake:
        from orchestrator.fake import FakeExecutor
        executor = FakeExecutor()
    elif fake_agents:
        from orchestrator.executor import RealExecutor
        from orchestrator.fake import FakeExecutor
        executor = RealExecutor(cfg, home().runs, agent_steps=FakeExecutor().run_step)
    else:
        from orchestrator.executor import RealExecutor
        from orchestrator.steps import AgentSteps
        executor = RealExecutor(cfg, home().runs, agent_steps=AgentSteps(cfg, home(), on_event=print_progress))
    from orchestrator.machine import auto_approve_minutes
    from orchestrator.projects import project_fp_reader
    return Workflow(make_store(), executor, max_failures=cfg.get("max_failures", 3), runs_dir=home().runs,
                    project_fp=project_fp_reader(home().config), auto_approve_minutes=auto_approve_minutes(cfg))


def make_design_flow(fake_agents: bool = False):
    """The design board (DS-xxx tasks); shares the processing slot with the workflow (scheduler.Scheduler)."""
    from orchestrator.design import DesignFlow, DesignStore
    runner = None
    if fake_agents:
        from orchestrator.fake import fake_design_runner
        runner = fake_design_runner
    return DesignFlow(DesignStore(home()), load_config(), runner=runner, on_event=print_progress)


def make_verify_flow(fake_agents: bool = False):
    """The verification board (UT-xxx / IT-xxx tasks); shares the processing slot too."""
    from orchestrator.verify import VerifyFlow, VerifyStore
    runner = scripts = None
    if fake_agents:
        from orchestrator.fake import FakeVerifyScripts, fake_verify_runner
        runner, scripts = fake_verify_runner, FakeVerifyScripts()
    return VerifyFlow(VerifyStore(home()), load_config(), runner=runner, scripts=scripts, on_event=print_progress)


def make_integrate_flow(fake_agents: bool = False):
    """The integration board (IN-xxx tasks); shares the processing slot too."""
    from orchestrator.integrate import IntegrateFlow, IntegrateStore
    runner = scripts = None
    if fake_agents:
        from orchestrator.fake import FakeIntegrateScripts, fake_integrate_runner
        runner, scripts = fake_integrate_runner, FakeIntegrateScripts()
    return IntegrateFlow(IntegrateStore(home()), load_config(), runner=runner, scripts=scripts, on_event=print_progress,
                         reqs=lambda: make_store().all())


def cmd_init(a) -> None:
    h = home()
    created = init_home(h)
    print(f"工作目录：{h.root}")
    print(f"配置：{h.config}" + ("（已从模板生成，请按实际工程修改）" if created else "（已存在，未改动）"))


def cmd_skills(a) -> None:
    from orchestrator import skills_sync
    repo = Path(a.repo) if a.repo else skills_sync.skills_repo()
    if a.action == "check":
        print(f"源：{repo}（skills 仓库）" if repo else f"源：{skills_sync.SOURCE}（程序自带的副本）")
        names = {"linked": "联接到源", "same": "副本，和源一致", "differs": "副本，和源不一致", "missing": "未安装",
                 "elsewhere": "联接到别处"}
        for place, skill, state in skills_sync.check(repo):
            print(f"{place:<7} {skill:<26} {names[state]}")
        return
    if a.action == "link" and not repo:
        raise SystemExit("第一次联接要用 --repo 指定 skills 仓库，例如 --repo D:/projects/skills")
    lines = skills_sync.link(home(), repo) if a.action == "link" else skills_sync.sync(home())
    for line in lines:
        print(line)


def cmd_setup(a) -> None:
    from orchestrator import doctor, setup
    for line in setup.run(home(), skills=not a.no_skills, shortcut=not a.no_shortcut, cscope=not a.no_cscope):
        print(line)
    print("\n—— 环境自检 ——")
    text, code = doctor.report(doctor.check(home()))
    print(text)
    sys.exit(code)


def cmd_cscope(a) -> None:
    from orchestrator import cscope_tool
    try:
        for line in cscope_tool.install(Path(a.dir) if a.dir else None, a.source):
            print(line)
    except cscope_tool.CscopeError as e:
        print(f"✖ {e}")
        sys.exit(1)


def cmd_doctor(a) -> None:
    from orchestrator import doctor
    text, code = doctor.report(doctor.check(home()))
    print(text)
    sys.exit(code)


def cmd_package(a) -> None:
    from orchestrator.config import CODE_ROOT
    from orchestrator.package import PackageError, build, sync_dir
    if a.dir:
        try:
            notes = sync_dir(Path(a.dir))
        except PackageError as e:
            sys.exit(str(e))
        for n in notes:
            print(n)
        return
    try:
        path, notes = build(Path(a.out) if a.out else CODE_ROOT.parent / "release")
    except PackageError as e:
        sys.exit(str(e))
    print(f"安装包：{path}")
    for n in notes:
        print(n)


def cmd_control(a) -> None:
    """pause / continue / cancel: the same rules as the buttons of the 软件研发工作台 detail page."""
    from orchestrator.web import Backend
    try:
        print(Backend(home()).control(a.id, a.cmd, a.note))
    except (ActionError, KeyError) as e:
        sys.exit(str(e))


def cmd_new(a) -> None:
    cfg = load_config()
    if a.project is None and len(cfg["projects"]) == 1:
        a.project = next(iter(cfg["projects"]))
    if a.project not in cfg["projects"]:
        sys.exit(f"未知工程 {a.project}；projects.yaml 里有：{', '.join(cfg['projects'])}")
    from orchestrator.reqsheet import to_requirement, load_fields
    from orchestrator.config import home
    values = {"description": a.desc, "verification_criteria": "\n".join(a.criteria or []),
              "steps": a.steps or "", "expected": a.expected or ""}
    fields = load_fields(home(), a.kind)
    kw = to_requirement(values, fields, a.title, a.kind)
    from orchestrator.store import normalize_skip
    try:
        skip = normalize_skip(a.skip or "")
    except ValueError as e:
        sys.exit(str(e))
    req = make_store().create(project=a.project, skip=skip, **kw)
    print(req["id"])


def cmd_list(a) -> None:
    for r in make_store().all():
        c = r["counters"]
        kind = "问题" if r.get("kind") == "bug" else "需求"
        print(f"{r['id']}  {kind}  {r['status']:<17} 评审 {c.get('review_fail', 0)}  门禁 {c['build_fail']}  单元验证 {c['unit_verify_fail']}  {r['title']}")


def cmd_show(a) -> None:
    r = make_store().load(a.id)
    if a.full:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    if a.review:
        print_review(r)
        return
    print(f"{r['id']} [{r['status']}] {r['title']}  （工程 {r['project']}，设计轮次 {r['design']['round']}）")
    from orchestrator.store import merges, skip_text
    if skip_text(r):
        print(f"  跳过的流程：{skip_text(r)}")
    if r["block_reason"]:
        print(f"  blocked 原因：{r['block_reason']}")
    if r["status"] == "blocked":
        from orchestrator.machine import blocked_step
        print(f"  卡住的步骤：{blocked_step(r) or '（未知）'}（恢复时一般 --to 这一步）")
    if r.get("push_pending"):
        print(f"  未推送：{r.get('push_problem', '')}（能连上远程后执行 push {r['id']}）")
    if r["feedback"]:
        print(f"  待处理反馈：{r['feedback']['from']} / {r['feedback']['kind']}：{r['feedback']['detail']}")
    if r["worktree"]:
        into = r["target_branch"] if merges(r) else f"验收时决定是否合并（从 {r['target_branch']} 拉出）"
        print(f"  分支：{r['feature_branch']} -> {into}  worktree：{r['worktree']}")
    else:
        print("  合并：" + ("已合并进开发分支" if merges(r) and r["status"] == "done" else
                           "合并进开发分支" if merges(r) else "验收时决定"))
    if r["changed_modules"]:
        print(f"  改动模块：{', '.join(r['changed_modules'])}")
    print(f"  计数：{r['counters']}  一致推荐：{r['consensus']}  选定：{r['selected_proposal']}")
    for h in r["history"]:
        print(f"  {h['time']}  {h['actor']:<12} {h['from'] or '-':>16} -> {h['to']:<16} {h['note']}")


def print_review(r: dict) -> None:
    from orchestrator.report import review_lines
    print("\n".join(review_lines(r)))
    from orchestrator.machine import auto_approve_info, auto_approve_minutes
    auto = auto_approve_info(r, auto_approve_minutes(load_config()))
    if auto:
        print(f"\n超时自动通过：{auto['reason']}")


def cmd_cleanup(a) -> None:
    """Apply the cleanup rules to what finished items left behind (housekeeping.cleanup)."""
    from orchestrator import housekeeping
    from orchestrator.executor import RealExecutor
    cfg = load_config()
    lines = housekeeping.cleanup(home(), cfg, make_store(), RealExecutor(cfg, home().runs), dry_run=a.dry_run)
    head = "会清理：" if a.dry_run else "已清理："
    print(head + ("\n  - " + "\n  - ".join(lines) if lines else "没有需要清理的"))


def cmd_kick(a) -> None:
    """Start `run --once` in the background (after new / approve / resume). Never runs two loops."""
    from orchestrator.launcher import kick
    print(kick(home()))


def cmd_serve(a) -> None:
    from orchestrator.web import serve
    serve(home(), port=a.port, open_window=a.open, wait_free=a.wait_free)


def cmd_open(a) -> None:
    """Desktop entry: start the web page server if needed, then open it as an app window."""
    from orchestrator.launcher import ensure_server, open_app
    print(ensure_server(home(), a.port))
    open_app(a.port)


def cmd_shortcut(a) -> None:
    from orchestrator.launcher import create_shortcut
    print(f"已在桌面创建快捷方式：{create_shortcut(home())}")


def _human(fn) -> None:
    try:
        fn()
    except (ActionError, KeyError, GitError) as e:
        sys.exit(f"操作失败：{e}")


def _desktop_log() -> Path:
    """Log file for runs without a console (pythonw from the desktop shortcut). --home is read early by hand."""
    argv = sys.argv[1:]
    raw = argv[argv.index("--home") + 1] if "--home" in argv[:-1] else None
    log = home(raw).runs / "desktop.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    return log


def _show_error(text: str) -> None:
    """Make a failure visible when there is no console to print to (lesson: the shortcut used to fail silently)."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, "软件研发工作台", 0x10)


def main() -> None:
    gui = sys.stdout is None or sys.stderr is None          # pythonw: no console at all
    if gui:
        stream = open(_desktop_log(), "a", encoding="utf-8", buffering=1)
        stream.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(sys.argv[1:])}\n")
        sys.stdout = sys.stderr = stream
    for stream in (sys.stdout, sys.stderr):    # pipes default to the ANSI code page (GBK) on Windows
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        _main()
    except BaseException as e:
        if gui and not (isinstance(e, SystemExit) and e.code in (0, None)):
            import traceback
            traceback.print_exc()
            _show_error(f"启动失败：{e}\n\n详细信息见日志：{_desktop_log()}")
        raise


def _main() -> None:
    from orchestrator.winenv import refresh_path
    refresh_path()          # tools added to PATH after the parent started (the server restarts itself) are found too
    p = argparse.ArgumentParser(prog="python -m orchestrator")
    p.add_argument("--home", help="工作目录（配置、需求文档、日志）；默认 $REQ_PIPELINE_HOME 或 ~/.req-pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="创建工作目录并生成配置模板").set_defaults(fn=cmd_init)
    s = sub.add_parser("setup", help="安装后配置：工作目录、skills、skill 入口、桌面快捷方式，最后自检（可重复执行）")
    s.add_argument("--no-skills", action="store_true"); s.add_argument("--no-shortcut", action="store_true")
    s.add_argument("--no-cscope", action="store_true", help="Windows 上不自动安装 cscope")
    s.set_defaults(fn=cmd_setup)
    s = sub.add_parser("cscope", help="Windows 上安装 cscope（软件详细设计用它找调用关系）：从 MSYS2 下载，运行库取自 Git for Windows")
    s.add_argument("--from", dest="source", default=None, help="不下载，用这个文件：cscope-*.pkg.tar.zst 或 cscope.exe")
    s.add_argument("--dir", default=None, help="安装目录，默认 %%LOCALAPPDATA%%\\Programs\\cscope")
    s.set_defaults(fn=cmd_cscope)
    sub.add_parser("doctor", help="环境自检：Python 依赖、git、agent CLI、单元验证工具链、工作目录、skills").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("package", help="打安装包（只含已提交的文件）")
    s.add_argument("--out", default=None, help="输出目录，默认程序目录旁的 release/")
    s.add_argument("--dir", default=None, help="不打 zip，直接同步到这个目录（发布用的 git 仓库，同步后自己提交）")
    s.set_defaults(fn=cmd_package)

    s = sub.add_parser("skills", help="检查 / 联接 / 同步 skill：源是 skills 仓库，程序和 agent 的 skill 目录都联接到它")
    s.add_argument("action", choices=["check", "link", "sync"])
    s.add_argument("--repo", help="skills 仓库（例如 D:/projects/skills），第一次 link 时需要")
    s.set_defaults(fn=cmd_skills)

    s = sub.add_parser("new", help="录入需求或问题（--kind bug）")
    s.add_argument("--kind", choices=["requirement", "bug"], default="requirement", help="requirement（需求）或 bug（问题）")
    s.add_argument("--steps", default="", help="问题：复现步骤")
    s.add_argument("--expected", default="", help="问题：期望结果")
    s.add_argument("--project", default=None, help="工程名；只登记了一个工程时可省略")
    s.add_argument("--title", required=True)
    s.add_argument("--desc", default="", help="需求描述；问题时为问题现象")
    s.add_argument("-c", "--criteria", action="append", help="验证准则，可重复")
    s.add_argument("--skip", default="", help="跳过的流程，逗号分隔：swe1（不更新 SRS）、swe2（不更新 SAD）、"
                                             "swe3（不更新 SWDD，同时跳过 swe4）、swe4（不做单元验证）；默认都不跳过")
    s.set_defaults(fn=cmd_new)

    sub.add_parser("list", help="列出需求和问题").set_defaults(fn=cmd_list)
    s = sub.add_parser("show", help="查看需求")
    s.add_argument("id")
    s.add_argument("--full", action="store_true", help="输出完整 JSON")
    s.add_argument("--review", action="store_true", help="审核摘要：两份方案、评分、必须处理的问题")
    s.set_defaults(fn=cmd_show)

    sub.add_parser("kick", help="在后台启动一次主循环（run --once）；已在运行时不重复启动").set_defaults(fn=cmd_kick)
    s = sub.add_parser("cleanup", help="清理已结束任务留下的临时分支、设计快照、工作目录外的编译输出和过期日志")
    s.add_argument("--dry-run", action="store_true", help="只列出会清理什么，不删除")
    s.set_defaults(fn=cmd_cleanup)
    for name, text in (("pause", "暂停（正在运行的 agent 会被结束，这一步继续时重做）"),
                       ("continue", "继续已暂停的条目（暂停期间改过信息则从头开始）"),
                       ("cancel", "取消（结束运行、清理 worktree 和分支；不能再继续）")):
        s = sub.add_parser(name, help=text)
        s.add_argument("id"); s.add_argument("--note", default="")
        s.set_defaults(fn=cmd_control)

    s = sub.add_parser("serve", help="启动软件研发工作台网页（录入需求和问题、上传需求表、研发列表、项目信息）")
    s.add_argument("--port", type=int, default=8765); s.add_argument("--open", action="store_true", help="启动后用应用窗口打开")
    s.add_argument("--wait-free", type=float, default=0, help="先等端口空出来（秒）：重启服务时接替正在退出的旧服务")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("open", help="打开软件研发工作台：服务没在运行就先在后台启动，再弹出应用窗口")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_open)
    sub.add_parser("shortcut", help="在桌面创建“软件研发工作台”快捷方式").set_defaults(fn=cmd_shortcut)

    s = sub.add_parser("approve", help="审核通过并选定方案")
    s.add_argument("id"); s.add_argument("--select", required=True, choices=["A", "B"]); s.add_argument("--comment", default="")
    s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).approve(a.id, a.select, a.comment)))

    s = sub.add_parser("return", help="退回修改")
    s.add_argument("id"); s.add_argument("--comment", required=True); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).return_(a.id, a.comment)))

    s = sub.add_parser("reject", help="拒绝")
    s.add_argument("id"); s.add_argument("--comment", default=""); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).reject(a.id, a.comment)))

    s = sub.add_parser("accept", help="验收通过：不带 --merge 时关闭任务、保留临时分支；带 --merge 时先合并进开发分支，成功后关闭并删除临时分支")
    s.add_argument("--merge", action="store_true", help="合并进开发分支（同步远程、rebase、必要时重新编译、--no-ff 合并并推送）")
    s.add_argument("id"); s.add_argument("--comment", default=""); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).accept(a.id, a.comment, a.merge)))

    s = sub.add_parser("reopen", help="验收退回：补充问题描述，任务重新排队、在现有代码基础上重新分析")
    s.add_argument("id"); s.add_argument("--comment", required=True); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).reopen(a.id, a.comment)))

    s = sub.add_parser("unrelated", help="审核确认与软件无关，结束任务（至少一份方案这样判断时可用）")
    s.add_argument("id"); s.add_argument("--comment", default=""); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).close_unrelated(a.id, a.comment)))

    s = sub.add_parser("abandon", help="放弃 blocked 的需求（删除 worktree 和分支，转为 rejected）")
    s.add_argument("id"); s.add_argument("--comment", default=""); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).abandon(a.id, a.comment)))

    s = sub.add_parser("push", help="重新推送：合并时没推送成功（标了未推送）的条目，把临时分支和开发分支推送到远程")
    s.add_argument("id"); s.add_argument("--note", default="")
    s.set_defaults(fn=lambda a: _human(lambda: print(make_workflow(False, False).repush(a.id, a.note))))

    s = sub.add_parser("resume", help="把 blocked 的需求改回某个状态")
    s.add_argument("id"); s.add_argument("--to", default="", help="不写：从卡住时的状态恢复")
    s.add_argument("--note", default="")
    s.add_argument("--reset-counters", action="store_true"); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).resume(a.id, a.to, a.note, a.reset_counters)))

    s = sub.add_parser("rewind", help="调试：回退到某个自动步骤并撤销该步及之后的提交，然后可用 step 重跑")
    s.add_argument("id"); s.add_argument("--to", required=True); s.add_argument("--note", default="")
    s.add_argument("--reset-counters", action="store_true")
    s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: make_workflow(a.fake, a.fake_agents).rewind(a.id, a.to, a.note, a.reset_counters)))

    s = sub.add_parser("step", help="只执行该需求当前的一步（调试用）")
    s.add_argument("id"); s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.set_defaults(fn=lambda a: _human(lambda: print_outcome(make_workflow(a.fake, a.fake_agents).step(a.id))))

    s = sub.add_parser("run", help="主循环")
    s.add_argument("--fake", action="store_true"); s.add_argument("--fake-agents", action="store_true")
    s.add_argument("--once", action="store_true", help="一直推进到需要等人或没有任务为止，然后退出")
    s.add_argument("--interval", type=float, default=5.0, help="空闲时的轮询间隔（秒）")
    s.set_defaults(fn=cmd_run)

    a = p.parse_args()
    if a.home:                                   # everything below reads the home through the environment
        os.environ["REQ_PIPELINE_HOME"] = a.home
    a.fn(a)


TICK_ATTEMPTS, TICK_RETRY_S = 3, 2.0


def run_loop(wf, lock_path, flag, once: bool, interval: float, out=print, updated=None, refresh=None, hold=None) -> str:
    """Advance the pipeline. With once=True: until it needs a human or is idle, then return "". A review that will be
    approved automatically and a task paused at an account's limit (wf.next_auto_approve_s) are not a stop: the loop
    keeps polling until they go on.

    Handshake with `kick`: kick writes `flag`, then starts a loop only if none holds the lock. A loop
    that is just finishing when kick looks would be missed, so after releasing the lock the loop checks
    the flag and, if kick left one, takes another pass.

    `updated()` is asked before every step: when it says the program code changed (and the new code loads), the loop
    returns "updated" between two steps, never inside one, with the lock released; cmd_run then starts a loop
    running the new code.

    `refresh()` is called before every step as well: it reloads the project settings when they changed on disk (a
    project registered, edited or renamed on the page while the loop runs) and returns what to print, or "".

    `hold()` is asked before every step too: while it returns a reason (the page is about to replace an agent's program,
    cli_update.py), the loop gives the lock back between two steps and waits, then goes on.
    """
    while True:
        why = hold() if hold else ""
        if why:
            out(f"{time.strftime('%H:%M:%S')}  {why}：在两步之间等待")
            while hold():
                time.sleep(0.5)
        with InstanceLock(lock_path):
            flag.unlink(missing_ok=True)
            errors = 0
            waiting_said = held = False
            while True:
                if updated and updated():
                    out(f"{time.strftime('%H:%M:%S')}  程序代码已更新：在两步之间停下，换用新代码继续")
                    return "updated"
                if hold and hold():
                    held = True
                    break                           # lock released; waits at the top, then takes it again
                try:
                    said = refresh() if refresh else ""
                    if said:
                        out(f"{time.strftime('%H:%M:%S')}  {said}")
                    what = wf.tick()
                    errors = 0
                except Exception as e:           # an I/O hiccup must not end the loop silently (lesson 29)
                    import traceback
                    errors += 1
                    out(f"{time.strftime('%H:%M:%S')}  出错（第 {errors} 次）：{type(e).__name__}: {e}\n"
                        + traceback.format_exc())
                    if errors >= TICK_ATTEMPTS:
                        raise
                    time.sleep(TICK_RETRY_S)
                    continue
                if what:
                    out(f"{time.strftime('%H:%M:%S')}  {what}")
                    waiting_said = False
                    continue
                wait = wf.next_auto_approve_s() if hasattr(wf, "next_auto_approve_s") else None
                if once and wait is None:
                    break
                if wait is not None and not waiting_said:
                    said = wf.waiting_for() if hasattr(wf, "waiting_for") else ""
                    out(f"{time.strftime('%H:%M:%S')}  " + (said or f"待审核：约 {wait / 60:.0f} 分钟后无人审核将自动通过，期间继续等待"))
                    waiting_said = True
                time.sleep(interval)
        if not held and not flag.exists():
            return ""


def code_updated(check_code=None):
    """For run_loop: True once the program code on disk differs from the code this loop started with and the new
    code loads. A broken update is reported once and the loop carries on with the code it has."""
    from orchestrator import launcher, version
    check_code = check_code or launcher.check_code
    version.started()
    seen = {"bad": ""}

    def updated() -> bool:
        if not version.changed():
            return False
        now = version.fingerprint()
        if seen["bad"] == now:
            return False
        problem = check_code()
        if problem:
            seen["bad"] = now
            print(f"{time.strftime('%H:%M:%S')}  程序代码已更新，但新代码加载失败，继续用当前代码运行：\n{problem}", flush=True)
            return False
        return True
    return updated


def loop_configs(sched) -> list:
    """The settings the loop's workflow, executor, agent steps and boards hold (each loaded its own copy)."""
    ex = getattr(sched.wf, "ex", None)
    found = [getattr(ex, "cfg", None), getattr(getattr(ex, "agent_steps", None), "cfg", None)]
    for b in sched.boards:
        found += [getattr(b, "cfg", None), getattr(getattr(b, "scripts", None), "cfg", None)]
    return [c for c in found if isinstance(c, dict)]


def cmd_run(a) -> None:
    from orchestrator import cli_update
    from orchestrator.scheduler import Scheduler
    wf = make_workflow(a.fake, a.fake_agents)
    sched = Scheduler(wf, make_design_flow(a.fake or a.fake_agents), make_verify_flow(a.fake or a.fake_agents),
                      make_integrate_flow(a.fake or a.fake_agents))
    why = run_loop(sched, home().lock, home().runs / "kick.flag", a.once, a.interval, out=lambda s: print(s, flush=True),
                   updated=code_updated(), refresh=config_refresher(*loop_configs(sched)),
                   hold=lambda: cli_update.hold_reason(home()))
    if why == "updated":
        if a.once:                              # the background loop (kick): its successor runs the new code
            from orchestrator.launcher import spawn_detached
            log = home().runs / f"loop-{time.strftime('%Y%m%d-%H%M%S')}.log"
            proc = spawn_detached([sys.executable, "-m", "orchestrator", *sys.argv[1:]], log,
                                  {**os.environ, "PYTHONIOENCODING": "utf-8", "REQ_PIPELINE_HOME": str(home().root)})
            print(f"{time.strftime('%H:%M:%S')}  已用新代码启动编排程序（pid {proc.pid}），日志：{log}", flush=True)
        else:
            print(f"{time.strftime('%H:%M:%S')}  程序代码已更新：请重新运行 run", flush=True)
        return
    waiting = [f"{r['id']} {dict(pending_approval='待审核（不会自动通过）', blocked='blocked').get(r['status'])}"
               for r in wf.store.all() if r["status"] in ("pending_approval", "blocked")]
    from orchestrator.integrate import IntegrateStore
    waiting += [f"{t['id']} {dict(pending_confirm='待确认合入', blocked='需人工介入', it_review='待审核测试问题').get(t['status'])}"
                for t in IntegrateStore(home()).all() if t["status"] in ("pending_confirm", "blocked", "it_review")]
    print(f"{time.strftime('%H:%M:%S')}  停止：" + ("等待人工：" + "，".join(waiting) if waiting else "队列已空"), flush=True)


if __name__ == "__main__":
    main()
