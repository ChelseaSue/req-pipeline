"""模型设置 (user request 2026-12-27): which agent runs each stage of each kind of task (chosen since 2026-12-31), with which
model and reasoning effort.

The page 模型设置 saves <home>/models.yaml; projects.yaml (hand-written, with comments) is never rewritten:

    agents:
      agent1: {cli: claude, model: opus, effort: high}      # the agent's default
    stages:
      dev.develop: {cli: claude, model: claude-opus-5-6, effort: xhigh}
      dev.review_a: {agent: agent2}                         # run by the other agent than usual, with its defaults
    latest: true        # 始终选择最新: every model above stands for the newest of its series the installed CLI lists

config.load_config reads it as cfg["models"], so a running loop uses new settings from its next step. An entry counts
only while the agent still runs the CLI it was chosen for (agent2 changed from codex to claude: its codex models are
ignored). agents.spec_from_config puts these over projects.yaml and the built-in defaults.

The choices come from the installed CLIs themselves, without a model call: Claude answers an `initialize` control request
with its models, Codex prints its catalogue with `codex debug models`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from orchestrator.config import Home
from orchestrator.store import _atomic_write

NO_EFFORT = "none"          # an entry's effort for a model that has none: no option is passed
EFFORT_LABEL = {"low": "低 low", "medium": "中 medium", "high": "高 high", "xhigh": "很高 xhigh", "max": "最高 max"}


@dataclass(frozen=True)
class Stage:
    key: str            # <board>.<step>
    agent: str
    label: str
    legacy: str         # the step name projects.yaml `step_effort` and the built-in defaults know it by


def _stages(board: str, *rows: tuple[str, str, str, str]) -> tuple[Stage, ...]:
    return tuple(Stage(f"{board}.{step}", agent, label, legacy) for label, agent, step, legacy in rows)


# board -> (title, stages); `agent` is who runs a stage unless another one is chosen on the page (agent_for)
BOARDS: dict[str, tuple[str, tuple[Stage, ...]]] = {
    "design": ("设计任务", _stages(
        "design",
        ("生成需求（SRS）", "agent1", "gen_srs", "gen_srs"),
        ("生成架构（SAD）", "agent1", "gen_sad", "gen_sad"),
        ("生成详细设计（SWDD）", "agent1", "gen_swdd", "gen_swdd"),
        ("整理追溯关系", "agent1", "gen_trace", "gen_trace"),
        ("按验收意见修改", "agent1", "revise", "revise"))),
    "dev": ("开发任务", _stages(
        "dev",
        ("设计方案 A", "agent1", "design_a", "design_a"),
        ("设计方案 B", "agent2", "design_b", "design_b"),
        ("方案评审 1", "agent1", "review_a", "review_a"),
        ("方案评审 2", "agent2", "review_b", "review_b"),
        ("更新 SRS / SAD", "agent1", "doc_update", "doc_update"),
        ("编码", "agent1", "develop", "develop"),
        ("代码评审", "agent1", "code_review", "code_review"),
        ("编译适配", "agent1", "build_setup", "build_setup"),
        ("SWDD 与单元验证", "agent2", "unit_verify", "unit_verify"))),
    "verify": ("验证任务", _stages(
        "verify",
        ("软件单元测试", "agent2", "gen_ut", "unit_verify"),
        ("软件集成测试", "agent2", "gen_it", "unit_verify"))),
    "integrate": ("集成任务", _stages(
        "integrate",
        ("解决合并冲突", "agent1", "resolving", "develop"),
        ("自动修改代码", "agent1", "fixing", "develop"),
        ("修改设计文档", "agent1", "doc_fix", "develop"),
        ("代码评审", "agent1", "code_review", "code_review"),
        ("集成测试", "agent2", "gen_it", "unit_verify"),
        ("分析测试问题", "agent1", "it_analysis", "develop"),
        ("整理交付文件", "agent1", "gen_docs", "develop"))),
}
STAGES: dict[str, Stage] = {s.key: s for _, stages in BOARDS.values() for s in stages}

OFF = "off"                         # instead of an agent: the stage is not done
# The code review of an integration cannot be left out: it is the only check of the merged code before the integration test
CAN_SKIP = ("dev.code_review",)
# The two proposals, and the two reviews of them, are there to check each other: never by one agent (user rule 2026-12-31)
PAIRS = (("dev.design_a", "dev.design_b"), ("dev.review_a", "dev.review_b"))


def same_agent(settings: dict[str, Any]) -> list[tuple[str, str]]:
    """The pairs these settings give to one agent."""
    who = lambda k: ((settings.get("stages") or {}).get(k) or {}).get("agent") or STAGES[k].agent
    return [p for p in PAIRS if who(p[0]) == who(p[1])]


def agent_for(cfg: dict[str, Any], key: str) -> str | None:
    """Who runs a stage (user request 2026-12-31: chosen on the page for every stage): the agent chosen there, else the
    stage's own. None: no agent does it (a script's step; a stage chosen not to be done)."""
    stage = STAGES.get(key)
    if stage is None:
        return None
    who = (((cfg.get("models") or {}).get("stages") or {}).get(key) or {}).get("agent")
    if who == OFF and key in CAN_SKIP:
        return None
    agents = cfg.get("agents") or {}
    return next((a for a in (who, stage.agent, *agents) if a in agents), stage.agent)


def is_review(key: str | None) -> bool:
    return str(key or "").endswith(".code_review")


def stage_of(name: str | None) -> Stage | None:
    """A stage by its key; a bare step name (develop, unit_verify) is the development board's."""
    return STAGES.get(name or "") or STAGES.get(f"dev.{name}")


