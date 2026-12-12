"""Diálogos: sobrescritura, confirmaciones, propiedades, destino, comprimir."""
from __future__ import annotations

import grp
import os
import pwd
import stat
import threading
import time

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QVBoxLayout,
)

from tlc.fileops import Conflict, tree_size
from tlc.utils import exact_size, human_size


def _fmt_time(t: float) -> str:
    return time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(t))


def _describe(path: str) -> str:
    try:
        st = os.lstat(path)
    except OSError:
        return path
    kind = "enlace" if stat.S_ISLNK(st.st_mode) else ("carpeta" if stat.S_ISDIR(st.st_mode) else "archivo")
    return f"{path}\n   {kind}, {exact_size(st.st_size)} bytes, {_fmt_time(st.st_mtime)}"


def ask_overwrite(parent, src: str, dst: str) -> Conflict:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("El archivo ya existe")
    box.setText("¿Sobrescribir el archivo existente?")
    box.setInformativeText(f"Destino:\n{_describe(dst)}\n\nCon:\n{_describe(src)}")
    yes = box.addButton("&Sí", QMessageBox.ButtonRole.YesRole)
    no = box.addButton("&No", QMessageBox.ButtonRole.NoRole)
    yall = box.addButton("&Todos", QMessageBox.ButtonRole.YesRole)
    nall = box.addButton("Ningu&no", QMessageBox.ButtonRole.NoRole)
    cancel = box.addButton("&Cancelar", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    return {yes: Conflict.OVERWRITE, no: Conflict.SKIP, yall: Conflict.OVERWRITE_ALL,
            nall: Conflict.SKIP_ALL}.get(clicked, Conflict.CANCEL)


class TargetDialog(QDialog):
    """Confirmación de copiar/mover con destino editable."""

    def __init__(self, parent, title: str, text: str, dest: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(text))
        self.edit = QLineEdit(dest)
        self.edit.setMinimumWidth(480)
        lay.addWidget(self.edit)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @staticmethod
    def get(parent, title, text, dest, select_stem: bool = False):
        d = TargetDialog(parent, title, text, dest)
        if select_stem:
            base = os.path.basename(dest)
            dot = base.rfind(".")
            start = len(dest) - len(base)
            d.edit.setSelection(start, (dot if dot > 0 else len(base)))
        return d.edit.text() if d.exec() == QDialog.DialogCode.Accepted else None


def confirm_delete(parent, paths: list[str], permanent: bool) -> tuple[bool, bool]:
    """Devuelve (aceptado, usar_papelera)."""
    box = QMessageBox(parent)
    n = len(paths)
    what = os.path.basename(paths[0]) if n == 1 else f"{n} elementos"
    if permanent:
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("Borrar permanentemente")
        box.setText(f"¿BORRAR PERMANENTEMENTE {what}?\n\nEsta acción NO se puede deshacer.")
    else:
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Borrar")
        box.setText(f"¿Borrar {what}?")
    if n > 1:
        box.setDetailedText("\n".join(paths[:500]))
    cb = None
    if not permanent:
        cb = QCheckBox("Mover a la papelera (recomendado)")
        cb.setChecked(True)
        box.setCheckBox(cb)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No if permanent else QMessageBox.StandardButton.Yes)
    ok = box.exec() == QMessageBox.StandardButton.Yes
    use_trash = (cb.isChecked() if cb else False)
    if ok and not permanent and not use_trash:
        ok = QMessageBox.warning(
            parent, "Borrar permanentemente", f"Se borrará {what} sin pasar por la papelera. ¿Continuar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
    return ok, use_trash


def show_errors(parent, title: str, errors: list[tuple[str, str]]):
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(f"Se produjeron {len(errors)} error(es).")
    box.setInformativeText("\n".join(f"{p}: {m}" for p, m in errors[:8]))
    box.setDetailedText("\n".join(f"{p}: {m}" for p, m in errors))
    box.exec()


class _SizeThread(QThread):
    result = pyqtSignal(object)

    def __init__(self, path):
        super().__init__()
        self.path = path
        self.stop = threading.Event()

    def run(self):
        self.result.emit(tree_size(self.path, self.stop))


class PropertiesDialog(QDialog):
    def __init__(self, parent, path: str):
        super().__init__(parent)
        self.setWindowTitle(f"Propiedades — {os.path.basename(path) or path}")
        self.path = path
        form = QFormLayout()
        st = os.lstat(path)
        mode = st.st_mode
        kind = ("Enlace simbólico" if stat.S_ISLNK(mode) else "Carpeta" if stat.S_ISDIR(mode)
                else "Archivo" if stat.S_ISREG(mode) else "Especial")
        name = QLineEdit(os.path.basename(path) or path)
        name.setReadOnly(True)
        form.addRow("Nombre:", name)
        loc = QLineEdit(os.path.dirname(path))
        loc.setReadOnly(True)
        form.addRow("Ubicación:", loc)
        form.addRow("Tipo:", QLabel(kind))
        if stat.S_ISLNK(mode):
            try:
                form.addRow("Apunta a:", QLabel(os.readlink(path)))
            except OSError:
                pass
        self.size_label = QLabel()
        form.addRow("Tamaño:", self.size_label)
        try:
            owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            owner = str(st.st_uid)
        try:
            group = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            group = str(st.st_gid)
        form.addRow("Permisos:", QLabel(f"{stat.filemode(mode)}  ({oct(stat.S_IMODE(mode))[2:].zfill(4)})"))
        form.addRow("Propietario:", QLabel(f"{owner} : {group}"))
        form.addRow("Modificado:", QLabel(_fmt_time(st.st_mtime)))
        form.addRow("Accedido:", QLabel(_fmt_time(st.st_atime)))
        form.addRow("Cambio de estado:", QLabel(_fmt_time(st.st_ctime)))
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)
        self._thread = None
        if stat.S_ISDIR(mode):
            self.size_label.setText("Calculando…")
            self._thread = _SizeThread(path)
            self._thread.result.connect(self._on_size)
            self._thread.start()
        else:
            self.size_label.setText(f"{human_size(st.st_size)} ({exact_size(st.st_size)} bytes)")
        self.finished.connect(self._stop)

    def _on_size(self, res):
        b, f, d = res
        self.size_label.setText(
            f"{human_size(b)} ({exact_size(b)} bytes) — {f} archivos, {max(d - 1, 0)} subcarpetas")

    def _stop(self, *_):
        if self._thread is not None:
            self._thread.stop.set()
            self._thread.wait(3000)


