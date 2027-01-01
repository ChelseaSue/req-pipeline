"""Rules of CLAUDE.md a program can check, so that nobody has to remember them. The number is the lesson in
docs/workflow/落地实施步骤_v1.0.md."""
import ast
import re
from pathlib import Path

import pytest

from tests.conftest import bounded, flows

ROOT = Path(__file__).resolve().parents[1]
SOURCES = sorted((ROOT / "orchestrator").glob("*.py"))
LESSONS = ROOT / "docs" / "workflow" / "落地实施步骤_v1.0.md"
RULES = ROOT / "CLAUDE.md"


def _nodes(path, kind):
    return [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, kind)]


def _no_encoding(call):
    """A call that reads or writes text with whatever code page the machine has."""
    name, words = ast.unparse(call.func), {k.arg for k in call.keywords}
    if "encoding" in words or None in words:                                       # None: **kwargs
        return False
    if name.startswith("subprocess."):
        return bool(words & {"text", "universal_newlines"})
    if name.endswith(".read_text"):
        return not call.args
    if name.endswith(".write_text"):
        return len(call.args) < 2
    if name == "open":
        mode = [a for a in call.args[1:2]] + [k.value for k in call.keywords if k.arg == "mode"]
        return not any(isinstance(m, ast.Constant) and "b" in str(m.value) for m in mode)
    return False


def test_text_is_read_and_written_with_a_named_encoding():
    """84: Chinese Windows reads GBK by default; the same call works on one machine and garbles on the next."""
    found = [f"{p.name}:{n.lineno}" for p in SOURCES for n in _nodes(p, ast.Call) if _no_encoding(n)]
    assert not found, found


@pytest.mark.parametrize("line, bad", [
    ("subprocess.run(a, text=True)", True), ("subprocess.run(a, text=True, encoding='utf-8')", False),
    ("subprocess.run(a, capture_output=True)", False), ("p.read_text()", True), ("p.read_text('utf-8')", False),
    ("p.write_text(s)", True), ("open(p)", True), ("open(p, 'rb')", False), ("open(p, mode='wb')", False)])
def test_the_encoding_check_finds_what_it_should(line, bad):
    assert _no_encoding(ast.parse(line).body[0].value) is bad


def test_default_output_folders_are_written_down_once():
    """57: a default that is in two places is changed in one of them."""
    found = {p.name for p in SOURCES for n in _nodes(p, ast.Constant)
             if isinstance(n.value, str) and re.fullmatch(r"aspice/swe\.\d/?", n.value)}
    assert found == {"projects.py"}


def test_no_test_can_wait_for_ever():
    """118: every flow stops a loop that never reaches the state it waits for."""
    assert all(getattr(cls.tick, "limit", 0) for cls in flows())
    steps = []
    with pytest.raises(pytest.fail.Exception, match="3 次"):
        tick = bounded(lambda: steps.append(1), limit=3)
        while True:
            tick()
    assert len(steps) == 3


def test_the_rules_point_at_lessons_that_exist():
    """183: the rules are only read when they are short, and only trusted when the lesson behind each is there."""
    text = LESSONS.read_text(encoding="utf-8")
    table = text[text.index("## 经验与改进"):text.index("## 需要你提供的信息")]
    numbers = [int(n) for n in re.findall(r"^\| (\d+) \|", table, re.M)]
    assert numbers == sorted(set(numbers))                                      # in order, none twice
    rules = RULES.read_text(encoding="utf-8")
    cited = {int(n) for group in re.findall(r"（([\d、]+)）", rules) for n in group.split("、")}
    assert cited and not cited - set(numbers), sorted(cited - set(numbers))
    assert len(rules.splitlines()) <= 90
