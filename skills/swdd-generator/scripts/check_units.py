"""Check a SWDD revision against its approved predecessor. No output changes by default."""
import argparse
import json
import re
from pathlib import Path
from build_trace_matrix import parse_units

MARKER = re.compile(r"^<!-- swdd-retired: (.+) -->[ \t]*$", re.M)


def inventory(text):
    rows = parse_units(text)
    units = {name: uid for uid, name in rows}
    if not rows or len(rows) != len(units) or len(set(units.values())) != len(rows) or "" in units:
        raise ValueError("empty or ambiguous unit table")
    return units


def split(uid):
    m = re.fullmatch(r"(.+?)([0-9]+)", uid)
    if not m:
        raise ValueError(f"invalid Unit ID: {uid}")
    return m[1], int(m[2])


def check(before, after, renames):
    old = inventory(before)
    new = inventory(after)
    if not set(renames) <= old.keys() or not set(renames.values()) <= new.keys():
        raise ValueError("unresolved rename")
    mapped = {renames.get(k, k): v for k, v in old.items()}
    if len(mapped) != len(old):
        raise ValueError("ambiguous rename")
    retired = {uid for line in MARKER.findall(before) for uid in json.loads(line)}
    known = set(old.values()) | retired
    limits = {}
    for uid in known:
        prefix, n = split(uid)
        limits[prefix] = max(n, limits.get(prefix, 0))
    for name, uid in new.items():
        prefix, n = split(uid)
        if uid in retired or (name in mapped and mapped[name] != uid):
            raise ValueError(f"frozen Unit ID mismatch: {name} {uid}")
        if name not in mapped and (prefix not in limits or n <= limits[prefix]):
            raise ValueError(f"new unit must use next unused number: {uid}")
    return sorted(known - set(new.values()))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path)
    p.add_argument("current", type=Path)
    p.add_argument("--rename", action="append", default=[], metavar="OLD=NEW")
    p.add_argument("--record", action="store_true", help="persist retired IDs in current Markdown")
    args = p.parse_args()
    try:
        if args.previous.samefile(args.current):
            raise ValueError("supply a separate baseline")
        after = args.current.read_text("utf8")
        retired = check(args.previous.read_text("utf8"), after, dict(x.split("=", 1) for x in args.rename))
        if args.record and retired:
            marker = "<!-- swdd-retired: " + json.dumps(retired) + " -->"
            updated = MARKER.sub("", after).rstrip() + "\n\n" + marker + "\n"
            if after != updated:
                args.current.write_text(updated, encoding="utf8")
        elif MARKER.findall(after) != ([json.dumps(retired)] if retired else []):
            raise ValueError("retired IDs missing or inconsistent, run --record")
        print("retired:", retired)
    except (OSError, ValueError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
