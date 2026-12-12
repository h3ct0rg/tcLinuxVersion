import os
import subprocess
import threading

import pytest
from PyQt6.QtCore import QSettings, Qt

from tlc import cmdline, terminal


@pytest.fixture
def fs(tmp_path):
    root = tmp_path / "root"
    (root / "sub dir").mkdir(parents=True)
    (root / "b.txt").write_text("bb")
    (root / "run.sh").write_text("#!/bin/sh\n")
    (root / "run.sh").chmod(0o755)
    (tmp_path / "other").mkdir()
    return tmp_path


class CallList(list):
    procs: list


@pytest.fixture
def popen(monkeypatch):
    calls = CallList()

    class FakeProc:
        def __init__(self, argv, **kw):
            self.waited = threading.Event()
            calls.append((argv, kw))
            procs.append(self)

        def wait(self):
            self.waited.set()
            return 0

    procs = []
    fake = FakeProc
    calls.procs = procs

    monkeypatch.setattr(subprocess, "Popen", fake)
    return calls


@pytest.fixture
def term(monkeypatch):
    calls = []
    monkeypatch.setattr(terminal, "open_terminal", lambda cwd, cmd=None: calls.append(cwd))
    return calls


def which_only(monkeypatch, *progs):
    monkeypatch.setattr(cmdline.shutil, "which", lambda p: f"/usr/bin/{p}" if p in progs else None)


# ---------------------------------------------------------------- parser
@pytest.mark.parametrize("text", ["", "   "])
def test_empty_is_noop(text, fs):
    assert cmdline.parse(text, str(fs)).kind == cmdline.NOOP


@pytest.mark.parametrize("word", ["terminal", "CMD", "Term", "consola"])
def test_terminal_words(word, fs):
    assert cmdline.parse(word, str(fs)).kind == cmdline.TERMINAL


def test_code_with_and_without_args(fs, monkeypatch):
    which_only(monkeypatch, "code")
    cwd = str(fs / "root")
    assert cmdline.parse("VSCode", cwd).argv == ["/usr/bin/code", cwd]
    a = cmdline.parse("code 'b.txt' x", cwd)
    assert a.kind == cmdline.EXEC and a.argv == ["/usr/bin/code", "b.txt", "x"]


def test_code_not_installed(fs, monkeypatch):
    which_only(monkeypatch)
    a = cmdline.parse("code", str(fs))
    assert a.kind == cmdline.ERROR and "VS Code" in a.message


def test_cd_variants(fs):
    root = str(fs / "root")
    assert cmdline.parse("cd 'sub dir'", root).path == str(fs / "root" / "sub dir")
    assert cmdline.parse("cd ..", root).path == str(fs)
    assert cmdline.parse("CD", root).path == os.path.expanduser("~")
    assert cmdline.parse("cd ~", root).path == os.path.expanduser("~")
    assert cmdline.parse(f"cd {fs / 'other'}", root).path == str(fs / "other")
    bad = cmdline.parse("cd nope", root)
    assert bad.kind == cmdline.ERROR and "No existe" in bad.message
    assert cmdline.parse("cd a b", root).kind == cmdline.ERROR


def test_exec_without_shell(fs, monkeypatch):
    which_only(monkeypatch, "ls")
    a = cmdline.parse('ls -l "sub dir"', str(fs / "root"))
    assert a.kind == cmdline.EXEC and a.argv == ["/usr/bin/ls", "-l", "sub dir"]


def test_exec_relative_program(fs, monkeypatch):
    which_only(monkeypatch)
    a = cmdline.parse("./run.sh arg", str(fs / "root"))
    assert a.kind == cmdline.EXEC and a.argv == [str(fs / "root" / "run.sh"), "arg"]


def test_not_found(fs, monkeypatch):
    which_only(monkeypatch)
    a = cmdline.parse("noexiste -x", str(fs))
    assert a.kind == cmdline.ERROR and a.message == "Comando no encontrado: noexiste"


@pytest.mark.parametrize("text", ["ls | wc -l", "echo a > f", "a; b", "echo $HOME", "ls *.txt", "a && b",
                                  "echo `date`", "ls ?.py", "cat < f"])
def test_shell_meta(text, fs, monkeypatch):
    which_only(monkeypatch)
    a = cmdline.parse(text, str(fs))
    assert a.kind == cmdline.SHELL and a.argv == ["/bin/sh", "-c", "--", text]


def test_unclosed_quote_is_error(fs):
    a = cmdline.parse('echo "hola | x', str(fs))
    assert a.kind == cmdline.ERROR and "sintaxis" in a.message


