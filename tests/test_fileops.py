import os
import tarfile
import threading
import zipfile

import pytest

from tlc import fileops as fo
from tlc.fileops import Conflict, FileOpError, OpCancelled, OpControl


def w(p, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


@pytest.fixture
def tree(tmp_path):
    src = tmp_path / "src"
    w(src / "a.txt", "aaa")
    w(src / "sub" / "b.txt", "bbbb")
    w(src / "sub" / "deep" / "c.bin", "c" * 3000)
    (src / "link_to_a").symlink_to("a.txt")
    (src / "link_to_sub").symlink_to("sub")
    (tmp_path / "dst").mkdir()
    return tmp_path


# ---------------------------------------------------------------- resolver
def test_resolve_into_existing_dir(tree):
    pairs = fo.resolve_targets([str(tree / "src")], str(tree / "dst"))
    assert pairs == [(str(tree / "src"), str(tree / "dst" / "src"))]


def test_resolve_single_rename(tree):
    pairs = fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst" / "z.txt"))
    assert pairs == [(str(tree / "src" / "a.txt"), str(tree / "dst" / "z.txt"))]


def test_resolve_relative_and_multi(tree):
    s = [str(tree / "src" / "a.txt"), str(tree / "src" / "sub")]
    pairs = fo.resolve_targets(s, "newdir", base_dir=str(tree))
    assert [d for _, d in pairs] == [str(tree / "newdir" / "a.txt"), str(tree / "newdir" / "sub")]


def test_resolve_empty():
    with pytest.raises(FileOpError):
        fo.resolve_targets([], "/x")


# ---------------------------------------------------------------- copiar
def test_copy_recursive_preserves_symlinks(tree):
    ctl = OpControl()
    fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    d = tree / "dst" / "src"
    assert ctl.errors == []
    assert (d / "a.txt").read_text() == "aaa"
    assert (d / "sub" / "deep" / "c.bin").read_text() == "c" * 3000
    assert (d / "link_to_a").is_symlink() and os.readlink(d / "link_to_a") == "a.txt"
    assert (d / "link_to_sub").is_symlink()
    assert (tree / "src" / "a.txt").exists()  # origen intacto
    assert ctl.done == ctl.total == 3 + 4 + 3000


def test_copy_into_itself_refused(tree):
    src = str(tree / "src")
    for target in (src, str(tree / "src" / "sub"), str(tree / "src" / "sub" / "x")):
        with pytest.raises(FileOpError):
            fo.copy_items(fo.resolve_targets([src], target), OpControl())


def test_copy_into_itself_via_symlink_refused(tree):
    (tree / "dst" / "alias").symlink_to(tree / "src" / "sub")
    with pytest.raises(FileOpError):
        fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst" / "alias")), OpControl())
    with pytest.raises(FileOpError):
        fo.move_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst" / "alias")), OpControl())
    assert (tree / "src" / "a.txt").exists()


def test_copy_same_file_refused(tree):
    a = str(tree / "src" / "a.txt")
    with pytest.raises(FileOpError):
        fo.copy_items([(a, a)], OpControl())
    with pytest.raises(FileOpError):
        fo.copy_items(fo.resolve_targets([a], str(tree / "src")), OpControl())


def test_copy_conflict_skip_by_default(tree):
    w(tree / "dst" / "a.txt", "old")
    ctl = OpControl()
    fo.copy_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")), ctl)
    assert (tree / "dst" / "a.txt").read_text() == "old"
    assert ctl.skipped == 1


def test_copy_conflict_overwrite(tree):
    w(tree / "dst" / "a.txt", "old")
    asked = []
    ctl = OpControl(conflict=lambda s, d: asked.append(d) or Conflict.OVERWRITE)
    fo.copy_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")), ctl)
    assert (tree / "dst" / "a.txt").read_text() == "aaa"
    assert asked == [str(tree / "dst" / "a.txt")]


def test_copy_conflict_all_and_none(tree):
    fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), OpControl())
    for f in ("a.txt", "sub/b.txt"):
        (tree / "dst" / "src" / f).write_text("old")
    calls = []
    ctl = OpControl(conflict=lambda s, d: calls.append(d) or Conflict.OVERWRITE_ALL)
    fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    assert len(calls) == 1
    assert (tree / "dst" / "src" / "sub" / "b.txt").read_text() == "bbbb"
    for f in ("a.txt", "sub/b.txt"):
        (tree / "dst" / "src" / f).write_text("old")
    calls.clear()
    ctl = OpControl(conflict=lambda s, d: calls.append(d) or Conflict.SKIP_ALL)
    fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    assert len(calls) == 1
    assert (tree / "dst" / "src" / "sub" / "b.txt").read_text() == "old"


