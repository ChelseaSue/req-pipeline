#!/usr/bin/env python3
"""Versions that the project and the input documents already state, so that no document marks them 【TBD】.

Tools (compiler, linker) are read from what the project was built with -- linker maps, project files, the built image,
the static libraries -- never from what is installed on this computer: that may be another version. Libraries and
generated configuration from version macros and file headers; documents from their headers, footers, first pages and
file names.

    python source_facts.py [--code <source folder>]... [--build <folder>]... [--doc <file or folder>]... [--out <facts.json>] [--json]

--build: where the project was built when that is not in --code (a fresh checkout has no build output); only the tools are read there.

Everything found carries the file it was read from. What could not be read is listed under `unread`: look yourself.
Reads only. Exit code 0, 2 for wrong arguments.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

SKIP = {".git", ".svn", ".hg", "node_modules", "__pycache__", ".metadata", ".venv", ".vs"}
IMAGE = {".out", ".elf", ".axf"}
LIBRARY = {".a", ".lib"}
DOCUMENTS = {".pdf", ".docx", ".xlsx", ".xlsm", ".pptx", ".doc", ".xls", ".ppt"}
MAX_IMAGE = 80 * 1024 * 1024
MAX_BINARIES = 500 * 1024 * 1024            # of all images and libraries together
MAX_FILES = 60000
MAX_DOCS = 80
NUM = r"\d+(?:\.\d+)+"

COMPILERS = (                                       # as the tools write themselves into object files
    ("IAR C/C++ Compiler for Arm", re.compile(rb"IAR ANSI C/C\+\+ Compiler V(\d+(?:\.\d+)+)")),
    ("GCC", re.compile(rb"GCC: \([^)\0]{0,120}\) (\d+\.\d+\.\d+)")),
    ("Arm Compiler", re.compile(rb"Component: (?:ARM|Arm) Compiler (\d+\.\d+(?:\.\d+)?(?: update \d+)?)")),
    ("TASKING", re.compile(rb"TASKING [^\0\n]{0,60}?v(\d+\.\d+r\d+)")),
    ("Green Hills", re.compile(rb"Green Hills [^\0\n]{0,60}?v?(\d{4}\.\d+(?:\.\d+)?)")),
)


def read(p: Path, limit: int) -> str:
    try:
        with p.open("rb") as f:
            return f.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def files_in(root: Path) -> list[Path]:
    out: list[Path] = []
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP)
        out += [Path(d) / n for n in sorted(names) if not n.lower().startswith(("backup of ", "~$"))]
        if len(out) > MAX_FILES:
            break
    return out


class Found:
    """(name, version) -> where it was read, in the order found."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, list[str]]] = {}

    def add(self, name: str, version: str, how: str, file: str) -> None:
        files = self.rows.setdefault((name, version), {}).setdefault(how, [])
        if file not in files:
            files.append(file)

    def out(self) -> list[dict[str, str]]:
        def where(by: dict[str, list[str]]) -> str:
            return "；".join(f"{how}：{fs[0]}" + (f" 等 {len(fs)} 个" if len(fs) > 1 else "") for how, fs in by.items())
        return [{"name": n, "version": v, "from": where(by)} for (n, v), by in self.rows.items()]


