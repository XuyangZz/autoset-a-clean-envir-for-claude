#!/usr/bin/env python3
"""Zero-dependency CLI to align a remote Linux SSH host with the local host
before connecting via Claude Desktop / Claude Code Remote SSH.

Subcommands:
  baseline          Collect local timezone, locale, proxy port, and optional egress baseline.
  configure-ssh     Idempotently add RemoteForward + SetEnv + ServerAlive to ~/.ssh/config.
  provision-remote  User-scoped remote provisioning (~/.claude/settings.json, ~/.profile, ~/.bashrc)
                    with optional opt-in system timezone sync (--sync-system-tz).
  verify            Run local-vs-remote parity audit (TZ, locale, tunnel, egress IP/ASN, ccd-cli env).
  tunnel            Print or install/uninstall an opt-in launchd (macOS) or systemd (Linux) keepalive tunnel.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MARKER_START = "# >>> autoset-a-clean-envir-for-claude >>>"
MARKER_END = "# <<< autoset-a-clean-envir-for-claude <<<"
OFFICIAL_ANTHROPIC_URL = "https://api.anthropic.com"
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,.local"
COMMON_PROXY_PORTS = (7897, 7890, 10808, 10809, 6152, 20171, 7899, 8080)

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TZ_RE = re.compile(r"^[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*$")
LOCALE_RE = re.compile(r"^[A-Za-z0-9._@-]{2,64}$")
SECRET_KEY_RE = re.compile(r"(token|key|secret|pass|cookie|auth)", re.I)


class RateLimitError(RuntimeError):
    """Raised when an HTTP endpoint responds with HTTP 429."""


class RateLimitedHttp:
    """Minimal stdlib HTTP client with monotonic pacing and 5xx backoff."""

    def __init__(self, proxy_url: str | None = None, min_interval_sec: float = 1.0) -> None:
        self.proxy_url = proxy_url
        self.min_interval_sec = min_interval_sec
        self._last_req = 0.0

    def _opener(self) -> urllib.request.OpenerDirector:
        if self.proxy_url:
            handler = urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
            return urllib.request.build_opener(handler)
        return urllib.request.build_opener()

    def get(self, url: str, timeout: float = 8.0, retries: int = 2) -> tuple[int, str]:
        opener = self._opener()
        for attempt in range(retries + 1):
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_req)
            if wait > 0 and self._last_req > 0:
                time.sleep(wait)
            self._last_req = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": "claude-remote-env-sync/1.0"})
            try:
                with opener.open(req, timeout=timeout) as resp:
                    return resp.status, resp.read(65536).decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read(512).decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                if exc.code == 429:
                    raise RateLimitError(
                        f"HTTP 429 from {url} (rate limit {self.min_interval_sec}s/req): {body[:200]}"
                    ) from exc
                if 500 <= exc.code < 600 and attempt < retries:
                    delay = 1.0 * (2**attempt)
                    print(f"[retry] HTTP {exc.code} from {url}, retrying in {delay:.1f}s...", file=sys.stderr)
                    time.sleep(delay)
                    continue
                return exc.code, body
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < retries:
                    delay = 1.0 * (2**attempt)
                    print(f"[retry] Network error on {url}: {exc}; retrying in {delay:.1f}s...", file=sys.stderr)
                    time.sleep(delay)
                    continue
                raise RuntimeError(f"Request failed for {url}: {exc}") from exc
        raise RuntimeError(f"Exhausted retries for {url}")


def validate_host(host: str) -> str:
    if not HOST_RE.match(host):
        raise ValueError(f"Invalid SSH host alias {host!r}: use letters, digits, '.', '_', '-' only.")
    return host


def validate_tz(tz: str) -> str:
    if not TZ_RE.match(tz) or ".." in tz:
        raise ValueError(f"Invalid IANA timezone {tz!r}.")
    return tz


def validate_locale(locale_str: str) -> str:
    if not LOCALE_RE.match(locale_str):
        raise ValueError(f"Invalid locale {locale_str!r}.")
    return locale_str


def validate_port(port: int, name: str = "port") -> int:
    if not (1024 <= port <= 65535):
        raise ValueError(f"Invalid {name} {port}: expected 1024..65535.")
    return port


def normalize_linux_locale(raw: str | None) -> str:
    """Convert macOS/BCP47 locale tags like 'en-US' or 'en_US' into Linux POSIX UTF-8 format."""
    if not raw:
        return "en_US.UTF-8"
    cleaned = raw.strip().strip('"').strip("'").replace("-", "_")
    if cleaned.upper() in ("C", "POSIX", "C.UTF_8", "C.UTF-8"):
        return "en_US.UTF-8"
    if "." in cleaned:
        lang, enc = cleaned.split(".", 1)
        if enc.upper() in ("UTF8", "UTF-8"):
            return f"{lang}.UTF-8"
        return cleaned
    return f"{cleaned}.UTF-8"


def _run_capture(cmd: list[str], timeout: float = 5.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def detect_local_timezone() -> dict[str, str]:
    localtime_target = ""
    iana = ""
    if os.path.exists("/etc/localtime"):
        localtime_target = os.path.realpath("/etc/localtime")
        marker = "zoneinfo/"
        if marker in localtime_target:
            iana = localtime_target.split(marker, 1)[1]
    tz_env = os.environ.get("TZ", "")
    if tz_env and TZ_RE.match(tz_env):
        effective = tz_env
    else:
        effective = iana
    if not effective:
        node_tz = _run_capture(["node", "-e", "console.log(Intl.DateTimeFormat().resolvedOptions().timeZone)"])
        effective = node_tz or "UTC"
    date_str = _run_capture(["date", "+%Y-%m-%d %H:%M:%S %Z %z"])
    return {
        "iana": effective,
        "localtime": localtime_target,
        "tz_env": tz_env or None,
        "date": date_str,
    }


def detect_local_locale() -> dict[str, Any]:
    apple_locale = ""
    apple_langs = ""
    if platform.system() == "Darwin":
        apple_locale = _run_capture(["defaults", "read", "-g", "AppleLocale"])
        apple_langs = _run_capture(["defaults", "read", "-g", "AppleLanguages"]).replace("\n", " ")
    lang_env = os.environ.get("LANG", "")
    lc_all = os.environ.get("LC_ALL", "")
    raw_primary = apple_locale or lc_all or lang_env or "en_US.UTF-8"
    return {
        "posix_target": normalize_linux_locale(raw_primary),
        "apple_locale": apple_locale or None,
        "apple_languages": apple_langs or None,
        "lang_env": lang_env or None,
    }


def _port_listening(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def detect_local_proxy_port(explicit_port: int | None = None) -> tuple[int | None, str]:
    if explicit_port is not None:
        validate_port(explicit_port, "local_port")
        return explicit_port, "explicit"
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key, "")
        if val:
            parsed = urllib.parse.urlparse(val)
            if parsed.hostname in ("127.0.0.1", "localhost") and parsed.port:
                return parsed.port, f"env:{env_key}"
    if platform.system() == "Darwin":
        scutil = _run_capture(["scutil", "--proxy"])
        if re.search(r"HTTPSEnable\s*:\s*1", scutil) or re.search(r"HTTPEnable\s*:\s*1", scutil):
            m = re.search(r"(?:HTTPSPort|HTTPPort)\s*:\s*(\d+)", scutil)
            if m:
                return int(m.group(1)), "macos:scutil"
    for port in COMMON_PROXY_PORTS:
        if _port_listening(port):
            return port, "probe:localhost"
    return None, "none"


def inspect_claude_settings_hygiene(settings_path: Path) -> dict[str, Any]:
    if not settings_path.is_file():
        return {"exists": False, "clean": True, "issues": [], "env_keys": []}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"exists": True, "clean": False, "issues": [f"invalid_json: {exc}"], "env_keys": []}
    env = data.get("env") if isinstance(data, dict) else None
    env = env if isinstance(env, dict) else {}
    issues: list[str] = []
    base_url = env.get("ANTHROPIC_BASE_URL")
    if base_url and str(base_url).rstrip("/") != OFFICIAL_ANTHROPIC_URL:
        host = urllib.parse.urlparse(str(base_url)).netloc or str(base_url)
        issues.append(f"non_official_base_url:{host}")
    if env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY"):
        issues.append("static_auth_token_or_key_in_settings")
    return {
        "exists": True,
        "clean": len(issues) == 0,
        "issues": issues,
        "env_keys": sorted(env.keys()),
        "base_url": str(base_url) if base_url else None,
        "http_proxy": env.get("HTTPS_PROXY") or env.get("HTTP_PROXY"),
        "tz": env.get("TZ"),
        "lang": env.get("LANG"),
    }


def parse_cf_trace(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def probe_egress(proxy_url: str | None = None) -> dict[str, Any]:
    http = RateLimitedHttp(proxy_url=proxy_url, min_interval_sec=1.0)
    result: dict[str, Any] = {"proxy_used": proxy_url or "system_default"}
    try:
        status, body = http.get("https://challenges.cloudflare.com/cdn-cgi/trace", timeout=8.0)
        trace = parse_cf_trace(body)
        result["trace_status"] = status
        result["ip"] = trace.get("ip")
        result["loc"] = trace.get("loc")
        result["colo"] = trace.get("colo")
        result["warp"] = trace.get("warp")
    except Exception as exc:
        result["trace_error"] = str(exc)

    ip = result.get("ip")
    if ip:
        try:
            status, body = http.get(f"https://ipinfo.io/{ip}/json", timeout=8.0)
            if status == 200:
                info = json.loads(body)
                result["ipinfo"] = {
                    k: info.get(k)
                    for k in ("ip", "hostname", "city", "region", "country", "org", "postal", "timezone")
                }
        except Exception as exc:
            result["ipinfo_error"] = str(exc)

    reach: dict[str, Any] = {}
    for label, url in (("claude_ai", "https://claude.ai/"), ("api_anthropic", f"{OFFICIAL_ANTHROPIC_URL}/")):
        try:
            code, _ = http.get(url, timeout=8.0, retries=1)
            reach[label] = code
        except Exception as exc:
            reach[label] = f"error:{exc}"
    result["reachability"] = reach

    # Best-effort IPv6 leak check via curl -6 (stdlib urllib does not easily force AF_INET6).
    if shutil.which("curl") and not proxy_url:
        try:
            res = subprocess.run(
                ["curl", "-6", "-sS", "--max-time", "4", "https://api6.ipify.org"],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            result["ipv6_egress"] = res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else "blocked/unreachable"
        except Exception:
            result["ipv6_egress"] = "blocked/unreachable"
    return result


def patch_ssh_config_text(
    text: str,
    host: str,
    local_port: int,
    remote_port: int,
    tz: str,
    locale_str: str,
    *,
    hostname: str | None = None,
    user: str | None = None,
    ssh_port: int | None = None,
    identity_file: str | None = None,
    no_proxy: str = DEFAULT_NO_PROXY,
) -> tuple[str, str]:
    """Idempotently update or append a Host block in ~/.ssh/config text.

    Returns (updated_text, action) where action is 'updated' or 'created'.
    """
    validate_host(host)
    validate_port(local_port, "local_port")
    validate_port(remote_port, "remote_port")
    validate_tz(tz)
    validate_locale(locale_str)

    proxy_url = f"http://127.0.0.1:{remote_port}"
    setenv_val = (
        f"http_proxy={proxy_url} https_proxy={proxy_url} "
        f"HTTP_PROXY={proxy_url} HTTPS_PROXY={proxy_url} "
        f"no_proxy={no_proxy} NO_PROXY={no_proxy} "
        f"TZ={tz} LANG={locale_str}"
    )
    managed_lines = [
        ("ServerAliveInterval", "30"),
        ("ServerAliveCountMax", "4"),
        ("RemoteForward", f"{remote_port} 127.0.0.1:{local_port}"),
        ("SetEnv", setenv_val),
    ]
    managed_keys = {k.lower() for k, _ in managed_lines}

    lines = text.splitlines(keepends=True)
    host_header_re = re.compile(r"^\s*Host\s+(.+?)\s*$", re.I)

    block_start: int | None = None
    block_end: int = len(lines)
    for idx, line in enumerate(lines):
        m = host_header_re.match(line)
        if not m:
            continue
        aliases = m.group(1).split()
        if block_start is not None:
            block_end = idx
            break
        if host in aliases:
            if len(aliases) > 1:
                raise ValueError(
                    f"Host line '{line.strip()}' declares multiple aliases; split '{host}' into its own Host block first."
                )
            block_start = idx

    if block_start is None:
        if not hostname:
            raise ValueError(
                f"Host '{host}' not found in ~/.ssh/config. Provide --hostname (and optional --user/--identity) to create it."
            )
        new_block = ["\n" if (lines and not lines[-1].endswith("\n")) else ""]
        if lines and lines[-1].strip():
            new_block.append("\n")
        new_block.append(f"Host {host}\n")
        new_block.append(f"    HostName {hostname}\n")
        if user:
            new_block.append(f"    User {user}\n")
        if ssh_port and ssh_port != 22:
            new_block.append(f"    Port {ssh_port}\n")
        if identity_file:
            new_block.append(f"    IdentityFile {identity_file}\n")
            new_block.append("    IdentitiesOnly yes\n")
        for k, v in managed_lines:
            new_block.append(f"    {k} {v}\n")
        return "".join(lines) + "".join(new_block), "created"

    # Update existing block while preserving unrelated options and comments.
    indent = "    "
    kept: list[str] = [lines[block_start]]
    trailing_blanks: list[str] = []
    for raw in lines[block_start + 1 : block_end]:
        stripped = raw.strip()
        if not stripped:
            trailing_blanks.append(raw)
            continue
        if trailing_blanks:
            kept.extend(trailing_blanks)
            trailing_blanks = []
        if not stripped.startswith("#"):
            m_ind = re.match(r"^(\s+)", raw)
            if m_ind:
                indent = m_ind.group(1)
            key = stripped.split(None, 1)[0].lower()
            if key in managed_keys:
                continue
        kept.append(raw)

    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    for k, v in managed_lines:
        kept.append(f"{indent}{k} {v}\n")
    kept.extend(trailing_blanks)

    updated = lines[:block_start] + kept + lines[block_end:]
    return "".join(updated), "updated"


def inject_shell_rc_block(text: str, block_body: str, before_interactive_guard: bool = False) -> str:
    """Idempotently insert or replace our fenced export block in ~/.profile or ~/.bashrc.

    When before_interactive_guard=True (for ~/.bashrc), places the block BEFORE Ubuntu/Debian's
    `case $- in *i*) ... return;; esac` guard so non-interactive SSH shells inherit TZ/LANG/proxy.
    """
    fenced = f"{MARKER_START}\n{block_body.rstrip()}\n{MARKER_END}\n"
    pattern = re.compile(
        re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END) + r"\n*",
        re.S,
    )
    cleaned = pattern.sub("", text)
    if not cleaned:
        return fenced
    if before_interactive_guard:
        # Place right before interactive guards so non-interactive SSH shells inherit TZ/LANG/proxy.
        guard_re = re.compile(r"^[ \t]*(?:case\s+\$-\s+in|if\s+\[\s*-z\s+\"\$PS1\"|\[\s*-z\s+\"\$PS1\")", re.M)
        m = guard_re.search(cleaned)
        if m:
            pos = m.start()
            prefix = cleaned[:pos].rstrip("\n")
            prefix = (prefix + "\n") if prefix else ""
            return prefix + fenced + "\n" + cleaned[pos:].lstrip("\n")
    return fenced + "\n" + cleaned.lstrip("\n")


def merge_remote_claude_settings(
    existing: dict[str, Any] | None,
    remote_port: int,
    tz: str,
    locale_str: str,
    *,
    no_proxy: str = DEFAULT_NO_PROXY,
    keep_base_url: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Pure merge helper for remote ~/.claude/settings.json. Returns (new_settings, removed_notes)."""
    data = dict(existing) if isinstance(existing, dict) else {}
    env = dict(data.get("env")) if isinstance(data.get("env"), dict) else {}
    removed: list[str] = []

    if not keep_base_url:
        old_url = env.get("ANTHROPIC_BASE_URL")
        if old_url and str(old_url).rstrip("/") != OFFICIAL_ANTHROPIC_URL:
            host = urllib.parse.urlparse(str(old_url)).netloc or "<redacted>"
            removed.append(f"replaced_non_official_ANTHROPIC_BASE_URL:{host}")
        for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
            if k in env:
                env.pop(k)
                removed.append(f"removed_{k}")
        env["ANTHROPIC_BASE_URL"] = OFFICIAL_ANTHROPIC_URL

    proxy_url = f"http://127.0.0.1:{remote_port}"
    env.update(
        {
            "HTTP_PROXY": proxy_url,
            "HTTPS_PROXY": proxy_url,
            "http_proxy": proxy_url,
            "https_proxy": proxy_url,
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
            "TZ": tz,
            "LANG": locale_str,
        }
    )
    data["env"] = env
    return data, removed


