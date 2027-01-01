"""验证板块 (user request 2026-12-19): software unit tests (SWE.4, skill swuv) as tasks UT-xxx and software
integration tests (SWE.5, skill swit) as tasks IT-xxx; 软件合格性测试 (SWE.6) is a placeholder page only.

Rules the user set:
- the work space and the deliverables go to <当前工程>/aspice/swe.4/<模块>/ (unit tests) and <当前工程>/aspice/swe.5/
  (integration tests); nothing is committed, like the design board;
- a unit test needs the module's SWDD: a module without one cannot be submitted (no degraded mode);
- the integration test mode (first run / SAD changed / unchanged) is detected by script, a regression is asked for
  with a switch; the SAD components are matched to source folders by script, a person picks the ones it misses;
- one page per kind is configured and queued in one step; tasks share the processing slot (scheduler.Scheduler);
- a failing test does not fail the task: it ends 已完成 with the verdict 未通过 and the defects; only an agent error or
  missing result files fail it.

States: draft -> queued -> gen_ut (one agent run per module) / gen_it -> export (the workbench reads the result files
and runs the gates itself) -> done; failed (failed_step), cancelled.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from orchestrator import control, gitops, projects, quota, task_inputs
from orchestrator.agents import fail_text
from orchestrator.config import CODE_ROOT, Home
from orchestrator.design import LAYOUT, SRC_EXTS, ActionError, code_folders, doc_names, find_modules, is_output, modules_by_origin  # noqa: F401
from orchestrator.models import run_fields
from orchestrator.store import _atomic_write, _read, now_iso, safe_filename

SKILLS = CODE_ROOT / "skills"
KIND_TITLE = {"ut": "软件单元测试", "it": "软件集成测试", "qt": "软件合格性测试"}
KIND_SWE = {"ut": "SWE.4", "it": "SWE.5", "qt": "SWE.6"}
KIND_SKILL = {"ut": "swuv", "it": "swit"}
CREATABLE = ("ut", "it")                         # 软件合格性测试: a placeholder page (user decision 2026-12-19)
PREFIX = {"ut": "UT", "it": "IT"}
GEN = {"ut": "gen_ut", "it": "gen_it"}
AUTO = ("gen_ut", "gen_it", "export")
TERMINAL = ("done", "cancelled")
STATUS_LABEL = {"draft": "待提交", "queued": "排队中", "gen_ut": "单元测试中", "gen_it": "集成测试中", "export": "核验结果",
                "done": "已完成", "failed": "执行失败", "paused": "已暂停", "cancelled": "已取消"}
STATUS_TONE = {"draft": "amber", "queued": "grey", "gen_ut": "blue", "gen_it": "blue", "export": "blue", "done": "green",
               "failed": "red", "paused": "purple", "cancelled": "grey"}
ID_RE = re.compile(r"^(UT|IT)-(\d+)\.json$")
OUT = {kind: projects.ASPICE_OUT[kind] for kind in ("ut", "it")}   # under the 当前工程 (user rule 2026-12-19)
SWDD_OUT = projects.DEFAULT_SWDD_DIR             # where 设计 → 软件详细设计 writes the SWDD of a module
DEFAULT_TIMEOUT_S = {"gen_ut": 7200, "gen_it": 14400}
ASIL = ("QM", "A", "B", "C", "D")
LANGUAGES = {"zh": "中文", "en": "英文", "bilingual": "中英双语"}
PEOPLE = {"author": "作者", "tester": "测试人员", "reviewer": "评审人", "approver": "批准人"}
# company templates, recognised by their document names (doc_names.py), not their form numbers (user, 2026-12-20)
UT_TEMPLATES = {"case": ("ut_cases", "软件单元测试用例模板"), "report": ("ut_report", "软件单元测试报告模板"),
                "trace": ("ut_trace", "软件单元测试追溯矩阵模板")}
STRATEGY_KIND = "ut_strategy"
# what swit writes per mode (swit/scripts/check.py DUE) and the file name keys of swit_project.json output.names
IT_DUE = {"full": ("strategy", "guide", "cases", "trace", "record", "report"),
          "sad-change": ("strategy", "guide", "cases", "trace", "record", "report"),
          "execute": ("record", "report"), "regression": ("regression", "report")}
# the documents, by name (no company form numbers, user 2026-12-20); the keys are swit's
IT_DOC = {"strategy": "测试策略", "guide": "测试指南", "cases": "测试用例", "trace": "追溯矩阵",
          "record": "测试记录", "regression": "回归测试记录", "report": "测试报告"}
MODE_TEXT = {"full": "首次测试（没有基线，输出全套文档）", "sad-change": "架构变更（SAD 锚点有变化，增量更新文档）",
             "execute": "常规执行（SAD 没有变化，复用用例库）", "regression": "回归测试（按上一轮记录选用例）"}


def out_dir(task: dict[str, Any]) -> str:
    return (task.get("out_dir") or "").strip()


def default_out(base: str | Path, kind: str) -> str:
    return (Path(base) / OUT[kind]).as_posix() if str(base).strip() else ""


def project_out(project: dict[str, Any], kind: str) -> str:
    """The output folder from 项目信息 (user request 2026-12-23): 软件单元测试 / 软件集成测试, absolute."""
    rel = projects.unit_test_root(project) if kind == "ut" else projects.it_root(project)
    return projects.abs_dir(project, rel)


def bind_project(task: dict[str, Any], project: dict[str, Any] | None) -> dict[str, Any]:
    """Point a verification task at its project's 项目信息 (user request 2026-12-23): the root is the repository,
    the output is 软件单元测试 / 软件集成测试, an integration test's SAD is the registered one. Done on the page and
    again when the task starts. A task without a registered project keeps its own paths.
    Once the task has its worktree (task["work"], 2026-12-24) every path is in there, not in the repository folder."""
    repo = (project or {}).get("repo") or ""
    if not repo or task.get("kind") not in OUT:
        return task
    root = (task.get("work") or {}).get("worktree") or repo
    here = {**project, "repo": root}                 # the registered relative paths, in the task's own checkout
    task["root"], task["out_dir"] = Path(root).as_posix(), project_out(here, task["kind"])
    if root != repo:                                 # modules / SWDD chosen in the repository folder: the same there
        task["inputs"] = projects.into_worktree(task.get("inputs") or {}, repo, root)
    if task["kind"] == "it":
        f = projects.doc_file(here, "sad")
        task.setdefault("inputs", {})["sad"] = {"paths": [f] if f else [], "candidates": [],
                                                "source": "项目信息" if f else ""}
    return task


def _walk(root: Path, exts: tuple[str, ...], limit: int = 20_000) -> list[Path]:
    """Files with these extensions under `root`, build output folders included (a map file lives in Debug/), but
    not version control, dependency or test-tool folders."""
    out: list[Path] = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".") and d.lower() not in ("node_modules", "cmock", "unity",
                                                                                   "__pycache__", "swit_ws")]
        out += [Path(dp) / f for f in fns if f.lower().endswith(exts)]
        if len(out) > limit:
            break
    return out


def _settings(h: Home) -> dict[str, Any]:
    try:
        return json.loads(h.verify_settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def remembered(h: Home, key: str, default: Any = None) -> Any:
    """Things kept between tasks: template paths (company templates live outside the projects), people per root."""
    return _settings(h).get(key, default)


def remember(h: Home, key: str, value: Any) -> None:
    data = _settings(h)
    data[key] = value
    h.verify_settings.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(h.verify_settings, json.dumps(data, ensure_ascii=False, indent=2))


def root_key(root: str) -> str:
    return Path(root or "").as_posix().lower()


# ------------------------------------------------------------------ unit tests: what the page finds
def is_swdd_name(name: str) -> bool:
    n = name.lower()
    return n.endswith(".md") and not n.endswith(".rendered.md") and (
        "software_detailed_design" in n or "swdd" in n or "详细设计" in n)


def swdd_unusable(path: str | Path) -> str:
    """Why a file chosen by hand cannot be a module's SWDD ("" when it can): swuv derives the cases from the flow
    charts in the Markdown source, which the Word file and the rendered copy have only as pictures."""
    n = Path(path).name.lower()
    if n.endswith(".rendered.md"):
        return "这是转换 Word 用的中间文件，流程图已经变成图片；请选同一目录里不带 .rendered 的 .md 文件"
    if not n.endswith(".md"):
        return "单元测试要从 Markdown 版详细设计里读流程图的分支，请选 .md 文件（和 Word 版在同一目录）"
    return ""


def swdd_base(project: dict[str, Any] | None) -> str:
    """The project's 软件详细设计 folder in its working copy ("" without a project). Asks git when the setting is empty:
    ask once for all modules, not once each (lesson 174)."""
    if not (project and project.get("repo")):
        return ""
    return projects.abs_dir(project, projects.swdd_dir(project, project["repo"], project.get("target_branch") or ""))


def find_swdd(root: str | Path, module: str, project: dict[str, Any] | None = None, base: str = "") -> list[str]:
    """SWDD candidates of a module. With the project: only <软件详细设计目录>/<模块>/ of 项目信息 (user request
    2026-12-23); `base`: that folder when the caller has it already (swdd_base). Without (a folder that is no
    registered project): <root>/aspice/swe.3/<模块>/ first, then the module's folder under any folder named swdd."""
    root = Path(root)
    hits: list[Path] = []
    if project and project.get("repo"):
        d = Path(base or swdd_base(project)) / module
        return sorted(p.as_posix() for p in d.glob("*.md") if is_swdd_name(p.name)) if d.is_dir() else []
    d = root / SWDD_OUT / module
    if d.is_dir():
        hits += sorted(p for p in d.glob("*.md") if is_swdd_name(p.name))
    swdd_dir = ((project or {}).get("docs") or {}).get("swdd_dir") or ""
    for base in ([root / swdd_dir] if swdd_dir else []) + [root / "docs" / "swdd", root / "swdd"]:
        sub = base / module
        if sub.is_dir():
            hits += sorted(p for p in sub.glob("*.md") if is_swdd_name(p.name))
    return list(dict.fromkeys(p.as_posix() for p in hits))


