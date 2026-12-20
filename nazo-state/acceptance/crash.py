#!/usr/bin/env python3
"""Owned-child SIGKILL / acknowledged-prefix recovery; not a performance test."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
from pathlib import Path
import selectors
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import traceback


KEYS = 32
CUTS = (17, 257, 4097)
ENGINES = ("nazo", "kevy", "redis", "valkey")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] / 'nazo-state'
from accept import sources, lock, check_binding
from correctness.features import arguments, modules, verify_files


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def source_hashes():
    return sources()


def fresh_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop_owned(child):
    if child is not None and child.poll() is None:
        child.kill()
    if child is not None:
        return child.wait(timeout=10)
    return None


def spawn_server(binary, directory, log_path, manifest):
    # A startup port race cannot mutate another server: the helper checks INFO
    # process_id against this child before issuing any SET.
    port = fresh_port()
    command = [
        str(binary), "--bind", "127.0.0.1", "--port", str(port),
        "--save", "", "--protected-mode", "yes", "--daemonize", "no",
        "--loglevel", "warning", "--io-threads", "1", "--hz", "10",
        "--appendonly", "yes", "--appendfsync", "always",
        "--no-appendfsync-on-rewrite", "no", "--auto-aof-rewrite-percentage", "0", "--maxmemory", "0",
        "--maxmemory-policy", "noeviction", "--dir", str(directory),
    ]
    verify_files(manifest)
    command.extend(arguments(manifest))
    with open(log_path, "wb") as log:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, close_fds=True)
    return child, f"127.0.0.1:{port}", command


def helper_command(args, mode, engine, directory, server, address, ledger=None):
    command = [str(args.binary), mode, "--engine", engine,
               "--directory", str(directory)]
    if server is not None:
        command += ["--address", address, "--server-pid", str(server.pid)]
    if ledger is not None:
        command += ["--ledger", str(ledger)]
    return command


def observe_and_kill(writer, owner, cut, timeout, case_dir, receipt):
    """Drain every complete ACK, including ACKs buffered at the kill boundary."""
    count = 0
    last = [0] * KEYS
    pending = bytearray()
    h = hashlib.sha256()
    ready = False
    killed = False
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector, gzip.GzipFile(
        filename=str(case_dir / "writer.stdout.gz"), mode="wb", mtime=0
    ) as raw:
        selector.register(writer.stdout, selectors.EVENT_READ)
        eof = False
        while not eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"ACK/pipe drain timeout after {count} complete ACKs")
            events = selector.select(min(remaining, 1))
            for _, _ in events:
                block = os.read(writer.stdout.fileno(), 65536)
                if not block:
                    eof = True
                    break
                raw.write(block)
                h.update(block)
                pending.extend(block)
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending = bytearray(rest)
                    if line.startswith(b"READY ") and not ready and count == 0:
                        receipt["writer_configuration"] = json.loads(line[6:])
                        ready = True
                        continue
                    parts = line.split()
                    if not ready or len(parts) != 3 or parts[0] != b"ACK":
                        raise RuntimeError(f"invalid writer record: {line[:200]!r}")
                    index, sequence = int(parts[1]), int(parts[2])
                    if sequence != count + 1 or index != (sequence - 1) % KEYS:
                        raise RuntimeError(f"noncontiguous ACK: {line!r}")
                    count = sequence
                    last[index] = sequence
                    receipt["acknowledged_count"] = count
                    receipt["last_by_key"] = last
                    if not killed and count == cut:
                        if owner.poll() is not None:
                            raise RuntimeError("owning process exited before controller SIGKILL")
                        receipt["kill"] = {
                            "signal": "SIGKILL", "signal_number": signal.SIGKILL,
                            "owner_pid": owner.pid,
                            "observed_ack_count_at_signal": count, "sent_at_utc": utc(),
                        }
                        owner.kill()
                        killed = True
        receipt["writer_stdout_sha256"] = h.hexdigest()
        receipt["trailing_incomplete_record_hex"] = pending.hex()
        receipt["acknowledged_count"] = count
        receipt["last_by_key"] = last
    if not killed:
        raise RuntimeError(f"writer ended before cut {cut}; complete ACKs {count}")
    owner_rc = owner.wait(timeout=10)
    writer_rc = writer.wait(timeout=10)
    receipt["kill"]["owner_returncode"] = owner_rc
    receipt["writer_returncode"] = writer_rc
    if owner_rc != -signal.SIGKILL:
        raise RuntimeError(f"owner was not killed by SIGKILL: {owner_rc}")
    if writer is owner:
        if writer_rc != -signal.SIGKILL:
            raise RuntimeError("embedded writer survived owning-process SIGKILL")
    elif writer_rc != 1:
        raise RuntimeError(f"server client did not report expected disconnected writer: {writer_rc}")
    return {"acknowledged_count": count, "last_by_key": last}


def run_case(args, engine, cut):
    case_name = f"{engine}-ack{cut}"
    case_dir = args.out / case_name
    case_dir.mkdir()
    store_dir = args.data_root / args.out.name / case_name
    store_dir.mkdir(parents=True, exist_ok=False)
    receipt = {"engine": engine, "requested_cut": cut, "keys": KEYS,
               "payload_bytes": 256, "started_utc": utc(),
               "store_directory": str(store_dir), "verified": False}
    server = writer = recovery_server = None
    address = None
    try:
        if engine in ("redis", "valkey"):
            server, address, command = spawn_server(
                getattr(args, engine), store_dir, case_dir / "server-before.log", args.modules[engine])
            receipt["server_before"] = {"pid": server.pid, "command": command}
        command = helper_command(args, "writer", engine, store_dir, server, address)
        receipt["writer_command"] = command
        with open(case_dir / "writer.stderr", "wb") as stderr:
            writer = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=stderr,
                                      bufsize=0, close_fds=True)
        receipt["writer_pid"] = writer.pid
        ledger = observe_and_kill(writer, server or writer, cut, args.timeout,
                                  case_dir, receipt)
        ledger_path = case_dir / "acknowledged.json"
        save(ledger_path, ledger)
        # Neither writer shutdown, a graceful server command, nor a final
        # manual sync occurs between the witnessed writes and the kill.
        if engine in ("redis", "valkey"):
            recovery_server, address, command = spawn_server(
                getattr(args, engine), store_dir, case_dir / "server-reopen.log", args.modules[engine])
            receipt["server_reopen"] = {"pid": recovery_server.pid, "command": command}
        command = helper_command(args, "recover", engine, store_dir,
                                 recovery_server, address, ledger_path)
        receipt["recover_command"] = command
        with open(case_dir / "recovery.stdout.json", "wb") as stdout, open(
            case_dir / "recovery.stderr", "wb"
        ) as stderr:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=stdout,
                                    stderr=stderr, timeout=args.timeout, check=False)
        receipt["recovery_returncode"] = result.returncode
        if result.returncode:
            raise RuntimeError(f"recovery failed with status {result.returncode}")
        recovered = json.loads((case_dir / "recovery.stdout.json").read_text())
        if (recovered.get("verified") is not True or recovered.get("engine") != engine
                or recovered.get("keys") != KEYS
                or recovered.get("acknowledged_count") != ledger["acknowledged_count"]
                or len(recovered.get("recovered", [])) != KEYS):
            raise RuntimeError("invalid recovery result / different ACK ledger")
        receipt["unacknowledged_values_recovered"] = [
            entry["key"] for entry in recovered["recovered"]
            if entry["recovered_sequence"] is not None
            and entry["recovered_sequence"] > entry["acknowledged_sequence"]
        ]
        receipt["verified"] = True
    except Exception as exc:
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        (case_dir / "controller-error.txt").write_text(traceback.format_exc())
    finally:
        # Only Popen handles created in this case are signalled. This cleanup
        # is after verification/failure; it is not the recorded crash event.
        cleanup = {}
        for name, child in (("writer", writer), ("server", server),
                            ("recovery_server", recovery_server)):
            try:
                cleanup[name] = stop_owned(child)
            except Exception as exc:
                cleanup[name] = f"cleanup failed: {exc}"
                receipt["verified"] = False
                receipt.setdefault("error", cleanup[name])
        receipt["cleanup_returncodes"] = cleanup
        receipt["finished_utc"] = utc()
        receipt["data_retained"] = True
        if receipt["verified"] and not args.keep_data:
            try:
                shutil.rmtree(store_dir)
                receipt["data_retained"] = False
            except OSError as exc:
                receipt["verified"] = False
                receipt["error"] = f"successful data cleanup failed: {exc}"
        save(case_dir / "receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--reference-build", type=Path)
    parser.add_argument("--smoke", action="store_true", help="one Nazo ACK17 functional case only")
    parser.add_argument("--redis", required=True, type=Path)
    parser.add_argument("--valkey", required=True, type=Path)
    parser.add_argument("--redis-module-dir")
    parser.add_argument("--valkey-module-dir")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--data-root", type=Path, default=HERE / "data")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--keep-data", action="store_true")
    args = parser.parse_args()
    for name in ("binary", "redis", "valkey", "out", "data_root"):
        setattr(args, name, getattr(args, name).resolve())
    engines = ("nazo",) if args.smoke else ENGINES
    args.modules = {e: modules(getattr(args, e), e, getattr(args, e + "_module_dir"))
                    for e in engines if e in ("redis", "valkey")}
    cuts = (17,) if args.smoke else CUTS
    build_receipt=json.loads(args.build.read_text())
    if digest(args.binary)!=build_receipt['binaries']['acceptance-crash']['sha256']:
        raise RuntimeError('helper does not match current build receipt')
    if source_hashes()!=build_receipt['sources']:
        raise RuntimeError('source differs from build receipt')
    refs=None
    if not args.smoke:
        if args.reference_build is None:raise RuntimeError('formal crash panel requires official source build receipt')
        refs=json.loads(args.reference_build.read_text())
        pins=json.loads((HERE/'versions.json').read_text())
        for name in ['redis','valkey']:
            if refs['servers'][name]['commit']!=pins[name]['commit'] or refs['servers'][name]['binary_sha256']!=digest(getattr(args,name)):
                raise RuntimeError('server differs from pinned source build')
    args.out.mkdir(parents=True, exist_ok=False)
    args.data_root.mkdir(parents=True, exist_ok=True)
    summary = {
        "contract": "successful synchronous writes; process SIGKILL; ACK prefix recovery",
        "not_proved": ["power loss", "device cache durability", "arbitrary I/O failures",
                       "transaction crash atomicity", "latency or throughput"],
        "started_utc": utc(), "planned_cases": len(engines) * len(cuts),
        "functional_only":args.smoke,"build_receipt":build_receipt,"engines": engines, "cuts": cuts, "keys": KEYS, "cases": [],
        "python": sys.version, "source_sha256_before": source_hashes(),
        "binary": {"path": str(args.binary), "sha256": digest(args.binary)},
        "server_binaries": {},"reference_build":refs,
        "reference_build_file":None if refs is None else {"path":str(args.reference_build.resolve()),"sha256":digest(args.reference_build)},
    }
    try:
        for engine, expected in (("redis", "8.12.0"), ("valkey", "9.2.1")):
            binary = getattr(args, engine)
            version = subprocess.check_output([str(binary), "--version"],
                                              text=True, timeout=10).strip()
            if not re.search(r'(?:^|\s)v='+re.escape(expected)+r'(?=\s|$)', version):
                raise RuntimeError(f"unexpected {engine} version: {version}")
            summary["server_binaries"][engine] = {
                "modules": args.modules.get(engine, {}), "path": str(binary), "version": version, "sha256": digest(binary)}
        try:
            summary["data_filesystem"] = subprocess.check_output(
                ["findmnt", "-J", "-T", str(args.data_root)], text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            summary["filesystem_probe_error"] = str(exc)
        save(args.out / "summary.json", summary)
        for engine in engines:
            for cut in cuts:
                with lock():
                    if source_hashes()!=build_receipt['sources'] or digest(args.binary)!=build_receipt['binaries']['acceptance-crash']['sha256']:
                        raise RuntimeError('source or executable changed before crash case')
                    if any(digest(v['path'])!=v['sha256'] for v in summary['server_binaries'].values()):
                        raise RuntimeError('server executable changed before crash case')
                    receipt = run_case(args, engine, cut)
                summary["cases"].append({
                    "engine": engine, "cut": cut, "verified": receipt["verified"],
                    "acknowledged_count": receipt.get("acknowledged_count"),
                    "error": receipt.get("error"),
                    "receipt": f"{engine}-ack{cut}/receipt.json",
                })
                save(args.out / "summary.json", summary)
                print(json.dumps(summary["cases"][-1]), flush=True)
    except Exception as exc:
        summary["setup_error"] = f"{type(exc).__name__}: {exc}"
        (args.out / "controller-error.txt").write_text(traceback.format_exc())
    finally:
        summary["finished_utc"] = utc()
        summary["source_sha256_after"] = source_hashes()
        summary["helper_unchanged"] = digest(args.binary)==summary["binary"]["sha256"]
        summary["servers_unchanged"] = all(digest(v["path"])==v["sha256"] for v in summary["server_binaries"].values())
        summary["source_unchanged"] = (
            summary["source_sha256_before"] == summary["source_sha256_after"])
        summary["passed"] = sum(case["verified"] for case in summary["cases"])
        summary["failed"] = sum(not case["verified"] for case in summary["cases"])
        summary["unrun"] = summary["planned_cases"] - len(summary["cases"])
        summary["verified"] = (summary["passed"] == summary["planned_cases"]
                               and summary["source_unchanged"] and summary["helper_unchanged"] and summary["servers_unchanged"])
        save(args.out / "summary.json", summary)
    return 0 if summary["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