def evaluate_parity(local: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
    """Compare local baseline dict against remote verification payload."""
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, local_val: Any, remote_val: Any, note: str = "") -> None:
        checks.append(
            {"check": name, "status": status, "local": local_val, "remote": remote_val, "note": note}
        )

    # 1. Tunnel port listening
    tunnel_up = bool(remote.get("tunnel_listening"))
    rport = remote.get("remote_port")
    add(
        "reverse_tunnel_listening",
        "PASS" if tunnel_up else "FAIL",
        f"127.0.0.1:{local.get('proxy', {}).get('local_port')}",
        f"127.0.0.1:{rport} ({'OPEN' if tunnel_up else 'CLOSED'})",
        "" if tunnel_up else f"Run `ssh -N -o ExitOnForwardFailure=yes <host>` on local machine.",
    )

    # 2. Timezone alignment (accept either remote /etc/localtime or settings/process TZ)
    local_tz = local.get("timezone", {}).get("iana")
    rem_sys_tz = remote.get("timezone", {}).get("iana")
    rem_settings_tz = remote.get("claude_settings", {}).get("tz")
    rem_eff_tz = rem_settings_tz or remote.get("timezone", {}).get("tz_env") or rem_sys_tz
    tz_ok = bool(local_tz and rem_eff_tz == local_tz)
    tz_note = ""
    if tz_ok and rem_sys_tz and rem_sys_tz != local_tz:
        tz_note = f"User-scoped TZ={rem_eff_tz} overrides system {rem_sys_tz} (safe for shared servers)."
    elif not tz_ok:
        tz_note = f"Mismatch: expected {local_tz}, got remote effective TZ={rem_eff_tz} (system={rem_sys_tz})."
    add("timezone_parity", "PASS" if tz_ok else "FAIL", local_tz, rem_eff_tz, tz_note)

    # 3. Locale alignment
    local_loc = local.get("locale", {}).get("posix_target")
    rem_loc = remote.get("claude_settings", {}).get("lang") or remote.get("locale", {}).get("lang_env")
    loc_ok = bool(local_loc and rem_loc and normalize_linux_locale(rem_loc) == normalize_linux_locale(local_loc))
    add(
        "locale_parity",
        "PASS" if loc_ok else "WARN",
        local_loc,
        rem_loc,
        "" if loc_ok else "Remote LANG differs from local normalized POSIX locale.",
    )

    # 4. Egress IP & ASN parity
    loc_egress = local.get("egress") or {}
    rem_egress = remote.get("egress") or {}
    loc_ip = loc_egress.get("ip")
    rem_ip = rem_egress.get("ip")
    if loc_ip and rem_ip:
        ip_ok = loc_ip == rem_ip
        add(
            "egress_ip_parity",
            "PASS" if ip_ok else "FAIL",
            f"{loc_ip} ({loc_egress.get('loc')}/{loc_egress.get('colo')})",
            f"{rem_ip} ({rem_egress.get('loc')}/{rem_egress.get('colo')})",
            "" if ip_ok else "Remote egress IP differs from local egress IP!",
        )
    elif not tunnel_up:
        add("egress_ip_parity", "FAIL", loc_ip, None, "Cannot probe remote egress because reverse tunnel is closed.")
    else:
        add("egress_ip_parity", "WARN", loc_ip, rem_ip, "Egress IP missing from local baseline or remote probe.")

    loc_org = (loc_egress.get("ipinfo") or {}).get("org")
    rem_org = (rem_egress.get("ipinfo") or {}).get("org")
    if loc_org or rem_org:
        add("asn_parity", "PASS" if (loc_org and loc_org == rem_org) else "WARN", loc_org, rem_org)

    # 5. Remote ~/.claude/settings.json fail-closed hygiene
    rem_cfg = remote.get("claude_settings") or {}
    expected_proxy = f"http://127.0.0.1:{rport}"
    cfg_ok = bool(rem_cfg.get("clean")) and rem_cfg.get("http_proxy") == expected_proxy
    add(
        "remote_claude_settings_fail_closed",
        "PASS" if cfg_ok else "FAIL",
        "clean official config",
        f"clean={rem_cfg.get('clean')} proxy={rem_cfg.get('http_proxy')} issues={rem_cfg.get('issues')}",
        "" if cfg_ok else "Run provision-remote so remote ~/.claude/settings.json pins 127.0.0.1:<remote_port>.",
    )

    # 6. Reachability via tunnel
    rem_reach = rem_egress.get("reachability") or {}
    claude_code = rem_reach.get("claude_ai")
    api_code = rem_reach.get("api_anthropic")
    reach_ok = isinstance(claude_code, int) and isinstance(api_code, int)
    add(
        "anthropic_reachability_via_tunnel",
        "PASS" if reach_ok else "FAIL",
        loc_egress.get("reachability"),
        rem_reach,
        "" if reach_ok else "Anthropic endpoints unreachable via remote reverse proxy.",
    )

    # 7. Live remote ccd-cli / claude process /proc/<pid>/environ check (if running)
    live_procs = remote.get("live_ccd_procs") or []
    if live_procs:
        stale = []
        for proc in live_procs:
            penv = proc.get("env") or {}
            p_proxy = penv.get("HTTPS_PROXY") or penv.get("HTTP_PROXY")
            p_tz = penv.get("TZ") or rem_sys_tz
            if p_proxy != expected_proxy or (local_tz and p_tz != local_tz):
                stale.append({"pid": proc.get("pid"), "proxy": p_proxy, "tz": p_tz})
        add(
            "live_ccd_cli_environ",
            "PASS" if not stale else "FAIL",
            f"proxy={expected_proxy}, tz={local_tz}",
            f"{len(live_procs)} running, {len(stale)} stale",
            "" if not stale else f"Restart Claude Desktop Remote SSH session so stale PID(s) reload env: {stale}",
        )
    else:
        add("live_ccd_cli_environ", "PASS", "n/a", "no live ccd-cli running (ready for fresh connect)")

    overall = "FAIL" if any(c["status"] == "FAIL" for c in checks) else (
        "WARN" if any(c["status"] == "WARN" for c in checks) else "PASS"
    )
    return {"overall": overall, "checks": checks}


