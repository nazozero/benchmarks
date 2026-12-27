"""Optional capabilities are tested even when absent from COMMAND."""

from .commands import ok, scenario
from .harness import case, eventually
from .wire import eq

scenario(
    "json-object",
    ('JSON.SET j $ {"a":1}', ok),
    ("JSON.GET j $.a", b"[1]"),
    ("JSON.NUMINCRBY j $.a 2", b"[3]"),
    ("JSON.OBJLEN j $", [1]),
    ("JSON.OBJKEYS j $", [[b"a"]]),
    ("JSON.TYPE j $.a", [b"integer"]),
    ('JSON.MERGE j $ {"b":true}', ok),
    ("JSON.TOGGLE j $.b", [0]),
    ("JSON.DEL j $.a", 1),
    ("JSON.CLEAR j $", 1),
    ("JSON.GET j", b"{}"),
)
scenario(
    "json-array",
    ("JSON.SET j $ [1,2]", ok),
    ("JSON.ARRAPPEND j $ 3", [3]),
    ("JSON.ARRINSERT j $ 1 4", [4]),
    ("JSON.ARRINDEX j $ 4", [1]),
    ("JSON.ARRLEN j $", [4]),
    ("JSON.ARRPOP j $ -1", [b"3"]),
    ("JSON.ARRTRIM j $ 1 2", [2]),
    ("JSON.GET j", b"[4,2]"),
)
scenario(
    "json-batch",
    ('JSON.MSET a $ "a" b $ "b"', ok),
    ("JSON.MGET b a $", [b'["b"]', b'["a"]']),
    ('JSON.STRAPPEND a $ "c"', [2]),
    ("JSON.STRLEN a $", [2]),
    ("JSON.FORGET a", 1),
)
scenario(
    "ts",
    ("TS.CREATE t LABELS site west", ok),
    ("TS.ADD t 1 2", 1),
    ("TS.MADD t 2 3 t 3 4", [2, 3]),
    ("TS.GET t", [3, b"4"]),
    ("TS.RANGE t 1 2", [[1, b"2"], [2, b"3"]]),
    ("TS.REVRANGE t 2 3", [[3, b"4"], [2, b"3"]]),
    ("TS.QUERYINDEX site=west", [b"t"]),
    ("TS.DEL t 2 3", 2),
    ("TS.INCRBY t 2 TIMESTAMP 4", 4),
    ("TS.DECRBY t 1 TIMESTAMP 5", 5),
    ("TS.GET t", [5, b"3"]),
)
scenario(
    "bloom",
    ("BF.RESERVE bf 0.001 1000", ok),
    ("BF.ADD bf a", 1),
    ("BF.EXISTS bf a", 1),
    ("BF.MADD bf a b", [0, 1]),
    ("BF.MEXISTS bf a b", [1, 1]),
    ("BF.CARD bf", 2),
)
scenario(
    "cuckoo",
    ("CF.RESERVE c 1024", ok),
    ("CF.ADD c a", 1),
    ("CF.ADDNX c a", 0),
    ("CF.EXISTS c a", 1),
    ("CF.COUNT c a", 1),
    ("CF.MEXISTS c a", [1]),
    ("CF.DEL c a", 1),
)
scenario(
    "cms",
    ("CMS.INITBYDIM c 200 5", ok),
    ("CMS.INCRBY c a 5", [5]),
    ("CMS.QUERY c a", [5]),
    ("CMS.INITBYPROB p 0.01 0.01", ok),
    ("CMS.INITBYDIM d 200 5", ok),
    ("CMS.MERGE d 1 c", ok),
    ("CMS.QUERY d a", [5]),
)
scenario(
    "topk",
    ("TOPK.RESERVE t 2", ok),
    ("TOPK.ADD t a", [None]),
    ("TOPK.QUERY t a", [1]),
    ("TOPK.LIST t", [b"a"]),
)
scenario(
    "tdigest",
    ("TDIGEST.CREATE t", ok),
    ("TDIGEST.ADD t 1 2 3", ok),
    ("TDIGEST.MIN t", b"1"),
    ("TDIGEST.MAX t", b"3"),
    ("TDIGEST.QUANTILE t 0 1", [b"1", b"3"]),
    ("TDIGEST.RESET t", ok),
)
scenario(
    "vector",
    ("VADD v VALUES 2 1 0 a", 1),
    ("VADD v VALUES 2 0 1 b", 1),
    ("VCARD v", 2),
    ("VDIM v", 2),
    ("VISMEMBER v a", 1),
    ("VSIM v VALUES 2 1 0 COUNT 1", [b"a"]),
    ("VREM v b", 1),
    ("VRANDMEMBER v", b"a"),
)
scenario(
    "vector-attr",
    ("VADD v VALUES 2 1 0 a", 1),
    ('VSETATTR v a {"x":1}', 1),
    ("VGETATTR v a", b'{"x":1}'),
    ("VRANGE v - + 1", [b"a"]),
)


