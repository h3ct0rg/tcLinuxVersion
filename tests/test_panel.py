import os

import pytest
from PyQt6.QtCore import QSettings, Qt

from tlc import dialogs, drives, terminal, utils
from tlc.fileops import Conflict
from tlc.panel import COL_EXT, COL_SIZE, Panel


@pytest.fixture
def fs(tmp_path):
    root = tmp_path / "root"
    (root / "zdir").mkdir(parents=True)
    (root / "adir").mkdir()
    (root / "b.txt").write_text("bb")
    (root / "a.py").write_text("aaaa")
    (root / ".hidden").write_text("h")
    (tmp_path / "other").mkdir()
    return tmp_path


@pytest.fixture
def panel(qtbot, fs):
    p = Panel(str(fs / "root"))
    qtbot.addWidget(p)
    return p


def names(p):
    return [e.name for e in p.model.entries]


def test_listing_parent_first_dirs_first(panel):
    assert names(panel) == ["..", "adir", "zdir", "a.py", "b.txt"]


def test_sort_descending_keeps_dirs_first(panel):
    panel.view.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    assert names(panel) == ["..", "zdir", "adir", "b.txt", "a.py"]
    panel.view.sortByColumn(COL_SIZE, Qt.SortOrder.AscendingOrder)
    assert names(panel)[-2:] == ["b.txt", "a.py"]


def test_ext_column(panel):
    row = panel.model.row_of("a.py")
    assert panel.model.index(row, 0).data() == "a"
    assert panel.model.index(row, COL_EXT).data() == "py"


def test_navigation_and_history(qtbot, panel, fs):
    panel.select_name("adir")
    qtbot.keyClick(panel.view, Qt.Key.Key_Return)
    assert panel.path == str(fs / "root" / "adir")
    qtbot.keyClick(panel.view, Qt.Key.Key_Backspace)
    assert panel.path == str(fs / "root")
    assert panel.current_entry().name == "adir"
    panel.back()
    assert panel.path == str(fs / "root" / "adir")
    panel.forward()
    assert panel.path == str(fs / "root")


def test_path_bar(qtbot, panel, fs):
    panel.path_edit.setText(str(fs / "other"))
    qtbot.keyClick(panel.path_edit, Qt.Key.Key_Return)
    assert panel.path == str(fs / "other")


def test_marking_and_status(qtbot, panel):
    panel.select_name("a.py")
    qtbot.keyClick(panel.view, Qt.Key.Key_Insert)
    assert panel.current_entry().name == "b.txt"
    qtbot.keyClick(panel.view, Qt.Key.Key_Space)
    assert panel.model.marked == {"a.py", "b.txt"}
    assert panel.status.text().startswith("2 de 4 elementos seleccionados")
    assert len(panel.selected_paths()) == 2
    panel.unmark_all()
    panel.mark_pattern("*.py")
    assert panel.model.marked == {"a.py"}
    panel.invert_marks()
    assert panel.model.marked == {"adir", "zdir", "b.txt"}
    panel.mark_all()
    assert ".." not in panel.model.marked and len(panel.model.marked) == 4


def test_parent_never_selected(panel):
    panel.select_name("..")
    assert panel.selected_paths() == []


def test_show_hidden(panel):
    assert ".hidden" not in names(panel)
    panel.set_show_hidden(True)
    assert ".hidden" in names(panel)


def test_refresh_keeps_cursor(panel, fs):
    panel.select_name("b.txt")
    (fs / "root" / "c.txt").write_text("c")
    panel.refresh()
    assert "c.txt" in names(panel) and panel.current_entry().name == "b.txt"


def test_watcher_autorefresh(qtbot, panel, fs):
    (fs / "root" / "nuevo.txt").write_text("n")
    qtbot.waitUntil(lambda: "nuevo.txt" in names(panel), timeout=3000)


def test_removed_dir_goes_up(panel, fs):
    panel.navigate(str(fs / "root" / "adir"))
    os.rmdir(fs / "root" / "adir")
    panel.refresh()
    assert panel.path == str(fs / "root")


def test_hide_columns(panel):
    panel.set_hidden_columns([COL_EXT])
    assert panel.hidden_columns() == [COL_EXT]


def test_drives_include_root_and_home():
    ds = drives.list_drives()
    paths = [d.path for d in ds]
    assert "/" in paths and os.path.expanduser("~") in paths
    assert not any(p.startswith(("/proc", "/sys", "/snap")) for p in paths)
    assert drives.drive_for_path(os.path.expanduser("~") + "/x", ds) == paths.index(os.path.expanduser("~"))
    assert not drives.is_user_mount("/run/user/1000", "tmpfs")
    assert drives.is_user_mount("/media/u/USB", "vfat")


