"""Additional deterministic operations. No credit for disabled or missing features."""

import struct
from pathlib import Path

from .commands import ok, scenario
from .harness import Unverified, case, eventually
from .lab import labcase
from .topology_cases import fields
from .wire import ReplyError, eq

scenario(
    "ring-wrap", ("ARRING a 3 x y", 1), ("ARRING a 3 z w", 0), ("ARLASTITEMS a 3", [b"y", b"z", b"w"])
)
scenario(
    "bitmap-array",
    ("SETBIT k 3 1", 0),
    ("SETBIT k 9 1", 0),
    ("BITRANGEINTARRAY k 0 -1", [3, 9]),
    ("BITRANGEINTARRAY k 0 7 BIT LIMIT 1", [3]),
)
scenario(
    "ts-labels",
    ("TS.CREATE t LABELS site here", ok),
    ("TS.ADD t 1 2", 1),
    ("TS.ADD t 2 3", 2),
    ("TS.QUERYLABELS LABELS", [b"site"]),
    ("TS.QUERYLABELS VALUES site", [b"here"]),
    ("TS.NRANGE 1 t - +", [[1, [b"2"]], [2, [b"3"]]]),
    ("TS.NREVRANGE 1 t - +", [[2, [b"3"]], [1, [b"2"]]]),
)
scenario(
    "json-math",
    ('JSON.SET j $ {"x":2}', ok),
    ("JSON.NUMMULTBY j $.x 2", b"[4]"),
    ("JSON.NUMPOWBY j $.x 2", b"[16]"),
    ("JSON.RESP j", [b"{", b"x", 16]),
)
scenario(
    "quantiles",
    ("TDIGEST.CREATE t", ok),
    ("TDIGEST.ADD t 1 2 3", ok),
    ("TDIGEST.RANK t 2", [1]),
    ("TDIGEST.REVRANK t 2", [1]),
    ("TDIGEST.CDF t 2", [b"0.5"]),
    ("TDIGEST.BYRANK t 0", [b"1"]),
    ("TDIGEST.BYREVRANK t 0", [b"3"]),
    ("TDIGEST.TRIMMED_MEAN t 0 1", b"2"),
    ("TDIGEST.MERGE d 1 t", ok),
    ("TDIGEST.MAX d", b"3"),
)
scenario(
    "hash-import",
    ("HIMPORT PREPARE p a b", ok),
    ("HIMPORT SET h p x y", ok),
    ("HMGET h b a", [b"y", b"x"]),
    ("HIMPORT DISCARD p", 1),
    ("HIMPORT DISCARD p", 0),
    ("HIMPORT PREPARE q a", ok),
    ("HIMPORT DISCARDALL", 1),
    ("HIMPORT DISCARDALL", 0),
)
scenario(
    "sketch-frequency", ("TOPK.RESERVE t 2", ok), ("TOPK.INCRBY t a 3", [None]), ("TOPK.COUNT t a", [3])
)
scenario("hyperloglog-encoding", ("PFADD h v", 1), ("PFDEBUG ENCODING h", b"sparse"))
scenario("hyperloglog-selftest", ("PFSELFTEST", ok))
scenario(
    "cache-optin",
    ("CLIENT TRACKING ON OPTIN", ok),
    ("CLIENT CACHING YES", ok),
    ("GET k", None),
    ("CLIENT TRACKING OFF", ok),
)


@case("admin.pause", "CLIENT|PAUSE CLIENT|UNPAUSE")
def pause(t):
    w = t.client()
    t.db.check("CLIENT PAUSE 5000 WRITE", ok)
    w.send("SET", "key", "value")
    t.db.check("GET key", None)
    t.db.check("CLIENT UNPAUSE", ok)
    eq(w.recv(), ok)
    t.db.check("GET key", b"value")


@labcase("admin.acl-files", "ACL|SAVE ACL|LOAD")
def users(t):
    n = t.node("db", "acl")
    c = n.db
    c.check("ACL SETUSER temp off", ok)
    c.check("ACL SAVE", ok)
    eq(b"temp" in (n.work / "users.acl").read_bytes(), True)
    c.check("ACL DELUSER temp", 1)
    c.check("ACL LOAD", ok)
    eq(b"temp" in c("ACL", "USERS"), True)


