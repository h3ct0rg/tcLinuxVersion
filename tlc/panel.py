"""Panel de archivos: selector de unidad, ruta, lista (modelo propio) y estado."""
from __future__ import annotations

import fnmatch
import os
import stat
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, unquote_to_bytes, urlsplit

from PyQt6.QtCore import (
    QAbstractTableModel, QEvent, QMimeData, QObject, QFileSystemWatcher, QModelIndex, QPoint, QSize, Qt,
    QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import QAction, QBrush, QColor, QDrag, QFont, QGuiApplication, QKeyEvent
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QStyle,
    QToolButton, QTreeView, QVBoxLayout, QWidget,
)

from tlc import drives as drv
from tlc.fileops import is_inside, tree_size
from tlc.utils import exact_size, human_size

COLUMNS = ["Nombre", "Ext", "Tamaño", "Fecha", "Atrib"]
COL_NAME, COL_EXT, COL_SIZE, COL_DATE, COL_ATTR = range(5)
GNOME_MIME = "x-special/gnome-copied-files"


def file_uri(path: str) -> str:
    """URI file:// con los bytes reales del nombre (válido también para nombres no UTF-8)."""
    return "file://" + quote(os.fsencode(path))


def uri_mime(paths: list[str], cut: bool = False) -> QMimeData:
    """QMimeData con text/uri-list + x-special/gnome-copied-files + texto (portapapeles y arrastre)."""
    md = QMimeData()
    md.setUrls([QUrl.fromEncoded(file_uri(p).encode("ascii")) for p in paths])
    gnome = ("cut" if cut else "copy") + "".join("\n" + file_uri(p) for p in paths)
    md.setData(GNOME_MIME, gnome.encode())
    md.setText("\n".join(paths).encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
    return md


def local_paths(md: QMimeData | None) -> tuple[list[str], int]:
    """(rutas locales, nº de URLs no locales) de un QMimeData con text/uri-list."""
    if md is None or not md.hasUrls():
        return [], 0
    paths, ignored = [], 0
    for u in md.urls():
        p = ""
        if u.isLocalFile():
            parts = urlsplit(bytes(u.toEncoded()).decode("ascii", "replace"))
            p = os.fsdecode(unquote_to_bytes(parts.path)) if parts.path else ""
        if p:
            paths.append(os.path.normpath(p))
        else:
            ignored += 1
    return paths, ignored


@dataclass
class Entry:
    name: str
    path: str
    is_dir: bool = False
    is_link: bool = False
    broken: bool = False
    size: int = 0
    mtime: float = 0.0
    mode: int = 0
    is_parent: bool = False

    @property
    def stem_ext(self) -> tuple[str, str]:
        if self.is_dir or self.is_parent:
            return self.name, ""
        dot = self.name.rfind(".")
        if dot <= 0:
            return self.name, ""
        return self.name[:dot], self.name[dot + 1:]

    @property
    def hidden(self) -> bool:
        return self.name.startswith(".") and not self.is_parent


def list_dir(path: str, show_hidden: bool = False) -> list[Entry]:
    """Lista ``path`` (sin '..'). Lanza OSError si no se puede leer."""
    out = []
    with os.scandir(path) as it:
        for e in it:
            if not show_hidden and e.name.startswith("."):
                continue
            try:
                lst = e.stat(follow_symlinks=False)
            except OSError:
                continue
            is_link = stat.S_ISLNK(lst.st_mode)
            st, broken = lst, False
            if is_link:
                try:
                    st = os.stat(e.path)
                except OSError:
                    broken = True
            is_dir = stat.S_ISDIR(st.st_mode)
            out.append(Entry(e.name, e.path, is_dir, is_link, broken,
                             -1 if is_dir else st.st_size, st.st_mtime, lst.st_mode))
    return out


class FileModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: list[Entry] = []
        self.marked: set[str] = set()
        self.sort_col = COL_NAME
        self.sort_order = Qt.SortOrder.AscendingOrder
        self._icons = None
        # tamaños de carpeta calculados (Espacio / Alt+Shift+Enter): nombre -> bytes, None = calculando
        self.dir_sizes: dict[str, int | None] = {}
        self.drop_row = -1  # carpeta resaltada como destino de arrastre

    def set_drop_row(self, row: int):
        if row == self.drop_row:
            return
        old, self.drop_row = self.drop_row, row
        for r in (old, row):
            if 0 <= r < len(self.entries):
                self.dataChanged.emit(self.index(r, 0), self.index(r, len(COLUMNS) - 1))

    def size_of(self, e: Entry) -> int:
        """Tamaño conocido (archivo o carpeta calculada); -1 si desconocido."""
        if e.is_dir:
            v = self.dir_sizes.get(e.name)
            return v if isinstance(v, int) else -1
        return e.size

    # ---- datos
    def set_entries(self, entries: list[Entry]):
        self.beginResetModel()
        self.entries = self._sorted(entries)
        names = {e.name for e in entries}
        self.marked &= names
        self.dir_sizes = {k: v for k, v in self.dir_sizes.items() if k in names}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def _icon(self, e: Entry):
        if self._icons is None:
            s = QApplication.style()
            self._icons = {
                "dir": s.standardIcon(QStyle.StandardPixmap.SP_DirIcon),
                "dirlink": s.standardIcon(QStyle.StandardPixmap.SP_DirLinkIcon),
                "file": s.standardIcon(QStyle.StandardPixmap.SP_FileIcon),
                "filelink": s.standardIcon(QStyle.StandardPixmap.SP_FileLinkIcon),
                "up": s.standardIcon(QStyle.StandardPixmap.SP_FileDialogToParent),
            }
        if e.is_parent:
            return self._icons["up"]
        if e.is_dir:
            return self._icons["dirlink" if e.is_link else "dir"]
        return self._icons["filelink" if e.is_link else "file"]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.entries):
            return None
        e = self.entries[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_NAME:
                return e.stem_ext[0]
            if e.is_parent:
                return "<UP>" if col == COL_SIZE else ""
            if col == COL_EXT:
                return e.stem_ext[1]
            if col == COL_SIZE:
                if e.is_dir:
                    if e.name in self.dir_sizes:
                        v = self.dir_sizes[e.name]
                        return "…" if v is None else exact_size(v)
                    return "<DIR>"
                return exact_size(e.size)
            if col == COL_DATE:
                return time.strftime("%d/%m/%Y %H:%M", time.localtime(e.mtime))
            if col == COL_ATTR:
                return stat.filemode(e.mode)
        elif role == Qt.ItemDataRole.DecorationRole and col == COL_NAME:
            return self._icon(e)
        elif role == Qt.ItemDataRole.ForegroundRole:
            if e.name in self.marked:
                return QBrush(QColor("#d00000"))
            if e.broken:
                return QBrush(QColor("#a05000"))
            if e.hidden:
                return QBrush(QColor("#808080"))
        elif role == Qt.ItemDataRole.BackgroundRole and index.row() == self.drop_row:
            c = QApplication.palette().highlight().color()
            c.setAlpha(110)
            return QBrush(c)
        elif role == Qt.ItemDataRole.FontRole:
            if e.name in self.marked or (e.is_dir and not e.is_parent):
                f = QFont()
                f.setBold(e.name in self.marked)
                return f
        elif role == Qt.ItemDataRole.ToolTipRole:
            tip = e.path
            if e.is_link:
                try:
                    tip += " → " + os.readlink(e.path)
                except OSError:
                    pass
            return tip
        elif role == Qt.ItemDataRole.TextAlignmentRole and col == COL_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    # ---- ordenación (".." arriba, carpetas primero)
    def _key(self, e: Entry):
        n = e.name.lower()
        c = self.sort_col
        if c == COL_EXT:
            return (e.stem_ext[1].lower(), n)
        if c == COL_SIZE:
            return (self.size_of(e), n)
        if c == COL_DATE:
            return (e.mtime, n)
        if c == COL_ATTR:
            return (stat.filemode(e.mode), n)
        return (n, e.name)

    def _sorted(self, entries):
        rev = self.sort_order == Qt.SortOrder.DescendingOrder
        parent = [e for e in entries if e.is_parent]
        dirs = sorted((e for e in entries if e.is_dir and not e.is_parent), key=self._key, reverse=rev)
        files = sorted((e for e in entries if not e.is_dir), key=self._key, reverse=rev)
        return parent + dirs + files

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        self.sort_col, self.sort_order = column, order
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        keys = [(self.entries[i.row()].name, i.column()) for i in old if i.row() < len(self.entries)]
        self.entries = self._sorted(self.entries)
        rows = {e.name: r for r, e in enumerate(self.entries)}
        new = [self.index(rows.get(n, 0), c) for n, c in keys]
        if len(new) == len(old):
            self.changePersistentIndexList(old, new)
        self.layoutChanged.emit()

    # ---- marcas
    def row_of(self, name: str) -> int:
        for r, e in enumerate(self.entries):
            if e.name == name:
                return r
        return -1

    def toggle_mark(self, row: int):
        if 0 <= row < len(self.entries) and not self.entries[row].is_parent:
            n = self.entries[row].name
            self.marked.symmetric_difference_update({n})
            self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def set_marks(self, names: set[str]):
        self.marked = {n for n in names if n != ".."}
        if self.entries:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.entries) - 1, len(COLUMNS) - 1))


