"""Public scope based on Redis 8.12.0 command metadata and private extension APIs."""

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


def visible(options, cmd):
    return options.include_internal or not internal(cmd, options.profile.get("internal_commands", ()))


def selected_case(options, name, targets):
    if options.only and not name.startswith(tuple(options.only)):
        return False
    return all(visible(options, cmd) for cmd in targets)
