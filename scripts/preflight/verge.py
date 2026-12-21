"""Read downloaded Clash Verge profiles without loading or modifying the GUI."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .state import Problem

SUPPORT = "Library/Application Support"
BUNDLE = "io.github.clash-verge-rev.clash-verge-rev"
TYPES = {
    "ss",
    "ssr",
    "vmess",
    "vless",
    "socks5",
    "http",
    "trojan",
    "hysteria",
    "hysteria2",
    "tuic",
    "anytls",
    "snell",
    "mieru",
    "wireguard",
    "ssh",
    "sudoku",
    "trusttunnel",
    "masque",
    "naive",
    "shadowtls",
    "juicity",
}
NOTICE = re.compile(
    r"剩余流量|过期时间|到期时间|距离下次|套餐到期|官网地址|订阅更新|流量重置|expire[sd]?\s*[:：]",
    re.I,
)
# Only a node definition crosses into a new kernel. Never load rules, hooks,
# paths, external controllers, or scripts from the subscription.
UNSAFE = {
    "dialer-proxy",
    "interface-name",
    "routing-mark",
    "private-key-path",
    "certificate",
    "ca",
    "ca-str",
    "plugin-path",
    "script",
    "path-file",
    "rules",
    "external-controller",
    "ip-routing",
    "proxy-providers",
    "listeners",
    "tun",
}


def core_path(explicit=None):
    choices = (
        [explicit]
        if explicit
        else [
            "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo",
            str(
                Path.home() / "Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"
            ),
            shutil.which("mihomo"),
        ]
    )
    for c in choices:
        if c and Path(c).is_file():
            return str(Path(c).resolve())
    raise Problem("Mihomo missing; specify a trusted binary with --core")


def root_path():
    return Path.home() / SUPPORT / BUNDLE


def read_yaml(path):
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise Problem("cache missing or larger than 32 MiB")
    try:
        data = yaml.safe_load(path.read_bytes())
    except (ValueError, OSError, yaml.YAMLError, RecursionError):
        raise Problem("invalid local YAML") from None
    if not isinstance(data, dict):
        raise Problem("expected a YAML mapping")
    return data


def inside(root, path):
    candidate = (root / path).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise Problem("cache path outside Clash directory")
    return candidate


def opaque(*fields):
    return hashlib.sha256(
        json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]


def label(name):
    if re.search(
        r"://|@|[?&=]|[a-zA-Z0-9_-]{26,}|(?:\d{1,3}\.){3}\d{1,3}|[a-fA-F0-9]*:[a-fA-F0-9:]+:",
        name,
    ):
        return "[hidden]"
    return "".join(c for c in name if c.isprintable())[:60]


@dataclass
class Node:
    id: str
    source: str
    number: int
    name: str = field(repr=False)
    raw: dict = field(repr=False)
    issue: str = ""

    def public(self, names=False):
        item = {
            "id": self.id,
            "source": self.source,
            "number": self.number,
            "type": self.raw.get("type")
            if self.raw.get("type") in TYPES
            else "unsupported",
        }
        if self.issue:
            item["reason"] = self.issue
        if names:
            item["label"] = label(self.name)
        return item

    def pinned(self):
        if self.issue:
            raise Problem("unsupported node")
        return {**self.raw, "name": "PIN"}


def safe_tree(obj, depth=0, seen=None):
    if depth > 12:
        return False
    if seen is None:
        seen = set()
    if isinstance(obj, (dict, list)):
        if id(obj) in seen:
            return False
        seen.add(id(obj))
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str) or k.lower() in UNSAFE or k.endswith("-file"):
                return False
            if k == "plugin" and v not in (
                "obfs",
                "v2ray-plugin",
                "shadow-tls",
                "restls",
            ):
                return False
            if k == "private-key" and (
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9+/]{43}=", v)
            ):
                return False
            if not safe_tree(v, depth + 1, seen):
                return False
        return True
    if isinstance(obj, list):
        return all(safe_tree(v, depth + 1, seen) for v in obj)
    return obj is None or isinstance(obj, (str, int, float, bool))


@dataclass
class Inventory:
    nodes: list[Node] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    skipped: int = 0

    def add(self, source, items):
        if not isinstance(items, list):
            raise Problem("invalid proxies list")

        # Sort only indistinguishable endpoint duplicates by their private
        # in-memory content. No credentials or credential digests enter IDs.
        def identity(raw):
            return opaque(
                source,
                str(raw.get("name", "")),
                str(raw.get("type", "")).lower(),
                str(raw.get("server", "")),
                str(raw.get("port", "")),
            )

        slots = {}
        for index, raw in enumerate(items, 1):
            if isinstance(raw, dict):
                slots.setdefault(identity(raw), []).append(index)
        ranks = {}
        for indexes in slots.values():
            if len(indexes) > 1:

                def order(index):
                    entry = items[index - 1]
                    return json.dumps(entry, sort_keys=True) if safe_tree(entry) else ""

                for num, index in enumerate(sorted(indexes, key=order), 1):
                    ranks[index] = num
        for index, raw in enumerate(items, 1):
            if not isinstance(raw, dict):
                raw = {}
            name = str(raw.get("name", ""))
            typ = str(raw.get("type", "")).lower()
            if typ in {
                "direct",
                "reject",
                "reject-drop",
                "dns",
                "pass",
                "selector",
                "select",
                "url-test",
                "fallback",
                "load-balance",
                "relay",
            } or NOTICE.search(name):
                self.skipped += 1
                continue
            key = identity(raw)
            issue = ""
            if typ not in TYPES:
                issue = "unsupported protocol"
            elif not safe_tree(raw) or typ == "ssh":
                issue = "chained, file-based or unsafe node"
            elif (
                not isinstance(raw.get("server"), str)
                or not raw["server"].strip()
                or any(ch.isspace() for ch in raw["server"])
                or not re.fullmatch(r"[0-9]{1,5}", str(raw.get("port", "")))
                or not 1 <= int(raw["port"]) <= 65535
            ):
                issue = "invalid server or port"
            elif raw.get("skip-cert-verify"):
                issue = "proxy TLS verification disabled"
            self.nodes.append(
                Node(
                    opaque(key, ranks.get(index, 1)),
                    source,
                    index,
                    name,
                    {**raw, "type": typ},
                    issue,
                )
            )

    def load(self, base, uid, active, loader):
        sid = opaque(uid)
        start = len(self.nodes)
        gaps = []
        try:
            doc = loader()
            self.add(sid, doc.get("proxies", []))
            providers = doc.get("proxy-providers", {})
            if not isinstance(providers, dict):
                raise Problem("invalid providers")
            for prov, entry in providers.items():
                group = opaque(uid, str(prov))
                try:
                    if not isinstance(entry, dict):
                        raise Problem("invalid provider")
                    if entry.get("override"):
                        raise Problem(
                            "provider overrides require an exported resolved profile"
                        )
                    if entry.get("type") == "inline":
                        parts = entry.get("payload")
                    elif entry.get("path"):
                        parts = read_yaml(inside(base, str(entry["path"]))).get(
                            "proxies"
                        )
                    else:
                        raise Problem(
                            "no readable provider cache; refresh or export in Verge"
                        )
                    self.add(group, parts)
                except (Problem, OSError) as exc:
                    gaps.append(
                        {
                            "provider": group,
                            "reason": str(exc)
                            if isinstance(exc, Problem)
                            else "cache unavailable",
                        }
                    )
            if len(self.nodes) == start and not gaps:
                gaps.append({"reason": "no testable entries in cache"})
        except (Problem, OSError) as exc:
            gaps.append(
                {
                    "reason": str(exc)
                    if isinstance(exc, Problem)
                    else "cache unavailable"
                }
            )
        self.sources.append(
            {
                "id": sid,
                "active": active,
                "nodes": len(self.nodes) - start,
                "groups": sorted({n.source for n in self.nodes[start:]}),
                "gaps": gaps,
            }
        )

    def report(self, names=False):
        return {
            "sources": self.sources,
            "testable_count": sum(not n.issue for n in self.nodes),
            "unread_sources": sum(bool(s["gaps"]) for s in self.sources),
            "count": len(self.nodes),
            "excluded": self.skipped,
            "nodes": [n.public(names) for n in self.nodes],
        }

    def find(self, ident):
        matches = [n for n in self.nodes if n.id == ident]
        if len(matches) != 1 or matches[0].issue:
            raise Problem("node unavailable or ambiguous; rescan")
        return matches[0]


def discover(root, profiles=()):
    inv = Inventory()
    if profiles:
        for path in dict.fromkeys(Path(p).expanduser().resolve() for p in profiles):
            inv.load(path.parent, str(path), None, lambda: read_yaml(path))
    else:
        catalog = read_yaml(root / "profiles.yaml")
        entries = catalog.get("items") or []
        if not isinstance(entries, list):
            raise Problem("invalid Clash Verge index")
        for i, item in enumerate(entries):
            if not isinstance(item, dict) or item.get("type") not in (
                "remote",
                "local",
            ):
                continue
            uid = str(item.get("uid") or item.get("file") or i)
            filename = str(item.get("file") or f"{uid}.yaml")
            inv.load(
                root,
                uid,
                uid == catalog.get("current"),
                lambda: read_yaml(inside(root / "profiles", filename)),
            )
    if not inv.sources:
        raise Problem(
            "no downloaded subscriptions; provide --profile for each exported YAML"
        )
    return inv