@case("admin.bless", "BLESS BLESS|SET BLESS|GET BLESS|SCAN BLESS|CLEAR")
def bless(t):
    c = t.db
    c.check("SET k v", ok)
    c.check("BLESS SET k no-evict", 1)
    c.check("BLESS SET k no-evict", 0)
    c.check("BLESS GET k", [b"NO-EVICT"])
    cursor, keys = 0, set()
    for _ in range(4096):
        cursor, page = c("BLESS", "SCAN", cursor, "no-evict")
        keys.update(page)
        if int(cursor) == 0:
            break
    eq(int(cursor), 0)
    eq(keys, {b"k"})
    c.check("BLESS CLEAR k no-evict", 1)
    c.check("BLESS GET k", [])


@case("admin.hotkeys", "HOTKEYS HOTKEYS|START HOTKEYS|STOP HOTKEYS|GET HOTKEYS|RESET HOTKEYS|HELP")
def hotkeys(t):
    c = t.db
    eq(len(c("HOTKEYS", "HELP")) > 1, True)
    c.check("HOTKEYS START METRICS 1 CPU", ok)
    for _ in range(20):
        c.check("GET hello", None)
    c.check("HOTKEYS STOP", ok)
    eq(fields(c("HOTKEYS", "GET")[0])[b"tracking-active"], 0)
    c.check("HOTKEYS RESET", ok)


@case(
    "admin.latency",
    "LATENCY LATENCY|DOCTOR LATENCY|HISTORY LATENCY|HISTOGRAM LATENCY|LATEST LATENCY|RESET",
)
def latency(t):
    c = t.db
    c.check("GET absent", None)
    eq(bool(c("LATENCY", "DOCTOR")), True)
    eq(isinstance(c("LATENCY", "HISTORY", "command"), list), True)
    eq(isinstance(c("LATENCY", "LATEST"), list), True)
    eq(fields(fields(c("LATENCY", "HISTOGRAM", "GET"))[b"get"])[b"calls"] >= 1, True)
    eq(c("LATENCY", "RESET") >= 0, True)


@case("admin.latency-graph", "LATENCY|GRAPH")
def graph(t):
    t.db.error("LATENCY GRAPH nonexistent", "ERR No samples")


@case("admin.memory", "MEMORY MEMORY|STATS")
def memory(t):
    c = t.db
    c.check("SET k value", ok)
    stats = fields(c("MEMORY", "STATS"))
    if b"keys.count" not in stats:
        raise Unverified("MEMORY STATS lacks the Redis keys.count field")
    eq(stats[b"keys.count"], 1)


@case("admin.memory-maintenance", "MEMORY|DOCTOR MEMORY|PURGE")
def memory_maintenance(t):
    c = t.db
    c.check("SET k value", ok)
    eq(bool(c("MEMORY", "DOCTOR")), True)
    c.check("MEMORY PURGE", ok)
    c.check("GET k", b"value")


@case("admin.allocator", "MEMORY|MALLOC-STATS")
def allocator(t):
    stats = t.db("MEMORY", "MALLOC-STATS")
    if b"not supported" in stats.lower():
        raise Unverified("allocator does not expose statistics")
    eq(len(stats) > 100, True)


@case("admin.frequency", "OBJECT|FREQ")
def frequency(t):
    t.db.check("CONFIG SET maxmemory-policy allkeys-lfu", ok)
    t.db.check("SET k v", ok)
    eq(0 <= t.db("OBJECT", "FREQ", "k") <= 255, True)


@case("admin.art", "LOLWUT")
def art(t):
    reply = t.db("LOLWUT")
    eq(isinstance(reply, bytes) and len(reply) > 10, True)


@case("admin.json-debug", "JSON.DEBUG")
def json_memory(t):
    c = t.db
    c.check("JSON.SET k $ [1]", ok)
    before = c("JSON.DEBUG", "MEMORY", "k")
    c.check("JSON.ARRAPPEND k $ 11 22 33", [4])
    after = c("JSON.DEBUG", "MEMORY", "k")
    # A small append may fit in allocated capacity.
    eq(all(type(n) is int and n > 0 for n in (before, after)), True)
    c.check("JSON.ARRLEN k $", [4])
    return {"bytes_before": before, "bytes_after": after}


