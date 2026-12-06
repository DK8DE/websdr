#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PC-Transkript-GUI starten:

  cd d:\\Aufzeichnen
  python -m pip install -r tools/transcript_gui/requirements.txt
  python -m tools.transcript_gui.main

Frozen (PyInstaller): Aufzeichnen-Transcript.exe
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent
if not getattr(sys, "frozen", False):
    if str(_REPO) not in sys.path:
        sys.path.insert(0, str(_REPO))
    if str(_REPO / "pi") not in sys.path:
        sys.path.insert(0, str(_REPO / "pi"))


def main() -> int:
    from tools.transcript_gui.engines import ensure_tools_path
    from tools.transcript_gui.i18n import set_locale, t
    from tools.transcript_gui.paths import app_icon_path, ensure_runtime_env
    from tools.transcript_gui.settings import load_settings
    from tools.transcript_gui.ui_main import MainWindow
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    ensure_runtime_env()
    ensure_tools_path()
    settings = load_settings()
    set_locale(str(settings.get("ui_lang") or "system"))

    app = QApplication(sys.argv)
    app.setApplicationName(t("app.name"))
    icon_file = app_icon_path()
    if icon_file is not None:
        icon = QIcon(str(icon_file))
        app.setWindowIcon(icon)
    win = MainWindow()
    if icon_file is not None:
        win.setWindowIcon(icon)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
