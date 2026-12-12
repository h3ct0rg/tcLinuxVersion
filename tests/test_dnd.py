"""Arrastrar y soltar (AC-B1..B6) sin entorno gráfico: se ejercita la lógica de mime/soltar."""
import os

import pytest
from PyQt6.QtCore import QMimeData, QPoint, QPointF, QSettings, Qt, QUrl
from PyQt6.QtGui import QDropEvent

from tlc import dialogs
from tlc.panel import GNOME_MIME, Panel

NOMOD = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
COPY, MOVE = Qt.DropAction.CopyAction, Qt.DropAction.MoveAction


@pytest.fixture
def fs(tmp_path):
    root = tmp_path / "root"
    (root / "adir").mkdir(parents=True)
    (root / "b.txt").write_text("bb")
    (root / "a.py").write_text("aaaa")
    (tmp_path / "other" / "sub").mkdir(parents=True)
    (tmp_path / "other" / "o.txt").write_text("o")
    return tmp_path


@pytest.fixture
def win(qtbot, fs, tmp_path):
    from tlc.main_window import MainWindow
    s = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    w = MainWindow(settings=s, left=str(fs / "root"), right=str(fs / "other"))
    qtbot.addWidget(w)
    w.resize(1000, 600)
    w.show()
    return w


@pytest.fixture
def confirm(monkeypatch):
    """Sustituye la confirmación (TargetDialog) aceptando el destino propuesto."""
    asked = []
    monkeypatch.setattr(dialogs.TargetDialog, "get",
                        staticmethod(lambda *a, **k: asked.append(a[1:4]) or a[3]))
    return asked


def mime(*paths, extra_urls=()):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(p)) for p in paths] + [QUrl(u) for u in extra_urls])
    return md


def row_pos(panel: Panel, name: str) -> QPoint:
    idx = panel.model.index(panel.model.row_of(name), 0)
    return panel.view.visualRect(idx).center()


def empty_pos(panel: Panel) -> QPoint:
    return QPoint(5, panel.view.viewport().height() - 3)


def wait_done(qtbot, win):
    qtbot.wait(20)  # la señal dropRequested va en cola
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)


# ---------------------------------------------------------------- AC-B1 / AC-B4: datos del arrastre
def test_drag_mime_selected_item(win, fs):
    p = win.left
    md = p.drag_mime(p.model.row_of("b.txt"))
    assert [u.toLocalFile() for u in md.urls()] == [str(fs / "root" / "b.txt")]
    assert md.urls()[0].toString().startswith("file:///")
    assert "text/uri-list" in md.formats()
    assert bytes(md.data(GNOME_MIME)).decode() == "copy\nfile://" + str(fs / "root" / "b.txt")


def test_drag_mime_marked_items_and_never_parent(win, fs):
    p = win.left
    p.mark_pattern("*")
    md = p.drag_mime(p.model.row_of("a.py"))
    got = sorted(u.toLocalFile() for u in md.urls())
    assert got == sorted(str(fs / "root" / n) for n in ("a.py", "b.txt"))
    p.mark_all()
    md = p.drag_mime(p.model.row_of("adir"))
    assert all(os.path.basename(u.toLocalFile()) != ".." for u in md.urls())
    assert str(fs) not in [u.toLocalFile() for u in md.urls()]
    # empezar el arrastre sobre ".." no arrastra nada
    assert p.drag_mime(p.model.row_of("..")) is None
    assert p.view.start_file_drag(p.model.row_of("..")) == Qt.DropAction.IgnoreAction


def test_drag_starts_only_past_drag_distance(qtbot, win, monkeypatch):
    from tlc.panel import FileView
    started = []
    monkeypatch.setattr(FileView, "start_file_drag", lambda self, row: started.append(row))
    v, p = win.left.view, win.left
    pos = row_pos(p, "b.txt")
    qtbot.mousePress(v.viewport(), Qt.MouseButton.LeftButton, NOMOD, pos)
    qtbot.mouseMove(v.viewport(), pos + QPoint(1, 0))
    assert not started
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QMouseEvent
    far = QPointF(pos + QPoint(40, 0))
    ev = QMouseEvent(QEvent.Type.MouseMove, far, v.viewport().mapToGlobal(far),
                     Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, NOMOD)
    v.mouseMoveEvent(ev)
    assert started == [p.model.row_of("b.txt")]
    qtbot.mouseRelease(v.viewport(), Qt.MouseButton.LeftButton, NOMOD, pos)


