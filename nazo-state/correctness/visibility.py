"""Public scope based on Redis 8.12.0 command metadata and private extension APIs."""

from .features import SCRIPTING

# src/commands/*.json: SYSCMD doc_flags or explicitly internal summaries.
SYSTEM = frozenset(
    "DEBUG BITCONVERT BITROAROP PFDEBUG PFSELFTEST REPLCONF RESTORE-ASKING "
    "CLUSTER|SYNCSLOTS PSYNC SYNC XIDMPRECORD XSETID".split()
)
PRIVATE = frozenset("BF.DEBUG CF.DEBUG SENTINEL|IS-MASTER-DOWN-BY-ADDR".split())


def internal(command, extra=()):
    cmd = command.upper()
    return cmd.startswith("_") or any(
        k in SYSTEM or k in PRIVATE or k in extra for k in (cmd, cmd.partition("|")[0])
    )


DEPRECATED = frozenset(
    "BRPOPLPUSH CLUSTER|SLAVES CLUSTER|SLOTS GEORADIUS GEORADIUSBYMEMBER "
    "GEORADIUSBYMEMBER_RO GEORADIUS_RO GETSET HMSET PSETEX QUIT RPOPLPUSH "
    "SENTINEL|SLAVES SETEX SETNX SLAVEOF SUBSTR ZRANGEBYLEX ZRANGEBYSCORE "
    "ZREVRANGE ZREVRANGEBYLEX ZREVRANGEBYSCORE".split()
)
LEGACY_SEARCH = frozenset(
    "FT.ADD FT.SAFEADD FT.DEL FT.DROP FT.GET FT.MGET FT.SYNADD FT.CONFIG _FT.CONFIG".split()
)


def deprecated(command, extra=()):
    cmd = command.upper()
    return any(
        k in DEPRECATED or k in LEGACY_SEARCH or k in extra for k in (cmd, cmd.partition("|")[0])
    )


def visible(options, cmd):
    if getattr(options, "contract_only", False):
        # A non-Redis protocol may reuse Redis command names with different semantics.
        names = (cmd, cmd.partition("|")[0])
        return not any(k in options.profile.get("deprecated_commands", ()) for k in names) and (
            options.include_internal or not any(k in options.profile.get("internal_commands", ()) for k in names)
        )
    if not getattr(options, "include_lua", False) and cmd.upper().partition("|")[0] in SCRIPTING:
        return False
    if deprecated(cmd, options.profile.get("deprecated_commands", ())):
        return False
    return options.include_internal or not internal(cmd, options.profile.get("internal_commands", ()))


def selected_case(options, name, targets):
    if options.only and not name.startswith(tuple(options.only)):
        return False
    return all(visible(options, cmd) for cmd in targets)
