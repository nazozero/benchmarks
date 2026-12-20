"""No delivery claims before subscription acknowledgement or across disconnection."""

from concurrent.futures import ThreadPoolExecutor

from .harness import case, eventually
from .wire import Push, eq


def frame(c, expected, resp3=False):
    value = c.recv()
    eq(isinstance(value, Push), resp3)
    eq(value, expected)


def subscribe(c, channel=b"news", resp3=False):
    c.send("SUBSCRIBE", channel)
    frame(c, [b"subscribe", channel, 1], resp3)


def leave(c, channel=b"news", resp3=False):
    c.send("UNSUBSCRIBE", channel)
    frame(c, [b"unsubscribe", channel, 0], resp3)
    c.check("PING", b"PONG")


@case(
    "pubsub.overlap",
    "SUBSCRIBE PSUBSCRIBE PUBLISH PUBSUB|NUMSUB PUBSUB|CHANNELS PUBSUB|NUMPAT PUNSUBSCRIBE UNSUBSCRIBE",
)
def overlap(t):
    s, p = t.client(), t.db
    subscribe(s)
    subscribe(s)
    s.send("PSUBSCRIBE", "n*", "*ws")
    frame(s, [b"psubscribe", b"n*", 2])
    frame(s, [b"psubscribe", b"*ws", 3])
    p.check("PUBSUB CHANNELS n*", [b"news"])
    p.check("PUBSUB NUMSUB news other", [b"news", 1, b"other", 0])
    p.check("PUBSUB NUMPAT", 2)
    p.check("PUBLISH other ignore", 0)
    p.check("PUBLISH news v", 3)
    got = [s.recv() for _ in range(3)]
    eq(
        sorted(got),
        sorted(
            [
                [b"message", b"news", b"v"],
                [b"pmessage", b"n*", b"news", b"v"],
                [b"pmessage", b"*ws", b"news", b"v"],
            ]
        ),
    )
    s.send("PUNSUBSCRIBE", "n*", "*ws")
    frame(s, [b"punsubscribe", b"n*", 2])
    frame(s, [b"punsubscribe", b"*ws", 1])
    leave(s)
    p.check("PUBLISH news after", 0)
    s.check("PING", b"PONG")


@case("pubsub.binary", "SUBSCRIBE UNSUBSCRIBE PUBLISH")
def binary(t):
    name = b"n\x00\xff"
    s = t.client()
    subscribe(s, name)
    for value in (b"", b"\x00\r\n\xff", b"x" * 524288):
        t.db.check(("PUBLISH", name, value), 1)
        frame(s, [b"message", name, value])
    leave(s, name)


@case("pubsub.resp2-mode", "SUBSCRIBE PING UNSUBSCRIBE")
def resp2(t):
    s = t.client()
    subscribe(s)
    s.error("GET k", "ERR")
    s.check("PING token", [b"pong", b"token"])
    leave(s)
    s.check("GET k", None)


@case("pubsub.resp3-interleave", "HELLO SUBSCRIBE UNSUBSCRIBE PUBLISH GET")
def resp3(t):
    s = t.client()
    eq(s("HELLO", 3)[b"proto"], 3)
    subscribe(s, resp3=True)
    s.check("SET k value", b"OK")
    t.db.check("PUBLISH news first", 1)
    s.send("GET", "k")
    # RESP3 allows asynchronous push relative to a regular reply.
    items = [s.recv(), s.recv()]
    eq([x for x in items if isinstance(x, Push)], [[b"message", b"news", b"first"]])
    eq([x for x in items if not isinstance(x, Push)], [b"value"])
    leave(s, resp3=True)


@case("pubsub.shard", "SSUBSCRIBE SPUBLISH SUNSUBSCRIBE PUBSUB|SHARDCHANNELS PUBSUB|SHARDNUMSUB")
def shard(t):
    s = t.client()
    s.check("SSUBSCRIBE chan", [b"ssubscribe", b"chan", 1])
    t.db.check("PUBLISH chan ignore", 0)
    t.db.check("PUBSUB SHARDCHANNELS c*", [b"chan"])
    t.db.check("PUBSUB SHARDNUMSUB chan", [b"chan", 1])
    t.db.check("SPUBLISH chan data", 1)
    frame(s, [b"smessage", b"chan", b"data"])
    s.check("SUNSUBSCRIBE chan", [b"sunsubscribe", b"chan", 0])
    t.db.check("SPUBLISH chan ignore", 0)


