"""Disposable loopback topologies. Each node has a private data directory."""

import contextlib
import fcntl
import os
import signal
import subprocess
import tempfile
from pathlib import Path

from .harness import case, eventually, free_port, owns_port
from .wire import Client, ReplyError


def labcase(name, commands):
    def register(fn):
        fn.needs_lab = True
        return case(name, commands)(fn)

    return register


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
                    env={"PATH": os.defpath, "HOME": str(self.work), "LC_ALL": "C", **(env or {})},
                )

            def ready():
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"{self.name} startup rejected: " + log.read_text(errors="replace")[-300:]
                    )
                return owns_port(self.proc.pid, self.port)

            eventually(ready, self.lab.options.timeout)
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
        args = [
            s.replace("{port}", str(n.port)).replace("{dir}", str(n.work)) for s in self.options.argv
        ]
        if n.mode == "cluster":
            if not self.nazo and not any(
                args[i : i + 2] == ["--bind", "127.0.0.1"] for i in range(len(args))
            ):
                raise RuntimeError("cluster lab requires explicit loopback binding")
            if self.nazo or self.options.engine == "redis":
                args += ["--cluster-bus-port-protected-mode", "no"]
            if n.generation == 1:
                n.bus = free_port()
                while n.bus == n.port:
                    n.bus = free_port()
            args += [
                "--cluster-enabled",
                "yes",
                "--cluster-port",
                str(n.bus),
                "--cluster-config-file",
                "nodes.conf",
                "--cluster-node-timeout",
                "1500",
            ]
        if n.mode == "sentinel":
            if self.nazo:
                args += ["--sentinel", "--sentinel-config-file", str(n.work / "state.json")]
            else:
                cfg = n.work / "sentinel.conf"
                if not cfg.exists():
                    cfg.write_text(f"port {n.port}\nbind 127.0.0.1\ndir {n.work}\n")
                args = [args[0], str(cfg), "--sentinel"]
        if n.mode in ("always", "everysec", "no"):
            if self.nazo:
                args += ["state", "--appendfsync", n.mode]
            else:
                args += ["--appendonly", "yes", "--appendfsync", n.mode]
        if n.mode == "config" and not self.nazo:
            cfg = n.work / "server.conf"
            if not cfg.exists():
                cfg.write_text(f"port {n.port}\nbind 127.0.0.1\ndir {n.work}\n")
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
