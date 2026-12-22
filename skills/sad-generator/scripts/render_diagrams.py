#!/usr/bin/env python3
"""Render the diagrams referenced by a Markdown SRS into PNGs, and emit a "rendered" Markdown
where each diagram fence is replaced by an image link — so the docx builder only deals with images.

Handles:
  * ```mermaid  fenced blocks   -> mmdc
  * ```plantuml fenced blocks   -> plantuml  (also accepts blocks starting with @startuml)
  * a .vsdx file (Visio)        -> soffice --convert-to pdf then pdftoppm (page 1 by default)

Usage:
  python3 render_diagrams.py <srs.md> --outdir <imgdir> [--rendered-md <out.md>]
  python3 render_diagrams.py --vsdx <file.vsdx> --outdir <imgdir> [--page N]

Requires: mmdc, plantuml, soffice/libreoffice, pdftoppm (poppler) for vsdx. Each is only needed if
the corresponding input is present; missing tools are reported but don't abort the others.
"""
import argparse
import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys


def resolve_tool(name):
    # WSL inherits Windows PATH, including extensionless npm shell wrappers.
    path = os.get_exec_path()
    if sys.platform == "linux" and "microsoft" in os.uname().release.lower():
        path = [d for d in path if not re.match(r"^/mnt/[a-zA-Z]/", d)]
    return shutil.which(name, path=os.pathsep.join(path))


def plantuml_cmd():
    java = resolve_tool("java")
    jar = os.environ.get("PLANTUML_JAR")
    if java and jar and Path(jar).is_file():
        return [java, "-jar", jar]
    launcher = resolve_tool("plantuml")
    if launcher:
        return [launcher]
    if java:
        # Some Windows installations put the jar itself on PATH.
        for entry in os.get_exec_path() if os.name == "nt" else []:
            p = Path(entry.strip('"'))
            if p.match("plantuml*.jar") and p.is_file():
                return [java, "-jar", str(p)]
        local = Path.home() / ".local" / "share" / "plantuml"
        for p in sorted(local.glob("plantuml*.jar")):
            if p.is_file():
                return [java, "-jar", str(p)]
    return []


def sh(cmd):
    """Run a tool, resolving argv[0] to its full path first.

    On Windows these renderers are almost always .cmd/.bat wrappers (plantuml wraps a .jar, mmdc
    wraps a node script). Python 3.13 no longer executes those by bare name, so `have()` would say
    the tool exists while `sh()` died with WinError 2. Resolving through which() first keeps the
    two consistent on every platform.
    """
    cmd = list(cmd)
    resolved = resolve_tool(cmd[0])
    if resolved:
        cmd[0] = resolved
    # Decode as UTF-8 with replacement: these tools emit UTF-8 diagnostics, while text=True would
    # otherwise decode with the system locale (GBK on Chinese Windows) and blow up — or leave
    # stderr as None — right where we need the error message most.
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def have(tool):
    return resolve_tool(tool) is not None


def render_mermaid(code, out_png):
    if not have("mmdc"):
        print("WARN: mmdc 不可用，跳过一个 mermaid 图", file=sys.stderr)
        return False
    src = out_png.replace(".png", ".mmd")
    with open(src, "w", encoding="utf-8") as f:
        f.write(code)
    # white background, scale up for crisper embed
    r = sh(["mmdc", "-i", src, "-o", out_png, "-b", "white", "-s", "2"])
    if r.returncode != 0:
        print(f"WARN mermaid 渲染失败 ({os.path.basename(src)}): "
              f"{((r.stderr or '') + (r.stdout or ''))[:400]}", file=sys.stderr)
        return False
    return os.path.exists(out_png)


def render_plantuml(code, out_png):
    cmd = plantuml_cmd()
    if not cmd:
        print("WARN: 请安装 plantuml 或配置 Java 和 PLANTUML_JAR，跳过一个 plantuml 图", file=sys.stderr)
        return False
    if "@startuml" not in code:
        code = "@startuml\n" + code + "\n@enduml\n"
    src = out_png.replace(".png", ".puml")
    with open(src, "w", encoding="utf-8") as f:
        f.write(code)
    # -charset: Java before 18 reads the .puml in the system code page (GBK on Chinese Windows) and every
    # Chinese label came out garbled (demo-fw run, 2026-12-20)
    r = sh(cmd + ["-charset", "UTF-8", "-tpng", src])  # writes <src without ext>.png next to src
    produced = src.replace(".puml", ".png")
    if r.returncode != 0 or not os.path.exists(produced):
        print(f"WARN plantuml 渲染失败 ({os.path.basename(src)}): "
              f"{((r.stderr or '') + (r.stdout or ''))[:400]}", file=sys.stderr)
        return False
    if produced != out_png:
        shutil.move(produced, out_png)
    return True