def find_templates(roots: list[Path], kinds: tuple[str, ...]) -> dict[str, list[str]]:
    """{kind: [files]} of the company templates under these folders, by the documents' names."""
    dn = doc_names()
    out: dict[str, list[str]] = {k: [] for k in kinds}
    for r in roots:
        if not r.is_dir():
            continue
        for p in _walk(r, (".xls", ".xlsx", ".doc", ".docx")):
            if is_output(p, r):
                continue
            k = dn.kind_of(p.name)
            if k in out and p.as_posix() not in out[k]:
                out[k].append(p.as_posix())
    return out


def it_templates(folder: str) -> dict[str, list[str]]:
    """{swit key: [files]} of the integration test templates in the template folder (swit looks only there)."""
    dn = doc_names()
    out: dict[str, list[str]] = {k: [] for k in IT_DOC}
    d = Path(folder) if folder else None
    if d is None or not d.is_dir():
        return out
    for p in sorted(d.iterdir()):
        k = dn.kind_of(p.name) if p.is_file() else ""
        if k.startswith("it_") and k[3:] in out:
            out[k[3:]].append(p.as_posix())
    return out


def scan_ut(h: Home, root: str | Path, project: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modules (the project's module roots when `root` is its folder), each module's SWDD candidates, the templates
    (under the root, else the ones used last time) and the unit verification strategy."""
    root = Path(root)
    res: dict[str, Any] = {"modules": [], "swdd": {}, "templates": {}, "strategy": [], "error": ""}
    if not root.is_dir():
        res["error"] = f"目录不存在：{root}"
        return res
    own = bool(project and project.get("repo") and projects.same_path(project["repo"], root))
    try:
        mods, res["vendor"] = modules_by_origin(root, (project or {}).get("module_roots") if own else None)
        res["modules"] = [m for m in mods if m not in res["vendor"]]
    except OSError as e:
        res["error"] = f"识别模块失败：{e}"
        return res
    base = swdd_base(project) if own else ""
    for m in res["modules"]:
        res["swdd"][Path(m).name] = find_swdd(root, Path(m).name, project if own else None, base)
    found = find_templates([root], tuple(k for k, _ in UT_TEMPLATES.values()) + (STRATEGY_KIND,))
    last = remembered(h, "ut_templates", {}) or {}
    for key, (kind, _) in UT_TEMPLATES.items():
        res["templates"][key] = found[kind] or ([last[key]] if last.get(key) and Path(last[key]).is_file() else [])
    res["strategy"] = found[STRATEGY_KIND]
    return res


# ------------------------------------------------------------------ integration tests: what the page finds
def _swit(script: str, *args: str, timeout: int = 600) -> tuple[int, str]:
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / "swit" / "scripts" / script), *args],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    except subprocess.TimeoutExpired:
        return 124, f"{script} 超过 {timeout} 秒没有结束"
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _parser() -> int:
    """The version of swit's reading rules (PARSER in its model.py): what an older one read is read again."""
    try:
        m = re.search(r"^PARSER = (\d+)", (SKILLS / "swit" / "scripts" / "sad" / "model.py").read_text(encoding="utf-8"), re.M)
    except OSError:
        m = None
    return int(m.group(1)) if m else 0


def _meta(model: Path) -> dict[str, Any]:
    try:
        return json.loads(model.read_text(encoding="utf-8")).get("meta") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def sad_model(h: Home, sad: str | Path) -> dict[str, Any]:
    """The SAD's architecture model by swit's own ingest (components, interfaces, ...), cached per SAD content in
    <home>/runs/_swit_scan/<sha>/. {"components": [...], "error": ""}. Of each component also what the architecture
    says of it: "type", "layer", "requirements", "design" (swit's design_of) and "changed", the number of its new or
    modified interfaces."""
    sad = Path(sad)
    if not sad.is_file():
        return {"components": [], "error": f"SAD 不存在：{sad}"}
    d = h.runs / "_swit_scan" / sha256(sad)[:16]
    model = d / "ws" / "sad" / "arch_model.json"
    if not model.is_file() or _meta(model).get("parser", 1) < _parser():
        d.mkdir(parents=True, exist_ok=True)
        cfg = {"project": {"name": "scan"}, "workspace": (d / "ws").as_posix(), "sad": {"path": sad.as_posix()},
               "templates": {"dir": ""}}
        (d / "swit_project.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        code, out = _swit("swit.py", "ingest", "--project", str(d / "swit_project.json"))
        if code != 0 or not model.is_file():
            return {"components": [], "error": f"swit 解析 SAD 失败：{out[-400:]}"}
    try:
        data = json.loads(model.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"components": [], "error": f"读不了 SAD 解析结果：{e}"}
    changed: dict[str, int] = {}
    for i in data.get("interfaces") or []:
        if i.get("status") in ("new", "modified"):
            changed[i["component"]] = changed.get(i["component"], 0) + 1
    comps = [{"short": c.get("short") or c.get("id") or c.get("name"), "id": c.get("id") or "", "name": c.get("name") or "",
              "type": c.get("type") or "", "layer": c.get("layer") or "", "design": c.get("design") or "",
              "requirements": c.get("requirements") or [], "changed": changed.get(c.get("short"), 0)}
             for c in data.get("components") or []]
    return {"components": [c for c in comps if c["short"]], "model": model.as_posix(), "sha": data.get("meta", {}).get("sha256", ""),
            "error": "" if comps else ("SAD 里没有识别到组件：集成测试要用按公司架构模板结构写的 SAD（有「软件组件 Software Components」章，每个组件一节，"
                      "如「设计 → 软件架构设计」生成的），只有一张组件表的简化 SAD 识别不了")}


def _norm(s: str) -> str:
    s = re.sub(r"[^0-9a-z]", "", (s or "").lower())
    for p in ("swc", "comp", "cmp", "cpt"):
        if s.startswith(p) and len(s) > len(p) + 1:
            s = s[len(p):]
    return s


def _sad_rows(sad: str | Path | None) -> list[list[str]]:
    """The table rows of a SAD (.md or .docx) as lists of cell texts."""
    p = Path(sad) if sad else None
    if p is None or not p.is_file():
        return []
    if p.suffix.lower() == ".md":
        return [[c.strip() for c in line.strip().strip("|").split("|")]
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip().startswith("|")]
    if p.suffix.lower() == ".docx":
        try:
            import docx
            return [[cell.text.strip() for cell in row.cells] for t in docx.Document(str(p)).tables for row in t.rows]
        except Exception:
            return []
    return []


def _folders_by_name(modules: list[str]) -> dict[str, list[str]]:
    """{folder name in lower case: the module folders of that name}. A module that is only a SRC / Inc folder goes by
    its parent's name."""
    out: dict[str, list[str]] = {}
    for m in modules:
        p = Path(m)
        if p.name.lower() in LAYOUT:
            out.setdefault(p.parent.name.lower(), []).append(m)
        out.setdefault(p.name.lower(), []).append(m)
    return out


def _named_modules(row: list[str], folders: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """(module names of a component's table row that are folders, names that are none). The name cell may name several
    (「非易失存储 `NVM` `EEP`」: all of them are the component); another cell counts only when it names a single one."""
    spelled = {Path(m).name for ms in folders.values() for m in ms} | {Path(m).parent.name for ms in folders.values() for m in ms}
    for cells in (row[1], " ".join(row[2:])):
        code = [w.strip() for w in re.findall(r"`([^`]+)`", cells)]
        # code names first (`gpio_hal`, any case), then words spelled exactly like a folder: a signal BUTTON is no module
        hits = list(dict.fromkeys(w for w in code if w.lower() in folders)) \
            or list(dict.fromkeys(w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", cells) if w in spelled and w.lower() in folders))
        first = cells is row[1]
        missing = [w for w in dict.fromkeys(code) if w not in hits and re.fullmatch(r"[A-Za-z_]\w*", w)] if first else []
        if first and (hits or missing) or len(hits) == 1:
            return hits, missing
    return [], []


def _program(dirs: list[str]) -> str:
    """The deepest folder that holds at least four fifths of `dirs`: the program the SAD is about, when the project has
    several (an application and a boot loader with folders of the same names)."""
    count: dict[str, int] = {}
    for d in dirs:
        for up in Path(d).parents:
            count[up.as_posix()] = count.get(up.as_posix(), 0) + 1
    held = [p for p, n in count.items() if n * 5 >= len(dirs) * 4]
    return max(held, key=len) if held else ""


def declared_modules(sad: str | Path | None, comps: list[dict[str, Any]], modules: list[str],
                     vendor: dict[str, str] | None = None) -> dict[str, dict[str, list[str]]]:
    """{component short: {"dirs": source folders, "missing": names that are no folder}} from the SAD's own tables: the
    row of a component (its ID or short name in the first cell) that names module folders, like
    "C-BTN | 按键输入 `button` | ..." (found in the demo-fw run, 2026-12-20: a SAD names components C-BTN while the
    folder is button). A component may be several folders. A name several folders have is the one of the program the
    other components are in, a supplier's folder last, then one among a supplier's folders (its E2E library beside the
    project's own E2E module); still several: left to a person ("missing")."""
    folders, vendor = _folders_by_name(modules), vendor or {}
    rows: dict[str, tuple[list[str], list[str]]] = {}
    for row in _sad_rows(sad):
        key = row[0].strip("`*").strip() if len(row) > 1 else ""
        for c in comps if key else []:
            if key in (c["short"], c.get("id")) and c["short"] not in rows:
                names, missing = _named_modules(row, folders)
                if names or missing:
                    rows[c["short"]] = names, missing
    program = _program([folders[n.lower()][0] for names, _ in rows.values() for n in names if len(folders[n.lower()]) == 1])

    def among_vendor(m: str) -> bool:
        beside = [x for x in modules if x != m and Path(x).parent == Path(m).parent]
        return sum(x in vendor for x in beside) * 2 > len(beside)

    def one(name: str) -> str:
        cands = folders[name.lower()]
        for keep in (lambda m: m.startswith(program + "/"), lambda m: m not in vendor, lambda m: not among_vendor(m)):
            cands = [m for m in cands if keep(m)] or cands
        return cands[0] if len(cands) == 1 else ""
    out = {}
    for short, (names, missing) in rows.items():
        found = {n: one(n) for n in names}
        out[short] = {"dirs": list(dict.fromkeys(d for d in found.values() if d)),
                      "missing": [n for n, d in found.items() if not d] + missing}
    return out


CONFIG_ONLY, BOUGHT, BY_CODE = "只配置", "外购件", "架构文档没写，按代码判断"
BASE_LAYER = re.compile(r"(?i)mcal|amal|微控制器|(^|[^a-z])bsw([^a-z]|$)|基础软件")


def architecture_scope(c: dict[str, Any], origin: str = "") -> tuple[bool, str]:
    """(in the integration test, why) of a component by what the architecture document says of it (user decision
    2026-12-31: the integration test follows the architecture design). BSW / MCAL and bought components that are only
    configured are stubbed; of the ones the architecture changes only the new and modified interfaces are tested.
    `origin`: what the file headers of its folders say, asked only when the document gives neither type nor layer."""
    design = c.get("design")
    if design == "config":
        return False, BOUGHT if c.get("type") == "COTS" and not BASE_LAYER.search(c.get("layer") or "") else CONFIG_ONLY
    if design == "changed":
        return True, f"只测新增和修改的接口（{c['changed']} 个）" if c.get("changed") else "只测新增和修改的接口"
    return (False, f"{origin}：{BY_CODE}") if origin and not design else (True, "")


def match_components(comps: list[dict[str, Any]], modules: list[str], old: list[dict[str, Any]] | None = None,
                     sad: str | Path | None = None, vendor: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Each SAD component with its source folders ("dir", more in "extra_dirs"): the modules the SAD's own component
    table names for it, else the folder of the same name (case, separators and SWC_ / COMP_ prefixes ignored). The SAD
    goes first: a component LIB was given a supplier's folder "lib" (2026-12-31). "missing": modules the SAD names
    that have no folder of their own. What is integrated is the architecture's word (architecture_scope, "why"); the
    file headers decide only where it has none, and which folders of a component taken in are left out ("vendor_dirs").
    Rows a person set keep their choice (rule: a rescan keeps manual choices; "taken": taken in by a person, no folder
    yet); the rest is left for a person to pick."""
    vendor = vendor or {}
    by_name: dict[str, list[str]] = {}
    for m in modules:
        by_name.setdefault(_norm(Path(m).name), []).append(m)
    declared = declared_modules(sad, comps, modules, vendor)
    kept = {r["short"]: r for r in old or [] if r.get("source") in ("手动选择", "不在范围") and not r.get("why")}
    taken = {r["short"] for r in old or [] if r.get("taken")}
    rows = []
    for c in comps:
        if c["short"] in kept:
            r = kept[c["short"]]
            rows.append({**c, "dir": r.get("dir", ""), "source": r["source"],
                         **{k: r[k] for k in ("extra_dirs", "missing", "vendor_dirs") if r.get(k)}})
            continue
        said = declared.get(c["short"])
        if said:
            dirs = said["dirs"]
        else:
            same = next((by_name[k] for k in (_norm(c["short"]), _norm(c["name"]), _norm(c["id"])) if k and k in by_name), [])
            dirs = ([d for d in same if d not in vendor] or same)[:1]
        theirs = [d for d in dirs if d in vendor]
        own = [d for d in dirs if d not in vendor]
        dirs = own or dirs
        row = {**c, "dir": dirs[0] if dirs else "", "source": "脚本匹配" if dirs else ""}
        if dirs[1:]:
            row["extra_dirs"] = dirs[1:]
        if said and said["missing"]:
            row["missing"] = said["missing"]
        if own and theirs:
            row["vendor_dirs"] = theirs
        inside, why = architecture_scope(c, vendor[theirs[0]] if theirs and not own else "")
        if c["short"] in taken:
            row["taken"] = True
        elif not inside:
            row.update(source="不在范围", why=why)
        rows.append(row)
    return rows


def component_dirs(row: dict[str, Any]) -> list[str]:
    return [d for d in (row.get("dir"), *(row.get("extra_dirs") or [])) if d]


def choose_dir(row: dict[str, Any], path: str, add: bool = False) -> None:
    """A person's source folder for a component, in place of the ones it has or one more."""
    dirs = list(dict.fromkeys([*(component_dirs(row) if add else []), Path(path).as_posix()]))
    for k in ("why", "taken", "extra_dirs") + (() if add else ("missing", "vendor_dirs")):
        row.pop(k, None)
    row.update(dir=dirs[0], source="手动选择", **({"extra_dirs": dirs[1:]} if dirs[1:] else {}))


def set_scope(row: dict[str, Any], on: bool) -> None:
    """A person takes a component into the integration (`on`) or out of it; its folders stay known."""
    row.pop("why", None)
    row.pop("taken", None)
    row["source"] = "不在范围" if not on else "手动选择" if row.get("dir") else ""
    if on and not row.get("dir"):
        row["taken"] = True


def left_out(comps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in comps if c.get("source") == "不在范围"]


def _tested(comps: list[dict[str, Any]], model: dict[str, Any]) -> set[str]:
    """The keys of the interfaces that get a case of their own (swit's common.tested_model on this page's scope)."""
    rows, out = {c["short"]: c for c in comps}, {c["short"] for c in left_out(comps)}
    return {i["key"] for i in model.get("interfaces") or [] if i["component"] not in out
            and not ((rows.get(i["component"]) or {}).get("design") == "changed" and i.get("status") not in ("new", "modified"))}


REQ_ID = re.compile(r"(?i)^(软件)?需求\s*(id|编号|标识)|^req(uirement)?\.?\s*id")
TEST_FIELD = re.compile(r"(?i)^(测试|验证)(方式|方法|阶段|级别|手段)?(\s*(test|verif).*)?$|^(test|verification)( (level|method|stage))?s?$")
SWE6 = re.compile(r"(?i)swe\.?\s*6|合格性")


def srs_tests(srs: str | Path | None) -> dict[str, str] | None:
    """{requirement ID: its 测试 field} of an SRS (.md / .docx), one table per requirement or one row each. None: no
    SRS, or no requirement in it."""
    out: dict[str, str] = {}
    now, cols = "", None
    for row in _sad_rows(srs):
        cells = [re.sub(r"[`*]", "", c).strip() for c in row]
        if REQ_ID.match(cells[0]):
            col = next((j for j, c in enumerate(cells) if j and TEST_FIELD.match(c)), 0)
            now, cols = ("", col) if col else (cells[1] if len(cells) > 1 else "", None)
            if now:
                out.setdefault(now, "")
        elif now and len(cells) > 1 and TEST_FIELD.match(cells[0]):
            out[now] = cells[1]
        elif cols and len(cells) > cols and re.fullmatch(r"[\w.-]+-\d+", cells[0]):
            out[cells[0]] = cells[cols]
        elif cols and len(cells) <= cols:
            cols = None
    return out or None


def untested(comps: list[dict[str, Any]], tests: dict[str, str] | None) -> list[dict[str, Any]]:
    """The requirements of components left out that no component taken in implements and whose 测试 field has no
    software qualification test (SWE.6): nobody would test them. [{"id", "components", "test"}]; `test` None: the SRS
    has no such requirement."""
    if tests is None:
        return []
    held = {r for c in comps if c.get("source") != "不在范围" for r in c.get("requirements") or []}
    out: dict[str, dict[str, Any]] = {}
    for c in left_out(comps):
        for r in c.get("requirements") or []:
            if r not in held and not SWE6.search(tests.get(r) or ""):
                out.setdefault(r, {"id": r, "components": [], "test": tests.get(r)})["components"].append(c["short"])
    return list(out.values())


def _with_layout(d: str) -> list[str]:
    """A source folder and its SRC / Inc sub-folders: swit looks for the .c files in the folder itself only."""
    p = Path(d)
    try:
        subs = sorted(x for x in p.iterdir() if x.is_dir() and x.name.lower() in LAYOUT
                      and any(f.suffix.lower() in SRC_EXTS for f in x.iterdir()))
    except OSError:
        subs = []
    return [d, *(x.as_posix() for x in subs)]


def _scope_differs(out: str | Path, model: str | Path | None, comps: list[dict[str, Any]] | None) -> bool:
    """The interfaces to test now are not the ones the workspace has active cases for."""
    if not comps or not model:
        return False
    try:
        cases = json.loads((Path(out) / "swit_ws" / "cases" / "cases.json").read_text(encoding="utf-8"))["cases"]
        want = _tested(comps, json.loads(Path(model).read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError):
        return False
    return want != {c.get("anchor_key") for c in cases if c.get("status") == "Active" and c.get("category") == "interface"}


def detect_mode(out: str | Path, sad: str | Path, model: str | Path | None,
                comps: list[dict[str, Any]] | None = None) -> tuple[str, str]:
    """(mode, why) like `swit.py status`: no baseline -> full; SAD unchanged -> execute; anchors changed ->
    sad-change (only formatting changed -> execute). The components to integrate (`comps`) are not the ones the cases
    were made for -> sad-change too: a component taken in now has no cases yet."""
    mode, why = _mode_by_sad(out, sad, model)
    if mode == "execute" and _scope_differs(out, model, comps):
        return "sad-change", "纳入集成测试的组件或接口和现有用例不一致：补上新纳入的用例，停用不再需要的"
    return mode, why


def _mode_by_sad(out: str | Path, sad: str | Path, model: str | Path | None) -> tuple[str, str]:
    base = Path(out) / "swit_ws" / "baseline" / "arch_model.json"
    if not base.is_file():
        return "full", "还没有基线：这个工程第一次做集成测试"
    try:
        meta = json.loads(base.read_text(encoding="utf-8")).get("meta") or {}
    except (OSError, ValueError):
        return "full", "基线文件读不了，按首次测试处理"
    same = Path(sad).is_file() and meta.get("sha256") == sha256(sad)
    if same and not (model and meta.get("parser", 1) < _parser()):      # read by older rules: compared again
        return "execute", "SAD 与基线相同"
    if not model or not Path(model).is_file():
        return "sad-change", "SAD 文件与基线不同（没能比较架构锚点）"
    diff = Path(model).parent / "diff_vs_baseline.json"
    code, outp = _swit("sad/diff.py", str(base), str(model), "-o", str(diff))
    try:
        changed = json.loads(diff.read_text(encoding="utf-8")).get("changed")
    except (OSError, ValueError):
        changed = True
    if changed:
        return "sad-change", "SAD 的架构锚点与基线不同：" + (outp.splitlines()[-1] if outp else "")
    return "execute", "SAD 与基线相同" if same else "SAD 文件改过，但架构锚点没有变化（只是格式）"


def scan_it(h: Home, root: str | Path, project: dict[str, Any] | None = None) -> dict[str, Any]:
    """SAD candidates (<root>/aspice/swe.2, the project's SAD), the SWE.5 template folder (under the root, else the
    one used last time), target map files and the module folders."""
    root = Path(root)
    res: dict[str, Any] = {"sad": [], "templates_dir": [], "map": [], "modules": [], "error": "", "srs_tests": None}
    if not root.is_dir():
        res["error"] = f"目录不存在：{root}"
        return res
    own = bool(project and project.get("repo") and projects.same_path(project["repo"], root))
    sads = []
    configured = ((project or {}).get("docs") or {}).get("sad") if own else ""
    if configured and (root / configured).is_file():
        sads.append((root / configured).as_posix())
    folder = root / "aspice" / "swe.2"
    if folder.is_dir():
        sads += sorted(p.as_posix() for p in folder.iterdir()
                       if p.suffix.lower() in (".md", ".docx", ".doc") and not p.name.endswith(".rendered.md")
                       and not p.name.startswith("~$"))
    md = {Path(p).with_suffix("").as_posix() for p in sads if p.lower().endswith(".md")}
    # the Word file the design board made from a Markdown SAD is the same document: offer the source only
    res["sad"] = list(dict.fromkeys(p for p in sads if p.lower().endswith(".md") or Path(p).with_suffix("").as_posix() not in md))
    found = find_templates([root], ("it_cases", "it_record", "it_report"))
    dirs = sorted({Path(p).parent.as_posix() for k in found for p in found[k]})
    last = remembered(h, "it_templates_dir", "")
    res["templates_dir"] = dirs or ([last] if last and Path(last).is_dir() else [])
    res["map"] = sorted(p.as_posix() for p in _walk(root, (".map",)) if "swit_ws" not in p.as_posix())[:20]
    try:
        res["modules"], res["vendor"] = code_folders(root, (project or {}).get("module_roots") if own else None)
    except OSError as e:
        res["error"] = f"识别源码目录失败：{e}"
    if own:
        res["srs_tests"] = srs_tests(projects.doc_file(project or {}, "srs"))
    return res


def previous_records(store: "VerifyStore", root: str) -> tuple[str, str]:
    """(record of the last finished integration test of this root, the commit it tested) for a regression."""
    for t in reversed(store.all()):
        if t["kind"] != "it" or t["status"] != "done" or root_key(t.get("root", "")) != root_key(root):
            continue
        docs = (t.get("results") or {}).get("deliverables") or {}
        rec = docs.get("regression") or docs.get("record") or ""
        if rec and Path(rec).is_file():
            return rec, (t.get("results") or {}).get("head", "")
    return "", ""


def git_head(root: str | Path) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


# ------------------------------------------------------------------ before a task may be queued
def module_list(task: dict[str, Any]) -> list[tuple[str, str]]:
    paths = ((task.get("inputs") or {}).get("modules") or {}).get("paths") or []
    return [(Path(p).name, Path(p).as_posix()) for p in paths]


def input_rows(task: dict[str, Any]) -> list[dict[str, str]]:
    """Every file and folder chosen for the task (输入文件 on its page)."""
    inputs, s, out = task.get("inputs") or {}, task.get("settings") or {}, []

    def take(key: str, label: str) -> None:
        r = inputs.get(key) or {}
        out.extend(task_inputs.row(label, p, r.get("source", "")) for p in r.get("paths") or [])
    if task["kind"] == "ut":
        for name, path in module_list(task):
            sw = (inputs.get("swdd") or {}).get(name) or {}
            if sw.get("path"):
                out.append(task_inputs.row(f"{name} 的软件详细设计", sw["path"], sw.get("source", "")))
            out.append(task_inputs.row(f"{name} 的源码", path, (inputs.get("modules") or {}).get("source", "")))
        take("strategy", "单元验证策略")
        for key, (_, label) in UT_TEMPLATES.items() if s.get("deliverables") else ():
            take(f"tpl_{key}", label)
        return out
    take("sad", "软件架构设计 SAD")
    take("map", "目标机 map 文件")
    reg = task.get("regression") or {}
    if reg.get("on") and reg.get("previous"):
        out.append(task_inputs.row("上一轮测试记录", reg["previous"]))
    take("templates_dir", "SWE.5 模板目录")
    for c in inputs.get("components") or []:
        if c.get("dir") and c.get("source") != "不在范围":
            out += [task_inputs.row(f"组件 {c['short']} 的源码", d, c.get("source", "")) for d in component_dirs(c)]
    return out


def missing_labels(task: dict[str, Any]) -> list[str]:
    """The optional inputs nothing was chosen for."""
    key, label = ("strategy", "单元验证策略") if task["kind"] == "ut" else ("map", "目标机 map 文件")
    return [] if ((task.get("inputs") or {}).get(key) or {}).get("paths") else [label]


def problems_before_start(task: dict[str, Any]) -> list[str]:
    """Why the task cannot be queued yet (提交并入队 stays disabled)."""
    out = []
    inputs = task.get("inputs") or {}
    if not out_dir(task):
        out.append("没有填输出目录")
    for key, row in inputs.items():
        for p in (row.get("paths") or []) if isinstance(row, dict) else []:
            if not Path(p).exists():
                out.append(f"文件或目录已不存在，请重新选择：{p}")
    if task["kind"] == "ut":
        mods = module_list(task)
        if not mods:
            out.append("请选择要做单元测试的模块")
        seen: dict[str, int] = {}
        for name, _ in mods:
            seen[name.lower()] = seen.get(name.lower(), 0) + 1
            swdd = ((inputs.get("swdd") or {}).get(name) or {}).get("path")
            if not swdd:
                out.append(f"模块 {name} 没有 SWDD：先到「设计 → 软件详细设计」生成，或选择已有的 SWDD 文件")
            elif not Path(swdd).is_file():
                out.append(f"模块 {name} 的 SWDD 已不存在，请重新选择：{swdd}")
        out += [f"模块文件夹同名，结果会写到同一个目录：{n}" for n, c in seen.items() if c > 1]
        s = task.get("settings") or {}
        if s.get("deliverables"):
            for key, (_, label) in UT_TEMPLATES.items():
                if not ((inputs.get(f"tpl_{key}") or {}).get("paths")):
                    out.append(f"输出 Excel 交付物需要{label}")
    elif task["kind"] == "it":
        if not (inputs.get("sad") or {}).get("paths"):
            out.append("缺少必需输入：软件架构设计 SAD")
        folder = next(iter((inputs.get("templates_dir") or {}).get("paths") or []), "")
        if not folder:
            out.append("缺少必需输入：SWE.5 模板目录")
        else:
            mode = "regression" if (task.get("regression") or {}).get("on") else \
                (task.get("settings") or {}).get("mode") or "full"
            have, chosen = it_templates(folder), inputs.get("template_files") or {}
            lacking = [IT_DOC[k] for k in IT_DUE.get(mode, ()) if not have[k]]
            if lacking:
                out.append(f"模板目录里没有找到：{'、'.join(x + '模板' for x in lacking)}")
            several = [IT_DOC[k] for k in IT_DUE.get(mode, ()) if len(have[k]) > 1 and chosen.get(k) not in have[k]]
            if several:
                out.append(f"模板目录里有多份{'、'.join(x + '模板' for x in several)}，请选择用哪一份")
        comps = inputs.get("components") or []
        if (inputs.get("sad") or {}).get("paths") and not comps:
            out.append("SAD 里没有识别到组件，不能做集成测试：请选按公司架构模板结构写的 SAD（有「软件组件」章，每个组件一节），"
                       "没有的话先到「设计 → 软件架构设计」生成")
        left = [c["short"] for c in comps if not c.get("dir") and c.get("source") != "不在范围"]
        if left:
            out.append(f"{len(left)} 个组件没有对应的源码目录，请选择目录或选「不在本次范围」：{'、'.join(left[:8])}"
                       + (" 等" if len(left) > 8 else ""))
        if comps and all(c.get("source") == "不在范围" for c in comps):
            out.append("至少要有一个组件纳入本次集成")
        reg = task.get("regression") or {}
        if reg.get("on") and not reg.get("previous"):
            out.append("回归测试需要上一轮的测试记录或回归测试记录（xlsx）")
        if not (task.get("settings") or {}).get("version", "").strip():
            out.append("请填写被测软件版本")
    return out


# ------------------------------------------------------------------ store
class VerifyStore:
    def __init__(self, h: Home):
        self.h = h
        self.dir = h.verifies
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def path(self, vid: str) -> Path:
        return self.dir / f"{vid}.json"

    def load(self, vid: str) -> dict[str, Any]:
        with self._lock:
            p = self.path(vid)
            if not ID_RE.match(p.name) or not p.exists():
                raise KeyError(f"没有这个验证任务：{vid}")
            return _read(p)

    def save(self, task: dict[str, Any]) -> None:
        with self._lock:
            task["updated_at"] = now_iso()
            _atomic_write(self.path(task["id"]), json.dumps(task, ensure_ascii=False, indent=2))

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [_read(p) for p in self.dir.iterdir() if ID_RE.match(p.name)]
        return sorted(items, key=lambda t: t.get("created_at", ""))

    def create(self, *, kind: str, title: str, root: str, out_dir: str, inputs: dict[str, Any],
               settings: dict[str, Any] | None = None, regression: dict[str, Any] | None = None,
               actor: str = "human", project: str = "") -> dict[str, Any]:
        if kind not in CREATABLE:
            raise ValueError(kind)
        with self._lock:
            nums = [int(m.group(2)) for p in self.dir.iterdir() if (m := ID_RE.match(p.name)) and m.group(1) == PREFIX[kind]]
            vid = f"{PREFIX[kind]}-{(max(nums) + 1) if nums else 1:03d}"
            task = {"id": vid, "kind": kind, "title": title.strip() or Path(root).name, "project": project,
                    "root": Path(root).as_posix() if root else "", "out_dir": Path(out_dir).as_posix() if out_dir else "",
                    "inputs": inputs, "settings": settings or {}, "regression": regression or {}, "status": "draft",
                    "history": [], "runs": [], "results": {}, "created_at": now_iso()}
            self.transition(task, "draft", actor, "新建")
            return task

    def transition(self, task: dict[str, Any], to: str, actor: str, note: str = "") -> None:
        with self._lock:
            frm = task.get("status") if task.get("history") else None
            task["status"] = to
            task["history"].append({"time": now_iso(), "actor": actor, "from": frm, "to": to, "note": note})
            self.save(task)


# ------------------------------------------------------------------ jobs for the agent
UT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "cases", "defects", "coverage_gaps", "notes"],
    "properties": {
        "summary": {"type": "string"}, "cases": {"type": "integer"},
        "defects": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                               "required": ["case", "expected", "actual", "location"],
                                               "properties": {k: {"type": "string"} for k in
                                                              ("case", "expected", "actual", "location")}}},
        "coverage_gaps": {"type": "array", "items": {"type": "string"}}, "notes": {"type": "string"},
    },
}
IT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["mode", "rounds", "summary", "cases", "function_coverage", "call_coverage", "resources", "failures",
                 "na", "notes"],
    "properties": {
        "mode": {"type": "string"}, "rounds": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
        "cases": {"type": "object", "additionalProperties": False,
                  "required": ["total", "executed", "passed", "failed", "na"],
                  "properties": {k: {"type": "integer"} for k in ("total", "executed", "passed", "failed", "na")}},
        "function_coverage": {"type": ["number", "null"]}, "call_coverage": {"type": ["number", "null"]},
        "resources": {"type": "string"},
        "failures": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                "required": ["id", "title", "why"],
                                                "properties": {k: {"type": "string"} for k in ("id", "title", "why")}}},
        "na": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                          "required": ["id", "title", "why"],
                                          "properties": {k: {"type": "string"} for k in ("id", "title", "why")}}},
        "notes": {"type": "string"},
    },
}


