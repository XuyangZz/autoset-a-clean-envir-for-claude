import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import claude_local
from scripts.preflight import doctor, macos, measure, session, transaction, verge
from scripts.preflight.state import Problem, Store


def fake(name="entry", **kwargs):
    return dict(name=name, type="http", server="proxy.test", port=443, **kwargs)


class Private(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = Store(self.home / "private")
        self.inv = verge.Inventory()
        self.inv.add("fixture", [fake(), fake("B")])
        self.node = self.inv.nodes[0]
        self.profile = {
            "node": self.node.id,
            "exit": "stable",
            "timezone": "UTC",
            "country": "US",
            "locale": None,
            "system": {},
        }
        env = patch.dict(
            os.environ,
            {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C"},
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def write(self, rel, data):
        path = self.home / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(data))
        return path


class InventoryTests(Private):
    def test_include_inactive_and_provider_cache_without_disclosing_secret(self):
        marker = "private-password-value"
        self.write(
            "profiles.yaml",
            {
                "current": "a",
                "items": [
                    {
                        "uid": "a",
                        "type": "remote",
                        "file": "a.yml",
                        "url": "https://example.invalid/" + marker,
                    },
                    {"uid": "b", "type": "local", "file": "b.yml"},
                    {"type": "script", "file": "evil.js"},
                    {"uid": "c", "type": "remote", "file": "missing.yml"},
                ],
            },
        )
        self.write(
            "profiles/a.yml",
            {
                "proxies": [
                    fake(password=marker),
                    {"type": "direct"},
                    fake("剩余流量 10GB"),
                ],
                "proxy-groups": [{"type": "select", "name": "all"}],
            },
        )
        self.write(
            "profiles/b.yml",
            {"proxy-providers": {"z": {"type": "file", "path": "cache/y.yml"}}},
        )
        self.write("cache/y.yml", {"proxies": [fake()]})
        obj = verge.discover(self.home).report()
        self.assertEqual(obj["count"], 2)
        self.assertEqual(obj["unread_sources"], 1)
        self.assertEqual(obj["excluded"], 2)
        self.assertNotEqual(obj["nodes"][0]["id"], obj["nodes"][1]["id"])
        self.assertNotIn(marker, json.dumps(obj))
        self.assertNotIn("proxy.test", json.dumps(obj))
        self.assertFalse(obj["sources"][1]["active"])

    def test_outside_profile_refused(self):
        self.write(
            "profiles.yaml", {"items": [{"type": "remote", "file": "../secret.yaml"}]}
        )
        self.write("secret.yaml", {"proxies": [fake()]})
        self.assertEqual(verge.discover(self.home).report()["unread_sources"], 1)

    def test_untrusted_fields_and_nested_chain_never_run(self):
        inv = verge.Inventory()
        inv.add(
            "test",
            [
                fake(**{"dialer-proxy": "hidden"}),
                fake(**{"skip-cert-verify": True}),
                fake(plugin="/bin/test"),
                fake(script="not executable"),
            ],
        )
        for node in inv.nodes:
            with self.assertRaises(Problem):
                node.pinned()

    def test_malformed_yaml_is_a_gap(self):
        path = self.home / "invalid.yml"
        path.write_text("proxies: [")
        self.assertEqual(
            verge.discover(self.home, [path]).report()["unread_sources"], 1
        )

    def test_inline(self):
        path = self.write(
            "export.yaml",
            {"proxy-providers": {"inline": {"type": "inline", "payload": [fake()]}}},
        )
        self.assertEqual(len(verge.discover(self.home, [path]).nodes), 1)

    def test_permission_and_corrupt_state(self):
        self.store.save("active", {"test": True})
        f = self.store.root / "active.json"
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        f.write_text("{")
        with self.assertRaises(Problem):
            self.store.get("active")
        self.assertEqual(f.read_text(), "{")

    def test_reentrant_lock_denied(self):
        with self.store.lock():
            with self.assertRaises(Problem), self.store.lock():
                pass


class Ranking(Private):
    def rows(self, node, rotating=False):
        return [
            dict(
                id=node,
                ok=True,
                at=int(time.time()) - (20 - i) * 30000,
                ms=50 if rotating else 330,
                country="US",
                version=4,
                hold=4 if i % 3 == 0 else 0,
                exit=str(i % 2) if rotating else "stable",
            )
            for i in range(21)
        ]

    def test_rejected_exit_informs_next_recommendation(self):
        self.store.save("history", self.rows("a"))
        self.store.save("plan", {"profile": {"node": "a"}})
        with self.assertRaisesRegex(Problem, "rank --fixed"):
            measure.check_exit(
                self.store,
                "a",
                "stable",
                {
                    "exit": "changed",
                    "address": "private",
                    "ms": 42,
                    "version": 4,
                    "country": "GB",
                },
            )
        self.assertIsNone(self.store.get("plan"))
        history = self.store.get("history")
        self.assertNotIn("private", json.dumps(history))
        self.assertIsNone(measure.rank(history, ["a"], fixed=True)["primary"])

    def test_stable_beats_fast_rotation(self):
        rows = self.rows("steady") + self.rows("fast", True)
        result = measure.rank(rows, ["fast", "steady"])
        self.assertEqual(result["primary"], "steady")
        self.assertEqual(result["backup"], "fast")
        self.assertEqual(result["ranked"][0]["evidence"], "historical")
        self.assertEqual(result["ranked"][0]["p95_ms"], 330)
        self.assertIsNone(measure.rank(rows, ["fast"], fixed=True)["primary"])

    def test_provisional_and_shared_exit(self):
        rows = self.rows("one")[-1:] + self.rows("two")[-1:]
        result = measure.rank(rows, ["one", "two"], preferred="two")
        self.assertTrue(result["backup_shares_exit"])
        self.assertEqual(result["primary"], "two")
        self.assertEqual(result["ranked"][0]["evidence"], "provisional")

    def test_failed_or_stale_route_not_selected(self):
        rows = self.rows("a")[:1] + [
            dict(id="b", ok=False, error="timeout", at=int(time.time()), hold=0)
        ]
        self.assertIsNone(measure.rank(rows, ["a", "b"])["primary"])

    def test_rate_limit_stops_scan(self):
        def limited(_, node, hold):
            return {"id": node.id, "ok": False, "error": "rate_limited"}

        with patch.object(measure, "sample", side_effect=limited) as stub:
            result = measure.scan(self.inv, "fake", self.store)
        self.assertEqual(stub.call_count, 1)
        self.assertFalse(result["complete"])
        self.assertEqual(result["unmeasured"], 2)
        self.assertIsNone(result["primary"])

    def test_deep_timeout_distinguished(self):
        node = self.node
        self.inv.nodes = [node]
        good = self.rows(node.id)[-1]
        bad = dict(id=node.id, ok=False, error="timeout", at=good["at"], hold=3)
        with patch.object(measure, "sample", side_effect=[good, bad]):
            result = measure.scan(self.inv, "fake", self.store, interval=0)
        self.assertIsNone(result["primary"])

    def test_different_exit_in_ipinfo_rejected(self):
        k = Mock()
        k.get.return_value = 200, b'{"ip":"192.0.2.15"}', 1
        with self.assertRaises(Problem):
            measure.geography(k, {"exit": "different"})

    def test_memory_throttles_duplicate_exit(self):
        item = {
            "ms": 35,
            "exit": "one",
            "version": 4,
            "country": "US",
            "address": "192.0.2.1",
        }
        for _ in range(2):
            measure.remember(self.store, self.profile, item)
        measure.remember(self.store, self.profile, dict(item, exit="changed"))
        self.assertEqual(len(self.store.get("history")), 2)
        self.assertNotIn("192.0.2.", json.dumps(self.store.get("history")))


class Transactions(Private):
    def setUp(self):
        super().setUp()
        self.observation = {"country": "US", "exit": "stable"}
        self.geo = {"timezone": "America/New_York"}
        self.values = {"timezone": "UTC", "region": "en_GB", "ipv6:Wi-Fi": "Automatic"}
        for name, func in [
            ("get_setting", self.values.get),
            ("write_setting", self.values.__setitem__),
            ("read", lambda *_: ""),
            ("ipv6_mode", lambda service: self.values["ipv6:" + service]),
        ]:
            mock = patch.object(macos, name, side_effect=func)
            mock.start()
            self.addCleanup(mock.stop)

    def plan(self):
        return transaction.prepare(
            self.store,
            self.observation,
            self.geo,
            self.node,
            system_timezone=True,
            system_region=True,
            ipv6_off="Wi-Fi",
        )

    def test_opt_in_preview_full_restore_and_permissions(self):
        before = self.values.copy()
        plan = self.plan()
        self.assertEqual(self.values, before)
        with self.assertRaises(Problem):
            transaction.load_plan(self.store, plan["id"], False)
        transaction.apply(
            self.store,
            transaction.load_plan(self.store, plan["id"], True),
            lambda: {"ready": True},
        )
        self.assertEqual(
            self.values,
            {"timezone": "America/New_York", "region": "en_US", "ipv6:Wi-Fi": "Off"},
        )
        self.assertTrue(transaction.restore(self.store)["preview"])
        with self.assertRaises(Problem):
            transaction.restore(self.store, True)
        transaction.restore(self.store, True, True)
        self.assertEqual(self.values, before)
        self.assertIsNone(self.store.get("active"))

    def test_second_setting_failure_recovers_first(self):
        old = self.values.copy()

        def write(key, val):
            if key == "region":
                raise Problem("denied")
            self.values[key] = val

        with patch.object(macos, "write_setting", side_effect=write):
            with self.assertRaises(Problem):
                transaction.apply(self.store, self.plan(), lambda: {"ready": True})
        self.assertEqual(old, self.values)
        self.assertIsNone(self.store.get("pending"))

    def test_audit_blocks_undo(self):
        before = self.values.copy()
        result = transaction.apply(self.store, self.plan(), lambda: {"ready": False})
        self.assertTrue(result["rolled_back"])
        self.assertEqual(self.values, before)

    def test_do_not_overwrite_manual_edits(self):
        transaction.apply(self.store, self.plan(), lambda: {"ready": True})
        self.values["region"] = "ja_JP"
        with self.assertRaises(Problem):
            transaction.restore(self.store, True, True)
        self.assertEqual(self.values["region"], "ja_JP")

    def test_expired_plan(self):
        plan = self.plan()
        plan["at"] -= 901
        self.store.save("plan", plan)
        with self.assertRaises(Problem):
            transaction.load_plan(self.store, plan["id"], True)

    def test_recover_interrupted_journal(self):
        plan = self.plan()
        self.store.save("pending", dict(plan, touched=plan["changes"][:1]))
        self.values["timezone"] = "America/New_York"
        transaction.restore(self.store, True, True)
        self.assertEqual(self.values["timezone"], "UTC")

    def test_reapply_same_profile_no_duplicate_snapshot(self):
        for _ in range(2):
            transaction.apply(self.store, self.plan(), lambda: {"ready": True})
        self.assertEqual(len(self.store.get("backups")), 1)


class Checks(Private):
    def setUp(self):
        super().setUp()
        self.kernel = Mock(
            node=self.node,
            version="fixture",
            url="http://local:secret@127.0.0.1:9",
            clock_delta=2,
        )
        self.kernel.pinned.return_value = True
        self.kernel.get.return_value = (200, b"{}", 2)
        self.exit = {
            "exit": "stable",
            "version": 4,
            "country": "US",
            "address": "192.0.2.1",
            "ms": 4,
        }
        self.geo = {"asn": "AS64505", "country": "US", "timezone": "UTC"}
        for target, kw in [
            (measure.exit_probe, {"side_effect": lambda k: self.exit.copy()}),
            (measure.geography, {"return_value": self.geo}),
        ]:
            m = patch.object(measure, target.__name__, **kw)
            m.start()
            self.addCleanup(m.stop)
        fixture = {
            "region": "en_US",
            "timezone": "UTC",
            "network_time": "unknown",
            "resolver_count": 1,
            "tun_interfaces": 1,
            "tun_routes": True,
            "sample_tun": True,
            "sample_route_read": True,
            "default_uses_tun": False,
            "ipv6_default_routes": True,
        }
        observe = patch.object(macos, "observe", return_value=fixture)
        observe.start()
        self.addCleanup(observe.stop)

    def audit(self, **opts):
        return doctor.check(self.kernel, self.profile, **opts)

    def test_check_order_and_unauthenticated_status(self):
        report = self.audit(require_tun=True)
        self.assertTrue(report["ready"])
        self.assertEqual([r["number"] for r in report["checks"]], list(range(1, 15)))
        self.assertFalse(report["checks"][-1]["evidence"]["account_verified"])
        self.assertNotIn("secret", json.dumps(report))
        self.assertEqual(report["checks"][1]["status"], "PASS")

    def test_api_failure_never_green(self):
        for code in (401, 403, 429, 503):
            self.kernel.get.return_value = (code, b"", 2)
            report = self.audit()
            self.assertNotEqual(report["checks"][-1]["status"], "PASS")
            if code != 401:
                self.assertFalse(report["ready"])
        self.assertFalse(self.audit(strict=True)["ready"])

    def test_settings_override_does_not_leak(self):
        marker = "synthetic_password"
        self.write(
            ".claude/settings.json",
            {"env": {"https_proxy": "http://test:" + marker + "@example.invalid"}},
        )
        r = self.audit()
        self.assertIn(11, r["blocked_by"])
        self.assertNotIn(marker, json.dumps(r))

    def test_webrtc_fails_closed_if_requested(self):
        with patch.object(
            doctor.browser, "check", return_value=("UNKNOWN", "unavailable")
        ):
            self.assertIn(9, self.audit(webrtc=True)["blocked_by"])

    def test_heartbeat_stale(self):
        self.assertIn(
            10, self.audit(guard={"at": 0, "ttl": 30, "healthy": True})["blocked_by"]
        )

    def test_guard_drift_returns_error(self):
        self.exit["exit"] = "changed"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                session.supervise(self.kernel, self.store, self.profile, 30, once=True),
                1,
            )
        self.assertFalse(session.inspect_guard(self.store)["running"])

    def test_cli_missing_plan_never_touches_credentials(self):
        fake_settings = self.write(
            ".claude/settings.json", {"env": {"ANTHROPIC_API_KEY": "fixture"}}
        )
        before = fake_settings.read_bytes()
        profile = self.write("profiles.yml", {"proxies": [fake()]})
        with contextlib.redirect_stderr(io.StringIO()):
            rc = claude_local.main(
                [
                    "--state",
                    str(self.store.root),
                    "--profile",
                    str(profile),
                    "--core",
                    "/bin/false",
                    "apply",
                    "invalid",
                    "--yes",
                ]
            )
        self.assertEqual(rc, 3)
        self.assertEqual(before, fake_settings.read_bytes())


class EdgeCases(Private):
    def test_discovery_reports_budget_and_unsupported_separately(self):
        path = self.write(
            "example.yaml",
            {
                "proxies": [
                    fake(),
                    dict(fake("IP 203.0.113.7"), port=70000),
                    dict(fake(), server=" "),
                    dict(fake(), port=0),
                ],
                "proxy-providers": {"missing": {"path": "nowhere"}},
            },
        )
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            patch.object(macos, "observe", return_value={}),
        ):
            rc = claude_local.main(
                [
                    "--profile",
                    str(path),
                    "--core",
                    "/usr/bin/true",
                    "discover",
                    "--summary",
                ]
            )
        report = json.loads(output.getvalue())
        self.assertEqual(rc, 3)
        self.assertEqual(report["testable_count"], 1)
        self.assertEqual(report["default_scan"]["max_requests"], 2)
        self.assertEqual(report["count"], 4)
        self.assertEqual(report["unread_sources"], 1)
        self.assertNotIn(
            "203.0.113", json.dumps(verge.discover(self.home, [path]).report(True))
        )

    def test_same_label_same_server_reordered_ids(self):
        a, b = verge.Inventory(), verge.Inventory()
        entries = [fake(password="fixture1"), fake(password="fixture2")]
        a.add("source", entries)
        b.add("source", entries[::-1])
        self.assertEqual(a.nodes[0].id, b.nodes[1].id)
        self.assertNotEqual(a.nodes[0].id, a.nodes[1].id)

    def test_get_status_on_new_install_creates_nothing(self):
        data = io.StringIO()
        with contextlib.redirect_stdout(data):
            self.assertEqual(claude_local.main(["status"]), 0)
        self.assertFalse((self.home / "Library").exists())
        self.assertFalse(json.loads(data.getvalue())["guard"]["running"])

    def test_report_does_not_persist_exit_address(self):
        k = Mock()
        k.get.return_value = (200, b"ip=192.0.2.12\nloc=US", 45)
        with patch.object(measure, "Kernel") as factory:
            factory.return_value.__enter__.return_value = k
            result = measure.sample("fixture", self.node)
        self.assertTrue(result["ok"])
        self.assertNotIn("192.0.2.", json.dumps(result))

    def test_ipv6_manual_refused(self):
        with (
            patch.object(macos, "ipv6_mode", return_value="Manual"),
            self.assertRaises(Problem),
        ):
            macos.system_changes("UTC", "US", ipv6_off="Wi-Fi")

    def test_auth_and_unrelated_environment_preserved(self):
        with patch.dict(
            os.environ,
            {
                "ANTHROPIC_API_KEY": "fixture",
                "https_proxy": "old",
                "ALL_PROXY": "other",
                "NO_PROXY": "*",
            },
        ):
            values = macos.environment(Mock(url="local"), self.profile)
        self.assertEqual(values["ANTHROPIC_API_KEY"], "fixture")
        self.assertEqual(values["https_proxy"], "local")
        self.assertNotIn("ALL_PROXY", values)
        self.assertNotEqual(values["NO_PROXY"], "*")

    def test_browser_ice_against_synthetic_local_response(self):
        import http.client
        import threading
        from urllib.parse import urlparse

        from scripts.preflight import browser

        def receive(url):
            endpoint = urlparse(url)

            def send():
                local = http.client.HTTPConnection(
                    "127.0.0.1", endpoint.port, timeout=2
                )
                local.request(
                    "POST",
                    endpoint.path,
                    '["192.0.2.45"]',
                    headers={"Origin": "http://" + endpoint.netloc},
                )
                local.getresponse().read()
                local.close()

            self.thread = threading.Thread(target=send)
            self.thread.start()
            return True

        with patch.object(browser.webbrowser, "open", side_effect=receive):
            self.assertEqual(browser.check(measure.tag("192.0.2.45"), 2)[0], "PASS")
            self.thread.join()
            self.assertEqual(browser.check(measure.tag("192.0.2.46"), 2)[0], "FAIL")
            self.thread.join()

    def test_authorized_system_commands_are_targeted_and_checked(self):
        results = {"region": "en_US", "timezone": "UTC", "ipv6:Wi-Fi": "Off"}
        with (
            patch.object(macos.platform, "system", return_value="Darwin"),
            patch.object(macos, "get_setting", side_effect=results.get),
            patch.object(macos.subprocess, "run") as execute,
        ):
            execute.return_value.returncode = 0
            for key, value in results.items():
                macos.write_setting(key, value)
            calls = [c.args[0] for c in execute.call_args_list]
            self.assertEqual(
                calls[0],
                [macos.DEFAULTS, "write", "-g", "AppleLocale", "-string", "en_US"],
            )
            self.assertEqual(
                calls[1], ["/usr/bin/sudo", "-n", macos.SETUP, "-settimezone", "UTC"]
            )
            self.assertEqual(
                calls[2], ["/usr/bin/sudo", "-n", macos.NETWORK, "-setv6off", "Wi-Fi"]
            )
            with self.assertRaises(Problem):
                macos.write_setting("timezone", "America/New_York")
            execute.return_value.returncode = 1
            with self.assertRaises(Problem):
                macos.write_setting("region", "en_US")

    def test_rejects_unsupported_system_changes(self):
        with (
            patch.object(macos.platform, "system", return_value="Darwin"),
            patch.object(macos.subprocess, "run") as execute,
        ):
            for key, val in [
                ("timezone", "../unknown"),
                ("ipv6:Wi-Fi", "Manual"),
                ("other", "invalid"),
            ]:
                with self.assertRaises(Problem):
                    macos.write_setting(key, val)
            execute.assert_not_called()

    def test_auto_locale_uses_installed_country_variant(self):
        with patch.object(macos, "read", return_value="C\nen_GB.UTF-8\nfr_FR.UTF-8\n"):
            self.assertEqual(macos.locale_choice("auto", "FR"), "fr_FR.UTF-8")
            with self.assertRaises(Problem):
                macos.locale_choice("auto", "AU")
            with self.assertRaises(Problem):
                macos.locale_choice("missing", "US")

    def test_user_opt_in_terminates_only_managed_child_on_loss(self):
        child = Mock()
        child.poll.return_value = None
        k = Mock()
        k.pinned.return_value = False
        with (
            patch.object(measure, "exit_probe", side_effect=TimeoutError()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(
                session.supervise(
                    k, self.store, self.profile, 30, child=child, stop_on_loss=True
                ),
                1,
            )
        child.terminate.assert_called_once()
        self.assertFalse(session.inspect_guard(self.store)["running"])


class RateLimitedPreview(unittest.TestCase):
    def test_single_zone_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            table = Path(root) / "zone.tab"
            table.write_text(
                "# example\nPH\tx\tAsia/Manila\nUS\tx\tAmerica/Chicago\nUS\tx\tAmerica/New_York\n"
            )
            self.assertEqual(measure.single_zone("PH", table), "Asia/Manila")
            for country in ("US", None, "XX"):
                self.assertIsNone(measure.single_zone(country, table))
            table.unlink()
            self.assertIsNone(measure.single_zone("PH", table))

    def test_rate_limit_scope(self):
        with (
            patch.object(
                measure, "geography", side_effect=measure.Limited("rate limit")
            ),
            patch.object(measure, "single_zone", return_value="Asia/Manila"),
        ):
            data = measure.plan_geo(None, {"country": "PH"}, None, False)
            self.assertEqual(data["timezone"], "Asia/Manila")
            self.assertEqual(data["source"], "zone.tab (IPinfo HTTP 429)")
            with self.assertRaisesRegex(Problem, "429"):
                measure.plan_geo(None, {"country": "PH"}, None, True)
        with patch.object(
            measure, "geography", side_effect=Problem("conflicting country estimates")
        ):
            with self.assertRaisesRegex(Problem, "conflicting"):
                measure.plan_geo(None, {"country": "PH"}, None, False)
