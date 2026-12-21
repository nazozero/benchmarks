"""Independent, long-running Stream group backlog test."""

import sys
import time
from pathlib import Path

from ..__main__ import digest, main
from ..harness import case
from ..wire import eq


def claim_page(reply):
    # No entries are deleted in this scenario. Redis 6.2 omitted the deleted-ID array.
    if type(reply) is not list or len(reply) not in (2, 3):
        raise AssertionError(f"invalid XAUTOCLAIM page: {reply!r}")
    if len(reply) == 3:
        eq(reply[2], [])
    cursor, entries = reply[:2]
    if type(cursor) is not bytes or type(entries) is not list or len(entries) > 64:
        raise AssertionError("invalid XAUTOCLAIM cursor or entries")
    return cursor, entries


@case("endurance.stream", "XGROUP|CREATE XADD XREADGROUP XACK XPENDING XAUTOCLAIM XLEN")
def backlog(t):
    c, fast, slow = t.db, t.client(), t.client()
    for group in ("live", "lag"):
        c.check(("XGROUP", "CREATE", "s", group, "0", "MKSTREAM"), b"OK")

    def entry(i):
        return [f"{i}-0".encode(), [b"seq", str(i).encode()]]

    def consume(client, group, start, end):
        batch = [entry(i) for i in range(start, end + 1)]
        client.check(
            ("XREADGROUP", "GROUP", group, "worker", "COUNT", len(batch), "STREAMS", "s", ">"),
            [[b"s", batch]],
        )

    def ack(group, start, end):
        ids = [entry(i)[0] for i in range(start, end + 1)]
        c.check(("XACK", "s", group, *ids), len(ids))

    def pending(owner, count, start, end):
        rows = c("XPENDING", "s", "lag", "-", "+", end - start + 2)
        eq(
            [(r[0], r[1], r[3]) for r in rows],
            [(entry(i)[0], owner, count) for i in range(start, end + 1)],
        )

    start = time.monotonic()
    n = read = confirmed = 0
    while time.monotonic() - start < t.options.soak_seconds:
        n += 1
        c.check(("XADD", "s", n, "seq", n), entry(n)[0])
        consume(fast, "live", n, n)
        ack("live", n, n)
        if n % 10 == 0:
            consume(slow, "lag", read + 1, read + 8)
            read += 8
            ack("lag", confirmed + 1, confirmed + 4)
            confirmed += 4
        if n % 100 == 0:
            eq(c("XPENDING", "s", "live")[0], 0)
            eq(c("XPENDING", "s", "lag")[0], read - confirmed)
        time.sleep(0.1)

    eq(n >= 10, True)
    slow.close()
    pending(b"worker", 1, confirmed + 1, read)
    rescue = t.client()
    cursor = b"0-0"
    claimed = []
    while True:
        page = rescue("XAUTOCLAIM", "s", "lag", "rescue", 0, cursor, "COUNT", 64)
        cursor, batch = claim_page(page)
        claimed.extend(batch)
        if cursor == b"0-0":
            break
        eq(bool(batch) and len(claimed) <= read - confirmed, True)
    eq(claimed, [entry(i) for i in range(confirmed + 1, read + 1)])
    pending(b"rescue", 2, confirmed + 1, read)
    ack("lag", confirmed + 1, read)
    if n > read:
        consume(rescue, "lag", read + 1, n)
        ack("lag", read + 1, n)
    for g in ("live", "lag"):
        eq(c("XPENDING", "s", g)[0], 0)
        c.check(("XREADGROUP", "GROUP", g, "last", "STREAMS", "s", ">"), None)
    c.check("XLEN s", n)
    return dict(
        messages=n,
        claimed=len(claimed),
        unread=n - read,
        seconds=time.monotonic() - start,
        adapter_sha256=digest(Path(__file__)),
    )


if __name__ == "__main__":
    sys.argv[1:1] = ["--only", "endurance.stream"]
    raise SystemExit(main())
