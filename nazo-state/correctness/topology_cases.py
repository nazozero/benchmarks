"""Local nodes only. Verify data and role transitions, not just command acceptance."""

import binascii
import contextlib

from .harness import eventually
from .lab import labcase
from .wire import eq


def fields(row):
    return dict(zip(row[::2], row[1::2]))


def follow(t, command="REPLICAOF"):
    a = t.node("primary")
    b = t.node("replica")
    a.db.check("SET seed initial", b"OK")
    b.db.check((command, "127.0.0.1", a.port), b"OK")
    eventually(lambda: b"master_link_status:up" in b.db("INFO", "replication"), 18)
    eventually(lambda: b.db("GET", "seed") == b"initial", 8)
    return a, b


@labcase("replication.applied", "REPLICAOF WAIT ROLE")
def replicate(t):
    a, b = follow(t)
    b.db.error("SET forbidden 1", "READONLY")
    a.db.check("MSET x 1 y 2", b"OK")
    a.db.check("DEL seed", 1)
    a.db.check("HSET h f v", 1)
    a.db.check("XADD s 1-0 f data", b"1-0")
    a.db.check("WAIT 1 3000", 1)
    b.db.check("MGET seed x y forbidden", [None, b"1", b"2", None])
    b.db.check("HGET h f", b"v")
    b.db.check("XRANGE s - +", [[b"1-0", [b"f", b"data"]]])
    eq(b.db("ROLE")[0], b"slave")
    b.db.check("REPLICAOF NO ONE", b"OK")
    eventually(lambda: b.db("ROLE")[0] == b"master")
    b.db.check("SET x promoted", b"OK")
    a.db.check("GET x", b"1")


@labcase("replication.reconnect", "SLAVEOF")
def reconnect(t):
    a, b = follow(t, "SLAVEOF")
    b.stop(crash=True)
    a.db.check("SET missed suffix", b"OK")
    b.start()
    b.db.check(("SLAVEOF", "127.0.0.1", a.port), b"OK")
    eventually(lambda: b"master_link_status:up" in b.db("INFO", "replication"), 18)
    eventually(lambda: b.db("GET", "missed") == b"suffix")
    b.db.check("GET seed", b"initial")


@labcase("replication.handoff", "FAILOVER")
def handoff(t):
    a, b = follow(t)
    a.db.check("SET marker old", b"OK")
    a.db.check("WAIT 1 3000", 1)
    a.db.check(("FAILOVER", "TO", "127.0.0.1", b.port, "TIMEOUT", 10000), b"OK")
    eventually(lambda: b.db("ROLE")[0] == b"master" and a.db("ROLE")[0] == b"slave", 20)
    b.db.check("GET marker", b"old")
    b.db.check("SET marker new", b"OK")
    eventually(lambda: a.db("GET", "marker") == b"new", 15)
    a.db.error("SET marker split", "READONLY")


def handshake(cmd):
    @labcase("replication." + cmd.lower(), cmd + " REPLCONF")
    def run(t):
        n = t.node("source")
        n.db.check("SET seed value", b"OK")
        c = n.connect()
        c.check("REPLCONF listening-port 0", b"OK")
        c.send(*(["PSYNC", "?", -1] if cmd == "PSYNC" else ["SYNC"]))
        if cmd == "PSYNC":
            response = c.recv().split()
            eq(response[0], b"FULLRESYNC")
            eq(len(response[1]), 40)
            eq(int(response[2]) >= 0, True)
        line = c.f.readline(256)
        while line == b"\n":
            line = c.f.readline(256)
        eq(line[:1], b"$")
        length = int(line[1:])
        eq(0 < length < 16 * 1024 * 1024, True)
        blob = c.f.read(length)
        eq(len(blob), length)
        cfg = t.options.profile.get("storage") or {}
        magic = cfg.get("magic", ["REDIS", "VALKEY"])
        c.log("snapshot-prefix", blob[:12])
        eq(blob.startswith(tuple(x.encode() for x in magic)), True)
        c.log("replication-snapshot", length)
        n.db.check("SET tail after", b"OK")
        for _ in range(10):
            frame = c.recv()
            if frame[0].upper() == b"SET":
                eq(frame[1:3], [b"tail", b"after"])
                return
        raise AssertionError("missing replication suffix")


for command in ("SYNC", "PSYNC"):
    handshake(command)