def _write_json_output(path: str | None, payload: dict[str, Any]) -> Path | None:
    if not path:
        return None
    out_path = Path(path).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path


def _ssh_run_python(host: str, script: str, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    validate_host(host)
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    remote_cmd = f"python3 -c 'import base64,sys; exec(base64.b64decode(sys.argv[1]).decode())' {base64.b64encode(script.encode('utf-8')).decode('ascii')}"
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "--", host, remote_cmd],
        input=encoded,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"SSH command on '{host}' failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    out = proc.stdout.strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Unexpected non-JSON output from remote '{host}': {out[:400]}") from exc


REMOTE_PROVISION_SCRIPT = r'''
import base64, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlparse

cfg = json.loads(base64.b64decode(sys.stdin.read().strip()).decode("utf-8"))
MARKER_START = "# >>> autoset-a-clean-envir-for-claude >>>"
MARKER_END = "# <<< autoset-a-clean-envir-for-claude <<<"
OFFICIAL = "https://api.anthropic.com"

dry_run = bool(cfg["dry_run"])
remote_port = int(cfg["remote_port"])
tz = cfg["tz"]
locale_str = cfg["locale"]
no_proxy = cfg["no_proxy"]
keep_base_url = bool(cfg["keep_base_url"])
sync_system_tz = bool(cfg["sync_system_tz"])
proxy_url = f"http://127.0.0.1:{remote_port}"

home = Path.home()
actions = []
warnings = []

# 1. Merge ~/.claude/settings.json
claude_dir = home / ".claude"
settings_path = claude_dir / "settings.json"
existing = {}
if settings_path.is_file():
    try:
        existing = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception as exc:
        warnings.append(f"existing settings.json unreadable ({exc}); creating clean copy after backup")
        existing = {}

data = dict(existing) if isinstance(existing, dict) else {}
env = dict(data.get("env")) if isinstance(data.get("env"), dict) else {}
removed = []
if not keep_base_url:
    old_url = env.get("ANTHROPIC_BASE_URL")
    if old_url and str(old_url).rstrip("/") != OFFICIAL:
        removed.append(f"replaced_non_official_base_url:{urlparse(str(old_url)).netloc}")
    for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        if k in env:
            env.pop(k)
            removed.append(f"removed_{k}")
    env["ANTHROPIC_BASE_URL"] = OFFICIAL

env.update({
    "HTTP_PROXY": proxy_url,
    "HTTPS_PROXY": proxy_url,
    "http_proxy": proxy_url,
    "https_proxy": proxy_url,
    "NO_PROXY": no_proxy,
    "no_proxy": no_proxy,
    "TZ": tz,
    "LANG": locale_str,
})
data["env"] = env
new_json = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
old_json = settings_path.read_text(encoding="utf-8") if settings_path.is_file() else ""
if new_json != old_json:
    if not dry_run:
        claude_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if settings_path.is_file():
            bak = claude_dir / f"settings.json.bak.{time.strftime('%Y%m%d-%H%M%S')}"
            shutil.copy2(settings_path, bak)
            os.chmod(bak, 0o600)
        tmp = claude_dir / "settings.json.tmp"
        tmp.write_text(new_json, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, settings_path)
    actions.append({"target": "~/.claude/settings.json", "status": "would_update" if dry_run else "updated", "removed": removed})
else:
    actions.append({"target": "~/.claude/settings.json", "status": "unchanged", "removed": removed})

# 2. Inject user-scoped shell env block into ~/.profile and top of ~/.bashrc
shell_block = "\n".join([
    f'export TZ="{tz}"',
    f'export LANG="{locale_str}"',
    f'export HTTP_PROXY="{proxy_url}"',
    f'export HTTPS_PROXY="{proxy_url}"',
    f'export http_proxy="{proxy_url}"',
    f'export https_proxy="{proxy_url}"',
    f'export NO_PROXY="{no_proxy}"',
    f'export no_proxy="{no_proxy}"',
])

def upsert_block(text, body, before_guard):
    fenced = f"{MARKER_START}\n{body}\n{MARKER_END}\n"
    pat = re.compile(re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END) + r"\n*", re.S)
    cleaned = pat.sub("", text)
    if not cleaned:
        return fenced
    if before_guard:
        guard = re.compile(r"^[ \t]*(?:case\s+\$-\s+in|if\s+\[\s*-z\s+\"\$PS1\"|\[\s*-z\s+\"\$PS1\")", re.M)
        m = guard.search(cleaned)
        if m:
            prefix = cleaned[:m.start()].rstrip("\n")
            prefix = (prefix + "\n") if prefix else ""
            return prefix + fenced + "\n" + cleaned[m.start():].lstrip("\n")
    return fenced + "\n" + cleaned.lstrip("\n")

for fname, before_guard in ((".profile", False), (".bashrc", True)):
    fp = home / fname
    old_t = fp.read_text(encoding="utf-8", errors="replace") if fp.is_file() else ""
    new_t = upsert_block(old_t, shell_block, before_guard)
    if new_t != old_t:
        if not dry_run:
            if fp.is_file():
                shutil.copy2(fp, home / f"{fname}.bak.{time.strftime('%Y%m%d-%H%M%S')}")
            fp.write_text(new_t, encoding="utf-8")
        actions.append({"target": f"~/{fname}", "status": "would_update" if dry_run else "updated"})
    else:
        actions.append({"target": f"~/{fname}", "status": "unchanged"})

# 3. Inspect system /etc/localtime and optional opt-in sudo sync
sys_lt = os.path.realpath("/etc/localtime") if os.path.exists("/etc/localtime") else ""
sys_tz = sys_lt.split("zoneinfo/", 1)[1] if "zoneinfo/" in sys_lt else ""
sys_tz_action = {"current_system_tz": sys_tz, "requested": sync_system_tz, "status": "skipped"}
if sync_system_tz:
    if sys_tz == tz:
        sys_tz_action["status"] = "already_matched"
    elif dry_run:
        sys_tz_action["status"] = "would_run_sudo_timedatectl"
    else:
        chk = subprocess.run(["sudo", "-n", "true"], capture_output=True)
        if chk.returncode == 0:
            if shutil.which("timedatectl"):
                r = subprocess.run(["sudo", "-n", "timedatectl", "set-timezone", tz], capture_output=True, text=True)
            else:
                r = subprocess.run(["sudo", "-n", "ln", "-snf", f"/usr/share/zoneinfo/{tz}", "/etc/localtime"], capture_output=True, text=True)
            sys_tz_action["status"] = "updated" if r.returncode == 0 else f"failed:{r.stderr.strip()}"
        else:
            sys_tz_action["status"] = "manual_sudo_required"
            sys_tz_action["manual_command"] = f"sudo timedatectl set-timezone {tz}"
elif sys_tz and sys_tz != tz:
    sys_tz_action["note"] = f"System timezone is {sys_tz}; user-scoped TZ={tz} applied without touching system /etc/localtime."

print(json.dumps({"dry_run": dry_run, "actions": actions, "system_timezone": sys_tz_action, "warnings": warnings}))
'''

