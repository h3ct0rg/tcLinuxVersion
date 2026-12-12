"""Operaciones de archivo puras (sin widgets Qt).

Todas las operaciones largas reciben un :class:`OpControl` que aporta:
cancelación, callback de progreso, callback de conflicto (sobrescritura)
y una lista de errores acumulados (las operaciones nunca abortan por un
error individual: lo registran y continúan con el resto).

Reglas de seguridad:
- Nunca se copia/mueve una carpeta dentro de sí misma (ni a través de symlinks).
- Los symlinks se copian como enlaces y nunca se siguen al borrar.
- Las copias de archivos se escriben a un temporal y se renombran al final,
  así una cancelación nunca deja el destino a medias ni destruye el original.
"""
from __future__ import annotations

import errno
import os
import shutil
import stat
import subprocess
import tarfile
import threading
import time
import zipfile
import zlib
from enum import Enum

CHUNK = 1024 * 1024


class Conflict(Enum):
    OVERWRITE = "overwrite"
    SKIP = "skip"
    OVERWRITE_ALL = "overwrite_all"
    SKIP_ALL = "skip_all"
    CANCEL = "cancel"


class FileOpError(Exception):
    """Error de validación u operación con mensaje para el usuario."""


class OpCancelled(Exception):
    """La operación fue cancelada por el usuario."""


def _msg(exc) -> str:
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc) or exc.__class__.__name__


class OpControl:
    """Estado compartido entre la operación (hilo de trabajo) y la UI."""

    def __init__(self, progress=None, conflict=None, default_conflict=Conflict.SKIP):
        self._cancel = threading.Event()
        self.progress_cb = progress
        self.conflict_cb = conflict
        self.default_conflict = default_conflict
        self.policy = None  # "overwrite" | "skip" tras Todos/Ninguno
        self.errors: list[tuple[str, str]] = []
        self.skipped = 0
        self.total = 0
        self.done = 0
        self.current = ""

    # cancelación
    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check(self):
        if self._cancel.is_set():
            raise OpCancelled()

    # progreso / errores
    def add_progress(self, n: int = 0, current: str | None = None):
        self.done += n
        if current is not None:
            self.current = current
        if self.progress_cb:
            self.progress_cb(self.done, self.total, self.current)

    def error(self, path: str, exc) -> None:
        self.errors.append((path, _msg(exc)))

    # conflictos
    def resolve_conflict(self, src: str, dst: str) -> bool:
        """Devuelve True si hay que sobrescribir ``dst``."""
        if self.policy == "overwrite":
            return True
        if self.policy == "skip":
            self.skipped += 1
            return False
        ans = self.conflict_cb(src, dst) if self.conflict_cb else self.default_conflict
        if ans == Conflict.CANCEL or ans is None:
            self.cancel()
            raise OpCancelled()
        if ans == Conflict.OVERWRITE_ALL:
            self.policy = "overwrite"
            return True
        if ans == Conflict.SKIP_ALL:
            self.policy = "skip"
        if ans == Conflict.OVERWRITE:
            return True
        self.skipped += 1
        return False


# --------------------------------------------------------------------- helpers

def _is_real_dir(path: str) -> bool:
    """Carpeta real (no symlink a carpeta)."""
    return os.path.isdir(path) and not os.path.islink(path)


def is_inside(path: str, parent: str) -> bool:
    """True si ``path`` es ``parent`` o está dentro (resolviendo symlinks)."""
    rp = os.path.realpath(path)
    pp = os.path.realpath(parent)
    if rp == pp:
        return True
    return rp.startswith(pp.rstrip(os.sep) + os.sep)


def tree_size(path: str, cancel: threading.Event | None = None) -> tuple[int, int, int]:
    """(bytes, archivos, carpetas) sin seguir symlinks. Tolerante a errores."""
    total = files = dirs = 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0, 0
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size if stat.S_ISREG(st.st_mode) else 0, 1, 0
    stack = [path]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        d = stack.pop()
        dirs += 1
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            files += 1
                            if e.is_file(follow_symlinks=False):
                                total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files, dirs


def count_entries(path: str) -> int:
    b, f, d = tree_size(path)
    return f + d