class FileView(QTreeView):
    switchRequested = pyqtSignal()
    activateRequested = pyqtSignal()
    upRequested = pyqtSignal()
    markToggled = pyqtSignal()
    sizeRequested = pyqtSignal(int)  # fila: calcular tamaño de carpeta (Espacio)
    focused = pyqtSignal()
    nameToCmdline = pyqtSignal()  # Ctrl+Enter: insertar el nombre actual en la línea de comandos
    typeToCmdline = pyqtSignal(str)  # texto tecleado en el panel: va a la línea de comandos
    cmdlineRunRequested = pyqtSignal()    # Enter con la línea de comandos no vacía
    cmdlineClearRequested = pyqtSignal()  # Esc con la línea de comandos no vacía
    # teclas imprimibles que conservan su función en el panel (marcar / por patrón / invertir)
    PANEL_CHARS = frozenset(" +-*")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSortingEnabled(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setIconSize(QSize(16, 16))
        # arrastrar y soltar: el arrastre se inicia a mano (mouseMoveEvent) para no interferir
        # con Ctrl+clic ni con la selección; el Panel aporta los datos y decide el destino.
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self._press_pos: QPoint | None = None
        self._press_row = -1
        self.drag_mime = None   # callable(fila) -> QMimeData | None
        self.drop_plan = None   # callable(mime, pos, mods) -> (paths, destino, mover) | None
        self.drop_handler = None  # callable(mime, pos, mods) -> Qt.DropAction | None
        self.cmdline_pending = None  # callable() -> bool: la línea de comandos tiene texto
        # método de entrada activo: teclas muertas (´ + a = á) e IME llegan como commitString
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)

    def event(self, ev):
        if ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            if not (ev.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self.switchRequested.emit()
                return True
        return super().event(ev)

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        self.focused.emit()

    def _move_down(self):
        cur = self.currentIndex()
        nxt = self.model().index(min(cur.row() + 1, self.model().rowCount() - 1), 0)
        if nxt.isValid():
            self.setCurrentIndex(nxt)

    def keyPressEvent(self, ev: QKeyEvent):
        key, mods = ev.key(), ev.modifiers()
        model: FileModel = self.model()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and mods & Qt.KeyboardModifier.ControlModifier:
            self.nameToCmdline.emit()
            return
        cmd_mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
        if not mods & cmd_mods:
            text = ev.text()
            if self._typed(text):
                self.typeToCmdline.emit(text)  # sustituye a keyboardSearch (búsqueda tecleando)
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape) and self.cmdline_pending \
                    and self.cmdline_pending():
                (self.cmdlineClearRequested if key == Qt.Key.Key_Escape else self.cmdlineRunRequested).emit()
                return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods & Qt.KeyboardModifier.AltModifier:
            self.activateRequested.emit()
            return
        if key == Qt.Key.Key_Backspace or (key == Qt.Key.Key_PageUp and mods & Qt.KeyboardModifier.ControlModifier):
            self.upRequested.emit()
            return
        if key in (Qt.Key.Key_Insert, Qt.Key.Key_Space) and mods == Qt.KeyboardModifier.NoModifier:
            row = self.currentIndex().row()
            model.toggle_mark(row)
            if key == Qt.Key.Key_Space:
                self.sizeRequested.emit(row)
            self._move_down()
            self.markToggled.emit()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and mods == Qt.KeyboardModifier.ShiftModifier:
            model.toggle_mark(self.currentIndex().row())
            self.markToggled.emit()
            step = 1 if key == Qt.Key.Key_Down else -1
            r = max(0, min(self.currentIndex().row() + step, model.rowCount() - 1))
            self.setCurrentIndex(model.index(r, 0))
            return
        super().keyPressEvent(ev)

    @classmethod
    def _typed(cls, text: str) -> bool:
        """Texto que va a la línea de comandos (no las teclas propias del panel)."""
        return bool(text) and text.isprintable() and not set(text) & cls.PANEL_CHARS

    def currentChanged(self, current, previous):
        super().currentChanged(current, previous)
        # QAbstractItemView lo desactiva si el elemento actual no es editable
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)

    def inputMethodQuery(self, query):
        if query == Qt.InputMethodQuery.ImEnabled:
            return True  # QAbstractItemView no lo declara aunque tenga WA_InputMethodEnabled
        return super().inputMethodQuery(query)

    def inputMethodEvent(self, ev):
        # sin super(): QAbstractItemView haría keyboardSearch(commitString). El preedit (tecla
        # muerta pendiente) se acepta sin efecto en el panel.
        if self._typed(ev.commitString()):
            self.typeToCmdline.emit(ev.commitString())
        ev.accept()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            idx = self.indexAt(ev.position().toPoint())
            if idx.isValid():
                self.model().toggle_mark(idx.row())
                self.setCurrentIndex(idx)
                self.markToggled.emit()
                return
        self._press_pos, self._press_row = None, -1
        if ev.button() == Qt.MouseButton.LeftButton and not ev.modifiers():
            idx = self.indexAt(ev.position().toPoint())
            if idx.isValid():
                self._press_pos, self._press_row = ev.position().toPoint(), idx.row()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._press_pos is not None and ev.buttons() & Qt.MouseButton.LeftButton:
            if (ev.position().toPoint() - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                row, self._press_pos = self._press_row, None
                self.start_file_drag(row)
            return  # mientras el botón está pulsado sobre un elemento no se arrastra la selección
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._press_pos, self._press_row = None, -1
        super().mouseReleaseEvent(ev)

    def start_file_drag(self, row: int):
        md = self.drag_mime(row) if self.drag_mime else None
        if md is None:
            return Qt.DropAction.IgnoreAction
        drag = QDrag(self)
        drag.setMimeData(md)
        icon = self.model().index(row, COL_NAME).data(Qt.ItemDataRole.DecorationRole)
        if icon is not None:
            drag.setPixmap(icon.pixmap(32, 32))
        return drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, Qt.DropAction.CopyAction)

    # ---- soltar
    @staticmethod
    def _mods(ev):
        # en Wayland los modificadores del evento pueden no llegar en arrastres externos
        return ev.modifiers() | QGuiApplication.queryKeyboardModifiers()

    def _plan(self, ev):
        if not self.drop_plan:
            return None
        return self.drop_plan(ev.mimeData(), ev.position().toPoint(), self._mods(ev))

    def dragEnterEvent(self, ev):
        if local_paths(ev.mimeData())[0]:
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev):
        plan = self._plan(ev)
        model: FileModel = self.model()
        idx = self.indexAt(ev.position().toPoint())
        on_dir = idx.isValid() and model.entries[idx.row()].is_dir
        model.set_drop_row(idx.row() if plan and on_dir else -1)
        if plan:
            ev.setDropAction(Qt.DropAction.MoveAction if plan[2] else Qt.DropAction.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    def dragLeaveEvent(self, ev):
        self.model().set_drop_row(-1)
        ev.accept()

    def dropEvent(self, ev):
        self.model().set_drop_row(-1)
        action = None
        if self.drop_handler:
            action = self.drop_handler(ev.mimeData(), ev.position().toPoint(), self._mods(ev))
        if action:
            ev.setDropAction(action)
            ev.accept()
        else:
            ev.ignore()


class DriveCombo(QComboBox):
    aboutToShow = pyqtSignal()

    def showPopup(self):
        self.aboutToShow.emit()
        super().showPopup()


class _SizeBridge(QObject):
    ready = pyqtSignal(str, str, object)  # carpeta base, nombre, bytes


def _size_job(bridge: _SizeBridge, base: str, jobs, stop: threading.Event):
    """Hilo daemon: nunca bloquea la UI; se detiene al navegar (stop)."""
    for name, path in jobs:
        if stop.is_set():
            return
        size = tree_size(path, stop)[0]
        if stop.is_set():
            return
        try:
            bridge.ready.emit(base, name, size)
        except RuntimeError:  # el panel ya fue destruido
            return


class Panel(QWidget):
    activated = pyqtSignal(object)            # panel recibió foco
    pathChanged = pyqtSignal(str)
    switchRequested = pyqtSignal()
    contextMenuRequested = pyqtSignal(QPoint, bool)  # pos global, sobre elemento
    openFileRequested = pyqtSignal(str)
    errorOccurred = pyqtSignal(str)
    patternRequested = pyqtSignal(bool)       # True=marcar, False=desmarcar
    dropRequested = pyqtSignal(list, str, bool)  # rutas, carpeta destino, mover
    messageRequested = pyqtSignal(str)        # aviso no modal (barra de estado)

    def __init__(self, path: str | None = None, show_hidden: bool = False, parent=None):
        super().__init__(parent)
        self.path = ""
        self.show_hidden = show_hidden
        self.history: list[str] = []
        self.hist_idx = -1
        self.active = False
        self._drives: list[drv.Drive] = []
        self._size_stop = threading.Event()

        self.drive_combo = DriveCombo()
        self.drive_combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.drive_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.drive_combo.activated.connect(self._on_drive)
        self.drive_combo.aboutToShow.connect(self.reload_drives)
        self.free_label = QLabel()
        st = self.style()

        def tb(icon, tip, slot):
            b = QToolButton()
            b.setIcon(st.standardIcon(icon))
            b.setToolTip(tip)
            b.setAutoRaise(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            return b

        self.btn_back = tb(QStyle.StandardPixmap.SP_ArrowBack, "Atrás (Alt+←)", self.back)
        self.btn_fwd = tb(QStyle.StandardPixmap.SP_ArrowForward, "Adelante (Alt+→)", self.forward)
        self.btn_up = tb(QStyle.StandardPixmap.SP_FileDialogToParent, "Subir (Backspace)", self.go_up)
        self.btn_home = tb(QStyle.StandardPixmap.SP_DirHomeIcon, "Carpeta personal",
                           lambda: self.navigate(os.path.expanduser("~")))
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.drive_combo)
        top.addWidget(self.free_label, 1)
        for b in (self.btn_back, self.btn_fwd, self.btn_up, self.btn_home):
            top.addWidget(b)

        self.path_edit = QLineEdit()
        self.path_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.path_edit.returnPressed.connect(self._on_path_entered)

        self.model = FileModel(self)
        self._size_bridge = _SizeBridge(self)
        self._size_bridge.ready.connect(self._on_size_ready)
        self.view = FileView()
        self.view.setModel(self.model)
        hdr = self.view.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for c, w in ((COL_EXT, 60), (COL_SIZE, 110), (COL_DATE, 125), (COL_ATTR, 90)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            hdr.resizeSection(c, w)
        hdr.setSortIndicator(COL_NAME, Qt.SortOrder.AscendingOrder)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._header_menu)

        self.view.switchRequested.connect(self.switchRequested)
        self.view.activateRequested.connect(self.activate_current)
        self.view.doubleClicked.connect(lambda _i: self.activate_current())
        self.view.upRequested.connect(self.go_up)
        self.view.markToggled.connect(self.update_status)
        self.view.sizeRequested.connect(self._on_size_requested)
        self.view.focused.connect(lambda: self.activated.emit(self))
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.view.selectionModel().currentChanged.connect(lambda *_: self.update_status())
        self.view.drag_mime = self.drag_mime
        self.view.drop_plan = self.drop_plan
        self.view.drop_handler = self.handle_drop

        self.status = QLabel()
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addLayout(top)
        lay.addWidget(self.path_edit)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.status)

        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(self._schedule_refresh)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self.refresh)

        for seq, slot in (("Alt+Left", self.back), ("Alt+Right", self.forward)):
            a = QAction(self)
            a.setShortcut(seq)
            a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            a.triggered.connect(slot)
            self.addAction(a)

        self.reload_drives()
        self.set_active(False)
        self.navigate(path or os.path.expanduser("~"))

    # ------------------------------------------------------------ apariencia
    def set_active(self, active: bool):
        self.active = active
        if active:
            self.path_edit.setStyleSheet(
                "QLineEdit { background: palette(highlight); color: palette(highlighted-text); font-weight: bold; }")
            self.view.setStyleSheet("")
        else:
            self.path_edit.setStyleSheet("")
            self.view.setStyleSheet(
                "QTreeView::item:selected { background: palette(midlight); color: palette(text); }")

    # ------------------------------------------------------------ navegación
    def navigate(self, path: str, record: bool = True, select: str | None = None) -> bool:
        path = os.path.abspath(os.path.expanduser(path))
        try:
            entries = list_dir(path, self.show_hidden)
        except OSError as e:
            self.errorOccurred.emit(f"No se puede abrir {path}:\n{e.strerror or e}")
            return False
        if self.path and self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        self.path = path
        if path != "/":
            entries.insert(0, Entry("..", os.path.dirname(path), is_dir=True, is_parent=True, size=-1))
        self.cancel_sizes()
        self.model.marked.clear()
        self.model.dir_sizes.clear()
        self.model.set_entries(entries)
        self.watcher.addPath(path)
        if record:
            del self.history[self.hist_idx + 1:]
            if not self.history or self.history[-1] != path:
                self.history.append(path)
            self.hist_idx = len(self.history) - 1
        self.path_edit.setText(path)
        self._update_drive()
        self._set_cursor(select)
        self.update_status()
        self.pathChanged.emit(path)
        return True

    def _set_cursor(self, name: str | None):
        row = self.model.row_of(name) if name else -1
        if row < 0:
            row = 0
        idx = self.model.index(row, 0)
        if idx.isValid():
            self.view.setCurrentIndex(idx)
            self.view.scrollTo(idx)

    def refresh(self):
        if not os.path.isdir(self.path):
            p = self.path
            while p and not os.path.isdir(p):
                p = os.path.dirname(p)
            self.navigate(p or "/")
            return
        cur = self.current_entry()
        cur_name = cur.name if cur else None
        cur_row = self.view.currentIndex().row()
        marks = set(self.model.marked)
        try:
            entries = list_dir(self.path, self.show_hidden)
        except OSError as e:
            self.errorOccurred.emit(str(e))
            return
        if self.path != "/":
            entries.insert(0, Entry("..", os.path.dirname(self.path), is_dir=True, is_parent=True, size=-1))
        self.model.set_entries(entries)
        self.model.set_marks(marks & {e.name for e in entries})
        row = self.model.row_of(cur_name) if cur_name else -1
        if row < 0:
            row = max(0, min(cur_row, self.model.rowCount() - 1))
        idx = self.model.index(row, 0)
        if idx.isValid():
            self.view.setCurrentIndex(idx)
        if self.path not in self.watcher.directories():
            self.watcher.addPath(self.path)
        self._update_free()
        self.update_status()

    def _schedule_refresh(self, *_):
        self._refresh_timer.start()

    def go_up(self):
        if self.path == "/":
            return
        old = os.path.basename(self.path)
        self.navigate(os.path.dirname(self.path), select=old)

    def back(self):
        if self.hist_idx > 0:
            self.hist_idx -= 1
            self.navigate(self.history[self.hist_idx], record=False)

    def forward(self):
        if self.hist_idx < len(self.history) - 1:
            self.hist_idx += 1
            self.navigate(self.history[self.hist_idx], record=False)

    def activate_current(self):
        e = self.current_entry()
        if e is None:
            return
        if e.is_parent:
            self.go_up()
        elif e.is_dir:
            self.navigate(e.path)
        else:
            self.openFileRequested.emit(e.path)

    def _on_path_entered(self):
        p = os.path.expanduser(self.path_edit.text().strip())
        if os.path.isdir(p):
            self.navigate(p)
        elif os.path.lexists(p):
            self.navigate(os.path.dirname(os.path.abspath(p)), select=os.path.basename(p))
        else:
            self.errorOccurred.emit(f"La ruta no existe: {p}")
            self.path_edit.setText(self.path)
        self.view.setFocus()

    # ------------------------------------------------------------ unidades
    def reload_drives(self):
        self._drives = drv.list_drives()
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon)
        for d in self._drives:
            label = d.name if d.name == d.path else f"{d.name}  ({d.path})"
            if d.total > 0:
                label += f"  [{human_size(d.free)} libres de {human_size(d.total)}]"
            self.drive_combo.addItem(icon, label, d.path)
        self.drive_combo.blockSignals(False)
        if self.path:
            self._update_drive()

    def _update_drive(self):
        if self._drives:
            self.drive_combo.blockSignals(True)
            self.drive_combo.setCurrentIndex(drv.drive_for_path(self.path, self._drives))
            self.drive_combo.blockSignals(False)
        self._update_free()

    def _update_free(self):
        free, total = drv.space(self.path)
        self.free_label.setText(f"{human_size(free)} libres de {human_size(total)}" if total > 0 else "")

    def _on_drive(self, i: int):
        p = self.drive_combo.itemData(i)
        if p:
            self.navigate(p)
        self.view.setFocus()

    # ------------------------------------------------------------ selección
    def current_entry(self) -> Entry | None:
        r = self.view.currentIndex().row()
        if 0 <= r < len(self.model.entries):
            return self.model.entries[r]
        return None

    def marked_entries(self) -> list[Entry]:
        return [e for e in self.model.entries if e.name in self.model.marked]

    def selected_entries(self) -> list[Entry]:
        m = self.marked_entries()
        if m:
            return m
        e = self.current_entry()
        return [e] if e and not e.is_parent else []

    def selected_paths(self) -> list[str]:
        return [e.path for e in self.selected_entries()]

    def mark_all(self):
        self.model.set_marks({e.name for e in self.model.entries if not e.is_parent})
        self.update_status()

    def unmark_all(self):
        self.model.set_marks(set())
        self.update_status()

    def invert_marks(self):
        allnames = {e.name for e in self.model.entries if not e.is_parent}
        self.model.set_marks(allnames - self.model.marked)
        self.update_status()

    def mark_pattern(self, pattern: str, mark: bool = True, include_dirs: bool = False):
        pats = [p.strip() for p in pattern.split(";") if p.strip()] or ["*"]
        hits = {e.name for e in self.model.entries
                if not e.is_parent and (include_dirs or not e.is_dir)
                and any(fnmatch.fnmatch(e.name, p) for p in pats)}
        self.model.set_marks(self.model.marked | hits if mark else self.model.marked - hits)
        self.update_status()

    def select_name(self, name: str):
        self._set_cursor(name)

    # ------------------------------------------------------------ arrastrar y soltar
    def drag_paths(self, row: int) -> list[str]:
        """Rutas a arrastrar al empezar sobre ``row``: las marcadas o, si no hay, ese elemento."""
        if not 0 <= row < len(self.model.entries) or self.model.entries[row].is_parent:
            return []
        marked = self.marked_entries()
        return [e.path for e in marked] if marked else [self.model.entries[row].path]

    def drag_mime(self, row: int) -> QMimeData | None:
        paths = self.drag_paths(row)
        return uri_mime(paths) if paths else None

    def drop_target(self, pos: QPoint) -> str:
        """Carpeta bajo el cursor (incluido '..') o, en zona vacía / sobre archivo, la del panel."""
        idx = self.view.indexAt(pos)
        if idx.isValid() and 0 <= idx.row() < len(self.model.entries):
            e = self.model.entries[idx.row()]
            if e.is_dir:
                return e.path
        return self.path

    @staticmethod
    def drop_is_move(modifiers) -> bool:
        """Copiar siempre por defecto (también desde otras aplicaciones, aunque propongan mover);
        solo Shift mueve; Ctrl copia aunque haya Shift."""
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            return False
        return bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

    def drop_plan(self, mime, pos, modifiers):
        """(rutas, destino, mover) o None si soltar ahí no haría nada."""
        paths = local_paths(mime)[0]
        if not paths:
            return None
        target = os.path.normpath(self.drop_target(pos))
        if all(os.path.dirname(p) == target for p in paths):
            return None  # mismo directorio de origen: no-op
        if any(os.path.isdir(p) and not os.path.islink(p) and is_inside(target, p) for p in paths):
            return None  # carpeta sobre sí misma o su interior: sin resaltado ni diálogo
        return paths, target, self.drop_is_move(modifiers)

    def handle_drop(self, mime, pos, modifiers):
        """Procesa un soltar: emite dropRequested y devuelve la acción, o None si se ignora."""
        paths, ignored = local_paths(mime)
        if ignored:
            self.messageRequested.emit(f"Se ignoraron {ignored} elemento(s) no locales (solo se admiten archivos).")
        plan = self.drop_plan(mime, pos, modifiers)
        if plan is None:
            if paths:
                target = os.path.normpath(self.drop_target(pos))
                same = all(os.path.dirname(p) == target for p in paths)
                self.messageRequested.emit("Los elementos ya están en esta carpeta." if same else
                                           "No se puede soltar una carpeta dentro de sí misma.")
            return None
        paths, target, move = plan
        self.dropRequested.emit(paths, target, move)
        return Qt.DropAction.MoveAction if move else Qt.DropAction.CopyAction

    # ------------------------------------------------------------ tamaño de carpetas
    def _on_size_requested(self, row: int):
        if 0 <= row < len(self.model.entries):
            e = self.model.entries[row]
            if not e.is_dir or e.is_parent or e.is_link:  # no seguir symlinks
                return
            if e.name not in self.model.marked and e.name in self.model.dir_sizes:
                return  # al desmarcar se conserva el tamaño ya calculado (como TC)
            self.compute_sizes([e.name])

    def compute_all_sizes(self):
        self.compute_sizes([e.name for e in self.model.entries
                            if e.is_dir and not e.is_parent and not e.is_link])

    def compute_sizes(self, names: list[str]):
        """Calcula en segundo plano el tamaño recursivo (sin seguir symlinks)."""
        busy = {n for n, v in self.model.dir_sizes.items() if v is None}
        names = [n for n in names if n not in busy]
        if not names:
            return
        for n in names:
            self.model.dir_sizes[n] = None
            self._row_changed(n)
        base, stop = self.path, self._size_stop
        jobs = [(n, os.path.join(base, n)) for n in names]
        threading.Thread(target=_size_job, args=(self._size_bridge, base, jobs, stop),
                         daemon=True, name="tlc-dirsize").start()

    def cancel_sizes(self):
        self._size_stop.set()
        self._size_stop = threading.Event()

    def _on_size_ready(self, base: str, name: str, size):
        if base != self.path or name not in self.model.dir_sizes:
            return
        self.model.dir_sizes[name] = size
        self._row_changed(name)
        self.update_status()

    def _row_changed(self, name: str):
        r = self.model.row_of(name)
        if r >= 0:
            self.model.dataChanged.emit(self.model.index(r, 0), self.model.index(r, len(COLUMNS) - 1))

    def update_status(self):
        items = [e for e in self.model.entries if not e.is_parent]
        files = [e for e in items if not e.is_dir]
        marked = [e for e in items if e.name in self.model.marked]
        msize = sum(max(self.model.size_of(e), 0) for e in marked)
        tsize = sum(max(self.model.size_of(e), 0) for e in items)
        self.status.setText(
            f"{len(marked)} de {len(items)} elementos seleccionados, "
            f"{human_size(msize)} de {human_size(tsize)}  ({len(files)} archivos, {len(items) - len(files)} carpetas)")

    # ------------------------------------------------------------ opciones
    def set_show_hidden(self, on: bool):
        if on != self.show_hidden:
            self.show_hidden = on
            self.refresh()

    def hidden_columns(self) -> list[int]:
        return [c for c in range(1, len(COLUMNS)) if self.view.isColumnHidden(c)]

    def set_hidden_columns(self, cols):
        for c in range(1, len(COLUMNS)):
            self.view.setColumnHidden(c, c in cols)

    def sort_state(self) -> tuple[int, int]:
        return self.model.sort_col, (0 if self.model.sort_order == Qt.SortOrder.AscendingOrder else 1)

    def set_sort_state(self, col: int, order: int):
        o = Qt.SortOrder.DescendingOrder if order else Qt.SortOrder.AscendingOrder
        if 0 <= col < len(COLUMNS):
            self.view.sortByColumn(col, o)

    # ------------------------------------------------------------ menús
    def _header_menu(self, pos: QPoint):
        menu = QMenu(self)
        for c, title in enumerate(COLUMNS):
            a = menu.addAction(title)
            a.setCheckable(True)
            a.setChecked(not self.view.isColumnHidden(c))
            a.setEnabled(c != COL_NAME)
            a.toggled.connect(lambda on, c=c: self.view.setColumnHidden(c, not on))
        menu.exec(self.view.header().mapToGlobal(pos))

    def _context_menu(self, pos: QPoint):
        idx = self.view.indexAt(pos)
        on_item = idx.isValid() and not self.model.entries[idx.row()].is_parent
        if on_item:
            e = self.model.entries[idx.row()]
            if e.name not in self.model.marked:
                self.model.set_marks(set())
                self.update_status()
            self.view.setCurrentIndex(self.model.index(idx.row(), 0))
        self.contextMenuRequested.emit(self.view.viewport().mapToGlobal(pos), on_item)
