"""Work item documents: requirements/REQ-xxx.json (requirements) and BUG-xxx.json (bug fixes), one file each.

Both kinds go through the same state machine; `kind` selects the prompts and the document-update rule.
Attachments (bug screenshots, logs, ...) live in attachments/<id>/, outside the target repository.

Only the orchestrator reads and writes these files. Writes are atomic (temp file + os.replace).
Every status change appends to the requirement's history and to runs/events.jsonl, which the
phone watcher (step 5.5) and the web front end (step 6) follow.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ID_RE = re.compile(r"^(REQ|BUG)-(\d+)\.json$")
KIND_PREFIX = {"requirement": "REQ", "bug": "BUG"}
KIND_LABEL = {"requirement": "需求", "bug": "问题"}
MAX_ATTACHMENTS, MAX_ATTACHMENT_BYTES = 20, 20 * 1024 * 1024

# ASPICE processes a work item may skip, chosen when it is created (default: none). SWE.1 / SWE.2 are the SRS / SAD
# updates of doc_update, SWE.3 / SWE.4 the SWDD and the swuv unit verification of unit_verify.
SKIP_KEYS = ("swe1", "swe2", "swe3", "swe4")
SKIP_LABEL = {"swe1": "SWE.1 软件需求", "swe2": "SWE.2 软件架构",          # short: no notes in brackets (user request
              "swe3": "SWE.3 详细设计", "swe4": "SWE.4 单元测试"}           # 2026-12-23)
SKIP_SHORT = {k: f"SWE.{k[-1]}" for k in SKIP_KEYS}


def normalize_skip(keys: Any) -> list[str]:
    """The processes to skip, in order. Accepts swe1 / SWE.1 / 1 and a comma separated string. Skipping SWE.3 also
    skips SWE.4: swuv derives its test cases from the SWDD (its scripts take the parsed SWDD as input)."""
    if isinstance(keys, str):
        keys = keys.replace("，", ",").split(",")
    picked = set()
    for k in keys or []:
        k = str(k).strip().lower().replace("swe.", "swe").replace(" ", "")
        if not k:
            continue
        k = k if k.startswith("swe") else f"swe{k}"
        if k not in SKIP_KEYS:
            raise ValueError(f"不认识的跳过项 {k}；可选：SWE.1、SWE.2、SWE.3、SWE.4")
        picked.add(k)
    if "swe3" in picked:
        picked.add("swe4")
    return [k for k in SKIP_KEYS if k in picked]


def skips(req: dict[str, Any]) -> set[str]:
    """The processes this item skips (items created before the setting existed skip none). SWE.3 implies SWE.4 even
    when the file was edited by hand."""
    s = set(req.get("skip") or []) & set(SKIP_KEYS)
    return s | {"swe4"} if "swe3" in s else s


def merges(req: dict[str, Any]) -> bool:
    """Whether the work goes into the development branch. Since 2026-12-17 decided at 验收通过 (user rule; set by
    Workflow.accept); from 2026-12-16 to 2026-12-17 chosen when the item was created; items created before that were
    all merged."""
    return req.get("merge", True) is not False


def skip_text(req: dict[str, Any]) -> str:
    """'SWE.1、SWE.4' or ''."""
    return "、".join(SKIP_SHORT[k] for k in SKIP_KEYS if k in skips(req))


def kind_of(req: dict[str, Any]) -> str:
    """"requirement" (also for files written before work items had a kind) or "bug"."""
    return req.get("kind") or "requirement"


def safe_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|,\x00-\x1f]+', "_", Path(str(name)).name).strip(" .")
    return name or "file"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


RETRY_S, RETRY_STEP_S = 5.0, 0.05


def _retry(fn: Callable[[], Any]) -> Any:
    """Run a file operation, retrying briefly on PermissionError.

    On Windows, replacing or opening a file fails with "access denied" while another process (the 软件研发工作台 page
    refreshes every 5 s, an editor, the virus scanner) has it open at that moment. Once this killed the background
    loop when it moved BUG-001 out of the queue (lesson 29); such a clash lasts milliseconds.
    """
    deadline = time.monotonic() + RETRY_S
    while True:
        try:
            return fn()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(RETRY_STEP_S)


def _read(path: Path) -> dict[str, Any]:
    return json.loads(_retry(lambda: path.read_text(encoding="utf-8")))


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        _retry(lambda: os.replace(tmp, path))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Store:
    def __init__(self, req_dir: Path, events_path: Path, listeners: list | None = None,
                 attach_dir: Path | None = None):
        self.req_dir = Path(req_dir)
        self.attach_dir = Path(attach_dir) if attach_dir else self.req_dir.parent / "attachments"
        self.listeners = list(listeners or [])     # called as fn(req, from, to, note) after each transition
        self.events_path = Path(events_path)
        self.req_dir.mkdir(parents=True, exist_ok=True)
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()     # the web API (step 6) and the loop share one process

    # ------------------------------------------------------------ basic I/O
    def path(self, rid: str) -> Path:
        return self.req_dir / f"{rid}.json"

    def load(self, rid: str) -> dict[str, Any]:
        with self._lock:
            p = self.path(rid)
            if not p.exists():
                raise KeyError(f"没有这个需求：{rid}")
            return _read(p)

    def save(self, req: dict[str, Any]) -> None:
        with self._lock:
            req["updated_at"] = now_iso()
            _atomic_write(self.path(req["id"]), json.dumps(req, ensure_ascii=False, indent=2))

    def all(self) -> list[dict[str, Any]]:
        """All work items (requirements and bugs) in submission order: the serial queue takes the oldest first."""
        with self._lock:
            items = [_read(p) for p in self.req_dir.iterdir() if ID_RE.match(p.name)]
        # created_at has one-second resolution: `seq` (one counter across both kinds) orders items of the same second
        return sorted(items, key=lambda r: (r.get("created_at", ""), r.get("seq", 0), r["id"][:3], int(r["id"][4:])))

    def _next_id(self, kind: str = "requirement") -> str:
        prefix = KIND_PREFIX[kind]
        nums = [int(m.group(2)) for p in self.req_dir.iterdir() if (m := ID_RE.match(p.name)) and m.group(1) == prefix]
        return f"{prefix}-{(max(nums) + 1) if nums else 1:03d}"

    # ------------------------------------------------------------ attachments
    @staticmethod
    def check_attachments(files: list[tuple[str, bytes]]) -> list[str]:
        problems = []
        if len(files) > MAX_ATTACHMENTS:
            problems.append(f"附件最多 {MAX_ATTACHMENTS} 个，现在有 {len(files)} 个")
        for name, data in files:
            if len(data) > MAX_ATTACHMENT_BYTES:
                problems.append(f"附件 {name} 超过 {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB")
        return problems

    def add_attachments(self, req: dict[str, Any], files: list[tuple[str, bytes]]) -> list[dict[str, Any]]:
        """Records of files added to an existing item (names unique among its attachments)."""
        existing = list(req.get("attachments") or [])
        problems = self.check_attachments([(a["name"], b"") for a in existing] + list(files))
        if problems:
            raise ValueError("；".join(problems))
        return self._save_attachments(req["id"], files, {a["name"].lower() for a in existing})

    def _save_attachments(self, rid: str, files: list[tuple[str, bytes]],
                          taken: set[str] | None = None) -> list[dict[str, Any]]:
        """Write the files to attachments/<id>/ (duplicate names get a counter). Returns their records."""
        out, used = [], set(taken or ())
        if not files:
            return out
        folder = self.attach_dir / rid
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in files:
            name = safe_filename(name)
            stem, suffix = Path(name).stem, Path(name).suffix
            n, candidate = 1, name
            while candidate.lower() in used:
                n += 1
                candidate = f"{stem}-{n}{suffix}"
            used.add(candidate.lower())
            (folder / candidate).write_bytes(data)
            out.append({"name": candidate, "file": f"{rid}/{candidate}", "size": len(data)})
        return out

    def attachment_path(self, rel: str) -> Path | None:
        """Absolute path of an attachment given as <id>/<name>, or None if it would leave the folder."""
        p = (self.attach_dir / rel).resolve()
        try:
            p.relative_to(self.attach_dir.resolve())
        except ValueError:
            return None
        return p if p.is_file() else None

    # ------------------------------------------------------------ creation and transitions
    def create(self, *, title: str, description: str, acceptance_criteria: list[str], project: str,
               source_req_id: str = "", attributes: dict[str, str] | None = None, kind: str = "requirement",
               attachments: list[tuple[str, bytes]] | None = None, skip: Any = None, merge: bool = False,
               actor: str = "frontend") -> dict[str, Any]:
        problems = self.check_attachments(attachments or [])
        if problems:
            raise ValueError("；".join(problems))
        skip = normalize_skip(skip)
        with self._lock:
            rid = self._next_id(kind)
            t = now_iso()
            seq = 1 + max((_read(p).get("seq", 0)
                           for p in self.req_dir.iterdir() if ID_RE.match(p.name)), default=0)
            req: dict[str, Any] = {
                "id": rid, "kind": kind, "seq": seq, "project": project, "title": title, "description": description,
                "acceptance_criteria": list(acceptance_criteria),
                "source_req_id": source_req_id,        # the company requirement ID (traceability), may be empty
                "attributes": dict(attributes or {}),  # other fields of the company template (type, ASIL, ...)
                "skip": skip,                          # SKIP_KEYS this item leaves out (SRS / SAD / SWDD / unit verify)
                "merge": bool(merge),                  # merged into the development branch: set when accepted with 合并
                                                       # (lesson 62); True at creation only for older items
                "status": "new", "created_at": t, "updated_at": t,
                "design": {"round": 1}, "reviews": {}, "consensus": None,
                "selected_proposal": None, "review_comment": "", "previous_rounds": [],
                "target_branch": None, "feature_branch": None, "worktree": None,
                "changed_modules": [], "artifacts": {}, "outputs": {},
                "design_deviation": "", "defect_report": "", "feedback": None, "block_reason": "",
                "counters": {"review_fail": 0, "build_fail": 0, "unit_verify_fail": 0},
                "runs": [], "history": [],
                "attachments": self._save_attachments(rid, attachments or []),
            }
            self._history(req, actor, None, "new",
                          f"{KIND_LABEL[kind]}录入" + (f"（{source_req_id}）" if source_req_id else "")
                          + (f"；跳过 {skip_text(req)}" if skip else "")
                          + ("；完成后合并进开发分支" if merge else ""))
            self.save(req)
            return req

    def transition(self, req: dict[str, Any], to: str, actor: str, note: str = "") -> None:
        with self._lock:
            frm = req["status"]
            req["status"] = to
            self._history(req, actor, frm, to, note)
            self.save(req)
        for fn in self.listeners:                    # notifications etc. must never break the pipeline
            try:
                fn(req, frm, to, note)
            except Exception:
                pass

    def _history(self, req: dict[str, Any], actor: str, frm: str | None, to: str, note: str) -> None:
        entry = {"time": now_iso(), "actor": actor, "from": frm, "to": to, "note": note}
        req["history"].append(entry)
        with open(self.events_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": req["id"], "title": req["title"], **entry}, ensure_ascii=False) + "\n")
