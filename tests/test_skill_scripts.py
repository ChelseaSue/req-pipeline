"""Rules every skill script keeps, found in the end-to-end run on a copy of demo-fw (2026-12-20).

- A script that exists in several skills is one script: the copies stay identical. srs-generator's
  render_diagrams.py had missed the fix sad-generator's got (resolve `mmdc.cmd` through which() before running it),
  so rendering an SRS's mermaid diagrams died with WinError 2.
- A script an agent or the workbench runs prints UTF-8: read through a pipe on Chinese Windows its Chinese output
  was garbled otherwise (the console code page is GBK) and the agent had to rerun it with -X utf8.
"""
import re
import subprocess
import sys

import pytest

from orchestrator.config import CODE_ROOT

SKILLS = CODE_ROOT / "skills"
SHARED = {
    "render_diagrams.py": ("srs-generator", "sad-generator"),
    "extract_docx.py": ("srs-generator", "sad-generator"),
    "docx_builder.py": ("srs-generator", "sad-generator"),
    "figure_scene.py": ("srs-generator", "sad-generator"),
    "template_shell.py": ("srs-generator", "sad-generator", "swdd-generator"),
    "doc_names.py": ("srs-generator", "sad-generator", "swit"),
    "source_facts.py": ("srs-generator", "sad-generator"),
    "tbd_check.py": ("srs-generator", "sad-generator"),
    "trace_common.py": ("srs-generator", "sad-generator", "swdd-generator"),
    "item_ids.py": ("sad-generator", "swit"),
    "doc_fields.py": ("srs-generator", "sad-generator", "swdd-generator", "swit"),
}


@pytest.mark.parametrize("name,skills", SHARED.items())
def test_a_script_shared_by_several_skills_is_the_same_everywhere(name, skills):
    texts = {s: (SKILLS / s / "scripts" / name).read_bytes().replace(b"\r\n", b"\n") for s in skills}
    assert len(set(texts.values())) == 1, f"{name} differs between {', '.join(skills)}: copy the newer one over the others"


def test_render_diagrams_runs_tools_by_their_resolved_path():
    text = (SKILLS / "srs-generator" / "scripts" / "render_diagrams.py").read_text(encoding="utf-8")
    # mmdc.cmd / plantuml.cmd are not run by bare name on Windows; resolve_tool is which() without the Windows PATH
    # entries WSL inherits (WSL2 support, 2026-12-22)
    assert "resolved = resolve_tool(cmd[0])" in text and "return shutil.which(name, path=" in text


@pytest.mark.parametrize("script", sorted(
    p for s in ("srs-generator", "sad-generator", "swdd-generator") for p in (SKILLS / s / "scripts").glob("*.py")
    if re.search(r"print\([^)]*[一-鿿]", p.read_text(encoding="utf-8"))
    and "__main__" in p.read_text(encoding="utf-8")), ids=lambda p: f"{p.parent.parent.name}/{p.name}")
def test_scripts_printing_chinese_print_utf8(script):
    assert re.search(r"reconfigure\(encoding=[\"']utf-8", script.read_text(encoding="utf-8"))


def test_chinese_output_survives_a_pipe(tmp_path):
    import docx
    d = docx.Document()
    d.add_heading("系统需求", 0)
    d.save(tmp_path / "s.docx")
    env = {k: v for k, v in __import__("os").environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    r = subprocess.run([sys.executable, str(SKILLS / "srs-generator" / "scripts" / "extract_docx.py"), str(tmp_path / "s.docx")],
                       capture_output=True, env=env)
    assert "系统需求" in r.stdout.decode("utf-8")


def test_plantuml_reads_its_source_as_utf8():
    """demo-fw run (2026-12-20): the SAD's PlantUML diagrams came out with garbled Chinese labels — Java 11 reads a
    .puml in the system code page (GBK on Chinese Windows) unless told the charset."""
    for skill, script in (("srs-generator", "render_diagrams.py"), ("sad-generator", "render_diagrams.py"),
                          ("swdd-generator", "extract_diagrams.py")):
        text = (SKILLS / skill / "scripts" / script).read_text(encoding="utf-8")
        assert '"-charset", "UTF-8"' in text, f"{skill}/{script}"
        assert 'open(src, "w")' not in text                              # sources written as UTF-8 explicitly