# ---------------------------------------------------------------- despacho
def test_execute_dispatch(fs, popen, term, monkeypatch):
    cwd = str(fs / "root")
    which_only(monkeypatch, "ls")
    assert cmdline.execute(cmdline.parse("terminal", cwd), cwd) is None
    assert term == [cwd]
    assert cmdline.execute(cmdline.parse("ls -a", cwd), cwd) is None
    assert cmdline.execute(cmdline.parse("ls | wc", cwd), cwd) is None
    assert [c[0] for c in popen] == [["/usr/bin/ls", "-a"], ["/bin/sh", "-c", "--", "ls | wc"]]
    for _argv, kw in popen:
        assert kw["cwd"] == cwd and kw["start_new_session"] is True
        assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    went = []
    assert cmdline.execute(cmdline.parse("cd ..", cwd), cwd, navigate=went.append) is None
    assert went == [str(fs)]


def test_execute_errors_never_raise(fs, monkeypatch):
    def boom(*a, **k):
        raise OSError(13, "Permiso denegado")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(terminal, "open_terminal", lambda cwd: (_ for _ in ()).throw(OSError("sin terminal")))
    which_only(monkeypatch, "ls")
    assert "Permiso denegado" in cmdline.execute(cmdline.parse("ls", str(fs)), str(fs))
    assert "sin terminal" in cmdline.execute(cmdline.parse("term", str(fs)), str(fs))
    assert cmdline.execute(cmdline.parse("nada", str(fs)), str(fs)) == "Comando no encontrado: nada"


# ---------------------------------------------------------------- historial
def test_history_dedup_limit_and_navigation():
    h = cmdline.History(limit=3)
    for c in ("a", "a", "b", "c", "d"):
        h.add(c)
    assert h.items == ["b", "c", "d"]
    assert h.prev("draft") == "d"
    assert h.prev("") == "c"
    assert h.prev("") == "b"
    assert h.prev("") is None
    assert h.next() == "c"
    assert h.next() == "d"
    assert h.next() == "draft"
    assert h.next() is None


def test_history_max_default():
    h = cmdline.History()
    for i in range(80):
        h.add(f"c{i}")
    assert len(h.items) == cmdline.HISTORY_MAX and h.items[-1] == "c79"


# ---------------------------------------------------------------- ventana
@pytest.fixture
def win(qtbot, fs, tmp_path, monkeypatch):
    from tlc.main_window import MainWindow
    s = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    w = MainWindow(settings=s, left=str(fs / "root"), right=str(fs / "other"))
    qtbot.addWidget(w)
    w.show()
    w.errors = []
    monkeypatch.setattr(w, "error", w.errors.append)
    return w


def test_layout_row_between_splitter_and_footer(win, fs):
    lay = win.centralWidget().layout()
    assert lay.itemAt(0).widget() is win.splitter
    row = lay.itemAt(1).layout()
    assert row.indexOf(win.cmd_edit) >= 0 and row.indexOf(win.cmd_label) >= 0
    assert lay.itemAt(2).layout().indexOf(win.footer_buttons["F5"]) >= 0
    assert win.cmd_edit.placeholderText()


def test_label_follows_active_panel_and_path(win, fs):
    assert win.cmd_label.toolTip() == str(fs / "root")
    win.set_active(win.right)
    assert win.cmd_label.toolTip() == str(fs / "other")
    win.left.navigate(str(fs))  # panel inactivo: no cambia
    assert win.cmd_label.toolTip() == str(fs / "other")
    win.right.navigate(str(fs))
    assert win.cmd_label.toolTip() == str(fs)


def test_enter_runs_in_active_panel_and_returns_focus(qtbot, win, fs, popen, monkeypatch):
    which_only(monkeypatch, "ls")
    win.set_active(win.right)
    win.cmd_edit.setFocus()
    qtbot.keyClicks(win.cmd_edit, "ls -l")
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Return)
    assert popen[0][0] == ["/usr/bin/ls", "-l"] and popen[0][1]["cwd"] == str(fs / "other")
    assert win.cmd_edit.text() == "" and win.right.view.hasFocus()
    assert win.cmd_history.items == ["ls -l"]


def test_empty_enter_and_errors(qtbot, win, fs, popen, monkeypatch):
    which_only(monkeypatch)
    win.cmd_edit.setFocus()
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Return)
    assert not popen and not win.errors
    win.cmd_edit.setText("noexiste")
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Return)
    assert win.errors == ["Comando no encontrado: noexiste"] and not popen
    assert win.cmd_edit.text() == "noexiste"  # se conserva para corregir


