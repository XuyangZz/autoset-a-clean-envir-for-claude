# 在 macOS 上配合 Claude Switcher

## 日常使用

先启动 Clash Verge Rev，选好要用的线路并按 Switcher 要求启用 TUN。用 ⌘Q 退出 Claude Desktop 和切换器。安装好 [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher) 后，从仓库根目录双击入口，核对影响范围并按回车。因系统权限和本机策略，macOS 可能要求管理员确认。不要用 sudo 启动整个项目。

| 入口 | 适合谁 | 结束时会怎样 |
|---|---|---|
| `Claude.command` | 希望平时保留本地设置，偶尔使用 Claude 的人 | 默认临时生效，等两个应用退出后恢复 |
| `Enable-Global.command` | 希望 Mac 一直保持同一套设置的人 | 启用常驻并保存首次快照，以后仍用 `Claude.command` 启动 |
| `Restore.command` | 要关闭常驻，或恢复意外中断的临时会话 | 卸载本工具的登录任务，按快照恢复，保留外部改动 |
| `Status.command` | 想确认当前模式、时区、登录任务和冲突的人 | 只读，不探测外网 |

**启动顺序**　读取目标和核实当前线路 → 显示变更 → 保存快照并配置系统 → 读回核对 → 调用 Switcher 逐项检查 → 再次核对系统和出口 → 打开切换器。接下来由你选择账号，Switcher 仍可执行自己的检查。启用常驻本身只做配置和登录任务安装。每次使用 `Claude.command` 才执行完整检查。

临时模式下保持终端开启。切换器可能在选完账号后自动退出，本工具会继续等待 Claude Desktop。两者都退出后留出 12 秒交接时间再恢复。关闭窗口可能只会隐藏应用，请用 ⌘Q。恢复时若需要管理员授权，请在 macOS 提示中完成。中途关掉终端、断电或拒绝授权后，退出两个应用再双击 `Restore.command`。恢复无需代理或订阅。首次下载依赖需要联网，离线使用宜预先安装本地 `.venv`。

直接点击原来的应用图标、从 Dock 打开 Claude 或在终端执行 `claude` 会绕过这个入口。可把 `Claude.command` 的 Finder 替身放到桌面。应用程序本身、签名和账号管理流程均保持原样。

## 作用范围

