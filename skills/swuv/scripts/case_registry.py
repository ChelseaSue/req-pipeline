"""Persist case identity and retired numbers inside the existing cases.json."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

TEXT_FIELDS = ("steps", "expected", "design_method", "test_method", "precondition")


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as f:
        tmp = Path(f.name)
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def slot(case):
    return (case["unit_id"] or case["unit_name"], tuple(sorted(case["covers_branches"])))


def next_ids(cases, unit, spec):
    cfg = spec.get("id_prefix", {})
    prefix = cfg.get("case", "SUT-")
    digits = int(cfg.get("digits", 5))
    used = [int(c["case_id"][len(prefix):]) for c in cases
            if c["case_id"].startswith(prefix) and c["case_id"][len(prefix):].isdigit()]
    seq = max([int(cfg.get("start", 1)) - 1] + used) + 1
    names = [int(c["case_name"].rsplit(".", 1)[1]) for c in cases if c["unit_name"] == unit]
    if seq >= 10 ** digits:
        raise SystemExit("case ID range exhausted")
    if max(names, default=0) >= 999:
        raise SystemExit("three-digit test marker range exhausted")
    return f"{unit}.{max(names, default=0)+1:03d}", f"{prefix}{seq:0{digits}d}"


def fingerprints(model, spec):
    shared = [model.get(k) for k in ("constants", "enums")]
    shared += [spec.get(k) for k in ("defines", "include_dirs", "asil", "variant", "compile_flags", "link_flags", "build_flags")]
    return {fn["name"]: hashlib.sha256(json.dumps(
        [shared, {k: v for k, v in fn.items() if k != "chapter"}],
        ensure_ascii=False, sort_keys=True).encode()).hexdigest() for fn in model["functions"]}


def unique(rows):
    for key in ("case_id", "case_name", "slot"):
        seen = set()
        for c in rows:
            val = slot(c) if key == "slot" else c[key]
            if val in seen:
                raise SystemExit(f"ambiguous {key}: {val}, preserve baseline and resolve first")
            seen.add(val)


def assign(doc, old, model, spec, *, reconcile=False):
    """Allocate only after matching old identities. Never treat deleted slots as free."""
    previous = old["cases"]
    retired = list(old.get("retired", []))
    unique(previous)
    if (previous or retired) and old.get("component") and doc.get("component") != old["component"]:
        raise SystemExit("component differs from cases.json baseline")
    by_slot = {slot(c): c for c in previous}
    by_id = {c["case_id"]: c for c in previous}
    prior = {c["case_id"] for c in retired}
    if prior.intersection(by_id):
        raise SystemExit("retired ID in active baseline")
    fps = fingerprints(model, spec)
    rows = doc["cases"]
    if not reconcile:
        # Preserve reconciled paths and supplemental cases for unchanged units.
        kept = {c["unit_name"] for c in previous if c.get("reconciled")
                and c.get("fingerprint") == fps.get(c["unit_name"]) and c["unit_name"] in fps}
        rows[:] = [c for c in rows if c["unit_name"] not in kept]
        rows.extend(dict(c) for c in previous if c["unit_name"] in kept)
    historical = previous + retired
    prior_slots = {slot(c) for c in historical}
    prior_names = {(c["unit_name"], slot(c)[1]) for c in historical}
    allocated = list(historical)
    for case in rows:
        name = case["unit_name"]
        fp = fps[name]
        base = by_id.get(case["case_id"]) if reconcile else by_slot.get(slot(case))
        if base:
            case["case_id"] = base["case_id"]
            if name != base["unit_name"]:
                case["case_name"] = next_ids(allocated, name, spec)[0]
            else:
                case["case_name"] = base["case_name"]
        elif not reconcile:
            case["case_name"], case["case_id"] = next_ids(allocated, name, spec)
        if case["case_id"] in prior:
            raise SystemExit("retired case ID cannot be reused")
        allocated.append(case)
        changed = base and (base.get("fingerprint") != fp or slot(base) != slot(case))
        case["fingerprint"] = fp
        revived = not base and (slot(case) in prior_slots or (name, slot(case)[1]) in prior_names)
        if changed or revived or (base and base.get("text_status") == "stale"):
            case["text_status"] = "stale"
            case.pop("reviewed_fingerprint", None)
        elif base:
            for key in (*TEXT_FIELDS, "text_status", "reviewed_fingerprint"):
                if key in base:
                    case[key] = base[key]
        else:
            case["text_status"] = "draft"
            case.pop("reviewed_fingerprint", None)
        if reconcile and (not base or slot(base) != slot(case)):
            case["reconciled"] = True
        case["verdict"] = spec.get("verdict_default", "")
    unique(rows)
    live = {c["case_id"] for c in rows}
    doc["retired"] = retired + [c for c in previous if c["case_id"] not in live]


def require_review(cases, model, spec):
    if not cases:
        raise SystemExit("no cases to deliver")
    fps = fingerprints(model, spec)
    outdated = [c["case_id"] for c in cases if c["unit_name"] not in fps or
                (c.get("fingerprint") and c["fingerprint"] != fps[c["unit_name"]])]
    if outdated:
        raise SystemExit(f"model or build configuration changed, regenerate cases: {outdated[:10]}")
    pending = [c["case_id"] for c in cases if c.get("text_status") in ("draft", "stale")]
    if pending:
        raise SystemExit(f"review case text before delivery: {pending[:10]}")
