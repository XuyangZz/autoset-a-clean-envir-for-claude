"""Checks have distinct evidence and launch policy. Never infer account validity."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import browser, macos, measure
from .measure import NETWORK_ERRORS, classify

LABELS = (
    "代理内核",
    "TUN 网卡",
    "出口 IP",
    "IP 与上次一致",
    "时区",
    "地区",
    "IPv6 关闭",
    "DNS 走隧道",
    "WebRTC",
    "保镖在线",
    "规则置顶",
    "客户端语言",
    "ASN 属性",
    "生态可达性",
)
ENDPOINTS = {
    "api": "https://api.anthropic.com/",
    "web": "https://claude.ai/",
    "platform": "https://platform.claude.com/",
}


def services(k):
    result = {}
    for name, url in ENDPOINTS.items():
        try:
            status, _, _ = k.get(url)
            result[name] = status
            if status == 429:
                break
        except NETWORK_ERRORS as exc:
            result[name] = classify(exc)
    # The public web landing page can reject non-browser GETs. Report that
    # separately from a denial at the required API endpoint.
    if any(
        not isinstance(x, int)
        or x >= 500
        or x in (407, 429, 451)
        or (x == 403 and name == "api")
        for name, x in result.items()
    ):
        return "FAIL", result
    return ("WARN" if any(x >= 400 for x in result.values()) else "PASS"), result


def config_conflicts():
    """Inspect only routing keys; don't return settings or authentication material."""
    config = Path(os.getenv("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
    keys = {
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "anthropic_base_url",
        "claude_code_use_bedrock",
        "claude_code_use_vertex",
        "claude_code_use_foundry",
    }
    found = []
    for path in (
        config / "settings.json",
        Path.cwd() / ".claude/settings.json",
        Path.cwd() / ".claude/settings.local.json",
    ):
        if not path.is_file():
            continue
        try:
            env = json.loads(path.read_text()).get("env", {})
            if not isinstance(env, dict):
                raise ValueError
            found.extend(k.lower() for k in env if k.lower() in keys)
        except (AttributeError, OSError, ValueError):
            found.append("invalid_settings")
    for key in keys:
        if key.startswith(("anthropic", "claude_code")) and os.getenv(key.upper()):
            found.append(key)
    return sorted(set(found))


def child_probe(k, profile):
    # Evaluate locale in a separate process, under the same env the launcher uses.
    prog = """import locale,os,time,json
time.tzset()
locale.setlocale(locale.LC_ALL,'')
print(json.dumps([os.getenv('TZ'),locale.setlocale(locale.LC_CTYPE),time.strftime('%z')]))"""
    out = subprocess.run(
        [sys.executable, "-I", "-B", "-c", prog],
        env=macos.environment(k, profile),
        text=True,
        capture_output=True,
        timeout=6,
    )
    return json.loads(out.stdout) if not out.returncode else [None, None, None]


def check(
    k,
    profile,
    *,
    baseline=None,
    strict=False,
    webrtc=False,
    guard=None,
    require_tun=False,
    history=(),
    show_ip=False,
):
    rows = []

    def row(status, detail, required=False):
        rows.append(
            {
                "number": len(rows) + 1,
                "name": LABELS[len(rows)],
                "status": status,
                "required": required,
                "evidence": detail,
            }
        )

    machine = macos.observe()
    zone, lang, offset = child_probe(k, profile)
    try:
        pinned = k.pinned()
        row("PASS", {"version": k.version, "scope": "isolated Mihomo"}, True)
    except NETWORK_ERRORS:
        pinned = False
        row("FAIL", "controller unavailable", True)
    if require_tun:
        status = (
            "PASS"
            if machine["sample_tun"]
            else ("FAIL" if machine["sample_route_read"] else "UNKNOWN")
        )
        row(
            status,
            {
                "interfaces": machine["tun_interfaces"],
                "routes": machine["tun_routes"],
                "default_uses_tun": machine["default_uses_tun"],
                "sample_route_1.1.1.1": machine["sample_tun"],
                "note": "macOS route only; does not prove utun ownership or all destinations",
            },
            True,
        )
    else:
        row("N/A", "process uses explicit HTTP CONNECT")
    observed = {}
    geo = {}
    geo_error = None
    try:
        observed = measure.exit_probe(k)
        if not show_ip:
            observed.pop("address")
        row("PASS", observed, True)
    except NETWORK_ERRORS as exc:
        row("FAIL", classify(exc), True)
    delta = getattr(k, "clock_delta", None)
    if observed and time.time() < profile.get("geo_retry_after", 0):
        geo_error = "rate_limited"
    elif observed:
        try:
            geo = measure.geography(k, observed)
        except NETWORK_ERRORS as exc:
            geo_error = classify(exc)
    current = observed.get("exit")
    previous = (baseline or {}).get("exit")
    recent = [
        x["exit"]
        for x in history
        if x["id"] == profile["node"]
        and x["ok"]
        and time.time() - x["at"] < 2 * measure.DAY
    ]
    drift = sum(a != b for a, b in zip(recent, recent[1:]))
    status = "FAIL" if current != profile["exit"] else ("PASS" if previous else "N/A")
    if previous and previous != current and status == "PASS":
        status = "WARN"
    row(
        status,
        {
            "planned": profile["exit"],
            "previous": previous,
            "now": current,
            "changes_in_48h": drift,
            "initial": not previous,
        },
        True,
    )
    target = profile.get("timezone")
    system = profile.get("system", {})
    tz_ok = zone == target and (
        "timezone" not in system or machine["timezone"] == system["timezone"]
    )
    clock_status = "WARN" if delta is not None and abs(delta) > 120 else "PASS"
    row(
        clock_status if tz_ok else "FAIL",
        {
            "process": zone,
            "clock_minus_http_date_seconds": delta,
            "offset": offset,
            "system": machine["timezone"],
            "network_time": machine["network_time"],
            "geo_hint": geo.get("timezone"),
        },
        True,
    )
    actual = machine["region"]
    wanted = system.get("region")
    if wanted:
        region = "PASS" if actual == wanted else "FAIL"
    elif actual and geo.get("country"):
        region = "PASS" if "_" + geo["country"] in actual else "WARN"
    else:
        region = "UNKNOWN"
    row(
        region,
        {"system": actual, "geo_hint": geo.get("country"), "target": wanted},
        bool(wanted),
    )
    service = profile.get("ipv6_off")
    if service:
        mode = macos.ipv6_mode(service)
        row(
            "PASS" if mode == "Off" else "FAIL",
            {"service": service, "mode": mode},
            True,
        )
    else:
        row(
            "N/A",
            {
                "scope": "no system IPv6 policy",
                "ipv6_default_routes": machine["ipv6_default_routes"],
                "observed_family": observed.get("version"),
            },
        )
    # Only the observed CONNECT path is proven, not OS resolver traffic.
    dns = "PASS" if current and k.node.raw["type"] == "http" else "UNKNOWN"
    row(
        dns,
        {
            "scope": "destination hostname delegated to upstream HTTP proxy"
            if dns == "PASS"
            else "upstream DNS resolution not observable",
            "system_resolvers": machine["resolver_count"],
            "system_dns_proven": False,
        },
    )
    row(
        *(
            browser.check(current)
            if webrtc and current
            else (("UNKNOWN", "exit unavailable") if webrtc else ("N/A", "CLI mode"))
        ),
        required=webrtc,
    )
    if guard:
        recent_beat = 0 <= time.time() - guard["at"] <= guard["ttl"]
        row(
            "PASS" if recent_beat and guard["healthy"] else "FAIL",
            {"healthy": guard["healthy"], "fresh": recent_beat},
            True,
        )
    else:
        row("N/A", "foreground guard not requested")
    conflicts = config_conflicts()
    row(
        "PASS" if pinned and current and not conflicts else "FAIL",
        {
            "route": "MATCH → PIN",
            "verified_connect": bool(current),
            "conflicting_keys": conflicts,
        },
        True,
    )
    row(
        ("PASS" if lang == profile["locale"] else "FAIL")
        if profile.get("locale")
        else "N/A",
        {
            "process_ctype": lang,
            "cli_locale": profile.get("locale"),
            "desktop_language": "not inspected",
        },
        bool(profile.get("locale")),
    )
    row(
        "PASS" if geo.get("asn") else "UNKNOWN",
        geo.get("asn") or geo_error or "ASN unavailable",
    )
    status, codes = (
        services(k) if current and pinned and not conflicts else ("UNKNOWN", {})
    )
    row(
        status,
        {"http": codes, "credentials_sent": False, "account_verified": False},
        True,
    )
    strict = strict or profile.get("strict", False)
    blockers = [
        r["number"]
        for r in rows
        if (r["required"] and r["status"] in ("FAIL", "UNKNOWN"))
        or (strict and r["status"] not in ("N/A", "PASS"))
    ]
    return {
        "at": int(time.time()),
        "ready": not blockers,
        "blocked_by": blockers,
        "scope": "managed proxy transport only; no account, eligibility or service guarantee",
        "checks": rows,
    }