def tools_of(files: list[Path], rel) -> list[dict[str, str]]:
    f, left = Found(), MAX_BINARIES
    for p in files:
        ext, low = p.suffix.lower(), p.name.lower()
        if ext == ".map":
            text = read(p, 200_000)
            if m := re.search(rf"IAR ELF Linker V({NUM})", text):
                f.add("IAR ELF Linker for Arm", m[1], "链接 map", rel(p))
            if m := re.search(rf"Component: (?:ARM|Arm) Compiler ({NUM}(?: update \d+)?)", text):
                f.add("Arm Compiler", m[1], "链接 map", rel(p))
            if m := re.search(r"[/\\]gcc[/\\]([\w.-]+)[/\\](\d+\.\d+\.\d+)[/\\]", text):
                f.add(f"GCC（{m[1]}）", m[2], "链接 map", rel(p))
        elif ext == ".ewp":
            text = read(p, 4_000_000)
            m = next((m for key in ("OGLastSavedByProductVersion", "OGProductVersion")
                      if (m := re.search(rf"<name>{key}</name>\s*<state>({NUM})</state>", text))), None)
            if m:
                f.add("IAR Embedded Workbench for Arm", m[1], "工程文件", rel(p))
        elif ext in (".uvprojx", ".uvproj"):
            for m in re.finditer(r"<pCCUsed>[^<]*?V(\d+[^:<]*)::", read(p, 2_000_000)):
                f.add("Arm Compiler（Keil MDK）", m[1].strip(), "工程文件", rel(p))
        elif low == ".cproject":
            for m in re.finditer(r'<toolChain\b[^>]*\bname="([^"]*?(\d+(?:\.\d+)+)[^"]*)"', read(p, 2_000_000)):
                f.add(m[1], m[2], "工程文件", rel(p))
        elif ext in IMAGE | LIBRARY:
            try:
                size = p.stat().st_size
                data = p.read_bytes() if size <= min(MAX_IMAGE, left) else b""
                left -= len(data)
            except OSError:
                continue
            for name, pat in COMPILERS:
                n = Counter(m.decode("ascii", "replace") for m in pat.findall(data))
                if ext in IMAGE:                      # an image also holds what its libraries were built with
                    n = Counter(dict(n.most_common(1)))
                for v in n:
                    f.add(name if ext in IMAGE else f"{name}（只是这个库的编译版本）", v,
                          "编译产物" if ext in IMAGE else "静态库", rel(p))
    order = {"编译产物": 0, "链接 map": 0, "工程文件": 1, "静态库": 2}      # what it was really built with comes first
    return sorted(f.out(), key=lambda r: order[r["from"].split("：")[0]])


