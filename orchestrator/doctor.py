"""Environment self-check: python -m orchestrator doctor

Lists every prerequisite with ✔ / ⚠ / ✖ and how to fix it. Exit code 1 when anything required (✖) is missing.
Only versions are checked for the agent CLIs; whether you are logged in is not (see 安装与使用说明 §3).
"""
from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from orchestrator.config import CODE_ROOT, Home

OK, WARN, FAIL = "ok", "warn", "fail"
MARK = {OK: "✔", WARN: "⚠", FAIL: "✖"}
PY_MIN = (3, 11)
MODULES = ("yaml", "jsonschema", "nicegui", "openpyxl", "mammoth", "markdownify")


@dataclass
class Item:
    group: str
    name: str
    state: str
    detail: str = ""
    fix: str = ""


def _version(cmd: list[str], which: Callable[[str], str | None]) -> str | None:
    """First output line of `<tool> --version`, or None when the tool is not on PATH."""
    exe = which(cmd[0])
    if not exe:
        return None
    try:
        p = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return "（已安装，版本未知）"
    lines = [x.strip() for x in (p.stdout or p.stderr or "").splitlines() if x.strip()]
    line = next((x for x in lines if any(ch.isdigit() for ch in x)), lines[0] if lines else "（已安装）")
    return line[:80]                                  # ceedling prints a banner before its version


def _vtuple(text: str) -> tuple[int, ...]:
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else ()


def codex_behind(cli_version: str, cache: Path | None = None) -> str:
    """The Codex client version that last fetched the model list (~/.codex/models_cache.json) when the command-line
    codex is older than it, else "". BUG-002: the npm codex 0.172.0 could not use gpt-6.3-astra, which the VS Code
    extension's 0.177.4 listed and ran."""
    import json
    cache = cache or Path.home() / ".codex" / "models_cache.json"
    try:
        client = json.loads(cache.read_text(encoding="utf-8")).get("client_version") or ""
    except (OSError, ValueError):
        return ""
    have, seen = _vtuple(cli_version), _vtuple(client)
    return client if have and seen and have < seen else ""


TOOLS = [  # group, name, command, state when missing, how to fix
    ("基础", "git", ["git", "--version"], FAIL, "安装 Git for Windows：https://git-scm.com"),
    ("单元验证工具链", "gcc", ["gcc", "--version"], WARN, "安装 MinGW-w64（gcc 14+），并把 bin 加入 PATH"),
    ("单元验证工具链", "ruby", ["ruby", "--version"], WARN, "安装 Ruby（RubyInstaller for Windows）"),
    ("单元验证工具链", "ceedling", ["ceedling", "version"], WARN, "gem install ceedling"),
    ("单元验证工具链", "gcovr", ["gcovr", "--version"], WARN, "pip install gcovr（装在系统 Python 里，需在 PATH 上）"),
    ("单元验证工具链", "cppcheck", ["cppcheck", "--version"], WARN, "安装 cppcheck 2.x，并把安装目录加入 PATH"),
]


