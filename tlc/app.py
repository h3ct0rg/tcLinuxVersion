"""Punto de entrada de la aplicación."""
from __future__ import annotations

import argparse
import sys

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from tlc import APP_NAME, __version__


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    parser = argparse.ArgumentParser(prog="tlc", description=APP_NAME)
    parser.add_argument("left", nargs="?", help="carpeta del panel izquierdo")
    parser.add_argument("right", nargs="?", help="carpeta del panel derecho")
    parser.add_argument("--version", action="version", version=__version__)
    args, qt_args = parser.parse_known_args(argv[1:])

    app = QApplication([argv[0], *qt_args])
    app.setApplicationName("linux-total-commander")
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("LinuxTotalCommander")
    app.setDesktopFileName("linux-total-commander")
    app.setWindowIcon(QIcon.fromTheme("linux-total-commander", QIcon.fromTheme("system-file-manager")))

    from tlc.main_window import MainWindow
    win = MainWindow(left=args.left, right=args.right)
    win.show()
    return app.exec()