class CompressDialog(QDialog):
    def __init__(self, parent, default_path: str):
        super().__init__(parent)
        self.setWindowTitle("Comprimir")
        form = QFormLayout(self)
        self.fmt = QComboBox()
        self.fmt.addItems(["zip", "tar.gz"])
        self.edit = QLineEdit(default_path + ".zip")
        self.edit.setMinimumWidth(460)
        self._base = default_path
        self.fmt.currentTextChanged.connect(self._fmt_changed)
        form.addRow("Formato:", self.fmt)
        form.addRow("Archivo:", self.edit)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _fmt_changed(self, fmt):
        t = self.edit.text()
        for suf in (".zip", ".tar.gz"):
            if t.endswith(suf):
                t = t[: -len(suf)]
        self.edit.setText(t + "." + fmt)

    @staticmethod
    def get(parent, default_path):
        d = CompressDialog(parent, default_path)
        if d.exec() == QDialog.DialogCode.Accepted:
            return d.edit.text().strip(), d.fmt.currentText()
        return None


SHORTCUTS_HELP = """\
Tab            Cambiar de panel
Enter          Abrir carpeta / archivo (xdg-open)
Teclear texto  En un panel va a la línea de comandos (salvo Espacio y + - *)
Enter / Esc    Con texto en la línea de comandos: ejecutarla / limpiarla
Backspace      Subir un nivel
Alt+← / Alt+→  Historial atrás / adelante
Insert/Espacio Marcar/desmarcar y bajar (Espacio en carpeta: calcula su tamaño)
Alt+Shift+Enter  Calcular tamaño de todas las carpetas
Shift+↑/↓      Marcar moviendo el cursor
Ctrl+click     Marcar con el ratón
Ctrl+A         Marcar todo        Ctrl+Shift+A  Desmarcar todo
+ / - / *      Marcar patrón / Desmarcar patrón / Invertir
F3             Ver (visor interno)
F4             Editar ($VISUAL / $EDITOR)
Shift+F4       Nuevo archivo
F5             Copiar al otro panel
F6             Mover al otro panel     Shift+F6  Renombrar
F7             Nueva carpeta
F8 / Supr      Borrar (papelera)
Shift+F8 / Shift+Supr   Borrar permanentemente
Ctrl+C / Ctrl+X / Ctrl+V  Copiar / Cortar / Pegar (portapapeles)
Alt+Enter      Propiedades
F9             Abrir terminal aquí
Ctrl+R         Refrescar         Ctrl+H  Mostrar ocultos
Ctrl+U         Intercambiar paneles
Ctrl+L         Editar ruta       Alt+F1/Alt+F2  Unidad izq./der.
Alt+F4         Salir
"""


def show_text(parent, title: str, text: str):
    d = QDialog(parent)
    d.setWindowTitle(title)
    lay = QVBoxLayout(d)
    te = QPlainTextEdit(text)
    te.setReadOnly(True)
    f = te.font()
    f.setFamily("monospace")
    te.setFont(f)
    te.setMinimumSize(560, 460)
    lay.addWidget(te)
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    bb.rejected.connect(d.reject)
    lay.addWidget(bb)
    d.exec()
