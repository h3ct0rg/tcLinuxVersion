"""Línea de comandos estilo Total Commander: parseo, clasificación, despacho e historial.

Lógica pura (sin Qt): el widget de MainWindow solo llama a parse()/execute() y usa History.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field

from tlc import terminal

TERMINAL_WORDS = {"terminal", "cmd", "term", "consola"}
CODE_WORDS = {"vscode", "code"}
# caracteres que exigen un shell real (tuberías, redirecciones, variables, comodines, ~ …)
SHELL_META = set("|;&<>$`*?[]{}()~!\n")
HISTORY_MAX = 50

HELP = """\
Ctrl+E         Ir a la línea de comandos (Esc vuelve al panel; ↑/↓ historial)
Ctrl+Enter     Insertar el nombre del elemento actual en la línea de comandos
  Internos: terminal|cmd|term|consola, vscode|code [args], cd <ruta>
"""

NOOP, TERMINAL, CD, EXEC, SHELL, ERROR = "noop", "terminal", "cd", "exec", "shell", "error"


@dataclass
class Action:
    kind: str
    argv: list[str] = field(default_factory=list)
    path: str = ""      # destino de cd
    text: str = ""      # línea original (para sh -c)
    message: str = ""   # error


def has_shell_meta(text: str) -> bool:
    return any(c in SHELL_META for c in text)


def resolve_dir(arg: str | None, cwd: str) -> str:
    if not arg:
        return os.path.expanduser("~")
    p = os.path.expanduser(os.path.expandvars(arg))
    return os.path.normpath(os.path.join(cwd, p))


def _find_program(prog: str, cwd: str) -> str | None:
    if "/" in prog:
        p = os.path.normpath(os.path.join(cwd, os.path.expanduser(prog)))
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    return shutil.which(prog)


def parse(text: str, cwd: str) -> Action:
    """Clasifica la línea: vacío, interno (terminal/cd/code), argv sin shell, sh -c o error."""
    text = text.strip()
    if not text:
        return Action(NOOP)
    try:
        tokens = shlex.split(text)
    except ValueError as e:
        return Action(ERROR, message=f"Error de sintaxis en el comando: {e}")
    if not tokens:
        return Action(NOOP)
    head = tokens[0].lower()
    if head in TERMINAL_WORDS and len(tokens) == 1:
        return Action(TERMINAL)
    if head == "cd":
        if len(tokens) > 2:
            return Action(ERROR, message="cd: demasiados argumentos")
        path = resolve_dir(tokens[1] if len(tokens) > 1 else None, cwd)
        if not os.path.isdir(path):
            return Action(ERROR, message=f"No existe la carpeta: {path}")
        return Action(CD, path=path)
    if head in CODE_WORDS:
        exe = shutil.which("code")
        if not exe:
            return Action(ERROR, message="VS Code no está instalado: no se encontró «code» en el PATH.")
        return Action(EXEC, argv=[exe, *(tokens[1:] or [cwd])])
    if has_shell_meta(text):
        return Action(SHELL, argv=["/bin/sh", "-c", "--", text], text=text)  # -- : texto que empieza por '-'
    exe = _find_program(tokens[0], cwd)
    if not exe:
        return Action(ERROR, message=f"Comando no encontrado: {tokens[0]}")
    return Action(EXEC, argv=[exe, *tokens[1:]])


def spawn(argv: list[str], cwd: str) -> None:
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    terminal.reap(proc)


def execute(action: Action, cwd: str, navigate=None) -> str | None:
    """Ejecuta la acción. Devuelve None si se ejecutó, un mensaje de error, o "" si falló pero el
    error ya lo mostró otro (navigate del panel avisa por sí mismo)."""
    if action.kind == ERROR:
        return action.message
    try:
        if action.kind == TERMINAL:
            terminal.open_terminal(cwd)
        elif action.kind == CD:
            if navigate is not None and navigate(action.path) is False:
                return ""
        elif action.kind in (EXEC, SHELL):
            spawn(action.argv, cwd)
    except (OSError, ValueError) as e:
        return f"No se pudo ejecutar el comando:\n{getattr(e, 'strerror', None) or e}"
    return None


def load_history(value) -> list[str]:
    """Normaliza lo leído de QSettings: str → [str] si no está vacío; lista → solo los str."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [x for x in value if isinstance(x, str) and x.strip()]
    return []


class History:
    """Historial sin duplicados consecutivos, limitado a HISTORY_MAX, navegable con ↑/↓."""

    def __init__(self, items=None, limit: int = HISTORY_MAX):
        self.limit = limit
        self.items: list[str] = load_history(items)[-limit:]
        self.reset()

    def reset(self):
        self.pos = len(self.items)
        self.draft = ""

    def add(self, cmd: str):
        cmd = cmd.strip()
        if cmd and (not self.items or self.items[-1] != cmd):
            self.items.append(cmd)
            del self.items[:-self.limit]
        self.reset()

    def prev(self, current: str) -> str | None:
        if not self.items or self.pos == 0:
            return None
        if self.pos == len(self.items):
            self.draft = current
        self.pos -= 1
        return self.items[self.pos]

    def next(self) -> str | None:
        if self.pos >= len(self.items):
            return None
        self.pos += 1
        return self.draft if self.pos == len(self.items) else self.items[self.pos]
