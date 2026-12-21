"""Use the installed Switcher's public, line-based checkdetail interface only."""

from __future__ import annotations

import ipaddress
import json
import os
import plistlib
import re
import subprocess
import time
from pathlib import Path

from . import macos, measure
from .state import Problem

SWITCHER_ID = "local.claude-switcher"
CLAUDE_ID = "com.anthropic.claudefordesktop"
KEYS = (
    "代理内核",
    "TUN网卡",
    "出口IP",
    "IP一致",
    "时区",
    "地区",
    "IPv6",
    "DNS",
    "WebRTC",
    "保镖",
    "规则置顶",
    "客户端语言",
    "ASN属性",
    "生态可达性",
)
# Warnings allowed by Switcher's own UI, only when explicitly requested.
ADVISORY = {"IP一致", "ASN属性"}
APP_SEARCH = (
    "Claude切换器.app",
    "Claude 切换器.app",
    "Claude Switcher.app",
    "ClaudeSwitcher.app",
)


def installed_script():
    return Path.home() / ".local/bin/claude-switch.sh"


def app_path(explicit=None):
    candidates = (
        [Path(explicit).expanduser()]
        if explicit
        else [
            folder / name
            for folder in (
                Path("/Applications"),
                Path.home() / "Applications",
                Path.home() / "Desktop",
            )
            for name in APP_SEARCH
        ]
    )
    for app in candidates:
        try:
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(info, dict) and info.get("CFBundleIdentifier") == SWITCHER_ID:
            return app.resolve()
    raise Problem("Claude Switcher not found; pass --app /path/to/ClaudeSwitcher.app")


def targets(path):
    """Only accept literal selectors; never source a shell file for discovery."""
    if not path.is_file():
        raise Problem(
            "install Claude Switcher with ~/.local/bin/claude-switch.sh first"
        )
    st = path.stat()
    if st.st_uid not in (os.getuid(), 0) or st.st_mode & 0o022:
        raise Problem(
            "Switcher script must be owner-controlled, not group or world writable"
        )
    data = path.read_text(encoding="utf-8")

    def literal(key):
        matches = re.findall(
            r"^" + key + r"""\s*=\s*["']?([A-Za-z0-9_./+-]+)["']?\s*(?:#.*)?$""",
            data,
            re.M,
        )
        if len(matches) != 1:
            raise Problem(
                "unsupported Switcher target format; verify the installed version"
            )
        return matches[0]

    tz = literal("TZ_TARGET")
    region = literal("LOCALE_TARGET")
    country = literal("COUNTRY_TARGET")
    if not (
        measure.valid_zone(tz)
        and measure.country(country)
        and macos.LOCALE.fullmatch(region)
    ):
        raise Problem("invalid Switcher timezone, country or region")
    return {"timezone": tz, "country": country, "region": region}


def parse_report(output, profile, allow_warnings=False):
    """No raw IP, diagnostics, account data or third-party text is exported."""
    found = {}
    duplicates = set()
    for line in output.splitlines():
        key, sep, rest = line.strip().partition("=")
        key = key.replace(" ", "")
        if not sep or key not in KEYS:
            continue
        if key in found:
            duplicates.add(key)
        value, _, detail = rest.partition(":")
        found[key] = (value.lower().strip(), detail.strip())
    checks = []
    for key in KEYS:
        value, detail = found.get(key, ("missing", ""))
        status = {"ok": "PASS", "warn": "WARN", "fail": "FAIL"}.get(value, "UNKNOWN")
        if key in duplicates:
            status = "DUPLICATE"
        if key == "出口IP" and status == "PASS":
            try:
                address, cc = detail.rsplit("/", 1)
                if (
                    measure.tag(str(ipaddress.ip_address(address))) != profile["exit"]
                    or cc != profile["country"]
                ):
                    status = "ROUTE_MISMATCH"
            except ValueError:
                status = "UNKNOWN"
        if key == "生态可达性" and status == "PASS":
            # Old releases can report OK for every HTTP status except 000.
            codes = [int(s) for s in re.findall(r":(\d{3})\b", detail)]
            if len(codes) != 2 or any(
                c < 200 or c in (407, 429, 451) or c >= 500 for c in codes
            ):
                status = "FAIL"
        permitted = status == "PASS" or (
            status == "WARN" and allow_warnings and key in ADVISORY
        )
        check = {"name": key, "status": status, "accepted": permitted}
        if key == "ASN属性" and status == "WARN":
            if detail == "未获取":
                check["reason"] = "asn_unavailable"
            elif detail.startswith("疑似机房"):
                check["reason"] = "provider_unrecognized"
        checks.append(check)
    return {
        "ready": all(c["accepted"] for c in checks),
        "checks": checks,
        "blocked_by": [c["name"] for c in checks if not c["accepted"]],
        "scope": "Switcher checkdetail; not a login or account test",
    }


