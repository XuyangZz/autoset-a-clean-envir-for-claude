#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML>=6.0.2,<7"]
# ///
"""Local Claude Code preflight for macOS & Clash Verge Rev."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .preflight import desktop, doctor, macos, measure, session, transaction, verge
    from .preflight.kernel import Kernel
    from .preflight.state import Problem, Store
else:
    from preflight import desktop, doctor, macos, measure, session, transaction, verge
    from preflight.kernel import Kernel
    from preflight.state import Problem, Store


def parser():
    main = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    main.add_argument(
        "--root", type=Path, default=verge.root_path(), help="Clash Verge data folder"
    )
    main.add_argument(
        "--profile",
        type=Path,
        action="append",
        help="exported YAML (repeat for each file; replaces discovery)",
    )
    main.add_argument("--core", help="absolute path to trusted Mihomo binary")
    main.add_argument(
        "--state",
        type=Path,
        default=Path.home() / verge.SUPPORT / "ClaudeLocalPreflight",
    )
    cmds = main.add_subparsers(dest="cmd", required=True)

    def command(name, description):
        return cmds.add_parser(
            name, help=description, description=description, allow_abbrev=False
        )

    discover = command("discover", "List cached subscriptions and test budget offline")
    discover.add_argument(
        "--names",
        action="store_true",
        help="show untrusted local labels, not for sharing",
    )
    scan = command(
        "scan", "Probe every cached node independently through its own temporary core"
    )
    scan.add_argument("--rounds", type=int, default=1)
    scan.add_argument(
        "--deep",
        type=int,
        default=3,
        help="top K candidates to test with a held TLS connection",
    )
    scan.add_argument(
        "--hold", type=int, default=3, help="seconds to keep TLS idle before GET"
    )
    scan.add_argument(
        "--interval",
        type=float,
        default=1,
        help="minimum seconds between probe starts (>=1)",
    )
    rank = command("rank", "Compare recent measurements without contacting proxy nodes")
    history = command("history", "Read 7/30 day history, with opaque exit IDs")
    for p in (rank, scan):
        p.add_argument(
            "--fixed", action="store_true", help="exclude observed rotating exits"
        )
    for p in (rank, history):
        p.add_argument("--days", type=int, choices=(7, 30), default=7)
    for sub in (discover, scan, rank):
        sub.add_argument(
            "--summary",
            action="store_true",
            help="compact report with counts and top 5 recommendations",
        )
    plan = command(
        "plan", "Verify a recommendation and preview its managed environment"
    )
    plan.add_argument("--node", help="ID from rank; otherwise use primary")
    plan.add_argument("--fixed", action="store_true")
    plan.add_argument("--tz", help="override IANA timezone if geolocation is ambiguous")
    plan.add_argument(
        "--locale", help="auto or an installed locale such as en_US.UTF-8"
    )
    plan.add_argument("--system-timezone", action="store_true")
    plan.add_argument("--system-region", action="store_true")
    plan.add_argument(
        "--ipv6-off", metavar="SERVICE", help="specific network service, e.g. Wi-Fi"
    )
    apply = command(
        "apply", "Apply a fresh plan, independently verify, and roll back on failure"
    )
    apply.add_argument("id", help="15-minute plan ID")
    restore = command("restore", "Preview recovery; use --yes to execute")
    for p in (apply, restore):
        p.add_argument("--yes", action="store_true", required=p is apply)
        p.add_argument("--allow-system", action="store_true")
    audit = command("doctor", "Run all 14 checks on the selected or planned route")
    audit.add_argument(
        "--show-ip",
        action="store_true",
        help="private terminal only: display the current probe IP",
    )
    audit.add_argument(
        "--planned", action="store_true", help="check planned profile before applying"
    )
    guard = command(
        "guard", "Watch selected route in foreground, without starting Claude"
    )
    guard.add_argument("--once", action="store_true")
    command("status", "Show managed profile and watchdog heartbeat offline")
    command("clear-history", "Delete local measurements only").add_argument(
        "--yes", action="store_true", required=True
    )
    launch = command(
        "launch", "Verify then start Claude Code in the managed environment"
    )
    launch.add_argument(
        "--watch", action="store_true", help="monitor throughout session"
    )
    launch.add_argument(
        "--stop-on-loss",
        action="store_true",
        help="terminate managed child if monitoring fails",
    )
    launch.add_argument("args", nargs=argparse.REMAINDER)
    for p in (guard, launch):
        p.add_argument(
            "--interval", type=int, default=120, help="poll interval in seconds (>=30)"
        )
    for p in (audit, apply, launch):
        p.add_argument(
            "--webrtc",
            action="store_true",
            help="open browser and test external STUN, discloses IP",
        )
        p.add_argument(
            "--require-tun", action="store_true", help="require an observable TUN route"
        )
    for p in (plan, audit, launch):
        p.add_argument(
            "--strict",
            action="store_true",
            help="block on warnings and unknown evidence too",
        )
    desk = command("desktop", "Real macOS settings and Claude Switcher launch gate")
    desk.add_argument(
        "action",
        choices=(
            "global",
            "open",
            "session",
            "off",
            "recover",
            "status",
            "local-time",
            "undo-local-time",
        ),
        help="global installs or repairs a login agent, open uses the active mode (temporary by default), off restores the original settings",
    )
    desk.add_argument("--app", type=Path, help="explicit path to Claude Switcher.app")
    desk.add_argument(
        "--tz", help="local-time only: your normal IANA time zone, e.g. Asia/Tokyo"
    )
    desk.add_argument(
        "--pause-tz-watchdog",
        action="store_true",
        help="local-time only: separately authorize pausing Switcher's system time zone setter until undo-local-time",
    )
    flags = desk.add_mutually_exclusive_group()
    flags.add_argument(
        "--yes",
        action="store_true",
        help="commit changes and any requested launch (default is preview)",
    )
    flags.add_argument(
        "--confirm", action="store_true", help="confirm the preview interactively"
    )
    desk.add_argument(
        "--allow-warnings",
        action="store_true",
        help="also accept Switcher warnings for IP consistency and ASN only",
    )
    return main


def emit(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


def progress(row):
    print(row["id"], "OK" if row["ok"] else row["error"], file=sys.stderr, flush=True)


def compact(result):
    from collections import Counter

    out = {
        k: v
        for k, v in result.items()
        if k not in ("nodes", "results", "ranked", "excluded") or isinstance(v, int)
    }
    if "ranked" in result:
        out["ranked"] = result["ranked"][:5]
        out["exclusion_counts"] = dict(Counter(x["reason"] for x in result["excluded"]))
    if "nodes" in result:
        out["skip_counts"] = dict(
            Counter(n["reason"] for n in result["nodes"] if n.get("reason"))
        )
    return out


def run(args):
    if args.cmd == "desktop":
        return desktop.run(args, emit)
    if args.cmd == "discover":
        inv = verge.discover(args.root.expanduser(), args.profile)
        try:
            core = verge.core_path(args.core)
            version = macos.read(core, "-v").split(" with ")[0][:60]
        except Problem:
            version = None
        listing = inv.report(args.names)
        count = listing["testable_count"]
        if args.summary:
            listing = compact(listing)
        emit(
            {
                **listing,
                "core": version,
                "machine": macos.observe(),
                "default_scan": {
                    "max_requests": count + min(3, count),
                    "min_seconds": max(0, count - 1),
                    "endpoint": measure.TRACE,
                    "payload_limit_per_response": 65536,
                },
            }
        )
        return (
            0
            if count
            and version
            and not listing["unread_sources"]
            and count == len(inv.nodes)
            else 3
        )
    if args.cmd == "status" and not args.state.expanduser().exists():
        emit({"profile": None, "pending_recovery": False, "guard": {"running": False}})
        return 0
    store = Store(args.state)
    if args.cmd == "status":
        emit(
            {
                "profile": store.get("active"),
                "pending_recovery": bool(store.get("pending")),
                "guard": session.inspect_guard(store),
            }
        )
        return 0
    with store.lock():
        if args.cmd in ("restore", "apply") and store.get("desktop"):
            raise Problem(
                "exit desktop mode with desktop off before changing CLI settings"
            )
        if args.cmd == "restore":
            emit(transaction.restore(store, args.yes, args.allow_system))
            return 0
        if args.cmd == "clear-history":
            store.remove("history")
            store.remove("plan")
            emit({"cleared": "history"})
            return 0
        if args.cmd == "history":
            data = [
                r
                for r in store.get("history", [])
                if r["at"] >= time.time() - args.days * measure.DAY
            ]
            emit({"measurements": data})
            return 0
        if store.get("pending"):
            raise Problem("unfinished system change; run restore first")
        inv = verge.discover(args.root.expanduser(), args.profile)
        active = store.get("active")
        if args.cmd == "rank":
            ranking = measure.rank(
                store.get("history", []),
                [n.id for n in inv.nodes if not n.issue],
                preferred=(active or {}).get("node"),
                days=args.days,
                fixed=args.fixed,
            )
            emit(compact(ranking) if args.summary else ranking)
            return 0 if ranking["primary"] else 3
        binary = verge.core_path(args.core)
        if args.cmd == "scan":
            if not (
                1 <= args.rounds <= 5
                and 0 <= args.deep <= 50
                and 1 <= args.hold <= 60
                and 1 <= args.interval <= 300
            ):
                raise Problem(
                    "expected rounds 1..5, deep 0..50, hold 1..60, interval 1..300"
                )
            result = measure.scan(
                inv,
                binary,
                store,
                rounds=args.rounds,
                deep=args.deep,
                hold=args.hold,
                interval=args.interval,
                fixed=args.fixed,
                progress=progress,
            )
            emit(compact(result) if args.summary else result)
            return 0 if result["primary"] and result["complete"] else 3
        if args.cmd == "plan":
            history = store.get("history", [])
            ranking = measure.rank(
                history,
                [n.id for n in inv.nodes if not n.issue],
                preferred=(active or {}).get("node"),
                fixed=args.fixed,
            )
            ident = args.node or ranking["primary"]
            pick = next((p for p in ranking["ranked"] if p["id"] == ident), None)
            if not pick:
                raise Problem("no eligible recent measurement; run scan")
            node = inv.find(ident)
            with Kernel(binary, node) as k:
                result = measure.exit_probe(k)
                if result["exit"] != pick["exit"]:
                    raise Problem("exit changed since measurement; rescan")
                try:
                    geo = measure.geography(k, result)
                except measure.NETWORK_ERRORS:
                    if not args.tz or args.system_region:
                        raise Problem(
                            "no consistent geo evidence; review --tz or rescan"
                        ) from None
                    geo = {}
                emit(
                    transaction.prepare(
                        store,
                        result,
                        geo,
                        node,
                        tz=args.tz,
                        locale=args.locale,
                        system_timezone=args.system_timezone,
                        system_region=args.system_region,
                        ipv6_off=args.ipv6_off,
                        strict=args.strict,
                    )
                )
                return 0
        plan = None
        if args.cmd == "apply":
            plan = transaction.load_plan(store, args.id, args.allow_system)
        elif args.cmd == "doctor" and args.planned:
            plan = store.get("plan")
            if not plan:
                raise Problem("run plan first")
        profile = plan["profile"] if plan else active
        if not profile:
            raise Problem("no managed profile; run scan, plan and apply first")
        if args.cmd in ("guard", "launch") and args.interval < 30:
            raise Problem("monitor interval must be at least 30 seconds")
        if args.cmd == "launch" and args.stop_on_loss and not args.watch:
            raise Problem("--stop-on-loss requires --watch")
        with Kernel(binary, inv.find(profile["node"])) as k:
            if args.cmd == "guard":
                return session.supervise(
                    k, store, profile, args.interval, once=args.once
                )
            watch = args.cmd == "launch" and args.watch

            def verify(heartbeat=None):
                return doctor.check(
                    k,
                    profile,
                    baseline=active,
                    strict=getattr(args, "strict", False),
                    webrtc=args.webrtc,
                    require_tun=args.require_tun,
                    guard=heartbeat,
                    show_ip=getattr(args, "show_ip", False),
                    history=store.get("history", []),
                )

            if args.cmd == "apply":
                if measure.exit_probe(k)["exit"] != profile["exit"]:
                    raise Problem("exit changed since preview; nothing applied")
                result = transaction.apply(store, plan, verify)
                emit(result)
                return 0 if result["applied"] else 1
            try:
                heartbeat = None
                if watch:
                    # Start foreground monitoring before it can be shown as healthy.
                    heartbeat = session.beat(store, profile, args.interval, k.pinned())
                report = verify(heartbeat)
                if args.cmd == "launch":
                    evidence = report["checks"][2]
                    if evidence["status"] == "PASS":
                        measure.remember(store, profile, evidence["evidence"])
                emit(report)
                if not report["ready"]:
                    return 1
                if args.cmd == "launch":
                    child_args = args.args[1:] if args.args[:1] == ["--"] else args.args
                    return session.launch(
                        k,
                        store,
                        profile,
                        child_args,
                        watch,
                        args.interval,
                        args.stop_on_loss,
                    )
                return 0
            finally:
                if watch:
                    store.remove("guard")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("Interrupted. Check status before retrying.", file=sys.stderr)
        return 130
    except Problem as exc:
        print("Error:", exc, file=sys.stderr)
        return 3
    except (subprocess.SubprocessError, *measure.NETWORK_ERRORS) as exc:
        print("Check failed:", measure.classify(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":

    def stop(*_):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    raise SystemExit(main())