def test_terminal_and_editor_commands():
    assert terminal.terminal_command("gnome-terminal", "/tmp/x") == ["gnome-terminal", "--working-directory=/tmp/x"]
    assert terminal.terminal_command("konsole", "/d", ["vim", "f"]) == ["konsole", "--workdir", "/d", "-e", "vim", "f"]
    argv, term = utils.editor_command("/f", {"EDITOR": "vim -p"})
    assert argv == ["vim", "-p", "/f"] and term
    argv, term = utils.editor_command("/f", {"VISUAL": "gedit"})
    assert argv == ["gedit", "/f"] and not term
    assert utils.human_size(1536) == "1.5 KB"


# ---------------------------------------------------------------- ventana principal
@pytest.fixture
def win(qtbot, fs, tmp_path):
    from tlc.main_window import MainWindow
    s = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    w = MainWindow(settings=s, left=str(fs / "root"), right=str(fs / "other"))
    qtbot.addWidget(w)
    w.show()
    return w


def test_main_window_tab_switch(qtbot, win):
    assert win.active is win.left
    qtbot.keyClick(win.left.view, Qt.Key.Key_Tab)
    assert win.active is win.right
    assert win.right.active and not win.left.active
    for k in ("F3", "F4", "F5", "F6", "F7", "F8", "Alt+F4"):
        assert k in win.footer_buttons


def test_copy_via_window_worker(qtbot, win, fs, monkeypatch):
    monkeypatch.setattr(dialogs.TargetDialog, "get", staticmethod(lambda *a, **k: a[3]))
    win.left.select_name("adir")
    (fs / "root" / "adir" / "f.txt").write_text("f")
    win.left.mark_pattern("*.txt")
    win.copy_selected()
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)
    assert (fs / "other" / "b.txt").read_text() == "bb"
    win.right.refresh()
    assert "b.txt" in names(win.right)


def test_copy_into_itself_shows_error(qtbot, win, fs, monkeypatch):
    errors = []
    monkeypatch.setattr(win, "error", errors.append)
    r = win.start_transfer([str(fs / "root")], str(fs / "root" / "adir"), move=False)
    assert r is None and errors and "sí misma" in errors[0]


def test_overwrite_prompt_via_worker(qtbot, win, fs, monkeypatch):
    (fs / "other" / "b.txt").write_text("old")
    asked = []
    monkeypatch.setattr(dialogs, "ask_overwrite", lambda p, s, d: asked.append(d) or Conflict.OVERWRITE)
    win.start_transfer([str(fs / "root" / "b.txt")], str(fs / "other"), move=False)
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)
    assert asked and (fs / "other" / "b.txt").read_text() == "bb"


def test_delete_permanent_requires_confirmation(qtbot, win, fs, monkeypatch):
    monkeypatch.setattr(dialogs, "confirm_delete", lambda p, paths, perm: (False, False))
    win.left.select_name("b.txt")
    win.delete_selected(True)
    assert (fs / "root" / "b.txt").exists()
    seen = []
    monkeypatch.setattr(dialogs, "confirm_delete", lambda p, paths, perm: seen.append(perm) or (True, False))
    win.delete_selected(True)
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)
    assert seen == [True] and not (fs / "root" / "b.txt").exists()


def test_settings_persist(qtbot, fs, tmp_path):
    from tlc.main_window import MainWindow
    s = QSettings(str(tmp_path / "p.ini"), QSettings.Format.IniFormat)
    w = MainWindow(settings=s, left=str(fs / "other"), right=str(fs / "root"))
    qtbot.addWidget(w)
    w.a_hidden.setChecked(True)
    w.save_settings()
    s2 = QSettings(str(tmp_path / "p.ini"), QSettings.Format.IniFormat)
    w2 = MainWindow(settings=s2)
    qtbot.addWidget(w2)
    assert w2.left.path == str(fs / "other") and w2.right.path == str(fs / "root")
    assert w2.a_hidden.isChecked() and w2.left.show_hidden


def test_viewer_text(qtbot, fs):
    from tlc.viewer import ViewerDialog
    v = ViewerDialog(str(fs / "root" / "a.py"))
    qtbot.addWidget(v)
    assert v.kind == "text" and v.text.toPlainText() == "aaaa"


def test_window_shortcuts_from_view(qtbot, win, fs, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert len(win.left.model.marked) == 4
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("nueva", True)))
    qtbot.keyClick(win.left.view, Qt.Key.Key_F7)
    assert (fs / "root" / "nueva").is_dir()
    assert win.left.current_entry().name == "nueva"


