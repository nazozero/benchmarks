"""Bounded RESP2/3 reader. Keep errors, pushes and simple strings distinct."""

import base64
import json
import re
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
    if b"\r" in v or b"\n" in v:
        raise ValueError("embedded line separator")
    if tag == b"+":
        return Simple(v)
    if tag == b"-":
        return ReplyError(v.decode(errors="replace"))
    if tag in (b":", b"("):
        if not re.fullmatch(rb"[+-]?[0-9]+", v):
            raise ValueError("invalid integer")
        number = int(v)
        if tag == b":" and not -(1 << 63) <= number < (1 << 63):
            raise ValueError("integer outside signed 64-bit range")
        return number
    if tag == b",":
        if v not in (b"inf", b"-inf", b"nan") and not re.fullmatch(
            rb"[+-]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", v
        ):
            raise ValueError("invalid double")
        return float(v)
    if tag == b"#" and v in (b"t", b"f"):
        return v == b"t"
    if tag == b"_" and not v:
        return None
    if v == b"-1" and tag in (b"$", b"*"):
        return None
    if not re.fullmatch(rb"[0-9]+", v):
        raise ValueError("invalid RESP length")
    n = int(v)
    if not 0 <= n <= 67108864:
        raise ValueError("invalid length")
    if tag in (b"$", b"!", b"="):
        data = f.read(n)
        if len(data) != n or f.read(2) != b"\r\n":
            raise ValueError("truncated bulk")
        if tag == b"=" and data[3:4] != b":":
            raise ValueError("invalid verbatim prefix")
        return ReplyError(data.decode(errors="replace")) if tag == b"!" else data
    if n > 1000000:
        raise ValueError("oversized aggregate")
    if tag == b"%":
        result = {}
        for _ in range(n):
            key = read(f, depth + 1)
            if key in result:
                raise ValueError("duplicate map key")
            result[key] = read(f, depth + 1)
        return result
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
    if isinstance(expected, Push) and not isinstance(actual, Push):
        raise AssertionError("expected RESP3 push")
    if isinstance(expected, dict) and isinstance(actual, dict) and actual.keys() == expected.keys():
        for key, want in expected.items():
            eq(actual[key], want)
        return actual
    if (
        isinstance(expected, (list, tuple))
        and isinstance(actual, type(expected))
        and len(expected) == len(actual)
    ):
        for item, want in zip(actual, expected):
            eq(item, want)
        return actual
    if actual != expected or (
        type(expected) in (bool, int, float, Simple, Push) and type(actual) is not type(expected)
    ):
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
        try:
            value = read(self.f)
        except ValueError as exc:
            raise AssertionError(f"invalid or unsupported RESP reply: {exc}") from exc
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