@case("extension.search", "FT.CREATE FT.SEARCH FT.DROPINDEX")
def search(t):
    c = t.db
    c.check("FT.CREATE idx ON HASH PREFIX 1 doc: SCHEMA title TEXT", ok)
    c.check("HSET doc:1 title alpha", 1)
    c.check("HSET doc:2 title beta", 1)
    eventually(lambda: c("FT.SEARCH", "idx", "alpha", "NOCONTENT") == [1, b"doc:1"])
    c.check("FT.SEARCH idx gamma NOCONTENT", [0])
    c.check("FT.DROPINDEX idx", ok)
    c.check("HGET doc:1 title", b"alpha")


@case("extension.vector-info", "VEMB VINFO VLINKS")
def vector_info(t):
    c = t.db
    c.check("VADD v VALUES 2 1 0 a", 1)
    c.check("VADD v VALUES 2 0 1 b", 1)
    eq([round(float(x), 2) for x in c("VEMB", "v", "a")], [1.0, 0.0])
    eq(bool(c("VINFO", "v")), True)
    # VLINKS returns highest layer first. Only the base layer must connect both nodes.
    eq(c("VLINKS", "v", "a")[-1], [b"b"])


@case(
    "extension.ts-rules", "TS.ALTER TS.CREATERULE TS.DELETERULE TS.INFO TS.MGET TS.MRANGE TS.MREVRANGE"
)
def ts_rules(t):
    c = t.db
    c.check("TS.CREATE src", ok)
    c.check("TS.ALTER src LABELS area n", ok)
    c.check("TS.CREATE dst", ok)
    c.check("TS.CREATERULE src dst AGGREGATION sum 10", ok)
    c.check("TS.ADD src 1 2", 1)
    c.check("TS.ADD src 3 4", 3)
    c.check("TS.ADD src 12 5", 12)
    c.check("TS.GET dst", [0, b"6"])
    c.check("TS.DELETERULE src dst", ok)
    eq(bool(c("TS.INFO", "src")), True)
    c.check("TS.MGET FILTER area=n", [[b"src", [], [12, b"5"]]])
    rows = [[1, b"2"], [3, b"4"], [12, b"5"]]
    c.check("TS.MRANGE - + FILTER area=n", [[b"src", [], rows]])
    c.check("TS.MREVRANGE - + FILTER area=n", [[b"src", [], rows[::-1]]])


@case("extension.suggest", "FT.SUGADD FT.SUGGET FT.SUGLEN FT.SUGDEL")
def suggest(t):
    c = t.db
    c.check("FT.SUGADD s hello 1", 1)
    c.check("FT.SUGGET s hel", [b"hello"])
    c.check("FT.SUGLEN s", 1)
    c.check("FT.SUGDEL s hello", 1)
    c.check("FT.SUGLEN s", 0)


@case("extension.dict", "FT.DICTADD FT.DICTDUMP FT.DICTDEL")
def dictionary(t):
    t.db.check("FT.DICTADD d alpha beta", 2)
    eq(sorted(t.db("FT.DICTDUMP", "d")), [b"alpha", b"beta"])
    t.db.check("FT.DICTDEL d beta", 1)
    t.db.check("FT.DICTDUMP d", [b"alpha"])


@case("vector.cosine-vsim", "VADD VSIM VREM DEL")
def vector_vsim(t):
    from .vector import check, boundary
    check(t.db, "vsim")
    boundary(t.db, "vsim")


@case("vector.cosine-ft", "FT.CREATE FT.SEARCH FT.DROPINDEX HSET DEL")
def vector_ft(t):
    from .vector import check, boundary
    check(t.db, "ft")
    boundary(t.db, "ft")


@case("vector.cosine-idx", "IDX.CREATE IDX.QUERY IDX.DROP HSET DEL")
def vector_idx(t):
    from .vector import check, boundary
    check(t.db, "idx")
    boundary(t.db, "idx")
