"""Public command contracts on disposable fixtures, with independent state readers."""

import re
import time

from .harness import Unverified, case
from .wire import ReplyError, eq

ARITY = (
    r"wrong number|\barity\b|arguments? (?:count|number)|number of (?:args|parameters)"
    r"|requires? .*argument|missing (?:\w+ )?arguments?\b"
)
NUMBER = r"integer|out of range|overflow|not a number|invalid number"
FLOAT = r"\bfloat|nan|infinity|not a number|invalid score|double"
SYNTAX = r"syntax|incompatible|conflict|mutually exclusive|not compatible|cannot be used together"


def reject(c, request, reason, observe):
    """Even a wrong reply must not hide a partial write."""
    try:
        reply = c(*request.split())
    except ReplyError as exc:
        reply = exc
    observe()
    c.check("PING", b"PONG")
    if not isinstance(reply, ReplyError):
        raise AssertionError(f"{request}: expected rejection, got {reply!r}")
    message = str(reply)
    if re.search(r"unknown subcommand or wrong number", message, re.IGNORECASE):
        raise Unverified("ambiguous subcommand or argument count rejection")
    if re.search(
        r"unknown (?:sub)?command|unsupported command", message, re.IGNORECASE
    ):
        raise reply
    if reason == "WRONGTYPE":
        eq(message.split(" ", 1)[0], reason)
    elif not re.search(reason, message, re.IGNORECASE):
        raise AssertionError(f"{request}: unexpected error {message!r}")


def guard(t, setup, reads):
    c, reader = t.db, t.client()
    for command, expected in setup:
        c.check(command, expected)
    c.check("SET witness intact PX 60000", b"OK")
    c.check("PEXPIRE k 60000", 1)
    before = time.monotonic()
    initial = [reader("PTTL", key) for key in ("k", "witness")]
    eq(all(59000 <= ms <= 60000 for ms in initial), True)

    def observe():
        for command, expected in reads:
            reader.check(command, expected)
        reader.check("GET witness", b"intact")
        for key, start in zip(("k", "witness"), initial):
            remaining = reader("PTTL", key)
            elapsed = (time.monotonic() - before) * 1000
            eq(0 < remaining <= start + 2 and remaining >= start - elapsed - 5, True)

    observe()
    return observe


def reuse(t):
    t.db.check("SET subsequent committed", b"OK")
    t.client().check("GET subsequent", b"committed")


STRING = ([("SET k original", b"OK")], [("GET k", b"original")])
LIST = ([("RPUSH k a b", 2)], [("LRANGE k 0 -1", [b"a", b"b"])])
HASH = ([("HSET k f 1", 1)], [("HGETALL k", [b"f", b"1"])])
ZSET = ([("ZADD k 1 a", 1)], [("ZRANGE k 0 -1 WITHSCORES", [b"a", b"1"])])
SET = ([("SADD k a", 1)], [("SMEMBERS k", [b"a"])])
STREAM = ([("XADD k 2-0 f x", b"2-0")], [("XRANGE k - +", [[b"2-0", [b"f", b"x"]]])])


def wrong_type(request, fixture):
    cmd = request.split()[0]

    @case("negative.type-" + cmd.lower(), cmd)
    def check(t):
        setup, reads = fixture
        observe = guard(t, setup, reads + [("EXISTS dst absent", 0)])
        reject(t.db, request, "WRONGTYPE", observe)
        reuse(t)


for request in (
    """
GET k; GETDEL k; GETEX k PERSIST; GETRANGE k 0 1; SETRANGE k 0 a; STRLEN k; APPEND k x
INCR k; DECR k; INCRBY k 2; DECRBY k 2; INCRBYFLOAT k 0.25; GETBIT k 0; SETBIT k 1 1
BITCOUNT k; BITPOS k 1; BITFIELD k GET u8 0; BITFIELD_RO k GET u8 0; BITOP NOT dst k
""".strip()
    .replace("\n", ";")
    .split(";")
):
    wrong_type(request.strip(), LIST)