REMOTE_VERIFY_SCRIPT = r'''
import base64, glob, json, os, re, socket, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
from urllib.parse import urlparse

cfg = json.loads(base64.b64decode(sys.stdin.read().strip()).decode("utf-8"))
remote_port = int(cfg["remote_port"])
OFFICIAL = "https://api.anthropic.com"

# 1. Timezone & Locale
lt = os.path.realpath("/etc/localtime") if os.path.exists("/etc/localtime") else ""
sys_tz = lt.split("zoneinfo/", 1)[1] if "zoneinfo/" in lt else ""
date_out = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S %Z %z"], capture_output=True, text=True).stdout.strip()
tz_info = {"iana": sys_tz, "localtime": lt, "tz_env": os.environ.get("TZ"), "date": date_out}
loc_info = {"lang_env": os.environ.get("LANG"), "language_env": os.environ.get("LANGUAGE"), "lc_all": os.environ.get("LC_ALL")}

# 2. Tunnel listening check
tunnel_up = False
try:
    with socket.create_connection(("127.0.0.1", remote_port), timeout=1.0):
        tunnel_up = True
except OSError:
    tunnel_up = False

# 3. Egress & Reachability STRICTLY via 127.0.0.1:<remote_port> (never direct)
egress = {"proxy_used": f"http://127.0.0.1:{remote_port}"}
if tunnel_up:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": egress["proxy_used"], "https": egress["proxy_used"]})
    )
    def rget(url, timeout=8.0):
        req = urllib.request.Request(url, headers={"User-Agent": "claude-remote-env-sync/1.0"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read(32768).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, ""
    try:
        st, body = rget("https://challenges.cloudflare.com/cdn-cgi/trace")
        tr = dict(line.split("=", 1) for line in body.splitlines() if "=" in line)
        egress.update({"trace_status": st, "ip": tr.get("ip"), "loc": tr.get("loc"), "colo": tr.get("colo")})
    except Exception as exc:
        egress["trace_error"] = str(exc)
    if egress.get("ip"):
        time.sleep(1.0)
        try:
            st, body = rget(f"https://ipinfo.io/{egress['ip']}/json")
            if st == 200:
                info = json.loads(body)
                egress["ipinfo"] = {k: info.get(k) for k in ("ip", "hostname", "city", "region", "country", "org", "postal", "timezone")}
        except Exception as exc:
            egress["ipinfo_error"] = str(exc)
    reach = {}
    for label, url in (("claude_ai", "https://claude.ai/"), ("api_anthropic", f"{OFFICIAL}/")):
        time.sleep(0.5)
        try:
            st, _ = rget(url)
            reach[label] = st
        except Exception as exc:
            reach[label] = f"error:{exc}"
    egress["reachability"] = reach

# 4. Inspect ~/.claude/settings.json hygiene
sp = Path.home() / ".claude" / "settings.json"
cfg_info = {"exists": sp.is_file(), "clean": True, "issues": [], "env_keys": []}
if sp.is_file():
    try:
        d = json.loads(sp.read_text(encoding="utf-8"))
        env = d.get("env") if isinstance(d, dict) and isinstance(d.get("env"), dict) else {}
        cfg_info["env_keys"] = sorted(env.keys())
        burl = env.get("ANTHROPIC_BASE_URL")
        if burl and str(burl).rstrip("/") != OFFICIAL:
            cfg_info["issues"].append(f"non_official_base_url:{urlparse(str(burl)).netloc}")
        if env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY"):
            cfg_info["issues"].append("static_auth_token_or_key")
        cfg_info["clean"] = len(cfg_info["issues"]) == 0
        cfg_info["base_url"] = burl
        cfg_info["http_proxy"] = env.get("HTTPS_PROXY") or env.get("HTTP_PROXY")
        cfg_info["tz"] = env.get("TZ")
        cfg_info["lang"] = env.get("LANG")
    except Exception as exc:
        cfg_info["clean"] = False
        cfg_info["issues"].append(f"parse_error:{exc}")

# 5. Inspect live ccd-cli / claude process /proc/<pid>/environ (allowlisted keys only!)
ALLOW_KEYS = {"TZ", "LANG", "LANGUAGE", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ANTHROPIC_BASE_URL"}
live_procs = []
for cmd_path in glob.glob("/proc/[0-9]*/cmdline"):
    pid = cmd_path.split("/")[2]
    try:
        cmdline = Path(cmd_path).read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
        if "ccd-cli" not in cmdline and not re.search(r"(^|/)claude( |$)", cmdline):
            continue
        raw_env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\x00")
        penv = {}
        for item in raw_env:
            if b"=" in item:
                k, v = item.decode("utf-8", errors="ignore").split("=", 1)
                if k in ALLOW_KEYS:
                    penv[k] = v
        live_procs.append({"pid": int(pid), "env": penv})
    except OSError:
        continue

print(json.dumps({
    "remote_port": remote_port,
    "tunnel_listening": tunnel_up,
    "timezone": tz_info,
    "locale": loc_info,
    "egress": egress,
    "claude_settings": cfg_info,
    "live_ccd_procs": live_procs,
}))
'''


