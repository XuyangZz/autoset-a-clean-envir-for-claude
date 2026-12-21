"""Real macOS settings for persistent use or one Switcher + Claude session."""

from __future__ import annotations

import os
import platform
import sys
import time

from . import desktop_runtime as rt
from . import local_time, login_agent, macos, measure, switcher, verge
from .state import Problem, Store


def conflicts():
    warnings = []
    if local_time.loaded():
        warnings.append(
            "检测到 Switcher 的 local.tz-watchdog，退出后它仍可能重设时区。若需保留日常时区，见 references/desktop.md 的本地时区设置。"
        )
    if rt.automatic_zone():
        warnings.append("macOS 自动时区已启用，可能重设时区。")
    return warnings


def status(store):
    state = (store.get("desktop") if store else None) or {}
    beat = store.get("heartbeat") if store else None
    if beat:
        beat["stale"] = time.time() - beat["at"] > login_agent.INTERVAL * 2
    return {
        "mode": state.get("mode", "off"),
        "phase": state.get("phase"),
        "target": state.get("desired"),
        "local_time": store.get("local-time") if store else None,
        "login_agent": login_agent.loaded(),
        "heartbeat": beat,
        "warnings": conflicts(),
    }


def port_for(root):
    data = verge.read_yaml(root.expanduser() / "clash-verge.yaml")
    port = data.get("mixed-port") or data.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise Problem("enable a local HTTP or mixed port in Clash Verge Rev")
    return port


def profile_for(store, script, port, opening):
    if opening or script.exists():
        target = switcher.targets(script)
        source = "Claude Switcher"
    else:
        active = store.get("active")
        if (
            not active
            or not measure.country(active.get("country"))
            or not measure.valid_zone(active.get("timezone"))
        ):
            raise Problem("install Switcher or first apply a verified CLI profile")
        target = {k: active[k] for k in ("exit", "country", "timezone")}
        target["region"] = macos.locale_choice("auto", target["country"]).split(".")[0]
        source = "applied CLI profile"
    observed = rt.route(port)
    if (
        target["country"] != observed["country"]
        or target.get("exit", observed["exit"]) != observed["exit"]
    ):
        raise Problem(
            "live Clash route differs from target; review Verge and the target profile"
        )
    return {**target, **observed, "source": source}


def terminal(result):
    """Keep Finder output compact. Programmatic callers get JSON instead."""
    if "audit" in result:
        report = result["audit"]
        print("\nClaude Switcher · 启动检查")
        if report.get("recheck") == "asn_unavailable":
            print("首次未获取到 ASN，已重新检查全部 14 项。以下为复查结果。")
        for check in report["checks"]:
            marker = "✓" if check["accepted"] else "✗"
            reason = {
                "asn_unavailable": "（未取得运营商信息，请检查 IPinfo 连接）",
                "provider_unrecognized": "（Switcher 未识别该运营商）",
            }.get(check.get("reason"), "")
            print(f" {marker}  {check['name']}   {check['status']}{reason}")
        if not report["ready"]:
            print("已阻止启动，请检查 " + "、".join(report["blocked_by"]))
        else:
            print("检查通过，正在复核出口并打开切换器…")
    elif "restored" in result:
        print(
            "已退出桌面模式。"
            + (
                "已恢复 " + "、".join(result["restored"])
                if result["restored"]
                else "无需更改设置。"
            )
        )
        if result["external_edits_preserved"]:
            print(
                "保留了你另外修改的设置 "
                + "、".join(result["external_edits_preserved"])
            )
    elif "enabled" in result:
        print(
            "常驻模式已启用。使用 Claude.command 启动，使用 Restore.command 关闭并恢复。"
        )
    elif "phase" in result:
        mode = {"off": "未启用", "session": "临时", "global": "常驻"}[result["mode"]]
        print("桌面模式  " + mode)
        if result.get("target"):
            print("目标时区  " + result["target"]["timezone"])
        if result.get("local_time"):
            print("日常时区  " + result["local_time"]["zone"])
        if result["mode"] == "global":
            print(
                "登录任务  "
                + ("已加载" if result["login_agent"] else "未加载，请重新启用常驻模式")
            )
        if result.get("heartbeat"):
            beat = result["heartbeat"]
            print(
                "最近复查  " + beat["status"] + ("（已超时）" if beat["stale"] else "")
            )
        if result["phase"] in ("applying", "restoring") or result["mode"] == "session":
            print("若上次会话已中断，请在退出两个应用后使用 Restore.command 恢复。")
        for warning in result["warnings"]:
            print(warning)
    elif "local_time" in result:
        print("日常时区设置已更新。可通过 Status.command 查看。")
    else:
        print("未启用桌面模式，无需恢复。")
    sys.stdout.flush()