for request in (
    """
HSET k f v; HGET k f; HDEL k f; HLEN k; HEXISTS k f; HGETALL k; HKEYS k; HVALS k; HSTRLEN k f
HINCRBY k f 1; HINCRBYFLOAT k f 1.5; HSETNX k f v; HMGET k f g; HRANDFIELD k; HSCAN k 0
HGETDEL k FIELDS 1 f; HGETEX k FIELDS 1 f; HSETEX k FIELDS 1 f v
LPUSH k x; RPUSH k x; LPUSHX k x; RPUSHX k x; LPOP k; RPOP k; LLEN k; LINDEX k 0; LSET k 0 x
LRANGE k 0 -1; LTRIM k 0 2; LREM k 1 x; LPOS k x; LINSERT k BEFORE a x; LMOVE k dst LEFT RIGHT
LMPOP 1 k LEFT; BLPOP k 0.1; BRPOP k 0.1; BLMOVE k dst LEFT RIGHT 0.1; BLMPOP 0.1 1 k LEFT
SADD k x; SREM k x; SCARD k; SMEMBERS k; SISMEMBER k x; SMISMEMBER k x y; SMOVE k dst x
SPOP k; SRANDMEMBER k; SSCAN k 0; SUNION k; SDIFF k; SINTER k; SINTERCARD 1 k
SUNIONSTORE dst k; SDIFFSTORE dst k; SINTERSTORE dst k
ZADD k 1 x; ZREM k x; ZINCRBY k 1 x; ZCARD k; ZCOUNT k 0 2; ZLEXCOUNT k - +; ZSCORE k x
ZMSCORE k x; ZRANK k x; ZREVRANK k x; ZRANGE k 0 -1; ZRANGESTORE dst k 0 -1
ZREMRANGEBYRANK k 0 -1; ZREMRANGEBYSCORE k 0 1; ZREMRANGEBYLEX k - +
ZPOPMIN k; ZPOPMAX k; ZMPOP 1 k MIN; BZPOPMIN k 0.1; BZPOPMAX k 0.1; BZMPOP 0.1 1 k MAX
ZRANDMEMBER k; ZSCAN k 0; ZINTER 1 k; ZUNION 1 k; ZDIFF 1 k; ZINTERCARD 1 k
ZINTERSTORE dst 1 k; ZUNIONSTORE dst 1 k; ZDIFFSTORE dst 1 k
GEOADD k 1 2 x; GEODIST k x y; GEOHASH k x; GEOPOS k x; GEOSEARCH k FROMMEMBER x BYRADIUS 1 km
XADD k * f v; XLEN k; XRANGE k - +; XREVRANGE k + -; XDEL k 1-0; XTRIM k MAXLEN 1; XREAD STREAMS k 0
""".strip()
    .replace("\n", ";")
    .split(";")
):
    wrong_type(request.strip(), STRING)


def invalid(label, fixture, *checks):
    @case("negative." + label, " ".join(q.split()[0] for q, _ in checks))
    def check(t):
        observe = guard(t, *fixture)
        for request, reason in checks:
            reject(t.db, request, reason, observe)
        reuse(t)


for name, command, value in (
    ("incr", "INCR k", 2**63 - 1),
    ("decr", "DECR k", -(2**63)),
    ("incrby", "INCRBY k 2", 2**63 - 2),
    ("decrby", "DECRBY k 2", -(2**63) + 1),
):
    invalid(
        name + "-overflow",
        ([(f"SET k {value}", b"OK")], [("GET k", str(value).encode())]),
        (command, NUMBER),
    )

