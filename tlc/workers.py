"""Ejecución de operaciones de archivo en un QThread con progreso cancelable."""
from __future__ import annotations

import os
import threading
import traceback

from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QProgressDialog

from tlc.fileops import Conflict, FileOpError, OpCancelled, OpControl, Throttle


class OpThread(QThread):
    progressed = pyqtSignal(object, object, str)
    conflictAsked = pyqtSignal(str, str)

    def __init__(self, func, parent=None):
        super().__init__(parent)
        self.func = func
        self.ctl = OpControl(progress=Throttle(self._emit_progress), conflict=self._ask_conflict)
        self.cancelled = False
        self.exception: str | None = None
        self._answer = None
        self._event = threading.Event()

    def _emit_progress(self, done, total, current):
        self.progressed.emit(done, total, current)

    def _ask_conflict(self, src, dst):
        self._answer = None
        self._event.clear()
        self.conflictAsked.emit(src, dst)
        while not self._event.wait(0.1):
            if self.ctl.cancelled:
                return Conflict.CANCEL
        return self._answer

    def answer(self, ans: Conflict):
        self._answer = ans
        self._event.set()

    def run(self):
        try:
            self.func(self.ctl)
        except OpCancelled:
            self.cancelled = True
        except FileOpError as e:
            self.exception = str(e)
        except Exception as e:  # noqa: BLE001 - nunca romper la app
            self.exception = f"{e}\n\n{traceback.format_exc(limit=3)}"


class OperationRunner(QObject):
    """Lanza ``func(ctl)`` en un hilo; muestra progreso; llama on_done(runner)."""

    finished = pyqtSignal(object)

    def __init__(self, parent_widget, title: str, func, on_done=None, ask_conflict=None):
        super().__init__(parent_widget)
        self.parent_widget = parent_widget
        self.title = title
        self.on_done = on_done
        self.ask_conflict = ask_conflict
        self.thread = OpThread(func)
        self.ctl = self.thread.ctl
        self.dialog = QProgressDialog(title, "Cancelar", 0, 1000, parent_widget)
        self.dialog.setWindowTitle(title)
        self.dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.dialog.setMinimumDuration(400)
        self.dialog.setAutoClose(False)
        self.dialog.setAutoReset(False)
        self.dialog.setValue(0)
        self.dialog.canceled.connect(self.cancel)
        self.thread.progressed.connect(self._on_progress)
        self.thread.conflictAsked.connect(self._on_conflict)
        self.thread.finished.connect(self._on_finished)

    def start(self):
        self.thread.start()
        return self

    def cancel(self):
        self.ctl.cancel()
        self.dialog.setLabelText("Cancelando…")

    def _on_progress(self, done, total, current):
        if self.ctl.cancelled:
            return
        val = int(done * 1000 / total) if total else 0
        self.dialog.setValue(max(0, min(val, 1000)))
        name = os.path.basename(current) or current
        self.dialog.setLabelText(f"{self.title}\n{name}")

    def _on_conflict(self, src, dst):
        if self.ask_conflict is None:
            self.thread.answer(Conflict.SKIP)
            return
        try:
            ans = self.ask_conflict(src, dst)
        except Exception:  # noqa: BLE001
            ans = Conflict.CANCEL
        self.thread.answer(ans)

    def _on_finished(self):
        self.dialog.close()
        if self.on_done:
            self.on_done(self)
        self.finished.emit(self)
        self.thread.deleteLater()
        self.deleteLater()

    @property
    def errors(self):
        return self.ctl.errors

    @property
    def cancelled(self):
        return self.thread.cancelled

    @property
    def exception(self):
        return self.thread.exception
