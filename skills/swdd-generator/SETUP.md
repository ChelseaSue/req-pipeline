# SWDD Generator - External Tool Setup Guide

## 0. Cross-platform behaviour (read first)

`scripts/extract_diagrams.py` resolves every renderer at run time and works
unchanged on Windows and Linux. What differs per platform is only *where* the
tools live, and the script already knows both layouts:

| Tool | Windows | Linux |
|------|---------|-------|
| mermaid-cli | `%APPDATA%\npm\mmdc.cmd` (npm global shim) | `/usr/bin/mmdc`, or the npm global bin |
| Chrome for Puppeteer | Chrome/Edge under `%LOCALAPPDATA%` or `%ProgramFiles%`, plus `~/.cache/puppeteer` | `/usr/bin`, `/snap/bin`, `/opt/google/chrome`, plus `~/.cache/puppeteer` |
| PlantUML | `PLANTUML_JAR` + `java`, or a jar under `%ProgramFiles%\plantuml` / `C:\tools\plantuml` | the distro `plantuml` launcher, or a jar under `/usr/share/plantuml`, `/usr/local/share/plantuml`, `/opt/plantuml` |

**Never call a bare `npx` / `mmdc` from a Python `subprocess` on Windows.**
`PATHEXT` is not applied without a shell, so the npm shims (`npx.cmd`,
`mmdc.cmd`) are invisible and the call raises `WinError 2` even though the very
same command works when typed in the terminal. Use `resolve_exe()` from the
script, which tries `.cmd` / `.exe` / `.bat` / `.ps1` on Windows and the bare
name on POSIX.

Verify the whole chain on either OS with:

```bash
python scripts/extract_diagrams.py --check-tools
```

Exit code 0 means every renderer is callable. A missing tool is reported with
the fix for the current platform, and only that renderer is skipped — the
`.mmd` / `.puml` sources are still written, so the markdown stays the source of
truth and the PNGs can be produced later on a machine that has the tool.

---

## 1. PlantUML

PlantUML is used to render sequence diagrams (`.puml` -> `.png`).

**Dependencies:** Java 11+

**Installation:**
1. Install Java JDK/JRE 11 or later
2. Download PlantUML jar from https://plantuml.com/download (MIT version recommended)
3. Place the jar in a stable location (e.g., `D:/tools/plantuml/plantuml-mit-1.2025.8.jar`)
4. Set environment variable:
   ```
   PLANTUML_JAR=D:/tools/plantuml/plantuml-mit-1.2025.8.jar
   ```

**Verify:**
```bash
java -version
java -jar $PLANTUML_JAR -version
```

## 2. Graphviz

PlantUML internally uses Graphviz's `dot` engine for rendering non-sequence diagrams (component diagrams, class diagrams, etc.). Without Graphviz, PlantUML can only render sequence diagrams.

**Installation:**
- Windows: Download from https://graphviz.org/download/ and install to e.g. `D:/tools/Graphviz/`
- Linux: `sudo apt install graphviz`
- macOS: `brew install graphviz`

Ensure `dot` is in PATH. Optionally set:
```
GRAPHVIZ_DOT=D:/tools/Graphviz/bin/dot.exe
```

**Verify:**
```bash
dot -V
```

## 3. Mermaid CLI

Mermaid CLI renders Mermaid diagrams (`.mmd` -> `.png`): static diagrams and flowcharts.

**Dependencies:** Node.js 18+, Chrome/Chromium (for Puppeteer)

**Installation:**
```bash
# Global install (recommended)
npm install -g @mermaid-js/mermaid-cli

# Or use npx (downloads on first use)
npx @mermaid-js/mermaid-cli -V
```

Chrome/Chromium is auto-downloaded by Puppeteer. If needed, set:
```
PUPPETEER_EXECUTABLE_PATH=C:/path/to/chrome.exe
```

**Verify:**
```bash
npx @mermaid-js/mermaid-cli -V
```

