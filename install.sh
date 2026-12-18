#!/bin/bash
# Install Theme Sync for the current user. Safe to run again after updating.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/theme-sync"

if ! command -v omarchy >/dev/null 2>&1; then
  echo "install.sh: the 'omarchy' command was not found; Theme Sync needs Omarchy" >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "install.sh: python3 was not found" >&2
  exit 1
fi

mkdir -p "$DATA_DIR"
install -m 755 "$HERE/freecad_mode.py" "$DATA_DIR/freecad_mode.py"
echo "Installed $DATA_DIR/freecad_mode.py"

omarchy hook install theme-set "$HERE/hooks/theme-set.d/20-freecad-mode"

# Apply the current theme now and install the FreeCAD startup watcher.
python3 "$DATA_DIR/freecad_mode.py"

echo "Theme Sync is installed. FreeCAD follows the Omarchy theme from now on."