def _ensure_parent(dst: str):
    parent = os.path.dirname(dst)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)


def _remove(path: str):
    """Borrado permanente sin seguir symlinks (uso interno)."""
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


def validate_name(name: str) -> str:
    name = name.strip()
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise FileOpError(f"Nombre no válido: {name!r}")
    return name


# ------------------------------------------------------------ resolver destino

def resolve_targets(sources: list[str], dest: str, base_dir: str | None = None) -> list[tuple[str, str]]:
    """Convierte (orígenes, destino escrito por el usuario) en pares (src, dst).

    - Si ``dest`` es una carpeta existente, los elementos van dentro.
    - Si hay un solo origen y ``dest`` no es carpeta, es el nuevo nombre/ruta.
    - Con varios orígenes y destino inexistente, se crea esa carpeta.
    """
    if not sources:
        raise FileOpError("No hay elementos seleccionados")
    dest = os.path.expanduser(dest.strip())
    if not dest:
        raise FileOpError("Destino vacío")
    srcs = [os.path.abspath(s) for s in sources]
    if not os.path.isabs(dest):
        dest = os.path.join(base_dir or os.path.dirname(srcs[0]), dest)
    into_dir = dest.endswith(os.sep) or os.path.isdir(dest) or len(srcs) > 1
    dest = os.path.normpath(dest)
    if into_dir:
        return [(s, os.path.join(dest, os.path.basename(s))) for s in srcs]
    return [(srcs[0], dest)]


def same_target(src: str, dst: str) -> bool:
    """True si escribir en ``dst`` destruiría los datos de ``src``.

    Sigue ``src`` (p. ej. un symlink hacia ``dst``) pero no ``dst`` cuando éste es
    un symlink (reemplazar un enlace por otro es inofensivo).
    """
    if not os.path.lexists(dst) or os.path.islink(dst):
        return False
    try:
        return os.path.samefile(src, dst)
    except OSError:
        return False


def validate_pairs(pairs: list[tuple[str, str]], mode: str = "copy") -> None:
    """Lanza FileOpError ante combinaciones peligrosas o imposibles."""
    verb = "copiar" if mode == "copy" else "mover"
    for src, dst in pairs:
        if not os.path.lexists(src):
            raise FileOpError(f"No existe: {src}")
        if os.path.abspath(src) == os.path.abspath(dst):
            raise FileOpError(f"Origen y destino son el mismo: {src}")
        if same_target(src, dst):
            raise FileOpError(f"Origen y destino son el mismo archivo: {src} → {dst}")
        if _is_real_dir(src) and is_inside(dst, src):
            raise FileOpError(f"No se puede {verb} una carpeta dentro de sí misma: {src} → {dst}")


# -------------------------------------------------------------------- copiar

def copy_items(pairs: list[tuple[str, str]], ctl: OpControl) -> OpControl:
    validate_pairs(pairs, "copy")
    ctl.total = sum(tree_size(s)[0] for s, _ in pairs)
    for src, dst in pairs:
        ctl.check()
        try:
            _ensure_parent(dst)
            _copy(src, dst, ctl)
        except OpCancelled:
            raise
        except OSError as e:
            ctl.error(src, e)
    return ctl


def _copy(src: str, dst: str, ctl: OpControl) -> bool:
    """Copia recursiva. Devuelve True si se copió todo (sin omisiones/errores)."""
    ctl.check()
    st = os.lstat(src)
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        ctl.add_progress(0, src)
        if same_target(src, dst):
            ctl.error(src, f"Origen y destino son el mismo archivo: {dst}")
            return False
        if os.path.lexists(dst):
            if _is_real_dir(dst):
                ctl.error(dst, "Existe una carpeta con ese nombre")
                return False
            if not ctl.resolve_conflict(src, dst):
                return False
        _copy_link(src, dst)
        return True
    if stat.S_ISDIR(mode):
        ctl.add_progress(0, src)
        if os.path.lexists(dst) and not _is_real_dir(dst):
            if not ctl.resolve_conflict(src, dst):
                return False
            os.unlink(dst)
        if not os.path.lexists(dst):
            os.mkdir(dst, stat.S_IMODE(mode) | stat.S_IRWXU)
        ok = True
        try:
            names = sorted(os.listdir(src))
        except OSError as e:
            ctl.error(src, e)
            return False
        for name in names:
            s, d = os.path.join(src, name), os.path.join(dst, name)
            try:
                ok = _copy(s, d, ctl) and ok
            except OpCancelled:
                raise
            except OSError as e:
                ctl.error(s, e)
                ok = False
        try:
            shutil.copystat(src, dst, follow_symlinks=False)
        except OSError:
            pass
        return ok
    if not stat.S_ISREG(mode):
        ctl.error(src, "Tipo de archivo especial no soportado")
        return False
    if os.path.lexists(dst):
        if _is_real_dir(dst):
            ctl.error(dst, "Existe una carpeta con ese nombre")
            return False
        if same_target(src, dst):
            ctl.error(src, f"Origen y destino son el mismo archivo: {dst}")
            return False
        if not ctl.resolve_conflict(src, dst):
            ctl.add_progress(st.st_size, src)
            return False
    _copy_file(src, dst, ctl)
    return True


