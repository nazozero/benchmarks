"""Shared, pinned module selection for isolated correctness and benchmark servers."""

import hashlib
from pathlib import Path

BUNDLES = {
    "redis": ("redisbloom.so", "redisearch.so", "rejson.so", "redistimeseries.so"),
    "valkey": ("libjson.so", "libvalkey_bloom.so", "libsearch.so", "libvalkey_ldap.so"),
}
SCRIPTING = frozenset(
    "EVAL EVALSHA EVAL_RO EVALSHA_RO SCRIPT FUNCTION FCALL FCALL_RO".split()
)


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def modules(binary, engine, directory=None, extra=(), minimal=False):
    if minimal:
        if directory or extra:
            raise ValueError("minimal mode conflicts with module settings")
        return {}
    binary = Path(binary)
    for name in BUNDLES:
        if binary.name == name + "-server" and engine not in BUNDLES:
            engine = name
    paths = []
    if engine in BUNDLES:
        suffix = "redis/modules" if engine == "redis" else "valkey"
        dirs = (
            [Path(directory)]
            if directory
            else [
                prefix / "lib" / suffix
                for prefix in binary.parents
                if prefix.name in ("usr", "local")
            ]
        )
        if not directory:
            dirs.append(Path("/usr/lib") / suffix)
        names = BUNDLES[engine]
        root = next((d for d in dirs if all((d / n).is_file() for n in names)), None)
        if not root:
            raise ValueError(
                f"missing {engine} bundle {names}: set module_dir or explicitly select minimal"
            )
        paths.extend(root / n for n in names)
    elif directory:
        raise ValueError("use explicit modules for a custom engine")
    if not isinstance(extra, (list, tuple)):
        raise ValueError("modules must be a list of paths")
    paths.extend(map(Path, extra))
    return {str(p.resolve(strict=True)): digest(p) for p in paths}


def arguments(manifest):
    return [arg for path in manifest for arg in ("--loadmodule", path)]


def verify_files(manifest):
    for path, sha in manifest.items():
        if digest(path) != sha:
            raise ValueError(f"module changed: {path}")


def verify_loaded(pid, manifest):
    if manifest:
        paths = {
            line.split(None, 5)[-1]
            for line in Path(f"/proc/{pid}/maps").read_text().splitlines()
        }
        missing = manifest.keys() - paths
        if missing:
            raise RuntimeError(f"modules not mapped: {sorted(missing)}")
