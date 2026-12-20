"""Compatibility entry point for evidence verification only."""

import argparse
import json
from pathlib import Path

from .__main__ import digest

COMPACT = "GET SET MGET HGET HSET SISMEMBER ZSCORE LINDEX XRANGE INCR HINCRBY".split()


def verify(folder, binary=None):
    folder = Path(folder)
    manifest = json.loads((folder / "SHA256.json").read_bytes())
    actual = {
        str(f.relative_to(folder)): digest(f)
        for f in folder.rglob("*")
        if f.is_file() and f != folder / "SHA256.json"
    }
    if actual != manifest:
        raise ValueError(f"evidence changed in {folder}")
    plan = json.loads((folder / "plan.json").read_bytes())
    if binary is not None and digest(binary) != plan["binary_sha256"]:
        raise ValueError("executable differs")
    return plan


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("binary", type=Path)
    args = p.parse_args()
    verify(args.folder, args.binary)
    print(args.folder / "report.html")
