"""Validate the full campaign before deriving scoped publication decisions."""

import argparse
import json
from pathlib import Path

from .__main__ import CASES, coverage, digest

COMPACT = "GET SET MGET HGET HSET SISMEMBER ZSCORE LINDEX XRANGE INCR HINCRBY".split()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(folder, binary):
    folder = Path(folder)
    root = Path(__file__).parent
    manifest = json.loads((folder / "SHA256.json").read_bytes())
    hashes = {
        str(f.relative_to(folder)): digest(f)
        for f in folder.rglob("*")
        if f.is_file() and f != folder / "SHA256.json"
    }
    require(hashes == manifest, "evidence changed")
    plan = json.loads((folder / "plan.json").read_bytes())
    require(plan["binary_sha256"] == digest(binary), "different executable")
    require(json.loads((folder / "summary.json").read_bytes())["unchanged"], "changed during run")
    require(
        plan["sources"]
        == {f.name: digest(f) for f in [*root.glob("*.py"), root / "disk_fault.c", root / "gaps.txt"]},
        "suite changed",
    )
    catalog = root / "catalog.txt"
    require(digest(catalog) == plan["catalog_sha256"], "catalog changed")
    require(plan["selected"] == sorted(CASES), "partial campaign")
    results = {}
    for name in ["inventory", *sorted(CASES)]:
        result = json.loads((folder / name / "result.json").read_bytes())
        targets = CASES[name][1] if name in CASES else {"COMMAND"}
        require(result["name"] == name and result["targets"] == sorted(targets), name)
        if result["status"] == "PASS":
            require(result["exercised"] == sorted(targets), "missing target in " + name)
        results[name] = result
    require(results["inventory"]["status"] == "PASS", "no valid command inventory")
    declared = set(results["inventory"]["value"])
    rows = coverage(declared, list(results.values()), set(catalog.read_text().split()))
    return results, {r[0]: r[2] for r in rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--scope", choices=["compact", "async", "topology", "storage", "all"], default="compact"
    )
    parser.add_argument("--require", nargs="+", default=[])
    args = parser.parse_args()
    results, statuses = audit(args.folder, args.binary)
    commands = set(c.upper() for c in args.require)
    if args.scope == "compact":
        commands.update(COMPACT)
    if args.scope == "all":
        commands.update(statuses)
    blocked = {c: statuses.get(c, "MISSING") for c in sorted(commands) if statuses.get(c) != "PASS"}
    failures = {
        k: v["status"]
        for k, v in results.items()
        if v["status"] != "PASS"
        and (
            args.scope == "all"
            or args.scope == "storage"
            and k.startswith("storage.")
            or args.scope == "topology"
            and k.startswith(("replication.", "cluster.", "sentinel."))
            or args.scope == "async"
            and k.startswith(("stream.", "blocking.", "pubsub.", "soak."))
            or args.scope == "compact"
            and k.startswith(("model.", "concurrent.", "transaction."))
        )
    }
    if (
        args.scope in ("async", "all")
        and results["soak.subscriber"].get("value", {}).get("seconds", 0) < 300
    ):
        failures.setdefault("soak.subscriber", "SHORT_RUN")
    print(json.dumps(dict(scope=args.scope, commands=blocked, cases=failures), indent=2))
    return int(bool(blocked or failures))


if __name__ == "__main__":
    raise SystemExit(main())
