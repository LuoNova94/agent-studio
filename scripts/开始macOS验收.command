#!/bin/bash
set -eu

cd -- "$(dirname -- "$0")/.."
if [[ "$(uname -s)" != Darwin ]]; then
  echo '请在 Mac 的终端中运行此文件。' >&2
  exit 2
fi

evidence="${1:-$HOME/AgentStudioAcceptance/macos-$(date +%Y%m%d-%H%M%S)}"
python3 -B scripts/accept_macos_desktop.py --output "$evidence"
