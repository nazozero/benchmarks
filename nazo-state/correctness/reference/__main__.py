"""Reproduce the metadata audit and optional upstream self-tests in a disposable Redis tree."""

import argparse
import json
import subprocess
from pathlib import Path

from ..__main__ import digest
from ..proof import Campaign
from ..visibility import DEPRECATED, SYSTEM

SUITES = ("unit/type/string", "unit/type/stream-cgroups", "unit/pubsub", "unit/wait")


def inspect(root):
    upstream = {}
    private = set()
    deprecated = set()
    for file in sorted((root / "src/commands").glob("*.json")):
        for key, item in json.loads(file.read_bytes()).items():
            name = (item.get("container", "") + "|" + key).lstrip("|").upper()
            if name in upstream:
                raise ValueError("duplicate identifier " + name)
            upstream[name] = digest(file)
            if item.get("deprecated_since") or "DEPRECATED" in item.get("doc_flags", []):
                deprecated.add(name)
            if (
                "SYSCMD" in item.get("doc_flags", [])
                or "INTERNAL" in item.get("command_flags", [])
                or "internal command" in item["summary"].lower()
            ):
                private.add(name)
    if not upstream:
        raise ValueError("no upstream command metadata")
    local = set(Path(__file__).parents[1].joinpath("catalog.txt").read_text().split())
    schemas = json.loads((root / "src/commands/xpending.json").read_bytes())["XPENDING"]["reply_schema"][
        "oneOf"
    ]
    empty = [s for s in schemas if isinstance(s.get("items"), list) and s["items"][0].get("const") == 0]
    matches = any([x.get("type") for x in s["items"][1:]] == ["null"] * 3 for s in empty)
    return dict(
        upstream_count=len(upstream),
        added=sorted(upstream.keys() - local),
        removed=sorted(local - upstream.keys()),
        private=sorted(private),
        deprecated=sorted(deprecated),
        deprecation_changes=sorted(deprecated ^ DEPRECATED),
        classification_changes=sorted(private ^ SYSTEM),
        empty_pending_matches=matches,
        command_files=upstream,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--offline",action="store_true")
    p.add_argument("source", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument(
        "--run-upstream",
        action="store_true",
        help="executes the trusted reference checkout's own test runner",
    )
    args = p.parse_args()
    src = args.source.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    plan = dict(command_files={f.name:digest(f) for f in (src/"src/commands").glob("*.json")},
                source=digest(Path(__file__)), run_upstream=args.run_upstream)
    if args.run_upstream:
        argv = [
            "./runtest",
            *[arg for suite in SUITES for arg in ("--single", suite)],
            "--clients",
            "2",
            "--port",
            "21100",
            "--config",
            "unixsocket",
            '""',
        ]
        log = args.out / "upstream.log"
        paths = [
            "runtest",
            "src/redis-server",
            "src/version.h",
            *[f"tests/{suite}.tcl" for suite in SUITES],
        ]
        inputs = {k: digest(src / k) for k in paths}
        plan.update(reference_inputs=inputs,argv=argv)
    campaign = Campaign(args.out, "reference", plan, args.offline)
    data = inspect(src)
    if args.run_upstream:
        with log.open("wb") as f:
            run = subprocess.run(
                argv, cwd=src, stdout=f, stderr=subprocess.STDOUT, timeout=600, check=False
            )
        lines = log.read_text(errors="replace").splitlines()
        data["reference_only"] = dict(
            argv=argv,
            code=run.returncode,
            inputs=inputs,
            sha256=digest(log),
            ok_lines=sum(x.startswith("[ok]") for x in lines),
            completed=any("All tests passed without errors" in x for x in lines),
        )
    (args.out / "reference.json").write_text(json.dumps(data, indent=2))
    print(json.dumps({k: v for k, v in data.items() if k != "command_files"}, indent=2))
    if args.run_upstream and (run.returncode or not data["reference_only"]["completed"]):
        raise SystemExit("upstream tests did not complete successfully")
    unchanged = plan["command_files"] == {f.name:digest(f) for f in (src/"src/commands").glob("*.json")}
    campaign.finish(unchanged and all(digest(src/k)==v for k,v in plan.get("reference_inputs",{}).items()))


if __name__ == "__main__":
    main()