def test_cd_navigates_active_panel(qtbot, win, fs):
    win.cmd_edit.setText("cd 'sub dir'")
    win.run_cmdline()
    assert win.left.path == str(fs / "root" / "sub dir")
    assert win.cmd_label.toolTip() == win.left.path


def test_terminal_from_window(win, fs, term):
    win.cmd_edit.setText("consola")
    win.run_cmdline()
    assert term == [str(fs / "root")] and not win.errors


def test_escape_clears_and_focuses_panel(qtbot, win):
    win.cmd_edit.setFocus()
    qtbot.keyClicks(win.cmd_edit, "abc")
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Escape)
    assert win.cmd_edit.text() == "" and win.left.view.hasFocus()


def test_history_keys_and_persistence(qtbot, win, fs, tmp_path, popen, monkeypatch):
    from tlc.main_window import MainWindow
    which_only(monkeypatch, "ls", "pwd")
    for c in ("ls", "pwd", "pwd"):
        win.cmd_edit.setText(c)
        win.run_cmdline()
    assert win.cmd_history.items == ["ls", "pwd"]
    win.cmd_edit.setFocus()
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Up)
    assert win.cmd_edit.text() == "pwd"
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Up)
    assert win.cmd_edit.text() == "ls"
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Down)
    assert win.cmd_edit.text() == "pwd"
    win.save_settings()
    w2 = MainWindow(settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(w2)
    assert w2.cmd_history.items == ["ls", "pwd"]


def test_focus_shortcut_and_ctrl_enter_inserts_name(qtbot, win):
    win.left.view.setFocus()
    win.left.select_name("sub dir")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert win.cmd_edit.text() == "'sub dir' "
    assert win.left.path.endswith("root")  # no entró en la carpeta
    win.left.select_name("b.txt")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert win.cmd_edit.text() == "'sub dir' b.txt "
    qtbot.keyClick(win.left.view, Qt.Key.Key_E, Qt.KeyboardModifier.ControlModifier)
    assert win.cmd_edit.hasFocus()


def test_typing_does_not_trigger_global_shortcuts(qtbot, win, fs, monkeypatch):
    from tlc import dialogs
    called = []
    monkeypatch.setattr(dialogs, "confirm_delete", lambda *a: called.append("del") or (False, False))
    monkeypatch.setattr(win, "mark_pattern", lambda m: called.append("pat"))
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, Qt.Key.Key_E, Qt.KeyboardModifier.ControlModifier)
    assert win.cmd_edit.hasFocus()
    qtbot.keyClicks(win.cmd_edit, "a+b-c*d")
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Home)
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Delete)
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_End)
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Backspace)
    qtbot.keyClick(win.cmd_edit, Qt.Key.Key_Tab)
    assert win.cmd_edit.text() == "+b-c*"
    assert called == [] and win.active is win.left and win.cmd_edit.hasFocus()
    assert win.left.path == str(fs / "root")  # Backspace no subió de carpeta


# ---------------------------------------------------------------- ciclo 1
def test_spawn_reaps_child(fs, popen, monkeypatch):
    """R1: el hijo se recoge (wait) en un hilo daemon: no queda zombi."""
    cmdline.spawn(["/usr/bin/true"], str(fs))
    assert popen.procs[0].waited.wait(2)


def test_open_terminal_reaps_child(fs, popen, monkeypatch):
    monkeypatch.setattr(terminal, "find_terminal", lambda: "xterm")
    terminal.open_terminal(str(fs))
    assert popen[0][1]["cwd"] == str(fs) and popen.procs[0].waited.wait(2)


def test_spawn_real_child_not_zombie(fs):
    """R1 con un proceso real inocuo (/bin/true): tras salir, el hilo lo recoge."""
    import time
    procs = []
    orig = subprocess.Popen

    def spy(*a, **k):
        p = orig(*a, **k)
        procs.append(p)
        return p

    subprocess.Popen, saved = spy, subprocess.Popen
    try:
        cmdline.spawn(["/bin/true"], str(fs))
    finally:
        subprocess.Popen = saved
    deadline = time.monotonic() + 5
    while procs[0].returncode is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert procs[0].returncode == 0


