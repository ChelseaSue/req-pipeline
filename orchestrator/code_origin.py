"""Who wrote a C file: a supplier, a configuration tool, or the project itself.

User decision 2026-12-31: supplier code and generated code (chip SDK, AUTOSAR stack, generated configuration) gets no
detailed design and no unit test; the SAD says what was chosen, how it is configured and which interfaces are used, and
the integration test stubs it. Hand-written code is designed and tested as usual, whatever folder it is in: the MCAL
folder of a real project held mostly the company's own drivers.

Only the comment at the top of a file is read. Whatever is not clearly marked counts as the project's own code, so a
wrong guess lists a folder too many, never one too few. No model, no list of a project's folders."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

SRC_EXTS = (".c", ".h")
VENDOR, GENERATED = "供应商代码", "工具生成"
HEAD = 6000                                     # bytes read of each file

_COMMENT = re.compile(rb"\A(?:\xef\xbb\xbf)?\s*(?:(?:/\*.*?(?:\*/|\Z)|//[^\n]*(?:\n|\Z))\s*)+", re.S)
_GENERATED = re.compile(rb"auto(?:matically)?[- ]?generated|(?:file|code|configuration)\s+(?:is|was|has been)\s+(?:\w+\s+)?generated"
                        rb"|^[\s*/|#]*generated\s+(?:by|with|from|using)\b"
                        rb"|do\s+not\s+(?:edit|modify|change)\s+(?:this\s+file|by\s+hand|manually)", re.I | re.M)
# texts of supplier licences that name no supplier we have to know
_LICENCE = re.compile(rb"use\s+(?:[*/|\s]*)exclusively\s+with\b.{0,80}?\b(?:microcontroller|products?|devices?)\b"
                      rb"|redistribution\s+and\s+use\s+in\s+source\s+and\s+binary\s+forms"
                      rb"|permission\s+is\s+hereby\s+granted,\s+free\s+of\s+charge"
                      rb"|licensed\s+under\s+the\s+apache\s+license|SPDX-License-Identifier", re.I | re.S)
_NAMES = re.compile(rb"\b(?:vector\s+informatik|elektrobit|etas\s+gmbh|hirain|isoft|kpit|mentor\s+graphics|nxp|freescale|infineon|"
                    rb"renesas|stmicroelectronics|texas\s+instruments|microchip|cypress|spansion|gigadevice|nuvoton|arm\s+(?:limited|ltd)|"
                    rb"segger|iar\s+systems|green\s+hills|synopsys|wind\s+river|amazon\.com|real\s+time\s+engineers)\b", re.I)
_OWNER = re.compile(rb"copyright|\(c\)|\xc2\xa9|\bauthor|\bcompany|proprietary|authori[sz]ation", re.I)
_COPYRIGHT = re.compile(rb"copyright.*(?:19|20)\d\d|\(c\).*(?:19|20)\d\d", re.I)
# a tool writes the frame, a person fills it in: may hold the project's own code
_FILLED_IN = re.compile(r"callout|_cbk$", re.I)
_USER_CODE = re.compile(rb"USER\s+CODE\s+BEGIN|<\s*USERBLOCK", re.I)

_cache: dict[str, tuple[tuple[int, int], str]] = {}


def of_text(data: bytes) -> str:
    """The origin a file's leading comment states: 供应商代码, 工具生成 or ""."""
    m = _COMMENT.match(data[:HEAD])
    if not m:
        return ""
    text = m.group(0)
    if _LICENCE.search(text):
        return VENDOR
    lines = text.splitlines()
    owners = [x for x in lines if _OWNER.search(x)]
    if any(_COPYRIGHT.search(x) and not _NAMES.search(x) for x in owners):
        return ""                               # somebody else's name on it: the project's own, or not known
    if _GENERATED.search(text):
        return GENERATED
    # a driver that names the chip it drives is no supplier code: only the lines that say whose the file is
    return VENDOR if any(_NAMES.search(x) for x in owners) else ""


def of_file(path: str | Path) -> str:
    p = Path(path)
    if _FILLED_IN.search(p.stem):
        return ""
    try:
        st = p.stat()
        key, stamp = str(p), (st.st_mtime_ns, st.st_size)
        if key in _cache and _cache[key][0] == stamp:
            return _cache[key][1]
        with open(p, "rb") as f:
            data = f.read(HEAD)
            res = of_text(data)
            if res and _USER_CODE.search(data + f.read()):
                res = ""
    except OSError:
        return ""
    _cache[key] = (stamp, res)
    return res


def of_folders(root: str | Path, files: list[str], folders: list[str]) -> dict[str, str]:
    """{folder: 供应商代码 / 工具生成} for the folders in which every C file is marked so (the headers count when there
    is no .c file). `files`: paths relative to `root`; `folders`: absolute. A file belongs to the deepest of the folders."""
    root = Path(root)
    base = root.as_posix().rstrip("/") + "/"
    rel = {f[len(base):] if f.startswith(base) else f: f for f in folders}
    held: dict[str, list[str]] = {}
    for f in files:
        if not f.lower().endswith(SRC_EXTS):
            continue
        d = next((x for x in map(str, PurePosixPath(f).parents) if x in rel), "")
        if d:
            held.setdefault(d, []).append(f)
    for d, fs in held.items():
        held[d] = [f for f in fs if f.lower().endswith(".c")] or fs

    def folder(d: str) -> str:
        kinds = set()
        for f in held[d]:
            k = of_file(root / f)
            if not k:                           # one own file is enough: the rest need not be read
                return ""
            kinds.add(k)
        return GENERATED if kinds == {GENERATED} else VENDOR
    with ThreadPoolExecutor(8) as pool:
        found = dict(zip(held, pool.map(folder, held)))
    return {rel[d]: k for d, k in sorted(found.items()) if k}


def own_files(root: str | Path, files: list[str]) -> list[str]:
    """`files` (relative to `root`) without the supplier's and generated C files."""
    return [f for f in files if not (f.lower().endswith(SRC_EXTS) and of_file(Path(root) / f))]
