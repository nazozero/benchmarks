"""Compare RESP reports without an overall score."""

import argparse
import csv
import sys
from pathlib import Path

from .gate import verify
from .tables import render, write_csv


def persistence(runs):
    keys = sorted({key for run in runs for key in run if key.startswith("storage.")})
    return [
        [key, *[run.get(key, {}).get("status", "NOT RUN") for run in runs]]
        for key in keys
    ]


def compare(folders, out):
    plans = [verify(f) for f in folders]
    if len({p.get("include_internal", True) for p in plans}) > 1:
        raise ValueError("do not mix public and internal reports")
    if len({(p.get("include_lua", True), p.get("minimal", True)) for p in plans}) > 1:
        raise ValueError("incompatible scripting or module scope")
    names = [p["label"] for p in plans]
    if len(set(names)) != len(names):
        raise ValueError("use --label for distinct column names")
    out.mkdir(parents=True, exist_ok=False)
    sections = []
    sources = []
    for p in plans:
        sources.append(
            [
                p["label"],
                p["engine"],
                p["soak_seconds"],
                p["steps"],
                p["binary_sha256"],
                p.get("sentinel_bin") or "",
                ", ".join(Path(m).name for m in p.get("modules", {})),
            ]
        )
    sections.append(
        (
            "Runs",
            [
                "Name",
                "Adapter",
                "Soak (s)",
                "Steps",
                "SHA256",
                "External Sentinel",
                "Modules",
            ],
            sources,
        )
    )
    if any(
        (p["sources"], p["catalog_sha256"])
        != (plans[0]["sources"], plans[0]["catalog_sha256"])
        for p in plans
    ):
        print(
            "Different suite versions. Inspect source hashes before comparing.",
            file=sys.stderr,
        )
        sections.append(
            ("Different suite versions", ["Check plan.json before comparing"], [])
        )
    for table, key in (("cases", "case"), ("coverage", "command")):
        runs = []
        for folder in folders:
            with (folder / (table + ".csv")).open(newline="") as f:
                runs.append({r[key]: r for r in csv.DictReader(f)})
        if table == "cases":
            disk = persistence(runs)
            cols = ["Observation", *names]
            write_csv(out / "persistence.csv", cols, disk)
            sections.append(("Persistence by adapter", cols, disk))
        head = [key, *names, "Details"]
        rows = []
        for k in sorted(set().union(*runs)):
            cells = [r.get(k, {}) for r in runs]
            notes = []
            for name, c in zip(names, cells):
                note = c.get("reason") or c.get("observation") or c.get("open_cases")
                note = " ".join(
                    filter(None, [c.get("context"), note, c.get("observations")])
                )
                if note:
                    notes.append(name + " — " + note)
            rows.append(
                [k, *[c.get("status", "NOT RUN") for c in cells], " · ".join(notes)]
            )
        write_csv(out / (table + ".csv"), head, rows)
        sections.append((table.title(), head, rows))
    render(
        out / "report.html",
        sections,
        dict(
            lua=plans[0].get("include_lua", True),
            minimal=plans[0].get("minimal", True),
            internal=plans[0].get("include_internal", True),
            only=[p["label"] for p in plans if p.get("only")],
            external=any(p.get("sentinel_bin") for p in plans),
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("folders", nargs="+", type=Path)
    args = p.parse_args()
    compare(args.folders, args.out)
