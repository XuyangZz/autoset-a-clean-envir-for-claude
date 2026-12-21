"""Settings shared by the foreground tool and its unprivileged login agent.

This module and its imports must work with an isolated stdlib interpreter.
"""

from __future__ import annotations

import http.client
import ipaddress
import os
import platform
import plistlib
import re
import shlex
import subprocess
import time

from . import macos, measure
from .state import Problem, Store

CLAUDE_ID = "com.anthropic.claudefordesktop"
V6 = "ipv6:Wi-Fi"
LANG = "Claude.AppleLanguages"
KEYS = ("timezone", V6, "region", LANG)


def route(port):
    """Check the running app's HTTP proxy, never the temporary scan kernel."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise Problem("Clash Verge requires a local mixed-port or HTTP port")
    if not macos.read("/usr/bin/pgrep", "-x", "verge-mihomo"):
        raise Problem("start Clash Verge Rev and its Mihomo core first")
    for host in ("claude.ai", "api.anthropic.com"):
        proxy = http.client.HTTPSConnection("127.0.0.1", port, timeout=8)
        try:
            proxy.set_tunnel(host, 443)
            proxy.request(
                "GET", "/cdn-cgi/trace", headers={"Host": host, "Connection": "close"}
            )
            res = proxy.getresponse()
            if res.status != 200:
                continue
            lines = res.read(65536).decode("utf-8").splitlines()
            fields = dict(line.split("=", 1) for line in lines if "=" in line)
            address = ipaddress.ip_address(fields["ip"])
            cc = measure.country(fields.get("loc"))
            if cc and address.is_global:
                return {"exit": measure.tag(str(address)), "country": cc}
        except (ValueError, KeyError, OSError, http.client.HTTPException):
            continue
        finally:
            proxy.close()
    raise Problem(
        "cannot verify the live Clash route; check the port, proxy rules and network"
    )


def verify_route(port, profile):
    observed = route(port)
    if any(observed[key] != profile[key] for key in ("exit", "country")):
        raise Problem(
            "the Clash exit changed; verify the selected node before reconfiguring"
        )


def validate(key, value):
    if key == "timezone" and measure.valid_zone(value):
        return
    if key == "region" and isinstance(value, str) and macos.LOCALE.fullmatch(value):
        return
    if key == V6 and value in ("Off", "Automatic", "LinkLocal", "Link-local only"):
        return
    if key == LANG and (
        value is None
        or (
            isinstance(value, list)
            and value
            and all(
                isinstance(s, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", s)
                for s in value
            )
        )
    ):
        return
    raise Problem(f"cannot safely set or restore {key}")


def setting(key):
    if key == LANG:
        # No raw preferences or account data are ever written to the journal.
        raw = macos.read(macos.DEFAULTS, "export", CLAUDE_ID, "-")
        try:
            value = plistlib.loads(raw.encode()).get("AppleLanguages")
        except (ValueError, AttributeError, plistlib.InvalidFileException):
            raise Problem(
                "cannot read Claude Desktop preferences; check installation"
            ) from None
    else:
        value = macos.get_setting(key)
    validate(key, value)
    return value


def snapshot():
    return {key: setting(key) for key in KEYS}


def desired(profile):
    values = {
        "timezone": profile["timezone"],
        "region": profile["region"],
        V6: "Off",
        LANG: ["en-US"],
    }
    for key, value in values.items():
        validate(key, value)
    return values


def automatic_zone():
    return (
        macos.read(
            macos.DEFAULTS,
            "read",
            "/Library/Preferences/com.apple.timezone.auto",
            "Active",
        )
        == "1"
    )


def run_command(args, timeout=20):
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem("macOS setting operation unavailable or timed out") from None
    if result.returncode:
        raise Problem(
            "macOS refused a setting change; review permissions or use desktop recover"
        )


def privileged(key, value):
    validate(key, value)
    if key == "timezone":
        return [macos.SETUP, "-settimezone", value]
    if key == V6:
        mode = {"Off": "-setv6off", "Automatic": "-setv6automatic"}.get(
            value, "-setv6LinkLocal"
        )
        return [macos.NETWORK, mode, "Wi-Fi"]
    raise Problem("unexpected privileged operation")


def authorize(commands):
    """Use macOS authentication for caller-validated fixed argv only."""
    cmd = " && ".join(shlex.join(line) for line in commands)
    run_command(
        [
            "/usr/bin/osascript",
            "-e",
            "on run argv",
            "-e",
            "do shell script (item 1 of argv) with administrator privileges",
            "-e",
            "end run",
            cmd,
        ],
        timeout=180,
    )


def write(changes, *, interactive):
    """Allowlist all values before the first write. Never run user code as root."""
    if not changes:
        return
    if platform.system() != "Darwin" or os.geteuid() == 0:
        raise Problem("run desktop as a normal macOS user")
    for key, value in changes.items():
        validate(key, value)
    admin = [privileged(k, changes[k]) for k in ("timezone", V6) if k in changes]
    if admin:
        if interactive:
            authorize(admin)
        else:
            # Only use rights already configured. Never prompt on a timer.
            for line in admin:
                run_command(["/usr/bin/sudo", "-n", *line])
    if "region" in changes:
        macos.write_setting("region", changes["region"])
    if LANG in changes:
        value = changes[LANG]
        args = (
            ["delete", CLAUDE_ID, "AppleLanguages"]
            if value is None
            else ["write", CLAUDE_ID, "AppleLanguages", "-array", *value]
        )
        run_command([macos.DEFAULTS, *args])
    for key, value in changes.items():
        if setting(key) != value:
            raise Problem(
                f"macOS did not apply {key}; check automatic settings and permissions"
            )


def delta(current, target):
    return {key: value for key, value in target.items() if current[key] != value}


def reconcile(state):
    """A quiet tick repairs only the enrolled target, on the same live route."""
    current = snapshot()
    changes = delta(current, state["desired"])
    if not changes:
        if not macos.read("/usr/bin/pgrep", "-x", "verge-mihomo"):
            return "paused: proxy core is not running"
        return "settings match; route checked at launch or on drift"
    try:
        verify_route(state["port"], state["profile"])
    except Problem:
        return "paused: proxy unavailable or exit changed"
    if "timezone" in changes and automatic_zone():
        return "paused: review automatic timezone"
    try:
        write(changes, interactive=False)
    except Problem:
        return "needs attention: run desktop global --yes to authorize repair"
    return "repaired"


def tick(root):
    store = Store(root)
    try:
        with store.lock():
            state = store.get("desktop") or {}
            if state.get("mode") != "global" or state.get("phase") != "active":
                return
            try:
                status = reconcile(state)
            except (Problem, KeyError, ValueError, OSError):
                status = "needs attention: check desktop status"
            store.save("heartbeat", {"at": int(time.time()), "status": status})
    except Problem:
        # An interactive transaction holding the lock takes precedence.
        return
