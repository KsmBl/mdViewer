#!/bin/sh
# Installs Markdown Viewer for the current user.
#   ./install.sh            install the program and its menu entry
#   ./install.sh --default  also make it the default app for .md files
set -e
here=$(cd "$(dirname "$0")" && pwd)
install -Dm755 "$here/mdviewer.py" "$HOME/.local/share/mdviewer/mdviewer.py"
mkdir -p "$HOME/.local/bin"
ln -sf "$HOME/.local/share/mdviewer/mdviewer.py" "$HOME/.local/bin/mdviewer"
install -Dm644 "$here/de.synthelicz.MdViewer.desktop" \
    "$HOME/.local/share/applications/de.synthelicz.MdViewer.desktop"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
if [ "$1" = "--default" ]; then
    xdg-mime default de.synthelicz.MdViewer.desktop text/markdown text/x-markdown
    echo "Markdown Viewer is now the default app for .md files."
fi
echo "Installed: run 'mdviewer FILE.md' or find Markdown Viewer in the start menu."
