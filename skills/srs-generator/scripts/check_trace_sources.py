#!/usr/bin/env python3
"""Review aid for the 「覆盖需求」 field: lists requirement → system requirement links whose texts share
nothing concrete (signals, message IDs, numbers with units, rare Chinese terms).

A link should point to the system requirement whose text actually contains what the software requirement
implements. Links made by topic ("both are about the CPU") show up here with no shared content.
The output is for a person to review; the script changes nothing and always exits 0 (2 on unusable input: a
format it cannot read, no system requirement sections, no requirement definitions in the SRS -- never a clean
result over nothing checked).

usage: check_trace_sources.py <系统需求.docx|.md|.txt|.pdf> <srs.md> [--id-pattern REGEX] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_common import field_of, parse_requirements, split_cover  # noqa: E402  pipe and HTML tables (Word-converted SRS)

DEFAULT_ID = r"SR-\d{2}-\d{3}|SYS-\d{3,5}"
WEAK_SHARED, WEAK_RATIO, WEAK_TITLE, SHORT_SECTION = 1, 0.35, 0.5, 200


class Unusable(Exception):
    """An input the script cannot use; reported with exit code 2, never as a clean result."""


def system_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        script = Path(__file__).with_name("extract_docx.py")
        res = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True,
                             encoding="utf-8")
        if res.returncode != 0:
            raise Unusable(f"读取 Word 失败：{(res.stderr or res.stdout).strip()[-300:]}")
        return res.stdout
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise Unusable("系统需求是 PDF：安装 pypdf（pip install pypdf）后可直接读取，或先另存为 .docx")
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if ext not in (".md", ".txt", ".markdown"):
        raise Unusable(f"不支持的系统需求格式 {ext or '（无扩展名）'}：请用 .docx、.md、.txt 或 .pdf")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise Unusable(f"{path.name} 不是 UTF-8 文本")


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
    """(ID, title, description, covered system requirements) of every requirement definition, by the parser the
    matrix uses (field tables and one-row-per-requirement tables, pipe or HTML)."""
    for req in parse_requirements(srs):
        yield (req.id, req.title or field_of(req, r"^(标题|title)"), field_of(req, r"^(描述|description)"),
               split_cover(field_of(req, r"^(覆盖需求|covered\s*req)"))[0])


def check(sys_text: str, srs_text: str, id_pattern: str = DEFAULT_ID) -> dict:
    id_rx = re.compile(id_pattern)
    sec = sections(sys_text, id_rx)
    result = {"system_sections": len(sec), "requirements": 0, "links": 0, "weak": [], "unknown": []}
    for rid, title, desc, cover in requirements(srs_text):
        result["requirements"] += 1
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
    try:
        sys_text = system_text(Path(a.system_requirements))
        srs_text = Path(a.srs).read_text(encoding="utf-8")
    except (Unusable, OSError, UnicodeDecodeError) as e:
        print(f"不能核对：{e}", file=sys.stderr)
        return 2
    res = check(sys_text, srs_text, a.id_pattern)
    if not res["system_sections"]:
        print("系统需求里没有找到以编号命名的标题，检查 --id-pattern", file=sys.stderr)
        return 2
    if not res["requirements"]:
        print("SRS 里没有解析到需求定义（需求表要有「需求ID」字段），没有核对任何回链", file=sys.stderr)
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