def bloom(family):
    @case("sketch.debug-" + family.lower(), family + ".DEBUG")
    def debug_sketch(t):
        t.db.check((family + ".INSERT", "k", "ITEMS", "a"), [1])
        eq(bool(t.db(family + ".DEBUG", "k")), True)

    @case(
        "sketch." + family.lower(),
        " ".join(
            family + "." + name
            for name in ["INSERT", "INFO", "SCANDUMP", "LOADCHUNK"]
            + (["INSERTNX", "COMPACT"] if family == "CF" else [])
        ),
    )
    def check(t):
        c = t.db
        c.check((family + ".INSERT", "k", "ITEMS", "a", "b"), [1, 1])
        if family == "CF":
            c.check("CF.INSERTNX k ITEMS a b", [0, 0])
            c.check("CF.COMPACT k", ok)
        eq(fields(c(family + ".INFO", "k"))[b"Number of items inserted"], 2)
        cursor = 0
        for _ in range(100):
            cursor, blob = c(family + ".SCANDUMP", "k", cursor)
            if not cursor:
                break
            c.check((family + ".LOADCHUNK", "dest", cursor, blob), ok)
        eq(cursor, 0)
        c.check((family + ".MEXISTS", "dest", "a", "b"), [1, 1])


for family in ("BF", "CF"):
    bloom(family)


def info(family, setup):
    @case("sketch." + family.lower(), family + ".INFO")
    def check(t):
        t.db.check(setup, ok)
        row = t.db(family + ".INFO", "k")
        eq(len(row) >= 4 and len(row) % 2 == 0, True)
        eq(all(isinstance(k, bytes) for k in row[::2]), True)


for family, setup in [
    ("CMS", "CMS.INITBYDIM k 10 2"),
    ("TOPK", "TOPK.RESERVE k 2"),
    ("TDIGEST", "TDIGEST.CREATE k"),
]:
    info(family, setup)


def configuration(op):
    @case(
        "search.config-" + op.lower(), op + " " + " ".join(op + "|" + s for s in ("GET", "SET", "HELP"))
    )
    def check(t):
        c = t.db
        c.check((op, "SET", "TIMEOUT", 321), ok)
        c.check((op, "GET", "TIMEOUT"), [[b"TIMEOUT", b"321"]])
        eq(c(op, "HELP", "TIMEOUT")[0][-1], b"321")


for op in ("FT.CONFIG", "_FT.CONFIG"):
    configuration(op)


def index(c):
    c.check("FT.CREATE i ON HASH PREFIX 1 doc: SCHEMA title TEXT tag TAG", ok)
    for i in range(4):
        c.check(("HSET", "doc:" + str(i), "title", "alpha", "tag", "red"), 2)


@case("search.docs", "FT.ADD FT.GET FT.MGET FT.SAFEADD FT.DEL FT.DROP")
def docs(t):
    c = t.db
    index(c)
    c.check("FT.ADD i doc:a 1 FIELDS title one", ok)
    c.check("FT.SAFEADD i doc:b 1 FIELDS title two", ok)
    c.check("FT.GET i doc:a", [b"title", b"one"])
    c.check("FT.MGET i doc:b doc:a", [[b"title", b"two"], [b"title", b"one"]])
    c.check("FT.DEL i doc:b DD", 1)
    c.check("EXISTS doc:b", 0)
    c.check("FT.DROP i KEEPDOCS", ok)
    c.check("EXISTS doc:a", 1)


@case(
    "search.query",
    "FT.INFO FT.EXPLAIN FT.EXPLAINCLI FT.PROFILE FT.SPELLCHECK FT.TAGVALS FT._LIST FT.ALTER",
)
def query(t):
    c = t.db
    index(c)
    eq(fields(c("FT.INFO", "i"))[b"index_name"], b"i")
    c.check("FT._LIST", [b"i"])
    c.check("FT.ALTER i SCHEMA ADD rank NUMERIC", ok)
    c.check("FT.TAGVALS i tag", [b"red"])
    eq(b"alpha" in c("FT.EXPLAIN", "i", "alpha"), True)
    eq(b"alpha" in b" ".join(c("FT.EXPLAINCLI", "i", "alpha")), True)
    eq(c("FT.PROFILE", "i", "SEARCH", "QUERY", "alpha")[0][0], 4)
    c.check("FT.SPELLCHECK i alpha", [])


