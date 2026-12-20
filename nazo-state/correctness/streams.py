"""Deterministic stream IDs make missing, repeated and cross-group deliveries visible."""

from .harness import case
from .wire import eq


def sid(i):
    return f"{i}-0".encode()


def entry(i):
    return [sid(i), [b"f", b"\x00" + sid(i)]]


def append(c, i, key="s"):
    ident, fields = entry(i)
    c.check(("XADD", key, ident, *fields), ident)


def group(c, name="g"):
    c.check(("XGROUP", "CREATE", "s", name, 0, "MKSTREAM"), b"OK")


def take(c, name="a", count=1, start=">", g="g"):
    return c("XREADGROUP", "GROUP", g, name, "COUNT", count, "STREAMS", "s", start)


def pending(c, expected, g="g"):
    summary = c("XPENDING", "s", g)
    eq(summary[0], len(expected))
    rows = c("XPENDING", "s", g, "-", "+", len(expected) + 1)
    eq([(r[0], r[1], r[3]) for r in rows], expected)
    eq(summary[1:3], [expected[0][0], expected[-1][0]] if expected else [None, None])


@case("stream.range", "XADD XLEN XRANGE XREVRANGE XDEL XTRIM XREAD")
def ranges(t):
    c = t.db
    c.check("XADD s NOMKSTREAM * a b", None)
    c.error("XADD s 0-0 f v", "ERR")
    for i in range(1, 6):
        append(c, i)
    c.error("XADD s 5-0 f v", "ERR")
    c.error("XADD s 1-1 f v", "ERR")
    c.check("XLEN s", 5)
    c.check("XRANGE s (1-0 4 COUNT 2", [entry(2), entry(3)])
    c.check("XREVRANGE s + (3-0", [entry(5), entry(4)])
    c.check("XREAD COUNT 1 STREAMS s 1-0", [[b"s", [entry(2)]]])
    c.check("XDEL s 2-0 2-0 6-0", 1)
    c.check("XTRIM s MINID = 4-0", 2)
    c.check("XTRIM s MAXLEN = 1", 1)
    c.check("XRANGE s - +", [entry(5)])


@case("stream.generated", "XADD XRANGE")
def generated(t):
    c = t.db
    c.check("XADD s 1-* f a", b"1-0")
    c.check("XADD s 1-* f b", b"1-1")
    ids = [c("XADD", "s", "*", "n", i) for i in range(64)]
    numbers = [tuple(map(int, i.split(b"-"))) for i in ids]
    eq(numbers, sorted(set(numbers)))
    c.check("XRANGE s (1-1 +", [[x, [b"n", str(i).encode()]] for i, x in enumerate(ids)])


@case(
    "stream.lifecycle",
    "XGROUP|CREATE XGROUP|CREATECONSUMER XGROUP|DELCONSUMER XGROUP|SETID XGROUP|DESTROY XINFO|GROUPS XINFO|CONSUMERS XINFO|STREAM XREADGROUP XPENDING XACK",
)
def lifecycle(t):
    c = t.db
    group(c)
    c.error("XGROUP CREATE s g 0", "BUSYGROUP")
    c.check("XGROUP CREATECONSUMER s g a", 1)
    c.check("XGROUP CREATECONSUMER s g a", 0)
    append(c, 1)
    eq(take(c), [[b"s", [entry(1)]]])
    pending(c, [(sid(1), b"a", 1)])
    eq(take(c, start=0), [[b"s", [entry(1)]]])
    pending(c, [(sid(1), b"a", 2)])
    for q, field, value in [
        ("STREAM", b"length", 1),
        ("GROUPS", b"name", b"g"),
        ("CONSUMERS", b"name", b"a"),
    ]:
        result = c("XINFO", q, "s", *(["g"] if q == "CONSUMERS" else []))
        row = result if q == "STREAM" else result[0]
        eq(dict(zip(row[::2], row[1::2]))[field], value)
    c.check("XACK s g 1-0 1-0 9-0", 1)
    c.check("XACK s g 1-0", 0)
    pending(c, [])
    c.check("XGROUP SETID s g 0", b"OK")
    c.check("XREADGROUP GROUP g a NOACK STREAMS s >", [[b"s", [entry(1)]]])
    pending(c, [])
    c.check("XGROUP DELCONSUMER s g a", 0)
    c.check("XGROUP DESTROY s g", 1)
    c.check("XGROUP DESTROY s g", 0)
    c.error("XREADGROUP GROUP g a STREAMS s >", "NOGROUP")


