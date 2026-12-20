"""One result per contract. Keep errors, exclusions and missing evidence visible."""

import csv
import html
from pathlib import Path


def write_csv(path, head, rows):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(rows)


def render(path, sections):
    with Path(path).open("w") as f:
        f.write("""<!doctype html><meta charset=utf-8><title>RESP verification</title>
<style>body{font:14px system-ui;color:#19324a;margin:3%}table{border-collapse:collapse;width:100%}
td,th{padding:6px;text-align:left;border-bottom:1px solid #dae1e8;overflow-wrap:anywhere}
th{position:sticky;top:0;background:#18354c;color:white}tr:nth-child(even){background:#f5f8fa}
td[data-s=PASS]{color:#057348}td[data-s=FAIL],td[data-s=ERROR]{color:#ba1837;font-weight:bold}
tr:hover{background:#e2eff8}</style><h1>RESP verification</h1>""")
        for title, head, rows in sections:
            f.write("<h2>" + html.escape(title) + "</h2><table><thead><tr>")
            for h in head:
                f.write("<th>" + html.escape(h) + "</th>")
            f.write("</tr></thead><tbody>")
            for row in rows:
                f.write("<tr>")
                for cell in row:
                    value = html.escape(str(cell))
                    attr = value if value in ("PASS", "FAIL", "ERROR") else ""
                    f.write(f'<td data-s="{attr}">{value}</td>')
                f.write("</tr>")
            f.write("</tbody></table>")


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
            str(r["value"]) if isinstance(r.get("value"), dict) else "",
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
        row.extend([claim, observed])
    write_csv(options.out / "coverage.csv", columns, rows)
    render(
        options.out / "report.html",
        [(options.label + " / cases", head, data), ("Commands", columns, rows)],
    )