def check(h: Home, which: Callable[[str], str | None] = shutil.which,
          import_module: Callable = importlib.import_module) -> list[Item]:
    items: list[Item] = []
    add = lambda *a: items.append(Item(*a))

    # ---- Python and its packages
    v = sys.version_info
    add("基础", "Python", OK if v[:2] >= PY_MIN else FAIL, f"{v.major}.{v.minor}.{v.micro}（{sys.executable}）",
        "" if v[:2] >= PY_MIN else f"需要 Python {PY_MIN[0]}.{PY_MIN[1]} 以上")
    missing = []
    for m in MODULES:
        try:
            import_module(m)
        except ImportError:
            missing.append(m)
    add("基础", "Python 依赖", FAIL if missing else OK, "缺少：" + "、".join(missing) if missing else "齐全",
        f"重新运行 install.cmd，或：{Path(sys.executable).name} -m pip install -r requirements.txt" if missing else "")

    # ---- command-line tools
    for group, name, cmd, missing_state, fix in TOOLS:
        ver = _version(cmd, which)
        add(group, name, OK if ver else missing_state, ver or "未找到", "" if ver else fix)

    # ---- agents (from the configuration)
    cfg = None
    if h.config.exists():
        try:
            from orchestrator.config import load_config
            cfg = load_config(h.config)
        except (SystemExit, Exception) as e:          # noqa: BLE001 - report, do not crash
            add("工作目录", "projects.yaml", FAIL, f"无法解析：{e}", f"修正 {h.config}")
    clis = {"claude"} | {a.get("cli", "claude") for a in ((cfg or {}).get("agents") or {}).values() if isinstance(a, dict)}
    for cli in sorted(clis):
        ver = _version([cli, "--version"], which)
        fix = {"claude": "npm install -g @anthropic-ai/claude-code，然后运行一次 claude 完成登录",
               "codex": "npm install -g @openai/codex，然后运行一次 codex 完成登录；没有 Codex 时把 agent2 改成 {cli: claude}"
               }.get(cli, f"安装 {cli}")
        add("agent", f"{cli} CLI", OK if ver else FAIL, ver or "未找到", "" if ver else fix)
        if cli == "codex" and ver:
            behind = codex_behind(ver)
            if behind:
                add("agent", "codex CLI 版本", WARN, f"命令行版 {ver} 比本机 Codex 客户端（VS Code 扩展 / 桌面版）用的 {behind} 旧，"
                    "新模型（如 gpt-6.3-astra）可能用不了，agent2 步骤会报\"model is not supported\"",
                    "npm install -g @openai/codex@latest")

    # ---- optional
    from orchestrator import docconv, launcher
    pandoc = docconv.pandoc_path()
    add("可选", "pandoc", OK if pandoc else WARN, pandoc or "未安装（Word 转 Markdown 用内置转换器）",
        "" if pandoc else "需要更好的 Word 转换效果时：pip install pypandoc_binary")
    edge = launcher._edge()
    add("可选", "Microsoft Edge", OK if edge else WARN, edge or "未找到（软件研发工作台改用默认浏览器打开）")

    # ---- working directory and projects
    if not h.config.exists():
        add("工作目录", "projects.yaml", FAIL, f"不存在：{h.config}", "运行 req setup（或 req init）")
    elif cfg is not None:
        add("工作目录", "projects.yaml", OK, str(h.config))
        projects_cfg = cfg.get("projects") or {}
        if not projects_cfg:
            add("工作目录", "工程", WARN, "还没有登记工程", "打开软件研发工作台 → 项目信息 → 选择目录")
        from orchestrator.projects import validate_project
        for name, entry in projects_cfg.items():
            problems = validate_project(entry)
            add("工作目录", f"工程 {name}", FAIL if problems else OK, "；".join(problems) or entry.get("repo", ""),
                "在软件研发工作台的项目信息页修改，或编辑 projects.yaml" if problems else "")

    # ---- skills
    from orchestrator import skills_sync
    agents = {"claude", "program"} | ({"codex"} if "codex" in clis else set())
    repo = skills_sync.skills_repo()
    # a development checkout links everything to the skills repository (2026-12-26); a release has copies
    names = {"differs": "与源不一致", "missing": "未安装", "elsewhere": "联接到别处", "same": "是副本，不是联接"}
    ok_states = ("linked",) if repo else ("same",)
    bad = [f"{agent}/{skill}（{names[state]}）" for agent, skill, state in skills_sync.check(repo)
           if agent in agents and skill in skills_sync.BUNDLED and state not in ok_states]
    add("skills", "领域 skill（srs/sad/swdd/swuv/swit）", FAIL if bad else OK,
        "；".join(bad) or (f"都联接到 skills 仓库 {repo}" if repo else "已安装且一致"),
        "运行 req setup（或 req skills sync）" if bad else "")
    entry = skill_entry_path()
    state, detail = _entry_state(entry)
    add("skills", "req-pipeline skill 入口", state, detail, "" if state == OK else "运行 req setup")

    # ---- 设计板块: Word output (rendering diagrams, .doc templates); Markdown works without these
    from orchestrator.design import gen_tools_status, tools_status
    for tool, ok, note in tools_status(h, cfg or {}):
        add("设计板块（Word 输出）", tool, OK if ok else WARN, note,
            "" if ok else "只影响设计板块的 Word 输出，Markdown 不受影响")
    for tool, ok, note in gen_tools_status(""):
        add("设计板块（软件详细设计）", tool, OK if ok else WARN, note, "")

    # ---- desktop shortcut
    lnk = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "软件研发工作台.lnk"
    add("软件研发工作台", "桌面快捷方式", OK if lnk.exists() else WARN, str(lnk) if lnk.exists() else "未创建",
        "" if lnk.exists() else "运行 req shortcut")
    return items


def skill_entry_path() -> Path:
    return Path.home() / ".claude" / "skills" / "req-pipeline"


def _entry_state(entry: Path) -> tuple[str, str]:
    if not entry.exists():
        return FAIL, f"未安装：{entry}"
    try:
        same = entry.resolve() == CODE_ROOT.resolve()
    except OSError:
        same = False
    if same:
        return OK, f"{entry} → {CODE_ROOT}"
    if (entry / "SKILL.md").exists():
        return WARN, f"{entry} 指向另一份程序目录（{entry.resolve()}）"
    return FAIL, f"{entry} 不是 req-pipeline 程序目录"


def report(items: list[Item]) -> tuple[str, int]:
    """Text report and exit code (1 when anything required is missing)."""
    lines, group = [], None
    for it in items:
        if it.group != group:
            group = it.group
            lines.append(f"\n[{group}]")
        lines.append(f"  {MARK[it.state]} {it.name}：{it.detail}" + (f"\n      → {it.fix}" if it.fix else ""))
    fails = sum(it.state == FAIL for it in items)
    warns = sum(it.state == WARN for it in items)
    lines.append(f"\n结论：{'✖ 有 %d 项必需条件不满足' % fails if fails else '✔ 必需条件都满足'}"
                 + (f"，{warns} 项提醒" if warns else ""))
    return "\n".join(lines).lstrip("\n"), 1 if fails else 0
