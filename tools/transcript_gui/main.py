#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PC-Transkript-GUI starten:

  cd d:\\Aufzeichnen
  python -m pip install -r tools/transcript_gui/requirements.txt
  python -m tools.transcript_gui.main

Oder:

  set PYTHONPATH=d:\\Aufzeichnen
  python tools/transcript_gui/main.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Repo-Root auf sys.path, damit "tools.transcript_gui" und "pi" importierbar sind
_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
if str(_REPO / "pi") not in sys.path:
    sys.path.insert(0, str(_REPO / "pi"))


def main() -> int:
    import os

    # Windows ohne Symlinks: HF-Warnung unterdrücken (Cache funktioniert trotzdem)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    from PySide6.QtWidgets import QApplication

    from tools.transcript_gui.engines import ensure_tools_path
    from tools.transcript_gui.ui_main import MainWindow

    ensure_tools_path()
    app = QApplication(sys.argv)
    app.setApplicationName("Aufzeichnen Transcript GUI")
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
