#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transkript-GUI starten – in Cursor/VS Code einfach per Play-Button ausführen.

Wenn Cursor ein anderes Python nimmt (z. B. 3.13 ohne Pakete), startet dieses
Skript die GUI mit dem bekannten Python 3.12, in dem die Abhängigkeiten liegen.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent

# Bekannte Interpreter, in denen die GUI-Pakete installiert sind (Reihenfolge = Priorität)
_PREFERRED = (
    Path(r"C:\Users\DK8DE\AppData\Local\Programs\Python\Python312\python.exe"),
    Path(sys.executable),
)


def _has_gui_deps() -> bool:
    try:
        import paramiko  # noqa: F401
        import PySide6  # noqa: F401
        return True
    except ImportError:
        return False


def _reexec_with(py: Path) -> int:
    os.chdir(REPO)
    os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])
    return 1  # unreachable


def main() -> int:
    if not _has_gui_deps():
        for cand in _PREFERRED:
            if not cand.is_file():
                continue
            if Path(sys.executable).resolve() == cand.resolve():
                continue
            # Prüfen, ob der Kandidat die Pakete hat
            import subprocess

            r = subprocess.run(
                [str(cand), "-c", "import paramiko, PySide6"],
                capture_output=True,
            )
            if r.returncode == 0:
                return _reexec_with(cand)
        print(
            "Fehlende Pakete (z. B. paramiko). Bitte installieren:\n"
            f"  {sys.executable} -m pip install -r tools/transcript_gui/requirements.txt\n"
            "Oder in Cursor den Interpreter auf Python 3.12 stellen.",
            file=sys.stderr,
        )
        return 1

    os.chdir(REPO)
    for p in (REPO, REPO / "pi"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))

    from tools.transcript_gui.main import main as gui_main

    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())
