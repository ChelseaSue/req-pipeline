"""Live smoke test of run_agent against the real CLIs (costs a few cents, ~5 min for Codex).

python -m orchestrator.smoke agent1|agent2 [read|write|timeout ...]
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from orchestrator.agents import StepPolicy, run_agent, spec_from_config
from orchestrator.config import home, load_config

RUNS = home().runs / "_smoke"
DEMO = Path(load_config()["projects"]["demo-fw"]["repo"])

READ_SCHEMA = {
    "type": "object",
    "properties": {"c_files": {"type": "integer"}, "modules": {"type": "array", "items": {"type": "string"}}},
    "required": ["c_files", "modules"], "additionalProperties": False,
}
WRITE_SCHEMA = {
    "type": "object",
    "properties": {"written": {"type": "boolean"}, "path": {"type": "string"}},
    "required": ["written", "path"], "additionalProperties": False,
}


def progress(agent: str, evt: dict) -> None:
    t = evt.get("type", "")
    item = evt.get("item") or {}
    detail = item.get("type", "") or evt.get("subtype", "")
    print(f"  {time.strftime('%H:%M:%S')} {agent} {t} {detail}", flush=True)


def report(name: str, res) -> None:
    print(f"[{name}] ok={res.ok} attempts={res.attempts} {res.duration_s}s "
          f"kind={res.error_kind} err={res.error} data={res.data} cost={res.cost_usd}")


def sandbox_repo() -> Path:
    d = RUNS / "sandbox"
    d.mkdir(parents=True, exist_ok=True)
    if not (d / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    (d / "hello.txt").unlink(missing_ok=True)
    return d


def main() -> None:
    cfg = load_config()
    agent = sys.argv[1]
    tests = sys.argv[2:] or ["read", "write"]
    spec = spec_from_config(cfg, agent)

    if "read" in tests:
        res = run_agent(agent, spec, "统计 src 目录下 .c 文件的数量，并列出模块名（不含 main）。不要修改任何文件。",
                        workdir=DEMO, timeout_s=600, schema=READ_SCHEMA, log_base=RUNS / f"{agent}_read",
                        policy=StepPolicy(allowed_tools=["Read", "Glob", "Grep"], codex_sandbox="read-only"),
                        on_event=progress)
        report("read", res)

    if "write" in tests:
        d = sandbox_repo()
        res = run_agent(agent, spec, "在当前目录创建文件 hello.txt，内容为一行：hello from agent。不要执行 git 命令。",
                        workdir=d, timeout_s=600, schema=WRITE_SCHEMA, log_base=RUNS / f"{agent}_write",
                        policy=StepPolicy(allowed_tools=["Read", "Write"], codex_sandbox="workspace-write"),
                        on_event=progress)
        report("write", res)
        f = d / "hello.txt"
        print(f"[write] file exists={f.exists()} content={f.read_text(encoding='utf-8').strip() if f.exists() else None!r}")

    if "timeout" in tests:
        res = run_agent(agent, spec, "逐个读取 src 下所有文件并详细解释每一行代码。",
                        workdir=DEMO, timeout_s=8, schema=READ_SCHEMA, log_base=RUNS / f"{agent}_timeout",
                        policy=StepPolicy(allowed_tools=["Read", "Glob"]))
        report("timeout", res)


if __name__ == "__main__":
    main()
