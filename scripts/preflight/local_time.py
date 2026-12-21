"""Optional, separate migration from Switcher's fixed timezone to local time."""

from __future__ import annotations

import plistlib
import re
from pathlib import Path

from . import desktop_runtime as rt
from . import macos, measure, switcher
from .state import Problem

CTL = "/bin/launchctl"
LABEL = "local.tz-watchdog"
SERVICE = "system/" + LABEL
FILE = Path("/Library/LaunchDaemons") / (LABEL + ".plist")
SCRIPT = Path("/Library/Application Support/claude-switcher/tz-watchdog.sh")


def loaded():
    return bool(macos.read(CTL, "print", SERVICE))


def disabled():
    text = macos.read(CTL, "print-disabled", "system")
    if not text or "disabled services" not in text:
        raise Problem("cannot read launchd overrides; no changes")
    return bool(re.search(r'"local\.tz-watchdog"\s*=>\s*(?:disabled|true)', text))


def trusted_job():
    for path in (FILE, SCRIPT, SCRIPT.parent, FILE.parent):
        if (
            path.is_symlink()
            or not path.exists()
            or path.stat().st_uid != 0
            or path.stat().st_mode & 0o022
        ):
            raise Problem("unexpected ownership for the Switcher time zone job")
    try:
        job = plistlib.loads(FILE.read_bytes())
    except (ValueError, plistlib.InvalidFileException):
        raise Problem("cannot verify the Switcher time zone job") from None
    if (
        not isinstance(job, dict)
        or job.get("Label") != LABEL
        or job.get("ProgramArguments") != ["/bin/bash", str(SCRIPT)]
        or "Program" in job
    ):
        raise Problem("unrecognized time zone job; manage it separately")


def watch_commands(pause):
    trusted_job()
    commands = []
    if disabled() != pause:
        commands.append([CTL, "disable" if pause else "enable", SERVICE])
    if loaded() == pause:
        commands.append(
            [CTL, "bootout", SERVICE]
            if pause
            else [CTL, "bootstrap", "system", str(FILE)]
        )
    return commands


def revert(store, record):
    current = rt.setting("timezone")
    actions = []
    if current not in (record["before"], record["zone"]):
        raise Problem(
            "time zone edited separately; compare with desktop status before undo"
        )
    if current != record["before"]:
        actions.append(rt.privileged("timezone", record["before"]))
    if record["paused"]:
        actions += watch_commands(False)
    if actions:
        rt.authorize(actions)
    if record["paused"] and (disabled() or not loaded()):
        raise Problem(
            "could not resume the time zone job; retry desktop undo-local-time"
        )
    if not record["paused"] and rt.setting("timezone") != record["before"]:
        raise Problem(
            "could not restore original time zone; retry desktop undo-local-time"
        )
    store.remove("local-time")


def run(args, store, emit, approve):
    if store.get("desktop") or store.get("pending"):
        raise Problem("restore pending CLI changes and turn desktop mode off first")
    switcher.require_closed()
    record = store.get("local-time")
    current = rt.setting("timezone")
    undo = args.action == "undo-local-time"
    if undo:
        if not record:
            raise Problem("no local-time change to undo")
        zone = record["before"]
        pause = record["paused"]
    else:
        if record:
            raise Problem("run desktop undo-local-time before choosing a new baseline")
        zone = args.tz
        if not measure.valid_zone(zone):
            raise Problem("specify your normal time zone using --tz Area/City")
        if rt.automatic_zone():
            raise Problem("review automatic time zone first; keep clock sync enabled")
        pause = loaded()
        if pause and not args.pause_tz_watchdog:
            raise Problem(
                "Switcher resets time zone hourly; review --pause-tz-watchdog before proceeding"
            )
        if pause:
            trusted_job()
            if disabled():
                raise Problem(
                    "time zone job already has an override; manage it separately"
                )
    warnings = []
    if pause:
        warnings.append(
            "将恢复 Switcher 的系统时区守护任务，该任务可能立即重设时区。"
            if undo
            else "将暂停 Switcher 的系统时区守护任务，影响本机所有用户及以后重启。用 desktop undo-local-time 撤销。"
        )
    plan = {
        "action": args.action,
        "mode": "local-time",
        "current": {"timezone": current},
        "changes": {"timezone": zone},
        "watchdog": ("resume" if undo else "pause") if pause else "unchanged",
        "warnings": warnings,
    }
    if not approve(args, emit, plan):
        return 0
    switcher.require_closed()
    if rt.setting("timezone") != current:
        raise Problem("time zone changed during preview; retry")
    if undo:
        revert(store, record)
        emit({"local_time": "restored", "resumed_watchdog": pause})
        return 0
    if loaded() != pause or (pause and disabled()):
        raise Problem("time zone job changed during preview; retry")
    actions = watch_commands(True) if pause else []
    if zone != current:
        actions.append(rt.privileged("timezone", zone))
    record = {"before": current, "zone": zone, "paused": pause, "phase": "applying"}
    store.save("local-time", record)
    try:
        if actions:
            rt.authorize(actions)
        if rt.setting("timezone") != zone or (pause and (loaded() or not disabled())):
            raise Problem("local-time did not take effect")
        store.save("local-time", {**record, "phase": "active"})
    except BaseException:
        revert(store, record)
        raise
    emit({"local_time": zone, "paused_watchdog": pause})
    return 0
