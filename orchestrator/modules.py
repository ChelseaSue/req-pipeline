"""Map changed files to module names.

Rule: under each module root, every direct sub-folder is one module and its folder name is the
module name. Files directly inside a root (e.g. src/main.c) and files outside all roots belong to
no module. Deeper sub-folders (e.g. src/button/inc/button.h) still count for their module.
"""
from __future__ import annotations

from pathlib import PurePosixPath


def module_of(path: str, module_roots: list[str]) -> str | None:
    p = PurePosixPath(path.replace("\\", "/"))
    for root in sorted(module_roots, key=lambda r: -len(PurePosixPath(r).parts)):   # most specific root first
        r = PurePosixPath(root.replace("\\", "/").strip("/"))
        if p.parts[: len(r.parts)] == r.parts and len(p.parts) > len(r.parts) + 1:
            return p.parts[len(r.parts)]
    return None


def changed_modules(files: list[str], module_roots: list[str]) -> list[str]:
    """Sorted, de-duplicated module names touched by `files` (e.g. the output of git diff --name-only)."""
    return sorted({m for f in files if (m := module_of(f, module_roots))})
