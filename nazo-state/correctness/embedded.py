"""Drive the existing Rust closed-loop oracle in full-byte verify mode."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from acceptance.accept import rows_for
from acceptance.verify import check_output, sha

from .tables import render, write_csv


def matrix():
    for row in rows_for("compact", 1):
        if row["pass_name"] != "throughput":
            continue
        yield dict(
            row, pass_name="verify", warmup=0, seconds=0.25, id=row["id"].replace("throughput", "verify")
        )


def execute(binary, row, folder):
    folder.mkdir()
    with tempfile.TemporaryDirectory() as work:
        args = dict(
            engine=row["engine"],
            workload=row["work"],
            mode="memory",
            threads=row["workers"],
            keys=row["keys"],
            payload=row["payload"],
            shards=row["shards"],
            seconds=row["seconds"],
            warmup=0,
            seed=row["seed"],
            directory=work,
        )
        argv = [str(binary), "--pass", "verify"]
        for key, value in args.items():
            argv.extend(["--" + key, str(value)])
        (folder / "argv.json").write_text(json.dumps(argv))
        with (folder / "stdout.jsonl").open("xb") as out, (folder / "stderr.txt").open("xb") as err:
            subprocess.run(argv, cwd=work, stdout=out, stderr=err, timeout=120, check=True)
    data = [json.loads(s) for s in (folder / "stdout.jsonl").read_text().splitlines()]
    result = check_output(row, data, len(os.sched_getaffinity(0)))
    if result["errors"] or result["blockers"]:
        raise ValueError(str(result["errors"] + result["blockers"]))
    return data[0]["result"]["oracle"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=False)
    rows = list(matrix())
    plan = dict(binary=str(binary), sha256=sha(binary), rows=rows)
    (args.out / "plan.json").write_text(json.dumps(plan, indent=2))
    failures = []
    items = []
    for row in rows:
        folder = args.out / row["id"]
        try:
            oracle = execute(binary, row, folder)
            result = dict(status="PASS", oracle=oracle)
        except Exception as exc:
            result = dict(status="ERROR", error=str(exc))
            failures.append(row["id"])
            print(row["id"], exc, flush=True)
        items.append([row["id"], result["status"], result.get("error", "")])
        (folder / "result.json").write_text(json.dumps(result))
    head = ["case", "status", "reason"]
    write_csv(args.out / "cases.csv", head, items)
    render(args.out / "report.html", [("Native API", head, items)])
    summary = dict(cases=len(rows), failures=failures, unchanged=sha(binary) == plan["sha256"])
    (args.out / "summary.json").write_text(json.dumps(summary))
    hashes = {str(p.relative_to(args.out)): sha(p) for p in args.out.rglob("*") if p.is_file()}
    (args.out / "SHA256.json").write_text(json.dumps(hashes, indent=2))
    print(summary)
    return int(not summary["unchanged"])


if __name__ == "__main__":
    raise SystemExit(main())