def test_shell_text_starting_with_dash(fs, monkeypatch):
    """R5: '-x; echo' no se interpreta como opción de sh."""
    which_only(monkeypatch)
    a = cmdline.parse("-x 2>/dev/null; echo ok", str(fs))
    assert a.kind == cmdline.SHELL and a.argv[:3] == ["/bin/sh", "-c", "--"]
    out = subprocess.run(a.argv, capture_output=True, text=True, cwd=str(fs))
    assert out.stdout.strip() == "ok"


@pytest.mark.parametrize("value,expected", [
    ("ls", ["ls"]), ("", []), ("  ", []), (5, []), (None, []), ({"a": 1}, []),
    (["ls", 3, None, "", "pwd"], ["ls", "pwd"]),
])
def test_load_history_robust(value, expected):
    assert cmdline.load_history(value) == expected
    assert cmdline.History(value).items == expected


@pytest.mark.parametrize("raw", ["ls", "@Variant(\\0\\0\\0\\x2\\0\\0\\0\\x5)", "42", ""])
def test_window_survives_corrupt_history(qtbot, fs, tmp_path, raw):
    """R4: el historial corrupto en el .conf nunca produce un traceback."""
    from tlc.main_window import MainWindow
    ini = tmp_path / "c.ini"
    ini.write_text(f"[cmdline]\nhistory={raw}\n")
    w = MainWindow(settings=QSettings(str(ini), QSettings.Format.IniFormat))
    qtbot.addWidget(w)
    assert all(isinstance(x, str) and x for x in w.cmd_history.items)
    assert w.cmd_history.items in ([], [raw])


def test_cd_without_permission_single_error(qtbot, win, fs):
    """R3: navigate del panel ya avisa; execute no añade un segundo error."""
    shown = []
    win.left.errorOccurred.disconnect()
    win.left.errorOccurred.connect(shown.append)
    locked = fs / "root" / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("ejecutando como root")
        win.cmd_edit.setText("cd locked")
        win.run_cmdline()
    finally:
        locked.chmod(0o755)
    assert len(shown) == 1 and win.errors == []
    assert win.cmd_edit.text() == "cd locked" and win.cmd_history.items == []


@pytest.mark.parametrize("key,mods", [
    (Qt.Key.Key_F8, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_F8, Qt.KeyboardModifier.ShiftModifier),
    (Qt.Key.Key_Delete, Qt.KeyboardModifier.ShiftModifier),
    (Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier),
    (Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier),
])
def test_destructive_and_mark_shortcuts_blocked_in_cmdline(qtbot, win, monkeypatch, key, mods):
    """R2 (decisión CTO): desde la línea no se borra ni se cambian marcas."""
    from tlc import dialogs
    called = []
    monkeypatch.setattr(dialogs, "confirm_delete", lambda *a: called.append("del") or (False, False))
    monkeypatch.setattr(win, "mark_pattern", lambda m: called.append("pat"))
    win.left.mark_all()
    marked = set(win.left.model.marked)
    win.cmd_edit.setFocus()
    qtbot.keyClick(win.cmd_edit, key, mods)
    assert called == [] and win.left.model.marked == marked and win.cmd_edit.hasFocus()


@pytest.mark.parametrize("key,attr", [
    (Qt.Key.Key_F3, "a_view"), (Qt.Key.Key_F4, "a_edit"), (Qt.Key.Key_F5, "a_copy"),
    (Qt.Key.Key_F6, "a_move"), (Qt.Key.Key_F7, "a_mkdir"),
])
def test_f3_to_f7_still_active_in_cmdline(qtbot, win, key, attr):
    called = []
    action = getattr(win, attr)
    action.triggered.disconnect()  # sin diálogos ni procesos reales
    action.triggered.connect(lambda *_: called.append(attr))
    win.cmd_edit.setFocus()
    qtbot.keyClick(win.cmd_edit, key)
    assert called == [attr]


# ---------------------------------------------------------------- teclear en el panel (typeahead)
def test_typing_in_panel_goes_to_cmdline(qtbot, win, fs):
    win.left.view.setFocus()
    win.left.select_name("b.txt")
    qtbot.keyClicks(win.left.view, "l")
    assert win.cmd_edit.hasFocus() and win.cmd_edit.text() == "l"
    win.cmd_edit.setText("ls")
    win.cmd_edit.setCursorPosition(0)
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, "A", Qt.KeyboardModifier.ShiftModifier)  # Shift sí se permite
    assert win.cmd_edit.text() == "lsA" and win.cmd_edit.cursorPosition() == 3 and win.cmd_edit.hasFocus()
    assert win.left.current_entry().name == "b.txt"  # sin búsqueda por teclado en el panel
    assert win.left.path == str(fs / "root")