@labcase(
    "cluster.slot-map",
    "CLUSTER CLUSTER|MYID CLUSTER|MYSHARDID CLUSTER|INFO CLUSTER|HELP CLUSTER|ADDSLOTS CLUSTER|ADDSLOTSRANGE CLUSTER|DELSLOTS CLUSTER|DELSLOTSRANGE CLUSTER|FLUSHSLOTS CLUSTER|SLOTS CLUSTER|SHARDS CLUSTER|KEYSLOT",
)
def slot_map(t):
    n = t.node("node", "cluster")
    c = n.db
    eq(len(c("CLUSTER", "MYID")), 40)
    eq(len(c("CLUSTER", "MYSHARDID")), 40)
    eq(len(c("CLUSTER", "HELP")) > 2, True)
    for k in ("{tag}key", "key{tag}", "other"):
        c.check(
            ("CLUSTER", "KEYSLOT", k), binascii.crc_hqx(b"tag" if "{" in k else k.encode(), 0) % 16384
        )
    c.check("CLUSTER ADDSLOTS 1 2", b"OK")
    c.check("CLUSTER ADDSLOTSRANGE 3 5", b"OK")
    eq(c("CLUSTER", "SLOTS")[0][:2], [1, 5])
    eq(len(c("CLUSTER", "SHARDS")), 1)
    c.check("CLUSTER DELSLOTS 1", b"OK")
    c.check("CLUSTER DELSLOTSRANGE 4 5", b"OK")
    eq(c("CLUSTER", "SLOTS")[0][:2], [2, 3])
    c.check("CLUSTER FLUSHSLOTS", b"OK")
    eq(b"cluster_slots_assigned:0" in c("CLUSTER", "INFO").splitlines(), True)


def healthy(n):
    return b"cluster_state:ok" in n.db("CLUSTER", "INFO").splitlines()


def full(t):
    n = t.node("owner", "cluster")
    n.db.check("CLUSTER ADDSLOTSRANGE 0 16383", b"OK")
    eventually(lambda: healthy(n), 12)
    return n


@labcase(
    "cluster.keys",
    "CLUSTER|COUNTKEYSINSLOT CLUSTER|GETKEYSINSLOT READONLY READWRITE ASKING",
)
def keys(t):
    n = full(t)
    c = n.db
    c.check("READONLY", b"OK")
    c.check("READWRITE", b"OK")
    c.check("ASKING", b"OK")
    c.check("MSET {k}a a {k}b b", b"OK")
    c.error("MSET a 1 b 2", "CROSSSLOT")
    slot = c("CLUSTER", "KEYSLOT", "{k}a")
    c.check(("CLUSTER", "COUNTKEYSINSLOT", slot), 2)
    eq(sorted(c("CLUSTER", "GETKEYSINSLOT", slot, 10)), [b"{k}a", b"{k}b"])


@labcase("cluster.restore-asking", "RESTORE-ASKING")
def restore_asking(t):
    c = full(t).db
    c.check("SET {k}a a", b"OK")
    blob = c("DUMP", "{k}a")
    c.check(("RESTORE-ASKING", "{k}c", 0, blob), b"OK")
    c.check("GET {k}c", b"a")


@labcase("cluster.identity", "CLUSTER|SET-CONFIG-EPOCH CLUSTER|BUMPEPOCH CLUSTER|SAVECONFIG")
def identity(t):
    n = t.node("owner", "cluster")
    c = n.db
    ident = c("CLUSTER", "MYID")
    c.check("CLUSTER SET-CONFIG-EPOCH 10", b"OK")
    eq(c("CLUSTER", "BUMPEPOCH").split()[0] in (b"BUMPED", b"STILL"), True)
    c.check("CLUSTER SAVECONFIG", b"OK")
    n.stop(crash=True)
    n.start()
    n.db.check("CLUSTER MYID", ident)


@labcase("cluster.reset", "CLUSTER|RESET")
def reset(t):
    n = t.node("a", "cluster")
    ident = n.db("CLUSTER", "MYID")
    n.db.check("CLUSTER RESET HARD", b"OK")
    eq(n.db("CLUSTER", "MYID") != ident, True)


def meet(a, b):
    bus = [b.bus] if a.lab.options.profile["cluster"].get("meet_bus", True) else []
    a.db.check(("CLUSTER", "MEET", "127.0.0.1", b.port, *bus), b"OK")
    for x, y in ((a, b), (b, a)):
        ident = y.db("CLUSTER", "MYID")
        eventually(lambda: ident in x.db("CLUSTER", "NODES"), 15)


