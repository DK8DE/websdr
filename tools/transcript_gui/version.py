#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lokale App-Version (Dev + frozen PyInstaller)."""

from __future__ import annotations

from pathlib import Path

from .paths import app_dir, is_frozen, meipass

_FALLBACK = "0.0.0-dev"


def _read_version_file(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    # erste Zeile, ohne BOM/Whitespace
    line = text.splitlines()[0].strip().lstrip("\ufeff")
    return line or None


def get_local_version() -> str:
    """VERSION aus Bundle / neben EXE / Repo-Root; sonst Fallback."""
    candidates: list[Path] = []
    if is_frozen():
        candidates.append(meipass() / "VERSION")
        candidates.append(app_dir() / "VERSION")
    else:
        # tools/transcript_gui/version.py → Repo-Root
        repo = Path(__file__).resolve().parent.parent.parent
        candidates.append(repo / "VERSION")
        candidates.append(app_dir() / "VERSION")

    for path in candidates:
        ver = _read_version_file(path)
        if ver:
            return ver
    return _FALLBACK
