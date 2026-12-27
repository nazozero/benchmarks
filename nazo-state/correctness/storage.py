"""Recovery oracles distinguish process death, write rejection and sync failure."""

import hashlib
import json
import os
import select
import subprocess
import time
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


def after_crash(n, label, *, allow_empty=False):
    n.stop(crash=True)
    inventory = files(n)
    (n.lab.folder / (label + ".json")).write_text(json.dumps(inventory, indent=2))
    if not allow_empty and not any(size for size, _ in inventory.values()):
        raise AssertionError("no on-disk data after acknowledged writes")
    n.start()


def settings(n):
    return n.lab.options.profile["storage"]


def decode(v):
    if isinstance(v, list):
        return [decode(x) for x in v]
    return v.encode() if isinstance(v, str) else v


def barrier(n, mode, required=False):
    spec = settings(n).get("barriers", {}).get(mode)
    if not spec:
        if required:
            raise Unverified("missing explicit durability barrier")
        return

    n.db.check(spec["send"], decode(spec["expect"]))
    return spec["send"]


def log_file(n):
    paths = list(n.work.glob(settings(n)["log"]))
    if len(paths) != 1:
        raise Unverified("expected a unique active log")
    path = paths[0]
    if (
        not path.resolve().is_relative_to(n.work)
        or path.is_symlink()
        or not path.is_file()
        or not path.stat().st_size
    ):
        raise Unverified("log must be a nonempty private file")
    return path


def hit(path):
    try:
        eventually(path.exists)
    except TimeoutError as exc:
        raise Unverified("fault interception not observed") from exc


def basic(mode, synced=False):
    name = "storage.basic-" + ("synced-" if synced else "") + mode

    @labcase(name, "SET GET")
    def verify(t):
        n = t.node("basic", mode)
        ledger = {f"key{i}": f"value{i}" for i in range(16)}
        for k, v in ledger.items():
            n.db.check(("SET", k, v), b"OK")
        sync = barrier(n, mode, required=True) if synced else None
        (t.folder / "ack.json").write_text(json.dumps(ledger))
        asynchronous = not synced and mode != "always"
        after_crash(n, "disk", allow_empty=asynchronous)
        values = [n.db("GET", k) for k in ledger]
        expected = [v.encode() for v in ledger.values()]
        if asynchronous and None in values:
            kept = values.index(None)
            eq(values, expected[:kept] + [None] * (len(values) - kept))
            raise Unverified(f"unsynced SET prefix recovered: {kept}/{len(values)}")
        eq(values, expected)
        return {"explicit_sync": sync}


@labcase("storage.collections-twice", "RPUSH LPOP LRANGE SADD SREM SMEMBERS ZADD ZREM ZRANGE HSET HDEL HGETALL SET GET DEL EXISTS")
def collections_twice(t):
    """Check deletes, ordering, tied scores, binary data and post-restart writes."""
    n = t.node("collections", "always")
    for step in (1, 2):
        c = n.db
        token = b"\x00\xff " + bytes([step])
        c.check(("RPUSH", "l", "old", token), 2)
        c.check("LPOP l", b"old")
        c.check(("SADD", "s", "old", token), 2)
        c.check("SREM s old", 1)
        c.check("ZADD z 2 b 2 a 0 old", 3)
        c.check("ZREM z old", 1)
        c.check(("HSET", "h", "old", 1, "field", token), 2)
        c.check("HDEL h old", 1)
        c.check("SET gone yes", b"OK")
        c.check("DEL gone", 1)
        c.check(("SET", "v", token), b"OK")
        after_crash(n, f"collections-{step}")
        c = n.db
        c.check("GET v", token)
        c.check("EXISTS gone", 0)
        c.check("LRANGE l 0 -1", [token])
        c.check("SMEMBERS s", [token])
        c.check("ZRANGE z 0 -1 WITHSCORES", [b"a", b"2", b"b", b"2"])
        c.check("HGETALL h", [b"field", token])
        c.check("DEL l s z h", 4)


