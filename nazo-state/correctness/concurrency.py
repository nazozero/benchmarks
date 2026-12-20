"""Independent state machine plus bounded real-time history search."""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from .harness import case
from .wire import ReplyError, eq


def parallel(clients, operation):
    barrier = threading.Barrier(len(clients), timeout=10)

    def run(i):
        barrier.wait()
        return operation(clients[i], i)

    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        return list(pool.map(run, range(len(clients))))


@case("concurrent.nx", "SET GET GETDEL")
def nx(t):
    clients = [t.client() for _ in range(8)]
    for j in range(12):
        results = parallel(clients, lambda c, i: c("SET", "key", i, "NX"))
        eq(results.count(b"OK"), 1)
        eq(results.count(None), 7)
        winner = str(results.index(b"OK")).encode()
        t.db.check("GET key", winner)
        values = parallel(clients, lambda c, i: c("GETDEL", "key"))
        eq(values.count(winner), 1)
        eq(values.count(None), 7)
        t.db.check("GET key", None)


@case("concurrent.incr", "INCR GET")
def increment(t):
    clients = [t.client() for _ in range(4)]
    n = t.options.messages
    replies = parallel(clients, lambda c, i: [c("INCR", "k") for _ in range(n)])
    for seq in replies:
        eq(seq, sorted(seq))
    eq(sorted(sum(replies, [])), list(range(1, 4 * n + 1)))
    t.db.check("GET k", str(4 * n).encode())


@case("concurrent.snapshot", "MSET MGET")
def snapshot(t):
    t.db.check("MSET a v b v", b"OK")
    clients = [t.client() for _ in range(4)]

    def perform(c, i):
        for j in range(t.options.messages):
            if i % 2:
                value = f"{i}/{j}".encode()
                c.check(("MSET", "a", value, "b", value), b"OK")
            else:
                a, b = c("MGET", "a", "b")
                eq(a, b)
                eq(a is not None, True)

    parallel(clients, perform)


@case("transaction.watch", "WATCH UNWATCH MULTI EXEC DISCARD")
def watch(t):
    c, d = t.db, t.client()
    c.check("WATCH k", b"OK")
    d.check("SET k v", b"OK")
    c.check("MULTI", b"OK")
    c.check("DEL k", b"QUEUED")
    c.check("EXEC", None)
    c.check("GET k", b"v")
    c.check("WATCH k", b"OK")
    c.check("UNWATCH", b"OK")
    d.check("SET k 1", b"OK")
    c.check("MULTI", b"OK")
    c.check("INCR k", b"QUEUED")
    d.check("GET k", b"1")
    c.check("EXEC", [2])
    c.check("MULTI", b"OK")
    c.check("INCR k", b"QUEUED")
    c.check("DISCARD", b"OK")
    d.check("GET k", b"2")


@case("transaction.errors", "MULTI EXEC")
def tx_errors(t):
    c = t.db
    c.check("MULTI", b"OK")
    c.check("SET k v", b"QUEUED")
    c.error("SET missing", "ERR")
    c.error("EXEC", "EXECABORT")
    c.check("GET k", None)
    c.check("MULTI", b"OK")
    for q in ("SET k v", "LPUSH k wrong", "GET k"):
        c.check(q, b"QUEUED")
    a, error, b = c("EXEC")
    eq([a, b], [b"OK", b"v"])
    eq(isinstance(error, ReplyError) and str(error).startswith("WRONGTYPE"), True)


def transition(state, cmd):
    op = cmd[0]
    if op == "GET":
        return state, state
    if op == "GETDEL":
        return None, state
    if op == "DEL":
        return None, int(state is not None)
    if op == "SET":
        if len(cmd) == 4 and ((cmd[3] == "NX") == (state is not None)):
            return state, None
        return cmd[2], b"OK"
    raise ValueError(op)


def linearizable(history, final):
    """A candidate must follow every operation completed before it began."""
    before = [sum(1 << j for j, other in enumerate(history) if other[1] < row[0]) for row in history]

    @lru_cache(None)
    def search(mask, state):
        if not mask:
            return state == final
        for j, (_, _, cmd, reply) in enumerate(history):
            if not mask & (1 << j) or before[j] & mask:
                continue
            updated, expected = transition(state, cmd)
            if reply == expected and search(mask ^ (1 << j), updated):
                return True
        return False

    return search((1 << len(history)) - 1, None)


@case("concurrent.linearizable", "GET SET GETDEL DEL")
def histories(t):
    clients = [t.client() for _ in range(3)]
    for n in range(20):
        key = f"lin{n}"

        def worker(c, i, key=key):
            ops = [("SET", key, str(i).encode(), "NX"), ("GET", key), ("GETDEL" if i else "DEL", key)]
            result = []
            for op in ops:
                begin = time.monotonic_ns()
                reply = c(*op)
                result.append((begin, time.monotonic_ns(), op, reply))
            return result

        history = sum(parallel(clients, worker), [])
        final = t.db("GET", key)
        t.trace.event(-1, "history", [history, final])
        eq(linearizable(history, final), True)


@case("model.strings", "SET GET GETDEL DEL")
def differential(t):
    rng = random.Random(t.options.seed)
    state = {}
    keys = [f"k{i}" for i in range(16)]
    for step in range(t.options.steps):
        k = rng.choice(keys)
        ops = ["SET", "GET", "GETDEL", "DEL", "SET", "SET"]
        op = ops[step] if step < len(ops) else rng.choice(ops)
        cmd = (op, k)
        if op == "SET":
            cmd += (rng.randbytes(rng.choice([0, 1, 16, 255])),)
            cmd += rng.choice([(), ("NX",), ("XX",)])
        state[k], expected = transition(state.get(k), cmd)
        t.trace.event(-1, "model", [step, expected])
        t.db.check(cmd, expected)
        if step % 31 == 0:
            t.db.check(("MGET", *keys), [state.get(k) for k in keys])
    t.db.check(("MGET", *keys), [state.get(k) for k in keys])


@case("model.collections", "HSET HGET HDEL LPUSH RPUSH LPOP RPOP SADD SREM SMEMBERS LRANGE HGETALL")
def collections(t):
    rng = random.Random(t.options.seed)
    h, items, s = {}, [], set()
    c = t.db
    ops = ["HSET", "HGET", "HDEL", "LPUSH", "RPUSH", "LPOP", "RPOP", "SADD", "SREM"]
    for step in range(t.options.steps):
        op = ops[step] if step < len(ops) else rng.choice(ops)
        k = str(rng.randrange(16)).encode()
        v = rng.randbytes(8)
        if op == "HSET":
            c.check((op, "h", k, v), int(k not in h))
            h[k] = v
        elif op == "HGET":
            c.check((op, "h", k), h.get(k))
        elif op == "HDEL":
            c.check((op, "h", k), int(k in h))
            h.pop(k, None)
        elif op.endswith("PUSH"):
            items.insert(0 if op == "LPUSH" else len(items), v)
            c.check((op, "l", v), len(items))
        elif op.endswith("POP"):
            c.check((op, "l"), items.pop(0 if op == "LPOP" else -1) if items else None)
        elif op == "SADD":
            c.check((op, "s", k), int(k not in s))
            s.add(k)
        else:
            c.check((op, "s", k), int(k in s))
            s.discard(k)
        if step % 31 == 0 or step + 1 == t.options.steps:
            raw = c("HGETALL", "h")
            eq(len(raw), 2 * len(h))
            eq(dict(zip(raw[::2], raw[1::2])), h)
            c.check("LRANGE l 0 -1", items)
            eq(sorted(c("SMEMBERS", "s")), sorted(s))
