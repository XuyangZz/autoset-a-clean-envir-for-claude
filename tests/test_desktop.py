"""Synthetic desktop integration. No real settings, login jobs, apps or internet."""

import contextlib
import io
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import claude_local
from scripts.preflight import desktop, local_time, login_agent, macos, measure, switcher
from scripts.preflight import desktop_runtime as rt
from scripts.preflight.state import Problem, Store

OLD = {"timezone": "Asia/Tokyo", "region": "ja_JP", rt.V6: "Automatic", rt.LANG: None}
EXIT = {"country": "US", "exit": measure.tag("8.8.8.8")}
PROFILE = {**EXIT, "region": "en_US", "timezone": "America/Chicago"}
NEW = rt.desired(PROFILE)
REPORT = "\n".join(
    f"{k}=ok"
    + {"出口IP": ":8.8.8.8/US", "生态可达性": ":claude.ai:403 api:401"}.get(k, "")
    for k in switcher.KEYS
)
TARGETS = """TZ_TARGET="America/Chicago" # timezone
LOCALE_TARGET="en_US"
COUNTRY_TARGET="US"
"""


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="desktop test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "profile")
        self.script = self.root / "claude-switch.sh"
        self.script.write_text(TARGETS)
        self.script.chmod(0o700)
        self.app = self.root / "Claude Switcher.app"
        folder = self.app / "Contents"
        folder.mkdir(parents=True)
        (folder / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": switcher.SWITCHER_ID})
        )

    def mock(self, obj, attr, *args, **kwargs):
        return self.enterContext(patch.object(obj, attr, *args, **kwargs))


