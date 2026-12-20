"""One slow TCP reader, bounded backlog, a live control and exact final drain."""

import hashlib
import socket
import time

from .harness import case
from .pubsub import leave, subscribe
from .wire import eq, pack


@case("soak.subscriber", "SUBSCRIBE PUBLISH UNSUBSCRIBE")
def slow(t):
    duration = t.options.soak_seconds
    if t.options.deadline <= duration + 10:
        raise ValueError("deadline must exceed soak duration plus 10 s")
    fast, slow = t.client(), t.client()
    slow.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
    for c in (fast, slow):
        subscribe(c)

    def payload(i):
        return i.to_bytes(8, "big") + hashlib.sha256(str(i).encode()).digest() * 128

    def receive(c, i):
        from .wire import read

        eq(read(c.f), [b"message", b"news", payload(i)])

    start = time.monotonic()
    sent = drained = peak = 0
    worst = 0
    while time.monotonic() - start < duration:
        before = time.monotonic()
        data = payload(sent)
        if sent % 200 == 0:
            t.db.log("send", ("PUBLISH", "news", data))
        t.db.sock.sendall(pack(("PUBLISH", "news", data)))
        from .wire import read

        eq(read(t.db.f), 2)
        receive(fast, sent)
        worst = max(worst, time.monotonic() - before)
        sent += 1
        peak = max(peak, sent - drained)
        if sent % 200 == 0:
            t.db.check("PUBSUB NUMSUB news", [b"news", 2])
            t.trace.event(-1, "progress", [sent, drained, time.monotonic() - start, worst])
        # Alternate periods of silence with slow consumption. Bounded to 400 frames.
        if sent - drained >= 400:
            for i in range(drained, drained + 300):
                receive(slow, i)
            drained += 300
        time.sleep(0.01)
    for i in range(drained, sent):
        receive(slow, i)
    for c in (fast, slow):
        leave(c)
    eq(sent >= 400, True)
    return dict(
        seconds=time.monotonic() - start,
        messages=sent,
        peak_backlog=peak,
        worst_fast_seconds=worst,
        each_verified=sent,
    )
