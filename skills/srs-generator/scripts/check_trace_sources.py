#!/usr/bin/env python3
"""Review aid for the 「覆盖需求」 field: lists requirement → system requirement links whose texts share
nothing concrete (signals, message IDs, numbers with units, rare Chinese terms).

A link should point to the system requirement whose text actually contains what the software requirement
implements. Links made by topic ("both are about the CPU") show up here with no shared content.
The output is for a person to review; the script changes nothing and always exits 0 (2 on unusable input).

usage: check_trace_sources.py <系统需求.docx|.md|.txt> <srs.md> [--id-pattern REGEX] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_ID = r"SR-\d{2}-\d{3}|SYS-\d{3,5}"
WEAK_SHARED, WEAK_RATIO, WEAK_TITLE, SHORT_SECTION = 1, 0.35, 0.5, 200


def system_text(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        script = Path(__file__).with_name("extract_docx.py")
        res = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True,
                             encoding="utf-8")
        return res.stdout
    return path.read_text(encoding="utf-8")


def sections(text: str, id_rx: re.Pattern) -> dict[str, str]:
    """System requirement ID → its section: from a heading naming the ID to the next heading of the same or a
    higher level."""
    out, cur, level = {}, None, 0
    for ln in text.splitlines():
        m = id_rx.search(ln)
        if not ln.startswith("#") and m and m.group(0) not in out and len(ln) < 120 \
                and re.search(rf"[（(]\s*{re.escape(m.group(0))}\s*[)）]", ln):
            cur, level = m.group(0), 99                 # a requirement titled by a plain paragraph
            out[cur] = ln
            continue
        if ln.startswith("#"):
            lv = len(ln) - len(ln.lstrip("#"))
            m = id_rx.search(ln)
            if m:
                cur, level = m.group(0), lv
                out[cur] = ln
                continue
            if cur and lv <= level:
                cur = None
        if cur:
            out[cur] += "\n" + ln
    return out


def tokens(s: str) -> set[str]:
    t = {x.upper() for x in re.findall(r"0x[0-9A-Fa-f]+", s)}
    t |= {x for x in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", s)}
    t |= {re.sub(r"\s", "", x) for x in re.findall(r"\d+(?:\.\d+)?\s*(?:ms|s|V|℃|%|A|KB|Hz|km/h)", s)}
    return t


def bigrams(s: str) -> set[str]:
    s = re.sub(r"[^\u4e00-\u9fff]", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def requirements(srs: str):
    for blk in re.split(r"\n(?=\*\*)", srs):
        rid = re.search(r"^\|\s*需求ID\s*\|\s*(\S+)\s*\|", blk, re.M)
        if not rid:
            continue
        get = lambda f: (re.search(rf"^\|\s*{f}\s*\|\s*(.*?)\s*\|\s*$", blk, re.M) or [None, ""])[1]
        yield rid.group(1), get("标题"), get("描述"), get("覆盖需求")


def check(sys_text: str, srs_text: str, id_pattern: str = DEFAULT_ID) -> dict:
    id_rx = re.compile(id_pattern)
    sec = sections(sys_text, id_rx)
    result = {"system_sections": len(sec), "links": 0, "weak": [], "unknown": []}
    for rid, title, desc, cover in requirements(srs_text):
        own = title + desc
        for sid in dict.fromkeys(id_rx.findall(cover)):
            result["links"] += 1
            st = sec.get(sid)
            if st is None:
                result["unknown"].append({"req": rid, "sys": sid})
                continue
            shared = tokens(own) & tokens(st)
            ba = bigrams(own)
            ratio = len(ba & bigrams(st)) / max(1, len(ba))
            bt = bigrams(title)
            title_ratio = len(bt & bigrams(st)) / max(1, len(bt))
            if len(shared) <= WEAK_SHARED and ratio < WEAK_RATIO and title_ratio < WEAK_TITLE:
                result["weak"].append({"req": rid, "title": title, "sys": sid,
                                       "sys_heading": st.splitlines()[0].lstrip("# ").strip(),
                                       "shared": sorted(shared), "ratio": round(ratio, 2),
                                       "short_section": len(st) < SHORT_SECTION})
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("system_requirements")
    ap.add_argument("srs")
    ap.add_argument("--id-pattern", default=DEFAULT_ID, help=f"系统需求编号的正则（默认 {DEFAULT_ID}）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys_text = system_text(Path(a.system_requirements))
    res = check(sys_text, Path(a.srs).read_text(encoding="utf-8"), a.id_pattern)
    if not res["system_sections"]:
        print("系统需求里没有找到以编号命名的标题，检查 --id-pattern", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    print(f"系统需求 {res['system_sections']} 节，回链 {res['links']} 处，需人工复核 {len(res['weak'])} 处")
    for u in res["unknown"]:
        print(f"  ✗ {u['req']} 回链的 {u['sys']} 在系统需求里没有对应章节")
    for w in sorted(res["weak"], key=lambda w: (w["short_section"], w["sys"], w["req"])):
        tag = "（系统需求仅引用外部规范，按主题确认）" if w["short_section"] else ""
        print(f"  ? {w['req']} {w['title']} → {w['sys']} {w['sys_heading']}  共有要素 {w['shared'] or '无'}{tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
