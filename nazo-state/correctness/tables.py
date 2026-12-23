"""One result per contract. Keep errors, exclusions and missing evidence visible."""

import csv
import json
from pathlib import Path


def write_csv(path, head, rows):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(rows)


def render(path, sections, meta=None):
    template = Path(__file__).with_name("report.html").read_text(encoding="utf8")
    evidence = "../evidence.html" if Path(path).name=="index.html" else "evidence.html"
    template = template.replace("@@EVIDENCE@@", evidence)
    data = json.dumps(dict(sections=sections, meta=meta or {}), ensure_ascii=True, allow_nan=False)
    # No server-provided text is interpreted as HTML, including script end tags.
    Path(path).write_text(template.replace("@@DATA@@", data.replace("<", r"\u003c")), encoding="utf8")


def report(options, results, rows):
    external = (options.profile.get("sentinel") or {}).get("external")
    head = ["case", "status", "seconds", "reason", "targets", "exercised", "context", "observations"]
    data = [
        [
            r["name"],
            r["status"],
            r["seconds"],
            r.get("error", ""),
            " ".join(r["targets"]),
            " ".join(r["exercised"]),
            "external Sentinel" if external and r["name"].startswith("sentinel.") else "",
            json.dumps(r["value"], ensure_ascii=False) if isinstance(r.get("value"), dict) else "",
        ]
        for r in results
    ]
    write_csv(options.out / "cases.csv", head, data)
    columns = [
        "command",
        "declared",
        "status",
        "planned",
        "reached",
        "passed",
        "open_cases",
        "profile",
        "observation",
    ]
    expected = options.profile.get("commands", {})
    for row in rows:
        cmd = row[0]
        claim = expected.get(cmd, "")
        observed = ""
        if row[2] == "PASS" and claim is False:
            observed = "available despite profile"
        if row[2] == "UNSUPPORTED" and (claim is True or row[1] is True):
            observed = "declared but unavailable"
        if external and (cmd == "SENTINEL" or cmd.startswith("SENTINEL|")):
            observed = "external Sentinel"
            if row[2] == "PASS":
                row[2] = "EXTERNAL"
        row.extend([claim, observed])
    write_csv(options.out / "coverage.csv", columns, rows)
    render(
        options.out / "report.html",
        [(options.label + " / cases", head, data), ("Commands", columns, rows)],
        dict(
            label=options.label,
            contract_only=getattr(options, "contract_only", False),
            lua=options.include_lua,
            minimal=options.minimal,
            internal=options.include_internal,
            only=options.only,
            external=bool(external),
            sha=json.loads((options.out / "plan.json").read_text())["binary_sha256"],
        ),
    )
