#!/bin/zsh -f
cd -- "${0:A:h}" || exit 1
exec /bin/zsh -f scripts/finder.zsh status