def recovered_writes(values):
    # A crash can separate MSET from INCR, but cannot split a single MSET.
    for i in range(32):
        value = str(i).encode()
        for count in (i, i + 1):
            if values == [value, value, str(count).encode() if count else None, None]:
                return i + count + 1
    raise AssertionError(f"not a prefix of MSET/INCR history: {values!r}")


def recovery(mode, synced=False):
    name = "storage.crash-" + ("synced-" if synced else "") + mode

    @labcase(name, "SET MSET INCR DEL HSET XADD XACK XPENDING")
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
        sync = barrier(n, mode, required=True) if synced else None
        asynchronous = not synced and mode != "always"
        after_crash(n, "disk", allow_empty=asynchronous)
        c = n.db
        values = c("MGET", "x", "y", "count", "gone")
        if asynchronous and values[:3] == [None, None, None]:
            # No counter writes survived. Verify the observable setup prefix.
            fields = c("HMGET", "h", "b", "a")
            entries = c("XRANGE", "s", "-", "+")
            eq(values[3] in (None, b"yes"), True)
            if fields == [None, None]:
                eq(entries, [])
                c.check("EXISTS s", 0)
            else:
                eq(values[3], None)
                eq(fields, [b"2", b"1"])
                stream = [[b"1-0", [b"f", b"1"]], [b"2-0", [b"f", b"2"]]]
                eq(entries, stream[:len(entries)])
                if c("EXISTS", "s"):
                    pending = c("XPENDING", "s", "g", "-", "+", 2)
                    ids = [row[:2] for row in pending]
                    both = [[b"1-0", b"u"], [b"2-0", b"u"]]
                    eq(ids in ([[], both, both[1:]] if len(entries) == 2 else [[]]), True)
                else:
                    eq(entries, [])
            raise Unverified("unsynced recovery stopped during setup, no MSET/INCR observed")
        kept = recovered_writes(values)
        c.check("HMGET h b a", [b"2", b"1"])
        eq(c("XPENDING", "s", "g")[0:3], [1, b"2-0", b"2-0"])
        eq(c("XPENDING", "s", "g", "-", "+", 2)[0][:2], [b"2-0", b"u"])
        c.check("XREADGROUP GROUP g u STREAMS s >", None)
        c.check("XRANGE s - +", [[b"1-0", [b"f", b"1"]], [b"2-0", [b"f", b"2"]]])
        if asynchronous and kept < 64:
            raise Unverified(f"unsynced MSET/INCR prefix recovered: {kept}/64")
        eq(kept, 64)
        return {"explicit_sync": sync}


for policy in ("always", "everysec", "no"):
    for synced in (False, True):
        recovery(policy, synced)
        basic(policy, synced)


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
        c.check("SET removed old", b"OK")
        c.check("DEL removed", 1)
        c.check("SET counter 9223372036854775807", b"OK")
        c.error("INCR counter", "ERR")
        c.check("GET counter", b"9223372036854775807")
        reply = c(cmd)
        if cmd == "SAVE":
            eq(reply, b"OK")
        else:
            eq(b"background saving started" in reply.lower(), True)
        rdb = n.work / settings(n)["snapshot"]
        eventually(lambda: rdb.is_file() and rdb.stat().st_size > 0, 10)
        if settings(n).get("magic"):
            eq(rdb.read_bytes().startswith(tuple(x.encode() for x in settings(n)["magic"])), True)
        c.check("SET k volatile", b"OK")
        after_crash(n, "snapshot")
        n.db.check("GET k", b"snapshot")
        n.db.check("GET removed", None)
        n.db.check("GET counter", b"9223372036854775807")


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


