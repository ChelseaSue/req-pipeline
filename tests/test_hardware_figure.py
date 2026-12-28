"""硬件环境图 (chapter 软/硬件环境) is drawn from the pin table of the HSI (user decision 2026-12-28), the pins of chapter 4 are
compared with it, and what the HSI contradicts itself in goes to a person."""
import random
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from test_interface_figure import SCRIPTS, assert_clean, srs

from orchestrator import srs_check

HEAD = ["Signal Name", "Signal Description", "Signal Direction", "ECU pin", "Processing Module", "MCU pin",
        "MCU Peripheral/module number", "Config of MCU Peripheral Module", "Remark", "Data Type", "Remark"]
ROWS = [
    ("电源", "复位", "复位芯片→MCU", "NA,\nInternal signal", "电源电路", "PA1", "GPIO(INput)", "GPIO(INput)", "PIN_RST"),
    (None, "喂狗", "MCU→外部看门狗", "NA", None, "PA2", "GPIO(Output)", "GPIO(Output)", "PIN_WDI"),
    (None, "温度", "NTC→MCU", "A3", "采样", "PA3", "ADC0_CH1", "ADC0_CH1", "PIN_A_AD"),
    ("加热", "高边", "MCU→驱动（分时复用）", "NA", "加热电路", "PA4", "PWM", "PWM1", "PIN_PWM"),
    (None, "电流", "驱动←MCU(分时复用)", "NA", None, "PA5", "ADC0_CH2", "ADC0_CH3", "PIN_I_AD"),        # both columns wrong
    (None, "加热丝", "驱动→加热丝", "A1", None, "NA", "NA", "NA", "NA"),
    ("通信", "总线", "CAN→MCU", "NA", "收发器电路", "PA6", "CAN1_RX", "CAN1_RX", "PIN_RX"),
    (None, "总线", "CAN←MCU", "NA", None, "PA2", "CAN1_TX", "CAN1_TX", "PIN_TX"),                       # PA2 twice
    (None, "总线", "CAN总线→←收发器", "B3", None, "NA", "NA", "NA", "NA"),
    (None, "唤醒", "CAN→外部看门狗", "NA", None, "NA", "NA", "NA", "CAN_INH"),
    (None, "预留功能", "MCU→驱动", "NA", None, "\\", "\\", "\\", "\\"),
    ("调试", "SWD调试口", "编程器↔MCU", "NA", None, "PA9", "SWD_DIO", "SWD_DIO", "SWD_DIO"),
]
NAMES = "| HSI 写法 | 图上名称 |\n|---|---|\n| CAN | CAN 收发器 |\n| 收发器 | CAN 收发器 |\n| 编程器 | 不画 |\n"
MORE = "\n| 方向 | 信号 | MCU 引脚 | 外设 | ECU 引脚 | 依据 |\n|---|---|---|---|---|---|\n"


