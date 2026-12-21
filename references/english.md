# Claude Local Preflight

A local macOS Skill and CLI for comparing cached Clash Verge Rev routes,
reviewing a reversible Claude Code process environment and running 14
preflight checks. Requires a trusted Mihomo binary and Python 3.11+ with
PyYAML. Run the following from the repository root.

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
