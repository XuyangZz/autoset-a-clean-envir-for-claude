"""One private, ephemeral Mihomo instance per candidate, without GUI mutations."""

from __future__ import annotations

import base64
import http.client
import json
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from .state import Problem, atomic


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Kernel:
    def __init__(self, binary, node, timeout=8, context=None):
        self.binary = binary
        self.node = node
        self.timeout = timeout
        self.context = context or ssl.create_default_context()
        self.port = free_port()
        self.api_port = free_port()
        while self.api_port == self.port:
            self.api_port = free_port()
        self.token = secrets.token_hex(24)
        self.password = secrets.token_hex(16)
        self.proc = None

    @property
    def url(self):
        return f"http://local:{self.password}@127.0.0.1:{self.port}"

    def control(self, resource):
        if self.proc is None or self.proc.poll() is not None:
            raise Problem("isolated Mihomo stopped or rejected node")
        con = http.client.HTTPConnection("127.0.0.1", self.api_port, timeout=1)
        try:
            con.request(
                "GET", "/" + resource, headers={"Authorization": "Bearer " + self.token}
            )
            res = con.getresponse()
            if res.status != 200:
                raise Problem("local controller rejected request")
            return json.loads(res.read(2_000_000))
        finally:
            con.close()

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cc-check-")
        root = Path(self.tmp.name)
        path = root / "config.yaml"
        try:
            cfg = {
                "port": self.port,
                "allow-lan": False,
                "bind-address": "127.0.0.1",
                "authentication": ["local:" + self.password],
                "mode": "rule",
                "external-controller": "127.0.0.1:" + str(self.api_port),
                "secret": self.token,
                "log-level": "silent",
                "profile": {"store-selected": False},
                "geo-auto-update": False,
                "ipv6": True,
                "tun": {"enable": False},
                "proxies": [self.node.pinned()],
                "rules": ["MATCH,PIN"],
            }
            atomic(path, cfg)
            self.proc = subprocess.Popen(
                [self.binary, "-d", str(root), "-f", str(path)],
                env={"HOME": str(root), "PATH": "/usr/bin:/bin", "TMPDIR": str(root)},
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            until = time.monotonic() + self.timeout
            while True:
                try:
                    self.version = self.control("version")["version"]
                    break
                except (OSError, http.client.HTTPException):
                    if time.monotonic() >= until:
                        raise Problem("Mihomo startup timeout") from None
                    time.sleep(0.05)
            path.unlink()
            if not self.pinned():
                raise Problem("isolated routing verification failed")
            return self
        except BaseException:
            self.close()
            raise

    def pinned(self):
        rules = self.control("rules")["rules"]
        return (
            len(rules) == 1
            and rules[0]["type"].lower() == "match"
            and rules[0]["proxy"] == "PIN"
            and self.control("configs")["mode"].lower() == "rule"
        )

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.tmp.cleanup()

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def tunnel(self, host, port=443, *, tls=True):
        # Explicit CONNECT, no ambient proxy exceptions or direct fallback.
        cls = http.client.HTTPSConnection if tls else http.client.HTTPConnection
        opts = {"context": self.context} if tls else {}
        conn = cls("127.0.0.1", self.port, timeout=self.timeout, **opts)
        cred = base64.b64encode(("local:" + self.password).encode()).decode()
        conn.set_tunnel(host, port, {"Proxy-Authorization": "Basic " + cred})
        try:
            conn.connect()
            local_port = conn.sock.getsockname()[1]
            connections = self.control("connections").get("connections") or []
            matches = [
                x
                for x in connections
                if str(x["metadata"]["sourcePort"]) == str(local_port)
            ]
            if not any(
                x.get("chains") == ["PIN"]
                and x["metadata"].get("host", "").lower() == host.lower()
                for x in matches
            ):
                raise Problem("could not prove the selected route")
            yield conn
        finally:
            conn.close()

    def get(self, url, hold=0):
        u = urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.username:
            raise Problem("expected an HTTPS test endpoint")
        start = time.monotonic()
        with self.tunnel(u.hostname, u.port or 443) as c:
            handshake = (time.monotonic() - start) * 1000
            if hold:
                time.sleep(hold)
            c.request(
                "GET",
                (u.path or "/") + ("?" + u.query if u.query else ""),
                headers={
                    "Host": u.netloc,
                    "Accept": "application/json,text/plain",
                    "User-Agent": "local-preflight/1",
                    "Connection": "close",
                },
            )
            response = c.getresponse()
            self.clock_delta = None
            if response.getheader("Date"):
                try:
                    self.clock_delta = round(
                        time.time()
                        - parsedate_to_datetime(response.getheader("Date")).timestamp()
                    )
                except (ValueError, TypeError, OverflowError):
                    pass
            return response.status, response.read(65536), round(handshake, 1)
