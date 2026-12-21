"""Launch requirements are independent of RESP command discovery."""

import json
from pathlib import Path

ADAPTERS = ("resp", "nazo", "redis", "valkey")


def configure(options, cases):
    spec = json.loads(Path(options.profile).read_text()) if options.profile else {}
    options.engine = options.engine or spec.get("adapter", "resp")
    if options.engine not in ADAPTERS or spec.get("adapter", options.engine) != options.engine:
        raise ValueError("conflicting or unknown launch adapter")
    if options.engine != "resp":
        spec = {**preset(options.engine), **spec}
    validate(spec)
    if set(spec) - {
        "adapter",
        "name",
        "not_applicable",
        "commands",
        "scenarios",
        "internal_commands",
        "deprecated_commands",
        "launch",
        "module_dir",
        "modules",
        "cluster",
        "sentinel",
        "storage",
        "tls",
    }:
        raise ValueError("unknown profile keys")
    omitted = spec.get("not_applicable", {})
    if set(omitted) - set(cases) - {"profile." + k for k in spec.get("scenarios", {})} or any(
        not isinstance(r, str) or not r.strip() for r in omitted.values()
    ):
        raise ValueError("specify exact case names and non-empty reasons")
    expected = spec.get("commands", {})
    if not all(k and k == k.upper() and type(v) is bool for k, v in expected.items()):
        raise ValueError("commands map uppercase names to booleans")
    for name, steps in spec.get("scenarios", {}).items():
        add_scenario(
            cases, name, steps, spec.get("internal_commands", []), spec.get("deprecated_commands", [])
        )
    sentinel = spec.get("sentinel") or {}
    if sentinel.get("external"):
        options.sentinel_bin = options.sentinel_bin or sentinel.get("executable")
    options.profile = spec
    options.label = options.label or spec.get("name") or options.engine
    if not isinstance(options.label, str) or not options.label.strip():
        raise ValueError("invalid label")


def applicability(options, name):
    excluded = options.profile.get("not_applicable", {})
    if name in excluded:
        return "N/A", "profile: " + excluded[name]
    spec = options.profile
    adapter = options.engine
    if adapter != "resp" and not spec:
        spec = preset(adapter)
    if name == "search.internal-availability" and adapter != "nazo":
        return "N/A", "native Search debug contract"
    if adapter == "resp" and name in ("admin.acl-files", "admin.config-rewrite", "admin.debug"):
        return "UNVERIFIED", "requires additional server startup flags"
    family, _, op = name.partition(".")
    if family in ("cluster", "sentinel", "storage", "tls"):
        if family not in spec:
            return "UNVERIFIED", "no " + family + " configuration"
        if spec[family] is False:
            return "N/A", family + " disabled by profile"
    if family == "sentinel" and spec[family].get("external") and not options.sentinel_bin:
        return "UNVERIFIED", "external Sentinel required (--sentinel-bin)"
    if family == "backup" and adapter == "nazo":
        return "N/A", "AOF backup contract"
    if family == "storage":
        return storage_status(spec[family], op)
    return None


def preset(engine):
    return json.loads(Path(__file__).with_name("presets").joinpath(engine + ".json").read_text())


def storage_status(cfg, op):
    modes = cfg.get("modes", {})
    if op in ("checkpoint", "rewrite", "waitaof") and op not in cfg.get("commands", []):
        return "N/A", "operation outside storage contract"
    if op in ("save", "bgsave"):
        return None if cfg.get("snapshot") else ("UNVERIFIED", "no snapshot path")
    mode = op.split("-")[-1] if op.startswith(("crash-", "basic-")) else "always"
    if op.startswith(("crash-synced-", "basic-synced-")) and mode not in cfg.get("barriers", {}):
        return "UNVERIFIED", "no explicit synchronization barrier for " + mode
    if op == "checkpoint" or op == "fault-no-eio":
        mode = "no"
    if op.startswith("fault-") or op == "torn-tail":
        if not cfg.get("log"):
            return "UNVERIFIED", "no active log selection"
        if op == "torn-tail":
            if not cfg.get("tail_bytes"):
                return "UNVERIFIED", "no tail repair contract"
        elif op in ("fault-everysec-full", "fault-everysec-crash"):
            mode = "everysec"
            if not cfg.get("retry"):
                return "N/A", "retry not part of the profile"
        elif op == "fault-no-eio":
            if not cfg.get("test_sync_fence"):
                return "N/A", "no explicit sync fence contract"
        elif not cfg.get("failure"):
            return "UNVERIFIED", "no failure contract"
    if mode not in modes:
        return "UNVERIFIED", "missing " + mode + " launch mode"
    return None


