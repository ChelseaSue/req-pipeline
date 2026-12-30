"""srs-generator's check_srs_structure.py, for every task that writes an SRS (2026-12-28).

The rules it checks are clear ones -- the template's structure, an interface in both features' tables, the interface
figure and the tables saying the same -- so what it finds goes back to the agent that wrote the document, not to the
person who accepts it (user request 2026-12-28): check, correct, check again, at most ROUNDS times. Only what is left
after that is shown, with the agent's reason. The design board checks the whole document; a development item or an
integration task changes an SRS that exists, maybe in a format of its own: there only what the change brought in counts
(--baseline). Nothing found here fails a task.

功能间接口图 is not the agent's to draw (user decision 2026-12-28): build_interface_figure.py draws it from the input /
output tables, PNG and .vsdx, before every check. In an SRS that exists a figure drawn by hand stays until its tables
change; it is never overwritten, the new one gets a name of its own. 硬件环境图 (chapter 软/硬件环境) is drawn the
same way from the HSI (build_hardware_figure.py), where the task has one: the design board.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from orchestrator import projects
from orchestrator.config import CODE_ROOT

SCRIPT = CODE_ROOT / "skills" / "srs-generator" / "scripts" / "check_srs_structure.py"
FIGURE = SCRIPT.with_name("build_interface_figure.py")
HARDWARE = SCRIPT.with_name("build_hardware_figure.py")
DRAWN = ("功能间接口图", "硬件环境图")            # by the scripts, not by an agent
# a finding that carries the 编写说明 of a chapter (user request 2026-12-30)
BY_THE_TEMPLATE = ("差异里附了编写说明的章节，按说明从输入里找内容补写，要表给表（表头照模板）、要图给图；没有依据的写"
                   "【TBD-待补充：具体缺什么】，不适用的写 NA 并说明原因，不照抄说明文字。")
ROUNDS = 2
SHOWN = 6
HSI_ITEM = "HSI 自身矛盾"
FIX_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "changes", "not_done"],
    "properties": {"summary": {"type": "string"}, "changes": {"type": "array", "items": {"type": "string"}},
                   "not_done": {"type": "array", "items": {"type": "string"}}}}


def result_in(code: int, out: str) -> dict[str, Any] | None:
    """The findings the script printed (--json); None when it did not compare (its own error, a template it cannot
    adapt to)."""
    i = out.find("{")
    try:
        data = json.JSONDecoder().raw_decode(out[i:])[0] if code in (0, 1) and i >= 0 else None
    except ValueError:
        return None
    return data if isinstance(data, dict) and "errors" in data else None


def draw(srs: Path | str, before: str = "", images: str = "", hsi: list[str] | None = None) -> str:
    """功能间接口图 drawn from the tables of the SRS, when they changed or there is none yet, and with `hsi` (the HSI files of
    the task, may be empty; None: not known here) 硬件环境图. `before`: the text the change started from, `images`: the picture
    folder. Returns why one could not be drawn, "" when all is well."""
    with tempfile.TemporaryDirectory() as d:
        old = Path(d) / "before.md"
        old.write_text(before, encoding="utf-8")
        why = []
        for name, script, args in ((DRAWN[0], FIGURE, []), *([(DRAWN[1], HARDWARE, hsi_args(hsi))] if hsi is not None else [])):
            try:
                r = subprocess.run([sys.executable, "-X", "utf8", str(script), str(srs), *args, *(["--images", images] if images else []),
                                    *(["--baseline", str(old)] if before else [])],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                said = "" if r.returncode == 0 else (r.stderr or r.stdout or "").strip()[-200:] or "脚本出错"
            except (OSError, subprocess.TimeoutExpired) as e:
                said = str(e)[-200:]
            why += [f"{name}没有生成：{said}"] if said else []
    return "；".join(why)


def hsi_args(hsi: list[str] | None) -> list[str]:
    return [x for p in hsi or [] for x in ("--hsi", str(p))]


def hsi_conflict(source: list[str]) -> dict[str, str]:
    """Contradictions inside the HSI as one of the conflicts a person confirms: only its owner can settle them."""
    return {"item": f"{HSI_ITEM} {len(source)} 处", "code": "", "document": "；".join(source),
            "adopted": "硬件环境图：信号方向以外设类型为准，引脚重复分配、外设通道写法不同的按 HSI 原样画。请硬件确认并更新 HSI"}


def findings(srs: Path | str, before: str) -> tuple[list[str] | None, str]:
    """(what changing this SRS -- its text was `before` -- brought in, "") or (None, why it was not checked)."""
    with tempfile.TemporaryDirectory() as d:
        old = Path(d) / "before.md"
        old.write_text(before, encoding="utf-8")
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT), str(srs), "--baseline", str(old), "--json"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            res, why = result_in(r.returncode, r.stdout or ""), (r.stderr or r.stdout or "").strip()[-200:]
        except (OSError, subprocess.TimeoutExpired) as e:
            res, why = None, str(e)[-200:]
    return (None, why) if res is None else ([*res["errors"], *(res.get("hints") or [])], "")


def figures(srs: Path | str) -> list[Path]:
    """The Visio drawings the SRS shows (a picture with a .vsdx of the same name beside it), drawing and picture: they
    belong to the document and change with it."""
    p = Path(srs)
    text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
    out = []
    for link in re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text):
        pic = p.parent / link
        if "://" not in link and pic.with_suffix(".vsdx").is_file():
            out += [f for f in (pic, pic.with_suffix(".vsdx")) if f not in out]
    return out


def companions(srs: Path | str, base: Path | None = None) -> list[str]:
    """The files that change with the SRS: its 追溯清单 and its Visio figures, those that are there; relative to `base`
    when given (what lies outside is left out)."""
    side = projects.trace_list_of(srs)
    files = [*([Path(side)] if side and Path(side).is_file() else []), *figures(srs)]
    if base is None:
        return [f.as_posix() for f in files]
    return [rel for f in files for rel in [projects.relative_in(base, f)] if rel]


def fix_prompt(srs: str, others: list[str], found: list[str], *, context: str = "", template: str = "",
               earlier: str = "") -> str:
    args = "、".join([*([f"`--template {template}`"] if template else []), *([f"`--earlier {earlier}`"] if earlier else [])])
    files = [srs, *(o for o in others if not Path(o).name.startswith(DRAWN))]       # drawn by the workbench
    return ((context + "\n\n" if context else "")
            + f"软件需求规范 `{srs}` 刚写完，检查脚本发现下面 {len(found)} 处问题。使用 `srs-generator` skill 的规则逐条查清并改好：\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(found, 1))
            + "\n\n要求：\n"
            "- 发送方和接收方的表、表和需求描述对不上时，先对照 HSI、通信矩阵、系统需求和需求描述判断哪一边是错的，再改错的那一边；"
            "不能为了消掉问题而删掉正确的内容，也不能编造信号。\n"
            + (f"- {BY_THE_TEMPLATE}\n" if template else "")
            + f"- 只改这些文件：{'、'.join(f'`{f}`' for f in files)}。只改与上面问题有关的地方，需求编号不变。\n"
            "- 功能间接口图由工作台按输入输出表自动生成，不要画、也不要改；图不对就是表不对，改表。\n"
            "- 硬件环境图由工作台按 HSI 自动生成，也不要画；硬件名称不统一、缺板外对象或 HSI 识别不了时，按 skill 的格式"
            "写进追溯清单的「硬件接口」一节。HSI 是输入，不能改。\n"
            f"- 改完运行 `check_srs_structure.py`{f'（带 {args}）' if args else ''}，确认这些问题已经没有、也没有带来新的。\n"
            "- 不要提问。查证后确实不该改、或缺少依据改不了的，不要硬改，写进 `not_done` 并说明理由。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一句话说明；`changes` 逐条列出改动；`not_done` 没有改的问题和理由，没有就给空数组。")


def settle(check: Callable[[], list[str] | None], fix: Callable[[list[str], int], dict[str, Any] | None]) -> dict[str, Any]:
    """Check, let the agent correct what was found, check again: {"rounds", "changes", "not_done", "left"}. It stops when
    nothing is left, a round changed nothing, the check does not run, or `fix` gives None (failed or stopped)."""
    out: dict[str, Any] = {"rounds": 0, "changes": [], "not_done": [], "left": []}
    found = check()
    while found and out["rounds"] < ROUNDS:
        out["rounds"] += 1
        data = fix(found, out["rounds"])
        out["changes"] += (data or {}).get("changes") or []
        out["not_done"] = (data or {}).get("not_done") or []
        now = check()
        if data is None or now is None or now == found:
            found = found if now is None else now
            break
        found = now
    out["left"] = found or []
    return out


def warning(done: dict[str, Any]) -> str:
    """What is left after `settle`, as one line; "" when there is nothing."""
    left = done["left"]
    if not left:
        return ""
    return (f"SRS 有 {len(left)} 处检查问题自动修改后仍在：" + "；".join(left[:SHOWN])
            + (f"；还有 {len(left) - SHOWN} 处" if len(left) > SHOWN else "")
            + (f"。agent 的说明：{'；'.join(done['not_done'])}" if done["not_done"] else ""))