@case("pubsub.reconnect", "SUBSCRIBE UNSUBSCRIBE PUBSUB|NUMSUB PUBLISH")
def reconnect(t):
    s = t.client()
    subscribe(s)
    s.close()
    eventually(lambda: t.db("PUBSUB", "NUMSUB", "news") == [b"news", 0])
    t.db.check("PUBLISH news lost", 0)
    s = t.client()
    subscribe(s)
    t.db.check("PUBLISH news live", 1)
    frame(s, [b"message", b"news", b"live"])
    leave(s)


@case("pubsub.churn", "SUBSCRIBE PUBLISH UNSUBSCRIBE")
def churn(t):
    s = t.client()
    for i in range(min(t.options.messages, 100)):
        subscribe(s)
        t.db.check(("PUBLISH", "news", i), 1)
        frame(s, [b"message", b"news", str(i).encode()])
        leave(s)
        t.db.check(("PUBLISH", "news", i), 0)


@case("pubsub.fanout", "SUBSCRIBE PUBLISH UNSUBSCRIBE")
def fanout(t):
    subs = [t.client() for _ in range(3)]
    for s in subs:
        subscribe(s)
    writers = [t.client() for _ in range(2)]
    n = t.options.messages

    def publish(i):
        for j in range(n):
            writers[i].check(("PUBLISH", "news", f"{i}:{j}"), len(subs))

    def consume(s):
        positions = [0, 0]
        for _ in range(2 * n):
            msg = s.recv()
            i = int(msg[2].split(b":")[0])
            eq(i in (0, 1), True)
            eq(msg, [b"message", b"news", f"{i}:{positions[i]}".encode()])
            positions[i] += 1
        eq(positions, [n, n])

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(consume, s) for s in subs]
        futures.extend(pool.submit(publish, i) for i in range(2))
        for f in futures:
            f.result()
    for s in subs:
        leave(s)


@case("pubsub.paused-reader", "SUBSCRIBE PUBLISH UNSUBSCRIBE")
def paused(t):
    fast, slow = t.client(), t.client()
    subscribe(fast)
    subscribe(slow)
    values = [bytes([i]) * 16384 for i in range(64)]
    for v in values:
        t.db.check(("PUBLISH", "news", v), 2)
        frame(fast, [b"message", b"news", v])
    for v in values:
        frame(slow, [b"message", b"news", v])
    leave(fast)
    leave(slow)


@case("pubsub.patterns", "PSUBSCRIBE PUNSUBSCRIBE PUBSUB|HELP")
def patterns(t):
    s = t.client()
    eq(any(b"NUMSUB" in x.upper() for x in t.db("PUBSUB", "HELP")), True)
    s.check("PSUBSCRIBE n[ab]?", [b"psubscribe", b"n[ab]?", 1])
    for channel in ("nx1", "na12", "na"):
        t.db.check(("PUBLISH", channel, "ignore"), 0)
    t.db.check("PUBLISH nb1 v", 1)
    frame(s, [b"pmessage", b"n[ab]?", b"nb1", b"v"])
    s.check("PUNSUBSCRIBE", [b"punsubscribe", b"n[ab]?", 0])


@case("pubsub.tracking-invalidation", "HELLO CLIENT|TRACKING SET GET")
def invalidation(t):
    s = t.client()
    eq(s("HELLO", 3)[b"proto"], 3)
    s.check("CLIENT TRACKING ON", b"OK")
    s.check("GET k", None)
    t.db.check("SET k v", b"OK")
    frame(s, [b"invalidate", [b"k"]], True)
    s.check("CLIENT TRACKING OFF", b"OK")
    t.db.check("SET k new", b"OK")
    s.check("GET k", b"new")
