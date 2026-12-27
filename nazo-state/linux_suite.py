"""Resolve Linux presets once, then run the public correctness comparison."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import auto
from provision_linux import prepare

CACHE = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")).resolve()
    / "resp-official"
)


def servers(names, offline=False):
    configs = {}
    for name, info in prepare(CACHE, names, offline).items():
        args = list(auto.COMMANDS[name][1])
        if name == "garnet":
            args.extend(
                ["--enable-vector-set-preview", "--device-type", "RandomAccess"]
            )
        for f in info["files"]:
            if f.endswith(".so"):
                args.extend(["--loadmodule", f])
        configs[name] = dict(
            project=name, argv=[info["path"], *args], distribution=info
        )
    return configs


def invocation(name, engine, out):
    info = engine["distribution"]
    label = name + " " + (info.get("tag") or info.get("image") or info["commit"][:12])
    cmd = [
        sys.executable,
        "-B",
        "-m",
        "correctness",
        "--include-lua",
        "--out",
        str(out / name),
        "--label",
        label,
    ]
    cmd.extend(["--receipt", str(CACHE / name / "receipt.json")])
    args = engine["argv"].copy()
    if "--loadmodule" in args:
        i = args.index("--loadmodule")
        cmd.extend(["--module-dir", str(Path(args[i + 1]).parent)])
        args = args[:i]
    if name in ("redis", "valkey", "nazo"):
        cmd.extend(["--engine", name])
    else:
        cmd.extend(
            [
                "--profile",
                str(Path(__file__).parent / "correctness/presets" / (name + ".json")),
            ]
        )
    if name == "kividb":
        args = args[:1]
    if name == "kevy":
        args.remove("--no-aof")
    if name == "garnet":
        args.append("--lua")
    if name == "keydb":
        i = args.index("--appendonly")
        del args[i : i + 2]
    return cmd + ["--"] + [a.replace("{cores}", "2") for a in args]


def compare(out, names):
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "correctness.compare",
            "--out",
            out / "comparison",
            *(out / name for name in names),
        ],
        check=True,
    )
    if not (out / "comparison/public/verification.json").is_file():
        raise RuntimeError(
            "comparison is local only: check timestamps and source reports"
        )


def supplemental(root, services):
    """Keep follow-up scopes separate from the common matrix."""
    out = root / "followup"
    names = []
    for name, engine in services.items():
        if name not in ("redis", "valkey", "nazo", "kividb"):
            continue
        out.mkdir(exist_ok=True)
        spec = json.loads(
            (
                Path(__file__).parent / "correctness/presets" / (name + ".json")
            ).read_bytes()
        )
        barriers = spec["storage"]["barriers"]
        barriers["always"] = barriers["everysec"]
        profile = out / (name + ".json")
        profile.write_text(json.dumps(spec))
        cmd = invocation(name, engine, out)
        if "--profile" in cmd:
            i = cmd.index("--profile")
            del cmd[i : i + 2]
        i = cmd.index("--")
        cmd[i:i] = [
            "--profile",
            str(profile),
            "--only",
            "tls.",
            "--only",
            "storage.basic-synced-always",
            "--only",
            "storage.crash-synced-always",
        ]
        subprocess.run(cmd, check=True)
        names.append(name)
    if names:
        compare(out, names)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--preset",
        choices=sorted(auto.COMMANDS),
        nargs="+",
        default=list(auto.COMMANDS),
    )
    parser.add_argument("--prepare-only", action="store_true")
    opts = parser.parse_args()
    services = servers(opts.preset)
    if not opts.prepare_only:
        failures = []
        for name, engine in services.items():
            if subprocess.call(invocation(name, engine, opts.root)):
                failures.append(name)
        if failures:
            raise SystemExit("incomplete: " + ", ".join(failures))
        compare(opts.root, services)
        supplemental(opts.root, services)
