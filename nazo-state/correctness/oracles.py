"""Independent wire vectors. Compare bytes before any RESP normalization."""

from .harness import case
from .wire import ReplyError, eq, read


def exchange(c, request, expected):
    c.send(*request)

    class Capture:
        raw = bytearray()

        def read(self, size):
            data = c.f.read(size)
            self.raw.extend(data)
            return data

        def readline(self, size):
            data = c.f.readline(size)
            self.raw.extend(data)
            return data

    capture = Capture()
    try:
        result = read(capture)
    except ValueError as exc:
        raise AssertionError(str(exc)) from exc
    actual = bytes(capture.raw)
    c.log("wire-reply", actual)
    if isinstance(result, ReplyError) and not expected.startswith((b"-", b"!")):
        result.request = request[0]
        raise result
    eq(actual, expected)


@case("protocol.resp2-exact", "SET GET MGET INCR DEL")
def resp2(t):
    c = t.db
    exchange(c, ("GET", "absent"), b"$-1\r\n")
    exchange(c, ("SET", "x", b"\x00\r\n"), b"+OK\r\n")
    exchange(c, ("GET", "x"), b"$3\r\n\x00\r\n\r\n")
    exchange(c, ("MGET", "absent", "x"), b"*2\r\n$-1\r\n$3\r\n\x00\r\n\r\n")
    exchange(c, ("INCR", "n"), b":1\r\n")
    exchange(c, ("DEL", "n", "x"), b":2\r\n")


@case("protocol.resp3-exact", "HELLO GET MGET SET")
def resp3(t):
    c = t.db
    eq(c("HELLO", 3)[b"proto"], 3)
    exchange(c, ("GET", "absent"), b"_\r\n")
    exchange(c, ("SET", "x", ""), b"+OK\r\n")
    exchange(c, ("MGET", "x", "absent"), b"*2\r\n$0\r\n\r\n_\r\n")


@case("pubsub.unsubscribe-barrier", "SUBSCRIBE PUBLISH UNSUBSCRIBE PING")
def unsubscribe(t):
    from .pubsub import frame, subscribe

    c = t.client()
    subscribe(c)
    t.db.check("PUBLISH news first", 1)
    frame(c, [b"message", b"news", b"first"])
    c.send("UNSUBSCRIBE", "news")
    frame(c, [b"unsubscribe", b"news", 0])
    t.db.check("PUBLISH news ignored", 0)
    c.check("PING after", b"after")


@case("stream.ack-isolation", "XGROUP|CREATE XADD XREADGROUP XPENDING XACK")
def pending(t):
    c = t.db
    c.check("XADD s 1-0 f v", b"1-0")
    for group in ("g", "h"):
        c.check(("XGROUP", "CREATE", "s", group, "0"), b"OK")
        c.check(
            ("XREADGROUP", "GROUP", group, "a", "STREAMS", "s", ">"), [[b"s", [[b"1-0", [b"f", b"v"]]]]]
        )
    c.check("XACK s g 1-0 1-0", 1)
    c.check("XACK s g 1-0", 0)
    c.check("XPENDING s g - + 10", [])
    c.check("XPENDING s h", [1, b"1-0", b"1-0", [[b"a", b"1"]]])
    c.check("XACK s h 1-0", 1)


@case("stream.empty-pending", "XPENDING")
def empty_summary(t):
    c = t.db
    c.check("XGROUP CREATE s g 0 MKSTREAM", b"OK")
    c.check("XPENDING s g", [0, None, None, None])


@case("stream.autoclaim-invalid-count", "XAUTOCLAIM")
def invalid_count(t):
    c = t.db
    c.check("XGROUP CREATE s g 0 MKSTREAM", b"OK")
    c.check("XADD s 1-0 f v", b"1-0")
    c.check("XREADGROUP GROUP g a STREAMS s >", [[b"s", [[b"1-0", [b"f", b"v"]]]]])
    c.error("XAUTOCLAIM s g b 0 0 COUNT 0", "ERR")
    pending = c("XPENDING", "s", "g", "-", "+", 1)
    eq([(r[0], r[1], r[3]) for r in pending], [(b"1-0", b"a", 1)])
