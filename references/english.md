# Claude Local Preflight

A local macOS Skill and CLI for comparing cached Clash Verge Rev routes,
reviewing a reversible Claude Code process environment and running 14
preflight checks. Requires a trusted Mihomo binary and Python 3.11+ with
PyYAML. Run the following from the repository root.

## Claude Switcher and desktop settings

Start Clash Verge and TUN, select your route, and quit both desktop apps.
With a trusted [Claude Switcher](https://github.com/YOURSJEYO/claude-switcher)
installation, double-click `Claude.command`. Review changes and press Return.
This writes the **Mac time zone, current user region, Wi-Fi IPv6 mode and
Claude Desktop language**, verifies all 14 Switcher rows, then opens the picker.
Keep Terminal open. Settings revert after both apps quit. Direct app launches
skip this check. Network probes can disclose both proxy and direct IPs to
third parties, including STUN and an HTTP echo service. Switcher can update
its own logs and history.

For persistent settings, use `Enable-Global.command` first. Keep using
`Claude.command` to launch. A five-minute user login job checks preferences,
verifies the enrolled exit before repairs, and pauses repairs on route loss.
macOS can require fresh authorization. Use `Status.command` to check the job
and `Restore.command` to remove it and recover the original settings.
An existing Switcher time zone daemon may override local time. Read the
[desktop guide](desktop.md) before optionally pausing it with separate consent.

## Claude Code CLI

```bash
uv run --script scripts/claude_local.py discover --summary
uv run --script scripts/claude_local.py scan --summary
uv run --script scripts/claude_local.py rank --summary
uv run --script scripts/claude_local.py plan
# Inspect the plan and substitute the returned ID.
uv run --script scripts/claude_local.py apply PLAN_ID --yes
uv run --script scripts/claude_local.py doctor
uv run --script scripts/claude_local.py launch --watch
```

Pass `--profile /path/to/export.yaml` before each command to select a local
export. Repeat for multiple profiles. Default discovery reads the macOS Verge
data directory including inactive profiles. Missing caches, unrepresentable
chains and incomplete evidence remain visible. Scan uses a separate short-lived
Mihomo instance per node and does not change the active Verge group. Measurements
can incur traffic charges. Read [the network and evidence notes](checks.md)
before testing. Early recommendations are provisional. IP stability cannot be
guaranteed, and an observed IP does not establish eligibility under the
[supported regions policy](https://www.anthropic.com/legal/supported-regions).

Install as an Agent Skill by symlinking the repository root to
`~/.claude/skills/claude-local-preflight` or `~/.agents/skills/claude-local-preflight`.
Ensure the parent directory exists. Agent instructions live in [SKILL.md](../SKILL.md).
The launcher only affects its managed child unless system settings are
separately approved. To undo changes, read [recovery.md](recovery.md).
