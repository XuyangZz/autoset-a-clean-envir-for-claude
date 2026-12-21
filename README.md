# Claude Local Preflight

**一个给 Mac 用户用的 Claude 启动前检查工具。** 它能帮你从 Clash Verge Rev 的订阅里挑出更稳定的代理节点，也能在打开 Claude 桌面版前配置和检查这台 Mac，用完再恢复原设置。

比如，你的订阅里有几十个节点，测速最快的那个却经常掉线，或者每次连接时网站看到的 IP 都不一样。这个工具会逐个测试可用节点，记录连接成功率、延迟和出口 IP 的变化，给出主用和备用建议。多测几天，就能看出哪条线路更稳定。

[English](references/english.md) · [命令行手册](references/cli.md) · [桌面版指南](references/desktop.md) · [MIT 许可证](LICENSE)

## 我该从哪里开始？

| 你的需求 | 从这里开始 | 会改 Mac 的设置吗？ |
|---|---|---|
| 我想知道订阅里哪些节点更稳定 | [测试代理节点](#测试代理节点) | 不会 |
| 我在终端里输入 `claude` 写代码 | [用推荐线路启动 Claude Code](#用推荐线路启动-claude-code) | 默认只影响这次启动的进程 |
| 我用 Claude 桌面版，希望打开前自动配置，用完恢复 | [用 Claude Switcher 启动桌面版](#用-claude-switcher-启动桌面版) | 会。可以选临时或常驻 |

这三种用法可以分开使用。**只想试试的话，先做下面的本地盘点。** 不需要登录 Claude，也不会向任何节点发起测速请求。

## 第一次使用

你需要一台 Mac，在 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev) 里导入自己的代理订阅，确认平时能正常连接。项目直接读取 Clash 已下载到本机的节点，无需把订阅链接或密码发给任何人。

下面的命令需要 Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)（用于准备 Python 运行环境）。如果已经装了 Python 3.11 或更新版本，也可以按[不用 uv 的安装说明](references/cli.md#先看有哪些线路)操作。

打开 Mac 的「终端」，依次运行这三行。第一行下载项目，第二行进入项目文件夹，第三行查看工具能找到多少节点。首次运行时 uv 可能联网下载依赖。

```bash
git clone https://github.com/XuyangZz/autoset-a-clean-envir-for-claude.git
cd autoset-a-clean-envir-for-claude
uv run --script scripts/claude_local.py discover --summary
```

先看结果里的 `testable_count`，它表示可以测试的节点数。如果是 0，先在 Clash Verge Rev 里更新订阅，再运行最后一行。后续命令都在这个文件夹里执行。

## 测试代理节点

```bash
uv run --script scripts/claude_local.py scan --summary
```

这一步会消耗少量订阅流量。工具为每个候选节点启动独立的临时代理，通过它向 Cloudflare 发送 HTTPS 请求。测试期间不会切换你在 Clash 里正在用的节点，也不会把 Claude 登录信息发给各个节点。

- **看推荐**　`primary` 是建议优先使用的节点编号，`backup` 是备用编号。第一次结果只代表本次观测。想看长期表现，可以在不同日期重复扫描。
- **看覆盖范围**　如果 `complete` 是 `false`，说明有节点或订阅来源没能完整测试。运行 `scan` 时去掉 `--summary` 可查看详情。
- **对照节点名称**　运行 `uv run --script scripts/claude_local.py discover --names`，在自己电脑上对照编号和 Clash 里的名称。分享截图前请遮住私人信息。

## 用推荐线路启动 Claude Code

如果你已经安装 Claude Code，可以先预览将使用的线路和时区。

```bash
uv run --script scripts/claude_local.py plan
```

核对预览后，把下面的 `PLAN_ID` 换成输出中的 `id`，在 15 分钟内运行第一行保存选择。第二行会重新检查线路，通过后启动 Claude Code，并在使用期间监测连接。

```bash
uv run --script scripts/claude_local.py apply PLAN_ID --yes
uv run --script scripts/claude_local.py launch --watch
```

下次只需运行第二行。直接在其他终端输入 `claude` 不会自动使用这里选的线路。[查看如何指定节点、读懂评分和撤销配置](references/cli.md)

## 用 Claude Switcher 启动桌面版

这条路径需要另行安装 Claude Desktop 和 [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher)。Switcher 负责选择账号和启动 Claude，本项目负责在它打开之前配置和检查环境。**桌面版使用 Clash 当前选中的线路。** 如果想用上面推荐的节点，请先在 Clash 里选中它。

1. 打开 Clash Verge Rev，选好线路并启用 TUN（虚拟网卡）。用 `⌘Q` 退出 Claude 和切换器。
2. 在项目目录的终端运行 `open .`，进入 Finder。双击 `Status.command` 查看当前模式和可能的时区冲突。
3. 双击 **`Claude.command`**，核对将要更改的设置，按回车确认。macOS 可能要求管理员授权。
4. 工具会检查代理、出口 IP、时区、DNS 等 14 项。默认全部通过后才打开切换器。选择账号后正常使用 Claude，期间保留终端窗口。
5. 用 `⌘Q` 退出 Claude 和切换器。两个应用都退出后，工具会等待约 12 秒，再恢复启动前的设置。

**临时模式也会影响其他应用。** 工具会按需更改系统时区、当前用户的地区格式、Wi-Fi 的 IPv6 设置和 Claude 的显示语言。它保留系统时钟和网络校时。目标时区和地区取自 Switcher 的配置，请在确认前核对。

想一直保留这套设置，可以先双击 `Enable-Global.command` 启用常驻模式。登录后每 5 分钟复查一次，日常仍从 `Claude.command` 启动。双击 `Restore.command` 可以关闭常驻模式，也能恢复意外中断的临时会话。

如果时区恢复后又被改回去，请检查 Switcher 自带的时区守护任务。[查看时区冲突、14 项检查和恢复方法](references/desktop.md)

## 想让 AI 助手代你操作？

也可以把项目[安装为 Claude Code 或 Codex 的 Skill](references/cli.md#安装为-skill)。安装后可以这样提问

> 帮我看看 Clash Verge 里有多少节点，测一下哪些线路比较稳定。告诉我推荐哪两个、为什么，先不要修改系统设置。

## 联网与隐私

线路定位和检查可能访问 IPinfo 和 Anthropic 的公开端点。桌面版还会调用本机 Switcher 的检查脚本，涉及外部 STUN 服务、直连公网 IP 查询和本地历史记录。详见[命令行检查说明](references/checks.md)与[桌面版联网说明](references/desktop.md)。

检查通过表示当次网络和设置符合检查条件，无法保证账号安全或服务可用性。使用前请确认自己符合 [Anthropic 支持地区要求](https://www.anthropic.com/legal/supported-regions)。
