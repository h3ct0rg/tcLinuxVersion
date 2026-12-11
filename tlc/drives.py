"""Enumeración de unidades / puntos de montaje vía QStorageInfo."""
from __future__ import annotations

import os
from dataclasses import dataclass

from PyQt6.QtCore import QStorageInfo

PSEUDO_FS = {
    "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "securityfs", "pstore",
    "debugfs", "tracefs", "configfs", "fusectl", "mqueue", "hugetlbfs", "autofs", "binfmt_misc",
    "bpf", "squashfs", "overlay", "nsfs", "ramfs", "efivarfs", "fuse.portal", "fuse.gvfsd-fuse",
    "rpc_pipefs", "nfsd", "fuse.snapfuse", "selinuxfs", "fuse.lxcfs",
}
EXCLUDED_PREFIXES = ("/proc", "/sys", "/dev", "/snap", "/boot", "/var/snap", "/var/lib", "/tmp")
USER_MOUNT_PREFIXES = ("/media", "/mnt", "/run/media")


@dataclass
class Drive:
    name: str
    path: str
    free: int = -1
    total: int = -1


def _decode(b) -> str:
    return bytes(b).decode(errors="replace") if not isinstance(b, str) else b


def is_user_mount(root: str, fstype: str) -> bool:
    if fstype in PSEUDO_FS:
        return False
    if root == "/":
        return False  # se añade siempre por separado
    if root.startswith(USER_MOUNT_PREFIXES):
        return True
    if root.startswith("/run"):
        return False
    return not root.startswith(EXCLUDED_PREFIXES)


def space(path: str) -> tuple[int, int]:
    si = QStorageInfo(path)
    if not si.isValid():
        return -1, -1
    return si.bytesAvailable(), si.bytesTotal()


def list_drives() -> list[Drive]:
    home = os.path.expanduser("~")
    drives = [Drive("/", "/", *space("/")), Drive("Home", home, *space(home))]
    seen = {"/", home}
    for v in QStorageInfo.mountedVolumes():
        try:
            if not v.isValid() or not v.isReady():
                continue
            root = v.rootPath()
            fstype = _decode(v.fileSystemType())
            if root in seen or not is_user_mount(root, fstype):
                continue
            seen.add(root)
            name = v.displayName() or os.path.basename(root) or root
            drives.append(Drive(name, root, v.bytesAvailable(), v.bytesTotal()))
        except Exception:  # noqa: BLE001
            continue
    for base in ("/media/" + os.environ.get("USER", ""), "/mnt", "/run/media/" + os.environ.get("USER", "")):
        try:
            for e in sorted(os.scandir(base), key=lambda e: e.name):
                if e.is_dir() and os.path.ismount(e.path) and e.path not in seen:
                    seen.add(e.path)
                    drives.append(Drive(e.name, e.path, *space(e.path)))
        except OSError:
            pass
    return drives


def drive_for_path(path: str, drives: list[Drive]) -> int:
    """Índice de la unidad cuyo punto de montaje es el prefijo más largo de path."""
    best, best_len = 0, -1
    rp = os.path.realpath(path)
    for i, d in enumerate(drives):
        p = d.path.rstrip("/") or "/"
        if rp == p or rp.startswith(p.rstrip("/") + "/") or p == "/":
            if len(p) > best_len:
                best, best_len = i, len(p)
    return best
