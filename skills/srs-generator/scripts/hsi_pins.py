"""The MCU's connections as the HSI has them: which pin goes to which hardware, in which direction, over which ECU pin.

Read from the workbook's pin table, recognised by its headings (signal direction, MCU pin), whatever sheet it is on. The
trace list beside the SRS may add a chapter 硬件接口 (references/template-structure.md): names the HSI writes in several
ways, and connections the HSI does not have (or all of them, when its table cannot be read).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from trace_common import iter_tables, plain

ARROW = re.compile(r"\s*(←\s*→|→\s*←|↔|⇔|<-+>|<=+>|→|⇒|-+>|=+>|←|⇐|<-+|<=+)\s*")
BLANK = re.compile(r"[/\\\-—\s]*|N\.?A\.?|无|none", re.I)
MCU = re.compile(r"MCU|单片机|主控(芯片)?|微控制器|SoC", re.I)
RESERVED = re.compile(r"预留|保留|reserved|未使用|not used", re.I)
TOOLING = re.compile(r"晶振|crystal|XTAL|调试|编程|烧录|SWD|JTAG|debug", re.I)       # no input or output of a feature
IDENT = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+|[A-Z][A-Z0-9]{2,}")
HEADS = {
    "way": r"方向|direction",
    "pin": r"(MCU|单片机|芯片).{0,4}(pin|引脚|管脚|端口)|^(引脚|管脚)(号|名称?)?$|^pin(\s*(no|name).*)?$",
    "ecu": r"ECU.{0,4}(pin|引脚|管脚|端口)|连接器|接插件|connector",
    "per": r"外设|peripheral",
    "module": r"processing module$|^处理模块$|^模块(名称?)?$|对端|连接对象|外部(器件|硬件)|^硬件(名称)?$",
    "about": r"描述|说明|description",
    "net": r"信号|网络|signal name|net|remark|备注",
}
NOT_DRAWN = "不画"


def norm(s: str) -> str:
    return re.sub(r"[^0-9A-Z\u4e00-\u9fff]", "", s.upper())


def _text(v) -> str:
    s = "" if v is None else str(v)
    return re.sub(r"\s+", " ", s.replace("（", "(").replace("）", ")")).strip()


def _known(v) -> str:
    return "" if BLANK.fullmatch(v) else v


def _party(s: str) -> str:
    """A name in a direction cell without its remark in brackets; spaces only where two Latin words meet."""
    s = re.sub(r"\([^)]*\)", "", s).strip(" ,，;；")
    return re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", s)


def _strong(per: str) -> str:
    """The direction the peripheral leaves no doubt about, seen from the MCU; "" otherwise."""
    into = re.search(r"ADC|\binput\b|输入|_RX\b", per, re.I)
    out = re.search(r"\boutput\b|输出|PWM|DAC|_TX\b", per, re.I)
    return "" if bool(into) == bool(out) else "in" if into else "out"


def _weak(per: str) -> str:
    return "out" if re.search(r"_(S?OUT|P?CS\d*|S?CLK|SCK)\b", per, re.I) else "in" if re.search(r"_S?IN\b", per, re.I) else ""


def columns(header: list[str], rows: list[list[str]]) -> dict[str, int] | None:
    """{what: column} when this is the heading of a pin table."""
    out: dict[str, int] = {}
    for key, pattern in HEADS.items():
        hits = [i for i, h in enumerate(header) if h and re.search(pattern, h, re.I)
                and not (key in ("pin", "per") and re.search(r"ECU|config|配置|property", h, re.I))
                and not (key == "net" and re.search(HEADS["way"] + "|" + HEADS["about"] + "|property|ASIL|属性", h, re.I))]
        if key == "net":                             # the column whose cells look like net names
            share = {i: sum(1 for r in rows if i < len(r) and IDENT.fullmatch(r[i])) for i in hits}
            hits = [max(share, key=share.get)] if share and max(share.values()) else hits
        if hits:
            out[key] = hits[0]
    cfg = next((i for i, h in enumerate(header) if re.search(r"config|配置", h, re.I) and re.search("外设|peripheral|MCU", h, re.I)), None)
    if cfg is not None:
        out["cfg"] = cfg
    return out if "pin" in out and ("way" in out or "module" in out) else None


def connections(rows: list[list[str]], at: dict[str, int], source: str) -> tuple[list[dict], list[str]]:
    """([{"hw", "peer" ("" = the MCU), "way" (from the MCU's side; of peer: hw -> peer is "in"), "net", "pin", "per",
    "ecu", "reserved", "tool", "source"}], contradictions in the table)."""
    out, bad = [], []
    for r in rows:
        get = lambda k: _known(r[at[k]]) if k in at and at[k] < len(r) else ""  # noqa: E731
        net, pin, about, per = get("net"), get("pin"), get("about"), f"{get('per')} {get('cfg')}".strip()
        ecu = get("ecu")
        ecu = "" if re.match(r"NA\b|internal|内部", ecu, re.I) else ecu
        base = {"net": net, "pin": pin, "per": per, "ecu": _party(ecu), "source": source,
                "reserved": bool(RESERVED.search(f"{ecu} {about} {net}")), "tool": bool(TOOLING.search(f"{about} {get('module')}"))}
        cell = get("way")
        parts = ARROW.split(cell)
        name = net or pin
        if len(parts) < 3:                           # no arrow: 输入 / 输出 of the pin of a module
            if not pin or not (get("module") or per):
                continue
            both = re.search(r"I\s*/\s*O|双向|in\s*/?\s*out|bi", cell, re.I)
            word = "" if both else "in" if re.match(r"I\b|in|输入", cell, re.I) else "out" if re.match(r"O\b|out|输出", cell, re.I) else ""
            way = "both" if both else word or _strong(per) or _weak(per) or "both"
            out.append({**base, "hw": _party(get("module")) or "外部硬件", "peer": "", "way": way})
            continue
        for k in range(0, len(parts) - 2, 2):
            a, arrow, b = _party(parts[k]), re.sub(r"\s", "", parts[k + 1]), _party(parts[k + 2])
            both = arrow in ("←→", "→←", "↔", "⇔") or (arrow[0] == "<" and arrow[-1] == ">")
            if arrow[0] in "←⇐<" and not both:
                a, b = b, a                          # a -> b from here on
            if not a or not b:
                continue
            if not MCU.fullmatch(a) and not MCU.fullmatch(b):
                out.append({**base, "hw": a, "peer": b, "way": "both" if both else "in"})
                continue
            if not (net or pin):                     # planned, no pin yet
                continue
            way, sure = "in" if MCU.fullmatch(b) else "out", _strong(per)
            if both:
                way = sure or _weak(per) or "both"
            elif sure and sure != way:
                bad.append(f"{name} 的信号方向写成「{cell}」，外设却是「{per}」")
                way = sure
            out.append({**base, "hw": b if MCU.fullmatch(a) else a, "peer": "", "way": way})
        ids = [{x.upper() for x in re.findall(r"(?:ADC\d*_?CH|UART|CAN|SPI|I2C|LIN)\d+", get(k), re.I)} for k in ("per", "cfg")]
        if ids[0] and ids[1] and not ids[0] & ids[1]:
            bad.append(f"{name} 的外设两处写法不同：{'、'.join(sorted(ids[0]))}，{'、'.join(sorted(ids[1]))}")
    nets: dict[str, list[str]] = {}
    for c in out:
        if c["pin"] and c["net"] and c["net"] not in nets.setdefault(c["pin"], []):
            nets[c["pin"]].append(c["net"])
    bad += [f"MCU 引脚 {p} 同时分给了 {'、'.join(n)}" for p, n in nets.items() if len(n) > 1]
    return out, bad


def _sheets(path: Path):
    """(sheet, rows as text, merged cells filled in)"""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        grid = [[_text(c) for c in r] for r in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 3000), max_col=min(ws.max_column, 80),
                                                           values_only=True)]
        for m in ws.merged_cells.ranges:
            top = _text(ws.cell(m.min_row, m.min_col).value)
            for i in range(m.min_row - 1, min(m.max_row, len(grid))):
                for j in range(m.min_col - 1, min(m.max_col, len(grid[i]))):
                    grid[i][j] = top
        yield ws.title, grid


def workbooks(paths: list[Path | str]) -> list[Path]:
    out = []
    for p in map(Path, paths):
        found = sorted(f for f in p.rglob("*.xls[xm]") if not f.name.startswith("~$")) if p.is_dir() else [p]
        if p.is_dir():                               # of a folder the HSI itself, not its review sheets
            found = [f for f in found if not re.search(r"检查单|checklist|评审", f.name, re.I)]
            found = [f for f in found if re.search(r"HSI|软硬件接口|端口|引脚|管脚", f.name, re.I)] or found
        out += [f for f in found if f not in out]
    return out


def read_hsi(paths: list[Path | str]) -> tuple[list[dict], list[str], list[str]]:
    """(connections, contradictions in the HSI, files no pin table was found in)"""
    rows, bad, unread = [], [], []
    for f in workbooks(paths):
        n = len(rows)
        try:
            for title, grid in _sheets(f) if f.suffix.lower() in (".xlsx", ".xlsm") else ():
                for i, head in enumerate(grid[:20]):
                    at = columns(head, grid[i + 1:])
                    if at:
                        got, wrong = connections(grid[i + 1:], at, f"{f.name}「{title}」")
                        rows += got
                        bad += [x for x in wrong if x not in bad]
                        break
        except Exception as e:                       # noqa: BLE001 - a broken or protected workbook is reported
            unread.append(f"{f.name}（{e}）")
            continue
        if len(rows) == n:
            unread.append(f.name)
    return rows, bad, unread


def trace_list(srs: Path) -> Path:
    return srs.with_name(srs.stem + "_追溯清单.md")


def supplement(srs: Path) -> tuple[list[dict], dict[str, str]]:
    """The chapter 硬件接口 of the trace list: (connections it adds, {name as the HSI has it: name to use})"""
    f = trace_list(srs)
    text = f.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if f.is_file() else ""
    m = re.search(r"^(#{1,6})\s+[\d.\s]*硬件接口.*$", text, re.M)
    if not m:
        return [], {}
    end = re.search(rf"^#{{1,{len(m.group(1))}}}\s", text[m.end():], re.M)
    rows, names = [], {}
    for header, body in iter_tables(text[m.end():m.end() + end.start() if end else len(text)]):
        head, body = [_text(plain(h)) for h in header], [[_text(plain(c)) for c in r] for r in body]
        if len(head) >= 2 and re.search("名称", head[1]) and not re.search("方向", head[0]):
            names |= {norm(_party(r[0])): r[1] for r in body if len(r) > 1 and r[0] and r[1]}
            continue
        at = columns(head, body)
        if at:
            rows += connections(body, at, f.name)[0]
    return rows, names


def load(srs: Path, hsi: list[Path | str]) -> dict:
    """{"rows": the connections to draw, names put right, one per pin and hardware; "bad": contradictions in the HSI;
    "unread": files without a pin table}"""
    rows, bad, unread = read_hsi(hsi)
    more, names = supplement(srs)
    out: dict[tuple, dict] = {}
    for r in [*rows, *more]:
        hw, peer = (names.get(norm(x), x) for x in (r["hw"], r["peer"]))
        if NOT_DRAWN in (hw, peer) or hw == peer:
            continue
        r = {**r, "hw": hw, "peer": peer}
        key = (norm(r["net"] or r["pin"]) or r["ecu"], hw, peer)     # what the trace list says replaces the HSI's line
        out.pop(key, None)
        out[key] = r
    return {"rows": list(out.values()), "bad": bad, "unread": unread}


def fingerprint(rows: list[dict]) -> str:
    keys = ("hw", "peer", "way", "net", "pin", "per", "ecu")
    return hashlib.sha1(json.dumps([[r[k] for k in keys] for r in rows], ensure_ascii=False).encode("utf-8")).hexdigest()


def compare(rows: list[dict], feats: dict[str, dict]) -> list[str]:
    """What the pins of the input / output tables (chapter 4) and the connections do not agree on, one line a kind."""
    pins = [(r[0], re.sub(r"\s+", " ", c).strip()) for f in feats.values() for r in f["rows"] for c in r[-2:] if re.match(r"\s*HW\b", c)]
    mine = [r for r in rows if not r["peer"]]
    if not mine or not pins:
        return []
    known: dict[str, list[dict]] = {}
    for r in mine:
        for x in {norm(r["net"]), norm(r["pin"])} - {""}:
            known.setdefault(x, []).append(r)
    ids = lambda name: [norm(x) for x in IDENT.findall(name)]  # noqa: E731
    used = {x for name, _ in pins for x in ids(name)}
    out = []
    lost = list(dict.fromkeys(r["net"] or r["pin"] for r in mine if not r["reserved"] and not r["tool"]
                              and not used & {norm(r["net"]), norm(r["pin"])}))
    if lost:
        out.append("HSI 有、第 4 章输入输出表没有的引脚（确实没有需求用到的不用加，说明理由）：" + "、".join(lost))
    pin_like = lambda name: "_" in "".join(IDENT.findall(name)) or IDENT.fullmatch(name.strip())  # noqa: E731
    odd = list(dict.fromkeys(name for name, _ in pins if pin_like(name) and not any(x in known for x in ids(name))))
    if odd:
        out.append("第 4 章输入输出表有、HSI 没有的引脚：" + "、".join(odd))
    wrong, bare = [], []
    for name, cell in pins:
        has = {r["hw"] for x in ids(name) for r in known.get(x, [])}
        said = re.sub(r"^HW\b\s*[:：]?\s*", "", cell)
        if has and not said:
            bare.append(name)
        elif has and norm(said) not in {norm(x) for x in has}:
            wrong.append(f"{name}（第 4 章「{said}」，硬件环境图「{'、'.join(sorted(has))}」）")
    if bare:
        out.append("第 4 章的来源 / 目标只写了 HW，应写具体硬件名（`HW 外部看门狗`）：" + "、".join(dict.fromkeys(bare)))
    if wrong:
        out.append("第 4 章的硬件名称和硬件环境图不同：" + "、".join(dict.fromkeys(wrong)))
    return out
