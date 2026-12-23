"""swit's delivery mode (swit.py release, user request 2026-12-22): after the tests, this version's delivery documents
are filled on the previous version's documents - the kind (大版本 / 小版本) decides the set, the previous version is
a branch and a commit, the signatures of the previous version are removed, nothing is signed.

The forms are made up by release/sample.py (no company template goes into the repository); the scripts run as the
workbench and the agent run them: python swit.py release <init|facts|build|check>.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REL = ROOT / "skills" / "swit" / "scripts" / "release"
sys.path.insert(0, str(REL))

import excel_form  # noqa: E402
import rutil  # noqa: E402
import sample  # noqa: E402
import word_form  # noqa: E402

PROF = rutil.load_profile()


def swit(*args, ok=True):
    r = subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "skills/swit/scripts/swit.py"), "release", *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if ok:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def write_agent_part(jd: Path, **over):
    """What the agent writes: every 【待填】 of the draft."""
    p = jd / "release_content.json"
    c = json.loads(p.read_text(encoding="utf-8"))
    for k, d in c["docs"].items():
        if k in ("handover", "test_request"):
            f = d["fields"]
            f["transfer_type"] = {"checked": ["变更"], "replace": {"此处请填写变更号": "REQ-003"}}
            f["content_before"] = ["修改前内容：", "内部 APP 版本号: A260101201"]
            f["content_after"] = ["修改后内容：", "内部 APP 版本号: A260101202", "修复内容：", "1.DEF-12 风扇堵转不报故障"]
        elif k == "register":
            d["history_row"]["notes"] = "APP:\n修复内容：\n1.DEF-12 风扇堵转不报故障"
            d["functions_add"] = [{"no": "FN3", "group": "风扇", "item": "堵转检测", "degree": "全部实现"}]
        elif k == "code_review":
            for no, v in d["checks"].items():
                if v["result"].startswith(rutil.TODO):
                    v["result"] = "Y-通过adopt"
            d["defects_add"] = [{"reviewer": "预审（AI）", "location": "fan.c:1", "stage": "预审",
                                 "description": "返回值没有注释", "severity": "一般", "status": "开放/Open"}]
    for k, v in over.items():
        c["docs"][k.split("__")[0]]["fields"][k.split("__")[1]] = v
    p.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
    return c


@pytest.fixture()
def lib(tmp_path):
    return sample.build(tmp_path)


def init(lib, jd, kind="小版本", prev_dir=None, sets=("app=A260101202",)):
    args = ["init", "--job-dir", jd, "--kind", kind, "--version", "V260101202", "--prev-ref", "main",
            "--prev-commit", lib["prev_commit"], "--templates", lib["library"], "--repo", lib["repo"],
            "--file", lib["hex"], "--out", jd / "out"]
    if prev_dir:
        args += ["--prev-dir", prev_dir]
    for s in sets:
        args += ["--set", s]
    return swit(*args)


def test_a_minor_release_on_the_previous_versions_documents_end_to_end(lib, tmp_path):
    jd = tmp_path / "job"
    init(lib, jd, prev_dir=lib["library"] / "小版本")
    job = json.loads((jd / "release_job.json").read_text(encoding="utf-8"))
    assert sorted(d["kind"] for d in job["docs"]) == ["register", "test_request"]
    assert all(d["base_from"] == "previous" for d in job["docs"])
    swit("facts", "--job", jd / "release_job.json")
    facts = json.loads((jd / "release_facts.json").read_text(encoding="utf-8"))
    assert [c["defect_ids"] for c in facts["git"]["commits"]] == [["DEF-12"]]          # REQ-003 is a workbench task
    assert facts["in_code"]["app"]["found"] and facts["versions"]["new"]["boot"] == "B260101101"   # carried
    assert facts["release_files"][0]["md5"] and facts["release_files"][0]["crc32"].startswith("0x")
    draft = json.loads((jd / "release_content.json").read_text(encoding="utf-8"))
    f = draft["docs"]["test_request"]["fields"]
    assert (f["sw_before"], f["sw_after"]) == ("V260101201", "V260101202")
    assert f["crc_of_data"].startswith(rutil.TBD) and f["transfer_type"].startswith(rutil.TODO)
    assert f["submissions"]["a"]["version"] == "V260101202"                           # the code review report
    assert "A260101202" in f["storage_path"] and "V260101202" in f["storage_path"]
    assert {c["field"] for c in draft["carried"]} >= {"urgency", "project_no", "storage_path", "submissions"}
    # the agent's part not done: the gate fails
    swit("build", "--job", jd / "release_job.json")
    r = swit("check", "--job", jd / "release_job.json", ok=False)
    assert r.returncode == 1 and "还没写" in r.stdout

    write_agent_part(jd)
    swit("build", "--job", jd / "release_job.json")
    r = swit("check", "--job", jd / "release_job.json")
    assert "PASS" in r.stdout
    out = sorted(p.name for p in (jd / "out").iterdir())
    assert out == ["P1_V260101202_X1软件提测检查单.docx", "P1_V260101202_软件版本发布管理表.xlsx"]

    w = word_form.read_doc(jd / "out" / out[0], PROF)
    assert w["table_images"] == 0                                                    # no signature, no stamp
    fl = {k: v["zh"] for k, v in w["fields"].items()}
    assert fl["transfer_type"]["checked"] == ["变更"] and fl["sw_after"] == "V260101202"
    assert fl["svn_rev"].startswith(rutil.TBD) and fl["content_after"][-1] == "1.DEF-12 风扇堵转不报故障"
    assert fl["submissions"]["a"] == {"yes": True, "version": "V260101202", "text": "a：是否有代码同行评审报告"}
    assert fl["urgency"]["checked"] == ["紧急", "PPAP前"]
    import docx
    body = docx.Document(str(jd / "out" / out[0])).tables[0].cell(0, 1).text
    assert "REQ-003" in body and "此处请填写变更号" not in body

    reg = excel_form.read_register(jd / "out" / out[1], PROF)
    last = reg["history"]["last"]
    assert last["no"] == "3" and last["sw_internal"] == "APP: A260101202\nBOOT：B260101101"
    assert last["remark"].endswith(rutil.tbd("J-Flash 读取的 CRC of data"))
    assert reg["manage"]["sheet"] == "【软件版本发布管理V260101202】"
    assert reg["manage"]["fields"]["app_internal"] == "A260101202"
    assert [x["no"] for x in reg["manage"]["functions"] if x.get("no")] == ["FN1", "FN2", "FN3"]
    import openpyxl
    wb = openpyxl.load_workbook(str(jd / "out" / out[1]))
    h, m = wb["软件版本履历表"], wb["【软件版本发布管理V260101202】"]
    d = __import__("datetime").date.today()
    assert h.cell(6, 8).value == f"{d.year}/{d.month}/{d.day}"                        # text like the rows above
    assert isinstance(m["G4"].value, int) and m["G2"].number_format == "mm-dd-yy"     # kinds kept
    assert m["B4"].comment is not None and all(len(ws._images) == 1 for ws in wb.worksheets)   # comment, logos
    assert m["A15"].value == "FN3" and m["A12"].value == "FN2"                        # FN3 below FN2's merged A12:A14


def test_a_major_release_takes_what_the_previous_version_did_not_deliver_from_the_library(lib, tmp_path):
    prev = tmp_path / "V260101201交付"
    prev.mkdir()
    reg = next((lib["library"] / "小版本").glob("*发布管理表.xlsx"))
    (prev / reg.name).write_bytes(reg.read_bytes())
    jd = tmp_path / "job"
    init(lib, jd, kind="大版本", prev_dir=prev)
    job = json.loads((jd / "release_job.json").read_text(encoding="utf-8"))
    assert {d["kind"]: d["base_from"] for d in job["docs"]} == {"code_review": "templates", "handover": "templates",
                                                               "register": "previous", "test_request": "templates"}
    assert [Path(s["file"]).name for s in job["skipped"]] == ["P1-软件合格性测试报告.xlsx"]
    job["integration_test"] = {"passed": True, "summary": "48/48"}
    (jd / "release_job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    swit("facts", "--job", jd / "release_job.json")
    draft = json.loads((jd / "release_content.json").read_text(encoding="utf-8"))
    checks = draft["docs"]["code_review"]["checks"]
    assert checks["1"]["result"].startswith(rutil.TODO)                      # the AI pre-check
    assert checks["2"]["result"].startswith(rutil.TBD)                       # no unit test result given
    assert checks["3"]["result"] == "Y-通过adopt"                             # the integration test passed
    assert checks["4"]["result"].startswith(rutil.TBD)                       # SWE.6: a person
    assert checks["5"]["result"] == "Y-通过adopt"                             # A260101202 is in the code
    hf = draft["docs"]["handover"]["fields"]
    assert hf["file_size"]["zh"].endswith("字节)") and hf["file_size"]["en"].endswith("bytes)")
    write_agent_part(jd)
    swit("build", "--job", jd / "release_job.json")
    assert "PASS" in swit("check", "--job", jd / "release_job.json").stdout
    rv = next((jd / "out").glob("*Review Checklist*"))
    r = excel_form.read_review(rv, PROF)
    assert r["signature_images"] == 0 and r["fields"]["review_version"] == "V260101202"
    assert r["fields"]["review_date"] == "" and r["fields"]["product_name"] == "P1_V260101202软件代码"
    assert [d["status"] for d in r["defects"]] == ["开放/Open", "开放/Open"]        # the closed one dropped
    assert [d["id"] for d in r["defects"]] == ["1", "2"] and r["defects"][1]["stage"] == "预审"
    import openpyxl
    wb = openpyxl.load_workbook(str(rv))
    assert len(wb["封面Cover"]._images) == 1                                       # the logo stays
    assert wb["评审检查单Review Checklist"]["E6"].value is None                     # the meeting's hours cleared
    assert wb["评审检查单Review Checklist"]["A6"].value == "甲"                     # the people stay


def test_the_gate_finds_a_version_of_the_previous_release_left_in_a_field_of_the_new_one(lib, tmp_path):
    jd = tmp_path / "job"
    init(lib, jd)
    swit("facts", "--job", jd / "release_job.json")
    write_agent_part(jd, test_request__storage_path="https://svn.example/rel/A260101201/P1_V260101201_X1.hex")
    swit("build", "--job", jd / "release_job.json")
    r = swit("check", "--job", jd / "release_job.json", ok=False)
    assert r.returncode == 1 and "软件存放路径" in r.stdout and "V260101201" in r.stdout


def test_versions_and_file_kinds():
    assert rutil.size_kb(523914) == "511 KB" and rutil.size_kb(1024) == "1 KB" and rutil.size_kb(15_000) == "14.6 KB"
    pairs = rutil.token_map({"software": "V1", "app": "A260101201", "dids": {"F195": "0206"}},
                            {"software": "V2", "app": "A260101202", "dids": {"F195": "0207"}})
    assert pairs == [("A260101201", "A260101202"), ("0206", "0207")]                # too short to replace: V1
    kinds = {n: rutil.doc_kind(n, PROF) for n in (
        "X_V1_ECU-软件移交通知单.doc", "X_V1_ECU软件提测检查单.doc", "X_V1_软件版本发布管理表.xls",
        "X-Review Checklist - Software Code_V1.xlsx", "X-软件合格性测试记录Software Qualification Test Record-V1.4.xlsx",
        "X-需求评审检查单.xlsx", "~$X_V1_软件版本发布管理表.xls")}
    assert list(kinds.values()) == ["handover", "test_request", "register", "code_review", "qualification", "", ""]


def test_check_boxes_of_both_kinds_and_the_submission_list(tmp_path):
    p = tmp_path / "f.docx"
    sample.word_form(p, handover=False)
    vals = {"urgency": {"checked": ["一般", "PPAP后"]}, "tooling": None,
            "submissions": {"b": {"yes": False, "version": ""}, "c": {"yes": True, "version": "V0.3"}}}
    r = word_form.fill_doc(p, tmp_path / "g.docx", {k: v for k, v in vals.items() if v}, PROF)
    assert r["problems"] == [] and r["images_removed"] == 2
    f = word_form.read_doc(tmp_path / "g.docx", PROF)["fields"]
    assert f["urgency"]["zh"]["checked"] == ["一般", "PPAP后"]
    s = f["submissions"]["zh"]
    assert (s["b"]["yes"], s["b"]["version"], s["c"]["yes"], s["c"]["version"]) == (False, "", True, "V0.3")
    bad = word_form.fill_doc(p, tmp_path / "h.docx", {"transfer_type": {"checked": ["返工"]}}, PROF)
    assert bad["problems"] and "返工" in bad["problems"][0]
