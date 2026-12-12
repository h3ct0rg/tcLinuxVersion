import os
import socket
import threading

from tlc import viewer


def test_not_regular_reason(tmp_path):  # R2
    f = tmp_path / "a.txt"
    f.write_text("hola")
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    assert viewer.not_regular_reason(str(f)) is None
    assert "regular" in viewer.not_regular_reason(str(fifo))
    assert viewer.not_regular_reason(str(tmp_path)) == "Es una carpeta"
    assert viewer.not_regular_reason(str(tmp_path / "nope"))


def test_read_text_fifo_raises_without_blocking(tmp_path):  # R2
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    box = {}

    def run():
        try:
            viewer.read_text(str(fifo))
        except OSError as e:
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive() and "err" in box


def test_viewer_dialog_special_files_do_not_block(qtbot, tmp_path):  # R2
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    sock_path = str(tmp_path / "sock")
    s = socket.socket(socket.AF_UNIX)
    s.bind(sock_path)
    try:
        for p in (str(fifo), sock_path):
            v = viewer.ViewerDialog(p)  # antes: bloqueo indefinido con un FIFO
            qtbot.addWidget(v)
            assert v.kind == "text" and v.text.toPlainText() == ""
    finally:
        s.close()


def test_viewer_dialog_regular_file(qtbot, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hola")
    v = viewer.ViewerDialog(str(f))
    qtbot.addWidget(v)
    assert v.kind == "text" and v.text.toPlainText() == "hola"