invalid(
    "set-options",
    STRING,
    ("SET k x NX XX", SYNTAX),
    ("SET k x EX 2 PX 1", SYNTAX),
    ("SET k x KEEPTTL PX 1", SYNTAX),
)
invalid(
    "set-time", STRING, ("SET k x PX 0", "expire|ttl|must be positive|out of range"), ("SET k x EX -1", "expire|ttl|must be positive|out of range")
)
invalid(
    "getex-time",
    STRING,
    ("GETEX k PX 0", "expire|ttl|must be positive|out of range"),
    ("GETEX k PERSIST EX 1", SYNTAX + "|" + ARITY),
)
invalid(
    "expire-options",
    (STRING[0] + [("PEXPIRE k 1000 XX", 0)], STRING[1]),
    ("PEXPIRE k 10 NX XX", SYNTAX),
    ("PEXPIRE k 10 LT GT", SYNTAX),
)
invalid(
    "bits", STRING, ("SETBIT k -1 1", "offset|range"), ("SETBIT k 2 2", "bit|range")
)
invalid("range", STRING, ("SETRANGE k -1 x", "offset|range"))
invalid(
    "float",
    ([("SET k 1", b"OK")], [("GET k", b"1")]),
    ("INCRBYFLOAT k NaN", FLOAT),
    ("INCRBYFLOAT k inf", FLOAT),
)
invalid("hash-overflow", HASH, ("HINCRBY k f 9223372036854775807", NUMBER))
invalid("hash-float", HASH, ("HINCRBYFLOAT k f NaN", FLOAT))
invalid("hash-pairs", HASH, ("HSET k f 2 dangling", ARITY + "|syntax"))
invalid("list-end", LIST, ("LSET k 2 x", "range|index"), ("LSET k -3 x", "range|index"))
invalid("list-count", LIST, ("LPOP k -1", "positive|range|negative|integer"))
invalid("set-count", SET, ("SPOP k -1", "positive|range|negative|integer"))
invalid("score", ZSET, ("ZADD k 2 a NaN b", FLOAT), ("ZADD k 2 a bad b", FLOAT))
invalid(
    "score-options",
    ZSET,
    ("ZADD k NX XX 2 a", SYNTAX),
    ("ZADD k INCR 2 a 3 b", "pair|INCR"),
)
invalid(
    "geo-coordinates",
    ZSET,
    ("GEOADD k 1 1 ok 181 0 bad", "longitude|latitude|coordinate|range"),
)
invalid(
    "stream-id",
    STREAM,
    ("XADD k 2-0 f y", "equal|smaller|greater|larger"),
    ("XADD k 1-0 f y", "equal|smaller|greater|larger"),
    ("XADD k 0-0 f y", "0-0|greater|equal|smaller|larger"),
)
invalid("stream-pairs", STREAM, ("XADD k 3-0 f y dangling", ARITY + "|syntax"))
invalid(
    "mset-pairs",
    (STRING[0], STRING[1] + [("EXISTS absent", 0)]),
    ("MSET k new absent", ARITY + "|syntax"),
)
for name, fixture, request in (
    ("lmove", LIST, "LMOVE k dst LEFT RIGHT"),
    ("smove", SET, "SMOVE k dst a"),
    ("sunionstore", SET, "SUNIONSTORE dst k dst"),
    ("zunionstore", ZSET, "ZUNIONSTORE dst 2 k dst"),
):
    setup, reads = fixture
    invalid(
        name + "-atomic",
        (setup + [("SET dst old", b"OK")], reads + [("GET dst", b"old")]),
        (request, "WRONGTYPE"),
    )


@case("negative.conditional", "SET MSETNX RENAMENX")
def conditional(t):
    observe = guard(
        t,
        STRING[0] + [("SET src retained", b"OK")],
        STRING[1] + [("GET src", b"retained"), ("EXISTS absent", 0)],
    )
    for q, v in (
        ("SET k new NX", None),
        ("SET absent v XX", None),
        ("MSETNX absent new k new", 0),
        ("RENAMENX src k", 0),
    ):
        t.db.check(q, v)
        observe()
    reuse(t)


@case("negative.transaction", "MULTI EXEC WATCH DISCARD SET INCR")
def transaction(t):
    c, reader = t.db, t.client()
    c.check("SET k original", b"OK")
    c.check("WATCH k", b"OK")
    reader.check("SET k changed", b"OK")
    for end, result in (("EXEC", None), ("DISCARD", b"OK")):
        c.check("MULTI", b"OK")
        c.check("SET x hidden", b"QUEUED")
        reader.check("GET x", None)
        c.check(end, result)
        reader.check("GET x", None)
    c.check("MULTI", b"OK")
    for q in ("SET a one", "INCR k", "SET b two"):
        c.check(q, b"QUEUED")
    reader.check("MGET a k b", [None, b"changed", None])
    first, err, last = c("EXEC")
    eq([first, last], [b"OK", b"OK"])
    eq(
        isinstance(err, ReplyError)
        and bool(re.search(NUMBER, str(err), re.IGNORECASE)),
        True,
    )
    reader.check("MGET a k b", [b"one", b"changed", b"two"])
    reuse(t)


