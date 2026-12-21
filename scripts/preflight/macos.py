"""macOS evidence and reversible settings. All privileged commands are fixed argv."""

from __future__ import annotations

import locale
import os
import platform
import re
import subprocess
from pathlib import Path

from .measure import valid_zone
from .state import Problem

DEFAULTS = "/usr/bin/defaults"
SETUP = "/usr/sbin/systemsetup"
NETWORK = "/usr/sbin/networksetup"
LOCALE = re.compile(
    r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z]{2,8}){1,3}(?:\.UTF-?8)?(?:@[A-Za-z0-9=_;.-]+)?", re.I
)


def read(*args):
    try:
        proc = subprocess.run(
            args,
            timeout=6,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
        )
        return proc.stdout.strip() if not proc.returncode else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def local_zone():
    target = str(Path("/etc/localtime").resolve())
    return target.split("zoneinfo/", 1)[-1] if "zoneinfo/" in target else None


def language_default():
    return (
        os.environ.get("LC_ALL")
        or os.environ.get("LANG")
        or locale.setlocale(locale.LC_CTYPE)
    )


def locale_choice(request, cc):
    if not request:
        return None
    allowed = read("/usr/bin/locale", "-a").splitlines()
    if request == "auto":
        if not cc:
            raise Problem("country missing; choose an installed --locale")
        current = language_default().split("_")[0]
        choices = [s for s in allowed if s.endswith("_" + cc + ".UTF-8")]
        choices.sort(
            key=lambda x: (not x.startswith(current + "_"), not x.startswith("en_"), x)
        )
        if not choices:
            raise Problem("no matching installed locale; select an installed --locale")
        return choices[0]
    if not LOCALE.fullmatch(request) or request not in allowed:
        raise Problem("requested locale unavailable; see locale -a")
    return request


def ipv6_mode(service):
    if (
        not isinstance(service, str)
        or service.startswith("-")
        or not service.isprintable()
    ):
        raise Problem("invalid network service")
    info = read(NETWORK, "-getinfo", service)
    result = re.search(r"^IPv6:\s*(.+)$", info, re.M)
    return result[1].strip() if result else None


def get_setting(key):
    if key == "timezone":
        return local_zone()
    if key == "region":
        return read(DEFAULTS, "read", "-g", "AppleLocale") or None
    if key.startswith("ipv6:"):
        return ipv6_mode(key[5:])
    raise Problem("unexpected setting")


def write_setting(key, value):
    if platform.system() != "Darwin":
        raise Problem("system changes require macOS")
    if key == "timezone" and valid_zone(value):
        args = ["/usr/bin/sudo", "-n", SETUP, "-settimezone", value]
    elif key == "region" and isinstance(value, str) and LOCALE.fullmatch(value):
        args = [DEFAULTS, "write", "-g", "AppleLocale", "-string", value]
    elif key.startswith("ipv6:") and value in (
        "Off",
        "Automatic",
        "LinkLocal",
        "Link-local only",
    ):
        mode = {"Off": "-setv6off", "Automatic": "-setv6automatic"}.get(
            value, "-setv6LinkLocal"
        )
        args = ["/usr/bin/sudo", "-n", NETWORK, mode, key[5:]]
    else:
        raise Problem("unsupported system setting or original value")
    try:
        process = subprocess.run(
            args, timeout=20, capture_output=True, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(
            "system operation failed; check permissions and run restore"
        ) from None
    if process.returncode or get_setting(key) != value:
        raise Problem(
            "system change did not take effect; check admin access or automatic settings"
        )


def system_changes(tz, cc, system_timezone=False, system_region=False, ipv6_off=None):
    changes = []

    def add(key, new, old):
        if old != new:
            changes.append({"key": key, "before": old, "after": new})

    if system_timezone:
        old = get_setting("timezone")
        if not valid_zone(tz) or not valid_zone(old):
            raise Problem("cannot determine timezone or recovery value")
        if (
            read(
                DEFAULTS,
                "read",
                "/Library/Preferences/com.apple.timezone.auto",
                "Active",
            )
            == "1"
            and tz != old
        ):
            raise Problem(
                "automatic timezone is on; choose process-only or review Date & Time"
            )
        add("timezone", tz, old)
    if system_region:
        old = get_setting("region")
        if (
            not cc
            or not old
            or not LOCALE.fullmatch(old)
            or not re.search(r"_[A-Z]{2}(?:@|$)", old)
        ):
            raise Problem("cannot safely update AppleLocale; use Language & Region")
        add("region", re.sub(r"_[A-Z]{2}(?=@|$)", "_" + cc, old), old)
    if ipv6_off:
        old = ipv6_mode(ipv6_off)
        if old not in ("Off", "Automatic", "LinkLocal", "Link-local only"):
            raise Problem("cannot restore this IPv6 mode automatically")
        add("ipv6:" + ipv6_off, "Off", old)
    return changes


def environment(k, profile):
    env = os.environ.copy()
    for key in list(env):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}:
            del env[key]
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        env[key] = k.url
    env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1,::1"
    if profile.get("timezone"):
        env["TZ"] = profile["timezone"]
    if profile.get("locale"):
        env["LANG"] = env["LC_ALL"] = profile["locale"]
    return env


def observe():
    interfaces = read("/sbin/ifconfig", "-l").split()
    tunnels = [i for i in interfaces if re.fullmatch(r"utun\d+", i)]
    routes = read("/usr/sbin/netstat", "-rn", "-f", "inet")
    iface = read("/sbin/route", "-n", "get", "default")
    match = re.search(r"interface:\s*(\w+)", iface)
    probe = read("/sbin/route", "-n", "get", "1.1.1.1")
    sample_interface = re.search(r"interface:\s*(\w+)", probe)
    sample_tun = bool(sample_interface and sample_interface[1] in tunnels)
    v6 = read("/usr/sbin/netstat", "-rn", "-f", "inet6")
    v6_routes = bool(re.search(r"^default\s", v6, re.M)) if v6 else None
    resolvers = read("/usr/sbin/scutil", "--dns")
    ntp = read(SETUP, "-getusingnetworktime")
    return {
        "os": platform.system(),
        "timezone": local_zone(),
        "region": get_setting("region"),
        "language": language_default(),
        "tun_interfaces": len(tunnels),
        "sample_tun": sample_tun,
        "sample_route_read": bool(sample_interface),
        "ipv6_default_routes": v6_routes,
        "tun_routes": any(re.search(r"\b" + i + r"\b", routes) for i in tunnels),
        "default_uses_tun": bool(match and match[1] in tunnels),
        "resolver_count": len(re.findall(r"nameserver\[\d+\]", resolvers)),
        "network_time": ntp if "Network Time:" in ntp else "unknown",
    }
