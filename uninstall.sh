#!/bin/bash
# Remove Theme Sync for the current user.
# FreeCAD keeps the colors of the last theme that was applied.
set -euo pipefail

DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/theme-sync"
HOOK="$HOME/.config/omarchy/hooks/theme-set.d/20-freecad-mode"
FREECAD_DATA="$HOME/.local/share/FreeCAD"

if [[ -e $HOOK ]]; then
  rm -f -- "$HOOK"
  echo "Removed $HOOK"
fi

if [[ -d $DATA_DIR ]]; then
  rm -rf -- "$DATA_DIR"
  echo "Removed $DATA_DIR"
fi

shopt -s nullglob
for mod in "$FREECAD_DATA"/Mod/ThemeSync "$FREECAD_DATA"/v*/Mod/ThemeSync; do
  if [[ -d $mod ]]; then
    rm -rf -- "$mod"
    echo "Removed $mod"
  fi
done

echo "Theme Sync is uninstalled."
