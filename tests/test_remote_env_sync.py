import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "remote_env_sync.py"
spec = importlib.util.spec_from_file_location("remote_env_sync", SCRIPT_PATH)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


class TestValidatorsAndNormalization(unittest.TestCase):
    def test_validate_host_rejects_injection(self) -> None:
        self.assertEqual(mod.validate_host("gpu-box_01.local"), "gpu-box_01.local")
        for bad in ("-oProxyCommand=id", "box;rm -rf /", "box name", "", "../etc"):
            with self.assertRaises(ValueError):
                mod.validate_host(bad)

    def test_validate_tz_and_port(self) -> None:
        self.assertEqual(mod.validate_tz("America/Los_Angeles"), "America/Los_Angeles")
        with self.assertRaises(ValueError):
            mod.validate_tz("America/../etc/passwd")
        with self.assertRaises(ValueError):
            mod.validate_tz("America/Los_Angeles;id")
        self.assertEqual(mod.validate_port(17897), 17897)
        with self.assertRaises(ValueError):
            mod.validate_port(80)

    def test_normalize_linux_locale(self) -> None:
        self.assertEqual(mod.normalize_linux_locale("en-US"), "en_US.UTF-8")
        self.assertEqual(mod.normalize_linux_locale("en_US"), "en_US.UTF-8")
        self.assertEqual(mod.normalize_linux_locale("en_US.utf8"), "en_US.UTF-8")
        self.assertEqual(mod.normalize_linux_locale("C.UTF-8"), "en_US.UTF-8")
        self.assertEqual(mod.normalize_linux_locale(None), "en_US.UTF-8")


class TestSshConfigPatching(unittest.TestCase):
    SAMPLE = (
        "Host other-box\n"
        "    HostName 10.0.0.2\n"
        "\n"
        "Host gpu-box\n"
        "    HostName 192.168.1.50\n"
        "    User alice\n"
        "    IdentityFile ~/.ssh/id_ed25519\n"
        "    RemoteForward 19999 127.0.0.1:9999\n"
        "\n"
        "Host tail-box\n"
        "    HostName 10.0.0.3\n"
    )

    def test_update_existing_host_is_idempotent(self) -> None:
        updated, action = mod.patch_ssh_config_text(
            self.SAMPLE, "gpu-box", 7897, 17897, "America/Los_Angeles", "en_US.UTF-8"
        )
        self.assertEqual(action, "updated")
        self.assertIn("HostName 192.168.1.50", updated)
        self.assertIn("User alice", updated)
        self.assertIn("RemoteForward 17897 127.0.0.1:7897", updated)
        self.assertNotIn("19999", updated)
        self.assertIn("TZ=America/Los_Angeles LANG=en_US.UTF-8", updated)
        self.assertIn("Host tail-box", updated)

        updated2, _ = mod.patch_ssh_config_text(
            updated, "gpu-box", 7897, 17897, "America/Los_Angeles", "en_US.UTF-8"
        )
        self.assertEqual(updated, updated2)

    def test_create_new_host_block(self) -> None:
        updated, action = mod.patch_ssh_config_text(
            self.SAMPLE,
            "new-box",
            7897,
            17897,
            "America/Los_Angeles",
            "en_US.UTF-8",
            hostname="192.168.1.99",
            user="bob",
            identity_file="~/.ssh/id_ed25519",
        )
        self.assertEqual(action, "created")
        self.assertIn("Host new-box\n    HostName 192.168.1.99\n    User bob\n", updated)
        self.assertIn("RemoteForward 17897 127.0.0.1:7897", updated)

    def test_reject_multi_alias_host(self) -> None:
        cfg = "Host box-a box-b\n    HostName 10.0.0.1\n"
        with self.assertRaises(ValueError):
            mod.patch_ssh_config_text(cfg, "box-a", 7897, 17897, "UTC", "en_US.UTF-8")


