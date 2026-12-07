"""Every workbench page builds without an error, for items in every state (lesson 46).

Twice a page broke only when it was opened: a function the page used was defined after the code that first drew it
(the list page's filter, then the 忽略 button of the reminder banner). Backend tests cannot see that, so this test
starts a real server with items in all states and opens every page; NiceGUI builds a page while answering the request,
so an error shows up as a non-200 answer or a traceback in the server log."""
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

from orchestrator.config import Home
from orchestrator.store import Store

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def items(h: Home) -> list[str]:
    s = Store(h.requirements, h.events)
    ids = []

    def make(status: str, kind: str = "requirement", **extra) -> None:
        r = s.create(title=f"{status} 任务", description="描述", acceptance_criteria=["准则"], project="demo", kind=kind,
                     skip=["swe4"] if status == "develop" else None)
        r.update(extra)
        if status != "new":
            s.transition(r, status, "orchestrator", f"to {status}")
        ids.append(r["id"])

    make("new")
    make("develop")
    make("pending_approval", design={"round": 1, "A": {"summary": "方案甲", "software_related": False,
                                                        "software_reason": "硬件问题"}, "B": {"summary": "方案乙"}},
         reviews={"by_agent1": {"recommend": "A", "totals": {"A": 40, "B": 30}, "must_fix": ["x"],
                                "software_opinion": "同意"}})
    make("blocked", kind="bug", block_reason="编译失败超过 3 次", blocked_from="build_check")
    make("paused", paused_from="design_b")
    make("pending_acceptance", target_branch="main", changed_modules=["button"],
         artifacts={"merge_commit": "abc123def456", "changed_files": ["src/button.c"]},
         outputs={"unit_verify": {"summary": "12 个用例全部通过"}})
    make("pending_acceptance", push_pending=True, push_problem="连不上远程")
    make("done", push_pending=True, push_problem="连不上远程")
    make("done")
    make("rejected")
    make("cancelled")
    make("unrelated", kind="bug")
    return ids


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    home = tmp_path_factory.mktemp("pages") / "home"
    h = Home(home)
    h.root.mkdir(parents=True)
    repo = tmp_path_factory.mktemp("repo")
    h.config.write_text(yaml.safe_dump({"projects": {"demo": {"repo": str(repo), "target_branch": "main"}},
                                        "agents": {"agent1": {"cli": "claude"}, "agent2": {"cli": "codex"}}}),
                        encoding="utf-8")
    ids = items(h)
    port = free_port()
    log = home / "serve-test.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "NICEGUI"))}   # else NiceGUI's test mode
    env.update(REQ_PIPELINE_NO_KICK="1", PYTHONIOENCODING="utf-8", REQ_PIPELINE_HOME=str(home))
    with open(log, "w", encoding="utf-8") as out:
        p = subprocess.Popen([sys.executable, "-m", "orchestrator", "--home", str(home), "serve", "--port", str(port)],
                             cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if get(base + "/api/ping")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            pytest.fail("server did not start:\n" + log.read_text(encoding="utf-8", errors="replace")[-3000:])
        yield base, ids, log
    finally:
        p.terminate()
        p.wait(timeout=20)


PAGES = ["/", "/?tab=history", "/?tab=current&status=blocked", "/new", "/new?kind=bug", "/new?tab=batch",
         "/new?tab=batch&kind=bug", "/project", "/stats", "/stats?tab=single"]


def test_every_page_builds(server):
    base, ids, log = server
    urls = PAGES + [f"/req/{rid}" for rid in ids]
    bad = []
    for u in urls:
        code, body = get(base + u)
        if code != 200:
            bad.append(f"{u}: HTTP {code}")
    text = log.read_text(encoding="utf-8", errors="replace")
    assert not bad, "\n".join(bad) + "\n" + text[-4000:]
    assert "Traceback" not in text, text[-4000:]
