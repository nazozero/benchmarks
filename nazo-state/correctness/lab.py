"""Disposable loopback topologies. Each node has a private data directory."""

import contextlib
import fcntl
import json
import os
import signal
import socket
import subprocess
import tempfile
from pathlib import Path

from .features import verify_loaded
from .harness import Unverified, case, eventually, free_port, owns_port
from .wire import Client, ReplyError


def labcase(name, commands):
    def register(fn):
        fn.needs_lab = True
        return case(name, commands)(fn)

    return register


def cluster_ports(port, offset):
    for _ in range(128):
        bus = port + offset if offset else free_port()
        if bus <= 65535 and bus != port:
            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1", bus))
                except OSError:
                    pass
                else:
                    return port, bus
        port = free_port()
    raise RuntimeError("no available cluster port pair")


class Node:
    def __init__(self, lab, name, mode, extra):
        self.lab, self.name, self.mode, self.extra = lab, name, mode, extra
        self.work = lab.root / name
        self.work.mkdir()
        self.proc = None
        self.port = None
        self.clients = []
        self.generation = 0

    def connect(self):
        if self.proc.poll() is not None or not owns_port(self.proc.pid, self.port):
            raise RuntimeError("lost ownership of server")
        c = Client(
            self.port,
            f"{self.name}-{self.generation}-{len(self.clients)}",
            self.lab.trace,
            self.lab.options.timeout,
        )
        self.clients.append(c)
        return c

    def start(self, env=None):
        if self.proc is not None and self.proc.poll() is None:
            raise RuntimeError("node already started")
        self.generation += 1
        with Path(__file__).with_name("harness.py").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.port = self.port or free_port()
            argv = self.lab.arguments(self)
            self.lab.trace.event(self.name, "argv", argv)
            log = self.lab.folder / f"{self.name}-{self.generation}.log"
            with log.open("xb") as f:
                self.proc = subprocess.Popen(
                    argv,
                    cwd=self.work,
                    stdin=subprocess.DEVNULL,
                    stdout=f,
                    stderr=f,
                    start_new_session=True,
                    env={**({"DOTNET_ROOT": os.environ["DOTNET_ROOT"]} if "DOTNET_ROOT" in os.environ else {}), "PATH": os.defpath, "HOME": str(self.work), "LC_ALL": "C", **(env or {})},
                )

            def ready():
                if self.proc.poll() is not None:
                    details = log.read_text(errors="replace")
                    if "--aof needs io_uring" in details:
                        raise Unverified("AOF requires io_uring on this host")
                    raise RuntimeError(
                        f"{self.name} startup rejected: " + details[-300:]
                    )
                return owns_port(self.proc.pid, self.port)

            eventually(ready, self.lab.options.timeout)
        if self.mode != "sentinel":
            verify_loaded(self.proc.pid, self.lab.options.modules)
        self.db = self.connect()
        if self.mode in ("always", "everysec", "no") or self.generation > 1:

            def loaded():
                try:
                    self.db("PING")
                except ReplyError as error:
                    return not str(error).startswith("LOADING ")
                return True

            eventually(loaded, self.lab.options.timeout)
        return self

    def stop(self, crash=False):
        p = self.proc
        if not crash:
            for c in self.clients:
                c.close()
        if p is None or p.poll() is not None:
            if crash:
                raise RuntimeError("server exited before crash point")
            return
        sig = signal.SIGKILL if crash else signal.SIGTERM
        self.lab.trace.event(self.name, "stop", int(sig))
        try:
            os.killpg(p.pid, sig)
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=3)
        except ProcessLookupError:
            p.wait()
        if crash:
            for c in self.clients:
                c.close()
        if crash and p.returncode != -signal.SIGKILL:
            raise AssertionError("wrong crash signal")


class Lab:
    def __init__(self, options, folder, trace, root):
        self.options, self.folder, self.trace, self.root = options, folder, trace, Path(root)
        self.nazo = options.engine == "nazo"
        self.nodes = []

    def node(self, name, mode="plain", extra=(), env=None):
        n = Node(self, name, mode, extra)
        self.nodes.append(n)
        return n.start(env)

    def arguments(self, n):
        spec = self.options.profile
        if n.mode == "cluster" and n.generation == 1:
            n.port, n.bus = cluster_ports(n.port, spec["cluster"].get("bus_offset"))
        args = [
            s.replace("{port}", str(n.port)).replace("{dir}", str(n.work)) for s in self.options.argv
        ]
        values = dict(port=n.port, dir=str(n.work), config=str(n.work / "role.conf"))
        if n.mode in ("cluster", "sentinel"):
            role = spec[n.mode]
            if n.mode == "cluster":
                values["bus"] = n.bus
            if not role.get("inherit", n.mode == "cluster"):
                args = args[:1]
            if role.get("external"):
                args[0] = self.options.sentinel_bin
            if role.get("config") and n.generation == 1:
                Path(values["config"]).write_text(role["config"].format_map(values))
            args.extend(s.format_map(values) for s in role["args"])
            if not any("127.0.0.1" in x for x in [*args, role.get("config", "")]):
                raise ValueError("topology requires explicit loopback binding")
        if n.mode in ("always", "everysec", "no"):
            if spec["storage"]["modes"][n.mode] == ["--config", "kevy.toml"]:
                from fleet import configure
                configure(n.work, {"project": "kevy", "persistence": n.mode})
            args.extend(s.format_map(values) for s in spec["storage"]["modes"][n.mode])
        if n.mode == "config" and self.nazo:
            cfg = n.work / "server.conf"
            if n.generation == 1:
                cfg.touch()
            args.extend(["--config", str(cfg)])
        elif n.mode == "config":
            cfg = n.work / "server.conf"
            if not cfg.exists():
                # CONFIG REWRITE persists modules. Supplying them again on restart
                # would try to register each one twice.

                loads = "".join(
                    f"loadmodule {json.dumps(path, ensure_ascii=False)}\n"
                    for path in self.options.modules
                )
                cfg.write_text(f"port {n.port}\nbind 127.0.0.1\ndir {n.work}\n{loads}")
            args = [args[0], str(cfg)]
        if n.mode == "acl":
            path = n.work / "users.acl"
            if not path.exists():
                path.write_text("user default on nopass ~* &* +@all\n")
            args += ["--aclfile", str(path)]
        return args + list(n.extra)


@contextlib.contextmanager
def topology(options, folder, trace):
    with tempfile.TemporaryDirectory() as root, contextlib.ExitStack() as stack:
        lab = Lab(options, folder, trace, root)
        try:
            yield lab
        finally:
            for node in lab.nodes:
                stack.callback(node.stop)
