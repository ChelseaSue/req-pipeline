"""What every test gets: a limit on how often a flow may be stepped, and a stand-in for cscope (no test installs it or
needs it: the call tables of a SWDD come from here; a test about them uses its own)."""
import functools
import json
from pathlib import Path

import pytest


TICKS = 150             # far above what any test needs: a loop that gets here waits for a state that never comes


def bounded(tick, limit=TICKS):
    """tick() that fails the test after `limit` calls. Tests wait with "while status != ...: tick()": when a new state
    makes a task stop earlier, such a loop never ends and the whole run hangs (lesson 118)."""
    left = [limit]

    @functools.wraps(tick)
    def step(*args, **kw):
        left[0] -= 1
        if left[0] < 0:
            pytest.fail(f"推进了 {limit} 次还没有到等待的状态")       # not an Exception: no retry loop swallows it
        return tick(*args, **kw)
    step.limit = limit
    return step


def flows():
    from orchestrator import design, integrate, machine, scheduler, verify
    return [machine.Workflow, design.DesignFlow, verify.VerifyFlow, integrate.IntegrateFlow, scheduler.Scheduler]


@pytest.fixture(autouse=True)
def no_endless_loops(monkeypatch):
    for cls in flows():
        monkeypatch.setattr(cls, "tick", bounded(cls.tick))


@pytest.fixture(autouse=True)
def call_graph_script(monkeypatch):
    """Stands in for swdd-generator's call_graph.py; the calls it got. `said`: what a check answers per call."""
    from orchestrator import callgraph, cscope_tool

    class Script:
        calls, said = [], []

        def __call__(self, args):
            self.calls.append(args)
            if "--check" in args:
                errors = self.said.pop(0) if self.said else []
                return (1 if errors else 0), {"errors": errors, "hints": [], "summary": {"review": 0}}
            Path(args[args.index("--db") + 1]).write_text("db", encoding="utf-8")
            Path(args[args.index("--out") + 1]).write_text(json.dumps({"functions": []}), encoding="utf-8")
            return 0, {}
    s = Script()
    s.calls, s.said = [], []
    monkeypatch.setattr(callgraph, "run_script", s)
    monkeypatch.setattr(cscope_tool, "ensure", lambda say=None: (True, "cscope 15.9"))
    return s
