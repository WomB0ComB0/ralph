#!/bin/bash
set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$HOME/.local/bin"
TARGET="$INSTALL_DIR/ralph"
launcher="$REPO_ROOT/ralph.sh"
if [[ $# == 1 && $1 == --fast ]]; then
    "$REPO_ROOT/scripts/build-agent-client"
    launcher="$REPO_ROOT/lib/ralph-fast"
elif [[ $# != 0 ]]; then
    echo 'usage: ./install.sh [--fast]' >&2
    exit 2
fi

echo "Installing Ralph..."
echo "Repo root: $REPO_ROOT"
echo "Target: $TARGET"

mkdir -p "$INSTALL_DIR"

# Create symlink
ln -sf "$launcher" "$TARGET"

# Make executable
chmod +x "$REPO_ROOT/ralph.sh"

echo "✅ Ralph successfully installed to $TARGET"
echo "You can now run 'ralph' from anywhere."