class Switcher(Temp):
    def test_app_targets_and_no_source(self):
        self.assertEqual(switcher.app_path(self.app), self.app.resolve())
        self.assertEqual(
            switcher.targets(self.script),
            {k: PROFILE[k] for k in ("region", "country", "timezone")},
        )
        with self.assertRaises(Problem):
            switcher.app_path(self.root)
        self.script.write_text(TARGETS + "\nTZ_TARGET=$(echo UTC)\nCOUNTRY_TARGET=DE")
        with self.assertRaises(Problem):
            switcher.targets(self.script)
        self.script.chmod(0o666)
        with self.assertRaises(Problem):
            switcher.targets(self.script)

    def test_fourteen_checks_fail_closed(self):
        self.assertTrue(switcher.parse_report(REPORT, PROFILE)["ready"])
        for key in switcher.KEYS:
            for corrupted in (
                REPORT.replace(key + "=ok", key + "=fail"),
                REPORT.replace(key + "=", "removed="),
                REPORT + "\n" + key + "=ok",
                REPORT.replace(key + "=ok", key + "=unknown"),
            ):
                report = switcher.parse_report(corrupted, PROFILE, True)
                self.assertEqual(report["blocked_by"], [key])
                self.assertFalse(report["ready"])
                self.assertEqual(len(report["checks"]), 14)
                self.assertNotIn("8.8.8.8", json.dumps(report))

    def test_strict_warnings_and_bad_evidence(self):
        for key in switcher.KEYS:
            data = REPORT.replace(key + "=ok", key + "=warn")
            self.assertFalse(switcher.parse_report(data, PROFILE)["ready"])
            self.assertEqual(
                switcher.parse_report(data, PROFILE, True)["ready"],
                key in switcher.ADVISORY,
            )
        for invalid in ("000", "429", "503", "451", "n/a"):
            self.assertFalse(
                switcher.parse_report(REPORT.replace("401", invalid), PROFILE)["ready"]
            )
        for invalid in ("1.1.1.1/US", "8.8.8.8/FR", "x", "8.8.8.8/no"):
            self.assertFalse(
                switcher.parse_report(REPORT.replace("8.8.8.8/US", invalid), PROFILE)[
                    "ready"
                ]
            )

    def test_real_script_exit_status_and_proxy_scrubbing(self):
        self.script.write_text(
            'test "$1" = checkdetail || exit 2\n[ -z "$HTTPS_PROXY" ] || exit 3\ncat <<EOF\n'
            + REPORT
            + "\nEOF\n"
        )
        with patch.dict(os.environ, {"HTTPS_PROXY": "fake"}):
            self.assertTrue(switcher.audit(self.script, PROFILE, False)["ready"])
            self.script.write_text(self.script.read_text() + "exit 2\n")
            self.assertFalse(switcher.audit(self.script, PROFILE, False)["ready"])

    def test_asn_unavailable_rechecks_once_with_fresh_evidence(self):
        missing = REPORT.replace("ASN属性=ok", "ASN属性=warn:未获取")

        def output(data):
            return subprocess.CompletedProcess([], 0, data.encode(), b"")

        run = self.mock(
            switcher.subprocess, "run", side_effect=[output(missing), output(REPORT)]
        )
        self.mock(switcher.time, "sleep")
        report = switcher.audit(self.script, PROFILE, False)
        self.assertTrue(report["ready"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(report["recheck"], "asn_unavailable")
        for second, blocked in (
            (missing, "ASN属性"),
            (REPORT.replace("8.8.8.8", "1.1.1.1"), "出口IP"),
            (REPORT.replace("DNS=ok", "DNS=fail"), "DNS"),
        ):
            run.side_effect = [output(missing), output(second)]
            report = switcher.audit(self.script, PROFILE, False)
            self.assertFalse(report["ready"])
            self.assertEqual(report["blocked_by"], [blocked])

    def test_only_isolated_missing_asn_is_retryable(self):
        missing = REPORT.replace("ASN属性=ok", "ASN属性=warn:未获取")
        self.mock(switcher.time, "sleep")
        run = self.mock(switcher.subprocess, "run")
        for text, code in (
            (missing, 1),
            (missing.replace("时区=ok", "时区=fail"), 0),
            (missing.replace("IP一致=ok", "IP一致=warn"), 0),
            (missing.replace("未获取", "疑似机房(private info)"), 0),
            (missing.replace("未获取", "HTTP 429"), 0),
        ):
            run.reset_mock()
            run.return_value = subprocess.CompletedProcess([], code, text.encode(), b"")
            report = switcher.audit(self.script, PROFILE, False)
            self.assertFalse(report["ready"])
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("private info", json.dumps(report))
        self.assertEqual(
            switcher.parse_report(missing, PROFILE)["checks"][12]["reason"],
            "asn_unavailable",
        )

    def test_picker_to_desktop_handoff(self):
        clock = self.mock(switcher.time, "monotonic", side_effect=range(30))
        self.mock(switcher.time, "sleep")
        self.mock(
            switcher,
            "running",
            side_effect=[(True, False), (False, False), (False, True), (False, True)]
            + [(False, False)] * 4,
        )
        switcher.wait_for_exit(handoff=3)
        self.assertEqual(clock.call_count, 9)

    def test_no_observed_launch(self):
        self.mock(switcher.time, "monotonic", side_effect=range(30))
        self.mock(switcher.time, "sleep")
        self.mock(switcher, "running", return_value=(False, False))
        with self.assertRaises(Problem):
            switcher.wait_for_exit(start_timeout=3)

    def test_unreadable_running_apps_blocks(self):
        self.mock(macos, "read", return_value="not-json")
        with self.assertRaises(Problem):
            switcher.require_closed()


class Desktop(Temp):
    def setUp(self):
        super().setUp()
        self.v = OLD.copy()
        self.events = []
        self.output = []
        self.mock(desktop.platform, "system", return_value="Darwin")
        self.mock(desktop.os, "geteuid", return_value=501)
        self.mock(switcher, "installed_script", return_value=self.script)
        self.running = self.mock(switcher, "running", return_value=(False, False))
        self.mock(
            switcher, "open_app", side_effect=lambda app: self.events.append("open")
        )
        self.mock(
            switcher, "wait_for_exit", side_effect=lambda: self.events.append("quit")
        )
        self.mock(rt, "snapshot", side_effect=lambda: self.v.copy())
        self.mock(rt, "write", side_effect=self.write)
        self.mock(rt, "automatic_zone", return_value=False)
        self.mock(desktop, "conflicts", return_value=[])
        self.route = self.mock(rt, "route", return_value=EXIT)
        self.mock(login_agent, "check_available")
        self.mock(login_agent, "loaded", return_value=True)
        self.mock(login_agent, "belongs", return_value=True)
        self.mock(
            login_agent, "install", side_effect=lambda _: self.events.append("install")
        )
        self.mock(
            login_agent, "uninstall", side_effect=lambda _: self.events.append("remove")
        )
        (self.root / "clash-verge.yaml").write_text("mixed-port: 7890\n")
        self.report(REPORT)

    def report(self, content):
        self.script.write_text(TARGETS + "cat <<EOF\n" + content + "\nEOF\n")

    def write(self, changes, *, interactive):
        if changes:
            self.assertIsNotNone(self.store.get("desktop"))
            self.v.update(changes)
            self.events.append("configure" if self.v == NEW else "restore")

    def act(self, action, *extra, yes=True):
        args = claude_local.parser().parse_args(
            [
                "--root",
                str(self.root),
                "--state",
                str(self.store.root),
                "desktop",
                action,
                "--app",
                str(self.app),
                *extra,
                *(["--yes"] if yes else []),
            ]
        )
        with patch.object(claude_local, "emit", self.output.append):
            return claude_local.run(args)

    def test_preview_never_writes_or_checks_account(self):
        for action in ("session", "open", "global"):
            self.act(action, yes=False)
            self.assertTrue(self.output[-1]["preview"])
            self.assertEqual(self.output[-1]["changes"], NEW)
        self.assertFalse(self.events)
        self.assertIsNone(self.store.get("desktop"))

    def test_order_and_restore(self):
        audit = switcher.audit

        def check(*args):
            self.assertEqual(self.v, NEW)
            self.events.append("check")
            return audit(*args)

        with patch.object(switcher, "audit", side_effect=check):
            self.assertEqual(self.act("open"), 0)
        self.assertEqual(self.events, ["configure", "check", "open", "quit", "restore"])
        self.assertEqual(self.v, OLD)
        self.assertIsNone(self.store.get("desktop"))

    def test_gate_blocks_even_when_script_returns_zero(self):
        self.report(REPORT.replace("DNS=ok", "DNS=fail"))
        self.assertEqual(self.act("session"), 1)
        self.assertEqual(self.output[0]["audit"]["blocked_by"], ["DNS"])
        self.assertEqual(self.events, ["configure", "restore"])
        self.assertEqual(self.v, OLD)

    def test_global_open_repair_does_not_replace_snapshot(self):
        self.act("global")
        self.v["region"] = "de_DE"
        self.act("global")
        self.act("open")
        self.assertEqual(self.store.get("desktop")["before"], OLD)
        self.assertEqual(self.v, NEW)
        self.assertNotIn("quit", self.events)
        self.assertIn("open", self.events)
        with self.assertRaises(Problem):
            self.act("session")
        self.route.side_effect = AssertionError("restoration must work offline")
        self.act("off", yes=False)
        self.assertEqual(self.v, NEW)
        self.act("off")
        self.assertEqual(self.events[-2:], ["remove", "restore"])
        self.assertIsNone(self.store.get("desktop"))
        self.assertEqual(self.v, OLD)

    def test_global_gate_failure_keeps_snapshot(self):
        self.act("global")
        self.report(REPORT.replace("DNS=ok", "DNS=warn"))
        self.assertEqual(self.act("open", "--allow-warnings"), 1)
        self.assertEqual(self.v, NEW)
        self.assertNotIn("open", self.events)
        self.assertEqual(self.store.get("desktop")["before"], OLD)

    def test_install_failure_rolls_back(self):
        login_agent.install.side_effect = Problem("bootstrap failed")
        with self.assertRaises(Problem):
            self.act("global")
        self.assertEqual(self.v, OLD)
        self.assertIsNone(self.store.get("desktop"))

    def test_external_edit_preserved(self):
        self.act("global")
        self.v["timezone"] = "Europe/London"
        self.act("off")
        self.assertEqual(self.v, {**OLD, "timezone": "Europe/London"})
        self.assertEqual(self.output[-1]["external_edits_preserved"], ["timezone"])

    def test_partial_admin_failure(self):
        def partial(changes, *, interactive):
            if changes.get("timezone") == NEW["timezone"]:
                self.v["timezone"] = NEW["timezone"]
                raise Problem("IPv6 failure")
            self.write(changes, interactive=interactive)

        rt.write.side_effect = partial
        with self.assertRaises(Problem):
            self.act("open")
        self.assertEqual(self.v, OLD)
        self.assertIsNone(self.store.get("desktop"))

    def test_restore_failure_recover_offline(self):
        def refused(changes, *, interactive):
            if changes.get("timezone") == OLD["timezone"]:
                raise Problem("denied")
            self.write(changes, interactive=interactive)

        rt.write.side_effect = refused
        with self.assertRaises(Problem):
            self.act("open")
        self.assertEqual(self.store.get("desktop")["phase"], "restoring")
        with self.assertRaises(Problem):
            self.act("session")
        self.route.side_effect = AssertionError("offline")
        rt.write.side_effect = self.write
        self.act("recover")
        self.assertEqual(self.v, OLD)

    def test_interruption_while_claude_running_leaves_recovery(self):
        def interrupt():
            self.running.return_value = (False, True)
            raise KeyboardInterrupt()

        switcher.wait_for_exit.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.act("open")
        self.assertEqual(self.v, NEW)
        with self.assertRaises(Problem):
            self.act("recover")
        self.running.return_value = (False, False)
        self.act("recover")
        self.assertEqual(self.v, OLD)

    def test_exit_change_during_validation_blocks(self):
        self.route.side_effect = [EXIT, EXIT, EXIT, {**EXIT, "exit": "different"}]
        with self.assertRaises(Problem):
            self.act("open")
        self.assertEqual(self.events, ["configure", "restore"])

    def test_country_auto_zone_open_apps_and_legacy_pending_block(self):
        self.route.return_value = {**EXIT, "country": "FR"}
        with self.assertRaises(Problem):
            self.act("open")
        self.route.return_value = EXIT
        rt.automatic_zone.return_value = True
        with self.assertRaises(Problem):
            self.act("session")
        rt.automatic_zone.return_value = False
        self.running.return_value = (True, False)
        with self.assertRaises(Problem):
            self.act("global")
        self.running.return_value = (False, False)
        self.store.save("pending", {"anything": True})
        with self.assertRaises(Problem):
            self.act("global")
        self.assertFalse(self.events)

    def test_lock_and_cli_restore(self):
        self.act("global")
        with self.store.lock(), self.assertRaises(Problem):
            self.act("off")
        for argv in [["apply", "id", "--yes"], ["restore", "--yes"]]:
            args = claude_local.parser().parse_args(
                ["--state", str(self.store.root), *argv]
            )
            with self.assertRaisesRegex(Problem, "desktop off"):
                claude_local.run(args)

    def test_no_switcher_global_only_uses_verified_profile(self):
        self.script.unlink()
        with self.assertRaises(Problem):
            self.act("global")
        self.mock(macos, "locale_choice", return_value="en_US.UTF-8")
        self.store.save("active", PROFILE)
        self.act("global")
        self.assertEqual(self.v, NEW)
        with self.assertRaises(Problem):
            self.act("open")

    def test_job_repairs_and_pauses(self):
        self.act("global")
        self.v["region"] = "fr_FR"
        self.route.return_value = {**EXIT, "exit": "other"}
        rt.tick(self.store.root)
        self.assertEqual(self.v["region"], "fr_FR")
        self.assertIn("paused", self.store.get("heartbeat")["status"])
        self.route.return_value = EXIT
        rt.tick(self.store.root)
        self.assertEqual(self.v, NEW)
        self.assertEqual(self.store.get("heartbeat")["status"], "repaired")
        self.v["timezone"] = OLD["timezone"]
        rt.write.side_effect = Problem("needs authorization")
        rt.tick(self.store.root)
        self.assertIn("attention", self.store.get("heartbeat")["status"])
        self.act("status")
        self.assertFalse(self.output[-1]["heartbeat"]["stale"])

    def test_job_never_reconfigures_session_or_competes(self):
        self.store.save("desktop", {"mode": "session", "phase": "active"})
        rt.tick(self.store.root)
        with self.store.lock():
            rt.tick(self.store.root)
        self.assertIsNone(self.store.get("heartbeat"))
        self.route.assert_not_called()

    def test_global_exit_change_needs_off(self):
        self.act("global")
        self.route.return_value = {**EXIT, "exit": "new"}
        with self.assertRaises(Problem):
            self.act("global")
        self.assertEqual(self.store.get("desktop")["profile"]["exit"], EXIT["exit"])

    def test_cancelled_prompt_no_writes(self):
        stream = io.StringIO("cancel\n")
        stream.isatty = lambda: True
        with patch("sys.stdin", stream), self.assertRaises(Problem):
            self.act("session", "--confirm", yes=False)
        self.assertFalse(self.events)

    def test_interactive_finder_accepts_and_displays_results(self):
        stream = io.StringIO("\n")
        stream.isatty = lambda: True
        text = io.StringIO()
        with patch("sys.stdin", stream), contextlib.redirect_stdout(text):
            self.assertEqual(self.act("session", "--confirm", yes=False), 0)
            self.act("status", "--confirm", yes=False)
        self.assertEqual(text.getvalue().count("✓"), 14)
        self.assertIn("已恢复", text.getvalue())
        self.assertNotIn("8.8.8.8", text.getvalue())
        self.assertEqual(self.v, OLD)

    def test_login_job_missing_repair_and_first_snapshot(self):
        self.act("global")
        login_agent.loaded.return_value = False
        self.act("open")
        self.assertEqual(login_agent.install.call_count, 2)
        self.assertEqual(self.store.get("desktop")["before"], OLD)

    def test_no_drift_skips_background_web_probe(self):
        self.act("global")
        self.route.reset_mock()
        self.mock(macos, "read", return_value="123")
        rt.tick(self.store.root)
        self.route.assert_not_called()
        self.assertIn("settings match", self.store.get("heartbeat")["status"])

    def test_failed_app_launch_restores(self):
        switcher.open_app.side_effect = Problem("open failed")
        with self.assertRaises(Problem):
            self.act("open")
        self.assertEqual(self.v, OLD)
        self.assertIsNone(self.store.get("desktop"))

    def test_script_timeout_does_not_open(self):
        with patch.object(
            switcher.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("checkdetail", 120),
        ):
            with self.assertRaisesRegex(Problem, "timed out"):
                self.act("open")
        self.assertEqual(self.v, OLD)
        switcher.open_app.assert_not_called()

    def fake_watchdog(self):
        self.service = {"enabled": True, "loaded": True}
        self.mock(local_time, "loaded", side_effect=lambda: self.service["loaded"])
        self.mock(
            local_time, "disabled", side_effect=lambda: not self.service["enabled"]
        )
        self.mock(local_time, "trusted_job")
        self.mock(rt, "setting", side_effect=self.v.__getitem__)

        def admin(commands):
            for line in commands:
                if line[0] == local_time.CTL:
                    if line[1] in ("enable", "disable"):
                        self.service["enabled"] = line[1] == "enable"
                    else:
                        self.service["loaded"] = line[1] == "bootstrap"
                else:
                    self.v["timezone"] = line[-1]

        self.mock(rt, "authorize", side_effect=admin)

    def test_local_clock_requires_separate_consent_then_undo(self):
        self.fake_watchdog()
        with self.assertRaises(Problem):
            self.act("local-time", "--tz", "Europe/London")
        options = ["local-time", "--tz", "Europe/London", "--pause-tz-watchdog"]
        self.act(*options, yes=False)
        rt.authorize.assert_not_called()
        self.act(*options)
        self.assertEqual(self.service, {"enabled": False, "loaded": False})
        self.assertEqual(self.v["timezone"], "Europe/London")
        self.act("session")
        self.assertEqual(self.v["timezone"], "Europe/London")
        self.assertEqual(rt.authorize.call_count, 1)
        self.act("undo-local-time")
        self.assertEqual(self.service, {"enabled": True, "loaded": True})
        self.assertEqual(self.v, OLD)
        self.assertIsNone(self.store.get("local-time"))

    def test_partial_pause_rolls_back(self):
        self.fake_watchdog()
        finish = rt.authorize.side_effect

        def fail(commands):
            if commands[0][1] == "disable":
                finish(commands[:1])
                raise Problem("bootout denied")
            finish(commands)

        rt.authorize.side_effect = fail
        with self.assertRaises(Problem):
            self.act("local-time", "--tz", "Europe/London", "--pause-tz-watchdog")
        self.assertEqual(self.service, {"enabled": True, "loaded": True})
        self.assertIsNone(self.store.get("local-time"))

    def test_time_job_not_present(self):
        self.fake_watchdog()
        self.service["loaded"] = False
        self.act("local-time", "--tz", "Europe/London")
        self.act("undo-local-time")
        self.assertFalse(self.service["loaded"])
        self.assertEqual(self.v, OLD)
        local_time.trusted_job.assert_not_called()
        with self.assertRaises(Problem):
            self.act("global", "--pause-tz-watchdog")


class Agent(Temp):
    def setUp(self):
        super().setUp()
        self.file = self.root / "LaunchAgents" / (login_agent.LABEL + ".plist")
        self.mock(login_agent, "path", return_value=self.file)
        self.active = False

        def ctl(cmd, *args):
            if cmd == "print":
                return 0 if self.active else 113
            if cmd == "bootstrap":
                self.assertEqual(args, (login_agent.domain(), str(self.file)))
                self.active = True
                return 0
            if cmd == "bootout":
                self.active = False
                return 0
            self.fail("unexpected launchctl action")

        self.mock(login_agent, "ctl", side_effect=ctl)

    def test_relocatable_install_repair_and_uninstall(self):
        root = self.store.root
        for _ in range(2):
            login_agent.install(root)
            job = plistlib.loads(self.file.read_bytes())
            self.assertEqual(job["StartInterval"], 300)
            self.assertTrue(job["RunAtLoad"])
            self.assertTrue(login_agent.loaded())
            self.assertTrue(login_agent.belongs(root))
            self.assertFalse(login_agent.belongs(self.root))
            self.assertEqual(job["ProgramArguments"][1:3], ["-I", "-B"])
            run = subprocess.run(
                job["ProgramArguments"], cwd=self.root, capture_output=True, timeout=15
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            if Path("/usr/bin/plutil").is_file():
                subprocess.run(
                    ["/usr/bin/plutil", "-lint", str(self.file)],
                    check=True,
                    capture_output=True,
                )
        login_agent.uninstall(root)
        self.assertFalse(self.file.exists())
        self.assertFalse(login_agent.loaded())
        self.assertFalse((root / login_agent.RUNTIME).exists())

    def test_other_plist_or_symlink_refused(self):
        self.file.parent.mkdir()
        self.file.write_bytes(plistlib.dumps({"Label": "other"}))
        for operation in (login_agent.install, login_agent.uninstall):
            with self.assertRaises(Problem):
                operation(self.store.root)
        self.assertTrue(self.file.exists())
        self.file.unlink()
        self.file.symlink_to(self.root / "missing")
        with self.assertRaises(Problem):
            login_agent.install(self.store.root)

    @unittest.skipUnless(Path("/bin/zsh").exists(), "Finder launchers require zsh")
    def test_finder_files_with_spaces(self):
        root = Path(__file__).resolve().parents[1]
        (self.root / "scripts").mkdir()
        shutil.copy(root / "scripts/finder.zsh", self.root / "scripts")
        fake = self.root / ".venv/bin/python"
        fake.parent.mkdir(parents=True)
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        fake.chmod(0o700)
        for name, action in [
            ("Claude", "open"),
            ("Enable-Global", "global"),
            ("Restore", "off"),
            ("Status", "status"),
        ]:
            script = shutil.copy(root / (name + ".command"), self.root)
            args = subprocess.check_output([script], cwd="/", text=True).splitlines()
            self.assertEqual(
                args, ["-B", "scripts/claude_local.py", "desktop", action, "--confirm"]
            )


class Runtime(Temp):
    def test_admin_prompt_is_allowlisted_and_reversible(self):
        self.mock(rt.platform, "system", return_value="Darwin")
        self.mock(rt.os, "geteuid", return_value=501)
        command = self.mock(rt, "run_command")
        setting = self.mock(rt, "setting", side_effect=NEW.__getitem__)
        self.mock(macos, "write_setting")
        rt.write(NEW, interactive=True)
        args = command.call_args_list[0].args[0]
        self.assertEqual(args[0], "/usr/bin/osascript")
        self.assertEqual(
            args[-1],
            "/usr/sbin/systemsetup -settimezone America/Chicago && /usr/sbin/networksetup -setv6off Wi-Fi",
        )
        self.assertEqual(command.call_args.args[0][-2:], ["-array", "en-US"])
        command.reset_mock()
        setting.side_effect = OLD.__getitem__
        rt.write(OLD, interactive=False)
        self.assertEqual(
            command.call_args_list[1].args[0],
            ["/usr/bin/sudo", "-n", macos.NETWORK, "-setv6automatic", "Wi-Fi"],
        )
        self.assertEqual(
            command.call_args.args[0],
            [macos.DEFAULTS, "delete", rt.CLAUDE_ID, "AppleLanguages"],
        )
        self.assertEqual(
            rt.privileged(rt.V6, "Link-local only")[-2:], ["-setv6LinkLocal", "Wi-Fi"]
        )

    def test_reject_unrestorable_data_before_write(self):
        self.mock(rt.platform, "system", return_value="Darwin")
        self.mock(rt.os, "geteuid", return_value=501)
        command = self.mock(rt, "run_command")
        for key, value in (
            ("timezone", "UTC && id"),
            ("ipv6:Other", "Off"),
            (rt.V6, "Manual"),
            (rt.LANG, ["-option"]),
            ("region", "invalid"),
        ):
            with self.assertRaises(Problem):
                rt.write({**NEW, key: value}, interactive=True)
        command.assert_not_called()

    def test_defaults_plist_only_keeps_language(self):
        read = self.mock(macos, "read")
        for languages in (None, ["fr-FR", "es"]):
            data = {"secret": "no"}
            if languages:
                data["AppleLanguages"] = languages
            read.return_value = plistlib.dumps(data).decode()
            self.assertEqual(rt.setting(rt.LANG), languages)
        read.return_value = ""
        with self.assertRaises(Problem):
            rt.setting(rt.LANG)

    def test_route_requires_core_port_and_public_address(self):
        core = self.mock(macos, "read", return_value="")
        connection = self.mock(rt.http.client, "HTTPSConnection")
        for port in (True, -1, 7890, "8888"):
            with self.assertRaises(Problem):
                rt.route(port)
        connection.assert_not_called()
        core.return_value = "123"
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b"ip=127.0.0.1\nloc=US", b"ip=8.8.8.8\nloc=US"]
        self.assertEqual(rt.route(7890), EXIT)
        self.assertEqual(connection.call_count, 2)
        self.assertEqual(
            connection.return_value.set_tunnel.call_args.args,
            ("api.anthropic.com", 443),
        )
        response.status = 403
        with self.assertRaises(Problem):
            rt.route(7890)

    def test_watchdog_override_formats_fail_safely(self):
        read = self.mock(macos, "read", return_value="")
        with self.assertRaises(Problem):
            local_time.disabled()
        for state, expected in (("enabled", False), ("disabled", True)):
            read.return_value = (
                'disabled services = { "local.tz-watchdog" => ' + state + " }"
            )
            self.assertEqual(local_time.disabled(), expected)
        link = self.root / "job.plist"
        link.symlink_to(self.script)
        self.mock(local_time, "FILE", link)
        with self.assertRaises(Problem):
            local_time.trusted_job()

    def test_admin_denied_and_timeout(self):
        run = self.mock(
            rt.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
        )
        with self.assertRaises(Problem):
            rt.run_command(["fake"])
        run.side_effect = subprocess.TimeoutExpired("fake", 1)
        with self.assertRaises(Problem):
            rt.run_command(["fake"])

    def test_watchdog_warning(self):
        self.mock(macos, "read", side_effect=["job", "1"])
        self.assertEqual(len(desktop.conflicts()), 2)
