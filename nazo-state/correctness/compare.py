"""Compare RESP reports without an overall score."""

import argparse
import csv
import sys
from pathlib import Path

from .gate import verify
from .tables import render, write_csv


def persistence(runs, plans):
    common = {
        "always / delay sync": ("fault-always-delay", "aof-always-delay"),
        "always / sync EIO": ("fault-always-eio", "aof-always-eio"),
        "always / write ENOSPC": ("fault-always-full", "aof-always-full"),
        "offline torn tail": ("torn-tail", "aof-torn-tail"),
        "explicit sync + recovery": ("checkpoint", "waitaof"),
        "log compaction + recovery": ("checkpoint", "rewrite"),
    }
    for mode in ("always", "everysec", "no"):
        common["SIGKILL / " + mode] = ("crash-" + mode,) * 2
    rows = []
    for label, (wal, aof) in common.items():
        cells = []
        for run, plan in zip(runs, plans):
            if plan["engine"] == "resp":
                cells.append("UNVERIFIED")
                continue
            key = "storage." + (wal if plan["engine"] == "nazo" else aof)
            cells.append(run.get(key, {}).get("status", "NOT RUN"))
        rows.append([label, *cells, wal, aof])
    return rows


def compare(folders, out):
    plans = [verify(f) for f in folders]
    names = [p["label"] for p in plans]
    if len(set(names)) != len(names):
        raise ValueError("use --label for distinct column names")
    out.mkdir(parents=True, exist_ok=False)
    sections = []
    sources = []
    for p in plans:
        sources.append([p["label"], p["engine"], p["soak_seconds"], p["steps"], p["binary_sha256"]])
    sections.append(("Runs", ["Name", "Adapter", "Soak (s)", "Steps", "SHA256"], sources))
    if any(
        (p["sources"], p["catalog_sha256"]) != (plans[0]["sources"], plans[0]["catalog_sha256"])
        for p in plans
    ):
        print("Different suite versions. Inspect source hashes before comparing.", file=sys.stderr)
        sections.append(("Different suite versions", ["Check plan.json before comparing"], []))
    for table, key in (("cases", "case"), ("coverage", "command")):
        runs = []
        for folder in folders:
            with (folder / (table + ".csv")).open(newline="") as f:
                runs.append({r[key]: r for r in csv.DictReader(f)})
        if table == "cases":
            disk = persistence(runs, plans)
            cols = ["Observation", *names, "WAL case", "AOF case"]
            write_csv(out / "persistence.csv", cols, disk)
            sections.append(("Persistence by adapter", cols, disk))
        head = [key, *names, "Details"]
        rows = []
        for k in sorted(set().union(*runs)):
            cells = [r.get(k, {}) for r in runs]
            notes = []
            for name, c in zip(names, cells):
                note = c.get("reason") or c.get("observation") or c.get("open_cases")
                if note:
                    notes.append(name + " — " + note)
            rows.append([k, *[c.get("status", "NOT RUN") for c in cells], " · ".join(notes)])
        write_csv(out / (table + ".csv"), head, rows)
        sections.append((table.title(), head, rows))
    render(out / "report.html", sections)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("folders", nargs="+", type=Path)
    args = p.parse_args()
    compare(args.folders, args.out)
