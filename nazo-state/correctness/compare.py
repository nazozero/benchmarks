"""Compare RESP reports without an overall score."""

import argparse
import csv
import json
import publication
from pathlib import Path

from .gate import verify
from .proof import Campaign
from suite import digest
from .tables import render, write_csv


def persistence(runs):
    keys = sorted({key for run in runs for key in run if key.startswith("storage.")})
    return [
        [key, *[run.get(key, {}).get("status", "NOT RUN") for run in runs]]
        for key in keys
    ]


def check_contracts(plans):
    for key in ("sources", "catalog_sha256", "contract_only", "selected", "seed",
                "messages", "steps", "soak_seconds", "timeout", "deadline"):
        if any(key not in p or p[key] != plans[0][key] for p in plans):
            raise ValueError("different test contracts: " + key)
    for key, prefix in (("scenarios", "profile."), ("not_applicable", "")):
        contracts = set()
        for plan in plans:
            entries = plan["profile"].get(key, {})
            selected = {k: v for k, v in entries.items() if prefix + k in plan["selected"]}
            # Native storage modes vary. Only allow declared exclusions from
            # the bundled preset, and retain the N/A cells in the public table.
            if key == "not_applicable" and not plan.get("contract_only") and selected:
                presets = Path(__file__).with_name("presets")
                if any(plan["profile"] == json.loads(path.read_bytes()) for path in presets.glob("*.json")):
                    selected = {}
            contracts.add(json.dumps(selected, sort_keys=True))
        if len(contracts) != 1:
            raise ValueError("different test contracts: " + key)


def compare(folders, out, offline=False):
    plans = [verify(f) for f in folders]
    if len({p.get("include_internal", True) for p in plans}) > 1:
        raise ValueError("do not mix public and internal reports")
    if len({(p.get("include_lua", True), p.get("minimal", True)) for p in plans}) > 1:
        raise ValueError("incompatible scripting or module scope")
    check_contracts(plans)
    names = [p["label"] for p in plans]
    if len(set(names)) != len(names):
        raise ValueError("use --label for distinct column names")
    out.mkdir(parents=True, exist_ok=False)
    eligible = all(p.get("kind")=="correctness" and
                   json.loads((folder/"verification.json").read_bytes())["publishable"]
                   for folder,p in zip(folders,plans))
    inputs = [digest(f/"COMPLETE.json") for f in folders] if eligible else []
    scope = dict(contract_only=plans[0]["contract_only"], lua=plans[0].get("include_lua",True),
                 minimal=plans[0].get("minimal",True),internal=plans[0].get("include_internal",True),
                 only=[p["label"] for p in plans if p.get("only")],
                 external=any(p.get("sentinel_bin") for p in plans))
    campaign = Campaign(out, "comparison",
        dict(names=names, inputs=inputs, scope=scope, binaries=[p["binary_sha256"] for p in plans],
             plans=[digest(f/"plan.json") for f in folders]), offline or not eligible)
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
        scope,
    )
    if eligible:
        for folder, checksum in zip(folders, inputs):
            verify(folder, formal=True)
            if digest(folder/"COMPLETE.json") != checksum:
                raise ValueError("comparison input changed")
    campaign.finish(eligible, folders)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--publish", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("folders", nargs="+", type=Path)
    args = p.parse_args()
    if args.publish and args.offline:
        p.error("--publish requires online verification")
    compare(args.folders, args.out, args.offline)
    if args.publish:
        publication.submit(args.out/"public")