def approve(args, emit, plan):
    if args.yes:
        for warning in plan.get("warnings", []):
            print(warning, file=sys.stderr)
        return True
    if args.confirm:
        print("请核对本次操作", file=sys.stderr)
        for item in plan.get("warnings", []):
            print(item, file=sys.stderr)
        print(f"模式 {plan['mode']}  操作 {plan['action']}", file=sys.stderr)
        for key, new in plan["changes"].items():
            print(f"  {key}   {plan['current'][key]} → {new}", file=sys.stderr)
        if plan.get("install_login_agent"):
            print(
                "将安装用户登录任务，每 5 分钟复查。直到主动关闭才恢复原设置。",
                file=sys.stderr,
            )
        if plan.get("open"):
            print(
                "将执行 Switcher 的联网检查，含 STUN 和直连 IP 检查。仅 ASN 缺失时最多复查一次。通过后打开。",
                file=sys.stderr,
            )
            if plan["mode"] == "session":
                print(
                    "本次会临时影响整台 Mac。请保留此窗口，退出两个应用后自动恢复。",
                    file=sys.stderr,
                )
        print("按回车继续，输入其他内容取消。", file=sys.stderr, flush=True)
        if not sys.stdin.isatty() or sys.stdin.readline() != "\n":
            raise Problem("cancelled before changes")
        return True
    emit({"preview": True, **plan})
    return False


def restoration(state, current):
    changes = {}
    untouched = []
    for key, wanted in state["desired"].items():
        previous = state["before"][key]
        if current[key] == previous:
            continue
        if current[key] != wanted:
            untouched.append(key)
        else:
            changes[key] = previous
    return changes, untouched


def restore(store, state):
    state["phase"] = "restoring"
    store.save("desktop", state)
    if state["mode"] == "global":
        login_agent.uninstall(store.root)
    changes, skipped = restoration(state, rt.snapshot())
    rt.write(changes, interactive=True)
    store.remove("heartbeat")
    store.remove("desktop")
    return {
        "restored": list(changes),
        "external_edits_preserved": skipped,
        "mode": "off",
    }


def disable(args, store, state, emit):
    if not state:
        emit({"mode": "off", "changed": False})
        return 0
    if (
        state["mode"] == "global"
        and state["phase"] == "active"
        and args.action == "recover"
    ):
        raise Problem("global mode is active; use desktop off")
    switcher.require_closed()
    current = rt.snapshot()
    changes, skipped = restoration(state, current)
    preview = {
        "mode": state["mode"],
        "action": args.action,
        "current": current,
        "changes": changes,
        "external_edits_preserved": skipped,
        "warnings": conflicts(),
    }
    if approve(args, emit, preview):
        switcher.require_closed()
        emit(restore(store, state))
    return 0