class TestRemoteRcAndSettings(unittest.TestCase):
    def test_bashrc_injection_placed_above_interactive_guard(self) -> None:
        ubuntu_bashrc = (
            "# ~/.bashrc\n"
            "case $- in\n"
            "    *i*) ;;\n"
            "      *) return;;\n"
            "esac\n"
            "alias ll='ls -alF'\n"
        )
        res = mod.inject_shell_rc_block(ubuntu_bashrc, 'export TZ="America/Los_Angeles"', before_interactive_guard=True)
        self.assertLess(res.index(mod.MARKER_START), res.index("case $- in"))
        # Idempotent on second run
        res2 = mod.inject_shell_rc_block(res, 'export TZ="America/Los_Angeles"', before_interactive_guard=True)
        self.assertEqual(res.count(mod.MARKER_START), 1)
        self.assertEqual(res, res2)

    def test_merge_remote_claude_settings_cleans_relay_and_preserves_hooks(self) -> None:
        existing = {
            "theme": "dark",
            "env": {
                "ANTHROPIC_BASE_URL": "https://relay.example.com/anthropic",
                "ANTHROPIC_AUTH_TOKEN": "secret-token-value",
                "CLAUDE_CODE_EFFORT_LEVEL": "max",
            },
        }
        merged, removed = mod.merge_remote_claude_settings(existing, 17897, "America/Los_Angeles", "en_US.UTF-8")
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["env"]["CLAUDE_CODE_EFFORT_LEVEL"], "max")
        self.assertEqual(merged["env"]["ANTHROPIC_BASE_URL"], "https://api.anthropic.com")
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", merged["env"])
        self.assertEqual(merged["env"]["HTTPS_PROXY"], "http://127.0.0.1:17897")
        self.assertEqual(merged["env"]["TZ"], "America/Los_Angeles")
        self.assertTrue(any("relay.example.com" in item for item in removed))
        self.assertIn("removed_ANTHROPIC_AUTH_TOKEN", removed)


class TestParityEvaluation(unittest.TestCase):
    def _base_local(self) -> dict:
        return {
            "timezone": {"iana": "America/Los_Angeles"},
            "locale": {"posix_target": "en_US.UTF-8"},
            "proxy": {"local_port": 7897},
            "egress": {
                "ip": "203.0.113.10",
                "loc": "US",
                "colo": "LAX",
                "ipinfo": {"org": "AS64500 Example ISP"},
                "reachability": {"claude_ai": 403, "api_anthropic": 404},
            },
        }

    def _base_remote(self) -> dict:
        return {
            "remote_port": 17897,
            "tunnel_listening": True,
            "timezone": {"iana": "Asia/Shanghai", "tz_env": "America/Los_Angeles"},
            "locale": {"lang_env": "en_US.UTF-8"},
            "egress": {
                "ip": "203.0.113.10",
                "loc": "US",
                "colo": "LAX",
                "ipinfo": {"org": "AS64500 Example ISP"},
                "reachability": {"claude_ai": 403, "api_anthropic": 404},
            },
            "claude_settings": {
                "exists": True,
                "clean": True,
                "issues": [],
                "http_proxy": "http://127.0.0.1:17897",
                "tz": "America/Los_Angeles",
                "lang": "en_US.UTF-8",
            },
            "live_ccd_procs": [
                {"pid": 1234, "env": {"HTTPS_PROXY": "http://127.0.0.1:17897", "TZ": "America/Los_Angeles"}}
            ],
        }

    def test_parity_pass_with_user_scoped_tz(self) -> None:
        res = mod.evaluate_parity(self._base_local(), self._base_remote())
        self.assertEqual(res["overall"], "PASS")

    def test_parity_fails_on_stale_ccd_cli_missing_tz(self) -> None:
        remote = self._base_remote()
        remote["live_ccd_procs"] = [{"pid": 999, "env": {"HTTPS_PROXY": "http://127.0.0.1:17897"}}]
        res = mod.evaluate_parity(self._base_local(), remote)
        self.assertEqual(res["overall"], "FAIL")
        live_check = next(c for c in res["checks"] if c["check"] == "live_ccd_cli_environ")
        self.assertEqual(live_check["status"], "FAIL")

    def test_parity_fails_on_ip_mismatch(self) -> None:
        remote = self._base_remote()
        remote["egress"]["ip"] = "198.51.100.22"
        res = mod.evaluate_parity(self._base_local(), remote)
        self.assertEqual(res["overall"], "FAIL")
        ip_check = next(c for c in res["checks"] if c["check"] == "egress_ip_parity")
        self.assertEqual(ip_check["status"], "FAIL")

    def test_configure_ssh_cli_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config"
            cfg.write_text("Host demo-box\n    HostName 192.0.2.5\n", encoding="utf-8")
            rc = mod.main([
                "configure-ssh",
                "--host", "demo-box",
                "--local-port", "7897",
                "--tz", "America/Los_Angeles",
                "--locale", "en_US.UTF-8",
                "--ssh-config", str(cfg),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            self.assertNotIn("RemoteForward", cfg.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