def test_copy_conflict_cancel(tree):
    w(tree / "dst" / "a.txt", "old")
    ctl = OpControl(conflict=lambda s, d: Conflict.CANCEL)
    with pytest.raises(OpCancelled):
        fo.copy_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")), ctl)
    assert (tree / "dst" / "a.txt").read_text() == "old"


def test_copy_overwrite_symlink_does_not_write_through(tree):
    victim = w(tree / "victim.txt", "keep")
    (tree / "dst" / "a.txt").symlink_to(victim)
    ctl = OpControl(conflict=lambda s, d: Conflict.OVERWRITE)
    fo.copy_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")), ctl)
    assert victim.read_text() == "keep"
    assert not (tree / "dst" / "a.txt").is_symlink()
    assert (tree / "dst" / "a.txt").read_text() == "aaa"


def test_copy_cancel_leaves_no_partial(tree, monkeypatch):
    monkeypatch.setattr(fo, "CHUNK", 100)
    ctl = OpControl()
    ctl.progress_cb = lambda done, total, cur: ctl.cancel() if done > 150 else None
    with pytest.raises(OpCancelled):
        fo.copy_items(fo.resolve_targets([str(tree / "src" / "sub" / "deep" / "c.bin")], str(tree / "dst")), ctl)
    assert os.listdir(tree / "dst") == []


def test_copy_permission_error_reported(tree):
    if os.geteuid() == 0:
        pytest.skip("root ignora permisos")
    locked = tree / "src" / "locked.txt"
    w(locked, "secret")
    locked.chmod(0)
    try:
        ctl = OpControl()
        fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
        assert any("locked.txt" in p for p, _ in ctl.errors)
        assert (tree / "dst" / "src" / "a.txt").exists()
    finally:
        locked.chmod(0o644)


def test_copy_progress_reports(tree):
    seen = []
    ctl = OpControl(progress=lambda d, t, c: seen.append((d, t)))
    fo.copy_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    assert seen and seen[-1][0] == seen[-1][1]


# ---------------------------------------------------------------- mover
def test_move_dir(tree):
    ctl = OpControl()
    fo.move_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    assert not (tree / "src").exists()
    assert (tree / "dst" / "src" / "sub" / "b.txt").read_text() == "bbbb"
    assert (tree / "dst" / "src" / "link_to_a").is_symlink()


def test_move_rename_single(tree):
    fo.move_items(fo.resolve_targets([str(tree / "src" / "a.txt")], "renamed.txt",
                                     base_dir=str(tree / "src")), OpControl())
    assert (tree / "src" / "renamed.txt").read_text() == "aaa"
    assert not (tree / "src" / "a.txt").exists()


def test_move_into_itself_refused(tree):
    with pytest.raises(FileOpError):
        fo.move_items(fo.resolve_targets([str(tree / "src")], str(tree / "src" / "sub")), OpControl())
    assert (tree / "src" / "sub" / "b.txt").exists()


def test_move_merge_with_conflicts(tree):
    w(tree / "dst" / "src" / "a.txt", "old")
    w(tree / "dst" / "src" / "other.txt", "other")
    ctl = OpControl()  # omitir por defecto
    fo.move_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    assert (tree / "dst" / "src" / "a.txt").read_text() == "old"
    assert (tree / "dst" / "src" / "other.txt").exists()
    assert (tree / "dst" / "src" / "sub" / "b.txt").exists()
    # el omitido sigue en el origen, que no se borra
    assert (tree / "src" / "a.txt").read_text() == "aaa"
    assert not (tree / "src" / "sub").exists()


def test_move_overwrite(tree):
    w(tree / "dst" / "a.txt", "old")
    fo.move_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")),
                  OpControl(conflict=lambda s, d: Conflict.OVERWRITE))
    assert (tree / "dst" / "a.txt").read_text() == "aaa"
    assert not (tree / "src" / "a.txt").exists()