def test_paste_cut_clears_clipboard_only_on_success(qtbot, win, fs, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    win.left.select_name("b.txt")
    win.clipboard_put(True)
    win.set_active(win.right)
    win.paste()
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)
    assert (fs / "other" / "b.txt").exists() and not (fs / "root" / "b.txt").exists()
    assert win.clipboard_paths()[0] == []
    # fallo (conflicto omitido -> error de "mismo archivo" no aplica; usamos un error real)
    win.set_active(win.left)
    win.left.select_name("a.py")
    win.clipboard_put(True)
    (fs / "other" / "a.py").mkdir()  # carpeta con el mismo nombre -> error
    monkeypatch.setattr(dialogs, "show_errors", lambda *a: None)
    win.set_active(win.right)
    win.paste()
    qtbot.waitUntil(lambda: not win.runners, timeout=5000)
    assert win.clipboard_paths()[0] == [str(fs / "root" / "a.py")]
    QApplication.clipboard().clear()


def test_close_waits_for_running_thread(qtbot, win, monkeypatch):
    import threading
    from PyQt6.QtWidgets import QMessageBox
    gate = threading.Event()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    r = win.run_op("Lento", lambda ctl: gate.wait(10))
    for x in (r,):
        monkeypatch.setattr(x.thread, "wait", lambda ms=0: False)
    assert win.close() is False and win._closing
    assert win.isVisible()
    gate.set()
    qtbot.waitUntil(lambda: not win.isVisible(), timeout=5000)


# ---------------------------------------------------------------- tamaño de carpetas (Espacio)
@pytest.fixture
def sized(fs):
    (fs / "root" / "adir" / "sub").mkdir()
    (fs / "root" / "adir" / "x.bin").write_bytes(b"x" * 1000)
    (fs / "root" / "adir" / "sub" / "y.bin").write_bytes(b"y" * 234)
    (fs / "root" / "adir" / "lnk").symlink_to(fs / "other")  # no se sigue
    (fs / "other" / "big.bin").write_bytes(b"z" * 5000)
    return fs


def size_cell(p, name):
    return p.model.index(p.model.row_of(name), COL_SIZE).data()


def test_space_on_folder_computes_size(qtbot, panel, sized):
    assert size_cell(panel, "adir") == "<DIR>"
    panel.select_name("adir")
    qtbot.keyClick(panel.view, Qt.Key.Key_Space)
    assert panel.model.marked == {"adir"}
    assert panel.current_entry().name == "zdir"  # baja como Insert
    qtbot.waitUntil(lambda: panel.model.dir_sizes.get("adir") == 1234, timeout=3000)
    assert size_cell(panel, "adir") == "1.234"
    assert "1.2 KB de" in panel.status.text()
    # desmarcar mantiene el tamaño
    panel.select_name("adir")
    qtbot.keyClick(panel.view, Qt.Key.Key_Space)
    assert "adir" not in panel.model.marked
    assert size_cell(panel, "adir") == "1.234"


def test_insert_does_not_compute(qtbot, panel, sized):
    panel.select_name("adir")
    qtbot.keyClick(panel.view, Qt.Key.Key_Insert)
    assert panel.model.marked == {"adir"} and panel.model.dir_sizes == {}
    assert size_cell(panel, "adir") == "<DIR>"


def test_size_kept_on_refresh_cleared_on_navigate(qtbot, panel, sized):
    panel.compute_sizes(["adir"])
    qtbot.waitUntil(lambda: panel.model.dir_sizes.get("adir") == 1234, timeout=3000)
    panel.refresh()
    assert size_cell(panel, "adir") == "1.234"
    panel.navigate(panel.path)
    assert size_cell(panel, "adir") == "<DIR>"


def test_compute_shows_placeholder_and_cancel_on_navigate(qtbot, panel, sized, monkeypatch):
    import threading
    from tlc import panel as panel_mod
    gate = threading.Event()
    real = panel_mod.tree_size
    monkeypatch.setattr(panel_mod, "tree_size", lambda p, stop=None: (gate.wait(5), real(p, stop))[1])
    root = panel.path
    panel.compute_sizes(["adir"])
    assert size_cell(panel, "adir") == "…"  # UI no se bloquea
    panel.navigate(str(sized / "other"))
    gate.set()
    panel.navigate(root)
    qtbot.wait(200)
    assert size_cell(panel, "adir") == "<DIR>"  # resultado viejo descartado


def test_compute_all_sizes_action(qtbot, win, sized):
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, Qt.Key.Key_Return,
                   Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(lambda: win.left.model.dir_sizes == {"adir": 1234, "zdir": 0}, timeout=3000)
    assert size_cell(win.left, "zdir") == "0"
