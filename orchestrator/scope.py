"""Judge unit verification on the code this item changed, not on the whole module.

A bug fix that touches a few functions of a 40-file module can never bring the whole module to 100 % coverage,
and the module's old MISRA violations or over-complex functions are not this item's to fix. So the gate takes the
lines the item added or modified (git diff from the merge base) and judges only those:

- coverage: of the executable lines among them, the share executed (and the same for branches on those lines);
  a changed source file with no coverage data at all is a gap too;
- MISRA mandatory: findings located on those lines;
- cyclomatic complexity: units named in the diff.

Everything outside is reported as the module's baseline, never as a failure.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

SOURCE_EXT = (".c", ".cc", ".cpp", ".cxx")


def parse_ranges(text: Any) -> set[int]:
    """'3,7-9' -> {3, 7, 8, 9}."""
    nums: set[int] = set()
    for part in str(text or "").split(","):
        a, _, b = part.strip().partition("-")
        if a.strip().isdigit():
            nums.update(range(int(a), int(b if b.strip().isdigit() else a) + 1))
    return nums


def _norm(path: Any, wt: Path) -> str:
    p = str(path or "").replace("\\", "/")
    if re.match(r"^[A-Za-z]:/|^/", p):
        try:
            p = Path(p).resolve().relative_to(wt.resolve()).as_posix()
        except (ValueError, OSError):
            pass
    parts = [x for x in PurePosixPath(p).parts if x not in (".", "..")]
    return "/".join(parts).lower()


def match(path: Any, changed: dict[str, set[int]], wt: Path) -> str | None:
    """The changed file this report path refers to (reports may use other roots or absolute paths)."""
    p = _norm(path, wt)
    if not p:
        return None
    for k in changed:
        kl = k.lower()
        if p == kl or p.endswith("/" + kl) or kl.endswith("/" + p):
            return k
    return None


def coverage(cov: dict[str, Any], changed: dict[str, set[int]], wt: Path) -> dict[str, Any]:
    """Coverage of the changed lines, from coverage.json's per-file data."""
    r: dict[str, Any] = {"lines_total": 0, "lines_covered": 0, "uncovered": {}, "branches_total": 0,
                         "branches_covered": 0, "partial_branches": {}, "no_data": [],
                         "line_detail": True, "branch_detail": True}
    seen = set()
    for f in cov.get("coverage_files") or []:
        k = match(f.get("file"), changed, wt)
        if k is None:
            continue
        seen.add(k)
        lines = changed[k]
        missed = parse_ranges(f.get("uncovered_lines")) & lines
        if "covered_lines" in f:
            hit = parse_ranges(f["covered_lines"]) & lines
            r["lines_covered"] += len(hit)
            r["lines_total"] += len(hit) + len(missed)
        else:
            r["line_detail"] = False
            r["lines_total"] += len(missed)
        if missed:
            r["uncovered"][k] = sorted(missed)
        if "branch_lines" in f:
            for ln, (got, total) in (f["branch_lines"] or {}).items():
                if int(ln) in lines:
                    r["branches_total"] += total
                    r["branches_covered"] += got
                    if got < total:
                        r["partial_branches"].setdefault(k, []).append(int(ln))
        else:
            r["branch_detail"] = False
    r["no_data"] = sorted(k for k, lines in changed.items()
                          if lines and k.lower().endswith(SOURCE_EXT) and k not in seen)
    return r


def misra(static: dict[str, Any], changed: dict[str, set[int]], wt: Path) -> tuple[list[str], int] | None:
    """(mandatory findings on changed lines, mandatory findings elsewhere); None without per-finding data."""
    findings = static.get("findings")
    if not isinstance(findings, list):
        return None
    mine, baseline = [], 0
    for f in findings:
        if f.get("misra_level") != "mandatory":
            continue
        k = match(f.get("file"), changed, wt)
        try:
            ln = int(f.get("line"))
        except (TypeError, ValueError):
            ln = None
        if k is not None and ln in changed[k]:
            mine.append(f"{k}:{ln} {f.get('rule', '')}".strip())
        else:
            baseline += 1
    return mine, baseline


def ccn(static: dict[str, Any], diff_text: str) -> tuple[list[str], list[str]] | None:
    """(over-limit units the diff touches, over-limit units it does not); None without per-unit data."""
    rows = static.get("cyclomatic_rows")
    if not isinstance(rows, list):
        return None
    touched: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("@@", "+", "-")):
            touched.update(re.findall(r"[A-Za-z_]\w*", line))
    over = [r for r in rows if not r.get("ok", True)]
    fmt = lambda r: f"{r.get('unit')}（{r.get('ccn')}）"
    return [fmt(r) for r in over if r.get("unit") in touched], [fmt(r) for r in over if r.get("unit") not in touched]


def module_diff(changed: dict[str, set[int]], diff_text: str, path: str) -> tuple[dict[str, set[int]], str]:
    """The part of the item's diff under one module's source path."""
    prefix = path.rstrip("/") + "/"
    files = {k: v for k, v in changed.items() if k.startswith(prefix)}
    chunks, keep = [], False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            keep = f" b/{prefix}" in line
        if keep:
            chunks.append(line)
    return files, "\n".join(chunks)


def ranges_text(nums: list[int]) -> str:
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ",".join(out)