def test_move_cross_device_fallback(tree, monkeypatch):
    import errno
    real_rename = os.rename

    def fake_rename(a, b):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(fo.os, "rename", fake_rename)
    ctl = OpControl()
    fo.move_items(fo.resolve_targets([str(tree / "src")], str(tree / "dst")), ctl)
    monkeypatch.setattr(fo.os, "rename", real_rename)
    assert ctl.errors == []
    assert not (tree / "src").exists()
    assert (tree / "dst" / "src" / "link_to_sub").is_symlink()
    assert (tree / "dst" / "src" / "sub" / "deep" / "c.bin").stat().st_size == 3000


# ---------------------------------------------------------------- borrar
def test_delete_permanent_does_not_follow_symlinks(tree):
    outside = tree / "outside"
    w(outside / "precious.txt", "keep")
    (tree / "src" / "evil").symlink_to(outside)
    ctl = OpControl()
    fo.delete_permanent([str(tree / "src")], ctl)
    assert not (tree / "src").exists()
    assert (outside / "precious.txt").read_text() == "keep"
    assert ctl.errors == []


def test_delete_symlink_itself_only(tree):
    link = tree / "dst" / "l"
    link.symlink_to(tree / "src")
    fo.delete_permanent([str(link)], OpControl())
    assert not link.exists() and not link.is_symlink()
    assert (tree / "src" / "a.txt").exists()


def test_delete_refuses_root_and_home():
    with pytest.raises(FileOpError):
        fo.delete_permanent(["/"], OpControl())
    with pytest.raises(FileOpError):
        fo.delete_permanent([os.path.expanduser("~")], OpControl())
    with pytest.raises(FileOpError):
        fo.trash_items([os.path.expanduser("~") + "/"], OpControl())


def test_delete_cancel(tree):
    ctl = OpControl()
    ctl.cancel()
    with pytest.raises(OpCancelled):
        fo.delete_permanent([str(tree / "src")], ctl)
    assert (tree / "src" / "a.txt").exists()


def test_trash_uses_gio(tree, monkeypatch):
    calls = []

    class R:
        returncode = 0
        stderr = ""

    def fake_run(argv, **kw):
        calls.append(argv)
        os.unlink(argv[-1])
        return R()
    monkeypatch.setattr(fo.subprocess, "run", fake_run)
    monkeypatch.setattr(fo.shutil, "which", lambda n: "/usr/bin/gio")
    ctl = OpControl()
    fo.trash_items([str(tree / "src" / "a.txt")], ctl)
    assert calls == [["/usr/bin/gio", "trash", "--", str(tree / "src" / "a.txt")]]
    assert ctl.errors == []


def test_trash_missing_reports_error(tree):
    ctl = OpControl()
    fo.trash_items([str(tree / "nope")], ctl)
    assert len(ctl.errors) == 1


# ---------------------------------------------------------------- renombrar / crear
def test_rename(tree):
    new = fo.rename_item(str(tree / "src" / "a.txt"), "b.md")
    assert os.path.basename(new) == "b.md" and (tree / "src" / "b.md").exists()


def test_rename_conflict_and_invalid(tree):
    w(tree / "src" / "z.txt")
    with pytest.raises(FileOpError):
        fo.rename_item(str(tree / "src" / "a.txt"), "z.txt")
    for bad in ("", "..", "a/b"):
        with pytest.raises(FileOpError):
            fo.rename_item(str(tree / "src" / "a.txt"), bad)
    assert (tree / "src" / "z.txt").read_text() == "x"


def test_mkdir(tree):
    p = fo.make_dir(str(tree), "nueva/anidada")
    assert os.path.isdir(p)
    with pytest.raises(FileOpError):
        fo.make_dir(str(tree), "nueva")
    for bad in ("", "../x", "/abs"):
        with pytest.raises(FileOpError):
            fo.make_dir(str(tree), bad)


def test_create_file(tree):
    p = fo.create_file(str(tree), "n.txt")
    assert os.path.isfile(p)
    with pytest.raises(FileExistsError):
        fo.create_file(str(tree), "n.txt")