| 项目 | 实际操作 |
|---|---|
| 时区 | 通过 macOS `systemsetup` 写入系统时区。保留 UTC 时间、日期和网络校时。若自动时区与目标冲突，先检查 [Apple 日期与时间设置](https://support.apple.com/guide/mac-help/set-the-date-and-time-automatically-mchlp2996/mac) |
| 地区 | 将当前用户的 `AppleLocale` 设为目标地区格式。其他应用的货币、日期、数字格式可能改变，部分应用需重启 |
| IPv6 | 按兼容版 Switcher 的检查对象，仅处理名为 `Wi-Fi` 的网络服务。会影响所有用户和 IPv6 网络。无法可靠读取或恢复原模式时停止 |
| 客户端语言 | 设置 Claude Desktop 独立的 `AppleLanguages` 为 `en-US`。恢复原语言数组，原来没有该键时删除该键。保留 macOS 界面语言 |
| Clash 和其余检查项 | 本工具不编辑订阅、选择组、DNS、TUN、规则、保镖或账户文件。相应条件不满足时显示阻断项，由相应软件管理 |

临时模式在使用期间同样影响整台 Mac。Mac 可能已有别的工具设置的时区。恢复依据是启动前的实际值，无法凭一个出口 IP 推断用户日常使用的时区。

### 本地时区设置与旧版守护任务

若日常时区本来就正确，且没有其他程序定期改时区，可以跳过此节。部分 Switcher 安装带有系统任务 `local.tz-watchdog`，会周期性把时区写回其安装目标。`Status.command` 检测到该任务时会提示。普通启动、关闭常驻都不会停用它。

希望改回日常时区的用户可在桌面模式关闭后单独执行下列操作。将示例 `Asia/Shanghai` 换成自己实际需要的 IANA 时区。先查看预览，确认影响后才执行第二条。**这项可选操作会暂停已识别的 Switcher 系统时区任务，影响所有用户，重启后依然有效**。仅有权限管理此 Mac 时使用。独立的保镖、账号和规则保持不变。没有该任务时可省略 `--pause-tz-watchdog`。

```bash
uv run --script scripts/claude_local.py desktop local-time --tz Asia/Shanghai --pause-tz-watchdog
uv run --script scripts/claude_local.py desktop local-time --tz Asia/Shanghai --pause-tz-watchdog --confirm
```

之后用 `Claude.command`，会话结束恢复上述日常时区。`Restore.command` 只撤销桌面模式。要撤销这项单独的选择，执行下面的命令。之前已暂停的时区任务会重新启用，可能立即改回它自己的目标值。

```bash
uv run --script scripts/claude_local.py desktop undo-local-time --confirm
```

若升级 Switcher 后任务重新出现，请先复查状态。工具仅管理路径、所有权、启动参数符合预期的时区任务。遇到未知版本、系统策略或用户手动改过的时区时会停止。不要为此放宽系统权限。

## 常驻模式怎样保持

配置写入 macOS，在退出、重启和重新登录后保留。另安装当前用户的 [LaunchAgent](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html)，登录后及每 5 分钟检查一次。运行时文件和私有快照放在 `~/Library/Application Support/ClaudeLocalPreflight`，任务文件在 `~/Library/LaunchAgents/local.claude-local-preflight.environment.plist`。可移动仓库，但要保留 Python 解释器和状态目录。更新代码或更换 Python 后可用 `Enable-Global.command` 更新任务，仍保留最初的快照。

设置一致时，任务只看本地设置和核心进程。发现偏差时先核实当前代理出口，匹配才尝试修复。代理中断、换出口或端口改变时保留现状，暂停修复。全局配置固定在获准的目标。要采用不同目标，先恢复、核对 Clash 与 Switcher 的目标，再启用。系统权限不足时后台不会弹密码框或写 sudoers，需在前台再次授权。休眠、用户未登录、禁用登录项、MDM 策略、系统升级都可能影响自动维护。用 `Status.command` 查看心跳，超过 10 分钟标记为过期。

## 线路、检查与隐私

- 桌面模式通过 Verge 正在运行的本机 HTTP 或 mixed 端口，用 HTTPS CONNECT 请求 `claude.ai/cdn-cgi/trace`，必要时使用 `api.anthropic.com` 的同一路径。**预览也会进行这一步**。不读取控制器密钥，不绕过本机端口认证。仅支持可以在 `127.0.0.1` 使用的端口。
- 兼容接口为 `~/.local/bin/claude-switch.sh` 的三个字面量 `COUNTRY_TARGET`、`TZ_TARGET`、`LOCALE_TARGET` 和 `checkdetail`，以及 bundle ID 为 `local.claude-switcher` 的应用。只使用你信任的安装。目标来自 Switcher 本地配置。首次按出口国家核对，国家一致无法验证城市或时区，请核对预览。如果没有该脚本，常驻设置可使用已应用且出口一致的 CLI 档案，启动切换器仍需脚本和应用。独立扫描得到的推荐不会自动切换 Verge GUI。
- 完整检查会执行安装在本机的第三方脚本。它可能使用外部 STUN、IPinfo、DNS、Anthropic 公开端点和直连公网 IP 回显服务（包括明文 HTTP），并更新自己的上次 IP、历史和日志。请先评估披露 IP 和网络元数据的影响。本工具的报告只保留出口短指纹和检查状态。指纹用于比较，不应当作匿名化保证。
- 14 项依次是代理内核、TUN 网卡、出口 IP、与上次 IP 一致、时区、地区、IPv6、DNS、WebRTC、保镖、规则置顶、客户端语言、ASN 属性、生态可达性。严格模式下，若脚本正常退出且仅 ASN 显示“未获取”，等两秒后完整复查一次（包括 STUN、直连 IP 回显和记录更新），以最新 14 项结果为准。若仍有缺行、重复行、未知结果、失败、警告、超时、命令非零退出或出口不符，默认都不会打开。运营商未被识别、出口变化或其他未通过的检查均不会触发自动重试。只有手动传入 `--allow-warnings` 才允许 IP 一致性、ASN 两项为警告。HTTP 401 或 403 只表明端点作出了响应。检查结果沿用本机 Switcher 的判据，不能证明已获访问授权或所有应用均无泄漏。
- 对比 CLI 的 [14 项证据](checks.md)。CLI 在临时内核中测量，每次 `launch` 仅启动命令行子进程。桌面流程针对当前网络和桌面应用，不会自动启动 Clash 或替你切换账号。

## 命令行和故障恢复

```bash
uv run --script scripts/claude_local.py desktop status
uv run --script scripts/claude_local.py desktop global
uv run --script scripts/claude_local.py desktop global --confirm
uv run --script scripts/claude_local.py desktop open --confirm
uv run --script scripts/claude_local.py desktop off --confirm
```

`desktop open` 自动选择模式。明确要求临时模式时用 `desktop session`，若常驻已启用会拒绝操作。应用在其他位置时加 `--app "/path/to/Claude Switcher.app"`。无确认参数预览，`--confirm` 交互执行，`--yes` 直接执行已授权的范围。系统授权对话框仍可能出现。脚本模式输出 JSON，临时启动可能依次输出检查和恢复两个 JSON 对象。退出码 1 表示检查阻断，3 表示操作错误，130 表示中断。

若遇到中断，先看 `desktop status`。临时会话或未完成的变更可以使用 `desktop recover --confirm`，常驻正常开启时用 `desktop off --confirm`。在恢复前保留私有状态目录，始终使用同一个 `--state`。普通 CLI 的 `restore` 和桌面恢复分开，先恢复桌面再撤销之前的 CLI 设置。
