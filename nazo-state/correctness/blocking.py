"""Use observed waiter registration for wakeup tests; test the race separately."""

import time

from .harness import case
from .wire import ReplyError, eq


def wake(command, push, expected, after):
    name = command.split()[0]

    @case("blocking.wake-" + name.lower(), name)
    def test(t):
        w = t.client()
        w.send(*command.split())
        t.blocked(w)
        t.db.check(push, 3)
        eq(w.recv(), expected)
        t.blocked()
        for q, value in after:
            t.db.check(q, value)


left = [("LRANGE k 0 -1", [b"b", b"c"])]
right = [("LRANGE k 0 -1", [b"a", b"b"])]
push = "RPUSH k a b c"
add = "ZADD k 1 a 2 b 3 c"
wake("BLPOP empty k 0", push, [b"k", b"a"], left)
wake("BRPOP empty k 0", push, [b"k", b"c"], right)
wake("BLMOVE k dst LEFT RIGHT 0", push, b"a", left + [("LRANGE dst 0 -1", [b"a"])])
wake("BLMPOP 0 2 empty k RIGHT COUNT 2", push, [b"k", [b"c", b"b"]], [("LRANGE k 0 -1", [b"a"])])
wake("BZPOPMIN empty k 0", add, [b"k", b"a", b"1"], [("ZRANGE k 0 -1", [b"b", b"c"])])
wake("BZPOPMAX empty k 0", add, [b"k", b"c", b"3"], [("ZRANGE k 0 -1", [b"a", b"b"])])
wake(
    "BZMPOP 0 2 empty k MIN COUNT 2",
    add,
    [b"k", [[b"a", b"1"], [b"b", b"2"]]],
    [("ZRANGE k 0 -1", [b"c"])],
)


def timeout(command):
    @case("blocking.timeout-" + command.split()[0].lower(), command.split()[0])
    def test(t):
        w = t.client()
        if command.startswith("XREADGROUP"):
            t.db.check("XGROUP CREATE k g 0 MKSTREAM", b"OK")
        samples = []
        for ms in (80, 200, 450):
            args = [str(ms / 1000) if x == "0.2" else str(ms) if x == "200" else x
                    for x in command.split()]
            started = time.monotonic()
            w.send(*args)
            eq(w.recv(), None)
            elapsed = time.monotonic() - started
            samples.append({"requested_ms": ms, "observed_ms": elapsed * 1000})
            w.log("timeout", samples[-1])
            w.check("PING", b"PONG")
            if not ms - 5 <= elapsed * 1000 <= ms + 250:
                raise AssertionError(f"timeout outside tolerance: {samples}")
        # A timed-out list waiter must not consume a later write.
        if command.startswith(("BL", "BR")):
            t.db.check("RPUSH k after", 1)
            t.db.check("LPOP k", b"after")
        elif command.startswith("BZ"):
            t.db.check("ZADD k 1 after", 1)
            t.db.check("ZRANGE k 0 -1", [b"after"])
        else:
            t.db.check("XADD k 1-0 f after", b"1-0")
            t.db.check("XRANGE k - +", [[b"1-0", [b"f", b"after"]]])
            if command.startswith("XREADGROUP"):
                eq(t.db("XPENDING", "k", "g")[0], 0)
        return {"samples": samples}


for cmd in (
    "BLPOP k 0.2",
    "BRPOP k 0.2",
    "BLMOVE k d LEFT RIGHT 0.2",
    "BLMPOP 0.2 1 k LEFT",
    "BZPOPMIN k 0.2",
    "BZPOPMAX k 0.2",
    "BZMPOP 0.2 1 k MAX",
    "XREAD BLOCK 200 STREAMS k $",
    "XREADGROUP GROUP g a BLOCK 200 STREAMS k >",
):
    timeout(cmd)


@case("blocking.fifo", "BLPOP RPUSH")
def fifo(t):
    waiting = []
    for _ in range(4):
        w = t.client()
        waiting.append(w)
        w.send("BLPOP", "q", 0)
        t.blocked(*waiting)
    t.db.check("RPUSH q a b c d", 4)
    for w, value in zip(waiting, b"abcd"):
        eq(w.recv(), [b"q", bytes([value])])
    t.db.check("LLEN q", 0)
    t.blocked()


@case("blocking.disconnect", "BLPOP")
def disconnect(t):
    w = t.client()
    w.send("BLPOP", "q", 0)
    t.blocked(w)
    w.close()
    t.blocked()
    t.db.check("RPUSH q value", 1)
    t.db.check("LPOP q", b"value")


