#!/usr/bin/env bash
# Instala Linux Total Commander para el usuario actual (sin sudo, idempotente).
set -euo pipefail
SRC="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/applications"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
LAUNCHER="$BIN_DIR/linux-total-commander"

python3 -c 'import PyQt6.QtWidgets' 2>/dev/null || {
  echo "Falta PyQt6. Instálalo con: sudo apt install python3-pyqt6" >&2; exit 1; }

mkdir -p "$BIN_DIR" "$APP_DIR" "$ICON_DIR"

# Rutas escapadas: %q para bash; comillas + escapes de la spec Desktop Entry para Exec=.
{
  printf '#!/usr/bin/env bash\n'
  printf 'export PYTHONPATH=%q"${PYTHONPATH:+:$PYTHONPATH}"\n' "$SRC"
  printf 'exec python3 -m tlc "$@"\n'
} > "$LAUNCHER"
chmod 755 "$LAUNCHER"

install -m 644 "$SRC/data/linux-total-commander.svg" "$ICON_DIR/linux-total-commander.svg"
desktop_string() {  # escapes de valor "string": \\ \n
  local v=${1//\\/\\\\}
  printf '%s' "${v//$'\n'/\\n}"
}
desktop_exec_arg() {  # argumento entre comillas: escapa " ` $ \ ; luego string y %
  local v=$1
  v=${v//\\/\\\\}; v=${v//\"/\\\"}; v=${v//\`/\\\`}; v=${v//\$/\\\$}
  v=$(desktop_string "\"$v\"")
  printf '%s' "${v//%/%%}"
}
EXEC_LINE="Exec=$(desktop_exec_arg "$LAUNCHER") %F"
TRYEXEC_LINE="TryExec=$(desktop_string "$LAUNCHER")"
while IFS= read -r line || [[ -n $line ]]; do
  case $line in
    Exec=*) printf '%s\n' "$EXEC_LINE" ;;
    TryExec=*) printf '%s\n' "$TRYEXEC_LINE" ;;
    *) printf '%s\n' "$line" ;;
  esac
done < "$SRC/linux-total-commander.desktop" > "$APP_DIR/linux-total-commander.desktop"
chmod 644 "$APP_DIR/linux-total-commander.desktop"

command -v update-desktop-database >/dev/null && update-desktop-database -q "$APP_DIR" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$DATA_HOME/icons/hicolor" 2>/dev/null || true

echo "Instalado:"
echo "  comando : $LAUNCHER"
echo "  menú    : $APP_DIR/linux-total-commander.desktop"
echo "  icono   : $ICON_DIR/linux-total-commander.svg"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "Aviso: $BIN_DIR no está en PATH (el menú de aplicaciones funciona igual).";; esac
