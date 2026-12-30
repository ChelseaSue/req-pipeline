"""功能间接口图 is drawn from the input / output tables (user decision 2026-12-28): the figure says what the tables say, can
be opened in Visio, follows a change of the tables and never replaces a drawing somebody made by hand."""
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from orchestrator import srs_check
from orchestrator.config import CODE_ROOT

SCRIPTS = CODE_ROOT / "skills" / "srs-generator" / "scripts"
HEAD = "| 名称Name | 类型Type | 范围Range | 单位Unit | 描述Description | 来源Source | 目标Destination |\n|---|---|---|---|---|---|---|\n"
FEATURES = {
    "MCU管理": [("PIN_RST", "GPIO_input", "HW 复位芯片", "MCU管理"), ("PIN_WDI", "GPIO_output", "MCU管理", "HW 外部看门狗"),
              ("初始化完成标志", "内部接口", "MCU管理", "输入管理 / 加热控制 / 电源管理 / 故障管理 / 存储")],
    "输入管理": [("PIN_A_AD", "ADC_input", "HW", "输入管理"), ("一个名字非常非常长的引脚 / PIN_LONG_NAME_B 回读", "ADC_input", "HW 温度传感器", "输入管理"),
             ("供电电压", "内部接口", "输入管理", "加热控制 / 电源管理"), ("温度", "内部接口", "输入管理", "加热控制"),
             ("过流标志", "内部接口", "输入管理", "输出管理"), ("Volt_Sts", "CAN_signal", "输入管理", "CAN 0x101")],
    "输出管理": [("PIN_PWM", "PWM_output", "输出管理", "HW 加热丝"), ("过流标志", "内部接口", "输入管理", "输出管理"),
             ("加热输出请求", "内部接口", "加热控制", "输出管理")],
    "加热控制": [("Heat_Cmd", "CAN_signal", "CAN 0x100", "加热控制"), ("Heat_Sts", "CAN_signal", "加热控制", "CAN 0x101 / 0x102"),
             ("供电电压", "内部接口", "输入管理", "加热控制 / 电源管理"), ("温度", "内部接口", "输入管理", "加热控制"),
             ("加热输出请求", "内部接口", "加热控制", "输出管理"), ("加热故障", "内部接口", "故障管理", "加热控制")],
    "电源管理": [("供电电压", "内部接口", "输入管理", "加热控制 / 电源管理"), ("休眠允许", "内部接口", "电源管理", "通信")],
    "故障管理": [("加热故障", "内部接口", "故障管理", "加热控制"), ("DTC 数据", "内部接口", "故障管理", "存储"), ("PIN_FB", "GPIO_input", "HW 加热丝", "故障管理")],
    "存储": [("DTC 数据", "内部接口", "故障管理", "存储"), ("历史数据", "DFlash", "DFlash", "存储")],
    "通信": [("PIN_RX", "CAN_input", "HW CAN 收发器", "通信"), ("PIN_TX", "CAN_output", "通信", "HW CAN 收发器"),
           ("Nm_Frame", "CAN_frame", "CAN 0x500", "通信"), ("休眠允许", "内部接口", "电源管理", "通信")],
}
LINKS = {("输入管理", "加热控制"), ("输入管理", "电源管理"), ("输入管理", "输出管理"), ("加热控制", "输出管理"), ("故障管理", "加热控制"),
         ("电源管理", "通信"), ("故障管理", "存储")}


@pytest.fixture()
def mods(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import build_interface_figure
    import visio_figure
    return build_interface_figure, visio_figure


def srs(path: Path, features=FEATURES, section="见下图。\n", drop_section=False) -> Path:
    out = ["# 项目 软件需求规格说明书\n", "# 1 概览Overview\n"]
    out += [] if drop_section else ["## 1.1 功能间接口Interface between features\n", section]
    out += ["## 1.2 变体Variants\n", "NA\n", "# 2 功能需求Functional Requirements\n"]
    for i, (n, rows) in enumerate(features.items(), 1):
        out += [f"## 2.{i} 功能{n}Feature F{i}\n", f"### 2.{i}.1 功能关联Feature Context\n", "见图。\n",
                f"### 2.{i}.2 功能输入输出描述Feature Inputs and Outputs description\n",
                HEAD + "".join(f"| {a} | {t} | [0 - 1] | / | 说明 | {s} | {d} |\n" for a, t, s, d in rows),
                f"### 2.{i}.3 功能需求Feature Requirements\n", "无。\n"]
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def draw(md, *args):
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "build_interface_figure.py"), str(md), *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def stale(md):
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "check_srs_structure.py"), str(md)],
                       capture_output=True, text=True, encoding="utf-8")
    return [x for x in r.stdout.splitlines() if "接口图" in x]