@case("search.cursor", "FT.AGGREGATE FT.CURSOR FT.CURSOR|READ FT.CURSOR|DEL FT.CURSOR|GC")
def cursor(t):
    c = t.db
    index(c)

    def begin():
        rows, cursor = c("FT.AGGREGATE", "i", "*", "LOAD", 1, "@__key", "WITHCURSOR", "COUNT", 1)
        eq(cursor > 0, True)
        return rows[1:], cursor

    rows, token = begin()
    for _ in range(6):
        if not token:
            break
        page, token = c("FT.CURSOR", "READ", "i", token, "COUNT", 1)
        rows.extend(page[1:])
    eq(token, 0)
    eq(sorted(fields(r)[b"__key"] for r in rows), [f"doc:{i}".encode() for i in range(4)])
    _, token = begin()
    c.check(("FT.CURSOR", "DEL", "i", token), ok)
    eq(c("FT.CURSOR", "GC", "i", 0) >= 0, True)


@case(
    "search.alias",
    "FT.ALIASADD FT.ALIASUPDATE FT.ALIASLIST FT.ALIASDEL FT._ALIASADDIFNX FT._ALIASDELIFX",
)
def aliases(t):
    c = t.db
    index(c)
    c.check("FT.CREATE j ON HASH PREFIX 1 other: SCHEMA title TEXT", ok)
    c.check("FT.ALIASADD a i", ok)
    c.check("FT.ALIASLIST i", [b"a"])
    c.check("FT.ALIASUPDATE a j", ok)
    c.check("FT.ALIASLIST j", [b"a"])
    c.check("FT.ALIASDEL a", ok)
    for _ in range(2):
        c.check("FT._ALIASADDIFNX a i", ok)
    for _ in range(2):
        c.check("FT._ALIASDELIFX a", ok)
    c.check("FT.ALIASLIST i", [])


@case("search.idempotent", "FT._CREATEIFNX FT._ALTERIFNX FT._DROPIFX FT._DROPINDEXIFX")
def idempotent(t):
    for drop in ("FT._DROPIFX", "FT._DROPINDEXIFX"):
        for _ in range(2):
            t.db.check("FT._CREATEIFNX i ON HASH SCHEMA title TEXT", ok)
            t.db.check("FT._ALTERIFNX i SCHEMA ADD score NUMERIC", ok)
        for _ in range(2):
            t.db.check((drop, "i"), ok)
        t.db.check("FT._LIST", [])


@case("search.synonyms", "FT.SYNUPDATE FT.SYNDUMP")
def synonym(t):
    index(t.db)
    t.db.check("FT.SYNUPDATE i 1 x y", ok)
    eq(fields(t.db("FT.SYNDUMP", "i")), {b"x": [b"1"], b"y": [b"1"]})


@case("search.hybrid", "FT.HYBRID")
def hybrid(t):
    c = t.db
    c.check(
        "FT.CREATE i ON HASH SCHEMA title TEXT vec VECTOR FLAT 6 TYPE FLOAT32 DIM 2 DISTANCE_METRIC L2",
        ok,
    )
    vec = struct.pack("<ff", 1, 0)
    c.check(("HSET", "doc", "title", "alpha", "vec", vec), 2)
    result = c("FT.HYBRID", "i", "SEARCH", "alpha", "VSIM", "@vec", "$v", "PARAMS", 2, "v", vec)
    eq(b"doc" in repr(result).encode(), True)


@labcase("admin.debug", "DEBUG")
def debug(t):
    c = t.node("db", extra=("--enable-debug-command", "local")).db
    c.check("SET before v", ok)
    c.check("DEBUG RELOAD", ok)
    c.check("GET before", b"v")


@labcase("admin.config-rewrite", "CONFIG CONFIG|REWRITE")
def rewrite(t):
    n = t.node("db", "config")
    c = n.db
    c.check("CONFIG SET timeout 72", ok)
    c.check("CONFIG REWRITE", ok)
    n.stop(crash=True)
    n.start()
    n.db.check("CONFIG GET timeout", [b"timeout", b"72"])