@case("negative.stream-pending", "XGROUP|CREATE XREADGROUP XPENDING XACK")
def pending(t):
    c, reader = t.db, t.client()
    c.check("XADD k 1-0 f v", b"1-0")
    c.check("XGROUP CREATE k g 0", b"OK")
    c.check("XREADGROUP GROUP g a STREAMS k >", [[b"k", [[b"1-0", [b"f", b"v"]]]]])

    def observe():
        reader.check("XPENDING k g", [1, b"1-0", b"1-0", [[b"a", b"1"]]])
        reader.check("XRANGE k - +", [[b"1-0", [b"f", b"v"]]])

    observe()
    reject(c, "XGROUP CREATE k g 0", "^BUSYGROUP", observe)
    c.check("XACK k g 2-0", 0)
    observe()
    c.check("XACK k g 1-0", 1)
    c.check("XACK k g 1-0", 0)
    reader.check("XPENDING k g", [0, None, None, None])


def timed_expiry(read, expected, start, seconds):
    """Bracket the transition with successful reads on the monotonic clock."""
    last_live = None
    while True:
        sent = time.monotonic()
        value = read()
        now = time.monotonic()
        if value is None:
            if now - start < seconds - 0.005:
                raise AssertionError("premature expiration")
            if last_live is None or last_live - start < seconds - 0.025:
                raise Unverified("missing near-deadline live sample")
            if now - start > seconds + 0.15:
                raise Unverified("expiry observation delayed")
            return now - start
        eq(value, expected)
        if sent - start > seconds + 0.15:
            raise AssertionError("value remains readable past expiry tolerance")
        last_live = sent
        time.sleep(0.003)


@case("negative.expiry-replace", "SET PERSIST PEXPIRE GET PTTL")
def expiry_replace(t):
    c, reader = t.db, t.client()
    for key in ("renew", "persist", "replace"):
        c.check(("SET", key, "v", "PX", 200), b"OK")
    c.check("PEXPIRE renew 30000", 1)
    c.check("PERSIST persist", 1)
    c.check("SET replace new", b"OK")
    start = time.monotonic()
    c.check("SET clock v PX 250", b"OK")
    elapsed = timed_expiry(lambda: reader("GET", "clock"), b"v", start, 0.25)
    reader.check("MGET renew persist replace", [b"v", b"v", b"new"])
    reader.check("PTTL persist", -1)
    reader.check("PTTL replace", -1)
    eq(29000 <= reader("PTTL", "renew") <= 30000, True)
    c.check("PEXPIRE renew 0", 1)
    reader.check("PTTL renew", -2)
    return {"elapsed_seconds": elapsed}


def arity(command):
    @case("negative.arity-" + command.lower().replace("|", "-"), command)
    def check(t):
        observe = guard(t, *STRING)
        reject(t.db, command.replace("|", " "), ARITY + "|syntax", observe)
        reuse(t)


