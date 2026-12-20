"""Recovery oracles distinguish process death, write rejection and sync failure."""

import hashlib
import json
import os
import select
import subprocess
from pathlib import Path

from .harness import Unverified, eventually
from .lab import labcase
from .wire import ReplyError, eq, pack


def files(n):
    result = {}
    for path in sorted(n.work.rglob("*")):
        if path.is_file() and path.suffix != ".so":
            b = path.read_bytes()
            result[str(path.relative_to(n.work))] = [len(b), hashlib.sha256(b).hexdigest()]
    return result


def after_crash(n, label):
    n.stop(crash=True)
    inventory = files(n)
    (n.lab.folder / (label + ".json")).write_text(json.dumps(inventory, indent=2))
    if not any(size for size, _ in inventory.values()):
        raise AssertionError("no on-disk data after acknowledged writes")
    n.start()


def recovery(mode):
    @labcase("storage.crash-" + mode, "SET MSET INCR DEL HSET XADD XACK XPENDING")
    def check(t):
        n = t.node("db", mode)
        c = n.db
        c.check("SET gone yes", b"OK")
        c.check("DEL gone", 1)
        c.check("HSET h a 1 b 2", 2)
        c.check("XGROUP CREATE s g 0 MKSTREAM", b"OK")
        for i in (1, 2):
            c.check(("XADD", "s", i, "f", i), f"{i}-0".encode())
        eq(len(c("XREADGROUP", "GROUP", "g", "u", "STREAMS", "s", ">")[0][1]), 2)
        c.check("XACK s g 1-0", 1)
        ledger = []
        for i in range(32):
            c.check(("MSET", "x", i, "y", i), b"OK")
            c.check("INCR count", i + 1)
            ledger.append(i)
        (t.folder / "ack.json").write_text(json.dumps(ledger))
        if mode != "always":
            if t.nazo:
                c.check("NZSYNC", b"OK")
            elif mode == "everysec":
                c.check("WAITAOF 1 0 3000", [1, 0])
        after_crash(n, "disk")
        c = n.db
        c.check("MGET x y count gone", [b"31", b"31", b"32", None])
        c.check("HMGET h b a", [b"2", b"1"])
        eq(c("XPENDING", "s", "g")[0:3], [1, b"2-0", b"2-0"])
        eq(c("XPENDING", "s", "g", "-", "+", 2)[0][:2], [b"2-0", b"u"])
        c.check("XREADGROUP GROUP g u STREAMS s >", None)
        c.check("XRANGE s - +", [[b"1-0", [b"f", b"1"]], [b"2-0", [b"f", b"2"]]])


for policy in ("always", "everysec", "no"):
    recovery(policy)


@labcase("storage.checkpoint", "NZCHECKPOINT NZSYNC")
def checkpoint(t):
    n = t.node("writer", "no")
    n.db.check("SET before a", b"OK")
    n.db.check("NZCHECKPOINT", b"OK")
    n.db.check("SET after b", b"OK")
    n.db.check("NZSYNC", b"OK")
    after_crash(n, "checkpoint")
    n.db.check("MGET before after", [b"a", b"b"])


def snapshot(cmd):
    @labcase("storage." + cmd.lower(), cmd)
    def check(t):
        n = t.node("db")
        c = n.db
        c.check("SET k snapshot", b"OK")
        reply = c(cmd)
        if cmd == "SAVE":
            eq(reply, b"OK")
        else:
            eq(b"background saving started" in reply.lower(), True)
        rdb = n.work / "dump.rdb"
        eventually(lambda: rdb.is_file() and rdb.stat().st_size > 0, 10)
        eq(rdb.read_bytes().startswith((b"REDIS", b"VALKEY")), True)
        c.check("SET k volatile", b"OK")
        after_crash(n, "snapshot")
        n.db.check("GET k", b"snapshot")


for operation in ("SAVE", "BGSAVE"):
    snapshot(operation)


@labcase("storage.shutdown", "SHUTDOWN")
def shutdown(t):
    n = t.node("db", "always")
    n.db.check("SET k ack", b"OK")
    try:
        n.db("SHUTDOWN", "NOSAVE")
    except EOFError:
        pass
    eq(n.proc.wait(timeout=10), 0)
    n.start()
    n.db.check("GET k", b"ack")