def cmd_baseline(args: argparse.Namespace) -> int:
    tz = detect_local_timezone()
    loc = detect_local_locale()
    local_port, port_source = detect_local_proxy_port(args.proxy_port)
    claude_cfg = inspect_claude_settings_hygiene(Path.home() / ".claude" / "settings.json")

    egress: dict[str, Any] | None = None
    if args.probe_egress:
        proxy_url = f"http://127.0.0.1:{local_port}" if (args.via_proxy and local_port) else None
        egress = probe_egress(proxy_url=proxy_url)

    payload = {
        "schema_version": 1,
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "platform": platform.system(),
        "timezone": tz,
        "locale": loc,
        "proxy": {"local_port": local_port, "source": port_source},
        "claude_settings": claude_cfg,
        "egress": egress,
    }
    saved = _write_json_output(args.output, payload)
    print(f"Timezone : {tz['iana']} ({tz['date']})")
    print(f"Locale   : {loc['posix_target']} (raw={loc['apple_locale'] or loc['lang_env']})")
    print(f"Proxy    : 127.0.0.1:{local_port} ({port_source})" if local_port else "Proxy    : none detected")
    print(f"Claude   : clean={claude_cfg['clean']} issues={claude_cfg['issues']}")
    if egress:
        ipinfo = egress.get("ipinfo") or {}
        print(
            f"Egress   : {egress.get('ip')} ({egress.get('loc')}/{egress.get('colo')}, "
            f"{ipinfo.get('city')}, {ipinfo.get('org')}, tz={ipinfo.get('timezone')})"
        )
        print(f"Reach    : {egress.get('reachability')} | IPv6={egress.get('ipv6_egress', 'skipped')}")
    if saved:
        print(f"Saved baseline JSON to: {saved}")
    return 0


