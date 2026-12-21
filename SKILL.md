---
name: autoset-a-clean-envir-for-claude
description: >-
  Align a new remote Linux SSH server's environment (fail-closed reverse proxy tunnel,
  timezone, POSIX locale, and clean official Anthropic settings) with the local workstation
  before connecting via Claude Desktop or Claude Code Remote SSH. Use when the user asks to
  prepare a new SSH server for Claude Remote SSH, sync remote timezone/locale/proxy with
  the local Mac/Linux host, fix remote ECONNREFUSED on a reverse tunnel, or audit local-vs-remote
  Claude environment parity (配置新服务器环境、Remote SSH 预配置、对齐本机与远端 Claude 环境).
---

# Autoset a Clean Environment for Claude Remote SSH

Pre-configures and verifies a remote Linux SSH host so that Claude Desktop / Claude Code Remote SSH sessions share the **exact same egress IP, timezone, locale, and official Anthropic endpoint** as the local workstation—failing closed (`ECONNREFUSED`) if the reverse tunnel drops instead of leaking the server's direct network.

## Why This Workflow Exists

Claude Desktop's Remote SSH feature launches `/usr/bin/ssh` with `-o ClearAllForwardings=yes`, stripping any `RemoteForward` from `~/.ssh/config`, and spawns a remote `ccd-cli` process directly on the Linux server. Without pre-provisioning:
1. Remote `ccd-cli` inherits the server's own `/etc/localtime` and `LANG` (often mismatching the local machine).
2. `RemoteForward` requires a separate keepalive `ssh -N` tunnel; pinning `HTTP_PROXY`/`HTTPS_PROXY` to `127.0.0.1:<remote_port>` guarantees fail-closed behavior if the tunnel drops.
3. Ubuntu/Debian's `~/.bashrc` exits early for non-interactive shells, so exports must live in `~/.claude/settings.json` (`env`) and **above** the interactive guard in `~/.bashrc`.

## Prerequisites

- Local machine has a working proxy/TUN setup and passwordless SSH key access (`ssh <host>`) to the target Linux server.
- Helper script: [`./scripts/remote_env_sync.py`](./scripts/remote_env_sync.py) (zero external dependencies; run with `uv run python` or `python3`).

## Workflow

Run every step using `SCRIPT="<skill_dir>/scripts/remote_env_sync.py"` (prefer `uv run python "$SCRIPT"`, falling back to `python3 "$SCRIPT"`). Never print raw tokens, API keys, or private credentials.

### 1. Capture Local Baseline (Read-Only)

Collect local timezone, normalized POSIX locale, local proxy port, `~/.claude/settings.json` hygiene, and egress IP/ASN:

```bash
uv run python "$SCRIPT" baseline --probe-egress --output /tmp/claude-local-baseline.json
```

- Check stdout for any local hygiene issues (e.g., non-official `ANTHROPIC_BASE_URL` in local `~/.claude/settings.json`) and surface them before proceeding.
- Confirm the target SSH `<host>` alias (and `--hostname`/`--user` if it is not yet in `~/.ssh/config`) with the user.

### 2. Configure Local `~/.ssh/config` Reverse Forward

Preview first with `--dry-run`, then apply:

```bash
uv run python "$SCRIPT" configure-ssh --host <host> --dry-run
uv run python "$SCRIPT" configure-ssh --host <host>
```

- Adds `RemoteForward <10000+local_port> 127.0.0.1:<local_port>`, `ServerAliveInterval 30`, `ServerAliveCountMax 4`, and `SetEnv` while backing up `~/.ssh/config` (`0600`).
- If the `<host>` block does not exist yet, pass `--hostname <ip_or_domain> --user <user> [--identity ~/.ssh/id_ed25519]`.

### 3. Provision Remote Linux Host (User-Scoped First)

Preview remote changes, then apply:

```bash
uv run python "$SCRIPT" provision-remote --host <host> --dry-run
uv run python "$SCRIPT" provision-remote --host <host> --output /tmp/claude-remote-provision.json
```