# ---------------------------------------------------------------- comprimir / extraer
@pytest.mark.parametrize("fmt,ext", [("zip", ".zip"), ("tar.gz", ".tar.gz")])
def test_compress_extract_roundtrip(tree, fmt, ext):
    arc = str(tree / ("out" + ext))
    ctl = OpControl()
    fo.compress([str(tree / "src")], arc, fmt, ctl)
    assert ctl.errors == [] and fo.is_archive(arc)
    out = tree / "ex"
    fo.extract(arc, str(out), OpControl())
    assert (out / "src" / "sub" / "deep" / "c.bin").read_text() == "c" * 3000
    assert (out / "src" / "a.txt").read_text() == "aaa"
    if fmt == "tar.gz":
        assert (out / "src" / "link_to_a").is_symlink()
    assert fo.archive_stem(arc) == "out"


def test_compress_archive_inside_source_excluded(tree):
    arc = str(tree / "src" / "self.zip")
    fo.compress([str(tree / "src")], arc, "zip", OpControl())
    with zipfile.ZipFile(arc) as zf:
        assert not any(n.endswith("self.zip") for n in zf.namelist())


def test_extract_zip_slip_blocked(tree):
    arc = tree / "evil.zip"
    with zipfile.ZipFile(arc, "w") as zf:
        zf.writestr("../escaped.txt", "bad")
        zf.writestr("ok.txt", "good")
    ctl = OpControl()
    fo.extract(str(arc), str(tree / "ex"), ctl)
    assert not (tree / "escaped.txt").exists()
    assert (tree / "ex" / "ok.txt").read_text() == "good"
    assert len(ctl.errors) == 1


def test_extract_tar_traversal_blocked(tree):
    arc = tree / "evil.tar.gz"
    payload = w(tree / "payload.txt", "bad")
    with tarfile.open(arc, "w:gz") as tf:
        tf.add(payload, arcname="../../escaped.txt")
    ctl = OpControl()
    fo.extract(str(arc), str(tree / "ex"), ctl)
    assert not (tree.parent / "escaped.txt").exists()
    assert len(ctl.errors) == 1


def test_extract_conflict_skip(tree):
    arc = str(tree / "a.zip")
    fo.compress([str(tree / "src" / "a.txt")], arc, "zip", OpControl())
    w(tree / "ex" / "a.txt", "old")
    ctl = OpControl()
    fo.extract(arc, str(tree / "ex"), ctl)
    assert (tree / "ex" / "a.txt").read_text() == "old"


# ---------------------------------------------------------------- utilidades
def test_tree_size_and_is_inside(tree):
    b, f, d = fo.tree_size(str(tree / "src"))
    assert b == 3 + 4 + 3000 and f == 5 and d == 3
    assert fo.is_inside(str(tree / "src" / "sub"), str(tree / "src"))
    assert not fo.is_inside(str(tree / "src2"), str(tree / "src"))


def test_tree_size_cancel(tree):
    ev = threading.Event()
    ev.set()
    assert fo.tree_size(str(tree / "src"), ev)[0] == 0


# ---------------------------------------------------------------- R1: symlink sobre su destino
def _yes(s, d):
    return Conflict.OVERWRITE


@pytest.mark.parametrize("op", [fo.copy_items, fo.move_items])
def test_symlink_onto_its_target_refused_top_level(tree, op):
    d = tree / "d"
    w(d / "a", "precious")
    (d / "ln").symlink_to("a")
    with pytest.raises(FileOpError):
        op([(str(d / "ln"), str(d / "a"))], OpControl(conflict=_yes))
    # vía destino-carpeta: ln en otra carpeta apuntando a dst/ln
    (tree / "dst" / "ln").write_text("real")
    (d / "ln").unlink()
    (d / "ln").symlink_to(tree / "dst" / "ln")
    with pytest.raises(FileOpError):
        op(fo.resolve_targets([str(d / "ln")], str(tree / "dst")), OpControl(conflict=_yes))
    assert (d / "a").read_text() == "precious"
    assert not (tree / "dst" / "ln").is_symlink() and (tree / "dst" / "ln").read_text() == "real"


@pytest.mark.parametrize("op", [fo.copy_items, fo.move_items])
def test_symlink_onto_its_target_refused_nested(tree, op):
    target = w(tree / "dst" / "pkg" / "data.txt", "precious")
    w(tree / "src2" / "pkg" / "other.txt", "o")
    (tree / "src2" / "pkg" / "data.txt").symlink_to(target)
    asked = []
    ctl = OpControl(conflict=lambda s, d: asked.append(d) or Conflict.OVERWRITE)
    op(fo.resolve_targets([str(tree / "src2" / "pkg")], str(tree / "dst")), ctl)
    assert target.read_text() == "precious" and not target.is_symlink()
    assert asked == []  # se rechaza sin preguntar
    assert len(ctl.errors) == 1 and "mismo archivo" in ctl.errors[0][1]
    assert (tree / "dst" / "pkg" / "other.txt").exists()
    assert (tree / "src2" / "pkg" / "data.txt").is_symlink()  # el origen no se pierde al mover