@case("blocking.unblock", "CLIENT|UNBLOCK CLIENT|ID BLPOP")
def unblock(t):
    w = t.client()
    ident = w("CLIENT", "ID")
    for mode in ("TIMEOUT", "ERROR"):
        w.send("BLPOP", "q", 0)
        t.blocked(w)
        t.db.check(("CLIENT", "UNBLOCK", ident, mode), 1)
        if mode == "TIMEOUT":
            eq(w.recv(), None)
        else:
            try:
                w.recv()
            except ReplyError as e:
                eq(str(e).split()[0], "UNBLOCKED")
            else:
                raise AssertionError("missing UNBLOCKED")
        t.db.check(("CLIENT", "UNBLOCK", ident), 0)
        w.check("PING", b"PONG")


@case("blocking.priority", "BLPOP BLMOVE")
def priority(t):
    c = t.db
    c.check("RPUSH a x", 1)
    c.check("RPUSH b y", 1)
    c.check("BLPOP b a 1", [b"b", b"y"])
    c.check("SET d bad", b"OK")
    c.error("BLMOVE a d RIGHT LEFT 1", "WRONGTYPE")
    c.check("LRANGE a 0 -1", [b"x"])


@case("blocking.registration-race", "BLPOP RPUSH")
def race(t):
    w = t.client()
    for i in range(t.options.messages):
        w.send("BLPOP", "q", 1)
        t.db.check(("RPUSH", "q", i), 1)
        eq(w.recv(), [b"q", str(i).encode()])
    t.db.check("EXISTS q", 0)


@case("blocking.exec", "MULTI EXEC BLPOP")
def transaction(t):
    c = t.db
    c.check("MULTI", b"OK")
    c.check("BLPOP absent 0", b"QUEUED")
    c.check("RPUSH absent value", b"QUEUED")
    c.check("EXEC", [None, 1])
    c.check("LPOP absent", b"value")


wake(
    "BZMOVE k dst MIN 0 COUNT 2",
    add,
    [[b"a", b"1"], [b"b", b"2"]],
    [("ZRANGE k 0 -1", [b"c"]), ("ZRANGE dst 0 -1 WITHSCORES", [b"a", b"1", b"b", b"2"])],
)
timeout("BZMOVE k dst MIN 0.2")
timeout("BLMOVEM k dst LEFT RIGHT 0.2 EXACTLY 2 BULK")


@case("blocking.exactly", "BLMOVEM")
def exactly(t):
    w = t.client()
    w.send(*"BLMOVEM k dst LEFT RIGHT 0 EXACTLY 3 BULK".split())
    t.blocked(w)
    t.db.check("RPUSH k a b", 2)
    t.blocked(w)
    t.db.check("EXISTS dst", 0)
    t.db.check("RPUSH k c", 3)
    eq(w.recv(), [b"a", b"b", b"c"])
    t.db.check("LRANGE dst 0 -1", [b"a", b"b", b"c"])
    t.db.check("EXISTS k", 0)


@case("blocking.pipeline", "BLPOP GET")
def pipeline(t):
    w = t.client()
    w.send("BLPOP", "q", 0)
    w.send("GET", "k")
    t.blocked(w)
    t.db.check("SET k after", b"OK")
    t.db.check("RPUSH q x", 1)
    eq(w.recv(), [b"q", b"x"])
    eq(w.recv(), b"after")


@case("blocking.ts-read", "TS.READ TS.ADD TS.CREATE")
def timeseries(t):
    t.db.check("TS.CREATE series", b"OK")
    w = t.client()
    w.send(*"TS.READ series - BLOCK 0 2".split())
    t.blocked(w)
    t.db.check("TS.ADD series 1 10", 1)
    t.blocked(w)
    t.db.check("TS.ADD series 2 20", 2)
    eq(w.recv(), [[1, b"10"], [2, b"20"]])
    t.blocked()


@case("blocking.multi-key-transaction", "BLPOP MULTI EXEC")
def key_order(t):
    w = t.client()
    w.send("BLPOP", "a", "b", 0)
    t.blocked(w)
    t.db.check("MULTI", b"OK")
    t.db.check("RPUSH b first", b"QUEUED")
    t.db.check("RPUSH a second", b"QUEUED")
    t.db.check("EXEC", [1, 1])
    eq(w.recv(), [b"a", b"second"])
    t.db.check("LPOP b", b"first")
    t.blocked()
