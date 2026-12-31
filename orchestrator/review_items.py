"""What a person confirms at acceptance -- conflicts between the inputs, the agent's own suggestions, open gaps -- gone
over again after every round of changes (user request 2026-12-30): a new SRS or the person's feedback may settle some,
change others and bring new ones. The agent refers to an entry by its key (design.conflict_items: sad:3, srs:p0,
swdd:ModA:0); merge() takes its answer into the lists."""
from __future__ import annotations

import copy
import re
from typing import Any

from orchestrator import tbds

TEXT = {"type": "string"}
CONFLICT = ("item", "srs", "document", "adopted")
PROPOSAL = ("item", "section", "proposal", "reason")
# an SRS's or a SAD's conflicts are between its input documents; the code is not one (user decision 2026-12-30). Lists from
# before then have `code` entries: the agent sees them for sorting out, merge() keeps none
CODE_RULE = ("- 冲突只指输入文件之间的，代码不算（以前的清单还列过和代码的不同，条目里带 `code`）：只是文档和代码不同的条目，列进 `conflicts_gone`，"
             "这类问题由测试发现；同时有输入文件互相矛盾、或一份文件自己前后矛盾的保留。某个输入文件写明了、当时却按代码写的，"
             "正文改成输入文件的写法，`adopted` 一起更新（`confirmed` 是保持的不动）。\n")

SELF_RE = re.compile(r"(?:前后|自身|自相|互相|相互)(?:说法)?(?:不一致|矛盾|不同)")


def code_only(c: dict[str, Any]) -> bool:
    """An entry from before 2026-12-30 that only says the code does it differently: nothing to confirm. A document that
    contradicts itself is kept, whatever it says of the code."""
    return bool(c.get("code")) and not c.get("document") and not SELF_RE.search(f"{c.get('srs', '')} {c.get('adopted', '')}")


def _row(**fields: Any) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}}


def snapshot(task: dict[str, Any]) -> dict[str, Any]:
    """The lists and the confirmations before the round: {docs: {doc key: {conflicts, proposals, new_gaps}}, review}."""
    res = task.get("results") or {}
    docs = {d: {"conflicts": r.get("conflicts") or [], "proposals": r.get("proposals") or [], "new_gaps": r.get("new_gaps") or []}
            for d in ("srs", "sad") if (r := res.get(d) or {}).get("md")}
    for name, m in ((res.get("swdd") or {}).get("modules") or {}).items():
        docs[f"swdd:{name}"] = {"conflicts": [{"item": x} for x in m.get("deviations") or []], "proposals": [],
                                "new_gaps": m.get("new_gaps") or []}
    return copy.deepcopy({"docs": docs, "review": task.get("conflict_review") or {}})