@labcase("cluster.peer", "CLUSTER|MEET CLUSTER|NODES CLUSTER|COUNT-FAILURE-REPORTS")
def peer(t):
    a, b = t.node("a", "cluster"), t.node("b", "cluster")
    meet(a, b)
    bid = b.db("CLUSTER", "MYID")

    a.db.check(("CLUSTER", "COUNT-FAILURE-REPORTS", bid), 0)


@labcase("cluster.links", "CLUSTER|LINKS")
def links(t):
    a, b = t.node("a", "cluster"), t.node("b", "cluster")
    meet(a, b)
    eventually(lambda: len(a.db("CLUSTER", "LINKS")) > 0, 10)


@labcase("cluster.forget", "CLUSTER|FORGET")
def forget(t):
    a, b = t.node("a", "cluster"), t.node("b", "cluster")
    meet(a, b)
    bid = b.db("CLUSTER", "MYID")
    b.stop(crash=True)
    a.db.check(("CLUSTER", "FORGET", bid), b"OK")
    eq(bid in a.db("CLUSTER", "NODES"), False)


@labcase("cluster.takeover", "CLUSTER|REPLICATE CLUSTER|FAILOVER")
def takeover(t):
    a = full(t)
    b = t.node("follower", "cluster")
    meet(a, b)
    aid = a.db("CLUSTER", "MYID")
    a.db.check("SET before captured", b"OK")
    b.db.check(("CLUSTER", "REPLICATE", aid), b"OK")

    b.db.check("READONLY", b"OK")
    eventually(lambda: b"master_link_status:up" in b.db("INFO", "replication"), 20)
    eventually(lambda: healthy(b), 10)
    b.db.check("GET before", b"captured")
    a.stop(crash=True)
    b.db.check("CLUSTER FAILOVER TAKEOVER", b"OK")
    eventually(lambda: healthy(b) and b.db("ROLE")[0] == b"master", 20)
    b.db.check("GET before", b"captured")
    b.db.check("SET after active", b"OK")
    b.db.check("GET after", b"active")


def replicas(cmd):
    @labcase("cluster." + cmd.lower(), "CLUSTER|" + cmd)
    def inspect(t):
        a = full(t)
        b = t.node("other", "cluster")
        meet(a, b)
        aid = a.db("CLUSTER", "MYID")
        bid = b.db("CLUSTER", "MYID")
        b.db.check(("CLUSTER", "REPLICATE", aid), b"OK")
        eventually(lambda: any(bid in row for row in a.db("CLUSTER", cmd, aid)), 20)


for op in ("SLAVES", "REPLICAS"):
    replicas(op)


@labcase("cluster.ask", "CLUSTER|SETSLOT ASKING")
def redirect(t):
    a = full(t)
    b = t.node("other", "cluster")
    meet(a, b)
    eventually(lambda: healthy(b), 18)
    aid = a.db("CLUSTER", "MYID")
    bid = b.db("CLUSTER", "MYID")
    slot = a.db("CLUSTER", "KEYSLOT", "key")
    b.db.error("GET key", f"MOVED {slot} ")
    b.db.check(("CLUSTER", "SETSLOT", slot, "IMPORTING", aid), b"OK")
    a.db.check(("CLUSTER", "SETSLOT", slot, "MIGRATING", bid), b"OK")
    a.db.error("GET key", f"ASK {slot} ")
    b.db.check("ASKING", b"OK")
    b.db.check("GET key", None)
    b.db.error("GET key", f"MOVED {slot} ")
    for n in (a, b):
        n.db.check(("CLUSTER", "SETSLOT", slot, "STABLE"), b"OK")
    a.db.check("GET key", None)


@labcase("cluster.migrate", "MIGRATE")
def migrate(t):
    a, b = t.node("source"), t.node("dest")
    a.db.check("SET key contents", b"OK")
    a.db.check(("MIGRATE", "127.0.0.1", b.port, "key", 0, 2000), b"OK")
    b.db.check("GET key", b"contents")
    a.db.check("GET key", None)


@labcase("cluster.stats", "CLUSTER|SLOT-STATS")
def stats(t):
    n = full(t)
    slot = n.db("CLUSTER", "KEYSLOT", "key")
    n.db.check("SET key data", b"OK")
    row = n.db("CLUSTER", "SLOT-STATS", "SLOTSRANGE", slot, slot)
    eq(row[0][0], slot)
    eq(fields(row[0][1])[b"key-count"], 1)