# ---------------------------------------------------------------- AC-B2: soltar entre paneles
def test_drop_copy_default_into_panel_dir(qtbot, win, fs, confirm):
    md = win.left.drag_mime(win.left.model.row_of("b.txt"))
    act = win.right.handle_drop(md, empty_pos(win.right), NOMOD)
    assert act == COPY
    wait_done(qtbot, win)
    assert confirm and confirm[0][0] == "Copiar" and confirm[0][2] == str(fs / "other") + "/"
    assert (fs / "other" / "b.txt").read_text() == "bb" and (fs / "root" / "b.txt").exists()


def test_drop_shift_moves(qtbot, win, fs, confirm):
    md = mime(fs / "root" / "a.py")
    assert win.right.handle_drop(md, empty_pos(win.right), SHIFT) == MOVE
    wait_done(qtbot, win)
    assert confirm[0][0] == "Mover"
    assert (fs / "other" / "a.py").exists() and not (fs / "root" / "a.py").exists()


def test_drop_ctrl_copies_even_with_shift(qtbot, win, fs, confirm):
    assert win.right.handle_drop(mime(fs / "root" / "a.py"), empty_pos(win.right), CTRL | SHIFT) == COPY
    wait_done(qtbot, win)
    assert confirm[0][0] == "Copiar" and (fs / "root" / "a.py").exists() and (fs / "other" / "a.py").exists()


def test_drop_on_folder_and_on_file(qtbot, win, fs, confirm):
    r = win.right
    md = mime(fs / "root" / "b.txt")
    assert r.drop_target(row_pos(r, "sub")) == str(fs / "other" / "sub")
    assert r.drop_target(row_pos(r, "o.txt")) == str(fs / "other")
    assert r.drop_target(row_pos(r, "..")) == str(fs)
    r.handle_drop(md, row_pos(r, "sub"), NOMOD)
    wait_done(qtbot, win)
    assert (fs / "other" / "sub" / "b.txt").exists()


def test_drop_cancelled_confirmation_does_nothing(qtbot, win, fs, monkeypatch):
    monkeypatch.setattr(dialogs.TargetDialog, "get", staticmethod(lambda *a, **k: None))
    win.right.handle_drop(mime(fs / "root" / "b.txt"), empty_pos(win.right), NOMOD)
    qtbot.wait(20)
    assert not win.runners and not (fs / "other" / "b.txt").exists()


def test_real_drop_event_and_highlight(qtbot, win, fs, confirm):
    v = win.right.view
    md = mime(fs / "root" / "b.txt")
    pos = QPointF(row_pos(win.right, "sub"))
    from PyQt6.QtGui import QDragMoveEvent
    mv = QDragMoveEvent(pos.toPoint(), COPY | MOVE, md, Qt.MouseButton.LeftButton, NOMOD)
    v.dragMoveEvent(mv)
    assert mv.isAccepted() and win.right.model.drop_row == win.right.model.row_of("sub")
    assert win.right.model.index(win.right.model.drop_row, 0).data(Qt.ItemDataRole.BackgroundRole) is not None
    ev = QDropEvent(pos, COPY | MOVE, md, Qt.MouseButton.LeftButton, NOMOD)
    v.dropEvent(ev)
    assert ev.isAccepted() and win.right.model.drop_row == -1
    wait_done(qtbot, win)
    assert (fs / "other" / "sub" / "b.txt").exists()


# ---------------------------------------------------------------- AC-B3: desde el sistema
def test_drop_external_non_local_urls_ignored(qtbot, win, fs, confirm):
    msgs = []
    win.right.messageRequested.connect(msgs.append)
    md = mime(extra_urls=["https://example.com/x.txt", "sftp://host/y"])
    assert win.right.handle_drop(md, empty_pos(win.right), NOMOD) is None
    assert msgs and "no locales" in msgs[0]
    # mezcla: se copian los locales y se avisa de los demás
    md = mime(fs / "root" / "b.txt", extra_urls=["https://example.com/x.txt"])
    assert win.right.handle_drop(md, empty_pos(win.right), NOMOD) == COPY
    wait_done(qtbot, win)
    assert (fs / "other" / "b.txt").exists() and "1 elemento" in msgs[-1]


def test_drop_external_proposed_move_still_copies(qtbot, win, fs, confirm):
    # Nautilus en el mismo FS puede proponer Move: sin Shift se copia igualmente (decisión CTO)
    assert not Panel.drop_is_move(NOMOD) and Panel.drop_is_move(SHIFT)
    md = mime(fs / "root" / "a.py")
    # (offscreen no permite fijar proposedAction=Move; drop_is_move ya no la consulta)
    ev = QDropEvent(QPointF(empty_pos(win.right)), COPY | MOVE, md, Qt.MouseButton.LeftButton, NOMOD)
    win.right.view.dropEvent(ev)
    assert ev.isAccepted() and ev.dropAction() == COPY
    wait_done(qtbot, win)
    assert confirm[0][0] == "Copiar"
    assert (fs / "other" / "a.py").exists() and (fs / "root" / "a.py").exists()


