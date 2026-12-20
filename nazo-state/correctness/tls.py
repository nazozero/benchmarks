"""Isolated TLS 1.3 contracts. Never infer the group from the cipher suite."""
import contextlib
import copy
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import tempfile
import time

from .features import arguments
from .harness import Unverified, case, server
from .wire import pack


@contextlib.contextmanager
def tls_server(options, folder, trace):
    if not shutil.which("openssl"):
        raise Unverified("OpenSSL CLI unavailable")
    with tempfile.TemporaryDirectory() as directory:
        cert = str(Path(directory) / "localhost.pem")
        key = str(Path(directory) / "localhost.key")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
             "-nodes", "-days", "1", "-keyout", key, "-out", cert, "-subj", "/CN=localhost",
             "-addext", "subjectAltName=DNS:localhost"],
            capture_output=True, check=True, timeout=options.timeout,
        )
        local = copy.copy(options)
        local.argv = [options.argv[0]] + [
            arg.replace("{cert}", cert).replace("{key}", key)
            for arg in options.profile["tls"]["args"]
        ] + arguments(options.modules)
        with server(local, folder, trace, connect=False) as fixture:
            fixture.cert = cert
            yield fixture


def exchange(t, group, negative=None):
    args = ["openssl", "s_client", "-brief", "-tls1_3", "-groups", group,
            "-connect", f"127.0.0.1:{t.port}", "-servername", "localhost",
            "-verify_return_error", "-verify_hostname",
            "invalid.example" if negative == "hostname" else "localhost",
            "-no-CApath", "-no-CAstore", "-nocommands", "-no_ign_eof"]
    args += ["-no-CAfile"] if negative == "trust" else ["-CAfile", t.cert]
    payload = b"a\x00\r\nb"
    request = pack(["PING"]) + pack(["SET", "tls", payload]) + pack(["GET", "tls"])
    expected = b"+PONG\r\n+OK\r\n$5\r\n" + payload + b"\r\n"
    data = bytearray()
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        try:
            try:
                proc.stdin.write(request)
                proc.stdin.flush()
            except BrokenPipeError:
                pass  # collect the client diagnostic below
            until = time.monotonic() + t.options.timeout
            while len(data) < len(expected):
                if not select.select([proc.stdout], [], [], max(0, until-time.monotonic()))[0]:
                    raise TimeoutError("TLS response timeout")
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                data.extend(chunk)
            rest, err = proc.communicate(timeout=t.options.timeout)
            data.extend(rest)
        finally:
            if proc.poll() is None:
                proc.kill()
    log = err.decode(errors="replace")
    t.trace.event("tls", "handshake", [group, negative, log, bytes(data)])
    if re.search(r"cannot be set|invalid group|unknown option|group .* cannot|unsupported group"
                 r"|SSL_CONF_cmd\(-groups", log, re.I):
        raise Unverified(log[:600])
    if negative:
        reason = "hostname mismatch" if negative == "hostname" else "self.signed certificate"
        if not proc.returncode or data or not re.search(reason, log, re.I):
            raise AssertionError("expected certificate rejection: " + log[:600])
        return
    if proc.returncode or data != expected:
        raise AssertionError("TLS/RESP exchange failed: " + log[:600])
    if "Verification: OK" not in log or "Protocol version: TLSv1.3" not in log:
        raise AssertionError(log[:600])
    negotiated = re.search(r"(?:Negotiated TLS1.3 group|(?:Server |Peer )?Temp Key): ([^,\s]+)", log)
    if not negotiated:
        raise Unverified("OpenSSL did not report the negotiated group")
    if negotiated[1].lower() != group.lower():
        raise AssertionError("unexpected group: " + negotiated[1])
    return log.splitlines()


def register(name, group):
    @case("tls." + name, "")
    def check(t):
        log = exchange(t, group)
        with socket.create_connection(("127.0.0.1", t.port), timeout=t.options.timeout) as sock:
            try:
                sock.sendall(pack(["PING"]))
                if sock.recv(64).startswith((b"+", b"-", b"$", b":", b"*")):
                    raise AssertionError("plaintext accepted on TLS listener")
            except (ConnectionResetError, BrokenPipeError):
                pass
        exchange(t, group, "hostname")
        exchange(t, group, "trust")
        return dict(group=group, handshake=log, rejected=["hostname", "trust", "plaintext"],
                    resp=["PING", "SET", "GET"])

    check.tls_fixture = True


register("classic", "X25519")
register("hybrid", "X25519MLKEM768")
register("mlkem", "MLKEM768")