SW_MACRO = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+?)_SW_(MAJOR|MINOR|PATCH)_VERSION(\w*)[ \t]+\(?[ \t]*(0x[0-9A-Fa-f]+|\d+)", re.M)
STR_MACRO = re.compile(rf'^[ \t]*#[ \t]*define[ \t]+(\w*VERSION\w*)[ \t]+\(?[ \t]*"[Vv]?({NUM})[^"\n]*"', re.M)
SAID = re.compile(rf"\b((?:\w+[ \t]+){{0,3}}(?:library|sdk|driver|stack|kernel)(?:[ \t]+\w+){{0,2}}?)[ \t]+version[ \t]*[:：][ \t]*[Vv]?({NUM})", re.I)
HISTORY = re.compile(r"^[ \t*/]*(\d+\.\d+(?:\.\d+)?)[ \t]+(\d{1,2}/\d{1,2}/\d{4}|\d{4}[-/]\d{1,2}[-/]\d{1,2})[ \t]+([^\s*]+)", re.M)


PART = re.compile(r"(?:_|^)(?:\w*CFG\w*|\w*TYPES\w*|CBK|MEMMAP|EXTERNALS|H)$|^(?:COMPILER|PLATFORM|STD)\w*$", re.I)     # a part of a module
TOGETHER = 4


def libraries_of(files: list[Path], rel) -> list[dict[str, str]]:
    """Modules of one package carry one version: those are one row."""
    f, parts, made = Found(), {}, {}
    for p in files:
        if p.suffix.lower() not in (".h", ".hpp"):
            continue
        text = read(p, 65536)
        if "ersion" not in text and "VERSION" not in text:
            continue
        for m in SW_MACRO.finditer(text):
            parts.setdefault(m[1], {}).setdefault(m[3], {"file": rel(p)})[m[2]] = str(int(m[4], 0))
        for m in STR_MACRO.finditer(text):
            f.add(m[1], m[2], "版本宏", rel(p))
        for m in SAID.finditer(text[:6000]):
            f.add(f"{p.name}：{m[1].strip()}", m[2], "文件头", rel(p))
        if re.search(r"_cfg\.h$", p.name, re.I) and (rows := HISTORY.findall(text[:4000])):
            made.setdefault((rows[-1][0], rows[-1][2]), []).append(p)
    same: dict[str, list[tuple[str, str]]] = {}
    for name, by in parts.items():
        if PART.search(name) and len(parts) > 1:
            continue
        suffix = "" if "" in by else sorted(by)[0]    # COM_SW_..._CFG says which stack a configuration was made for
        v = by[suffix]
        if "MAJOR" in v and "MINOR" in v:
            same.setdefault(".".join(v[k] for k in ("MAJOR", "MINOR", "PATCH") if k in v), []).append((name, v["file"]))
    for version, mods in same.items():
        if len(mods) >= TOGETHER:
            f.add(f"{'、'.join(n for n, _ in mods[:12])}{f' 等 {len(mods)} 个模块' if len(mods) > 12 else ''}", version, "版本宏",
                  f"{mods[0][1]} 等 {len(mods)} 个")
        else:
            for n, file in mods:
                f.add(n, version, "版本宏", file)
    for (version, author), ps in made.items():
        if len(ps) >= 3 and int(version.split(".")[0]):                              # one tool wrote them all: its version, or that of its output format
            f.add(f"生成的配置文件（修订记录的作者：{author}；是不是配置工具本身的版本要核对）", version, "文件头",
                  f"{rel(ps[0])} 等 {len(ps)} 个")
    return f.out()


# ------------------------------------------------------------------ documents
LABELLED = re.compile(rf"(?:\bversion|\bver\b\.?|\brev(?:ision)?\b\.?|版本号?|版次)[ \t]*(?:no\.?)?[ \t]*[:：]?[ \t]*V?[ \t]*({NUM})", re.I)
BARE = re.compile(r"(?<![\w.])V(\d+\.\d+(?:\.\d+)*)(?![\w.])")
NAMED = re.compile(r"(?:^|[_\s\-（(])V[_ ]?(\d{1,3}(?:[._]\d{1,3}(?!\d))+)", re.I)     # V1.0_20260921: 1.0
DATE = re.compile(r"(?:\bdate|日期)[ \t]*[:：]?[ \t]*(20\d\d[-/.]\d{1,2}[-/.]\d{1,2})", re.I)
NUMBER = re.compile(r"(?:document (?:id|no\.?|number)|文件编号|文档编号)[ \t]*[:：]?[ \t]*([A-Z][\w&/-]*\d[\w&/-]*)", re.I)


def pdftotext() -> str:
    """The tool on PATH, or the one that comes with Git for Windows."""
    found = shutil.which("pdftotext")
    git = None if found else shutil.which("git")
    for up in (Path(git).resolve().parents if git else ()):
        p = up / "mingw64" / "bin" / "pdftotext.exe"
        if p.is_file():
            return str(p)
    return found or ""


def pdf_text(p: Path) -> str | None:
    """The first three pages, with their headers and footers; None when nothing here can read a PDF."""
    try:
        from pypdf import PdfReader
        return "\n".join(x.extract_text() or "" for x in PdfReader(str(p)).pages[:3])
    except ImportError:
        pass
    except Exception:                                 # noqa: BLE001 - a file it cannot take: the other tool
        pass
    exe = pdftotext()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-f", "1", "-l", "3", "-layout", "-enc", "UTF-8", str(p), "-"], capture_output=True, timeout=30)
        return r.stdout.decode("utf-8", errors="replace") if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _words(xml: bytes, end: str) -> str:
    return re.sub(r"<[^>]+>", "", re.sub(end, "\n", xml.decode("utf-8", errors="replace")))


def office_text(p: Path) -> tuple[str, str] | None:
    """(what the document itself says at its beginning, its headers and footers). A company form prints the version of
    the form there: that is not the version of the document."""
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            if p.suffix.lower() == ".docx":
                body = _words(z.read("word/document.xml"), r"</w:p>|</w:tc>")
                edge = "\n".join(_words(z.read(n), r"</w:p>|</w:tc>") for n in names if re.match(r"word/(header|footer)\d*\.xml$", n))
                return "\n".join([x for x in body.splitlines() if x.strip()][:80]), edge
            if p.suffix.lower() == ".pptx":
                return _words(z.read("ppt/slides/slide1.xml"), r"</a:p>") if "ppt/slides/slide1.xml" in names else "", ""
            if "xl/sharedStrings.xml" in names:
                return "\n".join(_words(z.read("xl/sharedStrings.xml"), r"</si>").splitlines()[:80]), ""
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    return "", ""


def most(found: list[str]) -> str:
    return Counter(found).most_common(1)[0][0] if found else ""


def document(p: Path) -> dict[str, str]:
    """{file, version, from, ...}; `version` "" when none was found, `unread` when the file could not be read."""
    named = m[1].replace("_", ".") if (m := NAMED.search(p.stem)) else ""
    out = {"file": p.name, "path": p.as_posix(), "version": "", "from": ""}
    ext, edge = p.suffix.lower(), ""
    if ext == ".pdf":
        text = pdf_text(p)
    elif ext in (".doc", ".xls", ".ppt"):
        text = None
    else:
        got = office_text(p)
        text, edge = got if got is not None else (None, "")
    if text is None:
        out["unread"] = "没有能读这种文件的工具，请打开文件核对"
        text = ""
    inside = most(LABELLED.findall(text)) or (most(BARE.findall(text)) if ext == ".pdf" else "")
    if ext == ".pdf" and inside:
        out.update(version=inside, **{"from": "前三页（含页眉页脚）"})
    elif named:
        out.update(version=named, **{"from": "文件名"})
    elif inside:
        out.update(version=inside, **{"from": "文件开头"})
    if named and inside and named != inside:
        out["other"] = f"文件名写 {named}，{'前三页' if ext == '.pdf' else '文件开头'}写 {inside}，两处不同，请核对"
    if form := most(LABELLED.findall(edge) + BARE.findall(edge)):
        out["form"] = f"页眉页脚写 {form}：公司表单的模板版本一般写在这里，不要当成文档版本"
    if m := DATE.search(text):
        out["date"] = m[1]
    if m := NUMBER.search(text):
        out["number"] = m[1]
    return out


def collect(code: list[str], docs: list[str], build: list[str] | None = None) -> dict[str, list]:
    code_tops, build_tops = ([Path(c) for c in some if Path(c).is_dir()] for some in (code, build or []))
    tops = [*code_tops, *build_tops]
    files = list(dict.fromkeys(f for r in code_tops for f in files_in(r)))
    built = list(dict.fromkeys([*(f for r in build_tops for f in files_in(r)), *files]))

    def rel(p: Path) -> str:
        top = next(r for r in tops if r in p.parents)
        return f"{top.name}/{p.relative_to(top).as_posix()}"
    papers: list[Path] = []
    for d in docs:
        p = Path(d)
        papers += [x for x in files_in(p) if x.suffix.lower() in DOCUMENTS] if p.is_dir() else [p] if p.is_file() and p.suffix.lower() in DOCUMENTS else []
    rows = [document(p) for p in list(dict.fromkeys(papers))[:MAX_DOCS]]
    return {"tools": tools_of(built, rel), "libraries": libraries_of(files, rel),
            "documents": [r for r in rows if r["version"]],
            "unread": [{"file": r["file"], "path": r["path"], "why": r.get("unread") or "没有找到版本号，请打开文件核对"}
                       for r in rows if not r["version"]]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从工程和输入文件里读出工具、库和文档的版本")
    ap.add_argument("--code", action="append", default=[], help="源码目录，可多次")
    ap.add_argument("--build", action="append", default=[], help="构建目录（只读工具版本），源码目录里没有编译产物时给，可多次")
    ap.add_argument("--doc", action="append", default=[], help="输入文件或目录，可多次")
    ap.add_argument("--out", help="把结果写到这个 JSON 文件")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if not (a.code or a.doc or a.build):
        ap.error("至少给一个 --code、--build 或 --doc")
    res = collect(a.code, a.doc, a.build)
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
        return 0
    for title, key in (("工具（工程实际使用的）", "tools"), ("库和生成的配置", "libraries")):
        print(f"{title}：{len(res[key])} 项")
        for r in res[key]:
            print(f"  {r['name']}  {r['version']}  ← {r['from']}")
    print(f"文档：{len(res['documents'])} 份")
    for r in res["documents"]:
        print(f"  {r['file']}  {r['version']}  ← {r['from']}" + "".join(f"；{r[k]}" for k in ("other", "form") if r.get(k)))
    for r in res["unread"]:
        print(f"  {r['file']}  {r['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
