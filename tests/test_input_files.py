"""Which of the files a scan found are different documents (user request 2026-12-29)."""
from pathlib import Path

from orchestrator import input_files as f
from orchestrator.design import merge_scan, problems_before_start, scan


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_versions_dates_and_copy_marks_do_not_make_another_document():
    same = ("甲_信号矩阵表V1_12_20260722.xlsx", "甲 信号矩阵表V1_13_20261109.xlsx", "甲_信号矩阵表_v2.0.xlsx", "甲-信号矩阵表(1).xlsx",
            "甲_信号矩阵表 副本.xlsx")
    assert len({f.doc_key(x) for x in same}) == 1
    assert len({f.doc_key(x) for x in ("甲_HSI_V1.0.xlsx", "乙_HSI_V1.0.xlsx", "甲_HSI_V1.0.pdf", "TR.16.001-V4.0.pdf",
                                       "TR.16.002-V4.0.pdf", "V1.0.pdf", "V2.0.pdf")}) == 7


ROOT = {"系统需求/SYS.docx": "s", "旧/系统需求/SYS.docx": "s", "系统需求/SYS_评审检查单.xlsx": "c", "芯片/参考手册.pdf": "x",
        "HSI/A_HSI_V1.0.xlsx": "a1", "备份/HSI/A_HSI_V1.0.xlsx": "a1", "参考/HSI/A_HSI_V1.0.xlsx": "a2", "HSI/B_HSI_V2.xlsx": "b",
        "HSI/A_HSI-Review Checklist.xlsx": "k", "通信矩阵/M_V1_12.xlsx": "m12", "通信矩阵/M_V1_13.xlsx": "m13"}


def rows_of(root: Path, old=None):
    found = scan("srs", root)
    assert not found["error"]
    return merge_scan(old or {}, found["inputs"], found["notes"])


def names(row, root):
    return [Path(p).relative_to(root).as_posix() for p in row["paths"]]


def test_a_scan_keeps_one_of_each_content_and_asks_which_version(tmp_path):
    root = write(tmp_path / "p", ROOT)
    rows = rows_of(root)
    assert len(rows["system_req"]["paths"]) == 1 and len(rows["system_req"]["candidates"]) == 1     # its copy is no choice
    hsi = rows["hsi"]
    assert len(hsi["paths"]) == 3 and [Path(p).name for p in hsi["left_out"]] == ["A_HSI-Review Checklist.xlsx"]
    assert sum(len(v) for v in hsi["copies"].values()) == 1
    task = {"kind": "srs", "word": True, "inputs": rows, "decisions": {}, "output_dirs": {"srs": str(root)}}
    said = problems_before_start(task)
    assert len(said) == 2 and "同名，但内容不同" in said[0] and "两个版本" in said[1]
    # the person chooses: the others go, a rescan does not bring them back; the choice can be changed
    (key, files), = f.open_groups(hsi).items()
    rows["hsi"] = f.choose(hsi, key, files[1])
    assert files[0] not in rows["hsi"]["paths"] and files[1] in rows["hsi"]["paths"] and not f.open_groups(rows["hsi"])
    (mkey, _), = f.open_groups(rows["comm_matrix"]).items()
    rows["comm_matrix"] = f.use_all(rows["comm_matrix"], mkey)
    assert problems_before_start(task) == []
    again = rows_of(root, rows)
    assert again["hsi"]["paths"] == rows["hsi"]["paths"] and len(again["comm_matrix"]["paths"]) == 2
    assert problems_before_start({**task, "inputs": again}) == []
    back = f.reopen(again["hsi"], key)
    assert set(files) <= set(back["paths"]) and f.open_groups(back)


def test_a_check_list_can_still_be_taken_and_stays_after_a_rescan(tmp_path):
    root = write(tmp_path / "p", ROOT)
    rows = rows_of(root)
    left = rows["hsi"]["left_out"][0]
    rows["hsi"] = f.take(rows["hsi"], left)
    assert left in rows["hsi"]["paths"] and rows["hsi"]["left_out"] == []
    again = rows_of(root, rows)
    assert left in again["hsi"]["paths"] and again["hsi"]["left_out"] == []


def test_none_of_the_versions_and_none_of_the_candidates(tmp_path):
    """都不用 (user request 2026-12-29): stays after a rescan, until a version nobody has seen; can be taken back."""
    root = write(tmp_path / "p", {**ROOT, "软件需求/甲_SRS_x.md": "1", "软件需求/乙_SRS_y.md": "2"})
    rows = rows_of(root)
    (key, files), = f.open_groups(rows["comm_matrix"]).items()
    rows["comm_matrix"] = f.use_none(rows["comm_matrix"], key)
    assert rows["comm_matrix"]["paths"] == [] and not f.open_groups(rows["comm_matrix"])
    task = {"kind": "srs", "word": True, "inputs": rows, "decisions": {}, "output_dirs": {"srs": str(root)}}
    assert "缺少必需输入：通信矩阵" in problems_before_start(task)
    again = rows_of(root, rows)
    assert again["comm_matrix"]["paths"] == [] and again["comm_matrix"]["none"] == {key: files}
    back = f.reopen(again["comm_matrix"], key)
    assert set(back["paths"]) == set(files) and f.open_groups(back) and "none" not in back
    by_hand, _ = f.add(again["comm_matrix"], files[0])
    assert by_hand["paths"] == [files[0]] and "none" not in by_hand
    (root / "通信矩阵/M_V1_14.xlsx").write_text("m14", encoding="utf-8")
    newer = rows_of(root, again)["comm_matrix"]
    assert [Path(p).name for p in newer["paths"]] == ["M_V1_14.xlsx"] and "none" not in newer
    # a row that takes one file, with several to choose from
    found = scan("sad", root)
    row = merge_scan({}, found["inputs"], found["notes"])["srs"]
    assert len(row["candidates"]) == 2 and not row["paths"]
    none = f.use_none(row)
    kept = merge_scan({"srs": none}, found["inputs"], found["notes"])["srs"]
    assert kept["candidates"] == kept["paths"] == [] and len(kept["none"][""]) == 2
    assert len(f.reopen(kept, "")["candidates"]) == 2


def test_adding_by_hand(tmp_path):
    root = write(tmp_path / "p", ROOT)
    p = {k: (root / k).as_posix() for k in ROOT}
    row = {"paths": [p["HSI/A_HSI_V1.0.xlsx"]], "candidates": [], "source": "脚本匹配"}
    same, said = f.add(row, p["备份/HSI/A_HSI_V1.0.xlsx"])
    assert same == row and "内容相同" in said
    more, said = f.add(row, p["参考/HSI/A_HSI_V1.0.xlsx"])
    assert not said and len(more["paths"]) == 2 and f.open_groups(more) and more["source"] == "手动选择"
    other, _ = f.add(row, p["HSI/B_HSI_V2.xlsx"])
    assert len(other["paths"]) == 2 and not f.open_groups(other)


def test_a_project_with_nothing_twice_is_as_before(tmp_path):
    root = write(tmp_path / "p", {"系统需求/SYS.docx": "x", "HSI/端口定义.xlsx": "x"})
    assert scan("srs", root)["notes"] == {} and set(rows_of(root)["hsi"]) == {"paths", "candidates", "source", "removed"}
