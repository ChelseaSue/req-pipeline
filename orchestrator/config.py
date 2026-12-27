"""Where things live.

CODE_ROOT  the program itself (this repo, or later the installed skill folder). Read-only at run time,
           replaced on upgrade: prompts/, schemas/, config/projects.example.yaml.
HOME       the user's working data, kept across upgrades:
             projects.yaml       target projects, agents, timeouts
             models.yaml         model and reasoning effort per stage (the page 模型设置; see models.py)
             requirements/       REQ-xxx.json (only the orchestrator writes them)
             runs/               logs per requirement, events.jsonl, the instance lock
             private/proposals/  design proposals (paths never shown to the other agent before review)
           Chosen by --home, else $REQ_PIPELINE_HOME, else ~/.req-pipeline.
One HOME holds one serial queue across all its projects (requirement ids are global within it).
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CODE_ROOT = Path(__file__).resolve().parent.parent
ROOT = CODE_ROOT                     # backwards-compatible name for the program folder
EXAMPLE_CONFIG = CODE_ROOT / "config" / "projects.example.yaml"


@dataclass(frozen=True)
class Home:
    root: Path

    @property
    def config(self) -> Path: return self.root / "projects.yaml"
    @property
    def models(self) -> Path: return self.root / "models.yaml"                  # 模型设置 (models.py)
    @property
    def requirements(self) -> Path: return self.root / "requirements"
    @property
    def runs(self) -> Path: return self.root / "runs"
    @property
    def events(self) -> Path: return self.runs / "events.jsonl"
    @property
    def lock(self) -> Path: return self.runs / "orchestrator.lock"
    @property
    def proposals(self) -> Path: return self.root / "private" / "proposals"
    @property
    def attachments(self) -> Path: return self.root / "attachments"             # attachments/<id>/<file>
    @property
    def ui_state(self) -> Path: return self.root / "ui_state.json"              # web page conveniences (last folder)
    @property
    def designs(self) -> Path: return self.root / "designs"                     # 设计板块: DS-xxx.json
    @property
    def design_decisions(self) -> Path: return self.root / "design_decisions.json"   # remembered scope decisions
    @property
    def design_templates(self) -> Path: return self.root / "design_templates.json"   # company forms used last
    @property
    def verifies(self) -> Path: return self.root / "verifies"                   # 验证板块: UT-xxx.json / IT-xxx.json
    @property
    def verify_settings(self) -> Path: return self.root / "verify_settings.json"   # remembered templates, people
    @property
    def integrations(self) -> Path: return self.root / "integrations"           # 集成板块: IN-xxx.json
    @property
    def projects_dir(self) -> Path: return self.root / "projects"       # one <name>.yaml per project registered from the web page


def home(override: str | Path | None = None) -> Home:
    raw = override or os.environ.get("REQ_PIPELINE_HOME") or (Path.home() / ".req-pipeline")
    return Home(Path(raw).expanduser().resolve())


def init_home(h: Home) -> bool:
    """Create the folder layout; copy the example config if there is none. Returns True if created."""
    for d in (h.requirements, h.runs, h.proposals):
        d.mkdir(parents=True, exist_ok=True)
    if h.config.exists():
        return False
    shutil.copyfile(EXAMPLE_CONFIG, h.config)
    return True


def load_config(path: Path | None = None) -> dict[str, Any]:
    """projects.yaml, plus every <home>/projects/<name>.yaml registered from the web page.

    A project written by hand in projects.yaml wins over a registered file of the same name.
    """
    p = Path(path) if path else home().config
    if not p.exists():
        raise SystemExit(f"找不到配置 {p}；先运行 python -m orchestrator init，再按实际工程修改")
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    projects = dict(cfg.get("projects") or {})
    for extra in sorted((p.parent / "projects").glob("*.yaml")):
        with open(extra, encoding="utf-8") as f:
            entry = yaml.safe_load(f) or {}
        projects.setdefault(extra.stem, entry)
    from orchestrator.projects import default_worktree_root, same_path
    repos = [e["repo"] for e in projects.values() if isinstance(e, dict) and e.get("repo")]
    for name, entry in projects.items():             # optional setting: the default folder when left empty
        if isinstance(entry, dict) and entry.get("repo") and not entry.get("worktree_root"):
            # named after the repository; after the project when the repository has several (one per branch,
            # 2026-12-24): one folder holds one project's build wrapper (_build) and snapshots
            shared = sum(1 for r in repos if same_path(r, entry["repo"])) > 1
            entry["worktree_root"] = default_worktree_root(name if shared else Path(entry["repo"]).name).as_posix()
    cfg["projects"] = projects
    from orchestrator import models
    cfg["models"] = models.load(p.parent / "models.yaml")
    return cfg


def config_signature(path: Path | None = None) -> tuple:
    """Changes whenever projects.yaml, models.yaml or a project registered from the web page is written, added, renamed
    or removed: the loop reloads the settings then (it holds them from its start)."""
    p = Path(path) if path else home().config
    files = [p, p.parent / "models.yaml", *sorted((p.parent / "projects").glob("*.yaml"))]
    out = []
    for f in files:
        try:
            st = f.stat()
            out.append((f.name, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((f.name, None, None))
    return tuple(out)


def config_refresher(*cfgs: dict[str, Any] | None, path: Path | None = None):
    """For the loop: a function that reloads the settings into `cfgs` in place (the workflow, its executor and the
    boards each hold one; in place, so everything that keeps a reference sees the new ones) when
    config_signature changed. A file that does not load is reported once; the settings in use stay."""
    targets = [c for c in {id(c): c for c in cfgs if c is not None}.values()]
    seen = {"sig": config_signature(path)}

    def refresh() -> str:
        sig = config_signature(path)
        if sig == seen["sig"]:
            return ""
        seen["sig"] = sig
        try:
            new = load_config(path)
        except (Exception, SystemExit) as e:          # a half-written or broken file: keep going with what we have
            return f"项目设置读取失败，继续用之前的设置：{e}"
        for c in targets:
            c.clear()
            c.update(new)
        return "项目设置已更新，后面的步骤按新设置执行"
    return refresh
