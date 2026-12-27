"""Resolve official Linux artifacts into an isolated directory. No database starts."""

import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

from distribution import PROJECTS
from suite import digest


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def fetch(url, path, checksum=None):
    run(
        "curl",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "-fsSL",
        "--retry",
        "3",
        url,
        "-o",
        path,
    )
    if checksum is not None and digest(path) != checksum:
        raise ValueError("unexpected digest for " + url)


def latest(name):
    with urlopen(
        "https://api.github.com/repos/" + PROJECTS[name] + "/releases/latest",
        timeout=40,
    ) as f:
        return json.load(f)


def bundle(root, tag, arch):
    # Read the official image layers without running an image or requiring a daemon.
    repo = "docker.io/valkey/valkey-bundle:" + tag
    oci = root / "oci"
    run("skopeo", "copy", "docker://" + repo, "dir:" + str(oci))
    manifest = oci / "manifest.json"
    lib = "usr/lib/" + arch + "-linux-gnu/"
    for layer in json.loads(manifest.read_bytes())["layers"]:
        sha = layer["digest"].removeprefix("sha256:")
        if not re.fullmatch("[0-9a-f]{64}", sha) or digest(oci / sha) != sha:
            raise ValueError("bad Valkey layer")
        with tarfile.open(oci / sha) as t:
            for m in t:
                if (
                    m.name == "usr/local/bin/valkey-server"
                    or m.name.startswith(("usr/lib/valkey/", lib))
                    and ".so" in m.name
                ):
                    t.extract(m, root, filter="data")
    binary = root / "usr/local/bin/valkey-server"
    original = digest(binary)
    loader = (
        root
        / lib
        / ("ld-linux-x86-64.so.2" if arch == "x86_64" else "ld-linux-aarch64.so.1")
    )
    run(
        "patchelf",
        "--set-interpreter",
        loader,
        "--force-rpath",
        "--set-rpath",
        root / lib,
        binary,
    )
    return binary, dict(image=repo, manifest=digest(manifest), original=original)