# Only documented data operations with at least one mandatory argument.
# No vendor-discovered administrative command is ever invoked by this loop.
for command in """
APPEND ARCOUNT ARDEL ARDELRANGE ARGET ARGETRANGE ARGREP ARINFO ARINSERT ARLASTITEMS ARLEN
ARMGET ARMSET ARNEXT AROP ARRING ARSCAN ARSEEK ARSET BITCOUNT BITFIELD BITFIELD_RO BITOP BITPOS
BLMOVE BLMOVEM BLMPOP BLPOP BRPOP BZMOVE BZMPOP BZPOPMAX BZPOPMIN COPY DECR DECRBY DEL DELEX
DUMP ECHO EXISTS EXPIRE EXPIREAT EXPIRETIME GEOADD GEODIST GEOHASH GEOPOS GEOSEARCH GEOSEARCHSTORE
GET GETBIT GETDEL GETEX GETRANGE HDEL HEXISTS HEXPIRE HEXPIREAT HEXPIRETIME HGET HGETALL HGETDEL
HGETEX HINCRBY HINCRBYFLOAT HKEYS HLEN HMGET HPERSIST HPEXPIRE HPEXPIREAT HPEXPIRETIME HPTTL
HRANDFIELD HSCAN HSET HSETEX HSETNX HSTRLEN HTTL HVALS INCR INCRBY INCRBYFLOAT INCREX KEYS
LCS LINDEX LINSERT LLEN LMOVE LMOVEM LMPOP LPOP LPOS LPUSH LPUSHX LRANGE LREM LSET LTRIM
MGET MOVE MSET MSETEX MSETNX OBJECT|ENCODING OBJECT|FREQ OBJECT|IDLETIME OBJECT|REFCOUNT
PERSIST PEXPIRE PEXPIREAT PEXPIRETIME PFADD PFCOUNT PFMERGE PTTL PUBLISH RENAME RENAMENX
RPOP RPUSH RPUSHX SADD SADDEX SCAN SCARD SDIFF SDIFFCARD SDIFFSTORE SET SETBIT SETRANGE
SEXPIRE SEXPIREAT SEXPIRETIME SINTER SINTERCARD SINTERSTORE SISMEMBER SMEMBERS SMISMEMBER
SMOVE SORT SORT_RO SPERSIST SPEXPIRE SPEXPIREAT SPEXPIRETIME SPOP SPTTL SPUBLISH SRANDMEMBER
SREM SSCAN STRLEN STTL SUNION SUNIONCARD SUNIONSTORE TOUCH TTL TYPE UNLINK WAIT WAITAOF WATCH
XACK XACKDEL XADD XAUTOCLAIM XCLAIM XDEL XDELEX XGROUP|CREATE XGROUP|CREATECONSUMER
XGROUP|DELCONSUMER XGROUP|DESTROY XGROUP|SETID XINFO|CONSUMERS XINFO|GROUPS XINFO|STREAM
XLEN XNACK XPENDING XRANGE XREAD XREADGROUP XREVRANGE XTRIM ZADD ZCARD ZCOUNT ZDIFF ZDIFFSTORE
ZINCRBY ZINTER ZINTERCARD ZINTERSTORE ZLEXCOUNT ZMOVE ZMOVEMEMBER ZMPOP ZMSCORE ZPOPMAX ZPOPMIN
ZRANDMEMBER ZRANGE ZRANGESTORE ZRANK ZREM ZREMRANGEBYLEX ZREMRANGEBYRANK ZREMRANGEBYSCORE
ZREVRANK ZSCAN ZSCORE ZUNION ZUNIONSTORE VADD VCARD VDIM VEMB VGETATTR VLINKS VREM VSETATTR VSIM
JSON.GET JSON.SET JSON.DEL JSON.TYPE JSON.ARRAPPEND JSON.NUMINCRBY BF.ADD BF.EXISTS CF.ADD CF.EXISTS
TS.ADD TS.CREATE TS.RANGE TS.GET FT.SEARCH FT.CREATE FT.INFO
""".split():
    arity(command)


invalid(
    "json-array-index",
    ([("JSON.SET k $ [1,2]", b"OK")], [("JSON.GET k", b"[1,2]")]),
    ("JSON.ARRINSERT k $ 5 3", "index|bounds|range"),
)
invalid(
    "timeseries-duplicate",
    (
        [("TS.CREATE k DUPLICATE_POLICY BLOCK", b"OK"), ("TS.ADD k 1 2", 1)],
        [("TS.RANGE k - +", [[1, b"2"]])],
    ),
    ("TS.ADD k 1 3", "duplicate|update|BLOCK"),
)
invalid(
    "bloom-reserve",
    (
        [("BF.RESERVE k 0.001 1000", b"OK"), ("BF.ADD k a", 1)],
        [("BF.EXISTS k a", 1), ("BF.CARD k", 1)],
    ),
    ("BF.RESERVE k 0.01 100", "exist|already"),
)
invalid(
    "hash-field-count",
    HASH,
    ("HPEXPIRE k 100 FIELDS 2 f", ARITY + "|syntax|field|argument"),
)
invalid("set-cardinality", SET, ("SINTERCARD 0 k", "key|range|num|positive"))
invalid("sorted-count", ZSET, ("ZMPOP 1 k MIN COUNT 0", "count|range|positive"))
invalid(
    "stream-trim",
    STREAM,
    ("XTRIM k MAXLEN -1", "positive|negative|range|length|integer|MAXLEN.*>= 0"),
)


@case("negative.watch-expiry", "WATCH MULTI EXEC SET GET")
def watch_expiry(t):
    c, reader = t.db, t.client()
    start = time.monotonic()
    c.check("SET k v PX 200", b"OK")
    c.check("WATCH k", b"OK")
    c.check("MULTI", b"OK")
    c.check("SET x hidden", b"QUEUED")
    elapsed = timed_expiry(lambda: reader("GET", "k"), b"v", start, 0.2)
    c.check("EXEC", None)
    reader.check("GET x", None)
    reuse(t)
    return {"elapsed_seconds": elapsed}
