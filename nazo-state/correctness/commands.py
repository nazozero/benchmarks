"""Small independent histories. Targets are derived from checked operations."""

import hashlib
import time

from .harness import case, eventually
from .wire import ReplyError, eq
from .negative import timed_expiry


def scenario(name, *checks):
    names = {q.split()[0] for q, _ in checks}
    for q, _ in checks:
        if q.split()[0] in ("CLIENT", "HIMPORT"):
            names.add("|".join(q.split()[:2]))

    @case("command." + name, " ".join(sorted(names)))
    def check(t):
        for q, expected in checks:
            if isinstance(expected, set):
                eq(sorted(t.db(*q.split())), sorted(expected))
            else:
                t.db.check(q, expected)


ok = b"OK"
abc = [b"a", b"b", b"c"]
scenario(
    "strings",
    ("GET x", None),
    ("SET x a NX", ok),
    ("SET x b NX", None),
    ("SET x b XX GET", b"a"),
    ("SET x c GET", b"b"),
    ("SET x d NX", None),
    ("APPEND x def", 4),
    ("STRLEN x", 4),
    ("GETRANGE x -2 -1", b"ef"),
    ("GETRANGE x 0 1", b"cd"),
    ("SETRANGE x 1 A", 4),
    ("GETDEL x", b"cAef"),
    ("GETDEL x", None),
    ("SET missing v XX", None),
)
scenario(
    "batch",
    ("MSET a x b y", ok),
    ("MSETNX c z a q", 0),
    ("MGET b a c b", [b"y", b"x", None, b"y"]),
    ("MSETNX d q c r", 1),
    ("EXISTS a a b c d", 5),
    ("DEL a a b", 2),
    ("UNLINK c d", 2),
    ("DBSIZE", 0),
)
scenario(
    "counter",
    ("INCR x", 1),
    ("INCRBY x 4", 5),
    ("DECR x", 4),
    ("DECRBY x 7", -3),
    ("INCRBYFLOAT x 1.5", b"-1.5"),
    ("GET x", b"-1.5"),
)
scenario("conditional", ("SET x a", ok), ("DELEX x IFEQ b", 0), ("DELEX x IFEQ a", 1), ("EXISTS x", 0))


