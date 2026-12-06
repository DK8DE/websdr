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


def _nvidia_bin_dirs_under(root: Path) -> list[Path]:
    dirs: list[Path] = []
    if not root.is_dir():
        return dirs
    for sub in ("cublas", "cuda_runtime", "cuda_nvrtc", "cudnn"):
        bin_d = root / sub / "bin"
        if bin_d.is_dir():
            dirs.append(bin_d)
    flat = root / "bin"
    if flat.is_dir():
        dirs.append(flat)
    return dirs


def discover_system_nvidia_roots() -> list[Path]:
    """nvidia-Paketordner außerhalb des Bundles (pip / lokale Python-Installs)."""
    roots: list[Path] = []
    candidates: list[Path] = []
    # lokale pip-Pakete neben üblichen Python-Installationen
    local = Path.home() / "AppData" / "Local" / "Programs" / "Python"
    if local.is_dir():
        for py in sorted(local.glob("Python3*"), reverse=True):
            candidates.append(py / "Lib" / "site-packages" / "nvidia")
    for base in (
        Path(r"C:\Python312\Lib\site-packages\nvidia"),
        Path(r"C:\Python311\Lib\site-packages\nvidia"),
        Path("/usr/lib/python3/dist-packages/nvidia"),
    ):
        candidates.append(base)
    try:
        import site

        for p in list(site.getsitepackages()) + [site.getusersitepackages()]:
            candidates.append(Path(p) / "nvidia")
    except Exception:
        pass
    seen: set[str] = set()
    for c in candidates:
        try:
            key = str(c.resolve()) if c.exists() else str(c)
        except OSError:
            key = str(c)
        if key in seen:
            continue
        seen.add(key)
        if (c / "cublas" / "bin").is_dir() or (c / "cuda_runtime" / "bin").is_dir():
            roots.append(c)
    return roots


def nvidia_bundle_dirs() -> list[Path]:
    """CUDA-DLLs: Bundle, neben EXE, pip/system."""
    dirs: list[Path] = []
    candidates: list[Path] = []
    if is_frozen():
        candidates.extend([app_dir() / "nvidia", meipass() / "nvidia"])
    else:
        candidates.append(resource_root() / "nvidia")
    candidates.extend(discover_system_nvidia_roots())
    seen: set[str] = set()
    for root in candidates:
        for d in _nvidia_bin_dirs_under(root):
            key = str(d)
            if key not in seen:
                seen.add(key)
                dirs.append(d)
    return dirs


def writable_nvidia_root() -> Path:
    d = app_dir() / "nvidia"
    d.mkdir(parents=True, exist_ok=True)
    return d


def assets_dir() -> Path:
    """App-Icons / Assets (Dev: assets/, frozen: Bundle)."""
    if is_frozen():
        return meipass() / "assets"
    return Path(__file__).resolve().parent / "assets"


def app_icon_path() -> Path | None:
    """Plattform-Icon: Windows .ico, sonst .png (Linux/macOS)."""
    assets = assets_dir()
    if os.name == "nt":
        candidates = (assets / "app.ico", assets / "app.png")
    else:
        candidates = (assets / "app.png", assets / "app.ico")
    for p in candidates:
        if p.is_file():
            return p
    return None


def ensure_runtime_env() -> None:
    """HF_HOME und ähnliche Vars für Offline/Bundle setzen."""
    hf = hf_home_dir()
    os.environ.setdefault("HF_HOME", str(hf))
    os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(hf / "hub"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