@labcase("cluster.migration", "CLUSTER|MIGRATION")
def migration(t):
    n = full(t)
    eq(n.db("CLUSTER", "MIGRATION", "STATUS", "ALL"), [])


def monitor(t, source):
    s = t.node("sentinel", "sentinel")
    s.db.check(("SENTINEL", "MONITOR", "test", "127.0.0.1", source.port, 1), b"OK")
    s.db.check(("SENTINEL", "SET", "test", "down-after-milliseconds", 2000), b"OK")
    return s


@labcase(
    "sentinel.registry",
    "SENTINEL SENTINEL|MYID SENTINEL|HELP SENTINEL|MONITOR SENTINEL|MASTER SENTINEL|MASTERS SENTINEL|GET-MASTER-ADDR-BY-NAME SENTINEL|SENTINELS SENTINEL|SET SENTINEL|CKQUORUM SENTINEL|FLUSHCONFIG SENTINEL|RESET SENTINEL|REMOVE",
)
def registry(t):
    a = t.node("a")
    s = monitor(t, a)
    c = s.db
    ident = c("SENTINEL", "MYID")
    eq(len(ident), 40)
    eq(bool(c("SENTINEL", "HELP")), True)
    eq(fields(c("SENTINEL", "MASTER", "test"))[b"port"], str(a.port).encode())
    eq(fields(c("SENTINEL", "MASTERS")[0])[b"name"], b"test")
    c.check("SENTINEL GET-MASTER-ADDR-BY-NAME test", [b"127.0.0.1", str(a.port).encode()])
    c.check("SENTINEL SENTINELS test", [])
    eq(c("SENTINEL", "CKQUORUM", "test").startswith(b"OK"), True)
    c.check("SENTINEL FLUSHCONFIG", b"OK")
    s.stop(crash=True)
    s.start()
    s.db.check("SENTINEL MYID", ident)
    s.db.check("SENTINEL GET-MASTER-ADDR-BY-NAME test", [b"127.0.0.1", str(a.port).encode()])
    s.db.check("SENTINEL RESET test", 1)
    s.db.check("SENTINEL REMOVE test", b"OK")
    s.db.check("SENTINEL MASTERS", [])


@labcase(
    "sentinel.diagnostics",
    "SENTINEL|DEBUG SENTINEL|CONFIG SENTINEL|SIMULATE-FAILURE SENTINEL|PENDING-SCRIPTS SENTINEL|INFO-CACHE",
)
def diagnostics(t):
    a = t.node("a")
    c = monitor(t, a).db
    eq(bool(c("SENTINEL", "DEBUG")), True)
    eq(bool(c("SENTINEL", "CONFIG", "GET", "*")), True)
    eq(b"crash-after-election" in c("SENTINEL", "SIMULATE-FAILURE", "help"), True)
    c.check("SENTINEL PENDING-SCRIPTS", [])
    eventually(lambda: len(c("SENTINEL", "INFO-CACHE", "test")) >= 2, 10)


@labcase("sentinel.vote", "SENTINEL|IS-MASTER-DOWN-BY-ADDR")
def vote(t):
    a = t.node("a")
    c = monitor(t, a).db
    eq(c("SENTINEL", "IS-MASTER-DOWN-BY-ADDR", "127.0.0.1", a.port, 0, "*")[0], 0)


def promote(automatic):
    cmd = "SENTINEL|REPLICAS SENTINEL|SLAVES"

    @labcase(
        "sentinel." + ("crash" if automatic else "failover"), cmd if automatic else "SENTINEL|FAILOVER"
    )
    def check(t):
        a, b = follow(t)
        a.db.check("SET mark protected", b"OK")
        a.db.check("WAIT 1 3000", 1)
        c = monitor(t, a).db
        for sub in ("REPLICAS", "SLAVES"):
            eventually(
                lambda: any(
                    fields(r)[b"port"] == str(b.port).encode() for r in c("SENTINEL", sub, "test")
                ),
                20,
            )

        def eligible():
            row = fields(c("SENTINEL", "REPLICAS", "test")[0])
            return (
                b"disconnected" not in row[b"flags"]
                and row[b"runid"]
                and row[b"master-link-status"] == b"ok"
                and int(row[b"master-port"]) == a.port
            )

        eventually(eligible, 18)
        if automatic:
            a.stop(crash=True)
        else:
            c.check("SENTINEL FAILOVER test", b"OK")
        eventually(
            lambda: (
                c("SENTINEL", "GET-MASTER-ADDR-BY-NAME", "test") == [b"127.0.0.1", str(b.port).encode()]
            ),
            40,
        )
        b.db = b.connect()
        eq(b.db("ROLE")[0], b"master")
        b.db.check("GET mark", b"protected")
        b.db.check("SET post ok", b"OK")
        if not automatic:

            def demoted():
                try:
                    with contextlib.closing(a.connect()) as old:
                        return (
                            old("ROLE")[0] == b"slave"
                            and b"master_link_status:up" in old("INFO", "replication")
                            and old("GET", "post") == b"ok"
                        )
                except (EOFError, ConnectionResetError, BrokenPipeError):
                    return False

            eventually(demoted, 30)


