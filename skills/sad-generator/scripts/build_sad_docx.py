#!/usr/bin/env python3
"""Build the final SAD .docx from the rendered Markdown. With --template the document adapts to that template
(sad_spec.py): its chapters, titles and tables, its cover, revision pages, contents and styles; what was changed is
printed line by line, and a template that cannot be adapted to stops with exit code 3. Without one the built-in layout:
the layout of AU-QR-R&D-032 (page, fonts, heading sizes and spacing) is written down in docx_builder.py, the document gets
a generic cover, the document revision history and a table of contents. Diagrams must already be PNGs referenced
via ![](path) — run render_diagrams.py first.

Usage:
  python3 build_sad_docx.py <sad.rendered.md> --out <out.docx> [--img-base <dir>] \
      [--template <模板 .doc/.docx>] [--project <项目或文档主题>] [--version V0.1] [--date 2026-12-19] [--author <编制人>]
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from docx_builder import build  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("md")
    ap.add_argument("--out", required=True)
    ap.add_argument("--img-base", default=None, help="base dir for relative image paths (default: md's dir)")
    ap.add_argument("--project", default="", help="项目或文档主题，印在封面和页眉（默认取 Markdown 的文档标题）")
    ap.add_argument("--version", default="V0.1")
    ap.add_argument("--date", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--template", default=None,
                    help="软件架构设计规格说明书模板（.doc 或 .docx）：章节、标题、表头和版式都按它；不给时用内置版式")
    args = ap.parse_args()
    from sad_spec import SpecError, adapter
    from template_shell import ShellError
    notes: list[str] = []
    try:
        out = build("sad", args.md, args.out, img_base=args.img_base, project=args.project, version=args.version,
                    date=args.date, author=args.author, template=args.template, notes=notes,
                    adapter=adapter(args.template, os.path.join(os.path.dirname(os.path.abspath(args.out)), ".template"))
                    if args.template else None)
    except (ShellError, SpecError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(3)
    print(f"已生成：{out}")
    for x in notes:
        print(f"  - {x}")


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    main()
