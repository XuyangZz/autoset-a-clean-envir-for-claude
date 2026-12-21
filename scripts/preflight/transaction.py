"""A journal covers the process profile and each acknowledged macOS change."""

from __future__ import annotations

import secrets
import time

from . import macos
from .state import Problem


def prepare(
    store,
    observed,
    geo,
    node,
    *,
    tz=None,
    locale=None,
    system_timezone=False,
    system_region=False,
    ipv6_off=None,
    strict=False,
):
    if store.get("pending"):
        raise Problem("unfinished transaction; run restore first")
    target = tz or geo.get("timezone")
    if not macos.valid_zone(target):
        raise Problem("timezone unknown; specify --tz with a valid IANA name")
    region = geo.get("country") or observed.get("country")
    profile = {
        "node": node.id,
        "exit": observed["exit"],
        "country": region,
        "timezone": target,
        "locale": macos.locale_choice(locale, region),
        "strict": strict,
        "ipv6_off": ipv6_off,
        "asn": geo.get("asn"),
    }
    if geo.get("source"):
        profile["timezone_source"] = geo["source"]
        profile["geo_retry_after"] = geo["geo_retry_after"]
    changes = macos.system_changes(
        target, region, system_timezone, system_region, ipv6_off
    )
    profile["system"] = {x["key"]: x["after"] for x in changes}
    if system_timezone:
        profile["system"]["timezone"] = target
    if system_region:
        profile["system"].setdefault("region", macos.get_setting("region"))
    if ipv6_off:
        profile["system"]["ipv6:" + ipv6_off] = "Off"
    plan = {
        "id": secrets.token_hex(8),
        "at": int(time.time()),
        "before": store.get("active"),
        "profile": profile,
        "changes": changes,
        "scope": "managed Claude child only, except explicit system changes",
        "previous_process": {
            "tz": macos.local_zone(),
            "language": macos.language_default(),
        },
        "automatic_clock": "preserved",
        "proxy": "authenticated isolated HTTP CONNECT",
        "recovery": "restore --yes (last transaction)",
    }
    store.save("plan", plan)
    return plan


def undo(store, journal):
    # Never undo a user's intervening manual edit.
    if store.get("active") not in (journal["before"], journal["profile"]):
        raise Problem("managed profile changed externally; recovery stopped")
    for item in reversed(journal["touched"]):
        value = macos.get_setting(item["key"])
        if value not in (item["before"], item["after"]):
            raise Problem(
                "system setting changed externally; compare with restore preview"
            )
    for item in reversed(journal["touched"]):
        if macos.get_setting(item["key"]) == item["after"]:
            macos.write_setting(item["key"], item["before"])
    store.save("active", journal["before"])
    stack = store.get("backups", [])
    if stack and stack[-1]["id"] == journal["id"]:
        store.save("backups", stack[:-1])
    store.remove("pending")
    store.remove("plan")


def restore(store, commit=False, system=False):
    stack = store.get("backups", [])
    journal = store.get("pending") or (stack[-1] if stack else None)
    if not journal:
        raise Problem("nothing to restore")
    if not commit:
        return {"preview": True, "transaction": journal}
    if journal["touched"] and not system:
        raise Problem("system recovery requires --allow-system")
    store.save("pending", journal)
    undo(store, journal)
    return {"restored": journal["id"], "profile": store.get("active")}


def load_plan(store, ident, system):
    plan = store.get("plan")
    if store.get("pending"):
        raise Problem("unfinished transaction; run restore first")
    if not plan or plan["id"] != ident or not 0 <= time.time() - plan["at"] <= 900:
        raise Problem("missing, changed or expired plan; run plan again")
    if plan["changes"] and not system:
        raise Problem("system changes require --allow-system")
    if store.get("active") != plan["before"]:
        raise Problem("active profile changed; replan")
    return plan


def apply(store, plan, verify):
    journal = {**plan, "touched": []}
    store.save("pending", journal)
    try:
        for item in plan["changes"]:
            if macos.get_setting(item["key"]) != item["before"]:
                raise Problem("system changed after preview; replan")
            journal["touched"].append(item)
            store.save("pending", journal)
            macos.write_setting(item["key"], item["after"])
        result = verify()
        if not result["ready"]:
            undo(store, journal)
            return {"applied": False, "rolled_back": True, "audit": result}
        if plan["profile"] != plan["before"] or journal["touched"]:
            store.save("active", plan["profile"])
            store.save("backups", store.get("backups", []) + [journal])
        store.remove("pending")
        store.remove("plan")
        return {"applied": True, "audit": result}
    except BaseException:
        if store.get("pending"):
            undo(store, journal)
        raise