def module_ws(task: dict[str, Any], module: str) -> Path:
    return Path(out_dir(task)) / module


OLD_OFFICE = (".doc", ".xls")


def convert_templates(scripts: "ScriptRunner", paths: dict[str, str], out_dir: Path) -> tuple[dict[str, str], list[str]]:
    """{key: path} with the old-format templates (.doc / .xls) converted to .docx / .xlsx in out_dir, and the
    problems. Done by the workbench before the agent runs: the agent's sandbox cannot drive Word / Excel, so it
    rebuilt such templates from their column layout and the cover and revision pages were lost (demo-fw run,
    2026-12-20)."""
    out, problems = dict(paths), []
    for key, p in paths.items():
        if p and Path(p).suffix.lower() in OLD_OFFICE:
            done, why = scripts.convert(p, out_dir)
            if done:
                out[key] = Path(done).as_posix()
            else:
                problems.append(f"{Path(p).name} 没有转换成功（{why.strip()[:160]}）：agent 会按模板的列重建")
    return out, problems


def build_ut_job(task: dict[str, Any], module: str, source: str, build: str,
                 templates: dict[str, str] | None = None) -> dict[str, Any]:
    inputs, s = task.get("inputs") or {}, task.get("settings") or {}
    ws = module_ws(task, module)
    root = Path(task["root"])
    try:
        ws_rel = ws.relative_to(root).as_posix()
    except ValueError:
        ws_rel = ws.as_posix()
    return {"task": task["id"], "kind": "ut", "title": task["title"], "project_root": root.as_posix(),
            "module": {"name": module, "source": source},
            "swdd": ((inputs.get("swdd") or {}).get(module) or {}).get("path", ""),
            "workspace": ws.as_posix(), "output_dir": ws_rel, "existing_spec": (ws / "ut_spec.json").is_file(),
            "asil": s.get("asil") or "QM",
            "coverage_targets": {"statement": (s.get("statement") or 100) / 100, "branch": (s.get("branch") or 100) / 100},
            "strategy": next(iter((inputs.get("strategy") or {}).get("paths") or []), ""),
            "build_command": build, "judge": "whole_module", "deliverables": bool(s.get("deliverables")),
            # case IDs by the configuration management guide (user decision 2026-12-20); "" -> the skill's default
            "id_prefix": projects.id_prefix({"ids": s.get("ids")}, "SWUT", module),
            "templates": templates if templates is not None else
            {k: next(iter((inputs.get(f"tpl_{k}") or {}).get("paths") or []), "") for k in UT_TEMPLATES}}


