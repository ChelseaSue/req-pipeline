"""After-install configuration: python -m orchestrator setup   (install.cmd runs it; safe to run again)

1. working directory + projects.yaml (kept when it exists)
2. the domain skills (srs / sad / swdd / swuv / swit) into ~/.claude/skills (and ~/.codex/skills when Codex is used):
   copies from a release's skills/, links to the skills repository in a development checkout (skills_sync)
3. the req-pipeline skill entry: ~/.claude/skills/req-pipeline -> this program folder (a junction, no admin rights)
4. the desktop shortcut "软件研发工作台"
5. cscope on Windows (swdd-generator; downloaded from MSYS2 when missing, see cscope_tool)
6. doctor
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from orchestrator.config import CODE_ROOT, Home, init_home


def link_skill_entry(entry: Path, target: Path = CODE_ROOT) -> str:
    """Make `entry` point at `target`. An entry pointing elsewhere is renamed to <name>.bak-<time> first."""
    entry.parent.mkdir(parents=True, exist_ok=True)
    if entry.exists():
        try:
            if entry.resolve() == target.resolve():
                return f"skill 入口已就绪：{entry} → {target}"
        except OSError:
            pass
    if os.path.lexists(entry):                      # another folder, another copy, or a dangling link
        backup = entry.with_name(f"{entry.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        os.rename(entry, backup)
        moved = f"（原来的已改名为 {backup.name}）"
    else:
        moved = ""
    if os.name == "nt":
        p = subprocess.run(["cmd", "/c", "mklink", "/J", str(entry), str(target)], capture_output=True, text=True,
                           encoding="mbcs", errors="replace")
        if p.returncode != 0:
            raise RuntimeError(f"创建 skill 入口失败：{(p.stderr or p.stdout).strip()}")
    else:
        os.symlink(target, entry, target_is_directory=True)
    return f"已创建 skill 入口：{entry} → {target}{moved}"


def run(h: Home, *, skills: bool = True, shortcut: bool = True, cscope: bool = True) -> list[str]:
    from orchestrator import doctor, skills_sync
    out = []
    created = init_home(h)
    out.append(f"工作目录：{h.root}" + ("（已生成 projects.yaml，请按 安装与使用说明 §4 修改 agent 配置）" if created else "（已存在，未改动）"))
    if skills:
        uses_codex = False
        try:
            from orchestrator.config import load_config
            uses_codex = any(isinstance(a, dict) and a.get("cli") == "codex"
                             for a in (load_config(h.config).get("agents") or {}).values())
        except (SystemExit, Exception):              # noqa: BLE001 - a broken config is reported by doctor
            pass
        if not uses_codex and not (Path.home() / ".codex").exists():
            out.append("没有使用 Codex，只安装 Claude 的 skills")
        for line in skills_sync.sync(h, agents=None if uses_codex or (Path.home() / ".codex").exists() else {"claude"}):
            out.append("skills  " + line)
        out.append(link_skill_entry(doctor.skill_entry_path()))
    if shortcut and os.name == "nt":
        from orchestrator.launcher import create_shortcut
        out.append(f"桌面快捷方式：{create_shortcut(h)}")
    if cscope and os.name == "nt":
        from orchestrator import cscope_tool
        ok, why = cscope_tool.check()
        if ok:
            out.append(f"cscope 已就绪：{why}")
        else:
            try:
                out += ["cscope  " + x for x in cscope_tool.install()]
            except cscope_tool.CscopeError as e:
                out.append(f"cscope 未安装（生成软件详细设计必需，其他功能不受影响；任务开始时会再自动安装一次）：{e}")
    return out