@case("command.msetex", "MSETEX MGET PEXPIRETIME TIME")
def msetex(t):
    c = t.db
    c.check("MSETEX 2 x a y b EX 60 NX", 1)
    c.check("MGET x y", [b"a", b"b"])
    deadline = c("PEXPIRETIME", "x")
    sec, usec = c("TIME")
    eq(55000 <= deadline - int(sec) * 1000 - int(usec) // 1000 <= 60000, True)
    c.check("PEXPIRETIME y", deadline)
    for condition in ("NX", "XX"):
        c.check(("MSETEX", 2, "z", "new", "x", "bad", condition, "EX", 1), 0)
        c.check("MGET x y z", [b"a", b"b", None])
        c.check("PEXPIRETIME x", deadline)
    c.check("MSETEX 2 x u y v KEEPTTL", 1)
    c.check("MGET x y", [b"u", b"v"])
    c.check("PEXPIRETIME x", deadline)
    c.check("PEXPIRETIME y", deadline)
    start = time.monotonic()
    c.check("MSETEX 2 x c y d XX PX 300", 1)
    c.check("MGET x y", [b"c", b"d"])
    short = c("PEXPIRETIME", "x")
    c.check("PEXPIRETIME y", short)
    sec, usec = c("TIME")
    eq(0 < short - int(sec) * 1000 - int(usec) // 1000 <= 300, True)

    def expired():
        pair = c("MGET", "x", "y")
        if pair == [None, None]:
            eq(time.monotonic() - start >= 0.28, True)
            return True
        eq(pair, [b"c", b"d"])
        return False

    eventually(expired)


scenario("lcs", ("MSET a abcd b abxd", ok), ("LCS a b", b"abd"), ("LCS a b LEN", 3))
scenario(
    "keys",
    ("SET a v", ok),
    ("TYPE a", b"string"),
    ("COPY a b", 1),
    ("RENAMENX a b", 0),
    ("RENAME b c", ok),
    ("KEYS *", {b"a", b"c"}),
    ("TOUCH a c d", 2),
    ("GET c", b"v"),
    ("DEL a", 1),
    ("RANDOMKEY", b"c"),
)
scenario(
    "db",
    ("SET a v", ok),
    ("MOVE a 1", 1),
    ("GET a", None),
    ("SELECT 1", ok),
    ("GET a", b"v"),
    ("SWAPDB 0 1", ok),
    ("DBSIZE", 0),
    ("SELECT 0", ok),
    ("GET a", b"v"),
    ("FLUSHDB", ok),
    ("DBSIZE", 0),
    ("FLUSHALL", ok),
)
scenario(
    "bitmap",
    ("SETBIT b 1 1", 0),
    ("SETBIT b 1 1", 1),
    ("GETBIT b 1", 1),
    ("BITCOUNT b", 1),
    ("BITPOS b 1", 1),
    ("BITOP NOT c b", 1),
    ("GET c", b"\xbf"),
    ("BITFIELD b SET u8 0 255 INCRBY u8 0 1", [64, 0]),
    ("BITFIELD_RO b GET u8 0", [0]),
)
scenario("hll", ("PFADD a x y z", 1), ("PFADD b y z", 1), ("PFMERGE d a b", ok), ("PFCOUNT d", 3))
scenario(
    "list",
    ("LPUSHX k x", 0),
    ("RPUSHX k x", 0),
    ("LPUSH k b a", 2),
    ("RPUSH k c", 3),
    ("LRANGE k 0 -1", abc),
    ("LLEN k", 3),
    ("LINDEX k -1", b"c"),
    ("LINSERT k BEFORE c d", 4),
    ("LPOS k d", 2),
    ("LSET k 2 a", ok),
    ("LREM k -1 a", 1),
    ("LTRIM k 0 1", ok),
    ("RPOP k", b"b"),
    ("LPOP k", b"a"),
    ("EXISTS k", 0),
)
scenario(
    "list-move",
    ("RPUSH a a b c", 3),
    ("LMOVE a b RIGHT LEFT", b"c"),
    ("LMOVE a b LEFT RIGHT", b"a"),
    ("LMPOP 2 b a RIGHT COUNT 3", [b"b", [b"a", b"c"]]),
    ("LRANGE a 0 -1", [b"b"]),
)
scenario(
    "list-bulk",
    ("RPUSH a a b c", 3),
    ("LMOVEM a b LEFT RIGHT EXACTLY 2 BULK", abc[:2]),
    ("LRANGE b 0 -1", abc[:2]),
)
scenario(
    "sort", ("RPUSH l 2 3 1", 3), ("SORT l", [b"1", b"2", b"3"]), ("SORT_RO l DESC", [b"3", b"2", b"1"])
)
scenario(
    "hash",
    ("HSET h a 1 b 2", 2),
    ("HSETNX h a 3", 0),
    ("HEXISTS h a", 1),
    ("HINCRBY h a 2", 3),
    ("HINCRBYFLOAT h b 0.5", b"2.5"),
    ("HSTRLEN h b", 3),
    ("HLEN h", 2),
    ("HKEYS h", {b"a", b"b"}),
    ("HVALS h", {b"3", b"2.5"}),
    ("HMGET h b missing a", [b"2.5", None, b"3"]),
    ("HDEL h a", 1),
    ("HSET h b z", 0),
    ("HGET h b", b"z"),
    ("HGETALL h", [b"b", b"z"]),
    ("HRANDFIELD h", b"b"),
)
scenario(
    "hash-getdel",
    ("HSETEX h EX 60 FIELDS 2 a x b y", 1),
    ("HGETEX h PERSIST FIELDS 1 b", [b"y"]),
    ("HGETDEL h FIELDS 2 b a", [b"y", b"x"]),
    ("EXISTS h", 0),
)
scenario(
    "set",
    ("SADD a a b c c", 3),
    ("SISMEMBER a c", 1),
    ("SMISMEMBER a a d", [1, 0]),
    ("SCARD a", 3),
    ("SMEMBERS a", set(abc)),
    ("SMOVE a b a", 1),
    ("SREM a c", 1),
    ("SRANDMEMBER b", b"a"),
    ("SPOP a", b"b"),
    ("EXISTS a", 0),
)
scenario(
    "set-algebra",
    ("SADD a x y", 2),
    ("SADD b y z", 2),
    ("SDIFF a b", [b"x"]),
    ("SINTER a b", [b"y"]),
    ("SUNION a b", {b"x", b"y", b"z"}),
    ("SINTERSTORE i a b", 1),
    ("SDIFFSTORE d a b", 1),
    ("SUNIONSTORE u a b", 3),
    ("SMEMBERS u", {b"x", b"y", b"z"}),
    ("SINTERCARD 2 a b", 1),
)
scenario(
    "set-card", ("SADD a x y", 2), ("SADD b y z", 2), ("SDIFFCARD 2 a b", 1), ("SUNIONCARD 2 a b", 3)
)
scenario(
    "zset",
    ("ZADD k 1 b 1 a 2 c", 3),
    ("ZADD k NX 4 b", 0),
    ("ZCARD k", 3),
    ("ZRANK k b", 1),
    ("ZREVRANK k c", 0),
    ("ZRANGE k 0 -1", abc),
    ("ZRANGE k 0 -1 REV", abc[::-1]),
    ("ZCOUNT k (1 +inf", 1),
    ("ZRANGE k 1 1 BYSCORE", abc[:2]),
    ("ZRANGE k 2 2 BYSCORE REV", [b"c"]),
    ("ZINCRBY k 1 c", b"3"),
    ("ZSCORE k c", b"3"),
    ("ZMSCORE k a d", [b"1", None]),
    ("ZRANGESTORE d k 0 0", 1),
    ("ZRANDMEMBER d", b"a"),
    ("ZREM k b", 1),
    ("ZPOPMIN k", [b"a", b"1"]),
    ("ZPOPMAX k", [b"c", b"3"]),
)
scenario(
    "zlex",
    ("ZADD k 0 a 0 b 0 c", 3),
    ("ZLEXCOUNT k [a (c", 2),
    ("ZRANGE k - + BYLEX", abc),
    ("ZRANGE k + - BYLEX REV", abc[::-1]),
    ("ZREMRANGEBYLEX k [b [b", 1),
    ("ZREMRANGEBYRANK k 0 0", 1),
    ("ZREMRANGEBYSCORE k 0 0", 1),
)
scenario(
    "zalgebra",
    ("ZADD a 1 x 2 y", 2),
    ("ZADD b 4 y 5 z", 2),
    ("ZDIFF 2 a b", [b"x"]),
    ("ZINTER 2 a b WITHSCORES", [b"y", b"6"]),
    ("ZUNION 2 a b", [b"x", b"z", b"y"]),
    ("ZDIFFSTORE d 2 a b", 1),
    ("ZINTERSTORE i 2 a b", 1),
    ("ZUNIONSTORE u 2 a b", 3),
    ("ZINTERCARD 2 a b", 1),
    ("ZMPOP 2 u d MAX COUNT 1", [b"u", [[b"y", b"6"]]]),
)
scenario(
    "zmove",
    ("ZADD a 1 x 2 y", 2),
    ("ZMOVE a b MAX", [[b"y", b"2"]]),
    ("ZRANGE b 0 -1 WITHSCORES", [b"y", b"2"]),
)
scenario(
    "array",
    ("ARSET a 0 a b c", 3),
    ("ARGET a 0", b"a"),
    ("ARLEN a", 3),
    ("ARMSET a 0 z 4 e", 1),
    ("ARMGET a 4 3 0", [b"e", None, b"z"]),
    ("ARGETRANGE a 0 2", [b"z", b"b", b"c"]),
    ("ARDEL a 4", 1),
)
scenario(
    "geo",
    ("GEOADD g 13.361389 38.115556 palermo", 1),
    ("GEOHASH g palermo", [b"sqc8b49rny0"]),
    ("GEODIST g palermo palermo", b"0.0000"),
    ("GEOPOS g missing", [None]),
    ("GEOSEARCH g FROMLONLAT 13.36 38.11 BYRADIUS 2 km", [b"palermo"]),
    ("GEOSEARCH g FROMMEMBER palermo BYRADIUS 1 km", [b"palermo"]),
    ("GEOSEARCHSTORE d g FROMMEMBER palermo BYRADIUS 1 km", 1),
)


@case("command.binary", "SET GET MGET DEL ECHO")
def binary(t):
    c = t.db
    keys = [b"", b"a\0b", b"\xff\r\n"]
    values = [b"\r\n\0", b"", bytes(range(256)) * 2048]
    for k, v in zip(keys, values):
        c.check(("SET", k, v), ok)
        c.check(("GET", k), v)
    c.check(("MGET", *keys), values)
    c.check(("ECHO", keys[2]), keys[2])
    c.check(("DEL", *keys), 3)


@case("command.errors", "GET HSET LPUSH SADD ZADD XADD INCR SET")
def errors(t):
    c = t.db
    c.check("SET k 9223372036854775807", ok)
    c.error("INCR k", "ERR")
    for op in ("HSET k a b", "LPUSH k v", "SADD k v", "ZADD k 1 v", "XADD k * f v"):
        c.error(op, "WRONGTYPE")
    for op in ("SET k v XX NX", "SET k v PX 0", "GET", "SET k v EX bad"):
        c.error(op, "ERR")
    c.check("GET k", b"9223372036854775807")


@case(
    "command.expiry",
    "EXPIRE EXPIREAT EXPIRETIME PEXPIRE PEXPIREAT PEXPIRETIME SET TTL PTTL GETEX PERSIST TIME",
)
def expiry(t):
    c = t.db
    c.check("TTL k", -2)
    c.check("SET k a EX 120", ok)
    eq(110 <= c("TTL", "k") <= 120, True)
    c.check("EXPIRE k 60 NX", 0)
    c.check("PEXPIRE k 10000 LT", 1)
    eq(0 < c("PTTL", "k") <= 10000, True)
    deadline = c("PEXPIRETIME", "k")
    c.check("SET k b KEEPTTL", ok)
    c.check("PEXPIRETIME k", deadline)
    when = int(c("TIME")[0]) + 60
    c.check(("EXPIREAT", "k", when), 1)
    c.check("EXPIRETIME k", when)
    c.check(("PEXPIREAT", "k", when * 1000 + 13), 1)
    c.check("PEXPIRETIME k", when * 1000 + 13)
    c.check("PERSIST k", 1)
    c.check("PERSIST k", 0)
    c.check("GETEX k PX 60000", b"b")
    c.check("GETEX k PERSIST", b"b")
    c.check("TTL k", -1)
    start = time.monotonic()
    c.check("SET k v PX 150", ok)
    timed_expiry(lambda: c("GET", "k"), b"v", start, 0.15)
    c.check("PTTL k", -2)
    c.check("SET k new NX", ok)
    c.check("TTL k", -1)


def member_ttl(prefix, token, setup):
    names = " ".join(
        prefix + x
        for x in (
            "EXPIRE",
            "PEXPIRE",
            "EXPIREAT",
            "PEXPIREAT",
            "EXPIRETIME",
            "PEXPIRETIME",
            "TTL",
            "PTTL",
            "PERSIST",
        )
    )

    @case("command." + prefix.lower() + "-expiry", names)
    def check(t):
        c = t.db
        c.check(setup, 1)
        when = int(c("TIME")[0]) + 120

        def call(op, *args):
            return c(prefix + op, "k", *args, token, 2, "x", "absent")

        eq(call("EXPIRE", 60), [1, -2])
        eq(50 <= call("TTL")[0] <= 60, True)
        eq(call("PEXPIRE", 30000), [1, -2])
        eq(0 < call("PTTL")[0] <= 30000, True)
        eq(call("EXPIREAT", when), [1, -2])
        eq(call("EXPIRETIME"), [when, -2])
        eq(call("PEXPIREAT", when * 1000 + 7), [1, -2])
        eq(call("PEXPIRETIME"), [when * 1000 + 7, -2])
        eq(call("PERSIST"), [1, -2])
        eq(call("TTL"), [-1, -2])
        reader = t.client()
        if prefix == "H":
            c.check("HSET k other kept", 1)
            def read():
                return reader("HGET", "k", "x")
        else:
            c.check("SADD k other", 1)
            def read():
                value = reader("SISMEMBER", "k", "x")
                eq(value in (0, 1), True)
                return b"value" if value else None
        start = time.monotonic()
        eq(call("PEXPIRE", 200), [1, -2])
        elapsed = timed_expiry(read, b"value", start, 0.2)
        eq(call("PTTL"), [-2, -2])
        if prefix == "H":
            reader.check("HGETALL k", [b"other", b"kept"])
        else:
            reader.check("SMEMBERS k", [b"other"])
        return {"elapsed_seconds": elapsed}


member_ttl("H", "FIELDS", "HSET k x value")
member_ttl("S", "MEMBERS", "SADD k x")


@case("command.scan", "SCAN HSCAN SSCAN ZSCAN")
def scan(t):
    c = t.db
    keys = [f"a{i}".encode() for i in range(150)]
    for k in keys:
        c.check(("SET", k, k), ok)
        c.check(("SADD", "s", k), 1)
        c.check(("HSET", "h", k, k), 1)
        c.check(("ZADD", "z", 1, k), 1)
    for cmd in ("SCAN", "HSCAN h", "SSCAN s", "ZSCAN z"):
        cursor = 0
        found = set()
        for _ in range(1000):
            cursor, data = c(*cmd.split(), cursor, "MATCH", "a*", "COUNT", 5)
            if cmd[0] in "HZ":
                eq(len(data) % 2, 0)
                for k, v in zip(data[::2], data[1::2]):
                    eq(v, k if cmd[0] == "H" else b"1")
                data = data[::2]
            found.update(data)
            if int(cursor) == 0:
                break
        else:
            raise AssertionError("cursor did not terminate")
        eq(found, set(keys))


@case("command.script", "EVAL EVALSHA SCRIPT|LOAD SCRIPT|EXISTS SCRIPT|FLUSH EVAL_RO EVALSHA_RO")
def script(t):
    c = t.db
    body = b"return redis.call('GET',KEYS[1])"
    sha = hashlib.sha1(body).hexdigest().encode()
    c.check(("SCRIPT", "LOAD", body), sha)
    c.check(("SCRIPT", "EXISTS", sha), [1])
    c.check(("EVAL", "return redis.call('SET',KEYS[1],ARGV[1])", 1, "k", "v"), ok)
    for op, src in [("EVALSHA", sha), ("EVAL_RO", body), ("EVALSHA_RO", sha)]:
        c.check((op, src, 1, "k"), b"v")
    c.check("SCRIPT FLUSH", ok)
    c.check(("SCRIPT", "EXISTS", sha), [0])
    c.error("EVALSHA " + sha.decode() + " 0", "NOSCRIPT")


@case(
    "command.functions",
    "FUNCTION|LOAD FUNCTION|LIST FUNCTION|DELETE FUNCTION|DUMP FUNCTION|RESTORE FUNCTION|FLUSH FCALL FCALL_RO",
)
def functions(t):
    c = t.db
    body = """#!lua name=bench
redis.register_function{function_name='echoarg',callback=function(keys,args) return args[1] end,flags={'no-writes'}}"""
    c.check(("FUNCTION", "LOAD", body), b"bench")
    eq(len(c("FUNCTION", "LIST")), 1)
    c.check("FCALL echoarg 0 hello", b"hello")
    blob = c("FUNCTION", "DUMP")
    c.check("FUNCTION DELETE bench", ok)
    c.check("FUNCTION LIST", [])
    c.check(("FUNCTION", "RESTORE", blob), ok)
    c.check("FCALL_RO echoarg 0 world", b"world")
    c.check("FUNCTION FLUSH", ok)
    c.check("FUNCTION LIST", [])


@case("command.dump", "DUMP RESTORE")
def dump(t):
    c = t.db
    c.check("RPUSH k a b c", 3)
    blob = c("DUMP", "k")
    c.check(("RESTORE", "dst", 0, blob), ok)
    c.check("LRANGE dst 0 -1", abc)
    try:
        c("RESTORE", "bad", 0, blob[:-1])
    except ReplyError:
        c.check("EXISTS bad", 0)
    else:
        raise AssertionError("truncated payload accepted")


@case(
    "command.client",
    "CLIENT|ID CLIENT|SETNAME CLIENT|GETNAME CLIENT|INFO CLIENT|LIST CLIENT|GETREDIR CLIENT|TRACKING CLIENT|TRACKINGINFO",
)
def client(t):
    c = t.db
    ident = c("CLIENT", "ID")
    c.check("CLIENT SETNAME check", ok)
    c.check("CLIENT GETNAME", b"check")
    for q in ("INFO", "LIST"):
        line = c("CLIENT", q).split()
        eq(f"id={ident}".encode() in line and b"name=check" in line, True)
    c.check("CLIENT TRACKING ON", ok)
    c.check("CLIENT GETREDIR", 0)
    eq(b"on" in c("CLIENT", "TRACKINGINFO")[1], True)
    c.check("CLIENT TRACKING OFF", ok)
    c.check("CLIENT GETREDIR", -1)


@case(
    "command.metadata",
    "COMMAND|COUNT COMMAND|INFO COMMAND|GETKEYS COMMAND|GETKEYSANDFLAGS COMMAND|LIST COMMAND|DOCS",
)
def metadata(t):
    c = t.db
    eq(c("COMMAND", "COUNT"), len(c("COMMAND")))
    eq(c("COMMAND", "INFO", "GET")[0][0].lower(), b"get")
    c.check("COMMAND GETKEYS MSET a 1 b 2", [b"a", b"b"])
    eq(c("COMMAND", "GETKEYSANDFLAGS", "GET", "a")[0][0], b"a")
    eq(b"get" in [x.lower() for x in c("COMMAND", "LIST")], True)
    eq(c("COMMAND", "DOCS", "GET")[0].lower(), b"get")


@case(
    "command.health", "PING INFO LASTSAVE ROLE WAIT SLOWLOG|LEN SLOWLOG|GET MEMORY|USAGE OBJECT|ENCODING"
)
def health(t):
    c = t.db
    c.check("PING", b"PONG")
    eq(b"process_id:" in c("INFO", "server"), True)
    eq(c("LASTSAVE") > 0, True)
    eq(c("ROLE")[0], b"master")
    c.check("WAIT 0 1", 0)
    eq(c("SLOWLOG", "LEN") >= 0, True)
    eq(isinstance(c("SLOWLOG", "GET", 1), list), True)
    c.check("SET k v", ok)
    eq(c("MEMORY", "USAGE", "k") > 0, True)
    eq(bool(c("OBJECT", "ENCODING", "k")), True)


@case("command.acl", "ACL|WHOAMI ACL|USERS ACL|GETUSER ACL|SETUSER ACL|DELUSER AUTH")
def acl(t):
    c = t.db
    c.check("ACL WHOAMI", b"default")
    c.check("ACL SETUSER test on >local-only ~allowed +get", ok)
    eq(b"test" in c("ACL", "USERS"), True)
    eq(bool(c("ACL", "GETUSER", "test")), True)
    user = t.client()
    user.check("AUTH test local-only", ok)
    user.check("GET allowed", None)
    user.error("GET forbidden", "NOPERM")
    user.error("SET allowed no", "NOPERM")
    c.check("ACL DELUSER test", 1)


scenario(
    "more-array",
    ("ARINSERT a first", 0),
    ("ARINSERT a second", 1),
    ("ARCOUNT a", 2),
    ("ARDELRANGE a 0 1", 2),
    ("ARCOUNT a", 0),
)
scenario(
    "increx",
    ("INCREX x BYINT 5", [5, 5]),
    ("INCREX x BYINT 10 UBOUND 8 SATURATE", [8, 3]),
    ("GET x", b"8"),
)
scenario("saddex", ("SADDEX s EX 60 MEMBERS 2 a b", 1), ("SMEMBERS s", {b"a", b"b"}))
scenario(
    "zmovemember",
    ("ZADD a 1 b", 1),
    ("ZMOVEMEMBER a d MEMBERS 2 b b", [[b"b", b"1"]]),
    ("ZRANGE d 0 -1", [b"b"]),
)


@case("command.digest", "DIGEST DELEX")
def digest(t):
    c = t.db
    c.check("SET x alpha", ok)
    a = c("DIGEST", "x")
    c.check("SET x beta", ok)
    b = c("DIGEST", "x")
    eq(a != b, True)
    c.check(("DELEX", "x", "IFDEQ", a), 0)
    c.check(("DELEX", "x", "IFDEQ", b), 1)
    c.check("EXISTS x", 0)


@case("command.array-index", "ARNEXT ARSEEK ARSCAN ARGREP AROP ARINFO ARLASTITEMS")
def array_index(t):
    c = t.db
    c.check("ARINSERT a alpha", 0)
    c.check("ARINSERT a beta", 1)
    c.check("ARNEXT a", 2)
    c.check("ARLASTITEMS a 2", [b"alpha", b"beta"])
    c.check("ARSEEK a 5", 1)
    c.check("ARINSERT a alpha", 5)
    c.check("ARSCAN a 0 6", [[0, b"alpha"], [1, b"beta"], [5, b"alpha"]])
    c.check("ARGREP a - + MATCH alpha", [0, 5])
    c.check("AROP a 0 6 USED", 3)
    eq(bool(c("ARINFO", "a")), True)


@case("command.config", "CONFIG|GET CONFIG|SET CONFIG|RESETSTAT")
def config(t):
    c = t.db
    c.check("CONFIG SET timeout 60", ok)
    c.check("CONFIG GET timeout", [b"timeout", b"60"])
    c.check("CONFIG RESETSTAT", ok)


@case("command.acl-meta", "ACL|CAT ACL|LIST ACL|DRYRUN ACL|LOG ACL|GENPASS")
def acl_meta(t):
    c = t.db
    eq(b"read" in c("ACL", "CAT"), True)
    eq(any(line.startswith(b"user default ") for line in c("ACL", "LIST")), True)
    c.check("ACL DRYRUN default GET k", ok)
    eq(isinstance(c("ACL", "LOG"), list), True)
    eq(len(c("ACL", "GENPASS", 64)), 16)


@case("command.flags", "CLIENT|NO-EVICT CLIENT|NO-TOUCH CLIENT|SETINFO CLIENT|INFO")
def flags(t):
    c = t.db
    c.check("CLIENT NO-EVICT ON", ok)
    c.check("CLIENT NO-TOUCH ON", ok)
    c.check("CLIENT SETINFO LIB-NAME probe", ok)
    fields = dict(x.split(b"=", 1) for x in c("CLIENT", "INFO").split() if b"=" in x)
    eq(fields[b"lib-name"], b"probe")
    eq(set(b"eT").issubset(fields[b"flags"]), True)


@case("command.client-kill", "CLIENT|KILL CLIENT|ID")
def kill_client(t):
    other = t.client()
    ident = other("CLIENT", "ID")
    t.db.check(("CLIENT", "KILL", "ID", ident), 1)
    try:
        other.recv()
    except (EOFError, ConnectionResetError):
        t.db.check(("CLIENT", "KILL", "ID", ident), 0)
    else:
        raise AssertionError("client still connected")


@case("command.reply-skip", "CLIENT|REPLY")
def reply_skip(t):
    c = t.db
    c.send("CLIENT", "REPLY", "SKIP")
    c.send("SET", "k", "v")
    c.check("GET k", b"v")
    c.check("PING", b"PONG")


@case("command.monitor", "MONITOR RESET")
def monitor(t):
    c = t.client()
    c.check("MONITOR", ok)
    t.db.check("SET k hello", ok)
    line = c.recv()
    eq(b'"SET" "k" "hello"' in line, True)
    c.check("RESET", b"RESET")
    c.check("PING", b"PONG")


@case("command.diagnostics", "SLOWLOG|RESET OBJECT|REFCOUNT OBJECT|IDLETIME MODULE|LIST")
def diagnostics(t):
    c = t.db
    c.check("SLOWLOG RESET", ok)
    c.check("SET k v", ok)
    eq(c("OBJECT", "REFCOUNT", "k") >= 1, True)
    eq(c("OBJECT", "IDLETIME", "k") >= 0, True)
    eq(isinstance(c("MODULE", "LIST"), list), True)


def help_test(command):
    @case("help." + command.lower(), command + "|HELP")
    def check(t):
        lines = t.db(command, "HELP")
        eq(isinstance(lines, list) and len(lines) > 1 and all(isinstance(v, bytes) for v in lines), True)


for name in "ACL CLIENT COMMAND CONFIG FUNCTION LATENCY MEMORY MODULE OBJECT SCRIPT SLOWLOG".split():
    help_test(name)


@case("command.compact-payloads", "SET GET MGET HINCRBY HGET")
def compact_payloads(t):
    c = t.db
    for size in (64, 4096, 16384, 524288):
        first, second = b"a" * size, b"b" * size
        c.check(("SET", "k", first, "NX"), ok)
        c.check(("SET", "k", second, "NX"), None)
        c.check("GET k", first)
        c.check(("SET", "k", second), ok)
        c.check("GETDEL k", second)
    for i in range(16):
        c.check(("SET", i, i), ok)
    for width in (4, 16):
        keys = list(reversed(range(width))) + [0, "missing"]
        c.check(("MGET", *keys), [str(x).encode() for x in keys[:-1]] + [None])
    for fields in (8, 512, 4096):
        key = "h" + str(fields)
        pairs = [x for i in range(fields) for x in (i, i)]
        for pos in range(0, len(pairs), 128):
            c.check(("HSET", key, *pairs[pos : pos + 128]), min(fields, 64))
        for i in range(1, 33):
            c.check(("HINCRBY", key, 0, 1), i)
        c.check(("HGET", key, 0), b"32")
        for pos in range(1, fields, 64):
            indexes = range(pos, min(pos + 64, fields))
            c.check(("HMGET", key, *indexes), [str(i).encode() for i in indexes])


@case("protocol.types", "PING ECHO SET GET INCR MGET HELLO")
def protocol_types(t):
    from .wire import Simple

    c = t.db
    eq(type(c("PING")) is Simple, True)
    eq(type(c("ECHO", "OK")) is bytes, True)
    eq(type(c("SET", "n", "1")) is Simple, True)
    eq(type(c("GET", "n")) is bytes, True)
    eq(type(c("INCR", "n")) is int, True)
    c.check("MGET n absent", [b"2", None])
    eq(c("HELLO", 3)[b"proto"], 3)
    c.check("GET absent", None)
    c.check("HSET h a 1 b 2", 2)
    c.check("HGETALL h", {b"a": b"1", b"b": b"2"})
    eq(isinstance(c("HELLO", 2), list), True)
