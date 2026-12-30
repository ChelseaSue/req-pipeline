"""build_sad_figures.py: the figures of a SAD drawn from its own tables."""
import subprocess
import sys
import zipfile

import pytest

from orchestrator.config import CODE_ROOT

SCRIPT = CODE_ROOT / "skills" / "sad-generator" / "scripts" / "build_sad_figures.py"
SAD = """# 软件架构设计

## 7.2 静态架构

### 7.2.1 分层架构

| 源层 | 目标层 | 用途 | 越层的理由 |
|---|---|---|---|
| 应用层 | 服务层 | 取用服务 | 相邻层 |
| 应用层 | 驱动层 | 快速关断 | 要求响应快 |
| 服务层 | 驱动层 | 读写引脚 | 相邻层 |

| 源层 | 目标层 | 原因 |
|---|---|---|
| 驱动层 | 应用层 | 反向调用 |

### 7.2.3 组件定义

| 组件ID | 组件名 | 层 | 描述 | 依赖 | 实现需求 |
|---|---|---|---|---|---|
| X-SWAD-P-APP-00001 | 灯控 `APP_LED` | 应用层 | 控制灯 | X-SWAD-P-SVC-00001 | X-SWRD-P-LED-00001 |
| X-SWAD-P-SVC-00001 | 调度 `SVC_OS` | 服务层 | 调度 | X-SWAD-P-DRV-00001 | X-SWRD-P-LED-00002 |
| X-SWAD-P-DRV-00001 | 端口 `DRV_IO` | 驱动层 | 引脚 | — | X-SWRD-P-LED-00003 |

| 组件名 | 描述 | 类型 | 开发方法 | ASIL 等级 |
|---|---|---|---|---|
| 灯控 | 控制灯 | Dev | 手写代码 | QM |
| 调度 | 调度 | COTS | 供应商代码 | QM |
| 端口 | 引脚 | Reused | 手写代码 | QM |

### 7.2.4 接口设计

| 接口ID | 接口名 | 提供组件 | 原型 | 使用者 |
|---|---|---|---|---|
| X-SWAD-P-APP-00002 | LED_Main | 灯控 | void LED_Main(void) | 调度 |
| X-SWAD-P-DRV-00002 | IO_Write | 端口 | void IO_Write(u8 Pin) | 灯控 |

## 7.3 内存消耗

### 7.3.2 内存映射

| 内存段 | 类型 | 起始地址 | 长度 | 描述 |
|---|---|---|---|---|
| CODE | PFlash | 0x00000000 | 64 KB | 代码 |
| DATA | SRAM | 0x20000000 | 8 KB | 数据 |

## 7.4 鲁棒性

### 7.4.1 故障处理管理

| 反应路径 | FDTI | FRTI | 软件分配 |
|---|---|---|---|
| 关灯 | 100 ms | 50 ms | 任务 10 ms |

## 8 软件组件

### 8.1 应用层

#### 8.1.1 灯控 X-SWAD-P-APP-00001

依赖：X-SWAD-P-SVC-00001

#### 8.1.2 调度 X-SWAD-P-SVC-00001

依赖：X-SWAD-P-DRV-00001

#### 8.1.3 端口 X-SWAD-P-DRV-00001

依赖：无
"""
NAMES = ["软件分层架构图", "层间接口图", "组件_灯控", "组件_调度", "组件_端口", "内存映射图", "故障检测和反应时间图"]


def run(sad, *args):
    return subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT), str(sad), *args], capture_output=True, text=True,
                          encoding="utf-8")


@pytest.fixture
def sad(tmp_path):
    p = tmp_path / "sad.md"
    p.write_text(SAD, encoding="utf-8")
    return p


def pictures(sad):
    return {p.stem: p for p in sad.parent.rglob("*.png")}


def test_all_figures_are_drawn_from_the_tables(sad):
    r = run(sad)
    assert r.returncode == 0, r.stdout + r.stderr
    text = sad.read_text(encoding="utf-8")
    for n in NAMES:
        assert n in pictures(sad), n
        assert text.count(f"{n}.png") == 1
        page = zipfile.ZipFile(pictures(sad)[n].with_suffix(".vsdx")).read("visio/pages/page1.xml").decode("utf-8")
        assert "<Shape" in page
    shapes = zipfile.ZipFile(pictures(sad)["组件_灯控"].with_suffix(".vsdx")).read("visio/pages/page1.xml").decode("utf-8")
    assert "LED_Main" in shapes


def test_a_second_run_changes_nothing_and_a_changed_table_redraws_its_figure(sad):
    run(sad)
    text, before = sad.read_text(encoding="utf-8"), {n: p.read_bytes() for n, p in pictures(sad).items()}
    assert run(sad).returncode == 0
    assert sad.read_text(encoding="utf-8") == text and {n: p.read_bytes() for n, p in pictures(sad).items()} == before
    sad.write_text(text.replace("64 KB", "32 KB"), encoding="utf-8")
    assert run(sad).returncode == 0
    after = {n: p.read_bytes() for n, p in pictures(sad).items()}
    assert [n for n in NAMES if after[n] != before[n]] == ["内存映射图"]


def test_a_missing_table_is_reported_and_only_leaves_figures_out(sad):
    sad.write_text(SAD.replace("| 反应路径 |", "| 路径 |"), encoding="utf-8")
    r = run(sad)
    assert r.returncode == 2 and "FDTI" in r.stdout
    assert run(sad, "--only", "layers,rules,components,memory").returncode == 0


def test_a_picture_somebody_else_drew_stays(sad):
    run(sad)
    p = pictures(sad)["内存映射图"]
    p.write_bytes(b"drawn by hand")
    for x in p.parent.glob("内存映射图.*"):
        if x.suffix not in (".png",):
            x.unlink()
    run(sad)
    assert p.read_bytes() == b"drawn by hand"
