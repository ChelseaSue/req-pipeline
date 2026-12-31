"""TBDs are for what somebody else has to say (user request 2026-12-31): versions are read by a script, the software's own
values get a target, and every TBD that stays says who has to answer it."""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from orchestrator import design as dz
from orchestrator import review_items as ri
from orchestrator import tbds
from tests.test_design import dz_result, env, make_task, run_all  # noqa: F401 - env is a fixture

FACTS = tbds.SCRIPTS / "source_facts.py"
GAP = {"item": "驻车判定条件", "impact": "4.2", "tbd": "【TBD-待补充：驻车判定条件】", "who": "客户", "searched": "系统需求 3.1、通信矩阵"}


def facts(tmp_path, *args):
    out = tmp_path / "facts.json"
    r = subprocess.run([sys.executable, "-X", "utf8", str(FACTS), *map(str, args), "--out", str(out)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return json.loads(out.read_text(encoding="utf-8"))


def versions(rows):
    return {r["name"]: r["version"] for r in rows}


@pytest.fixture
def firmware(tmp_path):
    fw = tmp_path / "fw"
    for rel, text in {
        "demo.ewp": "<name>OGLastSavedByProductVersion</name>\n<state>9.10.2.100</state>",
        "Debug/demo.map": "# IAR ELF Linker V9.10.2.100/W32 for ARM\n",
        "keil/demo.uvprojx": "<pCCUsed>6130001::V6.13.1::.\\ARMCLANG</pCCUsed>",
        "gcc/demo.map": "LOAD c:/tools/lib/gcc/arm-none-eabi/10.3.1/thumb/libgcc.a\n",
        "Lib/touch.h": "/* Touch library source version: v1.2.3 */\n",
        "Bsw/Com_Version.h": "#define COM_SW_MAJOR_VERSION 1\n#define COM_SW_MINOR_VERSION (2U)\n#define COM_SW_PATCH_VERSION 0x0B\n",
        "Obj/readme.txt": "",
    }.items():
        (fw / rel).parent.mkdir(parents=True, exist_ok=True)
        (fw / rel).write_text(text, encoding="utf-8")
    (fw / "Debug/demo.out").write_bytes(b"\x7fELF" + b"IAR ANSI C/C++ Compiler V9.10.2.100\0" * 3 + b"IAR ANSI C/C++ Compiler V9.50.1.7\0")
    (fw / "Lib/touch.a").write_bytes(b"!<arch>IAR ANSI C/C++ Compiler V9.50.1.7\0")
    return fw


def test_the_versions_come_from_what_the_project_was_built_with(tmp_path, firmware):
    got = facts(tmp_path, "--code", firmware)
    assert versions(got["tools"]) == {
        "IAR C/C++ Compiler for Arm": "9.10.2.100", "IAR ELF Linker for Arm": "9.10.2.100",
        "IAR Embedded Workbench for Arm": "9.10.2.100", "Arm Compiler（Keil MDK）": "6.13.1", "GCC（arm-none-eabi）": "10.3.1",
        "IAR C/C++ Compiler for Arm（只是这个库的编译版本）": "9.50.1.7"}      # not the compiler of the project
    assert versions(got["libraries"]) == {"touch.h：Touch library source": "1.2.3", "COM": "1.2.11"}


def test_a_checkout_without_build_output_reads_the_tools_where_it_was_built(tmp_path, firmware):
    copy = tmp_path / "work"
    copy.mkdir()
    (copy / "touch.h").write_text("/* Touch library version: v1.3.0 */\n", encoding="utf-8")
    got = facts(tmp_path, "--code", copy, "--build", firmware)
    assert versions(got["tools"])["IAR C/C++ Compiler for Arm"] == "9.10.2.100"
    assert list(versions(got["libraries"]).values()) == ["1.3.0"]                 # the code is the task's


def docx(path, body, header=""):
    para = lambda t: f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"                     # noqa: E731
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", para(body))
        z.writestr("word/header1.xml", para(header))
    return path


def test_the_version_of_a_document_is_not_the_version_of_its_form(tmp_path):
    a = docx(tmp_path / "系统需求_V1.2_20260101.docx", "系统需求规格说明书", "表单 V3.0")
    b = docx(tmp_path / "安全概念.docx", "版本：0.4 日期：2026-03-01")
    c = docx(tmp_path / "说明.docx", "没有写")
    (tmp_path / "旧.doc").write_bytes(b"x")
    got = facts(tmp_path, *(x for p in (a, b, c, tmp_path / "旧.doc") for x in ("--doc", p)))
    assert {d["file"]: d["version"] for d in got["documents"]} == {a.name: "1.2", b.name: "0.4"}
    assert "3.0" in got["documents"][0]["form"]
    assert [u["file"] for u in got["unread"]] == [c.name, "旧.doc"]              # said, not left out


SAD = """# 5 实时架构

| 工具 | 版本 |
|---|---|
| IAR 编译器 | 【TBD-待补充：IAR 编译器版本】 |
| 芯片手册 | 【TBD-待补充：芯片手册版本号】 |

最坏负载【TBD-待补充：各任务执行时间的实测值】。启动【TBD-待补充：启动到跳转的时间】。
存储【TBD-待补充：数据区是否支持 ECC】，【TBD-待补充：协议栈的缺陷清单】。
条件【TBD-待补充：驻车判定条件】，上限【TBD-待补充：客户对启动时间的要求】。
负载【TBD-待评审：CPU 负载】。

```
【TBD-待补充：图里的不算】
```
"""


def test_what_the_software_decides_itself_is_no_tbd():
    known = {"tools": [{"name": "IAR C/C++ Compiler for Arm", "version": "9.10.2", "from": "map"}],
             "documents": [{"file": "芯片手册_V1.6.pdf", "version": "1.6", "from": "页脚"}]}
    asked = {**GAP, "item": "启动时间", "tbd": "【TBD-待补充：客户对启动时间的要求】"}
    found = tbds.wrong(SAD, [GAP, asked], known)
    assert len(found) == 6 and tbds.count(SAD) == 9
    for i, word in enumerate(("9.10.2", "1.6", "设计目标", "目标值", "芯片特性", "已知问题")):
        assert word in found[i], found[i]
    # nobody named: as wrong as the others, but only what this round brought in
    assert any("没有说明由谁提供" in x and "驻车" in x for x in tbds.wrong(SAD, [asked], known))
    assert tbds.wrong(SAD, [], known, before=SAD) == []
    assert len(tbds.wrong(SAD + "\n【TBD-待补充：新的】\n", [], known, before=SAD)) == 1


def test_the_list_says_who_has_to_answer_and_where():
    text = "# 4 功能\n\n条件【TBD-待补充：驻车判定条件】。\n\n## 4.2 恢复\n\n同上【TBD-待补充：驻车判定条件】。\n\n【TBD-待补充：别的】【TBD-待评审：负载】\n"
    got = tbds.listing(text, [GAP, {"item": "改掉了的", "impact": "", "tbd": "【TBD-待补充：改掉了的】"}, {"item": "HARA", "impact": "全文"}])
    assert got["count"] == 4 and [(k, [e["item"] for e in es]) for k, es in got["groups"]] == [
        ("客户", ["驻车判定条件"]), (tbds.HELD, ["负载"]), (tbds.NOBODY, ["别的"])]
    e = got["groups"][0][1][0]
    assert e["places"] == ["4 功能", "4.2 恢复"] and e["n"] == 2 and e["searched"] == GAP["searched"]
    assert got["others"] == [{"item": "HARA", "impact": "全文"}]                 # a settled one is not listed


def strict(schema):
    """Codex takes only schemas that require every property."""
    if schema.get("type") == "object":
        assert set(schema["required"]) == set(schema["properties"])
        for s in schema["properties"].values():
            strict(s)
    if schema.get("type") == "array":
        strict(schema["items"])


def test_the_schemas_require_every_field():
    for s in (dz.RESULT_SCHEMA, dz.SAD_RESULT_SCHEMA, dz.SWDD_SCHEMA, tbds.fix_schema(dz.srs_check.FIX_SCHEMA, dz.PROPOSALS),
              ri.schema(dz.REVISE_SCHEMA, {"docs": {"sad": {}}})):
        strict(s)


def test_a_wrong_tbd_goes_back_to_the_agent_and_its_target_is_confirmed_at_acceptance(env):  # noqa: F811
    h, root, store, flow, scripts = env
    inner, asked = flow.runner, []

    def runner(agent, spec, prompt, **kw):
        if "tbds" not in kw["schema"]["properties"]:
            res = inner(agent, spec, prompt, **kw)
            if res.ok and (res.data or {}).get("md_path"):
                p = Path(res.data["md_path"])
                p.write_text(p.read_text(encoding="utf-8") + "\n启动【TBD-待补充：启动时间的实测值】，条件【TBD-待补充：驻车判定条件】。\n",
                             encoding="utf-8")
            return res
        asked.append(prompt)
        p = Path(store.load(task["id"])["results"]["srs"]["md"])
        p.write_text(p.read_text(encoding="utf-8").replace("【TBD-待补充：启动时间的实测值】", " 100 ms【待评审-01】"), encoding="utf-8")
        return dz_result({"summary": "", "changes": ["启动时间给目标值"], "not_done": [], "tbds": [GAP], "proposals": [
            {"id": "01", "item": "启动时间", "section": "5.2", "proposal": "100 ms", "reason": "上限 200 ms，留一半余量"}]})
    flow.runner = runner
    task = make_task(store, root, kind="srs")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    t = store.load(task["id"])
    res = t["results"]["srs"]
    assert t["status"] == "review" and len(asked) == 1 and "从 01 开始" in asked[0]
    assert "启动时间的实测值" in asked[0] and "驻车判定条件】：没有说明由谁提供" in asked[0]
    assert res["autofix"]["changes"] == ["启动时间给目标值"] and res["autofix"]["left"] == []
    assert [(k, [e["item"] for e in es]) for k, es in res["tbds"]["groups"]][0][0] == "客户" and res["tbd"] == res["tbds"]["count"]
    assert [p["item"] for p in dz.proposal_items(t)] == ["启动时间"]             # confirmed like any other proposal
    assert "【待评审-01】" in Path(res["md"]).read_text(encoding="utf-8")


def test_the_job_names_the_file_with_the_versions(env):  # noqa: F811
    h, root, store, flow, scripts = env
    run = scripts.run

    def fake(skill, script, args, **kw):
        if script == "source_facts.py":
            Path(args[args.index("--out") + 1]).write_text(json.dumps({"tools": [], "documents": [], "libraries": [], "unread": []}), encoding="utf-8")
            scripts.calls.append((skill, script, args))
            return 0, ""
        return run(skill, script, args, **kw)
    scripts.run = fake
    task = make_task(store, root, kind="srs")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    job = json.loads((h.runs / task["id"] / "srs_job.json").read_text(encoding="utf-8"))
    assert Path(job["facts"]).is_file() and "`facts`" in dz.gen_prompt(store.load(task["id"]), "srs", Path("j.json"))
    args = next(c[2] for c in scripts.calls if c[1] == "source_facts.py")
    tpl = store.load(task["id"])["inputs"]["srs_template"]["paths"]
    assert "--doc" in args and not set(tpl) & set(args)                          # a form says nothing about the product


def test_a_round_of_changes_answers_only_for_the_tbds_it_brought_in(env):  # noqa: F811
    h, root, store, flow, scripts = env
    inner, asked, add = flow.runner, [], ["旧的【TBD-待补充：协议栈的缺陷清单】"]

    def runner(agent, spec, prompt, **kw):
        if "tbds" in kw["schema"]["properties"]:
            asked.append(prompt)
            return dz_result({"summary": "", "changes": [], "not_done": ["查不到"], "tbds": [], "proposals": []})
        res = inner(agent, spec, prompt, **kw)
        md = Path(dz.out_dir(store.load(task["id"]), "srs")) / dz.out_names(task, "srs")["md"]
        if res.ok and add and md.is_file():
            md.write_text(md.read_text(encoding="utf-8") + f"\n{add.pop()}\n", encoding="utf-8")
        return res
    flow.runner = runner
    task = make_task(store, root, kind="srs")
    flow.confirm(task["id"], {})
    run_all(flow, accept=False)
    # written anew: every TBD counts; one the agent cannot settle is asked for once, and its reason is shown
    assert len(asked) == 1 and "缺陷清单" in asked[0]
    assert store.load(task["id"])["results"]["srs"]["autofix"]["not_done"] == ["查不到"]
    add.append("新的【TBD-待补充：各任务执行时间】")
    flow.feedback(task["id"], "补充一节")
    run_all(flow, accept=False)
    assert len(asked) == 2 and "各任务执行时间" in asked[1] and "缺陷清单】" not in asked[1]
    assert store.load(task["id"])["status"] == "review"
