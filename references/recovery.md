# Claude Code CLI recovery

For desktop modes, first use `desktop status` and review the separate
[desktop recovery procedure](desktop.md). Exit desktop mode before undoing
an older CLI transaction.

Only managed child processes receive the temporary HTTP proxy and TZ. The
default state is in `~/Library/Application Support/ClaudeLocalPreflight`.
Choose the same `--state`, `--root`, or `--profile` options throughout.

- `plan` saves a private preview for 15 minutes. It does not change active
  preferences. `--tz Area/City` selects a verified IANA name when automatic
  estimates are unavailable. `--locale auto` picks an installed locale. Leave
  it out to keep existing language preferences.
- `--system-timezone`, `--system-region` and `--ipv6-off "Wi-Fi"` are optional
  arguments to plan. Each affects other apps. The first and third require
  an existing noninteractive administrator authorization. The CLI never asks
  for a password. Automatic timezone settings or managed policies can
  prevent changes. Keep automatic clock sync enabled. A changed region can
  affect money and date formatting; some applications require a restart.
- Use `apply ID --yes --allow-system` only after reviewing all changes.
  Never retry privileged operations blindly. `status` indicates interrupted
  transactions. Stop foreground monitoring and the managed session first.
- Run `restore` to preview the most recent transaction. `restore --yes`
  undoes one change set, adding `--allow-system` only for authorized system
  restoration. Repeat to unwind older changes. If a user has since edited
  the setting, recovery stops. Compare the current value with the before
  and after values before any manual repair. Do not delete the state first.
- `clear-history --yes` removes samples and the preview only. Remove the
  Skill symlink after restoring any system changes. The CLI flow installs no launch jobs.
  The separately authorized desktop global mode installs a user LaunchAgent.
