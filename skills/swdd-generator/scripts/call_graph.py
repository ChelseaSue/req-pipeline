#!/usr/bin/env python3
"""Who calls the functions of a module, and whom they call: the call table an SWDD is written from and checked with.

cscope finds every place a name is used. It does not know whether that place is compiled, does not follow a macro
that stands for a function, and does not say where a function in a table is called from. This script looks at each
place cscope finds and adds that:

- `#if` / `#ifdef`: a place is active, inactive or unknown. Values come from the project file that builds the module
  (IAR .ewp, Keil .uvprojx, Eclipse .cproject, Makefile) and from the `#define`s the file includes. A macro with
  several values, or one nothing says anything about, makes the place unknown -- it is never guessed;
- `#define A B`: the uses of A count as uses of B, to the end of the chain;
- a name without a call (function table, callback argument, assignment): a registration, with where the table is used;
- a .c file the project file does not build does not count.

Per function: scope External (used from outside the module) / Internal / "" (not certain); `review` says what a
person or agent has to look at in the source; `dead` marks a function nothing active uses.

Usage:
  python call_graph.py --files <cscope.files> --db <cscope.out> --module <dir> [--module <dir> ...] --out <graph.json>
                       [--root <project>] [--path-map <map.json>] [--define X=1 ...] [--rebuild]
  python call_graph.py --check <SWDD.md> --graph <graph.json> [--json]

cscope.files: one path per line, C sources and headers. --path-map: {link without spaces: real folder}.
Exit code 0; 1: --check found differences; 2: cscope missing or not working, or unusable input.
"""
from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ACTIVE, INACTIVE, UNKNOWN = "active", "inactive", "unknown"
KEYWORDS = set("if for while switch return sizeof else do case default goto break continue struct union enum typedef static "
               "extern const volatile register inline auto signed unsigned void char short int long float double defined "
               "__asm asm _Alignof _Static_assert".split())