def test_panel_chars_keep_their_function(qtbot, win, fs, monkeypatch):
    called = []
    from tlc import main_window
    # la acción está enlazada con partial(self.mark_pattern): se intercepta el diálogo
    monkeypatch.setattr(main_window.QInputDialog, "getText",
                        lambda _w, title, *a, **k: called.append(title.lower()) or ("", False))
    monkeypatch.setattr(win.left, "invert_marks", lambda: called.append("invert"))
    win.left.view.setFocus()
    win.left.select_name("b.txt")
    for ch in "+-*":
        qtbot.keyClicks(win.left.view, ch)
    kp = Qt.KeyboardModifier.KeypadModifier
    for k in (Qt.Key.Key_Plus, Qt.Key.Key_Minus, Qt.Key.Key_Asterisk):
        qtbot.keyClick(win.left.view, k, kp)
    assert called == ["marcar", "desmarcar", "invert"] * 2
    qtbot.keyClick(win.left.view, Qt.Key.Key_Space)
    assert [e.name for e in win.left.marked_entries()] == ["b.txt"]
    assert win.cmd_edit.text() == "" and win.left.view.hasFocus()


def test_ctrl_alt_keys_not_typed(qtbot, win):
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, Qt.Key.Key_E, Qt.KeyboardModifier.ControlModifier)
    assert win.cmd_edit.text() == ""
    win.left.view.setFocus()
    qtbot.keyClick(win.left.view, Qt.Key.Key_X, Qt.KeyboardModifier.AltModifier)
    assert win.cmd_edit.text() == "" and win.left.view.hasFocus()


def test_enter_and_escape_with_pending_cmdline(qtbot, win, fs, popen, monkeypatch):
    which_only(monkeypatch, "ls")
    win.left.view.setFocus()
    win.left.select_name("sub dir")
    win.cmd_edit.setText("ls")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Return)
    assert popen[0][0] == ["/usr/bin/ls"] and popen[0][1]["cwd"] == str(fs / "root")
    assert win.left.path == str(fs / "root") and win.cmd_edit.text() == ""  # no entró en la carpeta
    win.cmd_edit.setText("algo")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Escape)
    assert win.cmd_edit.text() == "" and win.left.view.hasFocus() and len(popen) == 1


def test_enter_with_empty_cmdline_opens_as_before(qtbot, win, fs, popen):
    win.left.view.setFocus()
    win.left.select_name("sub dir")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Return)
    assert win.left.path == str(fs / "root" / "sub dir") and not popen
    qtbot.keyClick(win.left.view, Qt.Key.Key_Escape)  # Esc con línea vacía: nada
    assert win.left.path == str(fs / "root" / "sub dir")


def test_other_panel_keys_unchanged(qtbot, win, fs):
    win.left.view.setFocus()
    win.left.navigate(str(fs / "root" / "sub dir"))
    qtbot.keyClick(win.left.view, Qt.Key.Key_Backspace)
    assert win.left.path == str(fs / "root")
    qtbot.keyClick(win.left.view, Qt.Key.Key_Tab)
    assert win.active is win.right and win.right.view.hasFocus() and win.cmd_edit.text() == ""


def test_dead_key_and_ime_commit_go_to_cmdline(qtbot, win, fs):
    """R1: ´ + a llega por el método de entrada como commitString "á"."""
    from PyQt6.QtGui import QInputMethodEvent
    from PyQt6.QtWidgets import QApplication
    view = win.left.view
    view.setFocus()
    win.left.select_name("b.txt")
    assert view.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
    assert view.inputMethodQuery(Qt.InputMethodQuery.ImEnabled) is True
    qtbot.keyClick(view, Qt.Key.Key_Dead_Acute)  # la tecla muerta sola no hace nada
    QApplication.sendEvent(view, QInputMethodEvent("´", []))  # preedit pendiente: tampoco
    assert win.cmd_edit.text() == "" and view.hasFocus() and win.left.current_entry().name == "b.txt"
    ev = QInputMethodEvent()
    ev.setCommitString("á")
    QApplication.sendEvent(view, ev)
    assert win.cmd_edit.text() == "á" and win.cmd_edit.hasFocus()
    view.setFocus()
    ev = QInputMethodEvent()
    ev.setCommitString("+")  # tecla propia del panel: no se escribe
    QApplication.sendEvent(view, ev)
    assert win.cmd_edit.text() == "á" and win.left.path == str(fs / "root")