# ------------------------------------------------------------------ the saved settings
def load(path: Path) -> dict[str, Any]:
    """models.yaml as {"agents": {...}, "stages": {...}} and "latest" when it is on; empty when there is none.
    A pair given to one agent (written by hand, or before that was refused) goes back to the usual two."""
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        data = {}
    out = {**{k: {n: dict(v) for n, v in (data.get(k) or {}).items() if isinstance(v, dict)} for k in ("agents", "stages")},
           **({"latest": True} if data.get("latest") is True else {})}
    for key in (k for p in same_agent(out) for k in p):
        if out["stages"].get(key, {}).pop("agent", None) and not out["stages"][key]:
            del out["stages"][key]
    return out


def save(h: Home, settings: dict[str, Any]) -> None:
    """Write the page's choices; an entry that says nothing (the usual agent, 跟随默认) is left out."""
    out = {k: {n: {x: v[x] for x in ("agent", "cli", "model", "effort") if v.get(x)} for n, v in (settings.get(k) or {}).items()
               if v.get("model") or v.get("effort") or v.get("agent")} for k in ("agents", "stages")}
    if settings.get("latest"):
        out["latest"] = True
    text = ("# 由软件研发工作台「模型设置」页写入；优先于 projects.yaml 里 agents 的 model / effort\n"
            + yaml.safe_dump(out, allow_unicode=True, sort_keys=False))
    h.root.mkdir(parents=True, exist_ok=True)
    _atomic_write(h.models, text)


def chosen(cfg: dict[str, Any], group: str, name: str, cli: str) -> dict[str, str]:
    """The saved entry of an agent / a stage, {} when none was made for this CLI."""
    e = ((cfg.get("models") or {}).get(group) or {}).get(name) or {}
    return e if e.get("cli", cli) == cli else {}


# ------------------------------------------------------------------ what the CLIs offer
@dataclass
class Model:
    id: str                                 # what is passed to the CLI
    name: str                               # Opus 5.6
    efforts: list[str] = field(default_factory=list)
    resolved: str = ""                      # an alias: the model it stands for now
    retiring: str = ""                      # the CLI announces its end: what to use instead

    @property
    def alias(self) -> bool:
        return bool(self.resolved) and self.resolved != self.id


@dataclass
class Catalog:
    cli: str
    version: str = ""
    models: list[Model] = field(default_factory=list)
    error: str = ""

    def get(self, model_id: str | None) -> Model | None:
        return next((m for m in self.models if m.id == model_id), None)


def model_name(model_id: str | None) -> str:
    """claude-opus-5-6 -> Opus 5.6; gpt-6.3-astra -> GPT-6.3 Astra; anything else as it is."""
    s = str(model_id or "")
    m = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2})(?!\d))?", s)
    if m:
        return f"{m[1].capitalize()} {m[2]}" + (f".{m[3]}" if m[3] else "")
    m = re.match(r"gpt-([\d.]+)(?:-([a-z]+))?$", s)
    if m:
        return f"GPT-{m[1]}" + (f" {m[2].capitalize()}" if m[2] else "")
    return s


