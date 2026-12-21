"""Foreground lifecycle only. No launch agents, global process scans or silent failover."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time

from . import macos, measure
from .state import Problem


def inspect_guard(store):
    beat = store.get("guard")
    if not beat:
        return {"running": False}
    age = int(time.time() - beat["at"])
    return {**beat, "running": 0 <= age <= beat["ttl"], "age": age}


def beat(store, profile, interval, healthy):
    record = {
        "at": int(time.time()),
        "ttl": interval + 20,
        "node": profile["node"],
        "healthy": healthy,
    }
    store.save("guard", record)
    return record


def supervise(
    k, store, profile, interval, *, child=None, stop_on_loss=False, once=False
):
    failed = False
    try:
        while child is None or child.poll() is None:
            try:
                observed = measure.exit_probe(k)
                measure.remember(store, profile, observed)
                healthy = k.pinned() and observed["exit"] == profile["exit"]
            except measure.NETWORK_ERRORS:
                healthy = False
            record = beat(store, profile, interval, healthy)
            if not healthy:
                print(
                    "Managed route unavailable or changed. No automatic failover.",
                    file=sys.stderr,
                )
                failed = True
                if child and stop_on_loss:
                    child.terminate()
                    return 1
            if once:
                return int(not record["healthy"])
            if child is None:
                time.sleep(interval)
            else:
                try:
                    child.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    pass
        return child.returncode or int(failed)
    finally:
        store.remove("guard")


def launch(k, store, profile, args, watch, interval, stop_on_loss):
    binary = shutil.which("claude")
    if not binary:
        raise Problem("Claude Code missing from PATH")
    # Do not run a user-chosen shell or forward arbitrary commands.
    proc = subprocess.Popen([binary, *args], env=macos.environment(k, profile))
    try:
        if watch:
            return supervise(
                k, store, profile, interval, child=proc, stop_on_loss=stop_on_loss
            )
        return proc.wait()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