def validate(spec):
    def args(a):
        if not isinstance(a, list) or not all(isinstance(x, str) for x in a):
            raise ValueError("expected argument vector")

    args(spec.get("launch", []))
    if "tls" in spec and spec["tls"] is not False:
        tls = spec["tls"]
        if not isinstance(tls, dict) or set(tls) != {"args"}:
            raise ValueError("expected tls.args")
        args(tls["args"])
        if not all(token in " ".join(tls["args"]) for token in ("{cert}", "{key}", "{port}")):
            raise ValueError("TLS needs certificate, key and port placeholders")
    for field in ("internal_commands", "deprecated_commands"):
        names = spec.get(field, [])
        args(names)
        if any(not cmd or cmd.upper() != cmd for cmd in names):
            raise ValueError(f"{field} requires uppercase command names")
    for role in ("cluster", "sentinel"):
        cfg = spec.get(role)
        if cfg is None or cfg is False:
            continue
        if set(cfg) - {"args", "config", "inherit", "external", "bus_offset", "meet_bus", "executable"}:
            raise ValueError("unknown role setting")
        if role == "cluster" and (cfg.get("external") or "executable" in cfg):
            raise ValueError("external executable only valid for Sentinel")
        for key in ("external", "inherit", "meet_bus"):
            if key in cfg and type(cfg[key]) is not bool:
                raise ValueError("expected boolean " + key)
        args(cfg["args"])
        if "bus_offset" in cfg and not 0 < cfg["bus_offset"] < 64511:
            raise ValueError("invalid bus offset")
    cfg = spec.get("storage")
    if cfg is None or cfg is False:
        return
    if set(cfg) - {
        "modes",
        "barriers",
        "snapshot",
        "magic",
        "log",
        "failure",
        "exit_code",
        "retry",
        "tail_bytes",
        "commands",
        "refusal",
        "test_sync_fence",
        "exact_repair",
        "reply_timeout",
    }:
        raise ValueError("unknown storage setting")
    if set(cfg.get("commands", [])) - {"waitaof", "checkpoint", "rewrite"}:
        raise ValueError("unknown storage command contract")
    if cfg.get("failure") not in (None, "exit", "fence"):
        raise ValueError("invalid failure contract")
    if cfg.get("retry"):
        retry = cfg["retry"]
        args(retry["send"])
        if "pending" in retry:
            args(retry["pending"]["send"])
            if not retry["pending"]["send"] or "expect" not in retry["pending"]:
                raise ValueError("expected pending sync assertion")
        if (
            not retry["send"]
            or not retry["failed"]
            or not retry["recovered"]
            or retry["failed"] == retry["recovered"]
        ):
            raise ValueError("invalid retry conditions")
    if "magic" in cfg:
        args(cfg["magic"])
        if not cfg["magic"] or not all(cfg["magic"]):
            raise ValueError("expected nonempty magic")
    if "refusal" in cfg and not cfg["refusal"]:
        raise ValueError("expected refusal prefix")
    if cfg.get("test_sync_fence") and "no" not in cfg.get("barriers", {}):
        raise ValueError("explicit fence requires a barrier")
    for k in ("log", "snapshot"):
        if k in cfg and (not cfg[k] or Path(cfg[k]).is_absolute() or ".." in Path(cfg[k]).parts):
            raise ValueError("expected relative storage path")
    for mode, a in cfg["modes"].items():
        if mode not in ("always", "everysec", "no"):
            raise ValueError("unknown sync policy")
        args(a)
    for mode, b in cfg.get("barriers", {}).items():
        args(b["send"])
        if not b["send"] or "expect" not in b or mode not in cfg["modes"]:
            raise ValueError("invalid barrier")
    if "tail_bytes" in cfg and (type(cfg["tail_bytes"]) != int or cfg["tail_bytes"] < 1):
        raise ValueError("invalid truncation length")


def add_scenario(cases, name, steps, extra=(), retired=()):
    """A profile may add assertions, never replace a built-in oracle."""
    import re

    from .wire import ReplyError, eq

    key = "profile." + name
    if not re.fullmatch("[a-z0-9_-]+", name) or key in cases or not isinstance(steps, list) or not steps:
        raise ValueError("invalid profile scenario")
    targets = set()
    for step in steps:
        if set(step) not in ({"send", "expect"}, {"send", "error"}, {"send", "wire_hex"}):
            raise ValueError("each step requires send and exactly one assertion")
        if "wire_hex" in step and not bytes.fromhex(step["wire_hex"]):
            raise ValueError("expected nonempty wire reply")
        args = step["send"]
        if not isinstance(args, list) or not args:
            raise ValueError("send requires a nonempty argument list")
        for arg in args[1:]:
            if isinstance(arg, dict) and set(arg) == {"hex"}:
                bytes.fromhex(arg["hex"])
            elif type(arg) not in (int, str):
                raise ValueError("expected string, integer or hex argument")
        if not isinstance(args[0], str) or not args[0] or " " in args[0]:
            raise ValueError("invalid command")
        targets.add(args[0].upper())
        if len(args) > 1:
            from .visibility import deprecated, internal

            sub = f"{args[0]}|{args[1]}".upper()
            if internal(sub, extra) or deprecated(sub, retired):
                targets.add(sub)
        if "error" in step and (not isinstance(step["error"], str) or not step["error"]):
            raise ValueError("nonempty exact error required")

    def value(v):
        if isinstance(v, list):
            return [value(x) for x in v]
        if isinstance(v, str):
            return v.encode()
        if v is None or type(v) in (int, float, bool):
            return v
        raise ValueError("unsupported reply type")

    def execute(t):
        for step in steps:
            request = [bytes.fromhex(a["hex"]) if isinstance(a, dict) else a for a in step["send"]]
            if "wire_hex" in step:
                from .oracles import exchange

                exchange(t.db, request, bytes.fromhex(step["wire_hex"]))
                continue
            if "expect" in step:
                t.db.check(request, value(step["expect"]))
                continue
            try:
                t.db(*request)
            except ReplyError as e:
                if "unknown command" in str(e).lower() or "unknown subcommand" in str(e).lower():
                    raise
                eq(str(e), step["error"])
            else:
                raise AssertionError("expected error " + step["error"])

    cases[key] = (execute, targets)