def test_symlink_replacing_symlink_allowed(tree):
    d = tree / "d"
    w(d / "a", "x")
    (d / "ln").symlink_to("a")
    (tree / "dst" / "ln").symlink_to(d / "a")
    ctl = OpControl(conflict=_yes)
    fo.copy_items([(str(d / "ln"), str(tree / "dst" / "ln"))], ctl)
    assert ctl.errors == [] and os.readlink(tree / "dst" / "ln") == "a"
    assert (d / "a").read_text() == "x"


def test_hardlink_onto_itself_refused(tree):
    os.link(tree / "src" / "a.txt", tree / "dst" / "a.txt")
    with pytest.raises(FileOpError):
        fo.copy_items(fo.resolve_targets([str(tree / "src" / "a.txt")], str(tree / "dst")),
                      OpControl(conflict=_yes))


# ------------------------------------------------- regresiones R1–R6
def _no_hang(fn, timeout=5):
    """Ejecuta fn en un hilo; falla (sin colgar pytest) si se bloquea."""
    box = {}

    def run():
        try:
            box["ret"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["exc"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "la operación se bloqueó"
    if "exc" in box:
        raise box["exc"]
    return box.get("ret")


def test_extract_zip_existing_symlink_in_dest_blocked(tree):  # R1
    outside = tree / "outside"
    outside.mkdir()
    ex = tree / "ex"
    ex.mkdir()
    (ex / "lnk").symlink_to(outside)
    arc = tree / "evil.zip"
    with zipfile.ZipFile(arc, "w") as zf:
        zf.writestr("lnk/x.txt", "bad")
        zf.writestr("ok.txt", "good")
    ctl = OpControl()
    fo.extract(str(arc), str(ex), ctl)
    assert not (outside / "x.txt").exists()
    assert (ex / "ok.txt").read_text() == "good"
    assert len(ctl.errors) == 1


def test_extract_zip_bad_member_cleans_tmp_and_continues(tree, monkeypatch):  # R3
    arc = tree / "a.zip"
    with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bad.txt", "x" * 5000)
        zf.writestr("enc.txt", "y")
        zf.writestr("good.txt", "good")
    real_open = zipfile.ZipFile.open

    def fake_open(self, info, *a, **k):
        name = info.filename if isinstance(info, zipfile.ZipInfo) else info
        if name == "bad.txt":
            fi = real_open(self, info, *a, **k)
            fi._expected_crc = 0xDEAD  # CRC erróneo -> BadZipFile al final de la lectura
            return fi
        if name == "enc.txt":
            raise RuntimeError("File is encrypted, password required for extraction")
        return real_open(self, info, *a, **k)
    monkeypatch.setattr(zipfile.ZipFile, "open", fake_open)
    ctl = OpControl()
    fo.extract(str(arc), str(tree / "ex"), ctl)
    assert sorted(p for p, _ in ctl.errors) == ["bad.txt", "enc.txt"]
    assert sorted(os.listdir(tree / "ex")) == ["good.txt"]  # sin .tlc-part-* huérfanos


def test_extract_tar_overwrite_failure_keeps_original(tree, monkeypatch):  # R4
    import errno
    arc = str(tree / "a.tar.gz")
    fo.compress([str(tree / "src" / "a.txt")], arc, "tar.gz", OpControl())
    w(tree / "ex" / "a.txt", "original")

    def fail_extract(self, member, path="", **k):
        (tree / "ex" / member.name).write_text("parc")  # escritura parcial
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(tarfile.TarFile, "extract", fail_extract)
    ctl = OpControl(default_conflict=Conflict.OVERWRITE)
    fo.extract(arc, str(tree / "ex"), ctl)
    assert len(ctl.errors) == 1
    assert (tree / "ex" / "a.txt").read_text() == "original"
    assert os.listdir(tree / "ex") == ["a.txt"]


def test_extract_tar_overwrite_ok(tree):  # R4: la ruta feliz sigue funcionando
    arc = str(tree / "a.tar.gz")
    fo.compress([str(tree / "src")], arc, "tar.gz", OpControl())
    w(tree / "ex" / "src" / "a.txt", "old")
    ctl = OpControl(default_conflict=Conflict.OVERWRITE)
    fo.extract(arc, str(tree / "ex"), ctl)
    assert ctl.errors == []
    assert (tree / "ex" / "src" / "a.txt").read_text() == "aaa"
    assert os.readlink(tree / "ex" / "src" / "link_to_a") == "a.txt"
    assert not [n for n in os.listdir(tree / "ex" / "src") if "tlc-part" in n]


def test_zip_non_utf8_name_skipped_and_symlinks_roundtrip(tree):  # R5
    bad = os.fsencode(str(tree / "src")) + b"/bad\xff.txt"
    with open(bad, "wb") as f:
        f.write(b"z")
    arc = str(tree / "a.zip")
    ctl = OpControl()
    fo.compress([str(tree / "src")], arc, "zip", ctl)
    assert len(ctl.errors) == 1 and "bad" in ctl.errors[0][0]
    out = tree / "out"
    ctl = OpControl()
    fo.extract(arc, str(out), ctl)
    assert ctl.errors == []
    assert (out / "src" / "sub" / "b.txt").read_text() == "bbbb"
    assert (out / "src" / "link_to_a").is_symlink() and os.readlink(out / "src" / "link_to_a") == "a.txt"
    assert (out / "src" / "link_to_sub").is_symlink() and os.readlink(out / "src" / "link_to_sub") == "sub"


def test_extract_zip_symlink_escaping_refused(tree):  # R5 + R1
    arc = tree / "evil.zip"
    with zipfile.ZipFile(arc, "w") as zf:
        zi = zipfile.ZipInfo("lnk")
        zi.external_attr = (0o120000 | 0o777) << 16
        zf.writestr(zi, "../outside")
        zf.writestr("lnk/x.txt", "bad")
    ctl = OpControl()
    fo.extract(str(arc), str(tree / "ex"), ctl)
    assert not (tree / "ex" / "lnk").is_symlink()
    assert not (tree / "outside").exists()
    assert len(ctl.errors) >= 1


@pytest.mark.parametrize("existing", [False, True])
def test_move_fifo_cross_device_does_not_block(tree, monkeypatch, existing):  # R6
    import errno
    fifo = tree / "src" / "pipe"
    os.mkfifo(fifo)
    if existing:
        os.mkfifo(tree / "dst" / "pipe")

    def exdev(a, b):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(fo.os, "rename", exdev)
    monkeypatch.setattr(fo.os, "replace", exdev)
    ctl = OpControl(default_conflict=Conflict.OVERWRITE)
    _no_hang(lambda: fo.move_items([(str(fifo), str(tree / "dst" / "pipe"))], ctl))
    assert len(ctl.errors) == 1 and "especial" in ctl.errors[0][1]
    assert fifo.exists()  # el origen no se borra


def _chain_zip(path):
    with zipfile.ZipFile(path, "w") as zf:
        for name, link in (("x", "y/.."), ("y", ".")):
            zi = zipfile.ZipInfo(name)
            zi.external_attr = (0o120000 | 0o777) << 16
            zf.writestr(zi, link)
        zf.writestr("ok.txt", "good")


def _chain_tar(path):
    with tarfile.open(path, "w:gz") as tf:
        for name, link in (("x", "y/.."), ("y", ".")):
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname = tarfile.SYMTYPE, link
            tf.addfile(ti)


@pytest.mark.parametrize("make,ext", [(_chain_zip, "zip"), (_chain_tar, "tar.gz")])
def test_extract_chained_symlinks_escaping_removed(tree, make, ext):  # ciclo 1 (R-1 #3)
    arc = tree / f"chain.{ext}"
    make(arc)
    ex = tree / "ex"
    ctl = OpControl()
    fo.extract(str(arc), str(ex), ctl)
    for n in ("x", "y"):
        p = ex / n
        assert not p.is_symlink() or fo.is_inside(str(p), str(ex))
    if ext == "zip":  # tarfile (filtro data) ya normaliza y/.. -> "." y no escapa
        assert not (ex / "x").is_symlink()  # x resolvía al padre de ex
        assert any(name == "x" for name, _ in ctl.errors)