def test_non_utf8_names(qtbot, win, fs, confirm):
    from PyQt6.QtWidgets import QApplication
    raw = os.fsdecode(b"x\xff.txt")
    src = os.path.join(str(fs / "root"), raw)
    with open(src, "w") as f:
        f.write("z")
    win.left.refresh()
    md = win.left.drag_mime(win.left.model.row_of(raw))
    assert bytes(md.data("text/uri-list")).strip().endswith(b"/root/x%FF.txt")
    assert bytes(md.data(GNOME_MIME)).decode().endswith("/root/x%FF.txt")
    win.left.select_name(raw)
    win.clipboard_put(False)  # no lanza
    assert win.clipboard_paths()[0] == [src]
    QApplication.clipboard().clear()
    win.right.handle_drop(md, empty_pos(win.right), NOMOD)
    wait_done(qtbot, win)
    assert os.path.exists(os.path.join(str(fs / "other"), raw))


def test_drag_enter_rejects_without_local_urls(win):
    from PyQt6.QtGui import QDragEnterEvent
    v = win.right.view
    md = QMimeData()
    md.setText("hola")
    ev = QDragEnterEvent(QPoint(5, 5), COPY | MOVE, md, Qt.MouseButton.LeftButton, NOMOD)
    v.dragEnterEvent(ev)
    assert not ev.isAccepted()


# ---------------------------------------------------------------- AC-B5: seguridad
def test_drop_same_dir_is_noop(qtbot, win, fs, confirm):
    msgs = []
    win.left.messageRequested.connect(msgs.append)
    md = win.left.drag_mime(win.left.model.row_of("b.txt"))
    assert win.left.handle_drop(md, empty_pos(win.left), SHIFT) is None
    assert win.left.handle_drop(md, row_pos(win.left, "b.txt"), NOMOD) is None
    qtbot.wait(20)
    assert not confirm and not win.runners and msgs


def test_drop_folder_into_itself_rejected(qtbot, win, fs, confirm, monkeypatch):
    from PyQt6.QtGui import QDragMoveEvent
    errors, msgs = [], []
    monkeypatch.setattr(win, "error", errors.append)
    p = win.left
    p.messageRequested.connect(msgs.append)
    md = p.drag_mime(p.model.row_of("adir"))
    # micro-arrastre sobre sí misma: sin resaltado, sin diálogo, aviso no modal
    assert p.drop_plan(md, row_pos(p, "adir"), NOMOD) is None
    mv = QDragMoveEvent(row_pos(p, "adir"), COPY | MOVE, md, Qt.MouseButton.LeftButton, NOMOD)
    p.view.dragMoveEvent(mv)
    assert not mv.isAccepted() and p.model.drop_row == -1
    assert p.handle_drop(md, row_pos(p, "adir"), NOMOD) is None
    # soltar en su interior (el otro panel muestra adir)
    win.right.navigate(str(fs / "root" / "adir"))
    assert win.right.handle_drop(md, empty_pos(win.right), SHIFT) is None
    qtbot.wait(20)
    assert not confirm and not errors and not win.runners and "sí misma" in msgs[-1]
    # la protección de fileops sigue activa por otras vías
    assert win.start_transfer([str(fs / "root" / "adir")], str(fs / "root" / "adir"), False) is None
    assert "sí misma" in errors[0]


def test_drop_into_subfolder_same_panel_moves(qtbot, win, fs, confirm):
    p = win.left
    md = p.drag_mime(p.model.row_of("b.txt"))
    p.handle_drop(md, row_pos(p, "adir"), SHIFT)
    wait_done(qtbot, win)
    assert (fs / "root" / "adir" / "b.txt").exists() and not (fs / "root" / "b.txt").exists()


# ---------------------------------------------------------------- AC-B6: no rompe atajos
def test_ctrl_click_still_marks_and_no_drag(qtbot, win, monkeypatch):
    from tlc.panel import FileView
    started = []
    monkeypatch.setattr(FileView, "start_file_drag", lambda self, row: started.append(row))
    p = win.left
    qtbot.mouseClick(p.view.viewport(), Qt.MouseButton.LeftButton, CTRL, row_pos(p, "b.txt"))
    assert p.model.marked == {"b.txt"} and not started
    qtbot.mouseClick(p.view.viewport(), Qt.MouseButton.LeftButton, NOMOD, row_pos(p, "a.py"))
    assert p.current_entry().name == "a.py" and p.model.marked == {"b.txt"} and not started