@labcase("storage.waitaof", "WAITAOF")
def waitaof(t):
    n = t.node("db", "always")
    n.db.check("SET k one", b"OK")
    n.db.check("WAITAOF 1 0 2000", [1, 0])
    after_crash(n, "waitaof")
    n.db.check("GET k", b"one")


@labcase("storage.rewrite", "BGREWRITEAOF")
def rewrite(t):
    n = t.node("db", "always")
    n.db.check("SET k old", b"OK")
    eq(b"rewriting" in n.db("BGREWRITEAOF").lower(), True)
    n.db.check("SET k new", b"OK")
    eventually(lambda: b"aof_rewrite_in_progress:0" in n.db("INFO", "persistence"), 15)
    eq(b"aof_last_bgrewrite_status:ok" in n.db("INFO", "persistence"), True)
    after_crash(n, "rewrite")
    n.db.check("GET k", b"new")


def instrument(t, policy, mode):
    shim = t.root / "disk.so"
    subprocess.run(
        [
            "cc",
            "-Wall",
            "-Werror",
            "-shared",
            "-fPIC",
            str(Path(__file__).with_name("disk_fault.c")),
            "-o",
            str(shim),
        ],
        check=True,
        timeout=30,
    )
    n = t.node("db", policy, env={"LD_PRELOAD": str(shim), "TEST_DISK_FAULT": mode})
    return n


def fault(mode, policy):
    @labcase("storage.fault-" + policy + "-" + mode, "")
    def check(t):
        if not t.nazo:
            raise Unverified("inode fault adapter targets only the Nazo-State WAL")
        n = instrument(t, policy, mode)
        os.link(n.work / "state/state.wal", n.work / "fault-target")
        c = n.db
        c.check("SET durable base", b"OK")
        c.check("NZSYNC", b"OK")
        if policy == "no":
            c.check("SET pending written", b"OK")
            c.check("GET pending", b"written")
        armed = n.work / "armed"
        injected = n.work / "injected"
        armed.touch()
        if mode == "delay":
            c.send("SET", "delayed", "committed")
            eventually(injected.exists)
            eq(bool(select.select([c.sock], [], [], 0.25)[0]), False)
            armed.unlink()
            eq(c.recv(), b"OK")
            eq((n.work / "completed").exists(), True)
        else:
            op = ("NZSYNC",) if policy == "no" else ("SET", "uncertain", "value")
            suffix = ("SET", "suffix", "next-frame")
            c.log("send", op)
            c.log("send", suffix)
            c.sock.sendall(pack(op) + pack(suffix))
            eventually(injected.exists)
            try:
                reply = c.recv()
            except (EOFError, ConnectionResetError, ReplyError) as e:
                t.trace.event("failure", "rejected", str(e))
            else:
                raise AssertionError(f"success reply after injected error: {reply!r}")
            armed.unlink()
            # The fault is over. The instance must still reject writes.
            observer = n.connect()
            observer.error("SET frozen forbidden", "MISCONF")
        after_crash(n, "fault")
        n.db.check("MGET durable frozen", [b"base", None])
        suffix = n.db("GET", "suffix")
        if policy == "no" or mode != "eio":
            eq(suffix, None)
        elif suffix is not None:
            # Ordinary pipeline frames can be durable before a shared sync fails.
            eq(suffix, b"next-frame")
            n.db.check("GET uncertain", b"value")
        if mode == "delay":
            n.db.check("GET delayed", b"committed")
        if mode == "full":
            n.db.check("GET uncertain", None)
        uncertain = n.db("GET", "uncertain")
        eq(uncertain in (None, b"value"), True)
        n.db.check("SET resumed yes", b"OK")
        n.db.check("NZSYNC", b"OK")
        after_crash(n, "resumed")
        n.db.check("GET resumed", b"yes")
        return dict(
            injected=mode,
            policy=policy,
            uncertain_present=uncertain is not None,
            suffix_present=suffix is not None,
        )


for failure in ("delay", "eio", "full"):
    fault(failure, "always")
fault("eio", "no")