def ut_prompt(task: dict[str, Any], module: str, job_path: Path) -> str:
    ws = module_ws(task, module)
    return (f"你在软件研发工作台的验证任务 {task['id']}（{task['title']}）里给模块 {module} 做软件单元测试（SWE.4）。\n\n"
            "使用 `swuv` skill，按其中的「工作台调用模式（验证任务）」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：模块、源码、SWDD、工作区、ASIL 和覆盖目标、编译命令、"
            "是否输出 Excel 交付物和模板都在里面；不要提问，不要另找模块或 SWDD。\n"
            f"- 工作区：{ws.as_posix()}。`ut_spec.json`、测试代码、cases.json / case_text.json、static.json、coverage.json、"
            "report/ 和交付物都放在这里；`ut_spec.json` 的 `output_dir` 写任务文件里的 `output_dir`。\n"
            "- 判定按整个模块。不要修改被测源码，也不要为了通过测试修改 SWDD；测试失败就如实记为失败并写清缺陷。\n"
            "- 不要改工作区以外的文件。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一两句结论；`cases` 用例条数；`defects` 失败用例的缺陷（`case` 用例 ID，"
            "`expected` 期望，`actual` 实际，`location` 怀疑的代码位置），没有就给空数组；`coverage_gaps` 没覆盖到的语句或分支"
            "逐条说明原因（如短路后不可达的子条件），没有就给空数组；`notes` 其他需要人知道的事（如按默认值处理的地方），"
            "没有就写空字符串。")


