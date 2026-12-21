# autoset-a-clean-envir-for-claude

> Pre-configure and verify a new remote Linux SSH server so its **proxy egress IP, timezone, POSIX locale, and Claude Code config** match your local workstation before connecting via **Claude Desktop / Claude Code Remote SSH** — fail-closed by design, zero external dependencies, zero `sudo` required by default.
>
> 在使用 **Claude Desktop / Claude Code Remote SSH** 连接新 Linux 服务器之前，一键自动将远端环境（反向代理隧道、Fail-Closed 锁死、时区、Locale、官方 API 配置）与本机完全对齐并逐项核验的 Agent Skill（零外部依赖、默认纯用户态零 `sudo`、兼容 Antigravity / Gemini CLI / Claude Code / Codex）。

---

## Why / 为什么需要它？

When Claude Desktop connects to a Linux server via **Remote SSH**:
1. It passes **`-o ClearAllForwardings=yes`** to OpenSSH, wiping out `RemoteForward` from your `~/.ssh/config`.
2. It deploys and spawns a remote `ccd-cli` process directly on the Linux host.
3. Without pre-configuration, the remote `ccd-cli` can inherit a mismatched timezone/locale (e.g., server local timezone vs. your proxy region), miss the reverse proxy tunnel (`ECONNREFUSED`), or expose stray third-party `ANTHROPIC_BASE_URL` settings.

```mermaid
flowchart LR
    Local["Local Workstation (Mac/Linux)<br/>TZ + Locale + Local Proxy :7897"]
    Tunnel["Keepalive SSH Reverse Tunnel<br/>ssh -N -o ExitOnForwardFailure=yes host<br/>Remote :17897 -> Local 127.0.0.1:7897"]
    Remote["Remote Linux Server<br/>~/.claude/settings.json (Fail-Closed)<br/>TZ + LANG + HTTPS_PROXY=127.0.0.1:17897"]
    API["Anthropic API<br/>Same Egress IP + Same TZ + Same Locale"]

    Local <--> Tunnel <--> Remote
    Remote -- "Strictly via :17897<br/>(ECONNREFUSED if tunnel drops)" --> Tunnel --> Local --> API
```

---

## Key Features / 核心特性

- **Zero dependencies / 零依赖**：Single Python 3 standard-library CLI (`scripts/remote_env_sync.py`), runs with `uv run python` or `python3`.
- **Fail-Closed by default / 断流零裸连**：Pins remote `~/.claude/settings.json` `HTTP_PROXY`/`HTTPS_PROXY` to `http://127.0.0.1:<remote_port>`. If the SSH tunnel drops, `ccd-cli` fails with `ECONNREFUSED` instead of falling back to the server's direct network.
- **Shared-server friendly / 多人服务器友好**：Modifies only user-scoped files (`~/.claude/settings.json`, `~/.profile`, top of `~/.bashrc` above Ubuntu's non-interactive `return` guard) with automatic timestamped backups and `0600` permissions. System `/etc/localtime` sync is strictly opt-in (`--sync-system-tz`).
- **Live `/proc/<pid>/environ` audit / 运行态进程实检**：`verify` checks not only static files, but also the real environment inherited by any live remote `ccd-cli` process—catching stale sessions immediately.
- **Opt-in tunnel keepalive / 可选后台隧道保活**：Defaults to printing a one-line `ssh -N` command; optionally installs a user-level macOS `launchd` agent or Linux `systemd --user` service.

---

## Install as an Agent Skill / 安装为 Agent Skill

Clone the repo and symlink it into your agent's global skills directory:

```bash
git clone https://github.com/<your-username>/autoset-a-clean-envir-for-claude.git
```

| Agent CLI | Global Skill Path / 全局安装命令 |
| :--- | :--- |
| **Antigravity** | `ln -s "$(pwd)/autoset-a-clean-envir-for-claude" ~/.gemini/config/skills/autoset-a-clean-envir-for-claude` |
| **Gemini CLI** | `ln -s "$(pwd)/autoset-a-clean-envir-for-claude" ~/.gemini/skills/autoset-a-clean-envir-for-claude` |
| **Claude Code** | `ln -s "$(pwd)/autoset-a-clean-envir-for-claude" ~/.claude/skills/autoset-a-clean-envir-for-claude` |
| **Codex** | `ln -s "$(pwd)/autoset-a-clean-envir-for-claude" ~/.agents/skills/autoset-a-clean-envir-for-claude` |

Then simply tell your agent:
> "Prepare my new SSH server `my-gpu-box` so its environment matches my Mac before I connect with Claude Remote SSH."
>
> “帮我把新服务器 `my-gpu-box` 的 Claude Remote SSH 环境提前配置得和本机一致，并做完核验。”

---

## Standalone CLI Usage / 独立命令行用法

```bash
# 1. Inspect local baseline (TZ, locale, proxy port, egress IP/ASN)
python3 scripts/remote_env_sync.py baseline --probe-egress --output /tmp/baseline.json

# 2. Preview & update local ~/.ssh/config with RemoteForward + SetEnv
python3 scripts/remote_env_sync.py configure-ssh --host my-gpu-box --dry-run
python3 scripts/remote_env_sync.py configure-ssh --host my-gpu-box

# 3. Preview & provision remote Linux user environment (zero sudo)
python3 scripts/remote_env_sync.py provision-remote --host my-gpu-box --dry-run
python3 scripts/remote_env_sync.py provision-remote --host my-gpu-box
# Optional (only on dedicated servers where you have sudo):
# python3 scripts/remote_env_sync.py provision-remote --host my-gpu-box --sync-system-tz

# 4. Start reverse tunnel (or opt-in launchd / systemd keepalive)
ssh -N -o ExitOnForwardFailure=yes my-gpu-box
# Optional macOS LaunchAgent:
# python3 scripts/remote_env_sync.py tunnel --host my-gpu-box --action install-launchd

# 5. Verify local-vs-remote parity (exit 0 = PASS, exit 1 = FAIL)
python3 scripts/remote_env_sync.py verify --host my-gpu-box --baseline /tmp/baseline.json --output /tmp/verify.json
```

---

## Development & Tests / 测试

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE).
