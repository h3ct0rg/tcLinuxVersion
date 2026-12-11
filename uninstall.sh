#!/usr/bin/env bash
# Desinstala Linux Total Commander del usuario actual (idempotente). No borra la configuración.
set -euo pipefail
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -f "$BIN_DIR/linux-total-commander" \
      "$DATA_HOME/applications/linux-total-commander.desktop" \
      "$DATA_HOME/icons/hicolor/scalable/apps/linux-total-commander.svg"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$DATA_HOME/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$DATA_HOME/icons/hicolor" 2>/dev/null || true
echo "Desinstalado. La configuración (~/.config/LinuxTotalCommander/tlc.conf) se conserva."