def install(name, root):
    arch = platform.machine()
    debarch = {"x86_64": "amd64", "aarch64": "arm64"}[arch]
    root.mkdir(parents=True, exist_ok=True)
    if name == "nazo":
        src = root / "src"
        run(
            "git",
            "clone",
            "--depth=1",
            "-b",
            "main",
            "https://github.com/nazozero/nazo-state.git",
            src,
        )
        run("rustup", "component", "add", "llvm-tools-preview", cwd=src)
        run(
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "python",
            "-c",
            'import sys;sys.path.insert(0,"tools/pgo");import release;release.CARGO.append("--all-features");release.main()',
            "--single-tls",
            cwd=src,
        )
        return src / "target/official/tls/nazo-state-server", dict(
            commit=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=src, text=True
            ).strip(),
            features="all",
            build="official-pgo",
        )
    rel = latest(name)
    tag = rel["tag_name"]
    if not re.fullmatch(r"v?\d+(\.\d+){1,3}", tag):
        raise ValueError("not a stable tag: " + tag)
    if name == "valkey":
        return bundle(root, tag, arch)
    if name == "redis":
        import gzip

        base = "https://packages.redis.io/deb/"
        suite = "bookworm"
        fetch(
            base + f"dists/{suite}/main/binary-{debarch}/Packages.gz",
            root / "packages.gz",
        )
        records = (
            gzip.decompress((root / "packages.gz").read_bytes()).decode().split("\n\n")
        )
        sources = {}
        for package in ("redis-tools", "redis-server"):
            row = next(
                x
                for x in records
                if x.startswith("Package: " + package + "\n")
                and "\nVersion: 6:" + tag + "-" in x
            )
            fields = dict(
                line.split(": ", 1)
                for line in row.splitlines()
                if ": " in line and not line.startswith(" ")
            )
            fetch(base + fields["Filename"], root / package, fields["SHA256"])
            run("dpkg-deb", "-x", root / package, root)
            sources[fields["Filename"]] = fields["SHA256"]
        return root / "usr/bin/redis-server", dict(tag=tag, packages=sources)
    if name == "keydb":
        run(
            "git",
            "clone",
            "--depth=1",
            "--branch",
            tag,
            "https://github.com/Snapchat/KeyDB.git",
            root / "src",
        )
        run(
            "make",
            "-j" + str(min(12, len(os.sched_getaffinity(0)))),
            "BUILD_TLS=yes",
            cwd=root / "src",
        )
        return root / "src/src/keydb-server", dict(
            tag=tag,
            commit=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root / "src", text=True
            ).strip(),
        )
    target, binary = {
        "dragonfly": (f"dragonfly-{arch}.tar.gz", f"dragonfly-{arch}"),
        "garnet": (
            "linux-" + ("x64" if arch == "x86_64" else "arm64") + "-based.tar.xz",
            "GarnetServer",
        ),
        "kevy": (f"kevy-{tag}-{arch}-unknown-linux-gnu.tar.gz", "kevy"),
        "kividb": (f"kividb-full-linux-{arch}.tar.gz", "kividb"),
    }[name]
    asset = next((a for a in rel["assets"] if a["name"] == target), None)
    if not asset or not re.fullmatch("sha256:[a-f0-9]{64}", asset.get("digest") or ""):
        raise ValueError("no verified release for " + target)
    fetch(asset["browser_download_url"], root / "archive", asset["digest"][7:])
    with tarfile.open(root / "archive") as t:
        t.extractall(root, filter="data")
    (path,) = [p for p in root.rglob(binary) if p.is_file()]
    info = dict(tag=tag, archive=asset["digest"], url=asset["browser_download_url"])
    if name == "garnet":
        channel = path.parent.name.removeprefix("net")
        if not re.fullmatch(r"\d+\.\d+", channel):
            raise ValueError("unknown runtime")
        fetch("https://dot.net/v1/dotnet-install.sh", root / "runtime.sh")
        run(
            "bash",
            root / "runtime.sh",
            "--runtime",
            "dotnet",
            "--channel",
            channel,
            "--install-dir",
            root / "runtime",
        )
        info["runtime"] = (
            subprocess.check_output(
                [root / "runtime/dotnet", "--list-runtimes"], text=True
            )
            .split("[")[0]
            .strip()
        )
    return path, info


def prepare(cache, names, offline=False):
    paths = {}
    failures = {}
    for name in names:
        folder = cache / name
        receipt = folder / "receipt.json"
        try:
            if not receipt.is_file():
                if offline:
                    raise ValueError("not cached")
                cache.mkdir(parents=True, exist_ok=True)
                # Private unique path is stable for the ELF interpreter.
                dest = Path(tempfile.mkdtemp(prefix=name + "-", dir=cache))
                path, info = install(name, dest)
                modules = []
                if name in ("redis", "valkey"):
                    from correctness.features import modules as select

                    modules = list(
                        select(
                            path,
                            name,
                            dest
                            / (
                                "usr/lib/valkey"
                                if name == "valkey"
                                else "usr/lib/redis/modules"
                            ),
                        )
                    )
                info.update(
                    path=str(path), files={str(f): digest(f) for f in [path, *modules]}
                )
                if name == "garnet":
                    info["dotnet"] = str(dest / "runtime")
                folder.mkdir(exist_ok=True)
                receipt.write_text(json.dumps(info, indent=2))
            info = json.loads(receipt.read_bytes())
            if info["path"] not in info["files"] or any(
                digest(f) != sha for f, sha in info["files"].items()
            ):
                raise ValueError("artifact changed")
            if "dotnet" in info:
                os.environ["DOTNET_ROOT"] = info["dotnet"]
            paths[name] = info
        except Exception as error:
            failures[name] = str(error)
            print(name, "installation failed", repr(error), file=sys.stderr)
    if failures:
        raise RuntimeError(failures)
    return paths