def audit(script, profile, allow_warnings):
    report = _check_once(script, profile, allow_warnings)
    # A temporary lookup failure is not an assessment of the network operator.
    # Never retry a failed check, a changed route or an actual provider warning.
    if report["blocked_by"] == ["ASN属性"] and all(
        row.get("reason") == "asn_unavailable" or row["status"] == "PASS"
        for row in report["checks"]
    ):
        time.sleep(2)
        report = _check_once(script, profile, allow_warnings)
        report["recheck"] = "asn_unavailable"
    return report


def _check_once(script, profile, allow_warnings):
    # Strip proxy overrides inherited from a terminal. The GUI uses the live Mac route.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.lower()
        not in (
            "all_proxy",
            "http_proxy",
            "https_proxy",
            "no_proxy",
            "bash_env",
            "env",
            "tz",
        )
    }
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
    try:
        result = subprocess.run(
            ["/bin/bash", str(script), "checkdetail"],
            env=env,
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem("Switcher check failed or timed out; no launch") from None
    report = parse_report(
        result.stdout.decode("utf-8", "replace"), profile, allow_warnings
    )
    if result.returncode:
        report["ready"] = False
        report["blocked_by"].append("checkdetail exit status")
    return report


def running():
    # NSWorkspace via JXA distinguishes the main apps from Electron helpers.
    query = """ObjC.import('AppKit'); JSON.stringify(%s.map(function(b) {
    return $.NSRunningApplication.runningApplicationsWithBundleIdentifier(b).count > 0;
    }));""" % json.dumps([SWITCHER_ID, CLAUDE_ID])
    try:
        result = json.loads(
            macos.read("/usr/bin/osascript", "-l", "JavaScript", "-e", query)
        )
        if (
            not isinstance(result, list)
            or len(result) != 2
            or any(type(v) != bool for v in result)
        ):
            raise ValueError
        return tuple(result)
    except ValueError:
        raise Problem(
            "cannot determine whether Switcher or Claude is running"
        ) from None


def require_closed():
    if any(running()):
        raise Problem(
            "quit both Claude and Claude Switcher with Cmd-Q before a new session"
        )


def open_app(app):
    proc = subprocess.run(
        ["/usr/bin/open", "-a", str(app)], capture_output=True, timeout=20
    )
    if proc.returncode:
        raise Problem("macOS could not open the verified Claude Switcher app")


def wait_for_exit(*, start_timeout=20, handoff=12, poll=1):
    """The picker exits before the selected Claude session. Track both apps."""
    start = time.monotonic()
    seen = False
    quiet_since = None
    while True:
        now = time.monotonic()
        switcher, claude = running()
        if switcher or claude:
            seen = True
            quiet_since = None
        elif not seen:
            if now - start >= start_timeout:
                raise Problem("Switcher launch was not observed")
        elif quiet_since is None:
            quiet_since = now
        elif now - quiet_since >= handoff:
            return
        time.sleep(poll)
