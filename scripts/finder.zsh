# Run from a repository .command file, including Finder paths with spaces.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [[ -x .venv/bin/python ]]; then
    exec .venv/bin/python -B scripts/claude_local.py desktop "$1" --confirm
elif command -v uv >/dev/null; then
    exec uv run --script scripts/claude_local.py desktop "$1" --confirm
elif python3 -c 'import sys, yaml; assert sys.version_info >= (3, 11)' 2>/dev/null; then
    exec python3 -B scripts/claude_local.py desktop "$1" --confirm
fi
print -u2 '需要 uv 或 Python 3.11+ 和 PyYAML。请参阅 README.md。'
exit 3
