"""A document already at the output place is updated, not written anew (user request 2026-12-26) -- also when it
is not registered in 项目信息; when only its Word file is there, it is converted to Markdown first. The output
place itself stays read-only (user decision 2026-12-26)."""
from pathlib import Path

from tests.test_design import run_all
from tests.test_design_project import git, new_task, setup

HARA_NA = {"hara": {"choice": "na", "text": ""}}
REL = "aspice/swe.1/诊断服务_SRS"


def with_file(tmp_path, rel: str, data: bytes):
    repo, h, cfg, store, flow, calls = setup(tmp_path, {})               # no SRS registered
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "existing")
    git(repo, "branch", "-f", "develop", "main")
    return repo, h, store, flow, calls


def test_an_unregistered_markdown_document_at_the_output_place_is_updated(tmp_path):
    repo, h, store, flow, calls = with_file(tmp_path, f"{REL}.md", "# 旧 SRS\nSWR-001 旧需求\n".encode("utf-8"))
    t = new_task(store, flow.cfg, "srs")
    flow.confirm(t["id"], HARA_NA)
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert "输出文件已经存在" in calls[0] and "转换来的" not in calls[0]
    assert t["results"]["srs"]["updated_from"] == "诊断服务_SRS.md"
    assert any("在已有文档的基础上更新" in x["note"] for x in t["history"])
    assert (Path(t["backup"]) / "srs" / "诊断服务_SRS.md").read_text(encoding="utf-8").startswith("# 旧 SRS")


def test_a_word_only_document_is_converted_first_then_updated(tmp_path):
    import io

    import docx
    d = docx.Document()
    d.add_heading("软件需求规范", 1)
    d.add_paragraph("SWR-001 旧需求：上电自检")
    buf = io.BytesIO()
    d.save(buf)
    repo, h, store, flow, calls = with_file(tmp_path, f"{REL}.docx", buf.getvalue())
    t = new_task(store, flow.cfg, "srs")
    flow.confirm(t["id"], HARA_NA)
    seen = {}
    runner = flow.runner

    def look(agent, spec, prompt, **kw):                  # what the agent finds before it writes
        md = Path(t_root(store, t["id"])) / f"{REL}.md"
        seen["md"] = md.read_text(encoding="utf-8") if md.is_file() else ""
        return runner(agent, spec, prompt, **kw)
    flow.runner = look
    run_all(flow, accept=False)
    t = store.load(t["id"])
    assert t["status"] == "review", t.get("fail_reason")
    assert "SWR-001 旧需求" in seen["md"]                                  # converted from the Word file
    assert "从已有的 Word 文档 诊断服务_SRS.docx 转换来的" in calls[0] and "输出文件已经存在" in calls[0]
    assert t["results"]["srs"]["updated_from"] == "诊断服务_SRS.docx"
    assert (Path(t["backup"]) / "srs" / "诊断服务_SRS.docx").is_file()      # the Word file as it was
    flow.accept(t["id"])
    assert git(repo, "show", f"develop:{REL}.md")


def t_root(store, did: str) -> str:
    return store.load(did)["root"]
