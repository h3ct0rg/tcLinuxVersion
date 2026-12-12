"""Visor interno (F3) para texto e imágenes."""
from __future__ import annotations

import os
import stat

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFontDatabase, QImageReader, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QScrollArea, QVBoxLayout,
)

MAX_TEXT = 4 * 1024 * 1024


def is_image(path: str) -> bool:
    try:
        return bool(QImageReader.imageFormat(path))
    except Exception:  # noqa: BLE001
        return False


def not_regular_reason(path: str) -> str | None:
    """Motivo por el que ``path`` no se puede ver (None si es un archivo regular).

    FIFO/socket/dispositivo nunca se abren: leerlos bloquearía la UI.
    """
    try:
        mode = os.stat(path).st_mode
    except OSError as e:
        return e.strerror or str(e)
    if stat.S_ISREG(mode):
        return None
    if stat.S_ISDIR(mode):
        return "Es una carpeta"
    return "No es un archivo regular (FIFO, socket o dispositivo)"


def read_text(path: str, limit: int = MAX_TEXT) -> tuple[str, bool, bool]:
    """(texto, truncado, binario)."""
    # O_NONBLOCK: abrir un FIFO no bloquea; fstat descarta lo que no sea regular
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"No es un archivo regular: {path}")
        data = f.read(limit + 1)
    truncated = len(data) > limit
    data = data[:limit]
    binary = b"\0" in data[:8192]
    if binary:
        data = data.replace(b"\0", b".")
    for enc in ("utf-8", "latin-1"):
        try:
            return data.decode(enc), truncated, binary
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace"), truncated, binary


class ViewerDialog(QDialog):
    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self.setWindowTitle(f"Visor — {path}")
        self.resize(900, 650)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        lay = QVBoxLayout(self)
        info = QLabel()
        lay.addWidget(info)
        reason = not_regular_reason(path)
        if reason is None and is_image(path):
            self.kind = "image"
            pm = QPixmap(path)
            self.label = QLabel()
            self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._pm = pm
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(self.label)
            lay.addWidget(area, 1)
            info.setText(f"{os.path.basename(path)} — {pm.width()}×{pm.height()} px")
            self._fit()
        else:
            self.kind = "text"
            try:
                if reason is not None:
                    raise OSError(reason)
                text, trunc, binary = read_text(path)
                note = []
                if trunc:
                    note.append(f"truncado a {MAX_TEXT // (1024 * 1024)} MB")
                if binary:
                    note.append("archivo binario")
                info.setText(os.path.basename(path) + (f"  ({', '.join(note)})" if note else ""))
            except OSError as e:
                text = ""
                info.setText(f"No se puede leer: {e.strerror or e}")
            self.text = QPlainTextEdit()
            self.text.setReadOnly(True)
            self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.text.setPlainText(text)
            lay.addWidget(self.text, 1)
            row = QHBoxLayout()
            wrap = QCheckBox("Ajustar líneas")
            wrap.toggled.connect(lambda on: self.text.setLineWrapMode(
                QPlainTextEdit.LineWrapMode.WidgetWidth if on else QPlainTextEdit.LineWrapMode.NoWrap))
            row.addWidget(wrap)
            row.addStretch(1)
            row.addWidget(QLabel("Esc/F3/Q: cerrar"))
            lay.addLayout(row)
        for key in ("Escape", "F3", "Q", "F10"):
            QShortcut(QKeySequence(key), self, activated=self.close)

    def _fit(self):
        if self.kind == "image" and not self._pm.isNull():
            w, h = max(self.width() - 40, 100), max(self.height() - 80, 100)
            pm = self._pm
            if pm.width() > w or pm.height() > h:
                pm = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            self.label.setPixmap(pm)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if getattr(self, "kind", None) == "image":
            self._fit()
