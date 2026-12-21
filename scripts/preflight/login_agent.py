"""Install a per-user launchd job. No root daemon or shell startup edits."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .state import Problem

LABEL = "local.claude-local-preflight.environment"
INTERVAL = 300
RUNTIME = "login-runtime"
ENTRY = """import sys
from pathlib import Path
base=Path(__file__).resolve().parent
sys.path.insert(0,str(base))
from preflight.desktop_runtime import tick
tick(base.parent)
"""


def path():
    return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def domain():
    return f"gui/{os.getuid()}"


def ctl(*args):
    try:
        return subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, timeout=15
        ).returncode
    except (OSError, subprocess.SubprocessError):
        raise Problem("cannot query launchd; check the current GUI login") from None


def loaded():
    return ctl("print", f"{domain()}/{LABEL}") == 0


def definition(root):
    interpreter = Path(
        getattr(sys, "_base_executable", None) or sys.executable
    ).resolve()
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(interpreter),
            "-I",
            "-B",
            str(root / RUNTIME / "run.py"),
        ],
        "RunAtLoad": True,
        "StartInterval": INTERVAL,
        "ProcessType": "Background",
    }


def belongs(root):
    file = path()
    if file.is_symlink() or not file.is_file():
        return False
    try:
        job = plistlib.loads(file.read_bytes())
        args = job["ProgramArguments"]
        return (
            job["Label"] == LABEL
            and args[1:] == definition(root)["ProgramArguments"][1:]
        )
    except (ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        return False


def check_available(root):
    if (
        path().is_symlink()
        or (path().exists() and not belongs(root))
        or (loaded() and not belongs(root))
    ):
        raise Problem("a different job owns this LaunchAgent; refusing to overwrite it")
    if (root / RUNTIME).is_symlink():
        raise Problem("unexpected runtime symlink")


def install(root):
    check_available(root)
    job = definition(root)
    file = path()
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = root / RUNTIME
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        build = Path(tmp) / RUNTIME
        package = build / "preflight"
        package.mkdir(parents=True, mode=0o700)
        for name in (
            "__init__",
            "state",
            "measure",
            "kernel",
            "macos",
            "desktop_runtime",
        ):
            source = Path(__file__).with_name(name + ".py")
            shutil.copyfile(source, package / source.name)
        (build / "run.py").write_text(ENTRY, encoding="utf-8")
        # Verify the persistent interpreter, even when invoked from an ephemeral venv.
        test = subprocess.run(
            [
                *job["ProgramArguments"][:3],
                "-c",
                "import sys;sys.path.insert(0,'.');from preflight.desktop_runtime import tick",
            ],
            cwd=build,
            capture_output=True,
            timeout=15,
        )
        if test.returncode:
            raise Problem(
                "the persistent Python interpreter cannot import the login agent"
            )
        if loaded() and ctl("bootout", f"{domain()}/{LABEL}"):
            raise Problem("could not replace the running login agent")
        if dest.exists():
            if (
                not (dest / "run.py").is_file()
                or (dest / "run.py").read_text() != ENTRY
            ):
                raise Problem("unrecognized login runtime; refusing to overwrite it")
            dest.rename(Path(tmp) / "old")
        build.rename(dest)
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as stream:
            new = Path(stream.name)
            plistlib.dump(job, stream)
        try:
            new.replace(file)
        finally:
            new.unlink(missing_ok=True)
    if ctl("bootstrap", domain(), str(file)) or not loaded():
        raise Problem(
            "launchd did not load the login agent; review Login Items and permissions"
        )


def uninstall(root):
    file = path()
    if file.exists() or file.is_symlink() or loaded():
        check_available(root)
        if loaded() and ctl("bootout", f"{domain()}/{LABEL}"):
            raise Problem("could not unload this login agent; run desktop recover")
        file.unlink(missing_ok=True)
    dest = root / RUNTIME
    if (
        dest.is_dir()
        and not dest.is_symlink()
        and (dest / "run.py").is_file()
        and (dest / "run.py").read_text() == ENTRY
    ):
        shutil.rmtree(dest)
