"""Actual Mihomo + CONNECT + local TLS fixtures. No subscription, real website or account."""

import http.server
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from scripts.preflight.kernel import Kernel
from scripts.preflight.state import Problem
from scripts.preflight.verge import core_path, discover


class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.server.requests.append(self.path)
        if self.path not in ("probe.test:443", "api.test:443", "claude.ai:443"):
            self.send_error(403)
            return
        self.send_response_only(200)
        self.end_headers()
        with self.server.ctx.wrap_socket(self.connection, server_side=True) as stream:
            request = b""
            while b"\r\n\r\n" not in request:
                chunk = stream.recv(4096)
                if not chunk:
                    return
                request += chunk
            body = json.dumps(
                {
                    "ip": self.server.ip,
                    "country": "US",
                    "timezone": "America/New_York",
                    "org": "AS64501 Test",
                }
            ).encode()
            if self.path == "claude.ai:443":
                body = b"ip=8.8.8.8\nloc=US\n"
            stream.sendall(
                b"HTTP/1.0 200 OK\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )


class Loopback(unittest.TestCase):
    def setUp(self):
        try:
            self.binary = core_path(os.getenv("TEST_MIHOMO"))
        except Problem:
            self.skipTest("needs Clash Verge's bundled Mihomo or TEST_MIHOMO")
        if not shutil.which("openssl"):
            self.skipTest("needs openssl for ephemeral test certificates")
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = self.root = Path(d.name)
        (root / "tls.conf").write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=ext\n"
            "[dn]\n[ext]\nsubjectAltName=DNS:probe.test,DNS:api.test,DNS:claude.ai\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,digitalSignature,keyEncipherment\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
        )
        subprocess.run(
            [
                "openssl",
                "req",
                "-new",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-x509",
                "-subj",
                "/CN=probe.test",
                "-days",
                "1",
                "-config",
                "tls.conf",
                "-keyout",
                "k",
                "-out",
                "cert",
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )
        self.ctx = ssl.create_default_context(cafile=str(root / "cert"))
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(str(root / "cert"), str(root / "k"))
        self.profiles = []
        self.servers = []
        for i in (1, 2):
            p = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
            p.ip = "192.0.2." + str(i)
            p.ctx = server
            p.requests = []
            self.servers.append(p)
            threading.Thread(
                target=p.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True
            ).start()
            self.addCleanup(p.server_close)
            self.addCleanup(p.shutdown)
            path = root / f"sub{i}.yaml"
            path.write_text(
                json.dumps(
                    {
                        "proxies": [
                            dict(
                                name="same",
                                type="http",
                                server="127.0.0.1",
                                port=p.server_port,
                            )
                        ]
                    }
                )
            )
            self.profiles.append(path)
        self.nodes = discover(root, self.profiles).nodes

    def test_two_real_routes(self):
        for node, server in zip(self.nodes, self.servers):
            kernel = Kernel(self.binary, node, context=self.ctx)
            with kernel:
                status, body, ms = kernel.get("https://probe.test/json")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["ip"], server.ip)
                self.assertGreater(ms, 0)
                self.assertEqual(server.requests, ["probe.test:443"])
            self.assertIsNotNone(kernel.proc.poll())
            self.assertFalse(Path(kernel.tmp.name).exists())

    def test_verified_live_proxy_trace(self):
        from unittest.mock import patch

        from scripts.preflight import desktop_runtime as rt
        from scripts.preflight import measure

        server = self.servers[0]
        with (
            patch.object(rt.macos, "read", return_value="123"),
            patch.dict(os.environ, {"SSL_CERT_FILE": str(self.root / "cert")}),
        ):
            route = rt.route(server.server_port)
        self.assertEqual(server.requests, ["claude.ai:443"])
        self.assertEqual(route, {"country": "US", "exit": measure.tag("8.8.8.8")})

    def test_public_cli_round_trip(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        from scripts import claude_local as cli
        from scripts.preflight import doctor, measure

        fake = self.root / "claude"
        fake.write_text("""#!/bin/sh
test "$TZ" = "America/New_York" || exit 8
test "$HTTPS_PROXY" = "$https_proxy" || exit 9
test "$1" = '--version' || exit 10
case "$HTTP_PROXY" in
  http://local:*@127.0.0.1:*) touch "$HOME/launched" ;;
  *) exit 11 ;;
esac
""")
        fake.chmod(0o700)
        args = ["--core", self.binary, "--state", str(self.root / "state")]
        for profile in self.profiles:
            args.extend(["--profile", str(profile)])

        def run(*words, expected=0):
            captured = io.StringIO()
            with redirect_stdout(captured):
                status = cli.main(args + list(words))
            self.assertEqual(status, expected, (words, captured.getvalue()))
            output = captured.getvalue()
            self.assertNotIn("http://local:", output)
            self.assertNotIn("192.0.2.", output)
            return json.loads(output) if output else {}

        env = dict(
            HOME=str(self.root),
            PATH=str(self.root) + ":/usr/bin:/bin",
            SSL_CERT_FILE=str(self.root / "cert"),
            HTTPS_PROXY="http://127.0.0.1:1",
            NO_PROXY="*",
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(measure, "TRACE", "https://probe.test/json"),
            patch.object(measure, "GEO", "https://probe.test/info"),
            patch.object(doctor, "ENDPOINTS", {"api": "https://api.test/"}),
        ):
            self.assertEqual(run("discover")["count"], 2)
            results = run("scan", "--deep", "1", "--hold", "1")
            self.assertEqual(results["successful"], 2)
            self.assertFalse(results["backup_shares_exit"])
            self.assertEqual(len(run("history")["measurements"]), 3)
            main = run("rank")["primary"]
            plan = run("plan", "--node", main)
            self.assertEqual(plan["profile"]["timezone"], "America/New_York")
            self.assertTrue(run("doctor", "--planned")["ready"])
            self.assertTrue(run("apply", plan["id"], "--yes")["applied"])
            report = run("doctor")
            self.assertEqual(len(report["checks"]), 14)
            self.assertTrue(report["ready"])
            self.assertTrue(run("launch", "--", "--version")["ready"])
            self.assertTrue((self.root / "launched").exists())
            run("guard", "--once")
            watched = run("launch", "--watch", "--", "--version")
            self.assertEqual(watched["checks"][9]["status"], "PASS")
            self.assertFalse(run("status")["guard"]["running"])
            target = self.servers[[n.id for n in self.nodes].index(main)]
            target.ip = "198.51.100.33"
            self.assertIn(4, run("doctor", expected=1)["blocked_by"])
            (self.root / "launched").unlink()
            run("launch", expected=1)
            self.assertFalse((self.root / "launched").exists())
            self.assertTrue(run("restore")["preview"])
            self.assertIsNone(run("restore", "--yes")["profile"])
            self.assertIsNone(run("status")["profile"])
            self.assertEqual(os.environ["HTTPS_PROXY"], env["HTTPS_PROXY"])
            for f in (self.root / "state").glob("*.json"):
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("local:", f.read_text())