@pytest.fixture()
def mods(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import build_hardware_figure
    import build_interface_figure
    import hsi_pins
    import visio_figure
    return build_hardware_figure, hsi_pins, visio_figure, build_interface_figure


def hsi(path: Path, rows=ROWS, head=HEAD) -> Path:
    wb = openpyxl.Workbook()
    wb.active.title = "封面"
    wb.active.append(["软硬件接口文档"])
    ws = wb.create_sheet("Input&Output")
    ws.append(["Trace information", "物理层"])
    ws.append(head)
    for r in rows:
        ws.append(r)
    start = 3
    for i in range(3, len(rows) + 4):                # a group's name is one merged cell
        if i > start and (i == len(rows) + 3 or ws.cell(i, 1).value):
            if i - 1 > start:
                ws.merge_cells(start_row=start, end_row=i - 1, start_column=1, end_column=1)
            start = i
    wb.save(path)
    return path


def doc(path: Path, section="软件运行在 MCU 上。\n") -> Path:
    srs(path)
    path.write_text(path.read_text(encoding="utf-8").replace("## 1.2 变体", f"## 1.3 软/硬件环境Hardware / Software Context\n\n{section}\n## 1.2 变体"),
                    encoding="utf-8")
    return path


def names(md: Path, text: str) -> None:
    md.with_name(md.stem + "_追溯清单.md").write_text(f"# 追溯清单\n\n## 硬件接口\n\n{text}\n## 附\n\n无\n", encoding="utf-8")


def run(script, *args, code=0):
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == code, r.stdout + r.stderr
    return r.stdout


def test_the_pins_are_read_by_their_headings(tmp_path, mods):
    _, h, _, _ = mods
    rows, bad, unread = h.read_hsi([hsi(tmp_path / "HSI.xlsx")])
    got = {(r["hw"], r["peer"], r["way"], r["net"], r["ecu"]) for r in rows}
    assert ("复位芯片", "", "in", "PIN_RST", "") in got and ("NTC", "", "in", "PIN_A_AD", "A3") in got
    assert ("驱动", "", "out", "PIN_PWM", "") in got and ("驱动", "", "in", "PIN_I_AD", "") in got       # the ADC decides
    assert ("驱动", "加热丝", "in", "", "A1") in got and ("CAN总线", "收发器", "both", "", "B3") in got and unread == []
    assert len(rows) == 11                           # the planned line without a pin is none
    assert len(bad) == 3 and any("PIN_I_AD" in x and "方向" in x for x in bad) and any("ADC0_CH2" in x for x in bad)
    assert any("PA2 同时分给了 PIN_WDI、PIN_TX" in x for x in bad)
    folder = tmp_path / "d"
    folder.mkdir()
    hsi(folder / "HSI 评审检查单.xlsx")
    hsi(folder / "HSI_V1.xlsx")
    assert [f.name for f in h.workbooks([folder])] == ["HSI_V1.xlsx"]


def test_other_layouts_are_read_too_and_an_unknown_one_is_named(tmp_path, mods):
    _, h, _, _ = mods
    rows, _, _ = h.read_hsi([hsi(tmp_path / "a.xlsx", [("KEY_IN", "PB1", "输入", "按键", "GPIO"), ("LED_EN", "PB2", "输出", "指示灯", "GPIO")],
                                ["信号名称", "MCU引脚", "方向", "模块", "外设"])])
    assert [(r["hw"], r["way"], r["net"], r["pin"]) for r in rows] == [("按键", "in", "KEY_IN", "PB1"), ("指示灯", "out", "LED_EN", "PB2")]
    f = hsi(tmp_path / "b.xlsx", [("x", 1)], ["随便", "什么"])
    assert h.read_hsi([f]) == ([], [], ["b.xlsx"])
    md = doc(tmp_path / "a.md")
    assert "没有识别出引脚表" in run("build_hardware_figure.py", md, "--hsi", f)
    assert "按固定格式写进追溯清单" in run("check_srs_structure.py", md, "--hsi", f, code=1)
    names(md, MORE + "| 按键→MCU | KEY_IN | PB1 | GPIO | A1 | HSI 第 3 页 |\n")                          # copied in by the agent
    assert "已按HSI生成" in run("build_hardware_figure.py", md, "--hsi", f)
    assert "按固定格式" not in run("check_srs_structure.py", md, "--hsi", f, code=1)


def test_the_figure_shows_every_connection(tmp_path, mods):
    b, h, visio, scene = mods
    md, x = doc(tmp_path / "a.md"), hsi(tmp_path / "HSI.xlsx")
    names(md, NAMES + MORE + "| 整车电源→外部看门狗 | | | | B1 | 硬件框图 |\n")
    assert "已按HSI生成" in run("build_hardware_figure.py", md, "--hsi", x, "--images", "img")
    text = md.read_text(encoding="utf-8")
    assert "软件运行在 MCU 上。\n\n![硬件环境图](img/硬件环境图.png)\n\nFigure: 软/硬件环境" in text
    texts, boxes, lines = visio.read(tmp_path / "img" / "硬件环境图.vsdx")
    pairs, _ = visio.connections(boxes, lines, ["MCU", "复位芯片", "外部看门狗", "NTC", "驱动", "加热丝", "CAN收发器", "CAN总线", "整车电源"])
    assert set(pairs) >= {("复位芯片", "MCU"), ("MCU", "外部看门狗"), ("NTC", "MCU"), ("MCU", "驱动"), ("驱动", "MCU"), ("驱动", "加热丝"),
                          ("CAN收发器", "MCU"), ("MCU", "CAN收发器"), ("整车电源", "外部看门狗"),
                          ("CAN收发器", "CAN总线"), ("CAN总线", "CAN收发器")}
    whole = "".join(texts).replace("\n", "")
    for s in ("PIN_RST（PA1 GPIO）", "PIN_PWM（PA4 PWM）", "A3", "B3", "CAN 收发器 → 外部看门狗（CAN_INH）"):
        assert s in whole, s
    assert "编程器" not in whole and "SWD_DIO" not in whole
    assert "不用重画" in run("build_hardware_figure.py", md, "--hsi", x)
    names(md, NAMES.replace("CAN 收发器", "总线收发器"))                       # only the names changed
    assert "已按HSI生成" in run("build_hardware_figure.py", md, "--hsi", x)


def test_nothing_is_written_over_anything_else(tmp_path, mods):
    b, h, _, scene = mods
    rnd = random.Random(7)
    for _ in range(60):
        hw = [f"硬件{'很长的名称' * rnd.randint(0, 3)}{i}" for i in range(rnd.randint(1, 9))]
        rows = [{"hw": rnd.choice(hw), "peer": "", "way": rnd.choice(["in", "out", "both"]), "net": f"NET_{'X' * rnd.randint(1, 26)}{i}",
                 "pin": f"PT{i}", "per": rnd.choice(["ADC0_CH1", "GPIO(Output)", ""]), "ecu": rnd.choice(["", "", f"C{i}"])}
                for i in range(rnd.randint(1, 40))]
        rows += [{"hw": rnd.choice(hw), "peer": rnd.choice(["总线", "电源", *hw]), "way": rnd.choice(["in", "both"]), "net": rnd.choice(["", "LONG_NET_NAME"]),
                  "pin": "", "per": "", "ecu": rnd.choice(["A1", "B12", ""])} for _ in range(rnd.randint(0, 9))]
        assert_clean(scene, *b.layout([r for r in rows if r["hw"] != r["peer"]]), frames=("控制器",))


def test_chapter_4_is_compared_with_the_hsi(tmp_path):
    md, x = doc(tmp_path / "a.md"), hsi(tmp_path / "HSI.xlsx")
    names(md, NAMES)
    run("build_hardware_figure.py", md, "--hsi", x)
    out = run("check_srs_structure.py", md, "--hsi", x, code=1)
    found = {k: next((ln for ln in out.splitlines() if k in ln), "") for k in ("HSI 有、第 4 章", "HSI 没有的引脚", "只写了 HW", "名称和硬件环境图不同")}
    assert found["HSI 有、第 4 章"].endswith("：PIN_I_AD")                       # neither the debug port nor the planned pin
    assert "PIN_FB" in found["HSI 没有的引脚"] and "PIN_LONG_NAME_B" in found["HSI 没有的引脚"] and "PIN_RST" not in found["HSI 没有的引脚"]
    assert found["只写了 HW"].endswith("：PIN_A_AD")
    assert "PIN_PWM（第 4 章「加热丝」，硬件环境图「驱动」）" in found["名称和硬件环境图不同"] and "PIN_RX" not in found["名称和硬件环境图不同"]
    assert out.count("HSI 自身矛盾") == 3 and "图不是按现在的 HSI" not in out
    hsi(x, ROWS[:-3])
    assert "图不是按现在的 HSI" in run("check_srs_structure.py", md, "--hsi", x, code=1)
    old = tmp_path / "old.md"                                               # a change is asked only for what it brought in
    old.write_bytes(md.read_bytes())
    md.write_text(md.read_text(encoding="utf-8").replace("PIN_WDI", "PIN_OTHER"), encoding="utf-8")
    out = run("check_srs_structure.py", md, "--hsi", x, "--baseline", old)
    assert "PIN_OTHER" in out and "PIN_WDI" in out and "PIN_FB" not in out and "PIN_I_AD" not in out.split("HSI 自身矛盾")[0]


def test_a_drawing_of_the_srs_stays_while_it_is_only_changed(tmp_path):
    md, x = doc(tmp_path / "a.md", "```plantuml\n@startuml\nMCU --> LDO\n@enduml\n```\n\nFigure: 硬件关联图\n"), hsi(tmp_path / "HSI.xlsx")
    old = tmp_path / "old.md"
    old.write_bytes(md.read_bytes())
    assert "保留原来的" in run("build_hardware_figure.py", md, "--hsi", x, "--baseline", old)
    assert "已按HSI生成" in run("build_hardware_figure.py", md, "--hsi", x)
    s = md.read_text(encoding="utf-8")
    assert "MCU --> LDO" not in s and "硬件环境图.png)\n\nFigure: 硬件关联图" in s


def test_the_workbench_draws_both_and_what_the_hsi_has_wrong_is_one_conflict(tmp_path):
    md, x = doc(tmp_path / "a.md"), hsi(tmp_path / "HSI.xlsx")
    assert srs_check.draw(md) == "" and not (tmp_path / "srs_images" / "硬件环境图.png").exists()        # no HSI known: dev, integration
    assert srs_check.draw(md, "", "", [str(x)]) == ""
    assert len(srs_check.companions(md)) == 4
    c = srs_check.hsi_conflict(["甲", "乙"])
    assert "2 处" in c["item"] and c["document"] == "甲；乙"
    asked = srs_check.fix_prompt(str(md), srs_check.companions(md), ["甲"])
    assert "硬件环境图.vsdx" not in asked and "HSI 是输入，不能改" in asked
