"""Each scenario gets its own process, directory, port, client set and trace."""

import contextlib
import errno
import fcntl
import os
import secrets
import select
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from .features import verify_loaded
from .wire import Client, eq

CASES = {}


def case(name, commands):
    def add(fn):
        if name in CASES:
            raise ValueError(name)
        CASES[name] = (fn, set(commands.upper().split()))
        return fn

    return add


class Unverified(Exception):
    """A required observation could not be made."""


def eventually(probe, seconds=3):
    end = time.monotonic() + seconds
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() >= end:
            raise TimeoutError("condition not observed before deadline")
        time.sleep(0.005)


def owns_port(pid, port):
    sockets = {
        row.split()[9]
        for row in Path("/proc/net/tcp").read_text().splitlines()[1:]
        if row.split()[1] == f"0100007F:{port:04X}" and row.split()[3] == "0A"
    }
    if not sockets:
        return False
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            if os.readlink(fd) in {f"socket:[{i}]" for i in sockets}:
                return True
        except FileNotFoundError:
            continue
    return False


class Fixture:
    def __init__(self, port, trace, options, connect=True):
        self.port, self.trace, self.options = port, trace, options
        self.clients = []
        self.db = self.client() if connect else None

    def client(self):
        c = Client(self.port, len(self.clients), self.trace, self.options.timeout)
        self.clients.append(c)
        return c

    def blocked(self, *clients):
        expected = {b"127.0.0.1:%d" % c.sock.getsockname()[1] for c in clients}

        def ready():
            for c in clients:
                if select.select([c.sock], [], [], 0)[0]:
                    reply = c.recv()  # propagate explicit command rejection
                    raise AssertionError(f"premature reply {reply!r}")
            rows = self.db("CLIENT", "LIST").splitlines()
            peers = [dict(pair.split(b"=", 1) for pair in line.split() if b"=" in pair) for line in rows]
            if not peers or any(b"flags" not in p or b"addr" not in p for p in peers):
                raise Unverified("CLIENT LIST needs peer addresses and flags")
            return {p[b"addr"] for p in peers if b"b" in p[b"flags"]} == expected

        try:
            eventually(ready)
        except TimeoutError as exc:
            raise Unverified("blocking state never observed") from exc


def free_port():
    # Avoid collisions with concurrent outbound ephemeral client connections.
    first, last = map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
    for _ in range(256):
        port = secrets.randbelow(65535 - 1024) + 1024
        if first <= port <= last:
            continue
        with socket.socket() as reservation:
            try:
                reservation.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.errno in (errno.EADDRINUSE, errno.EACCES):
                    continue
                raise
            return port
    raise RuntimeError("no free non-ephemeral test port")


@contextlib.contextmanager
def server(options, folder, trace, *, connect=True):
    with (
        Path(__file__).open("rb") as lock,
        tempfile.TemporaryDirectory() as work,
        (folder / "server.log").open("wb") as log,
    ):
        # Cooperating runners sharing the same suite serialize only startup.
        fcntl.flock(lock, fcntl.LOCK_EX)
        port = free_port()
        argv = [s.replace("{port}", str(port)).replace("{dir}", work) for s in options.argv]
        trace.event(-1, "argv", argv)
        proc = subprocess.Popen(
            argv,
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            env={**({"DOTNET_ROOT": os.environ["DOTNET_ROOT"]} if "DOTNET_ROOT" in os.environ else {}), "PATH": os.defpath, "HOME": work, "LC_ALL": "C"},
        )
        f = None
        try:

            def ready():
                if proc.poll() is not None:
                    raise RuntimeError(f"startup exit {proc.returncode}")
                return owns_port(proc.pid, port)

            eventually(ready, options.timeout)
            fcntl.flock(lock, fcntl.LOCK_UN)
            verify_loaded(proc.pid, options.modules)
            f = Fixture(port, trace, options, connect)
            yield f
            if proc.poll() is not None:
                raise RuntimeError(f"unexpected server exit {proc.returncode}")
        finally:
            if f:
                for c in f.clients:
                    c.close()
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=2)
                    break
                except ProcessLookupError:
                    proc.wait()
                    break
                except subprocess.TimeoutExpired:
                    continue
            eq(proc.poll() is not None, True)
