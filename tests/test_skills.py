"""Checks on the bundled skills (req-pipeline/skills is the single source; fixes found while debugging live here)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SKILLS = Path(__file__).resolve().parent.parent / "skills"


def gen_project_yml(tmp_path, **spec_extra):
    (tmp_path / "src" / "button").mkdir(parents=True)
    spec = {"component": "button", "output_dir": "unit_test/button", "source_dirs": ["src/button"],
            "include_dirs": ["src/button"], "defines": [], **spec_extra}
    (tmp_path / "ut_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    subprocess.run([sys.executable, str(SKILLS / "swuv" / "scripts" / "gen_project_yml.py"),
                    "--spec", str(tmp_path / "ut_spec.json"), "--root", str(tmp_path)],
                   check=True, capture_output=True, text=True, cwd=tmp_path)
    return yaml.safe_load((tmp_path / "unit_test" / "button" / "project.yml").read_text(encoding="utf-8"))


def test_swuv_project_yml_without_link_flags_has_no_null_link_block(tmp_path):
    """Found in step 4d: an empty `:link: :*:` (null) fails Ceedling 1.1.7 config validation."""
    cfg = gen_project_yml(tmp_path)
    assert ":link" not in cfg[":flags"][":test"]
    assert all(v is not None for v in cfg[":flags"][":test"][":compile"].values())


def test_swuv_project_yml_with_link_flags(tmp_path):
    cfg = gen_project_yml(tmp_path, link_flags=["-Wl,--allow-multiple-definition"])
    assert cfg[":flags"][":test"][":link"][":*"] == ["-Wl,--allow-multiple-definition"]


@pytest.mark.parametrize("skill", sorted(p.name for p in SKILLS.iterdir() if p.is_dir()))
def test_skill_frontmatter_is_valid(skill):
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---")[1])
    assert meta["name"] == skill
    assert len(meta["description"]) <= 1024          # skill description limit


def test_req_pipeline_entry_skill_frontmatter():
    text = (SKILLS.parent / "SKILL.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---")[1])
    assert meta["name"] == "req-pipeline" and len(meta["description"]) <= 1024
    assert "req.py" in text and "kick" in text