def family(model_id: str | None) -> tuple[str, tuple[int, ...]] | None:
    """(series, version) of a fixed model: claude-opus-5-6 -> ("claude-opus", (5, 6)); None for an alias."""
    s = str(model_id or "")
    m = re.match(r"(claude-[a-z]+)-(\d+)(?:-(\d{1,2})(?!\d))?", s)
    if m:
        return m[1], (int(m[2]), int(m[3] or 0))
    m = re.match(r"gpt-(\d+)(?:\.(\d+))?-([a-z]+)$", s)
    return (f"gpt-{m[3]}", (int(m[1]), int(m[2] or 0))) if m else None


def parse_claude(models: list[dict[str, Any]]) -> list[Model]:
    """The aliases first (最新 Opus（现在 5.6）), then every fixed model: the ones listed and the ones the aliases stand
    for, which the CLI lists only by alias."""
    aliases, fixed = [], {}
    for m in models:
        value, real = str(m.get("value") or ""), str(m.get("resolvedModel") or "")
        efforts = [str(e) for e in m.get("supportedEffortLevels") or []] if m.get("supportsEffort") else []
        if not value or value == "default":
            continue
        if real and real != value:
            aliases.append(Model(value, f"最新 {value.capitalize()}（现在 {model_name(real).split()[-1]}）", efforts, resolved=real))
        real = real or value
        fixed.setdefault(real, Model(real, model_name(real), efforts))
    return aliases + sorted(fixed.values(), key=_newest_first)


def parse_codex(models: list[dict[str, Any]]) -> list[Model]:
    out = []
    for m in models:
        up = m.get("upgrade") if isinstance(m.get("upgrade"), dict) else {}
        if m.get("visibility") != "list" and not up:
            continue
        slug = str(m.get("slug") or "")
        out.append(Model(slug, model_name(slug), [str(e.get("effort")) for e in m.get("supported_reasoning_levels") or []
                                                  if e.get("effort")], retiring=str(up.get("model") or "")))
    return out


def _newest_first(m: Model) -> tuple:
    f = family(m.id)
    order = ("claude-opus", "claude-fable", "claude-sonnet", "claude-haiku")
    return (order.index(f[0]) if f and f[0] in order else 9, tuple(-x for x in f[1]) if f else (), m.id)