def _tmp_name(dst: str) -> str:
    d, b = os.path.split(dst)
    return os.path.join(d, f".{b}.tlc-part-{os.getpid()}-{threading.get_ident()}")


def _copy_link(src: str, dst: str):
    tmp = _tmp_name(dst)
    os.symlink(os.readlink(src), tmp)
    os.replace(tmp, dst)  # reemplaza el enlace/archivo, nunca sigue el destino


def _copy_file(src: str, dst: str, ctl: OpControl):
    ctl.add_progress(0, src)
    tmp = _tmp_name(dst)
    try:
        with open(src, "rb") as fi, open(tmp, "xb") as fo:
            while True:
                if ctl.cancelled:
                    raise OpCancelled()
                buf = fi.read(CHUNK)
                if not buf:
                    break
                fo.write(buf)
                ctl.add_progress(len(buf))
        shutil.copystat(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------- mover

def move_items(pairs: list[tuple[str, str]], ctl: OpControl) -> OpControl:
    validate_pairs(pairs, "move")
    ctl.total = sum(tree_size(s)[0] for s, _ in pairs)
    for src, dst in pairs:
        ctl.check()
        try:
            _ensure_parent(dst)
            _move(src, dst, ctl)
        except OpCancelled:
            raise
        except OSError as e:
            ctl.error(src, e)
    return ctl


def _move(src: str, dst: str, ctl: OpControl) -> bool:
    ctl.check()
    ctl.add_progress(0, src)
    if not os.path.lexists(dst):
        return _move_new(src, dst, ctl)
    src_dir, dst_dir = _is_real_dir(src), _is_real_dir(dst)
    if src_dir and dst_dir:
        # fusionar carpetas
        ok = True
        try:
            names = sorted(os.listdir(src))
        except OSError as e:
            ctl.error(src, e)
            return False
        for name in names:
            s, d = os.path.join(src, name), os.path.join(dst, name)
            try:
                ok = _move(s, d, ctl) and ok
            except OpCancelled:
                raise
            except OSError as e:
                ctl.error(s, e)
                ok = False
        if ok:
            try:
                os.rmdir(src)
            except OSError as e:
                ctl.error(src, e)
                ok = False
        return ok
    if dst_dir:
        ctl.error(dst, "Existe una carpeta con ese nombre")
        return False
    if same_target(src, dst):
        ctl.error(src, f"Origen y destino son el mismo archivo: {dst}")
        return False
    if not ctl.resolve_conflict(src, dst):
        ctl.add_progress(tree_size(src)[0])
        return False
    if src_dir:
        os.unlink(dst)  # dst es archivo o enlace
        return _move_new(src, dst, ctl)
    # archivo/enlace sobre archivo/enlace
    try:
        os.replace(src, dst)
        ctl.add_progress(os.lstat(dst).st_size if not os.path.islink(dst) else 0)
        return True
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    mode = os.lstat(src).st_mode
    if stat.S_ISLNK(mode):
        _copy_link(src, dst)
    elif stat.S_ISREG(mode):
        _copy_file(src, dst, ctl)
    else:  # FIFO/socket/dispositivo: abrirlo bloquearía el hilo
        ctl.error(src, "Tipo de archivo especial no soportado")
        return False
    os.unlink(src)
    return True


def _move_new(src: str, dst: str, ctl: OpControl) -> bool:
    size = tree_size(src)[0]
    try:
        os.rename(src, dst)
        ctl.add_progress(size)
        return True
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    # distinto sistema de archivos: copiar y borrar solo si todo salió bien
    errors_before = len(ctl.errors)
    ok = _copy(src, dst, ctl)
    if ok and len(ctl.errors) == errors_before:
        _remove(src)
        return True
    return False


# ------------------------------------------------------------------- borrar

PROTECTED = {"/"}


def _check_deletable(path: str):
    ap = os.path.abspath(path)
    if ap in PROTECTED or ap == os.path.abspath(os.path.expanduser("~")):
        raise FileOpError(f"Por seguridad no se permite borrar {ap}")


def delete_permanent(paths: list[str], ctl: OpControl) -> OpControl:
    for p in paths:
        _check_deletable(p)
    ctl.total = sum(count_entries(p) for p in paths)
    for p in paths:
        ctl.check()
        try:
            _rm(p, ctl)
        except OpCancelled:
            raise
        except OSError as e:
            ctl.error(p, e)
    return ctl


def _rm(path: str, ctl: OpControl):
    ctl.check()
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):  # lstat: un symlink nunca entra aquí
        with os.scandir(path) as it:
            children = [e.path for e in it]
        for c in children:
            try:
                _rm(c, ctl)
            except OpCancelled:
                raise
            except OSError as e:
                ctl.error(c, e)
        os.rmdir(path)
    else:
        os.unlink(path)
    ctl.add_progress(1, path)