def render_vsdx(vsdx, out_png, page=1):
    if not (have("soffice") or have("libreoffice")):
        print("WARN: soffice 不可用，无法转 vsdx", file=sys.stderr)
        return False
    soffice = "soffice" if have("soffice") else "libreoffice"
    outdir = os.path.dirname(out_png) or "."
    r = sh([soffice, "--headless", "--convert-to", "pdf", "--outdir", outdir, vsdx])
    pdf = os.path.join(outdir, os.path.splitext(os.path.basename(vsdx))[0] + ".pdf")
    if r.returncode != 0 or not os.path.exists(pdf):
        print(f"WARN vsdx->pdf 失败: {r.stderr[:300]}", file=sys.stderr)
        return False
    if not have("pdftoppm"):
        print(f"NOTE: 已生成 PDF {pdf}；缺 pdftoppm 无法转 PNG，可手动转或直接引用 PDF", file=sys.stderr)
        return False
    prefix = out_png.replace(".png", "")
    sh(["pdftoppm", "-png", "-r", "150", "-f", str(page), "-l", str(page), pdf, prefix])
    # pdftoppm names like prefix-1.png / prefix-01.png
    for cand in (f"{prefix}-{page}.png", f"{prefix}-0{page}.png", f"{prefix}-{page:02d}.png"):
        if os.path.exists(cand):
            shutil.move(cand, out_png)
            return True
    return False


FENCE_RE = re.compile(r"```(mermaid|plantuml)\s*\n(.*?)```", re.DOTALL)


def process_markdown(md_path, outdir, rendered_md):
    os.makedirs(outdir, exist_ok=True)
    with open(md_path, encoding="utf-8") as f:
        text = f.read()

    counter = {"n": 0, "ok": 0}

    def repl(m):
        kind, code = m.group(1), m.group(2)
        counter["n"] += 1
        h = hashlib.md5(code.encode()).hexdigest()[:8]
        png = os.path.join(outdir, f"diagram_{counter['n']:02d}_{h}.png")
        ok = render_mermaid(code, png) if kind == "mermaid" else render_plantuml(code, png)
        if ok:
            counter["ok"] += 1
            rel = os.path.relpath(png, os.path.dirname(os.path.abspath(rendered_md)) or ".")
            return f"![diagram_{counter['n']:02d}]({Path(rel).as_posix()})\n"
        return m.group(0)  # leave the fence in place on failure

    new_text = FENCE_RE.sub(repl, text)
    with open(rendered_md, "w", encoding="utf-8") as f:
        f.write(new_text)
    print(f"成功渲染 {counter['ok']}/{counter['n']} 个图 → {outdir}")
    print(f"已生成 Markdown：{rendered_md}")
    if counter["ok"] < counter["n"]:
        # 失败的图仍以代码块留在 Markdown 里；返回非零，调用方（工作台、Agent）不能把它当成已嵌图
        print(f"ERROR: {counter['n'] - counter['ok']} 个图未渲染，见上方 WARN", file=sys.stderr)
    return counter["ok"] == counter["n"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("md", nargs="?", help="SRS markdown file")
    ap.add_argument("--outdir", required=True, help="directory for rendered PNGs")
    ap.add_argument("--rendered-md", help="output markdown path (default: <md>.rendered.md)")
    ap.add_argument("--vsdx", help="convert a single vsdx to PNG and exit")
    ap.add_argument("--page", type=int, default=1, help="vsdx page to export")
    args = ap.parse_args()

    if args.vsdx:
        os.makedirs(args.outdir, exist_ok=True)
        out = os.path.join(args.outdir, os.path.splitext(os.path.basename(args.vsdx))[0] + ".png")
        ok = render_vsdx(args.vsdx, out, args.page)
        print(out if ok else "vsdx 转换未完成（见上方 WARN）")
        sys.exit(0 if ok else 1)

    if not args.md:
        ap.error("需要 <md> 或 --vsdx")
    rendered = args.rendered_md or (os.path.splitext(args.md)[0] + ".rendered.md")
    sys.exit(0 if process_markdown(args.md, args.outdir, rendered) else 1)


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):      # Chinese output read through a pipe (an agent, the workbench)
        try:                                      # is UTF-8, not the console code page (GBK on Chinese Windows)
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    main()
