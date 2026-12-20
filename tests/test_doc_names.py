"""Company templates are recognised by the document's name, not its form number (user decision 2026-12-20: the
numbers change between releases of the process documents and mean nothing to the reader). doc_names.py is shared
by srs-generator, sad-generator and swit and used by the workbench."""
import pytest

from orchestrator.config import CODE_ROOT
from orchestrator.design import doc_names

SKILLS = CODE_ROOT / "skills"
COPIES = ("srs-generator", "sad-generator", "swit")

# the file names of a typical process-document release: each template once, next to guides, process
# specifications, checklists, outlines and flow charts that are no templates
RELEASE = {
    "AU-QR-R&D-027-软件需求规格说明书模板-Software Requirements Specification template_V3.1.docx": "srs_form",
    "AU-QR-R&D-056-软件需求追溯矩阵Software Requirement Traceability Matrix.xlsx": "srs_trace",
    "AU-QR-R&D-230-软件需求分析报告-Software requirement Analysis Report_V3.0.doc": "",
    "AU-QW-R&D-21-软件需求分析指南-Software Requirements Analysis Guide_V3.0.doc": "",
    "AU-QW-R&D-34-软件需求分析流程规范-Software Requirements Analysis Procedure Specification_V4.0.doc": "",
    "AU-QR-R&D-032-软件架构设计规格说明书Software Architecture Design Specification_V2.1.doc": "sad_form",
    "AU-QR-R&D-044-软件架构设计追溯矩阵Software Architecture Design Traceability Matrix.xlsx": "sad_trace",
    "AU-QW-R&D-22-软件架构设计指南Software Architecture Design Guide_V3.0.doc": "",
    "~$AU-QR-R&D-032-软件架构设计规格说明书Software Architecture Design Specification_V2.1.doc": "",
    "AU-QR-R&D-037-软件详细设计规格说明书Software Detailed Design Specification V1.4.doc": "swdd_form",
    "AU-QR-R&D-039-评审检查单-软件详细设计规格说明书-Review Checklist - Detailed Software Design Specification-V1.0.xlsx": "",
    "AU-QR-R&D-042-软件详细设计追溯矩阵Software Detailed Design Traceability Matrix.xlsx": "swdd_trace",
    "AU-QR-R&D-038-软件单元测试追溯矩阵Software Unit Test Traceability Matrix.xlsx": "ut_trace",
    "AU-QR-R&D-046-软件单元测试用例模板Software_Unit_Test_Case_Template_V1.0.xls": "ut_cases",
    "AU-QR-R&D-048-软件单元测试报告Software_Unit_Test_Report_V1.0.xlsx": "ut_report",
    "AU-QR-R&D-231-软件单元验证策略Software Unit Validation Strategy_V1.3.doc": "ut_strategy",
    "AU-QW-R&D-39-软件单元测试流程规范Software Unit Test Process Specification_V1.3.doc": "",
    "AU-QW-R&D-55-软件单元验证指南Software Unit Validation Guide_V1.1.doc": "",
    "SWE.4-T06-软件单元测试大纲Outline of software unit testing.xlsx": "",
    "AU-QR-R&D-022-软件集成测试追溯矩阵Software Integration Test Traceability Matrix.xlsx": "it_trace",
    "AU-QR-R&D-050-软件集成和集成测试策略模版Software integration and integration testing strategies template-V1.3.doc":
        "it_strategy",
    "AU-QR-R&D-052-软件集成测试用例Software Integration Test Cases-V1.3.xls": "it_cases",
    "AU-QR-R&D-235-软件集成记录Software Integration Records-V1.2.xlsx": "it_integration_record",
    "AU-QR-R&D-236-软件集成测试记录Software Integration Test Records-V1.2.xlsx": "it_record",
    "AU-QR-R&D-237-软件集成回归测试记录Software Integration Regression Test Records-V1.2.xlsx": "it_regression",
    "AU-QR-R&D-238-软件集成测试报告Software Integration Test Report-V1.2.xlsx": "it_report",
    "AU-QW-R&D-40-软件集成和集成测试过程规范Software Integration and Integration Testing Process Specification-V1.2.doc": "",
    "AU-QW-R&D-56-软件集成测试指南Software integration test Guide-V1.0.doc": "it_guide",
    "AU-QR-R&D-240-软件合格性回归测试记录Software Qualification Regression Test Record-V1.4.xlsx": "",
}


def test_the_copies_are_identical():
    texts = {s: (SKILLS / s / "scripts" / "doc_names.py").read_bytes() for s in COPIES}
    assert len(set(texts.values())) == 1, "doc_names.py differs between the skills: copy one over the others"


def test_a_release_of_the_process_documents_is_told_apart():
    dn = doc_names()
    assert {n: dn.kind_of(n) for n in RELEASE} == RELEASE


@pytest.mark.parametrize("name,kind", [
    ("AU-QR-R&D-127-软件需求规格说明书模板_V4.0.docx", "srs_form"),       # renumbered: still found
    ("软件架构设计规格说明书.doc", "sad_form"),                              # no number at all
    ("Software Detailed Design Specification.docx", "swdd_form"),            # English name only
    ("QR-999 Software Integration Test Records.xlsx", "it_record"),
    ("软件需求规格说明书模板.pdf", ""),                                       # not a template's file type
])
def test_numbers_do_not_matter(name, kind):
    assert doc_names().kind_of(name) == kind


def test_find_lists_every_file_of_a_kind_for_a_person_to_choose(tmp_path):
    for n in ("软件集成测试报告-V1.2.xlsx", "old/软件集成测试报告-V1.1.xlsx", "软件集成测试指南.doc"):
        (tmp_path / n).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / n).write_bytes(b"x")
    found = doc_names().find([tmp_path], ("it_report", "it_guide", "it_cases"))
    assert len(found["it_report"]) == 2 and len(found["it_guide"]) == 1 and found["it_cases"] == []