def fence(t, mode, policy):
    n = instrument(t, policy, mode)
    c = n.db
    c.check("SET durable base", b"OK")
    barrier(n, policy, required=policy == "no")
    os.link(log_file(n), n.work / "fault-target")
    if policy == "no":
        c.check("SET pending written", b"OK")
        c.check("GET pending", b"written")
    armed = n.work / "armed"
    injected = n.work / "injected"
    armed.touch()
    if mode == "delay":
        c.send("SET", "delayed", "committed")
        hit(injected)
        eq(bool(select.select([c.sock], [], [], 0.25)[0]), False)
        armed.unlink()
        eq(c.recv(), b"OK")
        eq((n.work / "completed").exists(), True)
    else:
        op = (
            tuple(settings(n)["barriers"]["no"]["send"])
            if policy == "no"
            else ("SET", "uncertain", "value")
        )
        suffix = ("SET", "suffix", "next-frame")
        c.log("send", op)
        c.log("send", suffix)
        c.sock.sendall(pack(op) + pack(suffix))
        hit(injected)
        try:
            reply = c.recv()
        except (EOFError, ConnectionResetError, ReplyError) as e:
            t.trace.event("failure", "rejected", str(e))
        else:
            raise AssertionError(f"success reply after injected error: {reply!r}")
        armed.unlink()
        # The fault is over. The instance must still reject writes.
        observer = n.connect()
        observer.error("SET frozen forbidden", settings(n).get("refusal", "MISCONF"))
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
    barrier(n, policy, required=policy == "no")
    after_crash(n, "resumed")
    n.db.check("GET resumed", b"yes")
    return dict(
        injected=mode,
        policy=policy,
        uncertain_present=uncertain is not None,
        suffix_present=suffix is not None,
    )


@labcase("storage.torn-tail", "")
def torn(t):
    n = t.node("writer", "always")
    n.db.check("SET prefix committed", b"OK")
    wal = log_file(n)
    prefix = wal.read_bytes()
    n.db.check("MSET x first y second", b"OK")
    n.stop(crash=True)
    original = wal.read_bytes()
    eq(original.startswith(prefix) and len(original) > len(prefix) + 1, True)
    # Construct a damaged fixture offline. Never touch live storage.
    cut = settings(n)["tail_bytes"]
    eq(len(original) - cut > len(prefix), True)
    if log_file(n) != wal or wal.stat().st_nlink != 1:
        raise Unverified("changed or shared log")
    wal.write_bytes(original[:-cut])
    n.start()
    n.db.check("MGET prefix x y", [b"committed", None, None])
    if settings(n).get("exact_repair"):
        eq(wal.read_bytes(), prefix)
    n.db.check("SET repaired good", b"OK")
    after_crash(n, "repaired")
    n.db.check("MGET prefix x y repaired", [b"committed", None, None, b"good"])
    return dict(prefix=len(prefix), original=len(original), removed=cut)