def test_the_figure_says_what_the_tables_say(tmp_path, mods):
    b, visio = mods
    md = srs(tmp_path / "a.md")
    assert "已按输入输出表生成" in draw(md, "--images", "img")
    text = md.read_text(encoding="utf-8")
    assert re.search(r"见下图。\n\n!\[\]\(img/功能间接口图\.png\)\n\nFigure: .*\n\n## 1\.2", text), text[:400]
    vsdx = tmp_path / "img" / "功能间接口图.vsdx"
    texts, boxes, lines = visio.read(vsdx)
    pairs, _ = visio.connections(boxes, lines, list(FEATURES))
    bus = {(x, "通信") for x in ("输入管理", "加热控制")} | {("通信", "加热控制")}          # the messages of the features
    assert set(pairs) == LINKS | bus
    whole = "".join(texts).replace("\n", "")
    for x in ("PIN_RST", "PIN_WDI", "PIN_LONG_NAME_B", "复位芯片", "外部看门狗", "外部硬件", "加热丝", "CAN 收发器", "DFlash", "0x100", "0x102", "0x500",
              "加热输出请求", "DTC 数据", "初始化完成标志"):
        assert x in whole, x
    assert stale(md) == [] and "不用重画" in draw(md)
    with zipfile.ZipFile(vsdx) as z:                 # Visio refuses a drawing without windows.xml
        assert "visio/windows.xml" in z.namelist() and "windows.xml" in z.read("visio/_rels/document.xml.rels").decode()
        assert not any(n.startswith("docProps") for n in z.namelist())               # nobody's name in it


def assert_clean(b, scene, w, h, frames=("MCU",)):
    """No text over another, over a line or out of its box or the page; `frames`: boxes other boxes stand in."""
    rects = []
    for lines, x, bottom, align, _c in scene.texts:
        tw = max(b.width(t) for t in lines)
        left = x - (tw / 2 if align == "center" else tw if align == "right" else 0)
        rects.append((left, bottom - b.LH * len(lines) + 3, left + tw, bottom - 1, lines))
    hit = lambda p, q: p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3]  # noqa: E731
    for i, r in enumerate(rects):
        assert r[0] >= 0 and r[2] <= w and r[3] <= h, r
        assert not [q[4] for q in rects[i + 1:] if hit(r, q)], r
        for x, y, bw, bh, text, *_ in scene.boxes:
            assert text in frames or not hit(r, (x, y, x + bw, y + bh)), (r, text)
        for pts, _c in scene.lines:
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                assert not hit(r, (min(x0, x1), min(y0, y1), max(x0, x1) + .1, max(y0, y1) + .1)), (r, pts)
    for x, y, bw, bh, text, _f, _i, bold, _t in (q for q in scene.boxes if q[4]):
        lines = text.split("\n") if "\n" in text else b.wrap(text, bw - 8, bold)
        assert max(b.width(t, bold) for t in lines) <= bw and b.LH * len(lines) <= bh + 2, text


def test_nothing_is_written_over_anything_else(tmp_path, mods):
    b, _ = mods
    assert_clean(b, *b.layout(b.tables(srs(tmp_path / "a.md").read_text(encoding="utf-8"))))


def test_a_change_of_the_tables_is_seen_and_drawn_again_into_the_same_file(tmp_path, mods):
    md = srs(tmp_path / "a.md")
    draw(md)
    before = tmp_path / "before.md"
    before.write_bytes(md.read_bytes())
    md.write_text(md.read_text(encoding="utf-8").replace("PIN_PWM", "PIN_NEW"), encoding="utf-8")
    assert len(stale(md)) == 1 and "build_interface_figure.py" in stale(md)[0]
    assert "已按输入输出表生成" in draw(md, "--baseline", before) and stale(md) == []
    assert sorted(f.name for f in (tmp_path / "srs_images").iterdir()) == ["功能间接口图.png", "功能间接口图.vsdx"]
    assert "PIN_NEW" in "".join(mods[1].read(tmp_path / "srs_images" / "功能间接口图.vsdx")[0])


