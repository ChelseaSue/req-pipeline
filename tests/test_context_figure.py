"""软件上下文图 (SAD 3.4) is drawn from a JSON file and has the signals of 软件外部接口 (user decision 2026-12-30)."""
import copy
import json
import subprocess
import sys
import zipfile
from xml.etree import ElementTree as ET

import pytest

from orchestrator.config import CODE_ROOT

SCRIPTS = CODE_ROOT / "skills" / "sad-generator" / "scripts"
TABLE = """| 信号名 Signal Name | 引脚名 Pin Name | 描述 |
|---|---|---|
| POWER_AD | PA1 | 电压 |
| WDT_SCK | PA2 | 喂狗 |
| TX1、RX1 | PB6、PB7 | 串口 |
| CAN_TX、CAN_RX | PA3、PA4 | 总线 |
| SPARE_AD | PC9 | 预留，软件不使用 |

### 报文

| 报文 | 说明 |
|---|---|
| 0x100 STATUS、0x200 COMMAND | 网关 |
| 0x7A8、0x7A0 | 诊断 |
| 0x10、0x1E、0x11 | 开关 |
"""
SAD = "# 3 系统描述\n\n## 3.4 软件上下文图\n\n{}\n\n## 3.5 软件外部接口\n\n" + TABLE + "\n# 4 设计约束\n\n0x999\n"


@pytest.fixture()
def fig(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    for m in ("figure_scene", "build_context_figure"):           # srs-generator has a figure_scene as well
        monkeypatch.delitem(sys.modules, m, raising=False)
    import build_context_figure
    yield build_context_figure
    for m in ("figure_scene", "build_context_figure"):
        sys.modules.pop(m, None)


def run(tmp_path, data, body="```plantuml\n@startuml\n@enduml\n```", *more):
    sad, js = tmp_path / "sad.md", tmp_path / "ctx.json"
    if body is not None:
        sad.write_bytes(SAD.format(body).encode())
    js.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "build_context_figure.py"), str(sad), "--data", str(js), *more],
                       capture_output=True)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8"), sad.read_bytes().decode()


def two(fig):
    d = copy.deepcopy(fig.EXAMPLE)
    d["others"].append({"name": "测试软件", "in": ["TRAP_TF"], "out": ["很长的返回信息"]})
    d["buses"].append({"name": "LIN 总线", "via": "开关模块", "nodes": [{"name": "左", "in": ["0x11"]}]})
    return d


def test_the_figure_replaces_the_old_one_and_opens_as_a_drawing(fig, tmp_path):
    code, out, md = run(tmp_path, fig.EXAMPLE)
    assert code == 0, out
    assert "plantuml" not in md and md.count("](sad_images/软件上下文图.png)") == 1
    with zipfile.ZipFile(tmp_path / "sad_images" / "软件上下文图.vsdx") as z:
        page = z.read("visio/pages/page1.xml").decode()
    ET.fromstring(page)
    assert all(t in page for t in ("POWER_AD", "PA1", "0x200 COMMAND", "0x11 应答"))
    assert page.count("<Cell N='LinePattern' V='2'/>") == 1                   # only the MCU is dashed
    assert "没有变化" in run(tmp_path, fig.EXAMPLE, None)[1] or "不用重画" in run(tmp_path, fig.EXAMPLE, None)[1]


def test_what_figure_and_tables_do_not_share_is_listed(fig, tmp_path):
    d = copy.deepcopy(fig.EXAMPLE)
    d["pins"][0]["signal"] = "OTHER_AD"
    code, out, _ = run(tmp_path, d)
    assert code == 2
    assert "图上没有：POWER_AD" in out and "没有：OTHER_AD" in out
    assert "SPARE_AD" not in out and "0x999" not in out
    assert run(tmp_path, d, None, "--check")[0] == 2


def test_a_drawing_of_somebody_else_stays(fig, tmp_path):
    from PIL import Image
    (tmp_path / "sad_images").mkdir()
    own = tmp_path / "sad_images" / "软件上下文图.png"
    Image.new("RGB", (4, 4)).save(own)
    before = own.read_bytes()
    code, _, md = run(tmp_path, fig.EXAMPLE, "![软件上下文图](sad_images/软件上下文图.png)")
    assert code == 0 and own.read_bytes() == before and "软件上下文图_按接口数据生成.png" in md


@pytest.mark.parametrize("change", [lambda d: d.pop("pins"), lambda d: d["pins"][0].update(dir="x"),
                                    lambda d: d["buses"][0].update(via="没有")])
def test_wrong_data_is_named_and_draws_nothing(fig, tmp_path, change):
    d = copy.deepcopy(fig.EXAMPLE)
    change(d)
    code, out, md = run(tmp_path, d)
    assert code == 1 and "没有画" in out and "plantuml" in md and "Traceback" not in out


def test_nothing_overlaps(fig):
    from figure_scene import LH, width
    for d in (fig.EXAMPLE, two(fig)):
        s, w, h = fig.layout(copy.deepcopy(d))
        rects = []
        for lines, x, bottom, align, _ in s.texts:
            tw = max(width(t) for t in lines)
            left = x - (tw / 2 if align == "center" else tw if align == "right" else 0)
            rects.append((left, bottom - LH * len(lines) + 3, left + tw, bottom - 3, lines))
        for i, a in enumerate(rects):
            assert a[0] >= 0 and a[2] <= w and a[3] <= h, a
            for b in rects[i + 1:]:
                assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)
        solid = [b for n, b in enumerate(s.boxes) if n not in s.dashed]
        for i, a in enumerate(solid):
            for b in solid[i + 1:]:
                assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1], (a, b)
