"""Ventana principal: dos paneles, menús, atajos y botonera F3–F8."""
from __future__ import annotations

import os
from functools import partial

import shlex

from PyQt6.QtCore import QByteArray, QEvent, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPushButton, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from tlc import APP_NAME, __version__, cmdline, dialogs, fileops, terminal, utils
from tlc.panel import GNOME_MIME, Panel, local_paths, uri_mime
from tlc.viewer import ViewerDialog
from tlc.workers import OperationRunner


class CmdLineEdit(QLineEdit):
    """Línea de comandos: ↑/↓ historial, Esc vuelve al panel; las teclas de edición no disparan
    los atajos globales de la ventana (Supr, Backspace, + - *, letras…) y Tab no cambia el foco."""
    escapePressed = pyqtSignal()

    _EDIT_KEYS = (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Home, Qt.Key.Key_End,
                  Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)

    def __init__(self, history: cmdline.History, parent=None):
        super().__init__(parent)
        self.history = history
        self.blocked: set[QKeySequence] = set()  # atajos de la ventana que no se disparan desde aquí

    def event(self, ev):
        t = ev.type()
        if t == QEvent.Type.ShortcutOverride:
            if QKeySequence(ev.keyCombination()) in self.blocked:
                ev.accept()
                return True
            mods = ev.modifiers() & ~(Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.KeypadModifier)
            if mods == Qt.KeyboardModifier.NoModifier and (ev.key() in self._EDIT_KEYS or ev.text().isprintable()
                                                            and ev.text()):
                ev.accept()
                return True
        if t == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            return True  # sin cambio de panel ni de foco
        return super().event(ev)

    def keyPressEvent(self, ev):
        key = ev.key()
        if key == Qt.Key.Key_Escape:
            self.clear()
            self.history.reset()
            self.escapePressed.emit()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and not ev.modifiers():
            t = self.history.prev(self.text()) if key == Qt.Key.Key_Up else self.history.next()
            if t is not None:
                self.setText(t)
            return
        super().keyPressEvent(ev)


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None, left: str | None = None, right: str | None = None):
        super().__init__()
        self.settings = settings or QSettings("LinuxTotalCommander", "tlc")
        self.setWindowTitle(APP_NAME)
        self.runners: list[OperationRunner] = []
        self._closing = False
        self.viewers: list[ViewerDialog] = []
        s = self.settings
        show_hidden = s.value("show_hidden", False, type=bool)
        home = os.path.expanduser("~")

        def start(key, explicit):
            p = explicit or s.value(key, home, type=str)
            return p if p and os.path.isdir(p) else home

        self.left = Panel(start("left/path", left), show_hidden)
        self.right = Panel(start("right/path", right), show_hidden)
        self.panels = (self.left, self.right)
        try:
            hist = s.value("cmdline/history", [])
        except Exception:  # noqa: BLE001 — valor corrupto en el .conf
            hist = []
        self.cmd_history = cmdline.History(hist)
        for side, p in (("left", self.left), ("right", self.right)):
            cols = s.value(f"{side}/hidden_columns", [], type=list) or []
            p.set_hidden_columns([int(c) for c in cols])
            p.set_sort_state(s.value(f"{side}/sort_col", 0, type=int), s.value(f"{side}/sort_order", 0, type=int))
            p.activated.connect(self.set_active)
            p.switchRequested.connect(self.switch_panel)
            p.contextMenuRequested.connect(partial(self._context_menu, p))
            p.openFileRequested.connect(self.open_path)
            p.errorOccurred.connect(self.error)
            p.messageRequested.connect(lambda m: self.statusBar().showMessage(m, 5000))
            # en cola: el diálogo de confirmación no se abre dentro del bucle del arrastre
            p.dropRequested.connect(self.drop_transfer, Qt.ConnectionType.QueuedConnection)
            p.pathChanged.connect(lambda _path, p=p: p is getattr(self, "active", None) and self._update_cmd_label())
            p.view.nameToCmdline.connect(partial(self.insert_name_in_cmdline, p))
            p.view.typeToCmdline.connect(self.type_in_cmdline)
            p.view.cmdlineRunRequested.connect(self.run_cmdline)
            p.view.cmdlineClearRequested.connect(self.clear_cmdline)
            p.view.cmdline_pending = lambda: bool(self.cmd_edit.text().strip())

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.left)
        self.splitter.addWidget(self.right)
        self.splitter.setChildrenCollapsible(False)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(self.splitter, 1)
        lay.addLayout(self._build_cmdline())
        lay.addLayout(self._build_footer())
        self.setCentralWidget(central)
        self._build_actions()
        self._build_menus()

        geo = s.value("geometry")
        if isinstance(geo, (QByteArray, bytes)) and geo:
            self.restoreGeometry(geo)
        else:
            self.resize(1200, 750)
        self.active = self.left
        self.set_active(self.right if s.value("active", "left") == "right" else self.left)
        self.active.view.setFocus()

    # ------------------------------------------------------------ estructura
    def _build_footer(self):
        row = QHBoxLayout()
        row.setSpacing(2)
        self.footer_buttons = {}
        for key, text, slot in (
            ("F3", "Ver", self.view_file), ("F4", "Editar", self.edit_file),
            ("F5", "Copiar", self.copy_selected), ("F6", "Mover", self.move_selected),
            ("F7", "NuevaCarpeta", self.make_dir), ("F8", "Borrar", self.delete_selected),
            ("Alt+F4", "Salir", self.close),
        ):
            b = QPushButton(f"{key} {text}")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFlat(False)
            b.clicked.connect(lambda _c=False, f=slot: f())
            row.addWidget(b, 1)
            self.footer_buttons[key] = b
        return row

    def _build_cmdline(self):
        row = QHBoxLayout()
        row.setSpacing(4)
        self.cmd_label = QLabel()
        self.cmd_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.cmd_edit = CmdLineEdit(self.cmd_history)
        self.cmd_edit.setPlaceholderText("Comando: terminal, vscode, cd <ruta> o cualquier programa…  (Ctrl+E)")
        self.cmd_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # fuera de la cadena de Tab
        self.cmd_edit.setClearButtonEnabled(True)
        self.cmd_edit.returnPressed.connect(self.run_cmdline)
        self.cmd_edit.escapePressed.connect(lambda: self.active.view.setFocus())
        row.addWidget(self.cmd_label)
        row.addWidget(QLabel("›"))
        row.addWidget(self.cmd_edit, 1)
        return row

    def _update_cmd_label(self):
        if not hasattr(self, "cmd_label"):
            return
        path = self.active.path
        fm = self.cmd_label.fontMetrics()
        maxw = max(120, self.width() // 3)
        self.cmd_label.setText(fm.elidedText(path, Qt.TextElideMode.ElideMiddle, maxw))
        self.cmd_label.setToolTip(path)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "active"):
            self._update_cmd_label()

    def focus_cmdline(self):
        self.cmd_edit.setFocus()

    def run_cmdline(self):
        text = self.cmd_edit.text()
        panel = self.active
        action = cmdline.parse(text, panel.path)
        if action.kind == cmdline.NOOP:
            return
        err = cmdline.execute(action, panel.path, navigate=panel.navigate)
        if err is not None:
            if err:  # "" = el panel ya mostró el error
                self.error(err)
            return  # se conserva el texto para corregirlo
        self.cmd_history.add(text)
        self.cmd_edit.clear()
        panel.view.setFocus()

    def type_in_cmdline(self, text: str):
        """Texto tecleado en un panel: se añade al final de la línea y el foco pasa a ella."""
        self.cmd_edit.setFocus()
        self.cmd_edit.end(False)
        self.cmd_edit.insert(text)

    def clear_cmdline(self):
        self.cmd_edit.clear()
        self.cmd_history.reset()

    def insert_name_in_cmdline(self, panel):
        e = panel.current_entry()
        if e is None or e.is_parent:
            return
        cur = self.cmd_edit.text()
        sep = "" if not cur or cur.endswith(" ") else " "
        self.cmd_edit.setText(f"{cur}{sep}{shlex.quote(e.name)} ")

    def _act(self, text, slot, shortcut=None, checkable=False):
        a = QAction(text, self)
        if shortcut:
            seqs = shortcut if isinstance(shortcut, list) else [shortcut]
            a.setShortcuts([QKeySequence(x) for x in seqs])
            a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        a.setCheckable(checkable)
        if checkable:
            a.toggled.connect(slot)
        else:
            a.triggered.connect(lambda _c=False, f=slot: f())
        self.addAction(a)
        return a

    def _build_actions(self):
        A = self._act
        self.a_view = A("Ver", self.view_file, "F3")
        self.a_edit = A("Editar", self.edit_file, "F4")
        self.a_newfile = A("Nuevo archivo…", self.new_file, "Shift+F4")
        self.a_copy = A("Copiar…", self.copy_selected, "F5")
        self.a_move = A("Mover…", self.move_selected, "F6")
        self.a_rename = A("Renombrar…", self.rename_current, ["Shift+F6", "F2"])
        self.a_mkdir = A("Nueva carpeta…", self.make_dir, "F7")
        self.a_delete = A("Borrar (papelera)", self.delete_selected, ["F8", "Del"])
        self.a_delperm = A("Borrar permanentemente…", partial(self.delete_selected, True),
                           ["Shift+F8", "Shift+Del"])
        self.a_props = A("Propiedades", self.properties, "Alt+Return")
        self.a_compress = A("Comprimir…", self.compress, "Alt+F5")
        self.a_extract = A("Extraer…", self.extract, "Alt+F9")
        self.a_terminal = A("Abrir terminal aquí", self.open_terminal, "F9")
        self.a_cmdline = A("Línea de comandos", self.focus_cmdline, "Ctrl+E")
        self.a_quit = A("Salir", self.close, "Alt+F4")
        self.a_refresh = A("Refrescar", self.refresh_all, "Ctrl+R")
        self.a_dirsizes = A("Calcular tamaño de carpetas", lambda: self.active.compute_all_sizes(),
                            "Alt+Shift+Return")
        self.a_hidden = A("Mostrar ocultos", self.set_show_hidden, "Ctrl+H", checkable=True)
        self.a_hidden.blockSignals(True)
        self.a_hidden.setChecked(self.left.show_hidden)
        self.a_hidden.blockSignals(False)
        self.a_swap = A("Intercambiar paneles", self.swap_panels, "Ctrl+U")
        self.a_same = A("Misma carpeta en el otro panel", self.same_dir, "Alt+=")
        self.a_mark_all = A("Marcar todo", lambda: self.active.mark_all(), "Ctrl+A")
        self.a_unmark_all = A("Desmarcar todo", lambda: self.active.unmark_all(), "Ctrl+Shift+A")
        self.a_mark_pat = A("Marcar por patrón…", partial(self.mark_pattern, True), ["+", "Ctrl+="])
        self.a_unmark_pat = A("Desmarcar por patrón…", partial(self.mark_pattern, False), "-")
        self.a_invert = A("Invertir marcas", lambda: self.active.invert_marks(), "*")
        self.a_clip_copy = A("Copiar al portapapeles", partial(self.clipboard_put, False), "Ctrl+C")
        self.a_clip_cut = A("Cortar", partial(self.clipboard_put, True), "Ctrl+X")
        self.a_paste = A("Pegar", self.paste, "Ctrl+V")
        self.a_copy_path = A("Copiar ruta", self.copy_path, "Ctrl+Shift+C")
        self.a_edit_path = A("Editar ruta", self._focus_path, "Ctrl+L")
        self.a_drive_l = A("Unidad panel izquierdo", partial(self._drive_popup, 0), "Alt+F1")
        self.a_drive_r = A("Unidad panel derecho", partial(self._drive_popup, 1), "Alt+F2")
        self.a_help = A("Atajos de teclado", lambda: dialogs.show_text(self, "Atajos", dialogs.SHORTCUTS_HELP + cmdline.HELP), "F1")
        self.a_about = A("Acerca de", self.about)
        # con el foco en la línea de comandos no se borra ni se tocan marcas (F3–F7 siguen activos)
        for a in (self.a_delete, self.a_delperm, self.a_mark_all, self.a_unmark_all, self.a_mark_pat,
                  self.a_unmark_pat, self.a_invert):
            self.cmd_edit.blocked.update(a.shortcuts())

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&Archivo")
        for a in (self.a_view, self.a_edit, self.a_newfile, None, self.a_copy, self.a_move, self.a_rename,
                  self.a_mkdir, self.a_delete, self.a_delperm, None, self.a_compress, self.a_extract,
                  self.a_props, None, self.a_quit):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&Marcar")
        for a in (self.a_mark_all, self.a_unmark_all, self.a_mark_pat, self.a_unmark_pat, self.a_invert, None,
                  self.a_clip_copy, self.a_clip_cut, self.a_paste, self.a_copy_path):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&Comandos")
        for a in (self.a_terminal, self.a_cmdline, self.a_refresh, self.a_dirsizes, self.a_swap, self.a_same, self.a_edit_path,
                  self.a_drive_l, self.a_drive_r):
            m.addAction(a)
        m = mb.addMenu("&Ver")
        m.addAction(self.a_hidden)
        m = mb.addMenu("A&yuda")
        m.addAction(self.a_help)
        m.addAction(self.a_about)

    # ------------------------------------------------------------ paneles
    def set_active(self, panel: Panel):
        self.active = panel
        for p in self.panels:
            p.set_active(p is panel)
        self._update_cmd_label()

    @property
    def other(self) -> Panel:
        return self.right if self.active is self.left else self.left

    def switch_panel(self):
        target = self.other
        self.set_active(target)
        target.view.setFocus()

    def refresh_all(self):
        for p in self.panels:
            p.refresh()

    def set_show_hidden(self, on: bool):
        for p in self.panels:
            p.set_show_hidden(on)

    def swap_panels(self):
        lp, rp = self.left.path, self.right.path
        self.left.navigate(rp)
        self.right.navigate(lp)

    def same_dir(self):
        self.other.navigate(self.active.path)

    def _focus_path(self):
        self.active.path_edit.setFocus()
        self.active.path_edit.selectAll()

    def _drive_popup(self, i):
        p = self.panels[i]
        self.set_active(p)
        p.drive_combo.showPopup()

    def mark_pattern(self, mark: bool):
        title = "Marcar" if mark else "Desmarcar"
        pat, ok = QInputDialog.getText(self, title, "Patrón (p. ej. *.txt;*.md):", text="*")
        if ok:
            self.active.mark_pattern(pat, mark)

    # ------------------------------------------------------------ util
    def error(self, msg: str):
        QMessageBox.warning(self, APP_NAME, msg)

    def _current_file(self):
        e = self.active.current_entry()
        return None if e is None or e.is_parent else e

    def open_path(self, path: str):
        try:
            utils.open_default(path)
        except OSError as e:
            self.error(f"No se pudo abrir {path}:\n{e}")

    def open_with(self):
        e = self._current_file()
        if not e:
            return
        apps = utils.available_apps()
        cmd, ok = QInputDialog.getItem(self, "Abrir con…", f"Programa para abrir {e.name}:", apps, 0, True)
        if ok and cmd.strip():
            try:
                utils.open_with(cmd, e.path)
            except (OSError, ValueError) as ex:
                self.error(f"No se pudo ejecutar {cmd}:\n{ex}")

    def view_file(self):
        e = self._current_file()
        if not e:
            return
        if e.is_dir:
            self.active.navigate(e.path)
            return
        try:
            v = ViewerDialog(e.path, self)
        except Exception as ex:  # noqa: BLE001
            self.error(f"No se puede ver {e.path}:\n{ex}")
            return
        self.viewers = [x for x in self.viewers if x.isVisible()] + [v]
        v.show()

    def edit_file(self):
        e = self._current_file()
        if not e or e.is_dir:
            return
        try:
            utils.open_in_editor(e.path)
        except OSError as ex:
            self.error(f"No se pudo abrir el editor:\n{ex}")

    def open_terminal(self):
        try:
            terminal.open_terminal(self.active.path)
        except OSError as ex:
            self.error(str(ex))

    def about(self):
        QMessageBox.about(self, APP_NAME, f"<b>{APP_NAME}</b> {__version__}<br>"
                          "Gestor de archivos de doble panel estilo Total Commander.")

    # ------------------------------------------------------------ operaciones
    def run_op(self, title: str, func, refresh=None, select: tuple | None = None, on_success=None):
        def done(r: OperationRunner):
            if r in self.runners:
                self.runners.remove(r)
            for p in refresh or self.panels:
                p.refresh()
            if select:
                select[0].select_name(select[1])
            if r.exception:
                self.error(r.exception)
            elif r.errors:
                dialogs.show_errors(self, title, r.errors)
            elif r.cancelled:
                self.statusBar().showMessage(f"{title}: cancelado", 5000)
            else:
                self.statusBar().showMessage(f"{title}: completado", 3000)
                if on_success:
                    on_success()
            if self._closing and not self.runners:
                self.close()

        r = OperationRunner(self, title, func, done, ask_conflict=lambda s, d: dialogs.ask_overwrite(self, s, d))
        self.runners.append(r)
        r.start()
        return r

    def _transfer(self, move: bool):
        src_panel = self.active
        paths = src_panel.selected_paths()
        if not paths:
            return
        verb = "Mover" if move else "Copiar"
        what = f"«{os.path.basename(paths[0])}»" if len(paths) == 1 else f"{len(paths)} elementos"
        dest = self.other.path.rstrip("/") + "/"
        if self.other.path == src_panel.path and len(paths) == 1:
            dest = paths[0]  # mismo directorio: proponer nuevo nombre
        target = dialogs.TargetDialog.get(self, verb, f"{verb} {what} a:", dest,
                                          select_stem=dest == paths[0])
        if target is None:
            return
        self.start_transfer(paths, target, move, base_dir=src_panel.path)

    def start_transfer(self, paths, target, move, base_dir=None, on_success=None):
        verb = "Mover" if move else "Copiar"
        try:
            pairs = fileops.resolve_targets(paths, target, base_dir)
            fileops.validate_pairs(pairs, "move" if move else "copy")
        except fileops.FileOpError as e:
            self.error(str(e))
            return None
        fn = fileops.move_items if move else fileops.copy_items
        return self.run_op(verb, lambda ctl: fn(pairs, ctl), on_success=on_success)

    def drop_transfer(self, paths: list[str], target_dir: str, move: bool):
        """Soltar (desde un panel o desde otra aplicación): misma confirmación y flujo que F5/F6."""
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths:
            return None
        verb = "Mover" if move else "Copiar"
        what = f"«{os.path.basename(paths[0])}»" if len(paths) == 1 else f"{len(paths)} elementos"
        target = dialogs.TargetDialog.get(self, verb, f"{verb} {what} a:", target_dir.rstrip("/") + "/")
        if target is None:
            return None
        return self.start_transfer(paths, target, move, base_dir=target_dir)

    def copy_selected(self):
        self._transfer(False)

    def move_selected(self):
        self._transfer(True)

    def rename_current(self):
        e = self._current_file()
        if not e:
            return
        name, ok = QInputDialog.getText(self, "Renombrar", f"Nuevo nombre para «{e.name}»:",
                                        QLineEdit.EchoMode.Normal, e.name)
        if not ok or not name.strip() or name == e.name:
            return
        try:
            new = fileops.rename_item(e.path, name)
        except (OSError, fileops.FileOpError) as ex:
            self.error(f"No se pudo renombrar:\n{getattr(ex, 'strerror', None) or ex}")
            return
        self.refresh_all()
        self.active.select_name(os.path.basename(new))

    def make_dir(self):
        name, ok = QInputDialog.getText(self, "Nueva carpeta", "Nombre de la nueva carpeta:")
        if not ok or not name.strip():
            return
        try:
            path = fileops.make_dir(self.active.path, name)
        except (OSError, fileops.FileOpError) as ex:
            self.error(f"No se pudo crear la carpeta:\n{getattr(ex, 'strerror', None) or ex}")
            return
        self.active.refresh()
        self.active.select_name(os.path.relpath(path, self.active.path).split("/")[0])

    def new_file(self):
        name, ok = QInputDialog.getText(self, "Nuevo archivo", "Nombre del nuevo archivo:")
        if not ok or not name.strip():
            return
        try:
            path = fileops.create_file(self.active.path, name)
        except (OSError, fileops.FileOpError) as ex:
            self.error(f"No se pudo crear el archivo:\n{getattr(ex, 'strerror', None) or ex}")
            return
        self.active.refresh()
        self.active.select_name(os.path.basename(path))

    def delete_selected(self, permanent: bool = False):
        paths = self.active.selected_paths()
        if not paths:
            return
        ok, use_trash = dialogs.confirm_delete(self, paths, permanent)
        if not ok:
            return
        if use_trash and not permanent:
            self.run_op("Mover a la papelera", lambda ctl: fileops.trash_items(paths, ctl))
        else:
            self.run_op("Borrar permanentemente", lambda ctl: fileops.delete_permanent(paths, ctl))

    def properties(self):
        e = self.active.current_entry()
        path = self.active.path if e is None or e.is_parent else e.path
        try:
            dialogs.PropertiesDialog(self, path).exec()
        except OSError as ex:
            self.error(f"No se pueden leer las propiedades:\n{ex.strerror or ex}")

    def compress(self):
        paths = self.active.selected_paths()
        if not paths:
            return
        base = os.path.basename(paths[0]) if len(paths) == 1 else os.path.basename(self.active.path) or "archivo"
        base = fileops.archive_stem(base) if len(paths) == 1 and not os.path.isdir(paths[0]) else base
        res = dialogs.CompressDialog.get(self, os.path.join(self.other.path, base))
        if not res:
            return
        target, fmt = res
        if not os.path.isabs(target):
            target = os.path.join(self.active.path, target)
        self.run_op("Comprimir", lambda ctl: fileops.compress(paths, target, fmt, ctl))

    def extract(self):
        e = self._current_file()
        if not e or not fileops.is_archive(e.path):
            return
        dest = dialogs.TargetDialog.get(self, "Extraer", f"Extraer «{e.name}» en:",
                                        os.path.join(self.other.path, fileops.archive_stem(e.path)))
        if not dest:
            return
        dest = os.path.join(self.active.path, os.path.expanduser(dest))
        self.run_op("Extraer", lambda ctl: fileops.extract(e.path, dest, ctl))

    # ------------------------------------------------------------ portapapeles
    def clipboard_put(self, cut: bool):
        paths = self.active.selected_paths()
        if not paths:
            return
        QApplication.clipboard().setMimeData(uri_mime(paths, cut))
        self.statusBar().showMessage(f"{len(paths)} elemento(s) {'cortados' if cut else 'copiados'}", 3000)

    @staticmethod
    def clipboard_paths() -> tuple[list[str], bool]:
        md = QApplication.clipboard().mimeData()
        if md is None:
            return [], False
        paths = local_paths(md)[0]
        cut = False
        if md.hasFormat(GNOME_MIME):
            first = bytes(md.data(GNOME_MIME)).decode(errors="replace").split("\n", 1)[0].strip()
            cut = first == "cut"
        return [p for p in paths if p], cut

    def paste(self):
        paths, cut = self.clipboard_paths()
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths:
            return
        dest = self.active.path
        if not cut and all(os.path.dirname(p) == dest for p in paths):
            self.error("Los elementos ya están en esta carpeta.")
            return
        # con "cortar", el portapapeles se vacía solo si el movimiento termina sin errores
        self.start_transfer(paths, dest.rstrip("/") + "/", cut,
                            on_success=QApplication.clipboard().clear if cut else None)

    def copy_path(self):
        paths = self.active.selected_paths() or [self.active.path]
        QApplication.clipboard().setText("\n".join(paths))

    # ------------------------------------------------------------ menú contextual
    def _context_menu(self, panel: Panel, pos, on_item: bool):
        self.set_active(panel)
        menu = QMenu(self)
        if on_item:
            e = panel.current_entry()
            multi = len(panel.selected_paths()) > 1
            if not multi:
                menu.addAction("Abrir", panel.activate_current)
                if not e.is_dir:
                    menu.addAction("Abrir con…", self.open_with)
                    menu.addAction("Ver\tF3", self.view_file)
                    menu.addAction("Editar\tF4", self.edit_file)
                menu.addSeparator()
            menu.addAction("Copiar…\tF5", self.copy_selected)
            menu.addAction("Mover…\tF6", self.move_selected)
            if not multi:
                menu.addAction("Renombrar…\tShift+F6", self.rename_current)
            menu.addAction("Borrar\tF8", self.delete_selected)
            menu.addAction("Borrar permanentemente…\tShift+F8", partial(self.delete_selected, True))
            menu.addSeparator()
            menu.addAction("Copiar al portapapeles\tCtrl+C", partial(self.clipboard_put, False))
            menu.addAction("Cortar\tCtrl+X", partial(self.clipboard_put, True))
            menu.addAction("Copiar ruta", self.copy_path)
            menu.addSeparator()
            menu.addAction("Comprimir (zip/tar.gz)…", self.compress)
            if not multi and fileops.is_archive(e.path):
                menu.addAction("Extraer…", self.extract)
            menu.addSeparator()
            menu.addAction("Abrir terminal aquí", self.open_terminal)
            if not multi:
                menu.addAction("Propiedades\tAlt+Enter", self.properties)
        else:
            menu.addAction("Nueva carpeta…\tF7", self.make_dir)
            menu.addAction("Nuevo archivo…\tShift+F4", self.new_file)
            pa = menu.addAction("Pegar\tCtrl+V", self.paste)
            pa.setEnabled(bool(self.clipboard_paths()[0]))
            menu.addSeparator()
            menu.addAction("Abrir terminal aquí", self.open_terminal)
            menu.addAction("Refrescar\tCtrl+R", self.refresh_all)
            menu.addAction("Calcular tamaño de carpetas\tAlt+Shift+Enter", panel.compute_all_sizes)
            menu.addAction(self.a_hidden)
            menu.addSeparator()
            menu.addAction("Propiedades de la carpeta", lambda: self._props_of(panel.path))
        menu.exec(pos)

    def _props_of(self, path):
        try:
            dialogs.PropertiesDialog(self, path).exec()
        except OSError as ex:
            self.error(str(ex))

    # ------------------------------------------------------------ persistencia
    def save_settings(self):
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("show_hidden", self.a_hidden.isChecked())
        s.setValue("active", "right" if self.active is self.right else "left")
        s.setValue("cmdline/history", list(self.cmd_history.items))
        for side, p in (("left", self.left), ("right", self.right)):
            s.setValue(f"{side}/path", p.path)
            s.setValue(f"{side}/hidden_columns", [str(c) for c in p.hidden_columns()])
            col, order = p.sort_state()
            s.setValue(f"{side}/sort_col", col)
            s.setValue(f"{side}/sort_order", order)
        s.sync()

    def closeEvent(self, ev):
        running = [r for r in self.runners if r.thread.isRunning()]
        if running:
            if self._closing or QMessageBox.question(
                    self, APP_NAME, "Hay operaciones en curso. ¿Cancelarlas y salir?") \
                    == QMessageBox.StandardButton.Yes:
                for r in running:
                    r.cancel()
                    r.thread.wait(3000)
                if any(r.thread.isRunning() for r in running):
                    # no cerrar con un hilo vivo: se cerrará al terminar (ver run_op/done)
                    self._closing = True
                    self.statusBar().showMessage("Esperando a que terminen las operaciones para salir…")
                    ev.ignore()
                    return
            else:
                ev.ignore()
                return
        for p in self.panels:
            p.cancel_sizes()
        self.save_settings()
        super().closeEvent(ev)
