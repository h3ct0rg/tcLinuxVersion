"""Detección y lanzamiento del emulador de terminal con el cwd correcto."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import threading

KNOWN = ["gnome-terminal", "konsole", "xfce4-terminal", "tilix", "kgx", "ptyxis", "alacritty", "kitty", "xterm"]


def _flavor(prog: str) -> str:
    base = os.path.basename(os.path.realpath(shutil.which(prog) or prog))
    for k in KNOWN:
        if base.startswith(k):
            return k
    return base


def find_terminal() -> str | None:
    env = os.environ.get("TERMINAL")
    if env and shutil.which(env):
        return env
    if shutil.which("x-terminal-emulator"):
        fl = _flavor("x-terminal-emulator")
        if fl in KNOWN and shutil.which(fl):
            return fl  # usar el binario real para pasar flags nativos
        return "x-terminal-emulator"
    for t in KNOWN:
        if shutil.which(t):
            return t
    return None


def terminal_command(prog: str, cwd: str, cmd: list[str] | None = None) -> list[str]:
    fl = _flavor(prog)
    if fl == "gnome-terminal":
        argv = [prog, f"--working-directory={cwd}"]
        return argv + (["--", *cmd] if cmd else [])
    if fl == "ptyxis":
        # -d/--working-directory solo se aplica con --tab, --new-window o -x; sin ellos ptyxis
        # se limita a traer al frente la ventana ya abierta (con su propio cwd).
        if cmd:
            return [prog, f"--working-directory={cwd}", "-x", shlex.join(cmd)]
        return [prog, "--new-window", f"--working-directory={cwd}"]
    if fl == "kgx":
        argv = [prog, f"--working-directory={cwd}"]
        return argv + (["--", *cmd] if cmd else [])
    if fl == "konsole":
        return [prog, "--workdir", cwd] + (["-e", *cmd] if cmd else [])
    if fl == "xfce4-terminal":
        return [prog, f"--working-directory={cwd}"] + (["-x", *cmd] if cmd else [])
    if fl == "tilix":
        return [prog, "-w", cwd] + (["-e", shlex.join(cmd)] if cmd else [])
    if fl in ("alacritty", "kitty"):
        if fl == "alacritty":
            return [prog, "--working-directory", cwd] + (["-e", *cmd] if cmd else [])
        return [prog, "--directory", cwd] + (cmd or [])
    return [prog] + (["-e", *cmd] if cmd else [])


def reap(proc) -> None:
    """Recoge al hijo en un hilo daemon para que no quede zombi."""
    threading.Thread(target=proc.wait, daemon=True).start()


def open_terminal(cwd: str, cmd: list[str] | None = None) -> None:
    prog = find_terminal()
    if not prog:
        raise OSError("No se encontró un emulador de terminal")
    proc = subprocess.Popen(
        terminal_command(prog, cwd, cmd), cwd=cwd, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    reap(proc)
