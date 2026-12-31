"""代码评审 (user request 2026-12-31): the changed code is reviewed before anything else trusts it.

开发任务   develop -> code_review -> build_check, every task: one that skips SWE.3 / SWE.4 has no other check of its logic;
集成任务   build_check -> code_review -> gen_it, in place of SWDD + unit tests (user decision 2026-12-31).

Claude Code runs its own /code-review command at the level chosen on the page 模型设置. Codex has no such command (its
`exec review` cannot return a fixed structure): it gets the same requirements and result format, and what the level means
in words. A problem the change brought in (`must_fix`) sends the code back; older problems and small advice are only
listed. This file holds what both boards share: the call, the scope, the verdict, the texts."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

from orchestrator import gitops
from orchestrator.agents import AgentSpec, StepPolicy

STEP = "code_review"
LEVELS = ("low", "medium", "high", "xhigh", "max")      # /code-review's; its `ultra` is a separately billed cloud review
DEFAULT_LEVEL = "medium"
TIMEOUT_S = 1800
MUST = "must_fix"
SEVERITY = {MUST: "必须修改", "pre_existing": "原有问题", "nit": "小建议"}
ANSWER = {"fixed": "已修改", "not_a_bug": "不是问题", "deferred": "没有改"}
# what /code-review does with its level, for an agent without the command
DEPTH = {"low": "只报最有把握的错误，宁可少报；看改动本身和直接相关的代码即可。",
         "medium": "查得比改动本身更广：核实调用方、被调用方和相关的头文件；报有把握的错误。",
         "high": "全面检查：逐个函数核实改动，追踪全部调用处和共享数据；可能的错误也报出来，核实后再定级别。",
         "xhigh": "非常全面地检查：逐个函数、逐条路径核实，追踪全部调用处、共享数据和时序；可能的错误也报出来，核实后再定级别。",
         "max": "用最大的力气检查：逐个函数、逐条路径、各种输入组合都核实，追踪全部调用处、共享数据和时序；可能的错误都报出来，"
                "核实后再定级别。"}
_NOT_CODE = {".md", ".txt", ".doc", ".docx", ".xls", ".xlsx", ".pdf", ".ppt", ".pptx", ".vsdx", ".drawio", ".puml", ".png",
             ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".zip", ".hex", ".bin", ".s19", ".srec", ".mot", ".elf", ".axf", ".out",
             ".map", ".a", ".lib", ".o", ".obj"}
MAX_PATHS = 30                                          # more files than this are named by their folders


def level_of(spec: AgentSpec) -> str:
    return spec.effort if spec.effort in LEVELS else DEFAULT_LEVEL


def policy() -> StepPolicy:
    """Reading and git's reading commands; /code-review starts sub-agents of its own at the higher levels."""
    git = [f"git {c}" for c in ("diff", "log", "show", "status", "blame", "rev-parse", "merge-base", "ls-files", "ls-tree",
                                "grep", "cat-file")]
    return StepPolicy(allowed_tools=["Read", "Glob", "Grep", "Skill", "Agent", "Task"]
                      + [f"{shell}({c}{end})" for shell in ("Bash", "PowerShell") for c in git for end in ("", " *")],
                      disallowed_tools=["Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"], codex_sandbox="read-only")


def is_code(path: str, skip: list[str] | tuple[str, ...] = ()) -> bool:
    """A file whose change is reviewed: not a document, a picture or a build product, not in one of the `skip` places."""
    return (PurePosixPath(path).suffix.lower() not in _NOT_CODE
            and not any(path == s or path.startswith(s.rstrip("/") + "/") for s in skip if s))


def pathspec(files: list[str]) -> list[str]:
    """What follows `--` in git diff: the files, or their folders when there are many."""
    if len(files) <= MAX_PATHS:
        return sorted(files)
    dirs = sorted({PurePosixPath(f).parent.as_posix() for f in files})
    return dirs if len(dirs) <= MAX_PATHS else sorted({f.split("/")[0] for f in files})


