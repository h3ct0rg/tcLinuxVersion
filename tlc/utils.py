"""Utilidades: formato de tamaños y lanzamiento de programas externos."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess

from tlc import terminal

TERMINAL_EDITORS = {"vi", "vim", "nvim", "nano", "emacs", "micro", "joe", "ne", "mcedit", "hx", "kak", "pico"}
GUI_EDITORS = ["gnome-text-editor", "gedit", "kate", "mousepad", "xed", "pluma", "featherpad", "code"]
OPEN_WITH_CANDIDATES = [
    "gnome-text-editor", "gedit", "code", "kate", "eog", "loupe", "evince", "papers", "vlc", "totem",
    "celluloid", "libreoffice", "gimp", "inkscape", "firefox", "chromium", "nautilus", "file-roller",
]


def human_size(n: int) -> str:
    if n is None or n < 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    f = float(n)
    for u in units:
        if f < 1024 or u == units[-1]:
            return f"{int(f)} {u}" if u == "B" else f"{f:.1f} {u}"
        f /= 1024
    return str(n)


def exact_size(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def launch(argv: list[str], cwd: str | None = None) -> None:
    """Lanza un proceso desacoplado. Lanza OSError si no se puede ejecutar."""
    subprocess.Popen(
        argv, cwd=cwd or None, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )


def open_default(path: str) -> None:
    opener = shutil.which("xdg-open") or shutil.which("gio")
    if not opener:
        raise OSError("No se encontró xdg-open")
    argv = [opener, path] if opener.endswith("xdg-open") else [opener, "open", path]
    launch(argv, cwd=os.path.dirname(path) or None)


def open_with(command: str, path: str) -> None:
    argv = shlex.split(command)
    if not argv:
        raise OSError("Comando vacío")
    launch(argv + [path], cwd=os.path.dirname(path) or None)


def available_apps() -> list[str]:
    return [a for a in OPEN_WITH_CANDIDATES if shutil.which(a)]


def editor_command(path: str, env=None) -> tuple[list[str], bool]:
    """(argv, necesita_terminal) para editar ``path``."""
    env = os.environ if env is None else env
    editor = env.get("VISUAL") or env.get("EDITOR")
    if editor:
        argv = shlex.split(editor) + [path]
        return argv, os.path.basename(argv[0]) in TERMINAL_EDITORS
    for ed in GUI_EDITORS:
        if shutil.which(ed):
            return [ed, path], False
    return ["xdg-open", path], False


def open_in_editor(path: str) -> None:
    argv, needs_term = editor_command(path)
    cwd = os.path.dirname(path) or None
    if needs_term:
        terminal.open_terminal(cwd or os.getcwd(), argv)
    else:
        launch(argv, cwd=cwd)