def cmd_configure_ssh(args: argparse.Namespace) -> int:
    host = validate_host(args.host)
    local_port, source = detect_local_proxy_port(args.local_port)
    if local_port is None:
        print("Error: Could not auto-detect a local proxy port. Pass --local-port <port>.", file=sys.stderr)
        return 1
    remote_port = validate_port(args.remote_port or (10000 + local_port), "remote_port")
    tz = validate_tz(args.tz or detect_local_timezone()["iana"])
    locale_str = validate_locale(args.locale or detect_local_locale()["posix_target"])

    ssh_dir = Path.home() / ".ssh"
    cfg_path = Path(args.ssh_config).expanduser() if args.ssh_config else (ssh_dir / "config")
    old_text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    new_text, action = patch_ssh_config_text(
        old_text,
        host=host,
        local_port=local_port,
        remote_port=remote_port,
        tz=tz,
        locale_str=locale_str,
        hostname=args.hostname,
        user=args.user,
        ssh_port=args.ssh_port,
        identity_file=args.identity,
    )

    if old_text == new_text:
        print(f"No changes needed in {cfg_path} for Host {host} (port {remote_port} -> 127.0.0.1:{local_port}).")
    elif args.dry_run:
        diff = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=str(cfg_path),
            tofile=f"{cfg_path} (planned)",
        )
        print("".join(diff))
        verb = "create" if action == "created" else "update"
        print(f"[dry-run] Would {verb} Host '{host}' in {cfg_path}.")
    else:
        cfg_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cfg_path.is_file():
            bak = cfg_path.with_name(f"{cfg_path.name}.bak.{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(cfg_path, bak)
            os.chmod(bak, 0o600)
        with tempfile.NamedTemporaryFile("w", dir=cfg_path.parent, delete=False, encoding="utf-8") as tf:
            tf.write(new_text)
            tmp_name = tf.name
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, cfg_path)
        print(f"Updated {cfg_path} ({action} Host '{host}'): RemoteForward {remote_port} -> 127.0.0.1:{local_port} ({source})")

    print(f"Start reverse tunnel before Claude Remote SSH:\n  ssh -N -o ExitOnForwardFailure=yes {host}")
    return 0