def request(spec: AgentSpec, base: str, files: list[str], *, context: str, focus: str = "", previous: str = ""
            ) -> tuple[str, str]:
    """(prompt, rules) for one review of `files` over base..HEAD."""
    from orchestrator.steps import prompt_file, render
    level, paths = level_of(spec), pathspec(files)
    text = render(prompt_file("code_review.md"), context=context.rstrip() + "\n", base=base[:12],
                  files="\n".join(f"- `{p}`" for p in paths), focus=f"\n## 重点\n\n{focus}\n" if focus else "",
                  previous=f"\n## 上一次评审的问题和修改方的回答\n\n{previous}\n" if previous else "")
    if spec.cli == "claude":
        # the command runs in a forked session that does not see an appended system prompt (tried 2026-12-31): what it is
        # to know goes behind its own arguments
        args = " ".join(f'"{p}"' if " " in p else p for p in paths)
        return f"/code-review {level} {base[:12]}..HEAD -- {args}\n\n{text}", ""
    return (f"{text}\n## 检查强度\n\n{DEPTH[level]}\n", render(prompt_file("rules_readonly.md"), role="代码评审专家"))


def judge(data: dict[str, Any] | None) -> dict[str, Any]:
    """The result with its findings numbered (R1, R2 ...; what must change first) and `passed`."""
    d = dict(data or {})
    order = list(SEVERITY)
    rows = sorted(d.get("findings") or [], key=lambda f: order.index(f["severity"]))
    d["findings"] = [{"id": f"R{i}", **f} for i, f in enumerate(rows, 1)]
    d["passed"] = not must_fix(d)
    return d


def must_fix(d: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [f for f in (d or {}).get("findings") or [] if f.get("severity") == MUST]


def verdict(d: dict[str, Any]) -> str:
    """For the timeline: 评审通过，另有 2 条提示 / 有 3 个必须修改的问题."""
    must = must_fix(d)
    rest = len(d.get("findings") or []) - len(must)
    head = f"代码评审有 {len(must)} 个必须修改的问题" if must else "代码评审通过"
    return head + (f"，另有 {rest} 条原有问题或小建议" if rest else "")


def where(f: dict[str, Any]) -> str:
    return f"{f.get('file', '')}:{f['line']}" if f.get("line") else str(f.get("file", ""))


def findings_text(findings: list[dict[str, Any]]) -> str:
    """The findings for the agent that fixes them, and for the reason of a stop (shown as it is: no Markdown marks)."""
    return "\n".join(f"- {f['id']} {where(f)}：{f['summary']}\n  - 触发条件：{f['scenario']}\n  - 建议：{f['suggestion']}"
                     for f in findings)


FIX_RULE = ("逐条先核实再改：确实是错误就修改；核实后认为不是问题的，不要为了通过评审去改代码，写明依据。"
            "每一条都在结果的 `review_answers` 里回答，下一次评审会看到。")
ANSWERS_FIELD = ("`review_answers`：逐条回答上面代码评审的问题：`id`（如 R1）、`status`（`fixed` 已修改 / `not_a_bug` 核实后不是问题 / "
                 "`deferred` 没有改）、`note`（怎么改的，或依据）。上面没有代码评审的问题时为空列表。")
ANSWERS_SCHEMA = {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "status": {"type": "string", "enum": list(ANSWER)},
                                     "note": {"type": "string"}},
    "required": ["id", "status", "note"], "additionalProperties": False}}


def previous_text(findings: list[dict[str, Any]], answers: list[dict[str, Any]] | None) -> str:
    """What the last review found and what the fixing agent said to it: so that a false alarm is not raised again."""
    if not findings:
        return ""
    said = {str(a.get("id", "")).strip(): a for a in answers or []}
    lines = []
    for f in findings:
        a = said.get(f["id"])
        lines.append(f"- **{f['id']}** `{where(f)}`：{f['summary']}\n  - 回答：" + (
            f"{ANSWER.get(a.get('status', ''), a.get('status', ''))}。{a.get('note', '')}" if a else "没有回答"))
    return ("\n".join(lines) + "\n\n逐条核实：已经改好、或回答的依据成立的，不要再报；没有改好、或依据不成立的，"
            "作为 `must_fix` 再报一次，并说明回答为什么不成立。")


def discard_changes(wt: Path, before: set[str]) -> list[str]:
    """A review changes nothing: whatever it left in the worktree is undone."""
    stray = sorted(set(gitops.dirty_files(wt)) - before)
    if stray:
        gitops.discard(wt, stray)
    return stray


def failed_hint(cli: str) -> str:
    return "；/code-review 是 Claude Code 自带的命令，提示没有这个命令时，请在「模型设置」升级 Claude Code" if cli == "claude" else ""