def schema(base: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """`base` (design.REVISE_SCHEMA) with what became of the entries."""
    doc = {"type": "string", "enum": list(before["docs"])}
    keys = {"type": "array", "items": TEXT}
    more = {"conflicts_gone": keys, "conflicts_changed": _row(key=TEXT, **dict.fromkeys(CONFLICT, TEXT)),
            "conflicts_new": _row(doc=doc, **dict.fromkeys(CONFLICT, TEXT)),
            "proposals_gone": keys, "proposals_changed": _row(key=TEXT, **dict.fromkeys(PROPOSAL, TEXT)),
            "proposals_new": _row(doc=doc, id=TEXT, **dict.fromkeys(PROPOSAL, TEXT)),
            "gaps": _row(doc=doc, **tbds.GAPS["items"]["properties"])}
    return {**base, "required": [*base["required"], *more], "properties": {**base["properties"], **more}}


def job(before: dict[str, Any]) -> dict[str, Any]:
    """For the job file: every entry with its key and what the person decided."""
    def said(key: str) -> str:
        r = before["review"].get(key) or {}
        word = {"ok": "保持 / 采用", "change": "要求修改", "hold": "保留待定"}.get(r.get("choice", ""), "未确认")
        return word + (f"：{r['text']}" if r.get("text") else "")
    out: dict[str, Any] = {"conflicts": [], "proposals": [], "gaps": []}
    for d, r in before["docs"].items():
        for name, mark, fields in (("conflicts", "", CONFLICT), ("proposals", "p", ("id", *PROPOSAL))):
            out[name] += [{"key": f"{d}:{mark}{i}", "doc": d, **{k: c.get(k, "") for k in fields},
                           **({"code": c["code"]} if c.get("code") else {}), "confirmed": said(f"{d}:{mark}{i}")}
                          for i, c in enumerate(r[name]) if not code_only(c)]
        out["gaps"] += [{"doc": d, **{k: g.get(k, "") for k in tbds.FIELDS}} for g in r["new_gaps"]]
    return out


RULE = ("- 改完后，把任务文件 `review_items` 里的 `conflicts`（输入冲突）、`proposals`（设计建议）、`gaps`（缺口）按这一轮的意见、现在的输入和改后的文档"
        "逐条核对，结果写进返回的 JSON。`confirmed` 是人工确认的结果，仍然成立、内容没变的不用报。这一轮又发现的输入冲突列为新增；"
        "新提出的设计建议在正文加【待评审-编号】，编号接着用过的最大号往下排，并列为新增。\n")
RETURNS = ("另外返回核对结果（没有的给空数组）：`conflicts_gone` / `proposals_gone` 不再成立的条目的 `key`；"
           "`conflicts_changed` / `proposals_changed` 仍然存在、但说法或文档采用的写法变了的条目，写 `key` 和更新后的全部内容"
           "（按验收人的确认改过的冲突也在这里更新 `adopted`；意见已经定下来、去掉了标记的建议不用报）；"
           "`conflicts_new` / `proposals_new` 新增的条目，`doc` 写属于哪份文档；`gaps` 现在仍然存在的全部缺口，正文里每一处 TBD 都要有一行（"
           f"{tbds.GAP_TEXT}）。")


def _number(x: Any) -> int:
    return int(m.group()) if (m := re.search(r"\d+", str(x or ""))) else 0


def merge(task: dict[str, Any], before: dict[str, Any], data: dict[str, Any], rnd: int) -> list[str]:
    """The agent's answer into the lists. What no longer holds goes; what reads differently now is confirmed again, unless
    it is what the person asked for in this very round; new entries come in unconfirmed; the rest keeps its
    confirmation (its key is the position in the list). Always from the lists as they were before the round, so
    doing it twice (after a pause) is the same as once. Returns what happened, for 验收记录."""
    before, res = copy.deepcopy(before), task["results"]
    old, review, note = before["review"], {}, {"gone": [], "changed": [], "new": []}
    first = next(iter(before["docs"]), "")
    for d, r in before["docs"].items():
        lists = {}
        for name, mark, fields in (("conflicts", "", CONFLICT), ("proposals", "p", PROPOSAL)):
            word = "设计建议" if mark else "冲突"
            gone = {str(k) for k in data.get(f"{name}_gone") or []} | {f"{d}:{mark}{i}" for i, c in enumerate(r[name]) if code_only(c)}
            r[name] = [{k: v for k, v in c.items() if k != "code"} for c in r[name]]
            changed = {c.get("key"): c for c in data.get(f"{name}_changed") or []}
            new = [{k: v for k, v in c.items() if k != "doc"} for c in data.get(f"{name}_new") or [] if (c.get("doc") or first) == d]
            taken, kept = {_number(c.get("id")) for c in new} if mark else set(), []
            for i, c in enumerate(r[name]):
                key = f"{d}:{mark}{i}"
                said, now = old.get(key), changed.get(key)
                if key in gone:
                    note["gone"].append(f"{word}「{c.get('item', '')}」")
                    continue
                if now and any(now.get(k, "") != c.get(k, "") for k in fields):
                    c.update({k: now.get(k, "") for k in fields})
                    note["changed"].append(f"{word}「{c['item']}」")
                    if said and not (said.get("choice") == "change" and said.get("applied") == rnd):
                        said = None
                        if mark:
                            c["marked"] = False       # its mark may be gone from the text: settle_proposals looks again
                if said:
                    review[f"{d}:{mark}{len(kept)}"] = said
                    if mark and _number(c.get("id")) in taken:      # its number is used again: that mark is the new one's
                        c["id"] = ""
                kept.append(c)
            note["new"] += [f"{word}「{c.get('item', '')}」" for c in new]
            lists[name] = kept + new
        gaps = [{k: g.get(k, "") for k in tbds.FIELDS} for g in data.get("gaps") or [] if (g.get("doc") or first) == d]
        if d.startswith("swdd:"):
            m = res["swdd"]["modules"][d[5:]]
            m["deviations"], m["new_gaps"] = [c["item"] for c in lists["conflicts"]], gaps
        else:
            res[d].update(lists, new_gaps=gaps)
    task["conflict_review"] = review
    return [f"{word} {len(note[k])} 条：" + "、".join(note[k]) for k, word in
            (("gone", "不再成立，已去掉"), ("changed", "内容有更新"), ("new", "新增，待确认")) if note[k]]
