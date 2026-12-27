"""Offline-friendly Linux runner. All test keys are synthetic."""

import argparse
import collections
import hashlib
import json
import publication
import signal
import time
import traceback
from pathlib import Path

from . import (  # noqa: F401
    blocking,
    commands,
    concurrency,
    extensions,
    negative,
    oracles,
    pubsub,
    remaining,
    soak,
    storage,
    streams,
    topology_cases,
    tls,
)
from .features import arguments, modules, verify_files
from .harness import CASES, Unverified, server
from .lab import topology
from .profiles import ADAPTERS, applicability, configure
from .proof import Campaign
from .tables import report
from .visibility import selected_case, visible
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
    if not result:
        raise AssertionError("empty COMMAND")
    return [cmd for cmd in result if visible(t.options, cmd)]


def run_case(options, name, fn, targets):
    folder = options.out / name
    folder.mkdir()
    trace = Trace(folder / "events.jsonl")
    start = time.monotonic()
    result = dict(name=name, targets=sorted(targets), status="PASS")
    skip = applicability(options, name)
    if skip:
        trace.out.close()
        result.update(status=skip[0], error=skip[1], seconds=0, exercised=[])
        (folder / "result.json").write_text(json.dumps(result, indent=2))
        print(name, *skip, flush=True)
        return result
    try:
        signal.alarm(options.deadline)
        factory = topology if getattr(fn, "needs_lab", False) else server
        if getattr(fn, "tls_fixture", False):
            factory = tls.tls_server
        with factory(options, folder, trace) as t:
            value = fn(t)
            if value is not None:
                result["value"] = value
    except Exception as exc:
        status = "ERROR"
        if isinstance(exc, AssertionError):
            status = "FAIL"
        elif isinstance(exc, Unverified):
            status = "UNVERIFIED"
        elif isinstance(exc, ReplyError):
            status = (
                "UNSUPPORTED"
                if any(
                    x in str(exc).lower()
                    for x in (
                        "unknown command",
                        "unknown subcommand",
                        "unsupported command",
                    )
                )
                else "REJECTED"
            )
        if isinstance(exc, ReplyError) and hasattr(exc, "request"):
            result["rejected_request"] = exc.request
        result.update(status=status, error=str(exc)[:1200])
        (folder / "failure.txt").write_text(traceback.format_exc())
    finally:
        signal.alarm(0)
        trace.out.close()
    reached = {
        b"|".join(a[:i]).decode(errors="replace")
        for a in trace.commands
        for i in (1, 2)
    }
    result["exercised"] = sorted(targets & reached)
    if result["status"] == "PASS" and targets - reached:
        result.update(status="ERROR", error="missing target " + str(targets - reached))
    result["seconds"] = round(time.monotonic() - start, 4)
    (folder / "result.json").write_text(json.dumps(result, indent=2))
    print(
        name, result["status"], ascii(result.get("error", ""))[1:-1][:150], flush=True
    )
    return result


def command_status(cmd, relevant):
    active = [r for r in relevant if r["status"] != "N/A"]
    if any(
        r["status"] == "FAIL"
        and len(r.get("targets", [])) == 1
        and cmd in r["exercised"]
        for r in active
    ):
        return "FAIL"
    if not active:
        return "N/A" if relevant else "UNTESTED"
    reached = [r for r in active if cmd in r["exercised"]]
    if not reached:
        return (
            "UNVERIFIED"
            if all(r["status"] == "UNVERIFIED" for r in active)
            else "UNTESTED"
        )
    if all(r["status"] == "PASS" for r in active):
        if all(r.get("name", "").startswith("negative.") for r in active):
            return "PARTIAL"
        return "PASS"
    if any(r["status"] == "PASS" for r in reached):
        return "PARTIAL"
    for status in ("UNSUPPORTED", "REJECTED"):
        if all(
            r["status"] == status and cmd == r.get("rejected_request") for r in reached
        ):
            return status
    if all(r["status"] == "UNVERIFIED" for r in reached):
        return "UNVERIFIED"
    return "REVIEW"


