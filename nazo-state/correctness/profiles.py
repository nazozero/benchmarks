"""Launch requirements are independent of RESP command discovery."""

import json
from pathlib import Path

ADAPTERS = ("resp", "nazo", "redis", "valkey")


def configure(options, cases):
    spec = json.loads(Path(options.profile).read_text()) if options.profile else {}
    options.engine = options.engine or spec.get("adapter", "resp")
    if options.engine not in ADAPTERS or spec.get("adapter", options.engine) != options.engine:
        raise ValueError("conflicting or unknown launch adapter")
    if set(spec) - {"adapter", "name", "not_applicable", "commands", "scenarios"}:
        raise ValueError("unknown profile keys")
    omitted = spec.get("not_applicable", {})
    if set(omitted) - set(cases) or any(
        not isinstance(r, str) or not r.strip() for r in omitted.values()
    ):
        raise ValueError("specify exact case names and non-empty reasons")
    expected = spec.get("commands", {})
    if not all(k and k == k.upper() and type(v) is bool for k, v in expected.items()):
        raise ValueError("commands map uppercase names to booleans")
    for name, steps in spec.get("scenarios", {}).items():
        add_scenario(cases, name, steps)
    options.profile = spec
    options.label = options.label or spec.get("name") or options.engine
    if not isinstance(options.label, str) or not options.label.strip():
        raise ValueError("invalid label")


def applicability(options, name):
    excluded = options.profile.get("not_applicable", {})
    if name in excluded:
        return "N/A", "profile: " + excluded[name]
    adapter = options.engine
    if name == "search.internal-availability" and adapter != "nazo":
        return "N/A", "native Search debug contract"
    if adapter == "resp":
        if name.startswith(("cluster.", "sentinel.", "storage.")) or name in (
            "admin.acl-files",
            "admin.config-rewrite",
            "admin.debug",
        ):
            return "UNVERIFIED", "requires a compatible startup or storage adapter"
        return None
    if adapter == "nazo":
        if name.startswith(("storage.aof-", "backup.")) or name in (
            "storage.rewrite",
            "storage.waitaof",
        ):
            return "N/A", "AOF-specific operation on native WAL"
    elif name.startswith("storage.fault-") or name in ("storage.checkpoint", "storage.torn-tail"):
        return "N/A", "native WAL contract on AOF"
    return None


def add_scenario(cases, name, steps):
    """A profile may add assertions, never replace a built-in oracle."""
    import re
    from .wire import eq, ReplyError

    key = "profile." + name
    if not re.fullmatch("[a-z0-9_-]+", name) or key in cases or not isinstance(steps, list) or not steps:
        raise ValueError("invalid profile scenario")
    targets = set()
    for step in steps:
        if set(step) not in ({"send", "expect"}, {"send", "error"}):
            raise ValueError("each step requires send and exactly one assertion")
        args = step["send"]
        if not isinstance(args, list) or not args or not all(type(x) in (int, str) for x in args):
            raise ValueError("send requires a list of strings or integers")
        if not isinstance(args[0], str) or not args[0] or " " in args[0]:
            raise ValueError("invalid command")
        targets.add(args[0].upper())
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
            if "expect" in step:
                t.db.check(step["send"], value(step["expect"]))
                continue
            try:
                t.db(*step["send"])
            except ReplyError as e:
                if "unknown command" in str(e).lower() or "unknown subcommand" in str(e).lower():
                    raise
                eq(str(e), step["error"])
            else:
                raise AssertionError("expected error " + step["error"])

    cases[key] = (execute, targets)
