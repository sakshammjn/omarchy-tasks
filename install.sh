#!/usr/bin/env bash
# Install the Tasks plugin into ~/.config/omarchy/plugins/.
#
#   ./install.sh              symlink this folder (edits here apply live)
#   ./install.sh --copy       copy the plugin files instead
#   ./install.sh --bind       also add the SUPER + ALT + D keybind
#   ./install.sh --uninstall  remove the plugin and its command (your tokens stay; see README)
set -euo pipefail

ID="saksham.tasks"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/$ID"
BIN="$HOME/.local/bin/omarchy-tasks"
BINDINGS="${XDG_CONFIG_HOME:-$HOME/.config}/hypr/bindings.lua"
BIND_LINE='o.bind("SUPER + ALT + D", "Tasks", { panel = "saksham.tasks" })'
FILES=(manifest.json TasksPanel.qml Model.js tasks.py i18n LICENSE README.md PRIVACY.md)

mode=link bind=false uninstall=false
for arg in "$@"; do
  case "$arg" in
    --copy) mode=copy ;;
    --bind) bind=true ;;
    --uninstall) uninstall=true ;;
    -h|--help) sed -n '2,7p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option: $arg" >&2; exit 2 ;;
  esac
done

if $uninstall; then
  omarchy plugin disable "$ID" >/dev/null 2>&1 || true
  rm -rf "$DEST"
  [[ -L $BIN ]] && rm -f "$BIN"
  echo "Removed $DEST"
  echo "If you added the keybind, delete the 'Tasks' line from $BINDINGS."
  echo "To also forget your Google sign-in first run: omarchy-tasks logout"
  exit 0
fi

for dep in python3 secret-tool xdg-open xdg-terminal-exec omarchy; do
  command -v "$dep" >/dev/null 2>&1 || echo "warning: '$dep' not found; some features will not work" >&2
done

omarchy plugin validate "$HERE"

mkdir -p "$(dirname "$DEST")"
if [[ -L $DEST || -e $DEST ]]; then
  rm -rf "$DEST"
fi

if [[ $mode == link ]]; then
  ln -s "$HERE" "$DEST"
  echo "Linked $DEST -> $HERE"
else
  mkdir -p "$DEST"
  for f in "${FILES[@]}"; do cp -r "$HERE/$f" "$DEST/"; done
  echo "Copied plugin files to $DEST"
fi

# `omarchy-tasks setup|sync|logout` on the command line.
mkdir -p "$(dirname "$BIN")"
ln -sfn "$DEST/tasks.py" "$BIN"
echo "Linked $BIN"

omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
omarchy plugin enable "$ID"
omarchy bar put "$ID" --before omarchy.audio >/dev/null 2>&1 || true

if $bind; then
  if grep -qF "$BIND_LINE" "$BINDINGS" 2>/dev/null; then
    echo "Keybind already present in $BINDINGS"
  else
    printf '\n-- Tasks: Google Tasks popup (omarchy-tasks)\n%s\n' "$BIND_LINE" >> "$BINDINGS"
    echo "Added SUPER + ALT + D to $BINDINGS"
  fi
else
  echo "Add this line to $BINDINGS for the keybind (or re-run with --bind):"
  echo "  $BIND_LINE"
fi

echo
echo "If the icon does not show up on the bar, run: omarchy restart shell"
echo "Next: connect your Google account with  omarchy-tasks setup"