@case("stream.claim", "XCLAIM XAUTOCLAIM XPENDING XACK XREADGROUP")
def claim(t):
    c, a = t.db, t.client()
    group(c)
    for i in (1, 2):
        append(c, i)
    eq(take(a, count=2), [[b"s", [entry(1), entry(2)]]])
    a.close()
    c.check("XCLAIM s g b 600000 1-0", [])
    c.check("XCLAIM s g b 0 1-0 JUSTID", [sid(1)])
    pending(c, [(sid(1), b"b", 1), (sid(2), b"a", 1)])
    c.check("XCLAIM s g b 0 2-0", [entry(2)])
    eq(c("XAUTOCLAIM", "s", "g", "c", 0, 0, "COUNT", 10)[:2], [b"0-0", [entry(1), entry(2)]])
    pending(c, [(sid(1), b"c", 2), (sid(2), b"c", 3)])
    c.check("XACK s g 1-0 2-0", 2)
    pending(c, [])


@case("stream.deleted-pending", "XDEL XTRIM XAUTOCLAIM XPENDING")
def deleted(t):
    c = t.db
    group(c)
    for i in (1, 2):
        append(c, i)
    eq(take(c, count=2), [[b"s", [entry(1), entry(2)]]])
    c.check("XDEL s 1-0", 1)
    c.check("XTRIM s MAXLEN 0", 1)
    pending(c, [(sid(1), b"a", 1), (sid(2), b"a", 1)])
    c.check("XAUTOCLAIM s g b 0 0", [b"0-0", [], [sid(1), sid(2)]])
    pending(c, [])


@case("stream.references", "XACKDEL XDELEX XPENDING XLEN")
def references(t):
    c = t.db
    group(c)
    for i in (1, 2):
        append(c, i)
    eq(take(c, count=2), [[b"s", [entry(1), entry(2)]]])
    c.check("XACKDEL s g DELREF IDS 1 1-0", [1])
    c.check("XDELEX s DELREF IDS 1 2-0", [1])
    pending(c, [])
    c.check("XLEN s", 0)


@case("stream.nack", "XNACK XREADGROUP XACK")
def nack(t):
    c = t.db
    group(c)
    append(c, 1)
    eq(take(c), [[b"s", [entry(1)]]])
    c.check("XNACK s g SILENT IDS 1 1-0", 1)
    reply = c("XREADGROUP", "GROUP", "g", "b", "CLAIM", 0, "STREAMS", "s", ">")
    idle = reply[0][1][0][2]
    eq(type(idle) is int and idle >= 0, True)
    eq(reply, [[b"s", [entry(1) + [idle, 0]]]])
    pending(c, [(sid(1), b"b", 1)])
    c.check("XACK s g 1-0", 1)


@case("stream.idempotent", "XCFGSET XADD XLEN")
def idempotent(t):
    c = t.db
    append(c, 1)
    c.check("XCFGSET s IDMP-DURATION 60 IDMP-MAXSIZE 100", b"OK")
    first = c("XADD", "s", "IDMP", "producer", "unique", "*", "f", "v")
    c.check("XADD s IDMP producer unique * f v", first)
    c.check("XLEN s", 2)


@case("stream.block-broadcast", "XREAD XADD")
def broadcast(t):
    readers = [t.client() for _ in range(3)]
    for r in readers:
        r.send("XREAD", "BLOCK", 0, "STREAMS", "empty", "s", "$", "$")
    t.blocked(*readers)
    append(t.db, 1)
    for r in readers:
        eq(r.recv(), [[b"s", [entry(1)]]])
    t.blocked()


@case("stream.groups-recovery", "XREADGROUP XADD XPENDING XAUTOCLAIM XACK")
def groups(t):
    c = t.db
    teams = {}
    for g in ("one", "two"):
        group(c, g)
        teams[g] = [t.client() for _ in range(4)]
        for i, r in enumerate(teams[g]):
            r.send("XREADGROUP", "GROUP", g, i, "COUNT", 1, "BLOCK", 0, "STREAMS", "s", ">")
    t.blocked(*sum(teams.values(), []))
    for n in range(1, t.options.messages + 1):
        append(c, n)
    for g, clients in teams.items():
        seen = []
        for i, r in enumerate(clients):
            delivered = r.recv()
            eq(len(delivered[0][1]), 1)
            record = delivered[0][1][0]
            eq(delivered, [[b"s", [record]]])
            seen.append(record)
            r.close()
        eq([r[0] for r in sorted(seen)], sorted(sid(i) for i in range(1, 5)))
        claimed = c("XAUTOCLAIM", "s", g, "rescue", 0, 0, "COUNT", 10)
        eq(claimed[:2], [b"0-0", [entry(i) for i in range(1, 5)]])
        pending(c, [(sid(i), b"rescue", 2) for i in range(1, 5)], g)
        c.check(("XACK", "s", g, *(sid(i) for i in range(1, 5))), 4)
        rest = []
        while True:
            batch = take(c, "rescue", 128, g=g)
            if batch is None:
                break
            rows = batch[0][1]
            eq(batch, [[b"s", rows]])
            eq(bool(rows), True)
            rest.extend(rows)
            eq(len(rest) <= t.options.messages - 4, True)
            c.check(("XACK", "s", g, *(r[0] for r in rows)), len(rows))
        eq(sorted(seen) + rest, [entry(i) for i in range(1, t.options.messages + 1)])
        pending(c, [], g)