@case("search.debug-catalog", "_FT.DEBUG _FT.DEBUG|HELP")
def catalog(t):
    names = t.db("_FT.DEBUG", "HELP")
    eq(len(names), len(set(names)))
    eq(b"INDEXES" in names, True)


@case("search.synadd", "FT.SYNADD")
def legacy(t):
    index(t.db)
    eq(isinstance(t.db("FT.SYNADD", "i", "x", "y"), int), True)


@case("scripting.eval", "EVAL")
def eval_test(t):
    t.db.check(("EVAL", "return ARGV[1]", 0, "test"), b"test")


@case("scripting.readonly", "EVAL_RO")
def eval_ro(t):
    t.db.check(("EVAL_RO", "return ARGV[1]", 0, "test"), b"test")


def missing_script(cmd):
    @case("scripting." + cmd.lower(), cmd)
    def missing(t):
        t.db.error(cmd + " " + "0" * 40 + " 0", "NOSCRIPT")


for op in ("EVALSHA", "EVALSHA_RO"):
    missing_script(op)


def missing_fn(cmd):
    @case("scripting." + cmd.lower(), cmd)
    def absent(t):
        t.db.error(cmd + " absent 0", "ERR Function not found")


for op in ("FCALL", "FCALL_RO"):
    missing_fn(op)


@case("scripting.debug", "SCRIPT|DEBUG")
def script_debug(t):
    t.db.check("SCRIPT DEBUG NO", ok)


@case("scripting.statistics", "FUNCTION|STATS")
def function_stats(t):
    eq(fields(t.db("FUNCTION", "STATS"))[b"running_script"], None)


def idle(cmd):
    @case("scripting." + cmd.lower() + "-kill", cmd + "|KILL")
    def check(t):
        t.db.error(cmd + " KILL", "NOTBUSY")


for op in ("SCRIPT", "FUNCTION"):
    idle(op)


@case("scripting.empty-cache", "SCRIPT SCRIPT|EXISTS SCRIPT|FLUSH")
def empty_cache(t):
    t.db.check("SCRIPT FLUSH", ok)
    t.db.check("SCRIPT EXISTS " + "0" * 40, [0])


@case("scripting.empty-library", "FUNCTION FUNCTION|LIST FUNCTION|FLUSH")
def empty_library(t):
    t.db.check("FUNCTION FLUSH", ok)
    t.db.check("FUNCTION LIST", [])


@case("scripting.restore-invalid", "FUNCTION|RESTORE")
def bad_restore(t):
    t.db.error("FUNCTION RESTORE invalid", "ERR")


@case("scripting.delete-missing", "FUNCTION|DELETE")
def missing_library(t):
    t.db.error("FUNCTION DELETE absent", "ERR")


@case("scripting.dump-empty", "FUNCTION|DUMP")
def dump_empty(t):
    eq(bool(t.db("FUNCTION", "DUMP")), True)


@case("scripting.readonly-cache", "SCRIPT|LOAD")
def cache(t):
    import hashlib

    src = b"return 1"
    t.db.check(("SCRIPT", "LOAD", src), hashlib.sha1(src).hexdigest().encode())


def module_guard(op):
    @case("admin.module-" + op.lower(), "MODULE|" + op)
    def probe(t):
        # Nonexistent path only; never load a module into an untrusted server.
        t.db("MODULE", op, "./missing.so")
        raise AssertionError("nonexistent module accepted")


for op in ("LOAD", "LOADEX", "UNLOAD"):
    module_guard(op)


@case("admin.module", "MODULE")
def modules(t):
    items = t.db("MODULE", "LIST")
    names = [fields(item)[b"name"] for item in items]
    eq(len(set(names)), len(names))


@case("admin.top-level", "ACL CONFIG OBJECT PUBSUB SLOWLOG XGROUP XINFO")
def containers(t):
    c = t.db
    c.check("ACL WHOAMI", b"default")
    eq(c("CONFIG", "GET", "timeout")[0], b"timeout")
    c.check("OBJECT ENCODING missing", None)
    c.check("PUBSUB CHANNELS", [])
    eq(c("SLOWLOG", "LEN") >= 0, True)
    c.check("XGROUP CREATE stream g 0 MKSTREAM", ok)
    eq(fields(c("XINFO", "GROUPS", "stream")[0])[b"name"], b"g")