def swit_project(task: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """swit_project.json with the keys the page owns written over the existing file's (the agent fills the rest:
    include_dirs, defines, environment_difference ...)."""
    inputs, s = task.get("inputs") or {}, task.get("settings") or {}
    cfg = json.loads(json.dumps(existing or {}))
    root = Path(task["root"])
    comps = inputs.get("components") or []

    def rel(p: str) -> str:
        try:
            return Path(p).relative_to(root).as_posix()
        except ValueError:
            return Path(p).as_posix()
    people = s.get("people") or {}
    prj = cfg.setdefault("project", {})
    prj.update({"name": safe_filename(task.get("project") or root.name) or "PROJECT",
                "software_name": prj.get("software_name") or (task.get("project") or root.name),
                "software_version": s.get("version", ""),
                **{k: people.get(k) or f"【TBD-{v}】" for k, v in PEOPLE.items()}})
    prj.setdefault("asil", "QM")
    # version of the Word documents (strategy, guide), typed with the task (user decision 2026-12-20)
    prj["doc_version"] = projects.doc_version(s.get("doc_version", "")) or "V0.1"
    if projects.id_ready({"ids": s.get("ids")}):    # case IDs by the configuration management guide
        prj["id_scheme"] = projects.id_scheme({"ids": s.get("ids")})
    cfg["workspace"] = "swit_ws"
    cfg["content_language"] = s.get("language") or "zh"
    cfg.setdefault("sad", {})["path"] = next(iter((inputs.get("sad") or {}).get("paths") or []), "")
    tpl = cfg.setdefault("templates", {})
    tpl["dir"] = next(iter((inputs.get("templates_dir") or {}).get("paths") or []), "")
    tpl.pop("patterns", None)                      # by name now (doc_names.py), not by form-number globs
    have = it_templates(tpl["dir"])                # several of a kind in the folder: the one a person chose
    tpl["files"] = {k: Path(p).name for k, p in (inputs.get("template_files") or {}).items() if p in have.get(k, [])}
    src = cfg.setdefault("sources", {})
    src["root"] = root.as_posix()
    dirs = {c["short"]: [rel(x) for d in component_dirs(c) for x in _with_layout(d)]
            for c in comps if c.get("dir") and c.get("source") != "不在范围"}
    src["component_dirs"] = {k: v if len(v) > 1 else v[0] for k, v in dirs.items()}
    scope = cfg.setdefault("scope", {})
    scope["components"] = sorted(src["component_dirs"])
    # what is not integrated and why: swit makes no cases for it and says so in the strategy, the matrix and the report
    scope["exclusions"] = [e for e in scope.get("exclusions") or [] if not e.get("component")] + \
        [{"component": c["short"], "name": c.get("name") or c["short"], "reason": c.get("why") or "人工排除",
          "requirements": c.get("requirements") or []} for c in left_out(comps)]
    cfg.setdefault("target", {})["map_file"] = next(iter((inputs.get("map") or {}).get("paths") or []), "")
    cfg.setdefault("output", {})["dir"] = "."
    return cfg


def build_it_job(task: dict[str, Any], project_file: Path, build: str) -> dict[str, Any]:
    reg = task.get("regression") or {}
    mode = "regression" if reg.get("on") else (task.get("settings") or {}).get("mode") or "full"
    return {"task": task["id"], "kind": "it", "title": task["title"], "project_root": task["root"],
            "workspace": out_dir(task), "project_file": project_file.as_posix(), "mode": mode,
            "deliverables_due": [f"{k}（{IT_DOC[k]}）" for k in IT_DUE.get(mode, ())],
            "regression": ({"previous": reg.get("previous", ""), "range": reg.get("range", ""),
                            "defects": reg.get("defects", "")} if reg.get("on") else None),
            "build_command": build,
            "out_of_scope": [c["short"] for c in left_out((task.get("inputs") or {}).get("components") or [])],
            "vendor_dirs": {c["short"]: c["vendor_dirs"] for c in (task.get("inputs") or {}).get("components") or []
                            if c.get("vendor_dirs") and c.get("source") != "不在范围"},
            "modules_without_folder": {c["short"]: c["missing"] for c in (task.get("inputs") or {}).get("components") or []
                                       if c.get("missing") and c.get("source") != "不在范围"}}


def it_prompt(task: dict[str, Any], job_path: Path) -> str:
    return (f"你在软件研发工作台的验证任务 {task['id']}（{task['title']}）里做软件集成测试（SWE.5）。\n\n"
            "使用 `swit` skill，按其中的「工作台调用模式（验证任务）」执行。\n"
            f"- 任务文件：{job_path.as_posix()}。先读它：项目配置文件、模式、回归输入、编译命令都在里面；不要提问。\n"
            "- 项目配置里工作台写好的键（project、sad.path、templates.dir、sources.root、sources.component_dirs、"
            "scope.components、scope.exclusions 里带 component 的项、target.map_file、content_language、workspace、output.dir）不要改；"
            "include_dirs / defines / environment_difference 等由你按工程实际补全。\n"
            "- 任务文件的 `modules_without_folder` 是 SAD 写明、但没有单独目录的模块（按组件列出），多半是公共目录下的单独文件："
            "找到对应的 .c 后写进 `sources.glue_sources` 一起编译，找不到的写进 `notes`。"
            "`vendor_dirs` 是这些组件里的供应商代码和工具生成的代码：不编译进来，在边界打桩，需要它们的头文件时加进 include_dirs。\n"
            "- 集成测试的范围跟着架构设计走：`scope.exclusions` 里的组件在边界打桩，不给它们自身写用例；架构里 BSW / MCAL 只改了一部分的，"
            "只测新增和修改的接口。这些由 skill 的脚本处理，不要自己把它们加回来；我们的组件调用它们的顺序、参数和错误处理照常测。\n"
            f"- 工作区和交付物都在 {out_dir(task)}。不要修改被测源码和 SAD；不要改工作区以外的文件。\n"
            "- 按 skill 的流程跑到 build 和 check；测试失败如实记录，不要为了通过改测试的期望值。\n\n"
            "完成后按要求的 JSON 返回：`mode` 实际执行的模式；`rounds` build / check 用到的轮次（回归时是首轮和回归轮，"
            "如 [\"1\", \"R1\"]）；`summary` 一两句结论；`cases` 用例条数（total / executed / passed / failed / na）；"
            "`function_coverage`、`call_coverage` 函数覆盖率和跨组件调用覆盖率（0～1，没有采集就给 null）；"
            "`resources` ROM / RAM 核算的一句话结论（没有 map 就说明）；`failures` 失败的用例（`id`、`title`、`why`）；"
            "`na` 转 SWE.6 判 NA 的用例；`notes` 其他需要人知道的事（如写了【TBD】交给人的项），没有就写空字符串。")


# ------------------------------------------------------------------ reading the results
def judge_module(ws: Path, gaps: list[str]) -> dict[str, Any]:
    """A module's unit test result from swuv's own files (not the agent's word). Raises FileNotFoundError when the
    files are missing or no test ran: that is a failed run, not a failed test."""
    try:
        cov = json.loads((ws / "coverage.json").read_text(encoding="utf-8"))
        static = json.loads((ws / "static.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FileNotFoundError(f"缺少或无法读取 static.json / coverage.json（{e}）")
    try:
        targets = json.loads((ws / "ut_spec.json").read_text(encoding="utf-8")).get("coverage_targets") or {}
    except (OSError, ValueError):
        targets = {}
    if not (cov.get("tests_run") or cov.get("executed")):
        raise FileNotFoundError("没有执行任何测试")
    reasons = []
    if cov.get("failed"):
        reasons.append(f"{cov['failed']} 个测试失败")
    for k, name in (("statement", "语句"), ("branch", "分支")):
        target, got = targets.get(k, 1.0), cov.get(k)
        if target is not None and got is not None and got + 1e-9 < target and not (k == "branch" and gaps):
            reasons.append(f"{name}覆盖率 {got:.1%} 低于目标 {target:.0%}")
    if static.get("misra_ok") is False:
        reasons.append(f"MISRA mandatory 违规（{static.get('misra_summary', '')}）".replace("（）", ""))
    if static.get("cyclomatic_ok") is False:
        reasons.append(f"圈复杂度超限（最大 {static.get('cyclomatic_max_found')}，限值 {static.get('cyclomatic_limit')}）")
    report = ws / "report"
    files = {"unit_report": report / "unit_verification_report.html", "static_report": report / "static_verification_report.html"}
    out = {k: p.as_posix() for k, p in files.items() if p.is_file()}
    for p in sorted(ws.glob("*.xlsx")):
        for key, word in (("case_xlsx", "用例"), ("report_xlsx", "报告"), ("trace_xlsx", "追溯")):
            if word in p.name:
                out[key] = p.as_posix()
    return {"passed": not reasons, "reasons": reasons, "executed": cov.get("executed") or 0,
            "tests_run": cov.get("tests_run") or cov.get("executed") or 0, "failed": cov.get("failed") or 0,
            "passed_tests": cov.get("passed") or 0, "statement": cov.get("statement"), "branch": cov.get("branch"),
            "targets": targets, "misra_ok": static.get("misra_ok"), "ccn_max": static.get("cyclomatic_max_found"),
            "ccn_limit": static.get("cyclomatic_limit"), "files": out}


def it_deliverables(project_file: Path, mode: str, rounds: list[str]) -> dict[str, str]:
    """{key: path} of the deliverables swit wrote for this mode (file names from the project's output.names)."""
    try:
        cfg = json.loads(project_file.read_text(encoding="utf-8"))
        defaults = json.loads((SKILLS / "swit" / "assets" / "swit_project.defaults.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    names = {**((defaults.get("output") or {}).get("names") or {}), **((cfg.get("output") or {}).get("names") or {})}
    base = project_file.parent / ((cfg.get("output") or {}).get("dir") or ".")
    name = (cfg.get("project") or {}).get("name") or "PROJECT"
    last = rounds[-1] if rounds else "1"
    out = {}
    for key in IT_DUE.get(mode, ()):
        if key not in names:
            continue
        p = (base / names[key].format(project=name, round=last)).resolve()
        if p.is_file():
            out[key] = p.as_posix()
    return out


class ScriptRunner:
    """Runs swit's release gate and its Office conversion; replaced by a fake in tests and in fake-agent runs."""

    def convert(self, src: str | Path, out_dir: str | Path) -> tuple[str, str]:
        """(converted .docx / .xlsx, "") or ("", why not): an old-format template (.doc / .xls) converted with
        Word / Excel or LibreOffice by swit's convert.py, cached in out_dir."""
        code, out = _swit("docs/convert.py", str(src), "-o", str(out_dir), timeout=600)
        last = out.strip().splitlines()[-1].strip() if out.strip() else ""
        return (last, "") if code == 0 and Path(last).is_file() else ("", out[-300:] or f"exit {code}")

    def check(self, project_file: Path, mode: str, rounds: list[str]) -> tuple[int, str]:
        args = ["check", "--project", str(project_file), "--mode", mode]
        args += (["--rounds", *rounds] if mode == "regression" else ["--round", (rounds or ["1"])[-1]])
        return _swit("swit.py", *args, timeout=900)


# ------------------------------------------------------------------ the flow
class VerifyFlow(quota.Pausable):
    """The verification board's state machine; shares the processing slot (`others`: does another board hold it)."""

    LABELS = STATUS_LABEL

    def __init__(self, store: VerifyStore, cfg: dict[str, Any], *, runner: Callable | None = None,
                 scripts: ScriptRunner | None = None, on_event: Callable | None = None):
        self.store, self.cfg, self.h = store, cfg, store.h
        self.runs = self.h.runs
        self.runner = runner
        self.scripts = scripts or ScriptRunner()
        self.on_event = on_event
        self.others: Callable[[], dict[str, Any] | None] | None = None

    # ---------------------------------------------------------- queue
    def active(self) -> dict[str, Any] | None:
        busy = [t for t in self.store.all() if t["status"] in AUTO]
        return busy[0] if busy else None

    @staticmethod
    def queue_key(task: dict[str, Any]) -> tuple:
        return (0 if task.get("resume_to") else 1), task.get("queued_at", ""), task["id"]

    def next_queued(self, ready: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any] | None:
        q = sorted((t for t in self.store.all() if t["status"] == "queued" and (not ready or ready(t))), key=self.queue_key)
        return q[0] if q else None

    def project(self, task: dict[str, Any]) -> dict[str, Any] | None:
        """The registered project of the task (项目信息), None for an older task made for any folder."""
        p = (self.cfg.get("projects") or {}).get(task.get("project") or "")
        return p if p and p.get("repo") else None

    def start(self, task: dict[str, Any]) -> str:
        resume = task.pop("resume_to", None)
        on = self._starting(task)
        to = resume or GEN[task["kind"]]
        p = self.project(task)
        if p:                                       # 项目信息 as it is now (user request 2026-12-23)
            problem = projects.task_workspace(task, p, fresh=not resume)     # its own worktree (2026-12-24)
            if problem:
                task["failed_step"], task["fail_reason"] = to, problem
                self.store.transition(task, "failed", "orchestrator", problem)
                return f"{task['id']}: queued -> failed"
            bind_project(task, p)
            problems = problems_before_start(task)
            if problems:
                task["failed_step"], task["fail_reason"] = to, "项目信息不满足这个验证任务：" + "；".join(problems)
                self.store.transition(task, "failed", "orchestrator", task["fail_reason"])
                return f"{task['id']}: queued -> failed"
        self.store.transition(task, to, "orchestrator", f"轮到该验证任务，{'接着做' if on else '开始'}{STATUS_LABEL[to]}")
        return f"{task['id']}: queued -> {to}"

    def tick(self) -> str | None:
        task = self.active()
        if task is None:
            if self.others and self.others():
                return None
            nxt = self.next_queued()
            return self.start(nxt) if nxt else None
        before = task["status"]
        self.step(task["id"])
        return f"{task['id']}: {before} -> {self.store.load(task['id'])['status']}"

    def _go(self, task: dict[str, Any], to: str, note: str) -> None:
        if to != GEN[task["kind"]]:
            task["resume_to"] = to
        else:
            task.pop("resume_to", None)
        task["queued_at"] = now_iso()
        self.store.transition(task, "queued", "human", note)

    # ---------------------------------------------------------- one step
    def step(self, vid: str) -> None:
        task = self.store.load(vid)
        step = task["status"]
        if step not in AUTO:
            raise ActionError(f"{vid} 当前是「{STATUS_LABEL.get(step, step)}」，不是自动执行的步骤")
        if self._stopped(task, step):
            return
        quota.begin(self.runs, vid, step)
        if step == "export":
            self._export(task)
        elif step == "gen_ut":
            self._step_ut(task)
        else:
            self._step_it(task)

    def _registered(self, task: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """(name, settings) of the task's project, else of the registered project whose folder is the task's root
        (older tasks), ("", {}) when none."""
        if self.project(task):
            return task["project"], self.project(task)
        for name, entry in (self.cfg.get("projects") or {}).items():
            if entry.get("repo") and projects.same_path(entry["repo"], task.get("root", "")):
                return name, entry
        return "", {}

    def _build(self, task: dict[str, Any]) -> str:
        """The project's build command when the task's root is a registered project (for include_dirs / defines)."""
        _, entry = self._registered(task)
        return (projects.effective_build(entry, {})[0] or "") if entry else ""

    def _step_ut(self, task: dict[str, Any]) -> None:
        """One module per tick (each is one agent run: a cancel or a failure stops between modules, a retry goes on
        with the modules that are not done)."""
        vid, step = task["id"], "gen_ut"
        mods = module_list(task)
        done = (task.get("results") or {}).get("modules") or {}
        todo = [(n, p) for n, p in mods if n not in done]
        if not todo:
            self.store.transition(task, "export", "orchestrator", f"{len(mods)} 个模块的单元测试已完成")
            return
        name, source = todo[0]
        ws = module_ws(task, name)
        try:
            ws.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._fail(task, step, f"不能创建工作区 {ws.as_posix()}：{e}")
            return
        d = self.runs / vid
        d.mkdir(parents=True, exist_ok=True)
        job_path = d / f"ut_{safe_filename(name) or 'module'}_job.json"
        templates = {k: next(iter((task["inputs"].get(f"tpl_{k}") or {}).get("paths") or []), "") for k in UT_TEMPLATES}
        if (task.get("settings") or {}).get("deliverables"):
            # in the run folder, not the project: a converted copy there would be found by the next scan as a
            # second template of the same kind
            templates, problems = convert_templates(self.scripts, templates, d / "templates")
            for p in problems:
                self._event(vid, p)
        job_path.write_text(json.dumps(build_ut_job(task, name, source, self._build(task), templates),
                                       ensure_ascii=False, indent=2), encoding="utf-8")
        before = self._before(task)
        n = sum(1 for r in task["runs"] if r.get("step") == step and r.get("module") == name) + 1
        started = now_iso()
        res = self._call(task, step, ut_prompt(task, name, job_path), UT_SCHEMA, Path(task["root"]),
                         d / f"{step}.{safe_filename(name) or 'module'}.{n}")
        task = self.store.load(vid)
        self._ran(task, res, {"step": step, "module": name, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"模块 {name} 的单元测试没有完成：{fail_text(res)}")
            return
        data = res.data or {}
        try:
            judged = judge_module(ws, data.get("coverage_gaps") or [])
        except FileNotFoundError as e:
            self._fail(task, step, f"模块 {name}：{e}")
            return
        stray = _stray(task, before)
        task.setdefault("results", {}).setdefault("modules", {})[name] = {
            **judged, "source": source, "workspace": ws.as_posix(), "summary": data.get("summary", ""),
            "cases": data.get("cases", 0), "defects": data.get("defects") or [],
            "coverage_gaps": data.get("coverage_gaps") or [], "notes": data.get("notes", ""), "stray": stray}
        left = len(todo) - 1
        verdict = "通过" if judged["passed"] else "未通过"
        if left:
            self.store.transition(task, step, "orchestrator", f"模块 {name}：{verdict}（{len(mods) - left}/{len(mods)}）")
        else:
            self.store.transition(task, "export", "orchestrator", f"模块 {name}：{verdict}，{len(mods)} 个模块全部完成")

    def _step_it(self, task: dict[str, Any]) -> None:
        vid, step = task["id"], "gen_it"
        out = Path(out_dir(task))
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._fail(task, step, f"不能创建工作区 {out.as_posix()}：{e}")
            return
        project_file = out / "swit_project.json"
        try:
            existing = json.loads(project_file.read_text(encoding="utf-8")) if project_file.is_file() else {}
        except (OSError, ValueError):
            existing = {}
        named = {**task, "project": task.get("project") or self._registered(task)[0]}   # deliverables: <工程名>-...
        cfg = swit_project(named, existing)
        project_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        # swit caches converted templates in <workspace>/templates and the SAD in <workspace>/sad: fill them here,
        # outside the agent's sandbox (it cannot drive Word / Excel there)
        ws = out / cfg.get("workspace", "swit_ws")
        mode = build_it_job(task, project_file, "")["mode"]
        have, chosen = it_templates(cfg["templates"]["dir"]), task["inputs"].get("template_files") or {}
        due = {k: (chosen.get(k) if chosen.get(k) in have[k] else (have[k] or [""])[0]) for k in IT_DUE.get(mode, ())}
        for p in convert_templates(self.scripts, due, ws / "templates")[1] + \
                convert_templates(self.scripts, {"sad": cfg["sad"]["path"]}, ws / "sad")[1]:
            self._event(vid, p)
        d = self.runs / vid
        d.mkdir(parents=True, exist_ok=True)
        job_path = d / "it_job.json"
        job_path.write_text(json.dumps(build_it_job(task, project_file, self._build(task)), ensure_ascii=False, indent=2),
                            encoding="utf-8")
        before = self._before(task)
        n = sum(1 for r in task["runs"] if r.get("step") == step) + 1
        started = now_iso()
        res = self._call(task, step, it_prompt(task, job_path), IT_SCHEMA, Path(task["root"]), d / f"{step}.{n}")
        task = self.store.load(vid)
        self._ran(task, res, {"step": step, "agent": res.agent, "started_at": started, "ended_at": now_iso(),
                             "ok": res.ok, "error": res.error or "", "duration_s": res.duration_s,
                             "cost_usd": res.cost_usd, **run_fields(res), "logs": res.logs})
        if self._stopped(task, step, discard=True):
            return
        if self._out_of_quota(task, step, res):
            return
        if not res.ok:
            self._fail(task, step, f"集成测试没有完成：{fail_text(res)}")
            return
        data = dict(res.data or {})
        task.setdefault("results", {}).update({**data, "project_file": project_file.as_posix(),
                                               "stray": _stray(task, before)})
        self.store.transition(task, "export", "orchestrator", f"集成测试执行完毕：{data.get('summary', '')}"[:200])

    def _before(self, task: dict[str, Any]) -> set[str] | None:
        """The files changed before the agent started (before the pause, when it goes on after one)."""
        now = _dirty(task["root"])
        was = quota.state(self.runs, task["id"], "dirty_before", None if now is None else sorted(now))
        return None if was is None else set(was)

    def _call(self, task: dict[str, Any], step: str, prompt: str, schema: dict[str, Any], workdir: Path, log_base: Path):
        from orchestrator import models
        from orchestrator.agents import StepPolicy, run_agent, spec_from_config
        runner = self.runner or run_agent
        agent = models.agent_for(self.cfg, f"verify.{step}")
        dirs = {Path(task["root"]).as_posix(), Path(out_dir(task)).as_posix(), log_base.parent.as_posix()}
        for row in (task.get("inputs") or {}).values():
            for p in (row.get("paths") or []) if isinstance(row, dict) else []:
                dirs.add((Path(p) if Path(p).is_dir() else Path(p).parent).as_posix())
        for row in ((task.get("inputs") or {}).get("swdd") or {}).values():
            if row.get("path"):
                dirs.add(Path(row["path"]).parent.as_posix())
        policy = StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Edit", "Write", "Skill", "Bash", "PowerShell"],
                            disallowed_tools=["NotebookEdit", "WebFetch", "WebSearch"], codex_sandbox="workspace-write",
                            add_dirs=sorted(dirs))
        timeout = (self.cfg.get("timeouts") or {}).get(step, DEFAULT_TIMEOUT_S[step])
        return quota.call(self.runs, task["id"], f"{step}.{log_base.name.rsplit('.', 1)[0]}", runner, agent,
                      spec_from_config(self.cfg, agent, f"verify.{step}"), prompt, workdir=workdir,
                      timeout_s=timeout, schema=schema, log_base=log_base, policy=policy, rules=None,
                      retries=self.cfg.get("agent_retry", 1), on_event=self.on_event,
                      stop_requested=lambda: control.pending(self.runs, task["id"]) is not None)

    def _export(self, task: dict[str, Any]) -> None:
        """Unit tests: the verdicts were read per module; sum them up. Integration tests: the deliverables due for
        the mode must exist, and swit's release gate (check) is run here, not taken from the agent."""
        res = task.setdefault("results", {})
        if task["kind"] == "ut":
            mods = res.get("modules") or {}
            missing = [n for n, _ in module_list(task) if n not in mods]
            if missing:
                self._fail(task, "gen_ut", f"这些模块没有结果：{'、'.join(missing)}")
                return
            bad = [n for n, m in mods.items() if not m.get("passed")]
            res["passed"] = not bad
            res["verdict"] = "通过" if not bad else f"未通过（{'、'.join(bad)}）"
            where = out_dir(task)
            if self._publish(task):
                return
            self.store.transition(task, "done", "orchestrator", f"单元测试{res['verdict']}，结果在 {where}"
                                  + self._published_note(task))
            return
        pf = Path(res.get("project_file") or Path(out_dir(task)) / "swit_project.json")
        mode = res.get("mode") or build_it_job(task, pf, "")["mode"]
        rounds = [str(r) for r in res.get("rounds") or []] or ["1"]
        docs = it_deliverables(pf, mode, rounds)
        lacking = [IT_DOC[k] for k in IT_DUE.get(mode, ()) if k not in docs]
        if lacking:
            self._fail(task, "gen_it", f"模式「{mode}」应输出的交付物没有找到：{'、'.join(lacking)}")
            return
        code, out = self.scripts.check(pf, mode, rounds)
        res.update({"mode": mode, "rounds": rounds, "deliverables": docs,
                    "gate": {"ok": code == 0, "output": out[-2000:]}, "head": git_head(task["root"])})
        failed = ((res.get("cases") or {}).get("failed") or 0)
        reasons = ([f"{failed} 条用例失败"] if failed else []) + ([] if code == 0 else ["发布门禁（swit check）未通过"])
        res["passed"], res["verdict"] = not reasons, "通过" if not reasons else f"未通过（{'；'.join(reasons)}）"
        where = out_dir(task)
        if self._publish(task):
            return
        self.store.transition(task, "done", "orchestrator", f"集成测试{res['verdict']}，交付物在 {where}"
                              + self._published_note(task))

    # ---------------------------------------------------------- the deliverables into the project's branch
    def _publish(self, task: dict[str, Any]) -> bool:
        """From the task's worktree (2026-12-24, user decision: committed like the design documents): what the run
        wrote under its folder -- not build/ (Ceedling's), not what .gitignore leaves out, not swit's caches of the
        converted templates and SAD -- is committed to the project's branch, copied to runs/<编号>/output/ for the
        task page, and the worktree is removed. A commit that would overwrite someone's change fails the export
        instead (the worktree stays). True when it failed."""
        p, w = self.project(task), task.get("work") or {}
        if not p or not w.get("worktree") or w.get("removed"):
            return False
        wt, res = Path(w["worktree"]), task.setdefault("results", {})
        rel_out = (projects.relative_in(wt, out_dir(task)) or "").rstrip("/")
        caches = (f"{rel_out}/swit_ws/templates/", f"{rel_out}/swit_ws/sad/") if task["kind"] == "it" else ()
        files = {}
        for f in gitops.dirty_files(wt):
            inside = rel_out in ("", ".") or f.startswith(rel_out + "/")
            if not inside or "build" in f.split("/")[:-1] or f.startswith(caches) or not (wt / f).is_file():
                continue
            files[f] = (wt / f).read_bytes()
        branch = w.get("branch") or p.get("target_branch") or ""
        pub = res["published"] = {"branch": branch, "commit": "", "files": sorted(files)}
        if files:
            try:
                sha, problems = gitops.commit_onto(Path(p["repo"]), branch, files,
                                                   f"[req-pipeline] {task['id']} {KIND_TITLE[task['kind']]}交付物",
                                                   w.get("base") or "")
            except gitops.GitError as e:
                sha, problems = "", [str(e)]
            if problems:
                self._fail(task, "export", f"测试已完成，交付物没有提交到分支 {branch}：{problems[0]}。交付物在临时工作目录 "
                           f"{wt.as_posix()}：处理后点「重试」")
                return True
            pub["commit"] = sha
        # before the worktree is removed (2026-12-30): interrupted here, the task can still be run on
        pub["push_note"] = projects.push_task_branch(task, p)  # to the remote too (user request 2026-12-24)
        dest = self.runs / task["id"] / "output"
        for rel in files:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wt / rel, dest / rel)
        projects.relocate(task, wt, dest, ("results", "out_dir"))
        task["root"] = Path(p["repo"]).as_posix()
        w["kept"] = dest.as_posix()
        projects.drop_task_workspace(task, p)
        return False

    @staticmethod
    def _published_note(task: dict[str, Any]) -> str:
        pub = (task.get("results") or {}).get("published") or {}
        start = "".join("；" + n for n in (task.get("work") or {}).get("sync") or [])
        if pub.get("commit"):
            return (f"；{len(pub['files'])} 个文件已提交到分支 {pub['branch']}（{pub['commit'][:10]}）"
                    + (pub.get("push_note") or "") + start)
        return start

    def repush(self, vid: str) -> str:
        """重新推送 a task that finished with its commit not pushed (no connection then)."""
        task = self.store.load(vid)
        if task["status"] != "done" or not task.get("push_pending"):
            raise ActionError(f"{vid} 没有待推送的内容")
        projects.push_task_branch(task, self.project(task))
        self.store.save(task)
        pub = task["results"]["published"]
        return f"仍未推送：{pub.get('push_error', '')}" if task.get("push_pending") else f"已推送到 {pub.get('pushed', '')}"

    # ---------------------------------------------------------- endings
    def _event(self, vid: str, text: str) -> None:
        """A note about the preparation (a template that could not be converted), kept on the task for its page."""
        task = self.store.load(vid)
        notes = task.setdefault("prep_notes", [])
        if text not in notes:
            notes.append(text)
            self.store.save(task)
        print(f"  {vid}: {text}", flush=True)

    def _fail(self, task: dict[str, Any], step: str, reason: str) -> None:
        task["failed_step"], task["fail_reason"] = step, reason
        self.store.transition(task, "failed", "orchestrator", reason)

    def _stopped(self, task: dict[str, Any], step: str, discard: bool = False) -> bool:
        ctl = control.pending(self.runs, task["id"])
        if not ctl:
            return False
        control.clear(self.runs, task["id"])
        note = (ctl.get("note") or "") + ("；丢弃本步结果" if discard else "")
        projects.drop_task_workspace(task, self.project(task))
        self.store.transition(task, "cancelled", "human", f"取消（在{STATUS_LABEL.get(step, step)}）{note}".rstrip("；"))
        return True

    # ---------------------------------------------------------- what a person does
    def submit(self, vid: str) -> None:
        task = self.store.load(vid)
        if task["status"] != "draft":
            raise ActionError(f"{vid} 不在待提交状态")
        problems = problems_before_start(task)
        if problems:
            raise ActionError("；".join(problems))
        task["results"] = {}
        task_inputs.note(task, input_rows(task), self.project(task))
        self._go(task, GEN[task["kind"]], "提交并入队")

    def retry(self, vid: str) -> None:
        task = self.store.load(vid)
        if task["status"] != "failed":
            raise ActionError(f"{vid} 不是执行失败状态")
        problems = problems_before_start(task)
        if problems:
            raise ActionError("；".join(problems))
        self._go(task, task.get("failed_step") or GEN[task["kind"]],
                 f"重试：从「{STATUS_LABEL.get(task.get('failed_step', ''), '')}」开始")

    def cancel(self, vid: str, note: str = "") -> str:
        task = self.store.load(vid)
        if task["status"] in TERMINAL:
            raise ActionError(f"{vid} 已经结束")
        if task["status"] in AUTO:
            control.request(self.runs, vid, "cancel", note)
            control.kill_running(self.runs, vid)
            return "正在停止当前步骤，停下后任务取消"
        projects.drop_task_workspace(task, self.project(task))
        self.store.transition(task, "cancelled", "human", ("取消；" + note).rstrip("；"))
        return "已取消"

    def update_draft(self, vid: str, **changes: Any) -> dict[str, Any]:
        task = self.store.load(vid)
        if task["status"] not in ("draft", "failed", "paused", "cancelled"):
            raise ActionError(f"{vid} 正在排队或执行，不能修改配置")
        task_inputs.before_change(task, input_rows(task), self.project(task))
        task.update(changes)
        if task["status"] != "draft":
            self.store.transition(task, "draft", "human", "修改配置")
        else:
            self.store.save(task)
        return task


# ------------------------------------------------------------------ the project's working copy
def _dirty(root: str) -> set[str] | None:
    """Changed files of the project's working copy (None when it is not a git repository)."""
    try:
        r = subprocess.run(["git", "-C", root, "status", "--porcelain", "-uall"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return {line[3:].strip().strip('"') for line in r.stdout.splitlines() if line.strip()}


def _stray(task: dict[str, Any], before: set[str] | None) -> list[str]:
    """Files outside the work space the agent changed (reported, never reverted: they may be the person's own)."""
    after = _dirty(task["root"])
    if before is None or after is None:
        return []
    try:
        ws = Path(out_dir(task)).relative_to(Path(task["root"])).as_posix().rstrip("/") + "/"
    except ValueError:
        ws = ""
    return sorted(f for f in after - before if not (ws and f.startswith(ws)))[:30]
