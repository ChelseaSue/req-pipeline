"""Lesson 40: the workflow description and the flow chart must keep up with the state machine. The chart had no
pause / cancel and described an SSE push the front end never had; nothing noticed. Every state the code knows
has to appear in the chart's state table and in the description's state table.

The documents are committed with the program in docs/workflow/."""
import html
import re
from pathlib import Path

from orchestrator.machine import AUTO_STEPS, ON_OK, PAUSED, QUEUED, TERMINAL

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "workflow"
STATES = set(AUTO_STEPS) | set(ON_OK.values()) | set(TERMINAL) | {QUEUED, PAUSED, "blocked", "pending_approval"}


def chart_states() -> set[str]:
    raw = (DOCS / "需求自动化工作流_v1.0.drawio").read_text(encoding="utf-8")
    m = re.search(r'id="tbl"\s+value="([^"]*)"', raw) or re.search(r'value="([^"]*)"[^>]*\sid="tbl"', raw)
    assert m, "state table (cell tbl) not found in the chart"
    table = html.unescape(m.group(1))
    first_cells = re.findall(r"<tr>\s*<td[^>]*>([^<]*)</td>", table)
    return {s.strip() for cell in first_cells for s in cell.split("/")}


def description_states() -> set[str]:
    text = (DOCS / "需求自动化工作流说明_v1.0.md").read_text(encoding="utf-8")
    first_cells = re.findall(r"^\| (`[^|]*?) \|", text, re.M)              # "`done` / `rejected`" names two
    return {s for cell in first_cells for s in re.findall(r"`([a-z_]+)`", cell)}


def test_every_state_is_in_the_chart():
    missing = STATES - chart_states()
    assert not missing, f"流程图的状态表缺少这些状态：{sorted(missing)}"


def test_every_state_is_in_the_description():
    missing = STATES - description_states()
    assert not missing, f"工作流说明的状态表缺少这些状态：{sorted(missing)}"


def test_no_stale_claims_about_the_front_end():
    for name in ("需求自动化工作流_v1.0.drawio", "需求自动化工作流说明_v1.0.md"):
        assert "SSE" not in (DOCS / name).read_text(encoding="utf-8"), f"{name} 仍写着 SSE 推送（前端是每 5 秒读取）"