## 4. Python

Python is used for DOCX generation and diagram extraction scripts.

**Dependencies:** Python 3.10+

**Installation:**
```bash
# From the swdd-generator directory
python -m pip install -r requirements.txt
```

This installs `python-docx`, `Pillow`, `requests`, `CairoSVG` and `openpyxl`. CairoSVG also needs a native Cairo library (Ubuntu package `libcairo2`).

**Verify:**
```bash
python -c "import docx, PIL, cairosvg, openpyxl; print('OK')"
```

## 5. Environment Variables Summary

| Variable | Purpose | Example |
|----------|---------|---------|
| `PLANTUML_JAR` | Path to PlantUML jar file | `D:/tools/plantuml/plantuml-mit-1.2025.8.jar` |
| `GRAPHVIZ_DOT` | Path to Graphviz dot executable (optional if in PATH) | `D:/tools/Graphviz/bin/dot.exe` |
| `PUPPETEER_EXECUTABLE_PATH` | Path to Chrome/Chromium (optional if auto-detected) | `C:/Program Files/Google/Chrome/Application/chrome.exe` |

## 6. cscope (required)

The skill stops without it; text search is no substitute. `scripts/call_graph.py` builds the call table of a module from it (see `references/cscope_usage.md`).

`cscope` is used for accurate C source analysis — **function definition lookup, symbol references, caller/callee relationships**. The SKILL mandates cscope over `grep` because it understands C syntax, distinguishes definitions from calls, and has a pre-built index for whole-project queries in milliseconds.

### Installation (cross-platform)

#### Linux

```bash
# Debian / Ubuntu
sudo apt install cscope

# RHEL / CentOS / Fedora
sudo dnf install cscope        # or: sudo yum install cscope

# Arch
sudo pacman -S cscope
```

#### macOS

```bash
brew install cscope
```

#### Windows (native, recommended): MSYS2 build + Git for Windows runtime

Verified on Windows 11. No admin rights needed.

- **With req-pipeline installed**: run `req cscope`. The install script runs the same thing. It does all of the steps below.
- **By hand**:
  1. Download `cscope-<version>-x86_64.pkg.tar.zst` from https://repo.msys2.org/msys/x86_64/.
  2. Extract `usr/bin/cscope.exe` with `tar -xf <file> usr/bin/cscope.exe`. This is the `tar` that ships with Windows 10 1803+; 7-Zip works too.
  3. Put `cscope.exe` into a folder of its own, e.g. `%LOCALAPPDATA%\Programs\cscope`.
  4. Copy `msys-2.0.dll` and `msys-ncursesw6.dll` from `C:\Program Files\Git\usr\bin` into the same folder.
  5. Add the folder to the user PATH.
  6. Set the user variable `TMPDIR` to your `%TEMP%` folder. Without it cscope stops with "Temporary directory /tmp does not exist".

Run from PowerShell / cmd (outside an MSYS shell), `-q` prints "cannot create inverted index; ignoring -q option": the inverted index needs `/bin/sh` and `sort`. Queries still work, only slower on very large projects. From Git Bash, `-q` works.

#### Windows — other options

- **WSL**: `sudo apt install cscope`, then run everything inside WSL. Do not mix with native Windows tools (see the notes below).
- **MSYS2 shell**: `pacman -S cscope`. The binary works only inside MSYS2 unless set up as above.
- **cscope-win32** (15.8a, unmaintained): a native build. Put `cscope.exe` anywhere on PATH.

### Verify

```bash
cscope --version
# Expected output: cscope: version 15.9 (or similar)
```

### Build the database (must run once per project, and after any source change)

From the project root directory:

**Linux / macOS / Git Bash / WSL / MSYS2:**
```bash
# 1. List all C source files (adjust paths for your project layout)
find BBS_K311_APP/src BBS_K311_APP/MCAL -type f \( -name "*.c" -o -name "*.h" \) > cscope.files

# 2. Build the database
cscope -bqk
# Generates: cscope.out, cscope.in.out, cscope.po.out
```