def _kw() -> dict[str, Any]:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def cli_version(cmd: list[str], env: dict[str, str] | None = None) -> str:
    """`<cmd> --version` -> 2.1.358 / 0.180.0-alpha.5.1; "" when it does not run."""
    try:
        p = subprocess.run([*cmd, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=30, stdin=subprocess.DEVNULL, env=env, **_kw())
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", p.stdout or "")
    return m[0] if m and p.returncode == 0 else ""


def _ask_claude(cmd: list[str], env: dict[str, str] | None, timeout: float = 30) -> list[dict[str, Any]]:
    """The models of the CLI's `initialize` answer. The input stays open until the answer is there; then the process is
    ended, no prompt is ever sent."""
    with tempfile.TemporaryDirectory(prefix="req_models_", ignore_cleanup_errors=True) as cwd:
        p = subprocess.Popen([*cmd, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             encoding="utf-8", errors="replace", cwd=cwd, env=env, **_kw())
        got: dict[str, Any] = {}

        def read() -> None:
            for line in p.stdout or ():
                try:
                    evt = json.loads(line)
                except ValueError:
                    continue
                if isinstance(evt, dict) and evt.get("type") == "control_response":
                    got.update((evt.get("response") or {}).get("response") or {})
                    return
        th = threading.Thread(target=read, daemon=True)
        th.start()
        try:
            p.stdin.write(json.dumps({"type": "control_request", "request_id": "models",
                                      "request": {"subtype": "initialize"}}) + "\n")
            p.stdin.flush()
            th.join(timeout)
        except OSError:
            pass
        finally:
            p.kill()
            p.wait()
    return got.get("models") or []


def read_catalog(cli: str, cmd: list[str], env: dict[str, str] | None = None) -> Catalog:
    """Ask one CLI for its version and models."""
    cat = Catalog(cli, cli_version(cmd, env))
    if not cat.version:
        cat.error = f"{cmd[-1]} 不能运行"
        return cat
    try:
        if cli == "claude":
            cat.models = parse_claude(_ask_claude(cmd, env))
        else:
            p = subprocess.run([*cmd, "debug", "models"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60, stdin=subprocess.DEVNULL, env=env, **_kw())
            data = json.loads(p.stdout or "{}")
            cat.models = parse_codex(data.get("models") or [])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        cat.error = f"读取型号清单失败：{type(e).__name__}: {e}"
    if not cat.models and not cat.error:
        cat.error = f"这个版本的 {cli}（{cat.version}）没有给出型号清单"
    return cat


_cache: dict[tuple, Catalog] = {}


def catalog(cfg: dict[str, Any], agent: str, fresh: bool = False) -> Catalog:
    """What the agent's CLI offers. Kept until the program file changes (an upgrade) or `fresh` is asked for; a failed
    reading is not kept."""
    from orchestrator.agents import resolve_command, spec_from_config
    spec = spec_from_config({**cfg, "models": {}}, agent)           # the program only: 始终选择最新 itself asks for this list
    try:
        cmd = resolve_command(spec)
    except FileNotFoundError:
        return Catalog(spec.cli, error=f"本机没有装 {spec.cli}")
    try:
        st = os.stat(cmd[-1])
        sig = (spec.cli, tuple(cmd), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (spec.cli, tuple(cmd))
    if fresh or sig not in _cache:
        cat = read_catalog(spec.cli, cmd, {**os.environ, **(spec.env or {})})
        if cat.error:
            return cat
        _cache[sig] = cat
    return _cache[sig]


# ------------------------------------------------------------------ 始终选择最新
def newest(cat: Catalog, model_id: str | None) -> str | None:
    """The newest model of the same series that the CLI lists (Opus stays Opus), what the CLI names instead of one it is
    ending, or the model itself: also one newer than the list, one of an unknown series, and an alias (`opus`), which
    the CLI itself keeps at the newest."""
    listed, fam = cat.get(model_id), family(model_id)
    if not fam:
        return model_id
    best = max((m for m in cat.models if (f := family(m.id)) and f[0] == fam[0] and not m.retiring and not m.alias),
               key=lambda m: family(m.id)[1], default=None)
    if best and family(best.id)[1] > fam[1]:
        return best.id
    return listed.retiring if listed and listed.retiring else model_id


def fit_effort(m: Model | None, effort: str | None) -> str | None:
    """`effort`, or the nearest lower one the model has (else its lowest); None for a model without efforts."""
    if not m or not effort or effort == NO_EFFORT or effort in m.efforts:
        return effort
    order = list(EFFORT_LABEL)
    if effort not in order:
        return m.efforts[-1] if m.efforts else None
    lower = [e for e in m.efforts if e in order and order.index(e) <= order.index(effort)]
    return max(lower, key=order.index) if lower else next(iter(m.efforts), None)


def follow_latest(cfg: dict[str, Any], agent: str, model: str | None, effort: str | None) -> tuple[str | None, str | None]:
    """What a stage set to `model` / `effort` runs with while 始终选择最新 is on. Asked at every step, so an upgraded CLI
    counts at once however it was upgraded; a list that cannot be read leaves the settings as they are.
    cfg["catalogs"]: the lists the page has read already."""
    cat = (cfg.get("catalogs") or {}).get(agent) or catalog(cfg, agent)
    new = newest(cat, model)
    return new, fit_effort(cat.get(new), effort)


def _places(cfg: dict[str, Any], agents: Any) -> list[tuple[str, str, str | None, str]]:
    """(group, name, stage key or None, agent) of every setting in use."""
    return [("agents", a, None, a) for a in agents] + [("stages", k, k, a) for k in STAGES
                                                       if (a := agent_for(cfg, k)) in agents]


def stop_following(settings: dict[str, Any], cfg: dict[str, Any], catalogs: dict[str, Catalog]) -> dict[str, Any]:
    """`settings` with 始终选择最新 off and the models it had come to written down, so that nothing falls back to an
    older model when the box is unticked."""
    from orchestrator.agents import spec_from_config
    out = {g: {n: dict(v) for n, v in (settings.get(g) or {}).items()} for g in ("agents", "stages")}
    trial = {**cfg, "catalogs": catalogs}
    on, off = {**trial, "models": {**settings, "latest": True}}, {**trial, "models": {**settings, "latest": False}}
    for group, name, key, agent in _places(off, catalogs):
        own, a, b = chosen(off, group, name, catalogs[agent].cli), spec_from_config(on, agent, key), spec_from_config(off, agent, key)
        new = {f: v or NO_EFFORT for f, v, was in (("model", a.model, b.model), ("effort", a.effort, b.effort))
               if v != was and (not key or own.get(f))}
        if new:
            out[group][name] = {**own, "cli": catalogs[agent].cli, **new}
    return out


# ------------------------------------------------------------------ checks and hints for the page
def pair_text(pair: tuple[str, str]) -> str:
    return f"「{STAGES[pair[0]].label}」和「{STAGES[pair[1]].label}」必须由不同的 agent 执行"


def problems(settings: dict[str, Any], cfg: dict[str, Any], catalogs: dict[str, Catalog]) -> list[str]:
    """Why these choices cannot be saved: one agent for both of a pair (PAIRS), an effort the stage's model does not have.
    The model may come from the default, so what each stage would really run with is checked."""
    from orchestrator.agents import spec_from_config
    trial = {**cfg, "models": settings, "catalogs": catalogs}
    out = [pair_text(p) for p in same_agent(settings)] if len(catalogs) > 1 else []
    for _, _, key, agent in _places(trial, catalogs):
        where = f"{BOARDS[key.split('.')[0]][0]} · {STAGES[key].label}" if key else f"{agent} 的默认设置"
        spec = spec_from_config(trial, agent, key)
        m = catalogs[agent].get(spec.model)
        if m and spec.effort and spec.effort not in m.efforts:
            out.append(f"{where}：{m.name} " + (f"不支持推理深度 {spec.effort}，可选 {' / '.join(m.efforts)}" if m.efforts
                                                else "没有推理深度这一项，请选「不指定」"))
    return out


@dataclass
class Hint:
    agent: str
    old: str
    new: str
    why: str                                # newer | retiring
    where: list[str] = field(default_factory=list)       # "agents.agent1", "stages.dev.develop", or "projects.yaml"


def newer_models(cfg: dict[str, Any], catalogs: dict[str, Catalog]) -> list[Hint]:
    """Fixed models in use for which the installed CLI lists a newer one of the same series, or announces the end."""
    from orchestrator.agents import spec_from_config
    out: dict[tuple[str, str], Hint] = {}
    for group, name, key, agent in _places(cfg, catalogs):
        cat = catalogs[agent]
        cur = spec_from_config({**cfg, "catalogs": catalogs}, agent, key).model
        if not family(cur) or key and not chosen(cfg, group, name, cat.cli).get("model"):
            continue                         # an alias; a stage that follows the default, which is listed itself
        new, listed = newest(cat, cur), cat.get(cur)
        if new != cur:
            out.setdefault((agent, cur), Hint(agent, cur, new, "retiring" if listed and listed.retiring else "newer")
                           ).where.append(f"{group}.{name}")
    return list(out.values())


def replace_model(settings: dict[str, Any], cli: str, hint: Hint, catalogs: dict[str, Catalog]) -> dict[str, Any]:
    """`settings` with the hint's old model changed to the new one where it is used; an effort the new model does not
    have falls back to 跟随默认."""
    out = {g: {n: dict(v) for n, v in (settings.get(g) or {}).items()} for g in ("agents", "stages")}
    m = catalogs[hint.agent].get(hint.new)
    for where in hint.where:
        group, name = where.split(".", 1)
        e = out[group].setdefault(name, {})
        e.update(cli=cli, model=hint.new)
        if m and e.get("effort") and e["effort"] not in m.efforts:
            e.pop("effort")
    return out


# ------------------------------------------------------------------ what a run used
def run_fields(res: Any) -> dict[str, str]:
    """For a task's `runs` entry: the model that really ran (an alias resolved) and the effort."""
    return {k: v for k, v in (("model", getattr(res, "model", None)), ("effort", getattr(res, "effort", None))) if v}


def run_text(run: dict[str, Any], names: dict[str, str]) -> str:
    """方案设计 · Claude Code · Opus 5.6 · high; "" for a run from before the model was recorded."""
    if not run.get("model"):
        return ""
    agent = run.get("agent") or run.get("executor") or ""
    return " · ".join(x for x in (names.get(agent, agent), model_name(run["model"]), run.get("effort") or "") if x)