@labcase("cluster.syncslots", "CLUSTER|SYNCSLOTS")
def syncslots(t):
    # Only check an invalid task on a fresh node. Do not initiate a replication transport.
    c = t.node("db", "cluster").db
    c("CLUSTER", "SYNCSLOTS", "SYNC", "invalid", 0, 0)
    raise AssertionError("invalid task accepted")


def restricted(cmd, args):
    @case("boundary." + cmd.lower().replace("|", "-"), cmd)
    def check(t):
        t.db(*cmd.split("|"), *args)
        raise Unverified("unexpectedly available; no positive oracle for internal operation")


for op in ("BITCONVERT", "BITROAROP"):
    restricted(op, ("missing",))


@labcase("backup.lifecycle", "BACKUP BACKUP|START BACKUP|SEAL BACKUP|LIST BACKUP|CLEANUP BACKUP|STATUS")
def backup(t):
    from pathlib import Path

    n = t.node("db")
    c = n.db
    c.check("SET before x", ok)
    c.check("BACKUP START", ok)
    eventually(lambda: fields(c("BACKUP", "STATUS"))[b"state"] == b"incrementing", 10)
    c.check("SET after y", ok)
    c.check("BACKUP SEAL", ok)
    eq(fields(c("BACKUP", "STATUS"))[b"state"], b"sealed")
    paths = [Path(p.decode()).resolve() for p in c("BACKUP", "LIST")]
    eq(len(paths), 3)
    eq(all(p.is_relative_to(n.work) and p.is_file() and p.stat().st_size > 0 for p in paths), True)
    c.check("BACKUP CLEANUP", ok)
    eq(fields(c("BACKUP", "STATUS"))[b"state"], b"idle")
    eq(any(p.exists() for p in paths), False)


@case("backup.help", "BACKUP|HELP")
def backup_help(t):
    eq(bool(t.db("BACKUP", "HELP")), True)


@case("backup.abort", "BACKUP|ABORT")
def abort(t):
    try:
        t.db.check("BACKUP START", ok)
    except ReplyError:
        t.db("BACKUP", "ABORT")
        raise
    t.db.check("BACKUP ABORT", ok)
    status = fields(t.db("BACKUP", "STATUS"))
    eq(status.get(b"state"), b"failed")
    eq(b"abort" in status.get(b"error", b"").lower(), True)
    return {"abort_reason": status[b"error"].decode(errors="replace")}


@case("backup.idle", "BACKUP|STATUS")
def status(t):
    eq(fields(t.db("BACKUP", "STATUS"))[b"state"], b"idle")


def backup_idle(op):
    @case("backup.idle-" + op.lower(), "BACKUP|" + op)
    def check(t):
        result = t.db("BACKUP", op)
        if op == "LIST":
            eq(result, [])
        elif op == "CLEANUP":
            eq(result, ok)
        else:
            raise AssertionError("seal allowed without backup")


for op in ("SEAL", "CLEANUP", "LIST"):
    backup_idle(op)

INTERNAL = sorted(
    x
    for x in Path(__file__).with_name("gaps.txt").read_text().split()
    if x.startswith("_FT.DEBUG|") and x != "_FT.DEBUG|HELP"
)


@labcase("search.internal-availability", " ".join(INTERNAL))
def internals(t):
    if not t.nazo:
        t.node("check").db("_FT.DEBUG", "HELP")
        raise Unverified("native Search admission contract only")
    for name, extra, error in [
        (
            "disabled",
            (),
            "Debug commands are disabled, please follow the redis configuration guide to enable them",
        ),
        (
            "local",
            ("--enable-debug-command", "local"),
            "ERR This internal debug operation is not available in the native Search engine",
        ),
    ]:
        c = t.node(name, extra=extra).db
        for cmd in INTERNAL:
            try:
                reply = c(*cmd.split("|"))
            except ReplyError as e:
                eq(str(e), error)
            else:
                raise AssertionError((cmd, reply))
    raise Unverified("admission checks passed, native Search explicitly lacks internal operations")


@case("scripting.list-empty", "FUNCTION|LIST")
def list_empty(t):
    t.db.check("FUNCTION LIST", [])


@case("scripting.exists-empty", "SCRIPT|EXISTS")
def exists_empty(t):
    t.db.check(("SCRIPT", "EXISTS", "0" * 40), [0])
