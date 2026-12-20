#!/usr/bin/env python3
"""Item IDs by the company's configuration management guide (user decision 2026-12-20), for requirements and
work products that no requirement-management tool numbers:

    <product abbreviation>-<process area>-<platform/customer + project>-<requirement name>-<5-digit number>
    e.g. HODM-SWRD-GEN-DEMOFW-BTN-00001

- process area: SWRD (software requirements), SWAD (architecture), SWDD (detailed design), SWUT (unit test),
  SWIT (integration test);
- requirement name: the functional module (SRS) / component (SAD, integration test; SYS for items that belong to
  no single component) / module (SWDD, unit test); upper case, letters, digits and underscores;
- the number counts per requirement name from 00001; numbers once published are frozen and never reused;
- no FR / NFR segment. Existing documents keep the IDs they have.

The product abbreviation and the project segment are set per project (the workbench's 项目信息).

Shared by sad-generator, swit and the workbench; the copies must stay identical (a test checks it).

    python item_ids.py check <product> <project>        # problems with the two settings, as JSON
"""
from __future__ import annotations

import json
import re
import sys

AREAS = {"SWRD": "软件需求", "SWAD": "软件架构", "SWDD": "软件详细设计", "SWUT": "软件单元测试", "SWIT": "软件集成测试"}
PRODUCT_RE = re.compile(r"^[A-Z][A-Z0-9]*$")
PROJECT_RE = re.compile(r"^[A-Z0-9][A-Z0-9.]*(?:-[A-Z0-9][A-Z0-9.]*)*$")
NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]*$")
SYS = "SYS"
# IDs a SAD written before this scheme may carry (sad-generator numbered C-XXX / IF- / DB- / RC- / PR-):
# still read and checked for duplicates, never generated for a new document
LEGACY_SWAD = r"(?<![A-Za-z0-9_.\-])(?:C-[A-Z][A-Z0-9_]*(?:-[A-Z0-9_]+)*|(?:IF|DB|RC|PR)-\d{3,5})(?![A-Za-z0-9_.\-])"


def problems(product: str, project: str) -> list[str]:
    """What keeps the two per-project settings from building IDs ("" lists nothing)."""
    out = []
    if not PRODUCT_RE.match(product or ""):
        out.append("产品英文名缩写要用大写字母和数字，以字母开头（如 HODM）")
    if not PROJECT_RE.match(project or ""):
        out.append("平台/客户+项目名称要用大写字母、数字、点，段之间用连字符，不能有空格（如 GEN-PLATA1.0、CLIENT-PROJECT）")
    return out


def name_of(text: str) -> str:
    """A requirement-name segment from a module / component name: upper case, other characters -> underscore."""
    s = re.sub(r"[^A-Za-z0-9_]+", "_", (text or "").strip()).strip("_").upper()
    return s or SYS


def prefix(product: str, area: str, project: str, name: str) -> str:
    """Everything before the number: HODM-SWRD-GEN-DEMOFW-BTN-"""
    return f"{product}-{area}-{project}-{name_of(name)}-"


def make(product: str, area: str, project: str, name: str, n: int) -> str:
    return f"{prefix(product, area, project, name)}{n:05d}"


def pattern(area: str | None = None) -> str:
    """A regex (no anchors) matching an ID of this scheme, of one process area or any."""
    areas = area or "|".join(AREAS)
    return (r"(?<![A-Za-z0-9_.\-])[A-Z][A-Z0-9]*-(?:" + areas + r")-[A-Z0-9][A-Z0-9.]*(?:-[A-Z0-9][A-Z0-9.]*)*?"
            r"-[A-Z0-9][A-Z0-9_]*-\d{5}(?![A-Za-z0-9_.\-])")


def parts(item_id: str) -> dict | None:
    """{product, area, project, name, number} of an ID, None when it is not one of this scheme."""
    m = re.fullmatch(r"([A-Z][A-Z0-9]*)-(" + "|".join(AREAS) + r")-(.+)-([A-Z0-9][A-Z0-9_]*)-(\d{5})", item_id or "")
    if not m or not PROJECT_RE.match(m.group(3)):
        return None
    return {"product": m.group(1), "area": m.group(2), "project": m.group(3), "name": m.group(4),
            "number": int(m.group(5))}


def next_number(existing, product: str, area: str, project: str, name: str) -> int:
    """The next free number under this requirement name (numbers are never reused)."""
    pre = prefix(product, area, project, name)
    used = [int(i[len(pre):]) for i in existing if i.startswith(pre) and i[len(pre):].isdigit()]
    return max(used, default=0) + 1


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "check":
        p = problems(sys.argv[2], sys.argv[3])
        print(json.dumps({"ok": not p, "problems": p,
                          "example": make(sys.argv[2], "SWRD", sys.argv[3], "BTN", 1) if not p else ""},
                         ensure_ascii=False))
        return 0 if not p else 3
    print(__doc__)
    return 2


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
