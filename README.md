# Claude Local Preflight

[English](#english) · [中文](#中文)

## English

**An Agent Skill for setting up Claude on a Mac.** Send your agent the message below. It installs the Skill, tests the proxy nodes you already have in Clash Verge Rev, recommends a stable connection, and configures Claude Code with your approval.

### Copy this into your agent

```text
Install this Skill on my Mac and use it to set up Claude Code:
https://github.com/XuyangZz/autoset-a-clean-envir-for-claude

Read SKILL.md, prepare the dependencies, and test every available node in my Clash Verge Rev subscriptions. Tell me which nodes you recommend as primary and backup, why, and what you couldn't test. Show me the proposed changes. Once I approve, apply them, run all 14 checks, and tell me how to launch Claude Code and undo the setup.
```

**Before you start** — Have [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev) running on macOS with a working subscription. Use an agent such as Codex or Claude Code that can install Skills, read local files, and run programs on your Mac. You can do the setup in chat. Your agent or macOS may ask you to approve access or changes.

### What happens next?

1. **Your agent sets up the Skill.** It checks the local dependencies and finds the nodes Clash has already downloaded. Keep your subscription URL and passwords private.
2. **It compares the nodes.** It tests each usable node separately and compares connection success, latency, and how often the public IP changes. A first scan gives a provisional recommendation. Scans on different days give a better picture of long-term stability.
3. **You review the changes.** The agent shows the proposed route, time zone, and which apps will be affected. By default, only Claude Code sessions launched through the Skill use the selected proxy and time zone.
4. **It applies and checks the setup.** After approval, the agent reports the results of 14 checks, explains any blockers, and tells you how to restore the previous settings.

### Using Claude Desktop?

Replace “Claude Code” in the message with “Claude Desktop via Claude Switcher” and add one of these instructions. You need Claude Desktop and [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher) installed.

| Preference | Add this to your message |
|---|---|
| Keep my usual settings between sessions | “Use temporary mode. Configure my Mac, run all 14 checks, and open Switcher only if they pass. Restore my settings after both apps quit.” |
| Keep the same settings across logins | “Use persistent mode. Show me the login task and settings first. After I approve, enable them and explain how to turn them off.” |

Both modes can change the Mac’s time zone, your region format, Wi-Fi IPv6 settings, and Claude’s display language. The desktop workflow uses the **current Clash route** and Switcher’s configured targets. Scanning leaves your Clash selection unchanged. If you want the recommended node for Desktop, select it in Clash before launching through the Skill.

### Come back anytime

- “Start Claude Code with the saved setup and monitor the connection.”
- “Compare the last seven days of results. Is my current node still the most stable?”
- “Show me what the Skill changed and help me restore my previous settings.”

### Privacy and limits

Tests use subscription traffic and contact external services including Cloudflare, IPinfo, and Anthropic. Switcher’s desktop checks can also expose your direct IP to third-party services and update local logs. Passing the checks does not guarantee account safety or access. Review [Anthropic’s supported regions](https://www.anthropic.com/legal/supported-regions).

[Skill instructions](SKILL.md) · [CLI guide in Chinese](references/cli.md) · [Desktop guide in Chinese](references/desktop.md) · [MIT license](LICENSE)

---

## 中文

**这是一个帮你在 Mac 上配置 Claude 的 Agent Skill。** 把下面这段话发给你的 Agent，它会安装 Skill，测试你在 Clash Verge Rev 里已有的代理节点，推荐稳定的线路，等你确认后自动完成 Claude Code 的环境配置。

### 复制这段话发给你的 Agent

```text
请在我的 Mac 上安装这个 Skill，并用它配置 Claude Code。
https://github.com/XuyangZz/autoset-a-clean-envir-for-claude

先阅读 SKILL.md，准备好运行环境，测试我在 Clash Verge Rev 里订阅的所有可测节点。告诉我推荐哪个主节点、哪个备用节点，为什么选它们，以及哪些没测到。先给我看准备修改的设置。等我确认后，自动应用配置，完成全部 14 项检查，并告诉我以后怎么启动 Claude Code、怎么恢复原来的设置。
```

**开始前**，请确保 Mac 上的 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev) 正在运行，订阅可以正常使用。你还需要一个能在这台 Mac 上安装 Skill、读取本地文件并运行程序的 Agent，例如 Codex 或 Claude Code。整个配置过程可以在对话里完成，遇到访问权限或设置变更时，Agent 或 macOS 可能会请你确认。

### 发给 Agent 之后会发生什么？

1. **安装 Skill。** Agent 会检查运行环境，找出 Clash 已经下载到本机的节点。订阅链接和密码留在自己手里就好。
2. **逐个测试节点。** Agent 会分别测试每个可用节点，比较连接成功率、延迟，以及网站看到的公网 IP 是否经常变化。第一次扫描只能给出初步推荐，多测几天更能看出长期稳定性。
3. **由你确认配置。** Agent 会告诉你准备用哪条线路、哪个时区，以及哪些应用会受影响。默认情况下，只有通过这个 Skill 启动的 Claude Code 会使用选定的代理和时区。
4. **自动配置并复检。** 你确认后，Agent 会应用配置，报告 14 项检查结果，说明哪些问题会阻止启动，并告诉你怎么恢复原来的设置。

### 用的是 Claude 桌面版？

把上面那段话里的「Claude Code」换成「通过 Claude Switcher 使用 Claude 桌面版」，再按你的使用习惯补充下面任意一句。需要先安装 Claude Desktop 和 [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher)。

| 使用习惯 | 补充给 Agent 的话 |
|---|---|
| 用完 Claude 后想切回平时的设置 | “使用临时模式。先配置 Mac，再做 14 项检查，全部通过后才打开切换器。等两个应用都退出后，自动恢复原设置。” |
| 希望每次登录 Mac 都保留这套设置 | “使用常驻模式。先给我看登录后会运行的任务和准备修改的设置，等我确认后启用，并告诉我怎么关闭。” |

两种模式都可能更改 Mac 的系统时区、当前用户的地区格式、Wi-Fi 的 IPv6 设置和 Claude 的显示语言。桌面版使用 **Clash 当前选中的线路**，目标设置取自切换器的配置。扫描不会改变 Clash 里的选择。如果想在桌面版使用推荐节点，请先在 Clash 里选中它，再通过 Skill 启动。

### 下次直接这样说

- “用上次保存的配置启动 Claude Code，帮我监测连接。”
- “比较最近七天的测试记录，我现在用的节点还是最稳定的吗？”
- “给我看看这个 Skill 改了哪些设置，帮我恢复到之前的状态。”

### 隐私与使用限制

测试会消耗订阅流量，并访问 Cloudflare、IPinfo 和 Anthropic 等外部服务。切换器的桌面检查还可能向第三方服务暴露直连 IP，并更新本地日志。检查通过无法保证账号安全或服务可用性。请确认你符合 [Anthropic 的地区要求](https://www.anthropic.com/legal/supported-regions)。

[Skill 工作指令](SKILL.md) · [命令行手册](references/cli.md) · [桌面版指南](references/desktop.md) · [MIT 许可证](LICENSE)