**Windows PowerShell (when `find` is not available):**
```powershell
Get-ChildItem -Path BBS_K311_APP\src, BBS_K311_APP\MCAL -Recurse -Include *.c, *.h |
    ForEach-Object { $_.FullName } | Out-File -Encoding ASCII cscope.files
cscope -bqk
```

Flag meaning:
- `-b` build only, no interactive UI
- `-q` build fast inverted index (optional: speeds up queries on big projects; `-d` queries work without it)
- `-k` kernel mode (do not auto-add `/usr/include`) — required for cross-compile embedded projects

Add `cscope.out`, `cscope.in.out`, `cscope.po.out`, `cscope.files` to `.gitignore`.

### Verify a query works

```bash
# Find the definition of 'main'
cscope -dL -1 main

# Find callers of a function
cscope -dL -3 ABBSM_vidMainFunction

# Find callees (functions called by this function)
cscope -dL -2 ABBSM_vidMainFunction

# Find all references to a symbol
cscope -dL -0 AINCU_u16PeriodTime
```

Output format (four space-separated columns):
```
<file_path> <containing_function> <line_number> <source_line>
```

### Cross-platform notes

- **Path separators**: cscope accepts both `/` and `\` on Windows. `cscope.files` generated by PowerShell uses `\`; generated by Git Bash uses `/`. Both are valid — pick one and stick with it per project.
- **Paths with spaces**: cscope 15.9 builds the database but cannot read it back ("File does not have expected format"); quoting the paths in `cscope.files` does not help. Point a link without spaces at such folders (Windows: `mklink /J C:\\cs\\d1 "D:\\My Project\\src"`, no admin rights; Linux: `ln -s`) and list the files through the link. The workbench does this by itself.
- **File encoding**: `cscope.files` must be ASCII or UTF-8 **without BOM**. PowerShell's default `Out-File` uses UTF-16 — use `-Encoding ASCII` explicitly as shown above.
- **Database freshness**: cscope does not auto-detect source changes. Rebuild with `cscope -bqk` whenever `.c` / `.h` files change, or scripts/CI can run it unconditionally before SWDD generation.
- **Native Windows vs WSL**: both work, but do not mix — a database built under WSL paths (`/mnt/c/...`) is not consumable by native Windows cscope. Pick one environment per project.

---

## Example Commands (BBS_K311 Project Reference)

```bash
# Current project environment
# Java:      java 11.0.23 LTS
# PlantUML:  D:/tools/plantuml/plantuml-mit-1.2025.8.jar
# Graphviz:  D:/tools/Graphviz/bin/dot.exe (v14.0.0)
# Node.js:   node + npx @mermaid-js/mermaid-cli
# Python:    3.13

# Extract and render all diagrams for a single module (mmd->png, puml->png)
python ~/.claude/skills/swdd-generator/scripts/extract_diagrams.py \
  --swdd-root ./swdd --module ABBSM

# Extract and render all modules
python ~/.claude/skills/swdd-generator/scripts/extract_diagrams.py \
  --swdd-root ./swdd

# Generate DOCX for a single module
python ~/.claude/skills/swdd-generator/scripts/md_to_docx.py \
  --swdd-root ./swdd ABBSM

# Generate DOCX for all modules
python ~/.claude/skills/swdd-generator/scripts/md_to_docx.py \
  --swdd-root ./swdd

# PlantUML standalone render
java -jar D:/tools/plantuml/plantuml-mit-1.2025.8.jar \
  -tpng swdd/ABBSM/img/ABBSM_Dynamic_Behavior.puml

# Mermaid standalone render
npx @mermaid-js/mermaid-cli \
  -i swdd/ABBSM/img/ABBSM_Static_Diagram.mmd \
  -o swdd/ABBSM/img/ABBSM_Static_Diagram.png
```
