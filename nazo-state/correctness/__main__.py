"""Offline-friendly Linux runner. All test keys are synthetic."""

import argparse
import collections
import csv
import hashlib
import json
import signal
import time
import traceback
from pathlib import Path

from . import (  # noqa: F401
    blocking,
    commands,
    concurrency,
    extensions,
    pubsub,
    remaining,
    soak,
    storage,
    streams,
    topology_cases,
)
from .harness import CASES, Unverified, server
from .lab import topology
from .wire import ReplyError, Trace


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inventory(t):
    def names(rows):
        for row in rows:
            if row:
                yield row[0].decode().upper()
                if len(row) > 9:
                    yield from names(row[9])

    result = sorted(set(names(t.db("COMMAND"))))
    if not result or "GET" not in result:
        raise AssertionError("empty or incomplete COMMAND")
    return result


def run_case(options, name, fn, targets):
    folder = options.out / name
    folder.mkdir()
    trace = Trace(folder / "events.jsonl")
    start = time.monotonic()
    result = dict(name=name, targets=sorted(targets), status="PASS")
    try:
        signal.alarm(options.deadline)
        factory = topology if getattr(fn, "needs_lab", False) else server
        with factory(options, folder, trace) as t:
            value = fn(t)
            if value is not None:
                result["value"] = value
    except Exception as exc:
        status = "ERROR"
        if isinstance(exc, AssertionError):
            status = "INCORRECT"
        elif isinstance(exc, Unverified):
            status = "UNVERIFIED"
        elif isinstance(exc, ReplyError):
            status = (
                "UNSUPPORTED"
                if any(
                    x in str(exc).lower()
                    for x in ("unknown command", "unknown subcommand", "unsupported command")
                )
                else "REJECTED"
            )
        result.update(status=status, error=str(exc)[:1200])
        (folder / "failure.txt").write_text(traceback.format_exc())
    finally:
        signal.alarm(0)
        trace.out.close()
    reached = {b"|".join(a[:i]).decode(errors="replace") for a in trace.commands for i in (1, 2)}
    result["exercised"] = sorted(targets & reached)
    if result["status"] == "PASS" and targets - reached:
        result.update(status="ERROR", error="missing target " + str(targets - reached))
    result["seconds"] = round(time.monotonic() - start, 4)
    (folder / "result.json").write_text(json.dumps(result, indent=2))
    print(name, result["status"], result.get("error", "")[:150], flush=True)
    return result


def coverage(declared, results, catalog):
    for cmd in sorted(declared | catalog | set().union(*(set(r["targets"]) for r in results))):
        relevant = [r for r in results if cmd in r["targets"]]
        reached = [r for r in relevant if cmd in r["exercised"]]
        passed = [r for r in reached if r["status"] == "PASS"]
        status = "UNTESTED"
        if reached:
            status = "PASS" if len(passed) == len(relevant) else "PARTIAL" if passed else "REVIEW"
        yield [
            cmd,
            cmd in declared,
            status,
            len(relevant),
            len(reached),
            len(passed),
            " ".join(r["name"] for r in relevant if r not in passed),
        ]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=20261220)
    p.add_argument("--messages", type=int, default=256)
    p.add_argument("--soak-seconds", type=int, default=300)
    p.add_argument("--engine", choices=["auto", "nazo", "redis", "valkey"], default="auto")
    p.add_argument("--steps", type=int, default=500)
    p.add_argument("--timeout", type=float, default=5)
    p.add_argument("--deadline", type=int, default=480, help="per case, seconds")
    p.add_argument("--only", action="append", default=[])
    p.add_argument("--require-complete", action="store_true")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    o = p.parse_args()
    if o.argv[:1] == ["--"]:
        o.argv.pop(0)
    if not o.argv or not Path(o.argv[0]).is_absolute() or "{port}" not in " ".join(o.argv):
        p.error("provide absolute foreground executable with {port}")
    if o.messages < 4 or o.steps < 9 or min(o.timeout, o.deadline, o.soak_seconds) <= 0:
        p.error("messages >=4, steps >=9, other limits positive")
    selected = {k: v for k, v in CASES.items() if not o.only or k.startswith(tuple(o.only))}
    if not selected or (o.only and o.require_complete):
        p.error("empty selection or strict coverage with filters")
    o.out.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).parent
    binary = Path(o.argv[0])
    meta = dict(
        vars(o),
        out=str(o.out),
        binary_sha256=digest(binary),
        sources={
            f.name: digest(f)
            for f in sorted([*root.glob("*.py"), root / "disk_fault.c", root / "gaps.txt"])
        },
        selected=sorted(selected),
    )
    catalog = root / "catalog.txt"
    meta["catalog_sha256"] = digest(catalog)
    (o.out / "plan.json").write_text(json.dumps(meta, indent=2))

    def expire(*_):
        raise TimeoutError("case deadline")

    signal.signal(signal.SIGALRM, expire)
    inv = run_case(o, "inventory", inventory, {"COMMAND"})
    results = [inv] + [run_case(o, name, *selected[name]) for name in sorted(selected)]
    rows = list(coverage(set(inv.get("value", [])), results, set(catalog.read_text().split())))
    with (o.out / "coverage.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["command", "declared", "status", "planned", "reached", "passed", "open_cases"])
        w.writerows(rows)
    summary = dict(
        cases=collections.Counter(r["status"] for r in results),
        commands=collections.Counter(row[2] for row in rows),
        unchanged=digest(binary) == meta["binary_sha256"],
    )
    print(json.dumps(summary))
    (o.out / "summary.json").write_text(json.dumps(summary, indent=2))
    hashes = {str(f.relative_to(o.out)): digest(f) for f in sorted(o.out.rglob("*")) if f.is_file()}
    (o.out / "SHA256.json").write_text(json.dumps(hashes, indent=2))
    return int(
        not summary["unchanged"]
        or any(r["status"] != "PASS" for r in results)
        or o.require_complete
        and any(row[2] != "PASS" for row in rows)
    )


if __name__ == "__main__":
    raise SystemExit(main())
