#!/usr/bin/env python3
"""Build the final SAD .docx from the rendered Markdown, without a company template (user decision 2026-12-19): the
layout of AU-QR-R&D-032 (page, fonts, heading sizes and spacing) is written down in docx_builder.py, the document gets
a generic cover, the document revision history and a table of contents. Diagrams must already be PNGs referenced
via ![](path) — run render_diagrams.py first.

Usage:
  python3 build_sad_docx.py <sad.rendered.md> --out <out.docx> [--img-base <dir>] \
      [--project <项目或文档主题>] [--version V0.1] [--date 2026-12-19] [--author <编制人>]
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
    ap.add_argument("--template", default=None, help=argparse.SUPPRESS)      # older callers: no longer used
    args = ap.parse_args()
    if args.template:
        print("提示：--template 已不再使用，按内置格式（AU-QR-R&D-032 的版式）生成", file=sys.stderr)
    out = build("sad", args.md, args.out, img_base=args.img_base, project=args.project, version=args.version,
                date=args.date, author=args.author)
    print(f"已生成：{out}")


if __name__ == "__main__":
    main()