SKIP_DIRS = {".git", ".svn", ".metadata", "Debug", "Release", "build", "node_modules", "unit_test"}
ASM = (".s", ".asm", ".s79", ".s43")
COMMENT = re.compile(r'//(?:[^\n\\]|\\.|\\\n)*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
WORD = re.compile(r"[A-Za-z_]\w*")
MAX_HOPS = 8


class GraphError(RuntimeError):
    pass


# ------------------------------------------------------------------ cscope
ANSWER_S = 60                          # one question takes milliseconds


class Cscope:
    """One cscope process in line mode, asked for every name (a new process per question takes minutes on a module)."""

    def __init__(self, files: Path, db: Path, rebuild: bool = False):
        self.exe = shutil.which("cscope")
        if not self.exe:
            raise GraphError("找不到 cscope。请先安装：装了软件研发工作台时运行 req cscope；Linux 用 apt / dnf install cscope；"
                             "其他见 SETUP.md 第 6 节")
        self.env = {**os.environ}
        if os.name == "nt":
            self.env.setdefault("TMPDIR", os.environ.get("TEMP") or os.environ.get("TMP") or ".")
        self.files, self.db, self.cache, self.p = files, db, {}, None
        if rebuild or not db.is_file():             # forward slashes: the MSYS build opens no path with a backslash
            r = subprocess.run([self.exe, "-bk", "-i", files.as_posix(), "-f", db.as_posix()], capture_output=True, env=self.env,
                               stdin=subprocess.DEVNULL, timeout=600)
            if r.returncode or not db.is_file():
                raise GraphError("cscope 建索引失败：" + (r.stderr or r.stdout).decode("utf-8", "replace").strip()[:300])
        self._open()

    def _open(self) -> None:
        self.p = subprocess.Popen([self.exe, "-d", "-l", "-f", self.db.as_posix()], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env)

    def ask(self, kind: int, name: str) -> list[tuple[str, int]]:
        """[(path as listed in cscope.files, line)]. 0: every use, 1: definitions (functions and macros)."""
        key = (kind, name)
        if key in self.cache:
            return self.cache[key]
        self.p.stdin.write(f"{kind}{name}\n".encode())
        self.p.stdin.flush()
        guard = threading.Timer(ANSWER_S, self.p.kill)       # an answer in a form not known here: said, not waited for
        guard.start()
        try:
            while True:
                head = self.p.stdout.readline()
                if not head:
                    raise GraphError(f"cscope 没有回答或中途退出（查询 {name}）；索引可能不完整：{self.db}")
                m = re.search(rb"cscope: (\d+) lines", head)
                if m or b"Unable to search database" in head:       # 15.9 says so when nothing is found, 15.8: 0 lines
                    break
            out = []
            for _ in range(int(m[1]) if m else 0):
                parts = self.p.stdout.readline().decode("utf-8", "replace").split(" ", 3)
                if len(parts) >= 3 and parts[2].isdigit():
                    out.append((parts[0].replace("\\", "/"), int(parts[2])))
        finally:
            guard.cancel()
        self.cache[key] = out
        return out

    def close(self) -> None:
        if self.p:
            self.p.stdin.close()
            self.p.stdout.close()
            self.p.wait(timeout=10)
            self.p = None


# ------------------------------------------------------------------ one source file
def _blank(m: re.Match) -> str:
    return re.sub(r"[^\n]", " ", m.group())


class Source:
    """A file without comments and strings, positions kept: its directives with their conditions, its functions and
    its tables (the blocks at file level)."""

    def __init__(self, path: str):
        self.path = path
        raw = Path(path).read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        self.text = COMMENT.sub(_blank, raw)
        self.starts = [0] + [m.end() for m in re.finditer("\n", self.text)]
        self.includes = re.findall(r'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"]', raw, re.M)
        self._directives()
        rows = self.text.split("\n")                     # `code`: the directives blanked too
        self.code = "\n".join(" " * len(x) if n in self.directive else x for n, x in enumerate(rows, 1))
        self._blocks()

    def line_of(self, pos: int) -> int:
        return bisect.bisect_right(self.starts, pos)

    def _directives(self) -> None:
        """conds[line-1]: the conditions the line is under, as [(expression, wanted)]; defines: {name: [(line, params,
        body)]}; undefs; directive: the lines that belong to a directive (continuation lines too) -> its start."""
        lines = self.text.split("\n")
        self.conds, self.defines, self.undefs, self.directive = [], {}, set(), {}
        stack: list[list[tuple[str, bool]]] = []         # per open #if: the conditions of its current branch
        guard = None
        i = 0
        while i < len(lines):
            here = tuple(c for level in stack for c in level)
            m = re.match(r"\s*#\s*(\w+)\s*(.*)", lines[i])
            if not m:
                self.conds.append(here)
                i += 1
                continue
            first, body = i, m[2]
            while lines[i].rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
                body = body.rstrip()[:-1] + " " + lines[i]
            word, body = m[1], body.strip()
            for k in range(first, i + 1):
                self.conds.append(here)
                self.directive[k + 1] = first + 1
            i += 1
            if word in ("if", "ifdef", "ifndef"):
                expr = body if word == "if" else f"defined({body.split()[0] if body.split() else ''})"
                name = re.fullmatch(r"!\s*defined\s*\(?\s*(\w+)\s*\)?", expr) if word == "if" else re.match(r"defined\((\w+)\)", expr)
                if guard is None and not stack and name and (word == "ifndef" or word == "if"):
                    after = next((x for x in lines[i:i + 4] if x.strip()), "")
                    if re.match(rf"\s*#\s*define\s+{name[1]}\s*$", after):
                        guard = name[1]                  # an include guard: no condition
                        stack.append([])
                        continue
                stack.append([(expr, word != "ifndef")])
            elif word in ("else", "elif", "elifdef") and stack:
                if stack[-1]:
                    e, want = stack[-1][-1]
                    stack[-1] = stack[-1][:-1] + [(e, not want)]
                    if word == "elif":
                        stack[-1].append((body, True))
            elif word == "endif" and stack:
                stack.pop()
            elif word == "define":
                d = re.match(r"(\w+)(\([^)]*\))?\s*(.*)", body, re.S)
                if d and d[1] != guard:
                    self.defines.setdefault(d[1], []).append((first + 1, d[2], d[3].strip()))
            elif word == "undef" and body.split():
                self.undefs.add(body.split()[0])

    def _blocks(self) -> None:
        """blocks: [(start, end, kind, name, name position)] of the { } at file level: kind "func" or "data"."""
        self.blocks: list[tuple[int, int, str, str, int]] = []
        depth, head, begin, saved, info = 0, 0, 0, [], None
        n = 0
        for no, line in enumerate(self.text.split("\n"), 1):
            if no in self.directive:
                w = re.match(r"\s*#\s*(\w+)", line)
                if w and self.directive[no] == no:
                    if w[1].startswith("if"):
                        saved.append(depth)
                    elif w[1].startswith("el") and saved:
                        depth = saved[-1]                # both branches start from the same level
                    elif w[1] == "endif" and saved:
                        saved.pop()
                if depth == 0:
                    head = n + len(line) + 1
                n += len(line) + 1
                continue
            for k, ch in enumerate(line):
                if ch == "{":
                    if depth == 0:
                        begin, info = n + k, self._head(head, n + k)
                    depth += 1
                elif ch == "}" and depth:
                    depth -= 1
                    if depth == 0:
                        self.blocks.append((begin, n + k, *info))
                        head = n + k + 1
                elif ch == ";" and depth == 0:
                    head = n + k + 1
            n += len(line) + 1
        self._begins = [b[0] for b in self.blocks]

    def _head(self, a: int, b: int) -> tuple[str, str, int]:
        """What the { at b opens: a function (its name) or data (the variable)."""
        clean = self.code[a:b]
        if "=" in clean:
            m = re.search(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*(?:=|$)", clean.split("=")[0] + "=")
            return "data", m[1] if m else "", a
        for m in re.finditer(r"([A-Za-z_]\w*)\s*\(", clean):
            if m[1] in KEYWORDS or m[1].startswith("__"):
                continue
            level, k = 0, m.end() - 1
            while k < len(clean):
                level += (clean[k] == "(") - (clean[k] == ")")
                k += 1
                if level == 0:
                    break
            rest = clean[k:].strip()
            # FUNC(void, CODE) name(void): the last name with ( ) before the { is the function
            if not re.search(r"[A-Za-z_]\w*\s*\(", rest) or rest.startswith("__attribute__"):
                return "func", m[1], a + m.start(1)
        return "data", "", a

    def block_at(self, pos: int):
        i = bisect.bisect_right(self._begins, pos) - 1
        return self.blocks[i] if i >= 0 and self.blocks[i][0] <= pos <= self.blocks[i][1] else None

    def functions(self):
        return [(b[3], b[4], b) for b in self.blocks if b[2] == "func" and b[3]]

    def is_static(self, name_pos: int) -> bool:
        a = max(self.code.rfind(c, 0, name_pos) for c in ";}")
        return bool(re.search(r"\b(static|STATIC|LOCAL_INLINE|PRIVATE)\b", self.code[a + 1:name_pos]))


# ------------------------------------------------------------------ what the project file says
def _items(value: str) -> list[str]:
    return [x for x in re.split(r"[,;\s]+", value) if x]


class Build:
    """Macros and .c files of the project file that builds the module. `known`: there is one, so a macro nobody
    defines is really not defined."""

    def __init__(self, root: Path | None, module_files: list[str], extra: list[str]):
        self.values: dict[str, set[str | None]] = {}     # None: a configuration without it
        self.sources: set[str] | None = None
        self.used: list[str] = []
        self.compiler = ""
        configs: list[list[str]] = []
        names = {Path(f).name.lower() for f in module_files if f.lower().endswith(".c")}
        for f in self._project_files(root) if root else []:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            found, listed = self._read(f, text)
            here = {Path(p).name.lower() for p in listed}
            if listed and names and not names & here:
                continue                                 # another target's project file (boot loader, tools)
            if not found and not listed:
                continue
            configs += found or [[]]
            self.used.append(f.as_posix())
            if listed:
                self.sources = (self.sources or set()) | {self._norm(p) for p in listed}
        if extra:
            configs = [c + extra for c in configs] or [list(extra)]
        self.known = bool(configs)
        parsed = [{k: v for k, _, v in (x.partition("=") for x in c)} | {k: "1" for k, eq, _ in
                  (x.partition("=") for x in c) if not eq} for c in configs]
        for name in {k for c in parsed for k in c}:
            self.values[name] = {c.get(name) for c in parsed}

    @staticmethod
    def _norm(p: str) -> str:
        return os.path.normcase(os.path.realpath(p)).replace("\\", "/")

    @staticmethod
    def _project_files(root: Path) -> list[Path]:
        out = []
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            if len(Path(d).relative_to(root).parts) > 6:
                dirs[:] = []
            for f in files:
                low = f.lower()
                if (low.endswith((".ewp", ".uvprojx", ".uvproj", ".mk")) or low in (".cproject", "makefile")) \
                        and not low.startswith("backup of"):
                    out.append(Path(d) / f)
        return sorted(out)

    def _read(self, f: Path, text: str) -> tuple[list[list[str]], list[str]]:
        """([macros of each configuration], [the .c files it lists])."""
        low, here = f.name.lower(), f.parent
        path = lambda p: (here / p.replace("\\", "/")).as_posix() if not re.match(r"[A-Za-z]:|/", p) else p  # noqa: E731
        if low.endswith(".ewp"):
            self.compiler = self.compiler or "iar"
            configs = []
            for block in re.findall(r"<configuration>.*?</configuration>", text, re.S):
                m = re.search(r"<name>CCDefines</name>(.*?)</option>", block, re.S)
                configs.append([x.strip() for x in re.findall(r"<state>([^<]*)</state>", m[1]) if x.strip()] if m else [])
            body = re.sub(r"<configuration>.*?</configuration>", "", text, flags=re.S)
            listed = []
            for m in re.finditer(r"<file>\s*<name>([^<]+)</name>(.*?)</file>", body, re.S):
                gone = re.findall(r"<excluded>.*?</excluded>", m[2], re.S)
                n_out = len(re.findall(r"<configuration>", "".join(gone)))
                if m[1].lower().endswith(".c") and not (n_out and n_out >= len(configs)):
                    listed.append(path(m[1].replace("$PROJ_DIR$", ".").replace("\\", "/")))
            return configs, listed
        if low.endswith((".uvprojx", ".uvproj")):
            configs = [_items(x.replace("&quot;", '"')) for x in
                       re.findall(r"<Cads>.*?<Define>([^<]*)</Define>.*?</Cads>", text, re.S)]
            return configs, [path(p) for p in re.findall(r"<FilePath>([^<]+)</FilePath>", text) if p.lower().endswith(".c")]
        if low == ".cproject":
            configs = []
            for block in re.findall(r"<cconfiguration .*?</cconfiguration>", text, re.S):
                values = []
                for o in re.findall(r'<option [^>]*valueType="definedSymbols"[^>]*>(.*?)</option>', block, re.S):
                    values += re.findall(r'<listOptionValue [^>]*value="([^"]+)"', o)
                configs.append(sorted(set(values)))
            return configs, []
        found = re.findall(r"(?<![\w-])-D\s*([A-Za-z_]\w*(?:=[^\s\\]+)?)", text)
        return ([found] if found else []), []

    def builds(self, path: str) -> bool | None:
        """Whether the project file compiles this .c file; None when it does not say."""
        if self.sources is None or not path.lower().endswith(".c"):
            return None
        return self._norm(path) in self.sources


# ------------------------------------------------------------------ is this line compiled
NUM = re.compile(r"(0[xX][0-9a-fA-F]+|\d+)[uUlL]*$")
TOKEN = re.compile(r"\s*(0[xX][0-9a-fA-F]+[uUlL]*|\d+[uUlL]*|[A-Za-z_]\w*|\|\||&&|==|!=|<=|>=|<<|>>|[-+*/%&|^~!<>()?:,])")
LEVELS = [("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="), ("<", "<=", ">", ">="), ("<<", ">>"), ("+", "-"), ("*", "/", "%")]


class Expr:
    """Value of an #if expression: an int, or None when something in it is not known."""

    def __init__(self, text: str, defined, value):
        self.toks, pos = [], 0
        text = text.strip()
        while pos < len(text):
            m = TOKEN.match(text, pos)
            if not m:
                raise ValueError(text)
            self.toks.append(m[1])
            pos = m.end()
        self.i, self.defined, self.value = 0, defined, value

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else ""

    def take(self):
        self.i += 1
        return self.toks[self.i - 1] if self.i <= len(self.toks) else ""

    def run(self):
        v = self.cond()
        if self.i < len(self.toks):
            raise ValueError("rest")
        return v

    def cond(self):
        c = self.level(0)
        if self.peek() != "?":
            return c
        self.take()
        a = self.cond()
        if self.take() != ":":
            raise ValueError("?:")
        b = self.cond()
        return (a if a == b else None) if c is None else a if c else b

    def level(self, k):
        if k == len(LEVELS):
            return self.unary()
        a = self.level(k + 1)
        while self.peek() in LEVELS[k]:
            a = self.apply(self.take(), a, self.level(k + 1))
        return a

    @staticmethod
    def apply(op, a, b):
        if op == "||":
            return 1 if a or b else None if a is None or b is None else 0
        if op == "&&":
            return 0 if a == 0 or b == 0 else None if a is None or b is None else 1
        if a is None or b is None:
            return None
        if op in "/%" and b == 0:
            return None
        return int({"|": lambda: a | b, "^": lambda: a ^ b, "&": lambda: a & b, "==": lambda: a == b, "!=": lambda: a != b,
                    "<": lambda: a < b, "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b,
                    "<<": lambda: a << min(b, 64) if b >= 0 else 0, ">>": lambda: a >> b if b >= 0 else 0,
                    "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1),
                    "%": lambda: a % b}[op]())

    def unary(self):
        t = self.take()
        if t == "!":
            v = self.unary()
            return None if v is None else int(not v)
        if t in ("-", "+", "~"):
            v = self.unary()
            return None if v is None else {"-": -v, "+": v, "~": ~v}[t]
        if t == "(":
            v = self.cond()
            if self.take() != ")":
                raise ValueError(")")
            return v
        if t == "defined":
            paren = self.peek() == "("
            if paren:
                self.take()
            name = self.take()
            if paren and self.take() != ")":
                raise ValueError(")")
            return self.defined(name)
        m = NUM.match(t)
        if m:
            return int(m[1], 16 if m[1][:2].lower() == "0x" else 8 if len(m[1]) > 1 and m[1][0] == "0" else 10)
        if not re.match(r"[A-Za-z_]", t):
            raise ValueError(t)
        if self.peek() == "(":                           # a macro with arguments: not worked out
            level = 0
            while self.i < len(self.toks):
                x = self.take()
                level += (x == "(") - (x == ")")
                if level == 0:
                    break
            return None
        return self.value(t)


class Project:
    def __init__(self, cs: Cscope, files: list[str], build: Build):
        self.cs, self.build = cs, build
        self.files = files
        self.by_name: dict[str, list[str]] = {}
        for f in files:
            self.by_name.setdefault(f.rsplit("/", 1)[-1].lower(), []).append(f)
        self._src: dict[str, Source | None] = {}
        self._inc: dict[str, set[str]] = {}
        self._val: dict[tuple[str, str], object] = {}
        self._line: dict[tuple[str, int, str], tuple[str, str]] = {}
        self._busy: set[tuple[str, str]] = set()

    def source(self, path: str) -> Source | None:
        if path not in self._src:
            try:
                self._src[path] = Source(path)
            except OSError:
                self._src[path] = None
        return self._src[path]

    def included(self, path: str) -> set[str]:
        """The files `path` includes, directly or not (by name: all of them when several have the name)."""
        if path not in self._inc:
            seen, todo = {path}, [path]
            while todo:
                s = self.source(todo.pop())
                for inc in s.includes if s else []:
                    hits = self.by_name.get(inc.replace("\\", "/").rsplit("/", 1)[-1].lower(), [])
                    tail = [h for h in hits if h.lower().endswith("/" + inc.replace("\\", "/").lstrip("./").lower())]
                    for h in tail or hits:
                        if h not in seen:
                            seen.add(h)
                            todo.append(h)
            self._inc[path] = seen
        return self._inc[path]

    # .......... macros
    def macro(self, name: str, path: str) -> tuple[object, object]:
        """(defined?, value) of a macro in `path`: 1 / 0 / None = not known; the value None also when it is not a number."""
        key = (name, path)
        if key in self._val:
            return self._val[key]
        if key in self._busy:
            return None, None
        self._busy.add(key)
        try:
            self._val[key] = self._macro(name, path)
        finally:
            self._busy.discard(key)
        return self._val[key]

    def _macro(self, name: str, path: str) -> tuple[object, object]:
        texts: set[str | None] = set(self.build.values.get(name, ()))
        if name == "__cplusplus":
            return 0, 0
        if name in ("__ICCARM__", "__CC_ARM", "__GNUC__", "__GHS__", "__TASKING__", "__clang__", "__ghs__") \
                and not texts and self.build.compiler:
            on = {"iar": "__ICCARM__"}.get(self.build.compiler) == name
            return int(on), 1 if on else 0
        inc, elsewhere, unsure = self.included(path), False, False
        for f, line in self.cs.ask(1, name):
            s = self.source(f)
            sites = [d for d in (s.defines.get(name) or []) if d[0] == line] if s else []
            if not sites:
                continue
            if f not in inc:
                elsewhere = elsewhere or not f.lower().endswith(".c")
                continue
            if name in s.undefs:
                unsure = True
            for no, params, body in sites:
                # `#ifndef X` / `#define X 0`: a default, taken when nothing else gives a value
                conds = s.conds[no - 1]
                default = any(e == f"defined({name})" and not want for e, want in conds)
                state, _ = self.under([c for c in conds if c[0] != f"defined({name})"], f)
                if state == INACTIVE or (default and self.build.values.get(name) and None not in self.build.values[name]):
                    continue
                unsure = unsure or state == UNKNOWN
                texts.add("(" if params else body)
        if unsure:
            return None, None
        if not texts:
            # nobody defines it. Only certain when the project file is known and no header off the include path has it
            sure = self.build.known and not elsewhere and not name.startswith("__")
            return (0, 0) if sure else (None, None)
        real = {t for t in texts if t is not None}
        if None in texts and not real:
            return 0, 0
        if None in texts:                                # one configuration has it, another does not
            return None, None
        values = {self.number(t, path) if t != "(" else None for t in real}
        return 1, values.pop() if len(values) == 1 else None

    def number(self, text: str, path: str) -> int | None:
        if not text.strip():
            return None
        try:
            return Expr(text, lambda n: self.macro(n, path)[0], lambda n: self.macro(n, path)[1]).run()
        except (ValueError, RecursionError, IndexError):
            return None

    # .......... places
    def under(self, conds, path: str) -> tuple[str, str]:
        """State of a place under these conditions, and the condition that decides it."""
        open_ = ""
        for expr, want in conds:
            v = self.number(expr, path)
            text = f"#if {expr}" if want else f"#if !({expr})"
            if v is None:
                open_ = open_ or text
            elif bool(v) != want:
                return INACTIVE, text
        return (UNKNOWN, open_) if open_ else (ACTIVE, "")

    def state(self, path: str, line: int, unit: str = "") -> tuple[str, str]:
        """State of a line. A header is compiled as part of a .c file: with `unit` (one that includes it) its conditions
        are worked out with what that file includes."""
        ctx = unit if unit and unit != path and path in self.included(unit) else path
        key = (path, line, ctx)
        if key not in self._line:
            s = self.source(path)
            if s is None or line > len(s.conds):
                self._line[key] = (UNKNOWN, "读不到这一行")
            elif self.build.builds(path) is False:
                self._line[key] = (INACTIVE, "文件不在工程文件的编译清单里")
            else:
                self._line[key] = self.under(s.conds[line - 1], ctx)
        return self._line[key]


# ------------------------------------------------------------------ the uses of one function
def uses(pr: Project, name: str, home: str, static: bool) -> list[dict]:
    """Every use of a function: kind call / register, state, where. Macros that stand for it are followed."""
    out, seen = [], set()

    def follow(sym: str, via: list[str], sites_: list[tuple[str, int]]) -> None:
        for f, line in pr.cs.ask(0, sym):
            if static and not via and f != home and not home.lower().endswith(".h") \
                    and not (f.lower().endswith(".h") and f in pr.included(home)):
                continue                                 # another file's function of the same name
            s = pr.source(f)
            if s is None or line > len(s.starts):
                continue
            start = s.directive.get(line)
            if start is not None:
                for macro, sites in s.defines.items():
                    for no, _, body in sites:
                        if no == start and macro != sym and re.search(rf"\b{re.escape(sym)}\b", body) \
                                and (f, no, macro) not in seen and len(via) < MAX_HOPS:
                            seen.add((f, no, macro))
                            follow(macro, via + [macro], sites_ + [(f, no)])
                continue
            a = s.starts[line - 1]
            b = s.starts[line] if line < len(s.starts) else len(s.text)
            for m in re.finditer(rf"\b{re.escape(sym)}\b", s.text[a:b]):
                pos = a + m.start()
                if (f, pos) in seen:
                    continue
                seen.add((f, pos))
                use = place(pr, s, sym, pos)
                if use:
                    st, why = pr.state(f, line, home)
                    for site, no in sites_:
                        if site != f and site not in pr.included(f) and _defined_by(pr, s.text[pos:pos + len(sym)], f):
                            break                        # this file gets the macro from another header
                        st, why = worst((st, why), pr.state(site, no, f))
                    else:
                        site = ""
                    if site:
                        continue
                    out.append({"file": f, "line": line, **use, "state": st, **({"why": why} if why else {}),
                                **({"via": via} if via else {})})
    follow(name, [], [])
    return out


def _defined_by(pr: Project, macro: str, path: str) -> bool:
    """Whether a file that `path` includes defines the macro."""
    return any(f in pr.included(path) and any(n == line for n, _, _ in pr.source(f).defines.get(macro, []))
               for f, line in pr.cs.ask(1, macro) if pr.source(f))


def place(pr: Project, s: Source, sym: str, pos: int) -> dict | None:
    """What the name at `pos` is: a call, a registration, or None for its declaration / definition / a member."""
    block, text = s.block_at(pos), s.code
    if any(p == pos for _, p, _ in s.functions()):
        return None                                      # its definition
    after = text[pos + len(sym):pos + len(sym) + 200].lstrip()
    if text[max(0, pos - 2):pos].endswith((".", "->")):
        return None                                      # a structure member of that name
    if block is None:                                    # file level: a prototype, or `fp = name;` / a one-line table
        head = text[max(text.rfind(c, 0, pos) for c in ";}") + 1:pos]
        if "=" not in head:
            return None
        maker = re.match(r"\s*([A-Za-z_]\w*)\s*\([^=]*\)[^=]*\.\s*\w+\s*=", head)
        if maker:                                        # MACRO(...) .member = name, ... : the macro opens the table
            return {"kind": "register", "func": "", "table": maker[1]}
        var = re.search(r"([A-Za-z_]\w*)\s*\)?\s*(?:\[[^\]]*\]\s*|\([^)]*\)\s*)*$", head.split("=")[0])
        return {"kind": "register", "func": "", "table": var[1] if var else ""}
    if block[2] == "data":
        return {"kind": "register", "func": "", "table": block[3]} if block[3] else None
    head = text[max(text.rfind(c, 0, pos) for c in ";{}") + 1:pos]
    if after.startswith("("):
        words = head.split()
        if re.fullmatch(r"\s*(extern\s+)?([A-Za-z_][\w\s\*]*[\s\*])", head) and words and words[-1].strip("*") not in (
                "return", "else", "do", "case", "goto") and words[0] not in ("return", "else", "do", "case"):
            return None                                  # a prototype inside a function
        return {"kind": "call", "func": block[3]}
    level, k, target = 0, pos - 1, ""                    # an argument of a call: registered through that function
    while k > block[0] and text[k] not in ";{}":
        if text[k] == ")":
            level += 1
        elif text[k] == "(":
            level -= 1
            if level < 0:
                m = re.search(r"([A-Za-z_]\w*)\s*$", text[max(0, k - 80):k])
                if m and m[1] not in KEYWORDS:
                    return {"kind": "register", "func": block[3], "table": m[1], "by_call": True}
                level = 0
        k -= 1
    if not target:
        m = re.search(r"([A-Za-z_][\w.\[\]>-]*)\s*=[^=]*$", head)
        target = m[1] if m else ""
    return {"kind": "register", "func": block[3], "table": target}


def worst(a: tuple[str, str], b: tuple[str, str]) -> tuple[str, str]:
    """A use through a macro is compiled when both the #define and the use are."""
    for s in (INACTIVE, UNKNOWN):
        for x in (a, b):
            if x[0] == s:
                return x
    return a


def table_uses(pr: Project, name: str, home: str, depth: int = 0) -> list[dict]:
    """The functions that use a table which holds the function; through a table of tables too."""
    out: list[dict] = []
    for f, line in pr.cs.ask(0, name)[:400]:
        s = pr.source(f)
        if s is None or line in s.directive or line > len(s.starts):
            continue
        m = re.search(rf"\b{re.escape(name)}\b", s.text[s.starts[line - 1]:])
        b = s.block_at(s.starts[line - 1] + m.start()) if m else None
        if pr.state(f, line)[0] == INACTIVE:
            continue
        if b and b[2] == "func":
            out.append({"file": f, "line": line, "func": b[3]})
        elif b and b[2] == "data" and b[3] not in ("", name) and depth < 3:
            out += table_uses(pr, b[3], f, depth + 1)
    return out


def callees(pr: Project, s: Source, block, known: dict) -> list[dict]:
    """The functions a body calls; a macro that stands for a function gives the function."""
    out, seen = [], set()
    for m in re.finditer(r"([A-Za-z_]\w*)\s*\(", s.code[block[0]:block[1]]):
        name, pos = m[1], block[0] + m.start(1)
        line = s.line_of(pos)
        if name in KEYWORDS or line in s.directive or s.text[max(0, pos - 2):pos].endswith((".", "->")):
            continue
        st, why = pr.state(s.path, line)
        if st == INACTIVE:
            continue
        real, via, hops = name, [], 0
        while hops < MAX_HOPS:
            target = known.get(real)
            if target is None:
                target = known[real] = _define_or_function(pr, real)
            if target[0] != "macro" or not target[1] or target[1] == real:
                break
            via.append(real)
            real, hops = target[1], hops + 1
        if target[0] == "func" and (real, st) not in seen:
            seen.add((real, st))
            out.append({"name": real, "file": target[1], "line": line, "state": st, **({"why": why} if why else {}),
                        **({"via": via} if via else {})})
    return out


def _define_or_function(pr: Project, name: str) -> tuple[str, str]:
    """("func", file) / ("macro", the one name it stands for or "") / ("", "")."""
    macro = ""
    is_macro = False
    for f, line in pr.cs.ask(1, name):
        s = pr.source(f)
        if s is None or pr.state(f, line)[0] == INACTIVE:
            continue
        for no, _, body in s.defines.get(name, []):
            if no == line:
                is_macro = True
                m = re.fullmatch(r"\(*\s*(?:\(void\)\s*)?([A-Za-z_]\w*)\s*(?:\([^;{}]*\))?\s*\)*;?", body)
                macro = macro or (m[1] if m and m[1] not in KEYWORDS else "")
        if any(n == name for n, _, _ in s.functions()):
            return "func", f
    return ("macro", macro) if is_macro else ("", "")


# ------------------------------------------------------------------ the table
def build(files: Path, db: Path, modules: list[Path], root: Path | None, path_map: dict[str, str],
          defines: list[str], rebuild: bool = False) -> dict:
    listed = [x.strip().strip('"').replace("\\", "/") for x in files.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    if not listed:
        raise GraphError(f"源文件清单是空的：{files}")
    base = Path.cwd().as_posix()
    listed = [x if re.match(r"[A-Za-z]:|/", x) else f"{base}/{x}" for x in listed]

    def real(p: str) -> str:
        for link, folder in path_map.items():
            if p == link or p.startswith(link.rstrip("/") + "/"):
                return folder.rstrip("/") + p[len(link.rstrip("/")):]
        return p
    norm = lambda p: os.path.normcase(real(p)).replace("\\", "/")  # noqa: E731
    dirs = [os.path.normcase(str(m.resolve())).replace("\\", "/").rstrip("/") + "/" for m in modules]
    inside = lambda p: any(norm(p).startswith(d) for d in dirs)  # noqa: E731
    mine = [f for f in listed if inside(f)]
    if not mine:
        raise GraphError("源文件清单里没有这个模块的文件：" + "、".join(str(m) for m in modules))
    cs = Cscope(files, db, rebuild)
    try:
        pr = Project(cs, listed, Build(root, [real(f) for f in mine], defines))
        if pr.build.sources is not None:                 # paths through links are compared as real files
            pr.build.builds = (lambda inner: lambda p: inner(real(p)))(pr.build.builds)  # type: ignore[method-assign]
            if not any(pr.build.builds(f) for f in mine if f.lower().endswith(".c")):
                pr.build.sources = None                  # the list cannot be matched to these files: not used
        asm = _asm_words(root) if root else {}
        known: dict[str, tuple[str, str]] = {}
        functions, macros = [], []
        rel = lambda p: (os.path.relpath(real(p), root).replace("\\", "/") if root and _under(real(p), root) else real(p))  # noqa: E731
        for f in mine:
            s = pr.source(f)
            macros += [m for m in (s.defines if s else {}) if m not in macros]
            for name, pos, block in s.functions() if s else []:
                functions.append(_function(pr, s, name, pos, block, inside, rel, asm, known))
    finally:
        cs.close()
    return {"modules": [m.as_posix() for m in modules], "project_files": [rel(p) for p in pr.build.used],
            "macros_known": pr.build.known, "macros": macros, "functions": functions, "summary": summary(functions)}


def _under(p: str, root: Path) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(os.path.abspath(p)), os.path.normcase(os.path.abspath(root))]) \
            == os.path.normcase(os.path.abspath(root))
    except ValueError:
        return False


def _asm_words(root: Path) -> dict[str, str]:
    """Names used in assembler files (vector tables): {name: "file:line"}."""
    out: dict[str, str] = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            if f.lower().endswith(ASM):
                p = Path(d) / f
                try:
                    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for n, line in enumerate(lines, 1):
                    for w in WORD.findall(re.split(r";|//|/\*|@", line)[0]):
                        out.setdefault(w, f"{os.path.relpath(p, root)}:{n}".replace("\\", "/"))
    return out


def _stays_inside(u: dict, own) -> bool:
    """A registered function that only the module itself calls: its table is used here, or it is given to a function
    of the module."""
    if u.get("by_call"):
        return own(u["table"])
    return bool(u.get("used_in")) and not any(x["outside"] for x in u["used_in"])


def _function(pr, s, name, pos, block, inside, rel, asm, known) -> dict:
    line, static = s.line_of(pos), s.is_static(pos)
    state, why = pr.state(s.path, line)
    found = uses(pr, name, s.path, static)
    found = [u for u in found if not (u["func"] == name and u["file"] == s.path)]        # recursion says nothing
    review: list[str] = []
    for u in found:
        u["outside"] = not inside(u["file"])
        if u["kind"] == "register" and u["state"] != INACTIVE and u.get("table") and not u["func"]:
            t = table_uses(pr, u["table"], u["file"])
            u["used_in"] = [{**x, "file": rel(x["file"]), "outside": not inside(x["file"])} for x in t[:12]]
    live = [u for u in found if u["state"] == ACTIVE]
    open_ = [u for u in found if u["state"] == UNKNOWN]
    beyond = [u for u in live if u["outside"] or any(x["outside"] and x.get("func") for x in u.get("used_in", []))]
    own = lambda fn: any(inside(f) for f, _ in pr.cs.ask(1, fn) if not f.lower().endswith(".h"))  # noqa: E731
    vector = asm.get(name, "") if not static else ""
    if beyond or vector:
        scope = "External"
    elif any(u["kind"] == "register" and not _stays_inside(u, own) for u in live + open_):
        scope = ""                                       # called through a pointer, from somewhere not certain
    elif static:
        scope = "Internal"
    elif any(u["outside"] for u in open_):
        scope = ""
    elif found and any(u["state"] != INACTIVE for u in found):
        scope = "Internal"
    else:
        scope = ""
    dead = not live and not open_ and not vector and state != INACTIVE
    if state == UNKNOWN:
        review.append(f"函数本身在 {why} 里，算不出是否编译")
    if not scope and open_:
        w = sorted({u.get("why", "") for u in open_ if u["outside"]})
        review.append("模块外的调用方算不出是否编译：" + "；".join(x for x in w if x)[:300])
    elif not live and open_ and not vector:
        review.append("调用方都算不出是否编译：" + "；".join(sorted({u.get("why", "") for u in open_}))[:300])
    for u in live + open_:
        if u["kind"] != "register" or _stays_inside(u, own) or scope == "External":
            continue
        at = f"{rel(u['file'])}:{u['line']}"
        review.append(f"{at} 把它交给 {u['table']}()，由那边调用" if u.get("by_call") else
                      f"{at} 把它赋给 {u.get('table') or '函数指针'}，要看指针在哪里被调用" if u["func"] else
                      f"登记在 {u.get('table') or '表'}（{at}），没有找到这张表在哪里被使用")
    order = {ACTIVE: 0, UNKNOWN: 1, INACTIVE: 2}
    callers = sorted(found, key=lambda u: (order[u["state"]], not u["outside"], u["file"], u["line"]))
    return {"name": name, "file": rel(s.path), "line": line, "static": static, "state": state, **({"why": why} if why else {}),
            "scope": scope if state != INACTIVE else "", "dead": dead,
            "callers": [{**u, "file": rel(u["file"])} for u in callers], **({"vector": vector} if vector else {}),
            "callees": [{**c, "outside": not inside(c["file"]), "file": rel(c["file"])}
                        for c in (callees(pr, s, block, known) if state != INACTIVE else [])],
            "review": review}


def summary(functions: list[dict]) -> dict:
    built = [f for f in functions if f["state"] != INACTIVE]
    return {"functions": len(functions), "not_compiled": len(functions) - len(built),
            "external": sum(f["scope"] == "External" for f in built), "internal": sum(f["scope"] == "Internal" for f in built),
            "dead": sum(f["dead"] for f in built), "review": sum(bool(f["review"]) for f in built)}


# ------------------------------------------------------------------ the document against the table
def static_edges(text: str) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """({node: label}, {(from, to)}) of the static diagram (the mermaid block of 2.4.1)."""
    m = re.search(r"^#+[^\n]*2\.4\.1[^\n]*\n(.*?)(?=^#+ )", text, re.S | re.M)
    blocks = re.findall(r"```mermaid\s*\n(.*?)```", m[1] if m else "", re.S)
    labels, edges = {}, set()
    node = r"([A-Za-z_]\w*)\s*(?:(?:\[\[|\[\(|\(\[|\(\(|\[|\(|\{)\s*\"?(.*?)\"?\s*(?:\]\]|\)\]|\]\)|\)\)|\]|\)|\}))?"
    for line in "\n".join(blocks).splitlines():
        line = re.sub(r"%%.*", "", line).strip()
        if not line or re.match(r"(flowchart|graph|subgraph|end\b|style|class|linkStyle|direction|click)", line):
            continue
        parts = re.split(r"\s*(?:<?-->|<?-\.+->|<?==>|---)\s*(?:\|[^|]*\|\s*)?|\s*--\s+[^->|]+?\s+-->\s*", line)
        ids = []
        for part in parts:
            group = []
            for p in re.split(r"\s+&\s+", part):
                n = re.match(node, p.strip())
                if n:
                    group.append(n[1])
                    if n[2] is not None or n[1] not in labels:
                        labels[n[1]] = n[2] if n[2] is not None else n[1]
            ids.append(group)
        for a, b in zip(ids, ids[1:]):
            edges |= {(x, y) for x in a for y in b}
    return labels, edges


def check(md: Path, graph: dict) -> tuple[list[str], list[str]]:
    """(differences, hints). A function that needs review is no difference: what the document says there is taken."""
    from trace_common import col, iter_tables, plain
    text = md.read_text(encoding="utf-8", errors="replace")
    rows: dict[str, str] = {}
    for header, body in iter_tables(text):
        ui, ni = col(header, r"^unit\s*id"), col(header, r"^unit\s*name")
        si = col(header, r"external\s*/?\s*internal|scope")
        if ui is None or ni is None or si is None or col(header, r"sad\s*component") is not None:
            continue
        for r in body:
            if max(ui, ni, si) < len(r) and plain(r[ui]):
                w = WORD.search(plain(r[ni]))
                if w:
                    rows[w[0]] = plain(r[si])
        break
    if not rows:
        return ["没有读到 2.4.2 单元总览表（Unit ID / Unit name / External/Internal Function）"], []
    by: dict[str, list[dict]] = {}
    for f in graph["functions"]:
        by.setdefault(f["name"], []).append(f)
    bad, hints = [], []
    labels, edges = static_edges(text)
    named = {name: {n for n, lab in labels.items() if re.search(rf"\b{re.escape(name)}\b", lab)} for name in by}
    inside = set().union(*named.values()) if named else set()
    where = lambda u: f"{u['file']}:{u['line']}" + (f"（{u['func']}）" if u.get("func") else "")  # noqa: E731
    for name, fs in by.items():
        built = [f for f in fs if f["state"] != INACTIVE]
        said = rows.get(name, "")
        if not built:
            if name in rows:
                bad.append(f"{name}：源码里没有编译（{fs[0].get('why', '')}），总览表却列为单元")
            continue
        f = built[0]
        if name not in rows:
            if not f["dead"] and not f["review"] and f["state"] == ACTIVE:
                bad.append(f"{name}：{f['file']}:{f['line']} 有这个函数并且在使用，总览表里没有")
            continue
        if len(built) > 1:
            continue                                     # the same static name in two files: not told apart by the table
        want = f["scope"]
        if want and said and want.lower() not in said.lower():
            u = next((c for c in f["callers"] if c["state"] == ACTIVE and (c["outside"] or c.get("used_in"))), None) \
                if want == "External" else None
            why = (f"模块外有调用方 {where(u)}" if u else f"中断向量表 {f['vector']}" if f.get("vector")
                   else "static 函数" if f["static"] else "只有模块内的调用方")
            bad.append(f"{name}：总览表写 {said}，按源码是 {want}（{why}）")
        outer = [c for c in f["callers"] if c["state"] == ACTIVE and c["outside"]]
        if outer and named.get(name):
            into = {a for a, b in edges if b in named[name]}
            if not into - inside:
                bad.append(f"{name}：静态图里没有画出模块外的调用方，源码里有 " + "、".join(where(u) for u in outer[:4]))
        elif outer and labels:
            bad.append(f"{name}：静态图里没有这个对外接口")
    for f in graph["functions"]:                         # calls inside the module
        for c in f["callees"]:
            a, b = named.get(f["name"]), named.get(c["name"])
            if c["state"] == ACTIVE and not c["outside"] and a and b and c["name"] != f["name"] \
                    and not any((x, y) in edges for x in a for y in b):
                hints.append(f"静态图里没有画 {f['name']} → {c['name']}（{f['file']}:{c['line']}）")
    for name in rows:
        if name not in by and name not in graph.get("macros", []):
            bad.append(f"{name}：总览表列为单元，模块源码里没有这个函数，也没有这个宏")
    return bad, list(dict.fromkeys(hints))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--files", type=Path)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--module", type=Path, action="append", default=[])
    ap.add_argument("--root", type=Path)
    ap.add_argument("--path-map", type=Path)
    ap.add_argument("--define", action="append", default=[], metavar="NAME[=VALUE]")
    ap.add_argument("--rebuild", action="store_true", help="build the cscope index again")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--check", type=Path, metavar="SWDD.md")
    ap.add_argument("--graph", type=Path)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        if a.check:
            if not a.graph:
                ap.error("--check 需要 --graph")
            graph = json.loads(a.graph.read_text(encoding="utf-8"))
            bad, hints = check(a.check, graph)
            if a.json:
                print(json.dumps({"errors": bad, "hints": hints, "summary": graph["summary"]}, ensure_ascii=False))
            else:
                print("\n".join(["✗ " + x for x in bad] + ["  提示：" + x for x in hints]
                                or ["和调用关系表一致"]))
            return 1 if bad else 0
        if not (a.files and a.db and a.module and a.out):
            ap.error("需要 --files、--db、--module、--out")
        path_map = json.loads(a.path_map.read_text(encoding="utf-8")) if a.path_map else {}
        graph = build(a.files, a.db, a.module, a.root, path_map, a.define, a.rebuild)
        a.out.write_text(json.dumps(graph, ensure_ascii=False, indent=1), encoding="utf-8")
        n = graph["summary"]
        print(json.dumps(n) if a.json else
              f"{n['functions']} 个函数：对外 {n['external']}，对内 {n['internal']}，没有编译 {n['not_compiled']}，"
              f"死代码候选 {n['dead']}，待核对 {n['review']}")
        return 0
    except (GraphError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False) if a.json else f"错误：{e}", file=sys.stdout if a.json else sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