def test_a_drawing_made_by_hand_is_never_overwritten(tmp_path):
    img = tmp_path / "pics"
    img.mkdir()
    for f in ("功能间接口图.png", "功能间接口图.vsdx"):
        (img / f).write_bytes(b"by hand")
    md = srs(tmp_path / "a.md", section="![图](pics/功能间接口图.png)\n\nFigure: 功能间接口\n")
    md.write_bytes(md.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    before = tmp_path / "before.md"
    before.write_bytes(md.read_bytes())
    md.write_bytes(md.read_bytes().replace("无。".encode(), "无内容。".encode()))
    assert "保留原来的" in draw(md, "--baseline", before)                 # the tables did not change
    md.write_bytes(md.read_bytes().replace(b"PIN_PWM", b"PIN_NEW"))
    draw(md, "--baseline", before)
    raw = md.read_bytes().decode("utf-8")
    assert "![](pics/功能间接口图_按表生成.png)\r\n\r\nFigure: 功能间接口" in raw and "![图]" not in raw
    assert "\n" not in raw.replace("\r\n", "")
    assert (img / "功能间接口图.png").read_bytes() == (img / "功能间接口图.vsdx").read_bytes() == b"by hand"


def test_word_shows_one_caption_under_the_figure(tmp_path):
    md = srs(tmp_path / "a.md")
    draw(md)
    new = md.read_text(encoding="utf-8")
    assert "![](srs_images/功能间接口图.png)\n\nFigure:" in new
    md.write_text(new.replace("![](srs", "![功能间接口图](srs"), encoding="utf-8")       # written by an earlier version
    said = draw(md)
    assert "不用重画" in said and "重复" in said and md.read_text(encoding="utf-8") == new
    assert "重复" not in draw(md)
    build = Path(srs_check.__file__).resolve().parents[1] / "skills" / "srs-generator" / "scripts" / "build_srs_docx.py"
    out = tmp_path / "a.docx"
    subprocess.run([sys.executable, str(build), str(md), "--out", str(out)], check=True, capture_output=True)
    import docx
    captions = [p.text for p in docx.Document(str(out)).paragraphs if p.style.name == "Caption" and "接口" in p.text]
    assert len(captions) == 1 and captions[0].startswith("图"), captions
    bare = srs(tmp_path / "b.md", section="![x](srs_images/x.png)\n\n说明文字\n")      # no caption line: the name is the caption
    draw(bare)
    assert "![功能间接口图](srs_images/" in bare.read_text(encoding="utf-8")


def test_every_feature_has_one_colour_and_the_legend_says_which(tmp_path, mods):
    b, _ = mods
    md = srs(tmp_path / "a.md")
    s, w, _ = b.layout(b.tables(md.read_text(encoding="utf-8")))
    fill = {x[4]: x[5] for x in s.boxes}
    assert {fill[n] for n in FEATURES} == {b.LIGHT}
    said = {t[0][0]: t for t in s.texts}
    for colour, what in ((b.GREY, "外部硬件 / 片内 Flash"), (b.TEAL, "引脚 / 外设类型"), (b.LIGHT, "功能模块")):
        assert any(x[4] == "" and x[5] == colour and x[0] + x[2] + 8 == said[what][1] for x in s.boxes), what
    assert {"数据 / 控制", "故障信息"} <= set(said) and all(t[1] < w for t in s.texts)
    draw(md)
    png = tmp_path / "srs_images" / "功能间接口图.png"
    png.with_suffix(".vsdx").write_bytes(b"moved by hand")
    assert "不用重画" in draw(md) and png.with_suffix(".vsdx").read_bytes() == b"moved by hand"
    text = md.read_text(encoding="utf-8")
    assert "已按输入输出表生成" in draw(md, "--redraw") and png.with_suffix(".vsdx").read_bytes() != b"moved by hand"
    assert md.read_text(encoding="utf-8") == text


def test_what_the_section_may_look_like(tmp_path):
    md = srs(tmp_path / "a.md", section="```plantuml\n@startuml\n# 不是标题\nA --> B\n@enduml\n```\n\nFigure: 图\n")
    draw(md)
    s = md.read_text(encoding="utf-8")
    assert "plantuml" not in s and s.count("Figure:") == 1 and "功能间接口图.png)\n\nFigure: 图" in s
    md = srs(tmp_path / "b.md", drop_section=True)                         # the template has no such section
    text = md.read_text(encoding="utf-8")
    assert "没有「功能间接口」章节" in draw(md) and md.read_text(encoding="utf-8") == text
    md = srs(tmp_path / "c.md", {"甲": []})
    assert "没有读到输入输出表" in draw(md)
    only = {"甲": [("电压", "内部接口", "甲", "乙")], "乙": [("电压", "内部接口", "甲", "乙"), ("X", "CAN_signal", "乙", "CAN 0x1")]}
    assert "已按输入输出表生成" in draw(srs(tmp_path / "d.md", only))         # no pins, no 通信 feature


def test_the_workbench_draws_it_and_says_when_it_could_not(tmp_path, monkeypatch):
    md = srs(tmp_path / "a.md")
    text = md.read_text(encoding="utf-8")
    assert srs_check.draw(md, "", "img") == "" and (tmp_path / "img" / "功能间接口图.vsdx").is_file()
    assert len(srs_check.companions(md)) == 2                              # drawing and picture change with the SRS
    assert srs_check.findings(md, text)[0] == []
    asked = srs_check.fix_prompt(str(md), srs_check.companions(md), ["甲"])
    assert "功能间接口图.vsdx" not in asked and "不要画、也不要改" in asked
    assert "没有生成" in srs_check.draw(tmp_path / "missing.md")
