"""The call table of a module for its SWDD: made by swdd-generator's call_graph.py before the agent starts, compared
with the document afterwards (user request 2026-12-30). Used by the three places that write an SWDD: the design task,
SWDD 与单元验证 of a development item, and the same step of an integration task.

cscope is required for it. Without one it is installed (cscope_tool.ensure); when that is not possible the step stops
before the agent starts and says what to do -- before, the agent went on with a text search and only its notes said so.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from orchestrator import cscope_tool

FOLDER = ".callgraph"                 # in the worktree of a development / integration step: git ignores it, removed after
TIMEOUT_S = 1200


class CallGraphError(RuntimeError):
    """The table cannot be made: what a person reads and acts on."""


def run_script(args: list[str]) -> tuple[int, dict[str, Any]]:
    """(exit code, what call_graph.py --json said)."""
    from orchestrator.design import SKILLS
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", str(SKILLS / "swdd-generator" / "scripts" / "call_graph.py"), *args, "--json"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
                           stdin=subprocess.DEVNULL, env=cscope_tool.tool_env({**os.environ, "PYTHONIOENCODING": "utf-8"}))
    except subprocess.TimeoutExpired:
        return 2, {"error": f"超过 {TIMEOUT_S // 60} 分钟没有分析完"}
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        return r.returncode or 2, {"error": ((r.stdout or "") + (r.stderr or "")).strip()[-400:]}


class Tables:
    """`paths`: {module: its call table}; `path_map` / `left_out` as in cscope_tool.link_spaced_dirs. The links stay
    until `unlink`: the agent may ask cscope for more while they are there."""

    def __init__(self, work: Path):
        self.work, self.links = work, work / "cs"
        if " " in work.as_posix():                    # a user name with a space: the links must be somewhere without
            base = os.environ.get("ProgramData") if os.name == "nt" else "/tmp"
            self.links = Path(base or work) / "req-pipeline-cs" / f"{os.getpid()}-{work.name}"
        self.files, self.db = work / "cscope.files", work / "cscope.out"
        self.paths: dict[str, str] = {}
        self.path_map: dict[str, str] = {}
        self.left_out: list[str] = []

    def unlink(self) -> None:
        cscope_tool.unlink_dirs(self.links)


def require(say: Callable[[str], None] | None = None) -> None:
    ok, why = cscope_tool.ensure(say)
    if not ok:
        raise CallGraphError("写软件详细设计要用 cscope 分析函数调用关系，现在不能用：" + why)


def prepare(root: str | Path, modules: dict[str, str], work: Path, say: Callable[[str], None] | None = None) -> Tables:
    """The call tables of `modules` ({name: source folder}) of the project at `root`, in `work`. CallGraphError when
    cscope cannot be had or a table cannot be made. Call `unlink()` when the agent is done, also after an error here."""
    from orchestrator.design import safe_filename, source_files
    require(say)
    work.mkdir(parents=True, exist_ok=True)
    t = Tables(work)
    try:
        real = source_files(root)
        files, t.path_map, t.left_out = cscope_tool.link_spaced_dirs(real, t.links)
        if not files:
            raise CallGraphError(f"{Path(root).as_posix()} 下没有 cscope 能读的 C 源文件"
                                 + ("（文件路径都带空格，建不了不带空格的链接）" if real else ""))
        listing = "\n".join(files) + "\n"
        fresh = (t.db.is_file() and t.files.is_file() and t.files.read_text(encoding="utf-8") == listing
                 and t.db.stat().st_mtime > max(Path(f).stat().st_mtime for f in real))
        t.files.write_text(listing, encoding="utf-8")
        (work / "path_map.json").write_text(json.dumps(t.path_map, ensure_ascii=False), encoding="utf-8")
        for name, source in modules.items():
            if say:
                say(f"分析模块 {name} 的函数调用关系")
            out = work / f"call_graph_{safe_filename(name) or 'module'}.json"
            code, data = run_script(["--files", str(t.files), "--db", str(t.db), "--module", str(source), "--root", str(root),
                                     "--path-map", str(work / "path_map.json"), "--out", str(out), *([] if fresh else ["--rebuild"])])
            if code != 0:
                raise CallGraphError(f"模块 {name} 的函数调用关系没有分析成功：{data.get('error') or '没有说明原因'}")
            fresh = True                              # one index for all the modules
            t.paths[name] = out.as_posix()
    except BaseException:
        t.unlink()
        raise
    return t


def compare(md: str | Path, graph: str) -> dict[str, Any]:
    """The document against its table: {"errors", "hints", "review"} (review: how many functions the table left to be
    judged from the source). `errors` None: not compared, with the reason in "why"."""
    if not Path(md).is_file() or not graph or not Path(graph).is_file():
        return {"errors": None, "hints": [], "review": 0, "why": "没有找到文档或调用关系表"}
    code, data = run_script(["--check", str(md), "--graph", graph])
    if code not in (0, 1) or "errors" not in data:
        return {"errors": None, "hints": [], "review": 0, "why": data.get("error") or "核对脚本没有跑完"}
    return {"errors": data["errors"], "hints": data.get("hints") or [], "review": (data.get("summary") or {}).get("review", 0)}


# ------------------------------------------------------------------ in a worktree (development, integration)
def in_worktree(repo: Path, wt: Path, modules: dict[str, str], say: Callable[[str], None] | None = None) -> Tables:
    """`prepare` for a step whose agent works in the worktree `wt`; `modules`: {name: folder relative to wt}."""
    from orchestrator import gitops
    gitops.ensure_excludes(repo, [f"{FOLDER}/"])
    drop(wt)
    try:
        t = prepare(wt, {m: str(wt / p) for m, p in modules.items()}, wt / FOLDER, say)
    except CallGraphError:
        drop(wt)
        raise
    t.unlink()                                        # the worktree is cleaned with git clean: no links into the sources
    return t


def drop(wt: Path) -> None:
    cscope_tool.unlink_dirs(wt / FOLDER / "cs")
    shutil.rmtree(wt / FOLDER, ignore_errors=True)


def step_note(t: Tables) -> str:
    """For the prompt of such a step."""
    return ("\n   函数调用关系已由脚本分析好，写 SWDD 时按 skill 的「调用关系按表写」使用，改完用 `call_graph.py --check` 核对到没有差异："
            + "；".join(f"`{m}`：`{FOLDER}/{Path(p).name}`" for m, p in t.paths.items())
            + f"。索引是 `{FOLDER}/cscope.out`，不要重建；这个目录是临时文件，不要修改。")


def finish(wt: Path, t: Tables, swdd_dir: str) -> list[str]:
    """What still differs between the SWDDs written and their tables, as notes; the temporary folder is removed."""
    out = []
    for m, graph in t.paths.items():
        mds = sorted(p for p in (wt / swdd_dir / m).glob("*.md") if not p.name.endswith(".rendered.md"))
        md = next((p for p in mds if "Detailed_Design" in p.name), mds[0] if mds else None)
        if not md:
            continue                                  # the step itself says that a document is missing
        r = compare(md, graph)
        if r["errors"] is None:
            out.append(f"{m}：SWDD 的调用关系没有核对：{r['why']}")
        elif r["errors"]:
            out.append(f"{m}：SWDD 和源码的调用关系有 {len(r['errors'])} 处不一致：" + "；".join(r["errors"][:10])
                       + (f"；还有 {len(r['errors']) - 10} 处" if len(r["errors"]) > 10 else ""))
    drop(wt)
    return out