def configure(args, store, state, emit):
    opening = args.action in ("open", "session")
    if state and (state["mode"] != "global" or state["phase"] != "active"):
        raise Problem(
            "interrupted desktop operation; close both apps and use desktop recover"
        )
    if args.action == "session" and state:
        raise Problem(
            "global mode already enabled; use desktop open or desktop off first"
        )
    mode = "global" if state or not opening else "session"
    switcher.require_closed()
    app = switcher.app_path(args.app) if opening else None
    script = switcher.installed_script()
    if mode == "global":
        login_agent.check_available(store.root)
    port = port_for(args.root)
    profile = profile_for(store, script, port, opening)
    target = rt.desired(profile)
    if state and (
        state["profile"]["exit"] != profile["exit"]
        or state["desired"] != target
        or state["profile"]["country"] != profile["country"]
    ):
        raise Problem(
            "global target changed; review and turn global mode off before re-enrolling"
        )
    current = rt.snapshot()
    changes = rt.delta(current, target)
    if "timezone" in changes and rt.automatic_zone():
        raise Problem(
            "review automatic time zone in macOS Date & Time first; leave clock sync enabled"
        )
    install = mode == "global" and (
        not opening or not login_agent.loaded() or not login_agent.belongs(store.root)
    )
    plan = {
        "action": args.action,
        "mode": mode,
        "open": opening,
        "profile": profile,
        "current": current,
        "changes": changes,
        "warnings": conflicts(),
        "install_login_agent": install,
    }
    if not approve(args, emit, plan):
        return 0
    switcher.require_closed()
    if rt.snapshot() != current:
        raise Problem("settings changed during preview; retry")
    rt.verify_route(port, profile)
    journal = {
        "before": state["before"] if state else current,
        "mode": mode,
        "phase": "applying",
        "profile": profile,
        "port": port,
        "desired": target,
    }
    # Never replace the original backup during a repair.
    if not state:
        store.save("desktop", journal)
    rollback = not state
    dispatched = False
    try:
        rt.write(changes, interactive=True)
        if rt.snapshot() != target:
            raise Problem("settings verification failed")
        rt.verify_route(port, profile)
        if install:
            login_agent.install(store.root)
        journal["phase"] = "active"
        store.save("desktop", journal)
        if mode == "global":
            rollback = False
            store.save(
                "heartbeat",
                {"at": int(time.time()), "status": "verified in foreground"},
            )
        if not opening:
            emit({"mode": mode, "enabled": True, "target": target, "login_agent": True})
            return 0
        report = switcher.audit(script, profile, args.allow_warnings)
        emit({"mode": mode, "audit": report})
        if not report["ready"]:
            return 1
        switcher.require_closed()
        if rt.snapshot() != target:
            raise Problem("settings drifted during checks; no launch")
        rt.verify_route(port, profile)
        dispatched = True
        switcher.open_app(app)
        if mode == "session":
            print(
                "请保留此窗口。退出 Claude 和切换器后将自动恢复。",
                file=sys.stderr,
                flush=True,
            )
            switcher.wait_for_exit()
            dispatched = False
        return 0
    finally:
        if rollback:
            if dispatched and any(switcher.running()):
                print(
                    "应用仍在运行。退出后请执行 desktop recover --yes 恢复。",
                    file=sys.stderr,
                )
            else:
                emit(restore(store, journal))


def run(args, emit):
    if platform.system() != "Darwin" or os.geteuid() == 0:
        raise Problem("desktop requires a normal macOS login; do not run under sudo")
    root = args.state.expanduser().absolute()
    if args.confirm:
        emit = terminal
    if args.action != "local-time" and (args.pause_tz_watchdog or args.tz):
        raise Problem("--pause-tz-watchdog and --tz require desktop local-time")
    if args.action == "status":
        emit(status(Store(root) if root.exists() else None))
        return 0
    store = Store(root)
    with store.lock():
        if args.action in ("local-time", "undo-local-time"):
            return local_time.run(args, store, emit, approve)
        state = store.get("desktop")
        if args.action in ("off", "recover"):
            return disable(args, store, state, emit)
        if store.get("local-time", {}).get("phase") == "applying":
            raise Problem("interrupted local-time setup; run desktop undo-local-time")
        if store.get("pending"):
            raise Problem("unfinished CLI transaction; run restore first")
        return configure(args, store, state, emit)
