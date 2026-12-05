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


def bin_dir() -> Path:
    root = resource_root()
    if is_frozen():
        return root / "bin"
    # Dev: Linux-Binaries optional unter tools/bin/linux
    if os.name != "nt":
        linux = root / "bin" / "linux"
        if linux.is_dir():
            return linux
    return root / "bin"


def models_dir() -> Path:
    if is_frozen():
        # Modelle neben EXE (groß, updatebar) oder im Bundle
        beside = app_dir() / "models"
        if beside.is_dir():
            return beside
        return meipass() / "models"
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
