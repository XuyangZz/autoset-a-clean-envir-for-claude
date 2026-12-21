# Claude Local Preflight

**在 macOS 上比较 Clash Verge 线路，配置全局或临时环境，检查通过后打开 Claude Switcher。** 可以独立使用，也可以安装为 Agent Skill。

[English](references/english.md) · [两种桌面模式](references/desktop.md) · [14 项证据](references/checks.md) · [恢复说明](references/recovery.md) · [Agent 指令](SKILL.md)

已有订阅和 Clash Verge Rev 即可开始。工具从本机下载缓存读取节点，为每个候选启动临时 Mihomo，用真实 HTTPS 请求确认链路和观测出口。它优先使用稳定的线路，并记录为什么没选其他节点。用户正在使用的 Verge 选择组、登录信息、SSH 和 Shell 配置保持不变。

> 请遵守 [Anthropic 支持地区政策](https://www.anthropic.com/legal/supported-regions)。出口位置不能证明实际所在地、账号资格或账号安全。

## 选一种使用方式

桌面流程需要已运行的 Clash Verge Rev、配置好的 [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher)、Claude Desktop 和 uv 或下文的 Python 环境。先在 Clash 选好线路并开启 TUN，用 ⌘Q 退出 Claude 和切换器。在 Finder 双击仓库中的文件，核对变更后按回车。需要管理员权限时由 macOS 请求授权。

| 使用习惯 | 第一次 | 以后每次 |
|---|---|---|
| 平时保留本地时间 | 双击 `Claude.command` | 仍用同一入口。等切换器和 Claude 都退出后自动恢复，期间保留终端窗口 |
| Mac 持续使用固定环境 | 双击 `Enable-Global.command` 保存原值、设置系统并安装登录任务 | 双击 `Claude.command` 复查后启动。要撤销时双击 `Restore.command` |
| 只用 Claude Code CLI | 按下文扫描、推荐和应用 | 使用 `launch --watch`。默认只影响所启动的进程 |

**两种桌面模式都会真实调整系统时区、当前用户地区、Wi-Fi 的 IPv6 和 Claude Desktop 的语言。** 不改系统时钟。日常入口先配置，再检查 14 项和核对真实出口，全部通过才打开切换器。直接点原应用图标会绕过此入口。检查涉及第三方网络请求、STUN 及直连 IP 回显。其余检查项依赖已有的 Clash 和 Switcher 配置。

双击 `Status.command` 查看模式和冲突。若之前的 Switcher 已安装时区守护任务，请先阅读[本地时区设置与撤销](references/desktop.md)。常驻时终止代理不会自动恢复系统设置。任务只在登录后运行，发现偏差时先验证代理和原出口。系统权限失效时需要重新授权。

## 先看有哪些线路

需要 macOS、Clash Verge Rev 自带的 `verge-mihomo` 或可信的本地 Mihomo、Python 3.11+ 和 PyYAML。使用 uv 时可自动准备 Python 依赖。单独进行扫描和推荐无需安装 Claude。

```bash
git clone https://github.com/XuyangZz/autoset-a-clean-envir-for-claude.git
cd autoset-a-clean-envir-for-claude
uv run --script scripts/claude_local.py discover --summary
```

不用 uv 时运行以下命令。若已安装 PyYAML，使用 `python3 -B scripts/claude_local.py discover` 就能离线盘点。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/claude_local.py discover
```

目录默认为 `~/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev`。默认盘点包含当前和未激活订阅。对于自定义目录，使用 `--root`。也可以在子命令前多次传入 `--profile "/path/to/export.yaml"`，仅测试指定文件。若使用导出文件，后续所有命令都要传入相同文件。可用 `--core` 指定可信内核路径。只对信任的订阅使用本工具。

## 安装为 Skill

在仓库根目录选择对应的一组命令。如果目标目录已存在，请先检查，不要覆盖。

```bash
# Claude Code
mkdir -p "$HOME/.claude/skills"
ln -s "$PWD" "$HOME/.claude/skills/claude-local-preflight"

# Codex
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD" "$HOME/.agents/skills/claude-local-preflight"
```

可以这样告诉 Agent

> 我用 Claude Switcher，平时需要本地时间。先只读查看桌面状态，说明冲突和临时模式的联网范围，经我确认后再预览。

> 帮我盘点 Clash Verge 的订阅，用全部可测节点做一次网络质量测试。解释主备线路的依据，预览只影响 Claude Code 的配置，等我确认再应用。不要改系统设置。

## 从扫描到启动 Claude Code CLI

在仓库根目录运行。先核对盘点报告中的节点数和请求预算，扫描可能耗时数分钟。首次推荐为暂定。所有子命令均提供 `--help`。

```bash
uv run --script scripts/claude_local.py scan --summary
uv run --script scripts/claude_local.py rank --summary
uv run --script scripts/claude_local.py plan
```

检查计划中的节点、时区、地区和系统影响。从刚生成的预览复制一次性计划 ID，15 分钟内执行。新预览会替代旧预览。

```bash
uv run --script scripts/claude_local.py apply PLAN_ID --yes
uv run --script scripts/claude_local.py doctor
uv run --script scripts/claude_local.py launch --watch
```

`launch` 会重新复检，在前台维持独立的 HTTP 代理，退出 Claude 后收回。`--watch` 在会话期间检查线路变化，默认告警。用户明确希望在断线时终止本次托管的子进程，可加 `--stop-on-loss`。单独的 `guard` 是前台独占监测命令，运行中可从另一个终端看 `status`，按 Ctrl+C 结束。不会自动切换到备用出口。监护按间隔轮询，无法保证所有程序的流量都受控。

| 我想做什么 | 命令参数 |
|---|---|
| 检查未测原因或所有逐节点结果 | `discover`、`scan`，不加 `--summary` |
| 仅本人核对节点名或观测 IP | `discover --names`、`doctor --show-ip`。输出不适合分享 |
| 多轮复测，优先固定出口 | `scan --rounds 2 --deep 5 --hold 5 --fixed`，随后 `rank --fixed` 和 `plan --fixed` |
| 显示历史观测 | `history --days 30` |
| 选指定候选和安装过的 locale | `plan --node NODE_ID --locale auto` |
| 预览全系统时区、地区、指定网络服务 IPv6 关闭 | `plan --system-timezone --system-region --ipv6-off "Wi-Fi"`。确认后 `apply PLAN_ID --yes --allow-system` |
| 检查已预览线路、严格模式或路由 | `doctor --planned`、`doctor --strict`、`doctor --require-tun` |
| 单独授权浏览器进行外部 STUN 检查 | `doctor --webrtc` |
| 仅本次将参数传给 Claude | `launch -- --version` |
| 预览和执行上一次撤销 | `restore`、`restore --yes`。涉及系统变更时另加 `--allow-system` |
| 删除本地采样记录及预览 | `clear-history --yes` |

### 怎么看结果

- `complete` 只说明已覆盖能枚举的条目并且没有缺失来源。失败、尚未测试和成功分别计数。服务商未下发的线路无法枚举。无法解析的缓存、依赖外部文件或链式代理的节点等会明确跳过。工具不会远程更新订阅、执行订阅脚本、套用 Verge 的全局脚本或切换活动配置。需要自定义转换时，请从客户端导出已解析的配置。
- 默认每个候选一次小请求，前三条再测试一次持有 TLS 后的请求。最低启动间隔 1 秒，遇到出口探测限流就停止。长期表现以近 7 天或 30 天的观测为准。连接成功率、主出口占比、持有连接完成率、延迟分别占 40%、30%、20%、10%。缺持有样本时按其余项目重新归一，标为暂定。历史推荐要求至少 20 条成功观测、5 个 UTC 日期、跨度 6 天且至少 3 个持有样本。样本少时显示中位数，足够时显示 P95。过期、最近失败、稳定性不达标的节点会被排除。
- 退出码 `0` 表示当前操作完成，`1` 表示复检阻断，`2` 表示参数有误，`3` 表示数据不足、操作错误或覆盖不完整。即使退出 3 也请先查看报告。启动 Claude 后会传递子进程退出码。首次配置没有上次成功出口，比较项会显示 N/A。
- 检查结果仅适用于测试目的地和指定时间。不同目的地可能被供应商分配不同出口。HTTP 401、403 不等于登录成功。具体证据、联网范围和可选项见 [checks.md](references/checks.md)。

### 数据、系统权限和恢复

全量扫描请求 Cloudflare 的 HTTPS 出口检测，不带 Claude 身份凭据。单条候选的地理和网络信息查自 IPinfo，复检会访问 Anthropic 的公开端点。默认报告使用出口指纹，原始订阅和账户密钥不写入报告。独立内核启动时在私有目录短暂写入一份单节点配置，加载后删除。不要分享原始日志、订阅或包含 IP 的输出。

默认以普通用户运行，**不要用 sudo 启动整个 Skill**。CLI 的可选系统变更使用现有非交互式管理员权限，缺少权限时停止。桌面入口在前台使用 macOS 授权对话框。系统时钟不调整。恢复依据保存在 `~/Library/Application Support/ClaudeLocalPreflight`。未经恢复不要先删除该目录。CLI 变更使用 [CLI 恢复手册](references/recovery.md)。桌面模式先使用 [Restore.command](references/desktop.md) 撤销。

## 开发和测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

集成测试在回环地址创建两条合成 HTTP 代理、临时 TLS 证书和专用 Mihomo。桌面测试用临时模拟脚本验证启动和恢复，用隔离解释器加载登录任务，真实提权、服务注册和图形应用调用均使用替身。测试不会使用真实订阅、Claude 账号或生产服务。缺少内核和 OpenSSL 时跳过本机集成测试。可用 `TEST_MIHOMO` 指定可信内核。[GitHub Actions 模板](references/github-actions.yml) 可在 Linux 上校验并运行固定版本的真实内核，并在 macOS 和 Linux 上执行离线测试。当前模板未启用。仓库维护者可用具备 workflow 权限的账号将模板复制到 .github/workflows/test.yml。

旧版 SSH 同步工具可在 [历史提交](https://github.com/XuyangZz/autoset-a-clean-envir-for-claude/tree/dfab4a7de9761690eaf7785ba69ec685e1b2ea59) 查阅。新版不读取或迁移旧版配置。

[MIT License](LICENSE)
