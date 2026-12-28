#!/usr/bin/env python3
"""Build the final SRS .docx from the rendered Markdown. With a template the document is written into it: its cover,
revision pages, contents, styles, chapter titles and tables (the template's tables are copied and filled); a draft in
another structure is adapted to the template first (template_spec.py), and only a template that cannot be adapted to
stops with exit code 3 and says why. Without a template: the skill's default structure in the built-in layout
(page, fonts, heading sizes and spacing are written down in docx_builder.py), the document gets
a generic cover, the document revision history and a table of contents. Diagrams must already be PNGs referenced
via ![](path) — run render_diagrams.py first.

Usage:
  python3 build_srs_docx.py <srs.rendered.md> --out <out.docx> [--img-base <dir>] \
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
                    help="用户模板（.doc 或 .docx）：章节、标题、表格都按它；不给时用默认结构和内置版式")
    args = ap.parse_args()
    from template_shell import ShellError
    from template_spec import SpecError, adapter
    notes: list[str] = []
    try:
        out = build("srs", args.md, args.out, img_base=args.img_base, project=args.project, version=args.version,
                    date=args.date, author=args.author, template=args.template,
                    adapter=adapter(args.template, os.path.join(os.path.dirname(os.path.abspath(args.out)), ".template")),
                    notes=notes)
    except (ShellError, SpecError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(3)
    print(f"已生成：{out}")
    for n in notes:
        print(f"  - {n}")


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    main()
