"""Private per-user state. Never store subscriptions or proxy credentials."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


class Problem(Exception):
    """A diagnostic that can be shown without leaking private input."""


def atomic(path: Path, data):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            tmp = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


class Store:
    def __init__(self, root: Path):
        self.root = root.expanduser()
        if self.root.is_symlink():
            raise Problem("state path is a symlink")
        self.root.mkdir(mode=0o700, exist_ok=True, parents=True)
        st = self.root.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Problem("use a private state directory (owner only, mode 0700)")

    @contextmanager
    def lock(self):
        with (self.root / ".lock").open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Problem(
                    "another operation is active; stop the managed session first"
                ) from None
            yield

    def get(self, name, default=None):
        path = self.root / (name + ".json")
        if path.is_symlink():
            raise Problem("symlink in state directory")
        if not path.exists():
            return default
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(obj, dict) or obj.get("schema") != 1 or "data" not in obj:
                raise ValueError
            return obj["data"]
        except (ValueError, OSError, TypeError):
            raise Problem(
                f"cannot read {name} state; inspect your local backups"
            ) from None

    def save(self, name, value):
        atomic(self.root / (name + ".json"), {"schema": 1, "data": value})

    def remove(self, name):
        (self.root / (name + ".json")).unlink(missing_ok=True)