for automatic in (True, False):
    promote(automatic)


@labcase("cluster.search", "SEARCH.CLUSTERINFO SEARCH.CLUSTERREFRESH")
def search(t):
    c = full(t).db
    c.check("SEARCH.CLUSTERREFRESH", b"OK")
    info = fields(c("SEARCH.CLUSTERINFO"))
    eq(info[b"num_partitions"], 1)
    eq(fields(info[b"shards"][0])[b"slots"], [0, 16383])


@labcase("cluster.series", "TIMESERIES.CLUSTERSET TIMESERIES.REFRESHCLUSTER")
def series(t):
    c = full(t).db
    c.check("TIMESERIES.CLUSTERSET", b"OK")
    c.check("TIMESERIES.REFRESHCLUSTER", b"OK")
    c.check("TS.CREATE t LABELS site x", b"OK")
    c.check("TS.QUERYINDEX site=x", [b"t"])


@labcase("cluster.trim", "TRIMSLOTS")
def trim(t):
    c = full(t).db
    slot = c("CLUSTER", "KEYSLOT", "k")
    c.check("SET k live", b"OK")
    c.error(f"TRIMSLOTS RANGES 1 {slot} {slot}", "ERR")
    c.check("GET k", b"live")
    c.check(("CLUSTER", "DELSLOTS", slot), b"OK")
    c.check(("TRIMSLOTS", "RANGES", 1, slot, slot), b"OK")
    c.check(("CLUSTER", "COUNTKEYSINSLOT", slot), 0)


@labcase("cluster.sflush", "SFLUSH")
def sflush(t):
    c = full(t).db
    c.check("SET a x", b"OK")
    c.check("SET b y", b"OK")
    slot = c("CLUSTER", "KEYSLOT", "a")
    c.check(("SFLUSH", slot, slot), [[slot, slot]])
    c.check("GET a", None)
    c.check("GET b", b"y")


@labcase("cluster.quorum-election", "CLUSTER|MEET CLUSTER|REPLICATE CLUSTER|NODES")
def election(t):
    primary = [t.node(f"p{i}", "cluster") for i in range(3)]
    b = t.node("follower", "cluster")
    a = primary[0]
    for i, node in enumerate(primary):
        node.db.check(("CLUSTER", "ADDSLOTSRANGE", i * 16384 // 3, (i + 1) * 16384 // 3 - 1), b"OK")
    for other in primary[1:] + [b]:
        meet(a, other)
    eventually(lambda: all(healthy(n) for n in primary + [b]), 25)
    key = next(str(i) for i in range(100) if binascii.crc_hqx(str(i).encode(), 0) % 16384 < 5461)
    a.db.check(("SET", key, "safe"), b"OK")
    b.db.check(("CLUSTER", "REPLICATE", a.db("CLUSTER", "MYID")), b"OK")
    eventually(lambda: b"master_link_status:up" in b.db("INFO", "replication"), 20)
    b.db.check("READONLY", b"OK")
    b.db.check(("GET", key), b"safe")
    bid = b.db("CLUSTER", "MYID")
    eventually(
        lambda: all(
            any(bid in row and b"slave" in row for row in n.db("CLUSTER", "NODES").splitlines())
            for n in primary
        ),
        15,
    )
    a.stop(crash=True)
    eventually(lambda: b.db("ROLE")[0] == b"master" and healthy(b), 45)
    b.db.check(("GET", key), b"safe")
    b.db.check(("SET", key, "promoted"), b"OK")
    for peer in primary[1:]:
        eventually(lambda: healthy(peer), 15)
        peer.db.error("GET " + key, "MOVED ")