def coverage(declared, results, catalog):
    for cmd in sorted(
        (declared or set()) | catalog | set().union(*(set(r["targets"]) for r in results))
    ):
        relevant = [r for r in results if cmd in r["targets"]]
        reached = [r for r in relevant if cmd in r["exercised"]]
        passed = [r for r in reached if r["status"] == "PASS"]
        status = command_status(cmd, relevant)
        yield [
            cmd,
            cmd in declared if declared is not None else "unknown",
            status,
            len(relevant),
            len(reached),
            len(passed),
            " ".join(
                r["name"] for r in relevant if r not in passed and r["status"] != "N/A"
            ),
        ]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--publish", action="store_true", help="submit verified results to origin/gh-pages")
    p.add_argument("--offline", action="store_true", help="local diagnostics only, disable FreeTSA")
    p.add_argument("--seed", type=int, default=20261220)
    p.add_argument("--messages", type=int, default=256)
    p.add_argument("--soak-seconds", type=int, default=300)
    p.add_argument("--engine", choices=ADAPTERS)
    p.add_argument("--profile")
    p.add_argument("--contract-only", action="store_true",
                   help="run only explicit profile scenarios, without Redis discovery or presets")
    p.add_argument(
        "--include-internal",
        action="store_true",
        help="also exercise private and system commands",
    )
    p.add_argument("--sentinel-bin")
    p.add_argument("--include-lua", action="store_true")
    p.add_argument("--minimal", action="store_true", help="explicitly omit the bundle")
    p.add_argument("--module-dir")
    p.add_argument("--label")
    p.add_argument("--receipt", type=Path)
    p.add_argument("--steps", type=int, default=500)
    p.add_argument("--timeout", type=float, default=5)
    p.add_argument("--deadline", type=int, default=480, help="per case, seconds")
    p.add_argument("--only", action="append", default=[])

    p.add_argument("argv", nargs=argparse.REMAINDER)
    o = p.parse_args()
    if o.offline and o.publish:
        p.error("--publish requires online verification")
    cases = {} if o.contract_only else CASES.copy()
    configure(o, cases)
    if o.contract_only and (o.engine != "resp" or not cases):
        p.error("--contract-only requires a resp profile with scenarios")
    if o.argv[:1] == ["--"]:
        o.argv.pop(0)
    if o.sentinel_bin:
        o.sentinel_bin = str(Path(o.sentinel_bin).resolve(strict=True))
        o.sentinel_sha256 = digest(Path(o.sentinel_bin))
    if o.argv:
        o.argv[1:1] = o.profile.get("launch", [])
    if (
        not o.argv
        or not Path(o.argv[0]).is_absolute()
        or "{port}" not in " ".join(o.argv)
    ):
        p.error("provide absolute foreground executable with {port}")
    if o.messages < 4 or o.steps < 9 or min(o.timeout, o.deadline, o.soak_seconds) <= 0:
        p.error("messages >=4, steps >=9, other limits positive")
    if o.contract_only and (o.module_dir or o.profile.get("module_dir") or o.profile.get("modules")):
        p.error("use the server launch arguments for contract-only modules")
    o.modules = {} if o.contract_only else modules(
        o.argv[0],
        o.engine,
        o.module_dir or o.profile.get("module_dir"),
        o.profile.get("modules", []),
        o.minimal,
    )
    o.argv.extend(arguments(o.modules))
    selected = {k: v for k, v in cases.items() if selected_case(o, k, v[1])}
    if not selected:
        p.error("empty selection")
    o.out.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).parent
    binary = Path(o.argv[0])
    if o.receipt:
        receipt = json.loads(o.receipt.read_bytes())
        if receipt["path"] != str(binary) or receipt["files"][str(binary)] != digest(binary):
            p.error("distribution receipt mismatch")
        o.receipt = receipt
    meta = dict(
        vars(o),
        out=str(o.out),
        binary_sha256=digest(binary),
        sources={
            f.name: digest(f)
            for f in sorted(
                [*root.glob("*.py"), root / "report.html", root / "disk_fault.c", root / "gaps.txt"]
            )
        },
        selected=sorted(selected),
    )
    catalog = root / "catalog.txt"
    meta["catalog_sha256"] = digest(catalog)
    meta["sources"]["endurance/stream.py"] = digest(root/"endurance/stream.py")
    campaign = Campaign(o.out, "correctness", meta, o.offline)

    def expire(*_):
        raise TimeoutError("case deadline")

    signal.signal(signal.SIGALRM, expire)
    results = []
    declared = None
    if not o.contract_only:
        inv = run_case(o, "inventory", inventory, {"COMMAND"})
        results.append(inv)
        if inv["status"] == "PASS":
            declared = set(inv["value"])
    results.extend(run_case(o, name, *selected[name]) for name in sorted(selected))
    catalog_names = set() if o.only or o.contract_only else set(catalog.read_text().split())
    catalog_names.update(o.profile.get("commands", {}))
    catalog_names = {cmd for cmd in catalog_names if visible(o, cmd)}
    rows = list(coverage(declared, results, catalog_names))
    verify_files(o.modules)
    report(o, results, rows)
    summary = dict(
        cases=collections.Counter(r["status"] for r in results),
        commands=collections.Counter(row[2] for row in rows),
        unchanged=digest(binary) == meta["binary_sha256"]
        and (not o.sentinel_bin or digest(Path(o.sentinel_bin)) == o.sentinel_sha256),
    )
    print(json.dumps(summary))
    (o.out / "summary.json").write_text(json.dumps(summary, indent=2))
    valid = summary["unchanged"] and any(r["exercised"] for r in results)
    campaign.finish(valid)
    if o.publish:
        publication.submit(o.out/"public")
    return int(not valid)


if __name__ == "__main__":
    raise SystemExit(main())