@labcase("storage.torn-tail", "")
def torn(t):
    if not t.nazo:
        raise Unverified("requires native WAL layout")
    n = t.node("writer", "always")
    wal = n.work / "state/state.wal"
    n.db.check("SET prefix committed", b"OK")
    prefix = wal.read_bytes()
    n.db.check("MSET x first y second", b"OK")
    n.stop(crash=True)
    original = wal.read_bytes()
    eq(original.startswith(prefix) and len(original) > len(prefix) + 1, True)
    # Construct a damaged fixture offline. Never touch live storage.
    wal.write_bytes(original[:-1])
    n.start()
    n.db.check("MGET prefix x y", [b"committed", None, None])
    eq(wal.read_bytes(), prefix)
    n.db.check("SET repaired good", b"OK")
    after_crash(n, "repaired")
    n.db.check("MGET prefix x y repaired", [b"committed", None, None, b"good"])
    return dict(prefix=len(prefix), original=len(original), removed=1)


def aof_file(n):
    paths = list((n.work / "appendonlydir").glob("*.incr.aof"))
    if len(paths) != 1 or not paths[0].stat().st_size:
        raise Unverified("expected one active incremental AOF")
    return paths[0]


def aof_fault(mode, policy="always"):
    @labcase("storage.aof-" + policy + "-" + mode, "")
    def check(t):
        n = instrument(t, policy, mode)
        c = n.db
        c.check("SET durable base", b"OK")
        if policy == "everysec":
            c.check("WAITAOF 1 0 4000", [1, 0])
        path = aof_file(n)
        os.link(path, n.work / "fault-target")
        armed = n.work / "armed"
        armed.touch()
        c.send("SET", "probe", "value")
        eventually((n.work / "injected").exists)
        if policy == "everysec":
            # An asynchronous write may already have been acknowledged.
            try:
                eq(c.recv(), b"OK")
            except ReplyError as error:
                eq(str(error).startswith("MISCONF"), True)
            eventually(lambda: b"aof_last_write_status:err" in c("INFO", "persistence"))
            n.connect().error("SET frozen forbidden", "MISCONF")
            armed.unlink()
            eventually(lambda: b"aof_last_write_status:ok" in c("INFO", "persistence"), 8)
            c.check("SET retried yes", b"OK")
            c.check("WAITAOF 1 0 4000", [1, 0])
            after_crash(n, "recovered")
            n.db.check("MGET frozen retried", [None, b"yes"])
            behavior = "reject-and-retry"
        elif mode == "delay":
            eq(bool(select.select([c.sock], [], [], 0.25)[0]), False)
            armed.unlink()
            eq(c.recv(), b"OK")
            eq((n.work / "completed").exists(), True)
            after_crash(n, "delayed")
            behavior = "wait-for-sync"
        else:
            try:
                reply = c.recv()
            except (EOFError, ConnectionResetError):
                pass
            else:
                raise AssertionError(f"unexpected reply before fail-stop {reply!r}")
            eq(n.proc.wait(timeout=5), 1)
            armed.unlink()
            n.stop()
            (t.folder / "failed.json").write_text(json.dumps(files(n), indent=2))
            n.start()
            behavior = "exit-1"
        n.db.check("GET durable", b"base")
        value = n.db("GET", "probe")
        if policy == "everysec" or mode == "delay":
            eq(value, b"value")
        elif mode == "full":
            eq(value, None)
        else:
            eq(value in (None, b"value"), True)
        n.db.check("SET resumed yes", b"OK")
        if policy == "everysec":
            n.db.check("WAITAOF 1 0 4000", [1, 0])
        after_crash(n, "resumed")
        n.db.check("MGET durable resumed frozen", [b"base", b"yes", None])
        return dict(injected=mode, policy=policy, behavior=behavior, probe_present=value is not None)


for failure in ("delay", "eio", "full"):
    aof_fault(failure)
aof_fault("full", "everysec")


@labcase("storage.aof-torn-tail", "")
def aof_tail(t):
    n = t.node("db", "always")
    n.db.check("SET prefix committed", b"OK")
    path = aof_file(n)
    size = path.stat().st_size
    n.db.check("MSET x first y second", b"OK")
    n.stop(crash=True)
    eq(path.stat().st_size > size + 2, True)
    with path.open("r+b") as f:
        f.truncate(path.stat().st_size - 2)
    n.start()
    n.db.check("MGET prefix x y", [b"committed", None, None])
    n.db.check("SET repaired good", b"OK")
    after_crash(n, "repaired")
    n.db.check("MGET prefix x y repaired", [b"committed", None, None, b"good"])
