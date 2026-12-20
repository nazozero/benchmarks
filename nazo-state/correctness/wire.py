"""Bounded RESP2/3 reader. Keep errors, pushes and simple strings distinct."""

import base64
import json
import socket
import threading
import time


class ReplyError(Exception):
    pass


class Push(list):
    pass


class Simple(bytes):
    pass


def encode(value):
    if isinstance(value, bytes):
        return value
    return str(value).encode()


def pack(args):
    parts = [encode(v) for v in args]
    return b"*%d\r\n" % len(parts) + b"".join(b"$%d\r\n" % len(p) + p + b"\r\n" for p in parts)


def read(f, depth=0):
    if depth > 64:
        raise ValueError("excessive nesting")
    line = f.readline(65537)
    if not line:
        raise EOFError("connection closed")
    if not line.endswith(b"\r\n") or len(line) > 65536:
        raise ValueError("invalid RESP line")
    tag, v = line[:1], line[1:-2]
    if tag == b"+":
        return Simple(v)
    if tag == b"-":
        return ReplyError(v.decode(errors="replace"))
    if tag in (b":", b"("):
        return int(v)
    if tag == b",":
        return float(v)
    if tag == b"#" and v in (b"t", b"f"):
        return v == b"t"
    if tag == b"_" and not v:
        return None
    n = int(v)
    if n == -1 and tag in (b"$", b"*"):
        return None
    if not 0 <= n <= 67108864:
        raise ValueError("invalid length")
    if tag in (b"$", b"!", b"="):
        data = f.read(n)
        if len(data) != n or f.read(2) != b"\r\n":
            raise ValueError("truncated bulk")
        return ReplyError(data.decode(errors="replace")) if tag == b"!" else data
    if n > 1000000:
        raise ValueError("oversized aggregate")
    if tag == b"%":
        return {read(f, depth + 1): read(f, depth + 1) for _ in range(n)}
    if tag in (b"*", b"~", b">"):
        items = [read(f, depth + 1) for _ in range(n)]
        return Push(items) if tag == b">" else items
    raise ValueError("unsupported RESP tag")


def printable(v):
    if isinstance(v, bytes):
        return {"type": type(v).__name__, "base64": base64.b64encode(v).decode()}
    if isinstance(v, dict):
        return [[printable(k), printable(x)] for k, x in v.items()]
    if isinstance(v, (list, tuple)):
        items = [printable(x) for x in v]
        return {"push": items} if isinstance(v, Push) else items
    if isinstance(v, Exception):
        return {"error": str(v)}
    return v


def eq(actual, expected):
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for item, want in zip(actual, expected):
            eq(item, want)
        return actual
    if actual != expected or (type(expected) in (bool, int) and type(actual) is not type(expected)):
        raise AssertionError(f"expected {repr(expected)[:500]}, got {repr(actual)[:500]}")
    return actual


class Trace:
    def __init__(self, path):
        self.out = path.open("x")
        self.lock = threading.Lock()
        self.commands = set()

    def event(self, client, kind, value):
        with self.lock:
            if kind == "send":
                self.commands.add(tuple(encode(x).upper() for x in value[:2]))
            self.out.write(json.dumps([time.monotonic_ns(), client, kind, printable(value)]) + "\n")


class Client:
    def __init__(self, port, name, trace, timeout):
        self.name, self.trace = name, trace
        self.sock = socket.create_connection(("127.0.0.1", port), timeout)
        self.f = self.sock.makefile("rb")
        self.closed = False
        self.log("connect", port)

    def log(self, kind, value):
        self.trace.event(self.name, kind, value)

    def close(self):
        if not self.closed:
            self.closed = True
            self.f.close()
            self.sock.close()
            self.log("close", None)

    def send(self, *args):
        self.request = tuple(encode(x).upper() for x in args[:2])
        self.log("send", args)
        self.sock.sendall(pack(args))

    def recv(self):
        value = read(self.f)
        self.log("recv", value)
        if isinstance(value, ReplyError):
            if hasattr(self, "request"):
                size = 2 if "subcommand" in str(value).lower() else 1
                value.request = b"|".join(self.request[:size]).decode(errors="replace")
            raise value
        return value

    def __call__(self, *args):
        self.send(*args)
        return self.recv()

    def check(self, command, expected):
        args = command.split() if isinstance(command, str) else command
        return eq(self(*args), expected)

    def error(self, command, prefix):
        try:
            self(*command.split())
        except ReplyError as e:
            if not str(e).startswith(prefix) or "unknown command" in str(e).lower():
                raise
            return
        raise AssertionError("expected " + prefix + " for " + command)