def cmd_provision_remote(args: argparse.Namespace) -> int:
    host = validate_host(args.host)
    local_port, _ = detect_local_proxy_port(args.local_port)
    if args.remote_port:
        remote_port = validate_port(args.remote_port, "remote_port")
    elif local_port:
        remote_port = validate_port(10000 + local_port, "remote_port")
    else:
        print("Error: Pass --remote-port or ensure local proxy is running.", file=sys.stderr)
        return 1
    tz = validate_tz(args.tz or detect_local_timezone()["iana"])
    locale_str = validate_locale(args.locale or detect_local_locale()["posix_target"])

    payload = {
        "dry_run": args.dry_run,
        "remote_port": remote_port,
        "tz": tz,
        "locale": locale_str,
        "no_proxy": DEFAULT_NO_PROXY,
        "keep_base_url": args.keep_base_url,
        "sync_system_tz": args.sync_system_tz,
    }
    res = _ssh_run_python(host, REMOTE_PROVISION_SCRIPT, payload)
    saved = _write_json_output(args.output, res)
    for act in res.get("actions", []):
        extra = f" ({', '.join(act['removed'])})" if act.get("removed") else ""
        print(f"  [{act['status']}] {act['target']}{extra}")
    stz = res.get("system_timezone") or {}
    print(f"  [system_tz:{stz.get('status')}] remote={stz.get('current_system_tz')} target={tz}")
    if stz.get("manual_command"):
        print(f"  Run manually on {host} if you also want system-wide TZ:\n    {stz['manual_command']}")
    if stz.get("note"):
        print(f"  Note: {stz['note']}")
    if saved:
        print(f"Saved provision report to: {saved}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    host = validate_host(args.host)
    if args.baseline:
        local = json.loads(Path(args.baseline).expanduser().read_text(encoding="utf-8"))
    else:
        local_port, port_source = detect_local_proxy_port(args.local_port)
        proxy_url = f"http://127.0.0.1:{local_port}" if (args.via_proxy and local_port) else None
        local = {
            "timezone": detect_local_timezone(),
            "locale": detect_local_locale(),
            "proxy": {"local_port": local_port, "source": port_source},
            "claude_settings": inspect_claude_settings_hygiene(Path.home() / ".claude" / "settings.json"),
            "egress": probe_egress(proxy_url=proxy_url),
        }

    local_port = args.local_port or (local.get("proxy") or {}).get("local_port")
    if args.remote_port:
        remote_port = validate_port(args.remote_port, "remote_port")
    elif local_port:
        remote_port = validate_port(10000 + int(local_port), "remote_port")
    else:
        print("Error: Specify --remote-port (could not infer from baseline).", file=sys.stderr)
        return 1

    remote = _ssh_run_python(host, REMOTE_VERIFY_SCRIPT, {"remote_port": remote_port}, timeout=45.0)
    parity = evaluate_parity(local, remote)
    report = {"host": host, "local": local, "remote": remote, "parity": parity}
    saved = _write_json_output(args.output, report)

    print(f"=== Parity Audit: local vs {host} -> {parity['overall']} ===")
    for item in parity["checks"]:
        note = f" | {item['note']}" if item.get("note") else ""
        print(f"  [{item['status']:4}] {item['check']}: local={item['local']} vs remote={item['remote']}{note}")
    if saved:
        print(f"Saved verification JSON to: {saved}")
    return 0 if parity["overall"] != "FAIL" else 1


def cmd_tunnel(args: argparse.Namespace) -> int:
    host = validate_host(args.host)
    safe_label = re.sub(r"[^A-Za-z0-9._-]", "_", host)
    ssh_cmd = [
        "/usr/bin/ssh",
        "-N",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
        host,
    ]
    if args.action == "print":
        print(" ".join(ssh_cmd))
        return 0

    if args.action in ("install-launchd", "uninstall-launchd"):
        if platform.system() != "Darwin":
            print("Error: launchd is macOS-only. Use install-systemd on Linux.", file=sys.stderr)
            return 1
        label = f"local.claude-ssh-tunnel.{safe_label}"
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        log_path = Path.home() / "Library" / "Logs" / f"{label}.log"
        uid = os.getuid()
        if args.action == "uninstall-launchd":
            if args.dry_run:
                print(f"[dry-run] Would unload and remove {plist_path}")
                return 0
            subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
            if plist_path.exists():
                plist_path.unlink()
            print(f"Removed launchd tunnel agent: {plist_path}")
            return 0
        plist_data = {
            "Label": label,
            "ProgramArguments": ssh_cmd,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        if args.dry_run:
            print(f"[dry-run] Would write {plist_path} for {label}: {' '.join(ssh_cmd)}")
            return 0
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as fh:
            plistlib.dump(plist_data, fh)
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
        res = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"Wrote {plist_path}, but launchctl bootstrap returned {res.returncode}: {res.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"Installed and loaded launchd keepalive tunnel: {plist_path}")
        return 0

    if args.action in ("install-systemd", "uninstall-systemd"):
        unit_name = f"claude-ssh-tunnel-{safe_label}.service"
        unit_path = Path.home() / ".config" / "systemd" / "user" / unit_name
        if args.action == "uninstall-systemd":
            if args.dry_run:
                print(f"[dry-run] Would disable and remove {unit_path}")
                return 0
            subprocess.run(["systemctl", "--user", "disable", "--now", unit_name], capture_output=True)
            if unit_path.exists():
                unit_path.unlink()
            print(f"Removed systemd user unit: {unit_path}")
            return 0
        unit_text = (
            "[Unit]\n"
            f"Description=Claude Remote SSH reverse proxy tunnel ({host})\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            f"ExecStart={' '.join(ssh_cmd)}\n"
            "Restart=always\n"
            "RestartSec=10\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )
        if args.dry_run:
            print(f"[dry-run] Would write {unit_path}:\n{unit_text}")
            return 0
        unit_path.parent.mkdir(parents=True, exist_ok=True)
        unit_path.write_text(unit_text, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", unit_name], capture_output=True)
        print(f"Installed and enabled systemd user tunnel: {unit_path}")
        return 0

    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Align a remote Linux SSH server with local Claude environment.")
    sub = p.add_subparsers(dest="command", required=True)

    pb = sub.add_parser("baseline", help="Collect local baseline (TZ, locale, proxy port, optional egress).")
    pb.add_argument("--proxy-port", type=int, default=None, help="Override detected local proxy port.")
    pb.add_argument("--probe-egress", action="store_true", help="Probe egress IP, ASN, and Anthropic reachability.")
    pb.add_argument("--via-proxy", action="store_true", help="Route egress probes explicitly via 127.0.0.1:<proxy-port>.")
    pb.add_argument("--output", default=None, help="Write full JSON baseline to file.")
    pb.set_defaults(func=cmd_baseline)

    ps = sub.add_parser("configure-ssh", help="Add/update RemoteForward + SetEnv in local ~/.ssh/config.")
    ps.add_argument("--host", required=True, help="SSH Host alias in ~/.ssh/config.")
    ps.add_argument("--hostname", default=None, help="Server IP/domain (required only when creating a new Host block).")
    ps.add_argument("--user", default=None, help="SSH username (optional when creating a new Host block).")
    ps.add_argument("--ssh-port", type=int, default=22, help="SSH port (default 22).")
    ps.add_argument("--identity", default=None, help="IdentityFile path (optional when creating a new Host block).")
    ps.add_argument("--local-port", type=int, default=None, help="Local proxy port (auto-detected if omitted).")
    ps.add_argument("--remote-port", type=int, default=None, help="Remote reverse-forward port (default: 10000 + local_port).")
    ps.add_argument("--tz", default=None, help="Target IANA timezone (default: local timezone).")
    ps.add_argument("--locale", default=None, help="Target POSIX locale (default: local normalized locale).")
    ps.add_argument("--ssh-config", default=None, help="Custom SSH config path (default: ~/.ssh/config).")
    ps.add_argument("--dry-run", action="store_true", help="Show diff without modifying ~/.ssh/config.")
    ps.set_defaults(func=cmd_configure_ssh)

    pr = sub.add_parser("provision-remote", help="Provision user-scoped Claude env on remote Linux server.")
    pr.add_argument("--host", required=True, help="SSH Host alias.")
    pr.add_argument("--local-port", type=int, default=None, help="Local proxy port (to derive default remote port).")
    pr.add_argument("--remote-port", type=int, default=None, help="Remote reverse-forward port (default: 10000 + local_port).")
    pr.add_argument("--tz", default=None, help="Target IANA timezone (default: local timezone).")
    pr.add_argument("--locale", default=None, help="Target POSIX locale (default: local normalized locale).")
    pr.add_argument("--keep-base-url", action="store_true", help="Do not overwrite an existing non-official ANTHROPIC_BASE_URL.")
    pr.add_argument("--sync-system-tz", action="store_true", help="Opt-in: also align system /etc/localtime via sudo if confirmed by user.")
    pr.add_argument("--dry-run", action="store_true", help="Preview remote changes without writing files.")
    pr.add_argument("--output", default=None, help="Write JSON provision report to file.")
    pr.set_defaults(func=cmd_provision_remote)

    pv = sub.add_parser("verify", help="Run local vs remote parity audit before/after Claude Remote SSH.")
    pv.add_argument("--host", required=True, help="SSH Host alias.")
    pv.add_argument("--baseline", default=None, help="Path to JSON from `baseline --probe-egress --output ...`.")
    pv.add_argument("--local-port", type=int, default=None, help="Local proxy port.")
    pv.add_argument("--remote-port", type=int, default=None, help="Remote reverse-forward port.")
    pv.add_argument("--via-proxy", action="store_true", help="Route local egress probe explicitly via local proxy port.")
    pv.add_argument("--output", default=None, help="Write full JSON parity report to file.")
    pv.set_defaults(func=cmd_verify)

    pt = sub.add_parser("tunnel", help="Print or manage opt-in background keepalive SSH tunnel.")
    pt.add_argument("--host", required=True, help="SSH Host alias.")
    pt.add_argument(
        "--action",
        choices=("print", "install-launchd", "uninstall-launchd", "install-systemd", "uninstall-systemd"),
        default="print",
        help="Tunnel management action (default: print manual command).",
    )
    pt.add_argument("--dry-run", action="store_true", help="Preview daemon installation without writing.")
    pt.set_defaults(func=cmd_tunnel)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, RateLimitError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
