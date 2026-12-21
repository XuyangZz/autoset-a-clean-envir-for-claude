"""Measure egress without a login. Model an endpoint's failures separately."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import re
import ssl
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .kernel import Kernel
from .state import Problem

TRACE = "https://www.cloudflare.com/cdn-cgi/trace"
GEO = "https://ipinfo.io/json"
DAY = 86400
NETWORK_ERRORS = (
    Problem,
    OSError,
    ValueError,
    http.client.HTTPException,
    KeyError,
    TypeError,
)


class Limited(Problem):
    pass


def tag(ip):
    return hashlib.sha256(ip.encode()).hexdigest()[:16]


def valid_zone(tz):
    if not isinstance(tz, str) or not re.fullmatch(r"[A-Za-z0-9_+/-]+", tz):
        return False
    try:
        ZoneInfo(tz)
        return True
    except (ValueError, ZoneInfoNotFoundError):
        return False


def exit_probe(k, hold=0):
    code, body, latency = k.get(TRACE, hold)
    if code == 429:
        raise Limited("egress service rate-limited")
    if code != 200:
        raise Problem(f"probe HTTP {code}")
    text = body.decode()
    result = (
        json.loads(text)
        if text.startswith("{")
        else dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
    )
    ip = ipaddress.ip_address(result["ip"])
    return {
        "address": str(ip),
        "version": ip.version,
        "exit": tag(str(ip)),
        "ms": latency,
        "country": country(result.get("loc") or result.get("country")),
    }


def country(value):
    return value if isinstance(value, str) and re.fullmatch("[A-Z]{2}", value) else None


def geography(k, observed):
    code, body, _ = k.get(GEO)
    if code == 429:
        raise Limited("geolocation service rate-limited")
    if code != 200:
        raise Problem("geolocation unavailable")
    data = json.loads(body)
    address = str(ipaddress.ip_address(data["ip"]))
    if tag(address) != observed["exit"]:
        raise Problem("geolocation and egress probes observed different IPs")
    cc = country(data.get("country"))
    if observed.get("country") and cc and cc != observed["country"]:
        raise Problem("conflicting country estimates")
    asn = re.match(r"^AS[0-9]{1,10}\b", str(data.get("org", "")))
    return {
        "timezone": data.get("timezone") if valid_zone(data.get("timezone")) else None,
        "country": cc,
        "asn": asn.group() if asn else None,
    }


def single_zone(cc, table=Path("/usr/share/zoneinfo/zone.tab")):
    """Use the local IANA country table only if it has exactly one zone."""
    if not country(cc):
        return None
    try:
        lines = table.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    matches = [line.split("\t") for line in lines if line.startswith(cc + "\t")]
    if len(matches) == 1 and len(matches[0]) >= 3 and valid_zone(matches[0][2]):
        return matches[0][2]
    return None


def plan_geo(kernel, observed, tz, system):
    try:
        return geography(kernel, observed)
    except Limited:
        zone = tz or single_zone(observed.get("country"))
        if system or not zone:
            raise Problem(
                "IPinfo HTTP 429; wait before system changes, or specify --tz for a process-only plan"
            ) from None
        return {
            "timezone": zone,
            "country": observed.get("country"),
            "source": ("explicit --tz" if tz else "zone.tab") + " (IPinfo HTTP 429)",
            "geo_retry_after": int(time.time()) + 900,
        }
    except Problem as exc:
        if (
            str(exc)
            in (
                "conflicting country estimates",
                "geolocation and egress probes observed different IPs",
            )
            or not tz
            or system
        ):
            raise
        return {}
    except NETWORK_ERRORS as exc:
        if not tz or system:
            raise Problem(
                f"geolocation failed ({classify(exc)}); review --tz or rescan"
            ) from None
        return {}


def classify(exc):
    if isinstance(exc, Limited):
        return "rate_limited"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "certificate_error"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, Problem):
        return str(exc)
    return "connection_or_response_error"


def sample(binary, node, hold=0):
    row = {"id": node.id, "at": int(time.time()), "hold": hold}
    try:
        with Kernel(binary, node) as k:
            observed = exit_probe(k, hold)
            observed.pop("address")
            return {**row, **observed, "ok": True}
    except NETWORK_ERRORS as exc:
        return {**row, "ok": False, "error": classify(exc)}


def remember(store, profile, observed):
    """Count at most one routine observation per hour unless the exit changed."""
    now = int(time.time())
    rows = [r for r in store.get("history", []) if now - 30 * DAY <= r["at"] <= now]
    prev = next((r for r in reversed(rows) if r["id"] == profile["node"]), None)
    if prev and prev.get("exit") == observed["exit"] and now - prev["at"] < 3600:
        return
    rows.append(
        {
            "id": profile["node"],
            "ok": True,
            "at": now,
            "hold": 0,
            **{name: observed[name] for name in ("ms", "exit", "country", "version")},
        }
    )
    store.save("history", rows)


def check_exit(store, node, expected, observed):
    """Keep evidence from rejected previews without retaining the raw address."""
    if observed["exit"] == expected:
        return
    remember(store, {"node": node}, observed)
    plan = store.get("plan") or {}
    if plan.get("profile", {}).get("node") == node:
        store.remove("plan")
    raise Problem(
        "exit changed since measurement or preview; nothing applied. Run rank --fixed and preview another node"
    )


def summary(rows):
    good = [r for r in rows if r["ok"]]
    if not good:
        return {"attempts": len(rows), "successful": 0}
    latencies = sorted(x["ms"] for x in good)
    n = len(good)
    typical = (
        statistics.median(latencies) if n < 20 else latencies[math.ceil(0.95 * n) - 1]
    )
    held = [r for r in rows if r["hold"] > 0]
    # A failed sustained probe affects both availability and the hold metric.
    dominant, count = Counter(r["exit"] for r in good).most_common(1)[0]
    days = len({datetime.fromtimestamp(r["at"], timezone.utc).date() for r in good})
    span = good[-1]["at"] - good[0]["at"]
    mature = days >= 5 and span >= 6 * DAY and n >= 20 and len(held) >= 3
    score = 40 * n / len(rows) + 30 * count / n + 10 * min(1, 300 / max(1, typical))
    if held:
        score += 20 * sum(r["ok"] for r in held) / len(held)
    else:
        score = score / 0.8
    return {
        "attempts": len(rows),
        "successful": n,
        "days": days,
        "unique_exits": len({s["exit"] for s in good}),
        "main_exit": dominant,
        "main_exit_fraction": round(count / n, 3),
        "hold_samples": len(held),
        "hold_success": sum(r["ok"] for r in held),
        ("p95_ms" if n >= 20 else "median_ms"): typical,
        "score": round(score, 2),
        "evidence": "historical" if mature else "provisional",
    }


def rank(history, ids, *, fixed=False, preferred=None, now=None, days=7):
    now = int(time.time()) if now is None else now
    ordered = sorted(
        (
            r
            for r in history
            if now - days * DAY <= r["at"] <= now and r.get("error") != "rate_limited"
        ),
        key=lambda r: r["at"],
    )
    candidates = []
    excluded = []
    for ident in sorted(set(ids)):
        rows = [r for r in ordered if r["id"] == ident]
        stats = summary(rows)
        reason = None
        if not rows or not rows[-1]["ok"]:
            reason = rows[-1]["error"] if rows else "no current observations"
        elif fixed and stats["unique_exits"] > 1:
            reason = "exit rotated"
        elif rows[-1]["at"] < now - DAY:
            reason = "rescan required"
        elif stats["successful"] * 2 < len(rows):
            reason = "low availability"
        elif stats["hold_samples"] and not stats["hold_success"]:
            reason = "no successful held connection"
        if reason:
            excluded.append({"id": ident, "reason": reason, **stats})
            continue
        candidates.append(
            {
                "id": ident,
                "exit": rows[-1]["exit"],
                "country": rows[-1]["country"],
                "last_seen": rows[-1]["at"],
                **stats,
            }
        )
    candidates.sort(
        key=lambda c: (
            c["evidence"] == "historical",
            bool(c["hold_samples"]),
            c["score"],
            c["id"] == preferred,
            c["successful"],
        ),
        reverse=True,
    )
    if preferred and candidates:
        top = candidates[0]
        old = next((c for c in candidates if c["id"] == preferred), None)
        if (
            old
            and old["evidence"] == top["evidence"]
            and old["score"] >= top["score"] - 2
            and (bool(old["hold_samples"]) == bool(top["hold_samples"]))
        ):
            candidates.remove(old)
            candidates.insert(0, old)
    backup = next(
        (c for c in candidates[1:] if c["exit"] != candidates[0]["exit"]), None
    )
    if not backup and len(candidates) > 1:
        backup = candidates[1]
    return {
        "window_days": days,
        "primary": candidates[0]["id"] if candidates else None,
        "backup": backup["id"] if backup else None,
        "backup_shares_exit": backup["exit"] == candidates[0]["exit"]
        if backup
        else None,
        "ranked": candidates,
        "excluded": excluded,
    }


def scan(
    inv,
    binary,
    store,
    *,
    rounds=1,
    deep=3,
    hold=3,
    interval=1,
    fixed=False,
    progress=None,
):
    history = store.get("history", [])
    history = [r for r in history if time.time() - 30 * DAY <= r["at"] <= time.time()]
    active = store.get("active") or {}
    results = {
        n.id: {"id": n.id, "status": "unmeasured", "reason": n.issue or "not started"}
        for n in inv.nodes
    }
    last_start = None
    limited = False

    def once(node, duration):
        nonlocal last_start, limited
        if last_start is not None:
            time.sleep(max(0, interval - (time.monotonic() - last_start)))
        last_start = time.monotonic()
        row = sample(binary, node, duration)
        if row.get("error") == "rate_limited":
            limited = True
            if results[node.id]["status"] == "unmeasured":
                results[node.id]["reason"] = "probe rate-limited"
            return
        history.append(row)
        store.save("history", history)
        results[node.id] = {
            "id": node.id,
            "status": "ok" if row["ok"] else "failed",
            **row,
        }
        if progress:
            progress(row)

    def ranking():
        return rank(
            history,
            [i for i, r in results.items() if r["status"] != "unmeasured"],
            fixed=fixed,
            preferred=active.get("node"),
        )

    for _ in range(rounds):
        for node in inv.nodes:
            if not node.issue and not limited:
                once(node, 0)
    for pick in ranking()["ranked"][:deep]:
        if not limited:
            once(inv.find(pick["id"]), hold)
    counts = Counter(r["status"] for r in results.values())
    unread = inv.report()["unread_sources"]
    return {
        "total": len(inv.nodes),
        "attempted": counts["ok"] + counts["failed"],
        "successful": counts["ok"],
        "failed": counts["failed"],
        "unmeasured": counts["unmeasured"],
        "unread_sources": unread,
        "complete": not (counts["unmeasured"] or unread or limited),
        "rate_limited": limited,
        "results": list(results.values()),
        **ranking(),
    }