@case("stream.metadata", "XGROUP|HELP XINFO|HELP")
def metadata(t):
    c = t.db
    for cmd, word in [("XGROUP", b"CREATE"), ("XINFO", b"STREAM")]:
        eq(any(word in line.upper() for line in c(cmd, "HELP")), True)


@case("stream.set-id", "XSETID XADD")
def set_id(t):
    c = t.db
    append(c, 1)
    c.check("XSETID s 7-0", b"OK")
    c.error("XADD s 6-0 f v", "ERR")
    c.check("XADD s 7-* f v", b"7-1")


@case("stream.group-destroy-blocked", "XREADGROUP XGROUP|DESTROY")
def destroy_waiter(t):
    from .wire import ReplyError

    group(t.db)
    r = t.client()
    r.send(*"XREADGROUP GROUP g waiter BLOCK 0 STREAMS s >".split())
    t.blocked(r)
    t.db.check("XGROUP DESTROY s g", 1)
    try:
        r.recv()
    except ReplyError as e:
        eq(str(e).split()[0], "NOGROUP")
    else:
        raise AssertionError("waiter must see NOGROUP")
    t.blocked()
    r.check("PING", b"PONG")


@case("stream.claim-pagination", "XREADGROUP XAUTOCLAIM XPENDING XACK")
def pagination(t):
    c = t.db
    group(c)
    for i in range(1, 12):
        append(c, i)
    eq(take(c, count=11), [[b"s", [entry(i) for i in range(1, 12)]]])
    cursor, seen = b"0-0", []
    for _ in range(12):
        page = c("XAUTOCLAIM", "s", "g", "b", 0, cursor, "COUNT", 3, "JUSTID")
        cursor, ids = page[:2]
        eq(len(ids) <= 3, True)
        seen.extend(ids)
        if cursor == b"0-0":
            break
    eq(cursor, b"0-0")
    eq(seen, [sid(i) for i in range(1, 12)])
    pending(c, [(i, b"b", 1) for i in seen])
    c.check(("XACK", "s", "g", *seen), len(seen))


@case("stream.multi-producer", "XADD XRANGE XLEN")
def producers(t):
    from .concurrency import parallel

    clients = [t.client() for _ in range(3)]

    def publish(c, i):
        return [
            (c("XADD", "s", "*", "p", i, "seq", j), [b"p", str(i).encode(), b"seq", str(j).encode()])
            for j in range(t.options.messages)
        ]

    batches = parallel(clients, publish)

    def number(msg):
        return tuple(map(int, msg[0].split(b"-")))

    for batch in batches:
        eq(batch, sorted(batch, key=number))
    all_rows = sorted(sum(batches, []), key=number)
    eq(len({row[0] for row in all_rows}), len(all_rows))
    t.db.check("XLEN s", len(all_rows))
    t.db.check("XRANGE s - +", [list(row) for row in all_rows])


@case("stream.idmp-record", "XIDMPRECORD XADD")
def idmp_record(t):
    c = t.db
    first = c("XADD", "s", "*", "f", "first")
    second = c("XADD", "s", "*", "f", "second")
    for _ in range(2):
        c.check(("XIDMPRECORD", "s", "p", "req", first), b"OK")
    c.error("XIDMPRECORD s p req " + second.decode(), "ERR")
    c.check("XADD s IDMP p req * f first", first)
    c.check("XLEN s", 2)


@case("stream.roundtrip", "DUMP RESTORE XPENDING XREADGROUP XACK")
def roundtrip(t):
    c = t.db
    group(c)
    for i in (1, 2):
        append(c, i)
    eq(take(c), [[b"s", [entry(1)]]])
    blob = c("DUMP", "s")
    c.check("DEL s", 1)
    c.check(("RESTORE", "s", 0, blob), b"OK")
    pending(c, [(sid(1), b"a", 1)])
    eq(take(c, "b"), [[b"s", [entry(2)]]])
    c.check("XACK s g 1-0 2-0", 2)
    pending(c, [])
