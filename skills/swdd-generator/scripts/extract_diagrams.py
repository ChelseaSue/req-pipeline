#!/usr/bin/env python3
"""Extract Mermaid/PlantUML diagrams from SWDD markdown and render image assets.

Usage:
  python extract_diagrams.py --swdd-root ./swdd --module ABBSM
  python extract_diagrams.py --swdd-root ./swdd              # all modules
  python extract_diagrams.py --swdd-root ./swdd --extract-only  # no rendering
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path

import cairosvg
from PIL import Image


IS_WINDOWS = os.name == "nt"


class ToolMissingError(RuntimeError):
    """A renderer is not installed, with the platform-specific fix in the message."""


def resolve_exe(name: str) -> str | None:
    """Absolute path of a CLI tool, or None.

    `shutil.which` already applies PATHEXT on Windows, but only when the name
    has no extension of its own and only for the extensions listed there; the
    npm shims (`npx.cmd`, `mmdc.cmd`) are therefore tried explicitly so that a
    bare "npx" cannot raise WinError 2 while the tool works in the terminal.
    On POSIX the extra candidates simply never match.
    """
    suffixes = ("", ".cmd", ".exe", ".bat", ".ps1") if IS_WINDOWS else ("",)
    for suffix in suffixes:
        found = shutil.which(name + suffix)
        if found:
            return found
    return None


def find_chrome() -> str | None:
    """Chrome/Chromium for Puppeteer, searched the way each platform installs it."""
    env = os.environ.get("PUPPETEER_EXECUTABLE_PATH")
    if env and Path(env).exists():
        return env

    for name in ("chrome-headless-shell", "google-chrome", "chromium",
                 "chromium-browser", "chrome", "msedge"):
        found = resolve_exe(name)
        if found:
            return found

    # Puppeteer's own download cache lives in the same place on both platforms.
    roots: list[Path] = [Path.home() / ".cache" / "puppeteer"]
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", "")
        program_files_x86 = os.environ.get("ProgramFiles(x86)", "")
        for base in (local, program_files, program_files_x86):
            if base:
                roots.append(Path(base) / "Google" / "Chrome" / "Application")
                roots.append(Path(base) / "Microsoft" / "Edge" / "Application")
        names = ("chrome-headless-shell.exe", "chrome.exe", "msedge.exe")
    else:
        roots += [Path("/usr/bin"), Path("/usr/local/bin"), Path("/snap/bin"),
                  Path("/opt/google/chrome")]
        names = ("chrome-headless-shell", "google-chrome", "chromium",
                 "chromium-browser")

    for root in roots:
        if not root.is_dir():
            continue
        for name in names:
            direct = root / name
            if direct.is_file():
                return str(direct)
        for name in names:
            found = next((p for p in root.rglob(name) if p.is_file()), None)
            if found:
                return str(found)
    return None


def mermaid_cmd() -> list[str]:
    """Command that runs mermaid-cli, preferring a global install over a fetch."""
    mmdc = resolve_exe("mmdc")
    if mmdc:
        return [mmdc]
    npx = resolve_exe("npx")
    if npx:
        return [npx, "-y", "@mermaid-js/mermaid-cli"]
    raise ToolMissingError(
        "mermaid-cli not found. Install it, then re-run:\n"
        "  npm install -g @mermaid-js/mermaid-cli\n"
        "Windows: the npm global bin (%APPDATA%\\npm) must be on PATH.\n"
        "Linux:   ~/.npm-global/bin or /usr/local/bin must be on PATH."
    )


def _plantuml_jar_candidates() -> list[Path]:
    """Conventional PlantUML jar locations, per platform."""
    roots: list[Path] = [Path.home() / "plantuml", Path.home() / ".local" / "share" / "plantuml"]
    if IS_WINDOWS:
        for base in (os.environ.get("ProgramFiles", ""),
                     os.environ.get("LOCALAPPDATA", "")):
            if base:
                roots.append(Path(base) / "plantuml")
        roots.append(Path("C:/tools/plantuml"))
    else:
        roots += [Path("/usr/share/plantuml"), Path("/usr/local/share/plantuml"),
                  Path("/opt/plantuml")]
    found: list[Path] = []
    for root in roots:
        if root.is_dir():
            found.extend(sorted(root.glob("plantuml*.jar")))
    return found


def find_plantuml_cmd() -> list[str]:
    """Build the PlantUML command.

    Priority: PLANTUML_JAR -> a `plantuml` launcher on PATH (the usual shape of
    the Linux distro package) -> a jar in a conventional directory.  Failure
    raises instead of returning a command that cannot run, so the caller
    reports what to install rather than an opaque "file not found".
    """
    jar = os.environ.get("PLANTUML_JAR")
    if jar and Path(jar).exists():
        java = resolve_exe("java")
        if not java:
            raise ToolMissingError(
                "PLANTUML_JAR is set but no `java` was found on PATH. "
                "Install a JRE 11+ and make sure `java` is callable."
            )
        return [java, "-jar", jar]

    launcher = resolve_exe("plantuml")
    if launcher:
        return [launcher]

    java = resolve_exe("java")
    for candidate in _plantuml_jar_candidates():
        if java:
            return [java, "-jar", str(candidate)]

    raise ToolMissingError(
        "PlantUML not found. Point PLANTUML_JAR at the jar, or install a launcher:\n"
        "  Windows : setx PLANTUML_JAR C:\\tools\\plantuml\\plantuml.jar\n"
        "  Linux   : sudo apt install plantuml\n"
        "            (or export PLANTUML_JAR=/usr/share/plantuml/plantuml.jar)"
    )


def check_tools() -> int:
    """Report whether every renderer this script needs is callable.

    Exists because the manual verification commands differ per platform; this
    runs the same probes the renderers will run, so a green report here means
    the rendering step will not fail later.
    """
    print(f"platform: {'Windows' if IS_WINDOWS else os.uname().sysname if hasattr(os, 'uname') else 'POSIX'}")
    failures = 0

    try:
        print(f"  mermaid-cli : {' '.join(mermaid_cmd())}")
    except ToolMissingError as exc:
        failures += 1
        print(f"  mermaid-cli : MISSING\n{exc}")

    chrome = find_chrome()
    if chrome:
        print(f"  chrome      : {chrome}")
    else:
        print("  chrome      : not found (mermaid-cli will try its bundled browser; "
              "set PUPPETEER_EXECUTABLE_PATH if rendering fails)")

    try:
        print(f"  plantuml    : {' '.join(find_plantuml_cmd())}")
    except ToolMissingError as exc:
        failures += 1
        print(f"  plantuml    : MISSING\n{exc}")

    try:
        import cairosvg as _cairosvg          # noqa: F401
        from PIL import Image as _Image       # noqa: F401
        print("  python pkgs : cairosvg, Pillow OK")
    except ImportError as exc:
        failures += 1
        print(f"  python pkgs : MISSING ({exc}); pip install cairosvg Pillow")

    print("all renderers available" if failures == 0
          else f"{failures} tool(s) missing - rendering will be skipped for them")
    return 1 if failures else 0


def module_name_from_md(md_path: Path) -> str:
    """Extract module name from SWDD markdown filename.

    Works with any project prefix:
      BBS_K311_APP_ABBSM_Software_... -> ABBSM
      XXX_YYY_DMCU_Software_...       -> DMCU
    """
    name = md_path.stem
    # Remove _Software_Detailed_Design_Document_EN suffix
    name = re.sub(r"_Software_Detailed_Design_Document_EN$", "", name)
    # Take the last segment before _Software (which is the module name)
    # Module names are typically all-uppercase: ABBSM, DMCU, HADC, MC363X
    parts = name.split("_")
    # Walk backwards to find the module name (uppercase segment)
    for i in range(len(parts) - 1, -1, -1):
        if re.match(r'^[A-Z][A-Z0-9]+$', parts[i]):
            # Check if next part (if exists) is also uppercase - could be multi-part like MC363X
            return parts[i]
    # Fallback: use parent directory name
    return md_path.parent.name


def extract_blocks(md_path: Path) -> list[tuple[str, str, str]]:
    """Extract mermaid/plantuml code blocks from markdown.

    Returns list of (lang, diagram_name, code) tuples.
    """
    lines = md_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    blocks: list[tuple[str, str, str]] = []
    module = module_name_from_md(md_path)
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line not in {"```mermaid", "```plantuml"}:
            i += 1
            continue
        lang = "mermaid" if line == "```mermaid" else "plantuml"
        i += 1
        buf: list[str] = []
        while i < len(lines) and lines[i].strip() != "```":
            buf.append(lines[i])
            i += 1
        code = "\n".join(buf).rstrip() + "\n"
        if lang == "plantuml":
            code = normalize_plantuml_code(code)
        diagram_name = None
        search_end = min(len(lines), i + 60)
        for j in range(i + 1, search_end):
            fig = re.search(r"\*\*Figure\s+[\d.-]+:\s*([A-Za-z_]\w*)\s+Flowchart\*\*", lines[j])
            if fig and lang == "mermaid":
                diagram_name = f"{fig.group(1)}_Flowchart"
                break
            if "Static Diagram" in lines[j] and lang == "mermaid":
                diagram_name = f"{module}_Static_Diagram"
                break
            if "Dynamic Behavior" in lines[j] and lang == "plantuml":
                diagram_name = f"{module}_Dynamic_Behavior"
                break
        if not diagram_name and lang == "mermaid":
            for j in range(max(0, i - 30), i):
                if "2.4.1" in lines[j]:
                    diagram_name = f"{module}_Static_Diagram"
                    break
        if not diagram_name and lang == "plantuml":
            diagram_name = f"{module}_Dynamic_Behavior"
        if diagram_name:
            blocks.append((lang, diagram_name, code))
        i += 1
    return blocks


def normalize_plantuml_code(code: str) -> str:
    """Ensure dynamic PlantUML diagrams keep alt/opt/group backgrounds transparent."""
    required = [
        'skinparam SequenceGroupBodyBackgroundColor transparent',
        'skinparam SequenceGroupBackgroundColor transparent',
    ]
    lines = code.splitlines()
    if not lines:
        return code

    missing = [line for line in required if line not in lines]
    if not missing:
        return code if code.endswith("\n") else code + "\n"

    insert_at = None
    for idx, line in enumerate(lines):
        if line.startswith('skinparam roundcorner '):
            insert_at = idx + 1
            break
    if insert_at is None:
        for idx, line in enumerate(lines):
            if line.strip() == '@startuml':
                insert_at = idx + 1
                break
    if insert_at is None:
        insert_at = 0

    lines[insert_at:insert_at] = missing
    return "\n".join(lines).rstrip() + "\n"


def render_mermaid(mmd_file: Path, png_file: Path) -> None:
    """Render a Mermaid diagram to PNG using mermaid-cli."""
    env = os.environ.copy()
    chrome = find_chrome()
    if chrome:
        env["PUPPETEER_EXECUTABLE_PATH"] = chrome
    subprocess.run(
        mermaid_cmd() + ["-i", str(mmd_file), "-o", str(png_file), "-w", "4000", "-s", "2"],
        check=True,
        text=True,
        capture_output=True,
        timeout=180,
        env=env,
    )


def render_plantuml(puml_file: Path, png_file: Path) -> None:
    """Render a PlantUML diagram via SVG to avoid large PNG truncation."""
    cmd = find_plantuml_cmd()
    env = os.environ.copy()
    java_opts = env.get("JAVA_TOOL_OPTIONS", "").strip()
    headless_opt = "-Djava.awt.headless=true"
    if headless_opt not in java_opts.split():
        env["JAVA_TOOL_OPTIONS"] = f"{java_opts} {headless_opt}".strip()

    svg_file = puml_file.with_suffix(".svg")
    subprocess.run(
        cmd + ["-tsvg", str(puml_file)],
        check=True,
        text=True,
        capture_output=True,
        timeout=180,
        env=env,
    )
    if not svg_file.exists():
        raise FileNotFoundError(f"PlantUML SVG output missing: {svg_file}")

    cairosvg.svg2png(url=str(svg_file), write_to=str(png_file))

    with Image.open(png_file) as img:
        if img.mode == "RGBA":
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            background.save(png_file)


_REPORTED: set[str] = set()


def process_md(md_path: Path, render: bool = True) -> list[Path]:
    """Process a single SWDD markdown file: extract diagrams and optionally render."""
    img_dir = md_path.parent / "img"
    img_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []
    blocks = extract_blocks(md_path)
    expected_names = {diagram_name for _, diagram_name, _ in blocks}

    # Remove stale artifacts that no longer exist in the current markdown
    for existing in img_dir.iterdir():
        if existing.suffix not in {".mmd", ".puml", ".png"}:
            continue
        stem = existing.stem
        if stem not in expected_names:
            existing.unlink()

    for lang, diagram_name, code in blocks:
        ext = ".mmd" if lang == "mermaid" else ".puml"
        source_file = img_dir / f"{diagram_name}{ext}"
        png_file = img_dir / f"{diagram_name}.png"
        source_file.write_text(code, encoding="utf-8")
        if render:
            try:
                if lang == "mermaid":
                    render_mermaid(source_file, png_file)
                else:
                    render_plantuml(source_file, png_file)
            except ToolMissingError as exc:
                # The same tool is missing for every remaining diagram, so the
                # full remedy is printed once and the rest are one-liners.
                key = type(exc).__name__ + lang
                if key not in _REPORTED:
                    _REPORTED.add(key)
                    print(f"warning: cannot render {lang} diagrams:", flush=True)
                    print(exc, flush=True)
                else:
                    print(f"  skipped {source_file.name} ({lang} renderer missing)",
                          flush=True)
            except Exception as exc:
                print(f"warning: failed to render {source_file.name}: {exc}", flush=True)
        generated.append(source_file)
        if png_file.exists():
            generated.append(png_file)
    return generated


def find_md_files(swdd_root: Path, modules: list[str] | None = None) -> list[Path]:
    """Find SWDD markdown files in the swdd directory.

    If modules is provided, only look in those subdirectories.
    Otherwise, scan all subdirectories.
    """
    files = []
    if modules:
        for module in modules:
            mod_dir = swdd_root / module
            if not mod_dir.is_dir():
                print(f"warning: module directory not found: {mod_dir}")
                continue
            # Find any *_Software_Detailed_Design_Document_EN.md
            md_list = list(mod_dir.glob("*_Software_Detailed_Design_Document_EN.md"))
            if not md_list:
                # Fallback: any .md file
                md_list = list(mod_dir.glob("*.md"))
            files.extend(md_list)
    else:
        files = sorted(swdd_root.glob("*/*_Software_Detailed_Design_Document_EN.md"))
    return files


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract and render diagrams from SWDD markdown files."
    )
    parser.add_argument(
        "--swdd-root", type=Path, default=Path.cwd() / "swdd",
        help="Path to the swdd directory (default: ./swdd)"
    )
    parser.add_argument(
        "--module", action="append", dest="modules",
        help="Process specific module(s), repeatable (default: all)"
    )
    parser.add_argument(
        "--extract-only", action="store_true",
        help="Only extract .mmd/.puml source files, do not render PNG"
    )
    parser.add_argument(
        "--check-tools", action="store_true",
        help="Report whether the renderers are callable on this platform, then exit"
    )
    args = parser.parse_args()

    if args.check_tools:
        raise SystemExit(check_tools())

    swdd_root = args.swdd_root.resolve()
    if not swdd_root.is_dir():
        print(f"SWDD directory not found: {swdd_root}")
        return

    md_files = find_md_files(swdd_root, args.modules)

    if not md_files:
        print("No SWDD markdown files found.")
        return

    for md_path in md_files:
        print(f"processing {md_path.relative_to(swdd_root.parent)}", flush=True)
        for output in process_md(md_path, render=not args.extract_only):
            print(f"  {output.relative_to(swdd_root.parent)}", flush=True)


if __name__ == "__main__":
    main()
