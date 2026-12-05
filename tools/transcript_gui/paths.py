#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ressourcen-Pfade für Dev und frozen (PyInstaller) Builds."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def meipass() -> Path:
    return Path(sys._MEIPASS)  # type: ignore[attr-defined]


def app_dir() -> Path:
    """Ordner der EXE (frozen) bzw. Repo-Root (Dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def resource_root() -> Path:
    """Lesen: Bundle-Inhalt (_MEIPASS) bzw. tools/ im Dev."""
    if is_frozen():
        return meipass()
    return Path(__file__).resolve().parent.parent


def writable_bin_dir() -> Path:
    """Schreibbarer bin-Ordner neben der EXE (Runtime-Nachzug)."""
    d = app_dir() / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bin_search_dirs() -> list[Path]:
    """Reihenfolge: Nachzug neben EXE, dann Bundle, dann Dev-tools/bin."""
    dirs: list[Path] = []
    if is_frozen():
        dirs.append(app_dir() / "bin")
        dirs.append(meipass() / "bin")
    else:
        root = resource_root()
        if os.name != "nt":
            linux = root / "bin" / "linux"
            if linux.is_dir():
                dirs.append(linux)
        dirs.append(root / "bin")
    # dedupe
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        key = str(d)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def bin_dir() -> Path:
    """Primärer bin-Pfad (Anzeige/Fehlermeldungen): Nachzug falls frozen, sonst Dev."""
    if is_frozen():
        return writable_bin_dir()
    dirs = bin_search_dirs()
    return dirs[0] if dirs else resource_root() / "bin"


def models_dir() -> Path:
    if is_frozen():
        # Modelle neben EXE (schreibbar / nachziehbar), sonst Bundle
        beside = app_dir() / "models"
        beside.mkdir(parents=True, exist_ok=True)
        return beside
    return resource_root() / "models"


def pi_code_dir() -> Path:
    """pi/ für transcripts.py Import."""
    if is_frozen():
        return meipass() / "pi"
    return app_dir() / "pi"


def hf_home_dir() -> Path:
    """HuggingFace/faster-whisper Cache (schreibbar)."""
    if is_frozen():
        d = app_dir() / "hf_cache"
    else:
        d = resource_root() / "hf_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def nvidia_bundle_dirs() -> list[Path]:
    """CUDA-DLLs im Bundle (neben EXE oder unter _MEIPASS/nvidia)."""
    dirs: list[Path] = []
    candidates = []
    if is_frozen():
        candidates.extend([app_dir() / "nvidia", meipass() / "nvidia"])
    else:
        candidates.append(resource_root() / "nvidia")
    for root in candidates:
        if not root.is_dir():
            continue
        for sub in ("cublas", "cuda_runtime", "cuda_nvrtc", "cudnn"):
            bin_d = root / sub / "bin"
            if bin_d.is_dir():
                dirs.append(bin_d)
            # flache Kopie: nvidia/bin
        flat = root / "bin"
        if flat.is_dir():
            dirs.append(flat)
    return dirs


def ensure_runtime_env() -> None:
    """HF_HOME und ähnliche Vars für Offline/Bundle setzen."""
    hf = hf_home_dir()
    os.environ.setdefault("HF_HOME", str(hf))
    os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(hf / "hub"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
