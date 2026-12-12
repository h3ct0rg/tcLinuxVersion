import pytest

from tlc import terminal


@pytest.fixture(autouse=True)
def no_which(monkeypatch):
    # _flavor resuelve con which/realpath: se fija para no depender del sistema
    monkeypatch.setattr(terminal.shutil, "which", lambda p: None)


def test_ptyxis_without_cmd_opens_new_window_in_cwd():
    assert terminal.terminal_command("ptyxis", "/tmp/a b") == [
        "ptyxis", "--new-window", "--working-directory=/tmp/a b"]


def test_ptyxis_with_cmd_uses_execute():
    argv = terminal.terminal_command("ptyxis", "/tmp/a b", ["vim", "my file.txt"])
    assert argv == ["ptyxis", "--working-directory=/tmp/a b", "-x", "vim 'my file.txt'"]


def test_ptyxis_via_x_terminal_emulator_symlink(monkeypatch):
    monkeypatch.setattr(terminal.shutil, "which", lambda p: "/usr/bin/x-terminal-emulator")
    monkeypatch.setattr(terminal.os.path, "realpath", lambda p: "/usr/bin/ptyxis")
    assert terminal.terminal_command("x-terminal-emulator", "/d")[1:] == ["--new-window", "--working-directory=/d"]


def test_kgx_and_gnome_terminal_unchanged():
    assert terminal.terminal_command("kgx", "/d", ["top"]) == ["kgx", "--working-directory=/d", "--", "top"]
    assert terminal.terminal_command("gnome-terminal", "/d") == ["gnome-terminal", "--working-directory=/d"]


def test_open_terminal_passes_ptyxis_argv(monkeypatch):
    calls = []

    class FakeProc:
        def __init__(self, argv, **kw):
            calls.append((argv, kw))

        def wait(self):
            return 0

    monkeypatch.setattr(terminal, "find_terminal", lambda: "ptyxis")
    monkeypatch.setattr(terminal.subprocess, "Popen", FakeProc)
    terminal.open_terminal("/d")
    assert calls[0][0] == ["ptyxis", "--new-window", "--working-directory=/d"] and calls[0][1]["cwd"] == "/d"
