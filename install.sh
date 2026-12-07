#!/bin/sh
# Installs mrm once for this whole machine:
#   ~/.mrm/venv      the tool, in its own Python environment
#   ~/.mrm/bin       the mrm command (also linked into ~/.local/bin)
#   ~/.mrm/state.db  the leases (one SQLite file)
# and, if Claude Code is installed, the mrm plugin. Safe to run again to upgrade.
set -e
REPO="broomstick-ai/mac-resource-manager"
DIR="${MRM_HOME:-$HOME/.mrm}"
HERE=$(cd "$(dirname "$0")" 2>/dev/null && pwd)
SRC="git+https://github.com/$REPO"
[ -f "$HERE/mrm/core.py" ] && SRC="$HERE"   # running from a checkout of this repo

command -v python3 >/dev/null || { echo "mrm needs Python 3.9 or newer (python3 was not found)."; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "mrm needs Python 3.9 or newer."; exit 1; }

echo "Installing mrm into $DIR ..."
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install --quiet --upgrade pip
"$DIR/venv/bin/pip" install --quiet --upgrade "$SRC"
mkdir -p "$DIR/bin" "$HOME/.local/bin"
ln -sf "$DIR/venv/bin/mrm" "$DIR/bin/mrm"
ln -sf "$DIR/venv/bin/mrm" "$HOME/.local/bin/mrm"
"$DIR/bin/mrm" status

if command -v claude >/dev/null; then
  echo "Adding the Claude Code plugin ..."
  [ -f "$HERE/mrm/core.py" ] && MARKET="$HERE" || MARKET="$REPO"
  claude plugin marketplace add "$MARKET" || true
  claude plugin install mrm@mrm || echo "Could not install the plugin. In Claude Code run: /plugin install mrm@mrm"
else
  echo "Claude Code was not found, so the plugin was skipped. mrm still works from any terminal."
fi

case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Note: add $HOME/.local/bin to your PATH to type 'mrm' in a terminal." ;; esac
echo "Done. Try: mrm run --gpu -- echo hello"