def trash_items(paths: list[str], ctl: OpControl) -> OpControl:
    for p in paths:
        _check_deletable(p)
    ctl.total = len(paths)
    for p in paths:
        ctl.check()
        try:
            trash_one(p)
        except OpCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - se reporta, no se aborta
            ctl.error(p, e)
        ctl.add_progress(1, p)
    return ctl


def trash_one(path: str):
    if not os.path.lexists(path):
        raise FileOpError("No existe")
    gio = shutil.which("gio")
    if gio:
        r = subprocess.run([gio, "trash", "--", path], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and not os.path.lexists(path):
            return
        err = (r.stderr or "").strip()
    else:
        err = "gio no disponible"
    if os.path.lexists(path):
        try:  # respaldo: implementación freedesktop de Qt
            from PyQt6.QtCore import QFile
            res = QFile.moveToTrash(path)
            ok = res[0] if isinstance(res, tuple) else bool(res)
            if ok:
                return
        except Exception:  # noqa: BLE001
            pass
    if not os.path.lexists(path):
        return
    raise FileOpError(f"No se pudo mover a la papelera: {err}")


# ------------------------------------------------------- renombrar / crear

def rename_item(path: str, new_name: str) -> str:
    new_name = validate_name(new_name)
    dst = os.path.join(os.path.dirname(os.path.abspath(path)), new_name)
    if os.path.abspath(dst) == os.path.abspath(path):
        return dst
    if os.path.lexists(dst) and not _same_inode(path, dst):
        raise FileOpError(f"Ya existe: {new_name}")
    os.rename(path, dst)
    return dst


def _same_inode(a: str, b: str) -> bool:
    try:
        sa, sb = os.lstat(a), os.lstat(b)
        return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)  # cambio de mayúsculas en FS insensibles
    except OSError:
        return False


def make_dir(parent: str, name: str) -> str:
    name = name.strip()
    if not name or name.startswith("/") or any(p in ("", ".", "..") for p in name.split("/")):
        raise FileOpError(f"Nombre no válido: {name!r}")
    path = os.path.join(parent, name)
    if os.path.lexists(path):
        raise FileOpError(f"Ya existe: {name}")
    os.makedirs(path)
    return path


def create_file(parent: str, name: str) -> str:
    name = validate_name(name)
    path = os.path.join(parent, name)
    with open(path, "x"):
        pass
    return path


# ------------------------------------------------- comprimir / extraer

ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")


def is_archive(path: str) -> bool:
    low = path.lower()
    return os.path.isfile(path) and low.endswith(ARCHIVE_SUFFIXES)