def fault(mode, policy="always", crash=False):
    @labcase("storage.fault-" + policy + "-" + ("crash" if crash else mode), "")
    def check(t):
        if policy == "no" or policy == "always" and t.options.profile["storage"]["failure"] == "fence":
            return fence(t, mode, policy)
        n = instrument(t, policy, mode)
        c = n.db
        c.check("SET durable base", b"OK")
        if policy == "everysec":
            barrier(n, policy, True)
            c.sock.settimeout(settings(n).get("reply_timeout", t.options.timeout))
        path = log_file(n)
        os.link(path, n.work / "fault-target")
        armed = n.work / "armed"
        armed.touch()
        observed = {}
        start = time.monotonic()
        c.send("SET", "probe", "value")
        hit(n.work / "injected")
        if policy == "everysec":
            # An asynchronous write may already have been acknowledged.
            try:
                eq(c.recv(), b"OK")
                observed["ack_while_full"] = True
            except ReplyError as error:
                eq(str(error).startswith(settings(n).get("refusal", "MISCONF")), True)
                observed["ack_while_full"] = False
            observed["reply_seconds"] = round(time.monotonic() - start, 3)
            retry = settings(n)["retry"]
            eventually(lambda: retry["failed"].encode() in c(*retry["send"]))
            n.connect().error("SET frozen forbidden", settings(n).get("refusal", "MISCONF"))
            if crash:
                if retry.get("pending") and observed["ack_while_full"]:
                    observed["sync_reply"] = c(*retry["pending"]["send"])
                # The child dies while writes are still failing. The restarted process
                # has no preload library. An ACK alone does not guarantee durability.
                after_crash(n, "while-full")
                n.db.check("MGET durable frozen", [b"base", None])
                probe = n.db("GET", "probe")
                observed["probe_present"] = probe is not None
                t.trace.event("disk", "crash-observation", observed)
                eq(probe in (None, b"value"), True)
                if "sync_reply" in observed:
                    eq(observed["sync_reply"], decode(retry["pending"]["expect"]))
                return observed
            armed.unlink()
            eventually(lambda: retry["recovered"].encode() in c(*retry["send"]), 8)
            c.check("SET retried yes", b"OK")
            barrier(n, policy, True)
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
            eq(n.proc.wait(timeout=5), settings(n).get("exit_code", 1))
            armed.unlink()
            n.stop()
            (t.folder / "failed.json").write_text(json.dumps(files(n), indent=2))
            n.start()
            behavior = f"exit-{n.proc.returncode}"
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
            barrier(n, policy, True)
        after_crash(n, "resumed")
        n.db.check("MGET durable resumed frozen", [b"base", b"yes", None])
        return dict(
            injected=mode, policy=policy, behavior=behavior, probe_present=value is not None, **observed
        )


for failure in ("delay", "eio", "full"):
    fault(failure)
fault("full", "everysec")
fault("eio", "no")

fault("full", "everysec", crash=True)


def vector_recovery(api, commands, mode):
    @labcase(f"storage.vector-{api}-{mode}", commands)
    def verify(t):
        from .vector import Index, recovered
        n = t.node("vector", mode)
        idx = Index(n.db, api, 4, audit=True)
        for i in range(8):
            idx.put(i, (8-i, i, 0, 0))
        idx.put(0, (-1, 0, 0, 0))
        idx.remove(3)
        idx.wait((1, 0, 0, 0), [1, 2, 4, 5, 6, 7, 0])
        idx.contents([3])
        if mode != "always":
            barrier(n, mode, required=True)
        after_crash(n, "vector-disk")
        idx.c = n.db
        recovered(idx)
        if mode != "always":
            barrier(n, mode, required=True)
        after_crash(n, "vector-reinsert")
        idx.c = n.db
        idx.wait((1, 0, 0, 0), [3, 1, 2, 4, 5, 6, 7, 0])
        idx.contents()
        return {"mode": mode, "api": api, "acknowledged": 11, "restarts": 2}


for _api, _commands in [
    ("vsim", "VADD VREM VSIM"),
    ("ft", "FT.CREATE FT.SEARCH HSET DEL"),
    ("idx", "IDX.CREATE IDX.QUERY HSET DEL"),
]:
    for _mode in ("always", "everysec"):
        vector_recovery(_api, _commands, _mode)


