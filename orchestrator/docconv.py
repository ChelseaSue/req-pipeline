"""Word (.docx) -> Markdown for project documents (SRS / SAD).

The pipeline updates documents in Markdown (several rounds of small, reviewable diffs); a Word document given as
input is converted once, when the project is saved on the 项目信息 page, and the Markdown is committed to the
development branch. Pictures go to `<stem>_media/` next to the Markdown file. Tables that Markdown cannot express
(merged cells) stay as HTML tables, which the generators edit just as well.

Converter: pandoc when it is available (pypandoc_binary or pandoc on PATH; best fidelity), else the pure-Python
mammoth (docx -> HTML) + markdownify (HTML -> Markdown), which are small required dependencies.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath


class ConversionError(RuntimeError):
    pass


def md_path_for(docx_rel: str) -> str:
    """Repository-relative Markdown path for a Word document: same folder, same name, .md."""
    p = PurePosixPath(docx_rel or "")
    return str(p.with_suffix(".md")) if p.name else ""


def pandoc_path() -> str | None:
    try:
        import pypandoc
        return pypandoc.get_pandoc_path()
    except (ImportError, OSError):
        return shutil.which("pandoc")


def _header(source_name: str, tool: str) -> str:
    return (f"<!-- 由 Word 文档 {source_name} 转换而来（{time.strftime('%Y-%m-%d')}，{tool}）。"
            f"工作流之后只更新本 Markdown 文件。 -->\n\n")


def _join(md: PurePosixPath, rel: str) -> str:
    return rel if str(md.parent) in ("", ".") else f"{md.parent}/{rel}"


def _with_pandoc(exe: str, data: bytes, md: PurePosixPath, media_dir: str) -> tuple[str, dict[str, bytes]]:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "input.docx").write_bytes(data)
        p = subprocess.run([exe, "input.docx", "-f", "docx", "-t", "gfm", "--wrap=none",
                            f"--extract-media={media_dir}", "-o", "out.md"], cwd=tmp, capture_output=True)
        if p.returncode != 0:
            raise ConversionError(p.stderr.decode("utf-8", "replace").strip()[-500:])
        text = (Path(tmp) / "out.md").read_text(encoding="utf-8")
        media = {_join(md, f.relative_to(tmp).as_posix()): f.read_bytes()
                 for f in sorted((Path(tmp) / media_dir).rglob("*")) if f.is_file()}
    return text, media


def _with_mammoth(data: bytes, md: PurePosixPath, media_dir: str) -> tuple[str, dict[str, bytes]]:
    import mammoth
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    media: dict[str, bytes] = {}

    def save_image(image) -> dict[str, str]:
        ext = (image.content_type or "image/png").split("/")[-1].replace("jpeg", "jpg").replace("x-emf", "emf")
        rel = f"{media_dir}/image{len(media) + 1}.{ext}"
        with image.open() as f:
            media[_join(md, rel)] = f.read()
        return {"src": rel}

    result = mammoth.convert_to_html(io.BytesIO(data), convert_image=mammoth.images.img_element(save_image))
    soup = BeautifulSoup(result.value, "html.parser")
    kept: dict[str, str] = {}
    for i, table in enumerate(soup.find_all("table")):          # merged cells: Markdown tables cannot express them
        if table.find(attrs={"colspan": True}) or table.find(attrs={"rowspan": True}):
            token = f"KEEPHTMLTABLE{i}X"
            kept[token] = str(table)
            table.replace_with(soup.new_string(token))
    text = markdownify(str(soup), heading_style="ATX", bullets="-", escape_underscores=False)
    for token, html in kept.items():
        text = text.replace(token, "\n\n" + html + "\n\n")
    return text, media


def docx_to_md(data: bytes, md_rel: str, source_name: str) -> dict[str, bytes]:
    """Convert one .docx. Returns the files to commit: {md_rel: markdown, "<dir>/<stem>_media/...": picture}."""
    md = PurePosixPath(md_rel)
    media_dir = f"{md.stem}_media"
    exe = pandoc_path()
    try:
        if exe:
            text, media = _with_pandoc(exe, data, md, media_dir)
            tool = "pandoc"
        else:
            text, media = _with_mammoth(data, md, media_dir)
            tool = "mammoth"
    except ConversionError as e:
        raise ConversionError(f"Word 转 Markdown 失败（{source_name}）：{e}") from e
    except Exception as e:                                       # corrupt / not a .docx
        raise ConversionError(f"Word 转 Markdown 失败（{source_name}）：{type(e).__name__}: {e}") from e
    lines = []
    for line in text.strip().splitlines():
        line = line.rstrip()
        if line.startswith("#") and "**" in line:              # Word headings are often bold runs: "## **3.5 xx**"
            line = line.replace("**", "").rstrip()
        lines.append(line)
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return {md_rel: (_header(source_name, tool) + text + "\n").encode("utf-8"), **media}