def archive_stem(path: str) -> str:
    base = os.path.basename(path)
    for suf in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True):
        if base.lower().endswith(suf):
            return base[: -len(suf)] or base
    return base


def compress(paths: list[str], archive: str, fmt: str, ctl: OpControl) -> OpControl:
    if fmt not in ("zip", "tar.gz"):
        raise FileOpError(f"Formato no soportado: {fmt}")
    archive = os.path.abspath(archive)
    if os.path.lexists(archive):
        if _is_real_dir(archive):
            raise FileOpError(f"Existe una carpeta con ese nombre: {archive}")
        if not ctl.resolve_conflict(paths[0], archive):
            return ctl
    ctl.total = sum(tree_size(p)[0] for p in paths)
    tmp = _tmp_name(archive)
    try:
        if fmt == "zip":
            _make_zip(paths, tmp, archive, ctl)
        else:
            _make_tar(paths, tmp, archive, ctl)
        os.replace(tmp, archive)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return ctl


def _iter_tree(root: str):
    """Rutas bajo root (incluido), sin seguir symlinks."""
    yield root
    if _is_real_dir(root):
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for n in sorted(dirnames + filenames):
                yield os.path.join(dirpath, n)


def _make_zip(paths, tmp, archive, ctl):
    with zipfile.ZipFile(tmp, "x", zipfile.ZIP_DEFLATED) as zf:
        for root in paths:
            base = os.path.dirname(os.path.abspath(root))
            for p in _iter_tree(os.path.abspath(root)):
                ctl.check()
                if os.path.abspath(p) in (archive, os.path.abspath(tmp)):
                    continue
                arc = os.path.relpath(p, base)
                try:
                    st = os.lstat(p)
                    if stat.S_ISLNK(st.st_mode):
                        zi = zipfile.ZipInfo(arc)
                        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                        zf.writestr(zi, os.readlink(p))
                    elif stat.S_ISDIR(st.st_mode):
                        zf.write(p, arc + "/")
                    elif stat.S_ISREG(st.st_mode):
                        zf.write(p, arc)
                        ctl.add_progress(st.st_size, p)
                except (OSError, UnicodeEncodeError) as e:  # nombre no UTF-8: se omite
                    ctl.error(p, e if isinstance(e, OSError) else "Nombre no codificable en UTF-8")


def _make_tar(paths, tmp, archive, ctl):
    skip = {archive, os.path.abspath(tmp)}

    def _filter(ti):
        ctl.check()
        return ti

    with tarfile.open(tmp, "x:gz") as tf:
        for root in paths:
            base = os.path.dirname(os.path.abspath(root))
            for p in _iter_tree(os.path.abspath(root)):
                ctl.check()
                if os.path.abspath(p) in skip:
                    continue
                try:
                    tf.add(p, arcname=os.path.relpath(p, base), recursive=False, filter=_filter)
                    if os.path.isfile(p) and not os.path.islink(p):
                        ctl.add_progress(os.path.getsize(p), p)
                except OSError as e:
                    ctl.error(p, e)


def _safe_member_path(dest: str, name: str) -> str:
    if os.path.isabs(name) or name.startswith("/"):
        raise FileOpError(f"Ruta absoluta en el archivo: {name}")
    target = os.path.normpath(os.path.join(dest, name))
    if not (target == dest or target.startswith(dest.rstrip(os.sep) + os.sep)):
        raise FileOpError(f"Ruta insegura en el archivo: {name}")
    return target


def _check_real_parent(dest: str, target: str) -> None:
    """Evita escribir fuera de ``dest`` a través de symlinks ya existentes."""
    if not is_inside(os.path.dirname(target), dest):
        raise FileOpError(f"Ruta insegura (enlace simbólico) en el archivo: {target}")


