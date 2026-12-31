"""The TBDs of a document: what somebody else has to say (user request 2026-12-31).

DS-003's architecture had 15 TBDs. 11 were none: versions that stand in the project file or on the pages of the chip
manual, times "to be measured" that a design has to set as targets, defect lists, properties of the chip. And the task page
only gave their number. So: facts() reads the versions before the agent starts (source_facts.py), wrong() finds what must not
be a TBD and what nobody is named for, the agent corrects it, and listing() is what the task page shows, by who has to answer.

The rules are the skills' (references/tbd-rules.md, tbd_check.py); srs-generator and sad-generator have the same copies.
"""
from __future__ import annotations

import functools
import importlib.util
import json
from pathlib import Path
from typing import Any

from orchestrator.config import CODE_ROOT

SCRIPTS = CODE_ROOT / "skills" / "sad-generator" / "scripts"
WHO = ("客户", "系统", "硬件", "功能安全", "供应商", "项目")
NOBODY = "没有说明由谁提供"
HELD = "验收时保留待定"
FIELDS = ("item", "impact", "tbd", "who", "searched")
GAPS = {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": list(FIELDS), "properties": {
    **{k: {"type": "string"} for k in FIELDS}, "who": {"type": "string", "enum": list(WHO)}}}}
GAP_TEXT = ("`item` 缺什么，`impact` 影响哪一章的什么，`tbd` 正文里那处 TBD 的原文（从「【」到「】」，相同的只写一行；正文没有写 TBD 的缺口留空），"
            f"`who` 由谁提供（{' / '.join(WHO)}），`searched` 查过哪些文件的哪个位置")
RULE = ("- **TBD 只留给别人才能定的信息**，按 skill 的 `references/tbd-rules.md`：先查输入和它们引用的规范，任务文件有 `facts` 时里面是工作台读出的"
        "编译器、库和各输入文档的版本，照它写（`unread` 里的文件自己打开看）；软件自己的设计值（启动和执行时间、CPU 负载、阈值、分区等）"
        "给目标值和依据，不写「待实测」；芯片特性、工具和组件的缺陷清单不标 TBD；其他项目或其他芯片的 HSI 里的芯片参数不当成本项目的需求。\n")


@functools.lru_cache(maxsize=1)
def _script() -> Any:
    spec = importlib.util.spec_from_file_location("sad_tbd_check", SCRIPTS / "tbd_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def count(text: str) -> int:
    return len(_script().tbds(text))


def _match(row: dict[str, Any], gaps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The gap that speaks of this TBD: the same words, else one within the other (older lists have no `tbd`)."""
    t = _script()
    said = t.norm(t.inner(row["text"]))
    words = [(t.norm(t.inner(g.get("tbd") or "")) or t.norm(g.get("item") or ""), g) for g in gaps]
    return next((g for w, g in words if w and w == said), None) or next(
        (g for w, g in words if min(len(w), len(said)) >= 4 and (w in said or said in w)), None)


def read_facts(path: Path | str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def wrong(text: str, gaps: list[dict[str, Any]], facts: dict[str, Any] | None = None, before: str = "") -> list[str]:
    """What to correct: a TBD that must not be one, or that nobody is named for. `before`: only what came in since."""
    res = _script().check(text, facts or {}, before)
    out, told = list(res["errors"]), set()
    for r in res["tbds"]:
        if r.get("wrong") or r.get("old") or r["text"] in told:
            continue
        g = _match(r, gaps)
        if not (g and g.get("who") and g.get("searched")):
            told.add(r["text"])
            out.append(f"第 {r['line']} 行（{r['item'] or r['section'] or '开头'}）{r['text']}：没有说明由谁提供、查过哪里")
    return out


def fix_schema(base: dict[str, Any], proposals: dict[str, Any]) -> dict[str, Any]:
    """`base` (srs_check.FIX_SCHEMA) with the TBDs that stay and the design values proposed in place of the others."""
    more = {"tbds": GAPS, "proposals": proposals}
    return {**base, "required": [*base["required"], *more], "properties": {**base["properties"], **more}}


def fix_prompt(doc: str, skill: str, found: list[str], next_mark: int, context: str) -> str:
    return (f"{context}\n\n文档 `{doc}` 里下面 {len(found)} 处 TBD 有问题。使用 `{skill}` skill，按 `references/tbd-rules.md` 逐条处理：\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(found, 1))
            + "\n\n要求：\n" + RULE
            + "- 逐条先查：输入文件和它们引用的规范、`facts`、代码里的头文件、链接脚本和配置。查到的照写，去掉 TBD。\n"
            "- 软件自己能定的改成目标值，写明依据（芯片主频、周期、需求的上限、同类设计），各项加起来不超过需求的上限并留余量；句末加标记"
            f"`【待评审-编号】`（从 {next_mark:02d} 开始，每条不同；不要加在标题、图、编号列、组件名列和依赖列里），并写进 `proposals`。\n"
            "- 确实要别人提供的保留 TBD，在 `tbds` 里写一行。\n"
            "- 同一个内容在别处也写了的一起改，前后一致；其余内容、章节结构和编号不动。只改这一个文件，不要提问。\n\n"
            "完成后按要求的 JSON 返回：`summary` 一句话说明；`changes` 逐条列出改动；`not_done` 不该改或改不了的问题和理由；"
            f"`tbds` 上面这些里仍然保留的 TBD（{GAP_TEXT}）；`proposals` 由你提出的目标值或方案（`id` 标记里的编号，`item` 哪一项，"
            "`section` 在哪一节，`proposal` 定成什么，`reason` 依据）。没有的给空数组。")


def take(gaps: list[dict[str, Any]], told: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a correction said of the TBDs that stay, into the list: it replaces what was there for the same TBD."""
    t = _script()
    key = lambda g: t.norm(t.inner(g.get("tbd") or "")) or t.norm(g.get("item") or "")      # noqa: E731
    new = {key(g): {k: g.get(k, "") for k in FIELDS} for g in told}
    return [g for g in gaps if key(g) not in new] + list(new.values())


def listing(text: str, gaps: list[dict[str, Any]]) -> dict[str, Any]:
    """For the task page: {groups: [[who, [{item, impact, searched, tbd, places}]]], others: gaps the text has no TBD for}.
    The same TBD in several places is one entry."""
    t, rows, used = _script(), {}, []
    for r in t.tbds(text):
        g = _match(r, gaps) or {}
        if g and g not in used:
            used.append(g)
        held = r["text"].startswith("【TBD-待评审")
        e = rows.setdefault(r["text"], {"tbd": r["text"], "item": g.get("item") or t.inner(r["text"]), "impact": g.get("impact", ""),
                                        "searched": g.get("searched", ""), "who": HELD if held else g.get("who") or NOBODY, "places": []})
        place = " ".join(x for x in (r["section"], r["item"]) if x) or "文档开头"
        if place not in e["places"]:
            e["places"].append(place)
        e["n"] = e.get("n", 0) + 1
    order = {w: i for i, w in enumerate((*WHO, HELD, NOBODY))}
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in sorted(rows.values(), key=lambda e: order.get(e["who"], len(order))):
        groups.setdefault(e.pop("who"), []).append(e)
    # a gap whose TBD is gone from the text has been settled; one that never had a TBD is said on its own
    return {"count": sum(e["n"] for es in groups.values() for e in es), "groups": [[k, v] for k, v in groups.items()],
            "others": [{"item": g.get("item", ""), "impact": g.get("impact", "")} for g in gaps if g not in used and not g.get("tbd")]}