def state_recovery(mode):
    @labcase("storage.crash-prefix-" + mode, "MULTI EXEC SET GET INCR")
    def prefix(t):
        n = t.node("prefix", mode)
        for i in range(1, 17):
            n.db.check("MULTI", b"OK")
            for q in (f"SET left {i}", f"SET right {i}", "INCR count"):
                n.db.check(q, b"QUEUED")
            n.db.check("EXEC", [b"OK", b"OK", i])
        after_crash(n, "prefix", allow_empty=mode != "always")
        state = [n.db("GET", key) for key in ("left", "right", "count")]
        prefixes = [[None] * 3] + [[str(i).encode()] * 3 for i in range(1, 17)]
        if state not in prefixes:
            raise AssertionError(f"split transaction or replayed increment: {state!r}")
        kept = prefixes.index(state)
        if kept < 16 and mode != "always":
            raise Unverified(f"unsynced transaction prefix recovered: {kept}/16")
        eq(kept, 16)
        return {"transactions": kept, "explicit_sync": False}

    @labcase("storage.crash-transaction-" + mode, "MULTI EXEC DISCARD SET INCR GET")
    def transaction(t):
        n = t.node("transaction", mode)
        c = n.db
        c.check("SET counter 9223372036854775807", b"OK")
        c.check("MULTI", b"OK")
        c.check("SET discarded no", b"QUEUED")
        c.check("DISCARD", b"OK")
        c.check("MULTI", b"OK")
        for q in ("SET a left", "INCR counter", "SET b right"):
            c.check(q, b"QUEUED")
        result = c("EXEC")
        eq(len(result), 3)
        eq([result[0], result[2]], [b"OK", b"OK"])
        eq(isinstance(result[1], ReplyError) and any(
            reason in str(result[1]).lower() for reason in ("overflow", "out of range")
        ), True)

        def verify(reader, value):
            for key, expected in (("a", value), ("b", b"right"), ("counter", b"9223372036854775807"),
                                  ("discarded", None), ("queued", None)):
                reader.check(("GET", key), expected)

        verify(n.connect(), b"left")
        sync = barrier(n, mode, required=True) if mode != "always" else None
        c.check("MULTI", b"OK")
        c.check("SET queued invisible", b"QUEUED")
        c.check("DEL b", b"QUEUED")
        verify(n.connect(), b"left")
        after_crash(n, "uncommitted")
        verify(n.db, b"left")
        n.db.check("SET a resumed", b"OK")
        if sync:
            barrier(n, mode, required=True)
        after_crash(n, "resumed")
        verify(n.db, b"resumed")
        return {"explicit_sync": sync, "restarts": 2}

    @labcase("storage.crash-expiry-" + mode, "SET GET PTTL PERSIST DEL")
    def expiry(t):
        n = t.node("expiry", mode)
        c = n.db
        c.check("SET renewed old PX 1500", b"OK")
        c.check("SET renewed new", b"OK")
        c.check("SET kept value PX 1500", b"OK")
        c.check("PERSIST kept", 1)
        c.check("SET gone old", b"OK")
        c.check("DEL gone", 1)
        c.check("SET live value PX 60000", b"OK")
        c.check("SET short value PX 1500", b"OK")
        c.check("GET short", b"value")
        c.check("GET gone", None)
        c.check("PTTL renewed", -1)
        c.check("PTTL kept", -1)
        sync = barrier(n, mode, required=True) if mode != "always" else None
        start = time.monotonic()
        ttl = c("PTTL", "live")
        short = c("PTTL", "short")
        if short <= 0:
            raise Unverified("expiry window elapsed before crash")
        eq(0 < ttl <= 60000 and short <= 1500, True)
        n.stop(crash=True)
        stopped = time.monotonic()
        if stopped - start >= short / 1000:
            raise Unverified("cannot establish live key at process death")
        (t.folder / "expiry.json").write_text(json.dumps(files(n)))
        time.sleep(short / 1000 + 0.05)
        n.start()
        for step in range(2):
            reader = n.db
            for key in ("gone", "short"):
                reader.check(("GET", key), None)
                reader.check(("PTTL", key), -2)
            for key, value in (("kept", b"value"), ("renewed", b"new")):
                reader.check(("GET", key), value)
                reader.check(("PTTL", key), -1)
            reader.check("GET live", b"value")
            sent = time.monotonic()
            remaining = reader("PTTL", "live")
            end = time.monotonic()
            eq(ttl - (end - start) * 1000 - 10 <= remaining <= ttl - (sent - stopped) * 1000 + 10, True)
            if not step:
                after_crash(n, "expiry-repeat")
        return {"explicit_sync": sync, "restarts": 2, "short_ms": short,
                "initial_ms": ttl, "remaining_ms": remaining}


for _policy in ("always", "everysec", "no"):
    state_recovery(_policy)