This writes **strictly user-scoped** settings (zero `sudo`, safe on shared GPU servers):
- Remote `~/.claude/settings.json` (`0600`): pins `HTTP_PROXY`/`HTTPS_PROXY` to `http://127.0.0.1:<remote_port>`, sets `TZ`, `LANG`, and official `ANTHROPIC_BASE_URL=https://api.anthropic.com` (backing up any prior file).
- Remote `~/.profile` and top of `~/.bashrc` (placed **above** Ubuntu's `case $- in *i*) ... return;; esac` guard).

**Optional system-level `/etc/localtime` sync**:
- If `provision-remote` reports `remote system_tz != local_tz`, ask the user explicitly whether this is a dedicated server where they have `sudo` and want `/etc/localtime` updated too.
- Only after explicit user confirmation, re-run with `--sync-system-tz` (if passwordless `sudo` is unavailable, print the manual `sudo timedatectl set-timezone <tz>` command for the user).

### 4. Start Reverse Tunnel (Manual Default, Opt-In Daemon)

Show the manual keepalive command first:

```bash
uv run python "$SCRIPT" tunnel --host <host> --action print
```

- Default: let the user run `ssh -N -o ExitOnForwardFailure=yes <host>` in a terminal tab.
- **Only if the user asks for an always-on background tunnel**, install a user-level daemon (no root required):
  - macOS: `uv run python "$SCRIPT" tunnel --host <host> --action install-launchd`
  - Linux: `uv run python "$SCRIPT" tunnel --host <host> --action install-systemd`

### 5. Pre-Flight & Post-Connect Parity Verification

Once the reverse tunnel is open, run the side-by-side audit before opening Claude Desktop Remote SSH:

```bash
uv run python "$SCRIPT" verify --host <host> --baseline /tmp/claude-local-baseline.json --output /tmp/claude-remote-verify.json
```

All required checks must report `PASS`:
- `reverse_tunnel_listening`: `127.0.0.1:<remote_port>` open on remote
- `timezone_parity`: effective remote TZ matches local IANA timezone
- `egress_ip_parity`: remote egress IP via tunnel equals local egress IP
- `remote_claude_settings_fail_closed`: remote `~/.claude/settings.json` clean and pinned to `127.0.0.1:<remote_port>`
- `anthropic_reachability_via_tunnel`: both `claude.ai` and `api.anthropic.com` reachable via tunnel
- `live_ccd_cli_environ`: if a remote `ccd-cli` process is already running, its `/proc/<pid>/environ` matches target proxy and TZ (otherwise prompt the user to restart the Remote SSH session so the stale process reloads env)

## Utility Subcommands

| Subcommand | Purpose | Mutates State? |
| :--- | :--- | :---: |
| `baseline` | Read local TZ, locale, proxy port, settings hygiene, optional `--probe-egress` | Read-only (writes `--output` JSON) |
| `configure-ssh` | Idempotently patch `~/.ssh/config` with `RemoteForward` + `SetEnv` (auto-backup) | Local `~/.ssh/config` (supports `--dry-run`) |
| `provision-remote` | Configure remote `~/.claude/settings.json`, `~/.profile`, `~/.bashrc` (+ opt-in `--sync-system-tz`) | Remote user files (supports `--dry-run`) |
| `tunnel` | Print `ssh -N` command or opt-in `install-launchd` / `install-systemd` | Opt-in user LaunchAgent/systemd |
| `verify` | Compare local baseline vs remote live state + `/proc/<pid>/environ` | Read-only (writes `--output` JSON) |

## Rate Limiting

External HTTP probes (`challenges.cloudflare.com/cdn-cgi/trace`, `ipinfo.io`, `claude.ai`, `api.anthropic.com`) are paced at `<= 1 req/s` using `time.monotonic()`, with exponential backoff on 5xx and explicit `RateLimitError` on HTTP 429.

## Common Mistakes

1. **Relying on Claude Desktop to open `RemoteForward`**: Claude Desktop invokes `ssh -o ClearAllForwardings=yes`, so `127.0.0.1:<remote_port>` will return `ECONNREFUSED` unless a separate `ssh -N` tunnel (or launchd/systemd tunnel) is running.
2. **Putting `export TZ` at the bottom of Ubuntu `~/.bashrc`**: Non-interactive SSH shells return early on `case $- in *i*)`, silently leaving `ccd-cli` on the server's default timezone. Always configure `~/.claude/settings.json` (`env`) and place shell exports above the guard.
3. **Forgetting to restart an already-running remote `ccd-cli`**: Updating configs does not mutate the environment of an already-spawned `ccd-cli` process. Re-run `verify` after reconnecting to confirm `live_ccd_cli_environ: PASS`.