def _zip_is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _discard(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _revalidate_links(links: list[tuple[str, str]], dest: str, ctl: OpControl) -> None:
    """Elimina los symlinks extraídos que, ya completos, resuelven fuera de ``dest``.

    Cada enlace se valida al crearlo, pero una cadena (x→y/.., luego y→.) puede
    escapar al final; por eso se revalida todo con realpath tras la extracción.
    """
    for name, path in links:
        try:
            if os.path.islink(path) and not is_inside(path, dest):
                link = os.readlink(path)
                os.unlink(path)
                ctl.error(name, f"Enlace fuera del destino eliminado: {link}")
        except OSError as e:
            ctl.error(name, e)


ZIP_MEMBER_ERRORS = (OSError, FileOpError, zipfile.BadZipFile, zlib.error, RuntimeError,
                     NotImplementedError, EOFError)


def extract(archive: str, dest: str, ctl: OpControl) -> OpControl:
    dest = os.path.abspath(dest)
    os.makedirs(dest, exist_ok=True)
    low = archive.lower()
    if low.endswith(".zip"):
        _extract_zip(archive, dest, ctl)
    elif low.endswith(ARCHIVE_SUFFIXES):
        _extract_tar(archive, dest, ctl)
    else:
        raise FileOpError("Formato de archivo comprimido no soportado")
    return ctl


def _extract_zip(archive, dest, ctl):
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        ctl.total = sum(i.file_size for i in infos)
        links: list[tuple[str, str]] = []
        for info in infos:
            ctl.check()
            try:
                target = _safe_member_path(dest, info.filename)
                _check_real_parent(dest, target)
                if info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                if os.path.lexists(target):
                    if _is_real_dir(target):
                        ctl.error(target, "Existe una carpeta con ese nombre")
                        continue
                    if not ctl.resolve_conflict(info.filename, target):
                        continue
                _ensure_parent(target)
                tmp = _tmp_name(target)
                try:
                    if _zip_is_symlink(info):
                        link = zf.read(info).decode("utf-8", "surrogateescape")
                        if os.path.isabs(link) or not is_inside(
                                os.path.join(os.path.dirname(target), link), dest):
                            raise FileOpError(f"Enlace fuera del destino: {link}")
                        os.symlink(link, tmp)
                        links.append((info.filename, target))
                    else:
                        with zf.open(info) as fi, open(tmp, "xb") as fo:
                            shutil.copyfileobj(fi, fo, CHUNK)
                    os.replace(tmp, target)
                finally:
                    _discard(tmp)
                ctl.add_progress(info.file_size, info.filename)
            except OpCancelled:
                raise
            except ZIP_MEMBER_ERRORS as e:
                ctl.error(info.filename, e)
    _revalidate_links(links, dest, ctl)


def _extract_tar(archive, dest, ctl):
    with tarfile.open(archive) as tf:
        members = tf.getmembers()
        ctl.total = sum(m.size for m in members if m.isfile())
        links: list[tuple[str, str]] = []
        for m in members:
            ctl.check()
            try:
                tarfile.data_filter(m, dest)  # lanza si es inseguro
                target = _safe_member_path(dest, m.name)
                _check_real_parent(dest, target)
                if not m.isdir() and os.path.lexists(target):
                    if _is_real_dir(target):
                        ctl.error(target, "Existe una carpeta con ese nombre")
                        continue
                    if not ctl.resolve_conflict(m.name, target):
                        continue
                if m.isdir():
                    tf.extract(m, dest, filter="data")
                else:
                    # a un temporal + os.replace: si falla, el original queda intacto
                    # y nunca se escribe a través de un symlink existente
                    tmp = _tmp_name(target)
                    try:
                        tf.extract(m.replace(name=os.path.relpath(tmp, dest), deep=False),
                                   dest, filter="data")
                        os.replace(tmp, target)
                    finally:
                        _discard(tmp)
                    if m.issym():
                        links.append((m.name, target))
                ctl.add_progress(m.size if m.isfile() else 0, m.name)
            except OpCancelled:
                raise
            except (OSError, FileOpError, tarfile.TarError) as e:
                ctl.error(m.name, e)
    _revalidate_links(links, dest, ctl)


# ----------------------------------------------------------- utilidades

class Throttle:
    """Limita la frecuencia de un callback de progreso."""

    def __init__(self, fn, interval: float = 0.05):
        self.fn = fn
        self.interval = interval
        self._last = 0.0

    def __call__(self, done, total, current):
        now = time.monotonic()
        if now - self._last >= self.interval or (total and done >= total):
            self._last = now
            self.fn(done, total, current)
