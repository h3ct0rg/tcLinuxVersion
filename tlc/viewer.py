"""Visor interno (F3) para texto e imágenes."""
from __future__ import annotations

import os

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


def read_text(path: str, limit: int = MAX_TEXT) -> tuple[str, bool, bool]:
    """(texto, truncado, binario)."""
    with open(path, "rb") as f:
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
        if is_image(path):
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
