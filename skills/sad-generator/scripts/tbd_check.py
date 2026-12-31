#!/usr/bin/env python3
"""The 【TBD】 of an SRS or SAD: where each one stands, and those that must not be a TBD.

A TBD is for what somebody else has to say. Not a TBD (references/tbd-rules.md): a version that source_facts.py read;
the software's own design values (times, CPU load), which get a target instead of waiting for a measurement; known-defect
lists of tools and components; what a chip can do.

    python tbd_check.py <doc.md> [--facts <facts.json>] [--baseline <earlier.md>] [--json]

--baseline: TBDs that the earlier version already had are listed but not judged. Exit code 0 fine, 1 something to correct,
2 the document could not be read.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

TBD = re.compile(r"【TBD[^】]*】?")
HEAD = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
ITEM = re.compile(r"^\|\s*(?:软件)?(?:需求|条目|组件)\s*ID\s*\|\s*([^|\s]+)\s*\|", re.I)
VERSION = re.compile(r"版本")
MEASURE = re.compile(r"实测|样件|台架|测量|测试(?:值|数据|结果)|待测")
OWN_VALUE = re.compile(r"CPU ?负载|负载率|(?:执行|运行|启动|初始化|跳转)[^，。；、]{0,8}时间|时间预算", re.I)
DEFECTS = re.compile(r"缺陷(?:清单|列表)|勘误|已知问题|bug ?(?:清单|列表|list)", re.I)
CHIP = re.compile(r"(?:擦写|写入|编程|擦除)[^，。；]{0,4}(?:寿命|次数)|是否(?:支持|具备|带有?|有)[^，。；]{0,12}(?:ECC|EDC|MPU|CRC)"
                  r"|(?:ECC|EDC|MPU)[^，。；]{0,4}(?:能力|是否)", re.I)
OTHERS = re.compile(r"客户|整车|OEM|系统需求|主机厂|FDTI|FRTI")     # somebody else sets the limit
RULES = (
    ("defects", DEFECTS, "已知缺陷只写影响本设计的约束和规避办法；没有收到清单时写「截至本版未收到影响本设计的已知问题」，不标 TBD"),
    ("chip", CHIP, "这是芯片特性，不是软件的待定项：能力写软件怎样使用、没有时怎样替代；寿命写成软件自己的上限（寿命期内每个扇区最多擦除多少次）和依据"),
    ("measure", MEASURE, "文档写设计目标，不等实测：按芯片主频、周期、需求的上限和同类设计给出目标值和依据，加【待评审-编号】；实测留给测试阶段验证"),
    ("value", OWN_VALUE, "软件自己的时间和负载要给目标值和依据，加【待评审-编号】，不标 TBD"),
)


def inner(tbd: str) -> str:
    """What a mark says: 【TBD-待补充：X】 -> X."""
    return re.sub(r"^【TBD\s*[-－—]?\s*(?:待补充|待评审)?\s*[:：]?\s*|】$", "", tbd).strip()


def norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s)).lower()


def tbds(text: str) -> list[dict]:
    """Every mark outside code blocks: {line, section, item, text, around}."""
    out, section, item, fence = [], "", "", False
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        if m := HEAD.match(line):
            section, item = m[1], ""
        elif m := ITEM.match(line):
            item = m[1]
        elif not line.strip():
            item = ""
        out += [{"line": i, "section": section, "item": item, "text": m.group(), "around": line.strip()} for m in TBD.finditer(line)]
    return out


def core(name: str) -> str:
    """A file or tool name without version, date and extension, to find it in a sentence."""
    s = re.sub(r"\.(?:pdf|docx?|xlsx?|xlsm|pptx?)$", "", name, flags=re.I)
    s = re.sub(r"[_\s\-（(]*V[_ ]?\d+(?:[._]\d+)+\S*|[_\s\-]*20\d{6}.*$|[（(][^）)]*[）)]", "", s, flags=re.I)
    return norm(s)


def known(row: dict, facts: dict) -> str:
    """The version asked for, when source_facts.py read it: "name version (from)"."""
    around = norm(TBD.sub("", row["around"]) + inner(row["text"]))
    for d in facts.get("documents") or []:
        c = core(d["file"])
        if len(c) >= 4 and c in around:
            return f"{d['file']} 的版本是 {d['version']}（{d['from']}）"
    for t in facts.get("tools") or []:
        word = norm(t["name"].split()[0].split("（")[0])
        if len(word) >= 3 and word in around and "只是这个库" not in t["name"]:
            return f"工程用的 {t['name']} 是 {t['version']}（{t['from']}）"
    return ""


def check(text: str, facts: dict | None = None, before: str = "") -> dict:
    rows, errors = tbds(text), []
    old = [inner(r["text"]) for r in tbds(before)] if before else []
    for r in rows:
        said = inner(r["text"])
        if r["text"].startswith("【TBD-待评审"):          # a person kept it open at the review
            r["old"] = True
            continue
        if said in old:                                # one of them each: a second one with the same words is new
            old.remove(said)
            r["old"] = True
            continue
        why = []
        if VERSION.search(said) and (v := known(r, facts or {})):
            why.append(f"{v}，照填")
        why += [w for k, pat, w in RULES if pat.search(said) and not (k == "value" and OTHERS.search(said))][:1]
        if why:
            r["wrong"] = "；".join(why)
            errors.append(f"第 {r['line']} 行（{r['item'] or r['section'] or '开头'}）{r['text']}：{r['wrong']}")
    return {"tbds": rows, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="列出文档里的 TBD，指出不该标 TBD 的")
    ap.add_argument("doc")
    ap.add_argument("--facts", help="source_facts.py 写出的 JSON")
    ap.add_argument("--baseline", help="改之前的文档：里面已有的 TBD 不再核对")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        text = Path(a.doc).read_text(encoding="utf-8", errors="replace")
        before = Path(a.baseline).read_text(encoding="utf-8", errors="replace") if a.baseline else ""
        facts = json.loads(Path(a.facts).read_text(encoding="utf-8")) if a.facts else {}
    except (OSError, ValueError) as e:
        print(f"读不了：{e}", file=sys.stderr)
        return 2
    res = check(text, facts, before)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"TBD {len(res['tbds'])} 处，其中 {len(res['errors'])} 处不该标 TBD")
        for r in res["tbds"]:
            print(f"  第 {r['line']} 行  {r['item'] or r['section']}  {r['text']}" + (f"\n      ✗ {r['wrong']}" if r.get("wrong") else ""))
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
