# -*- mode: python ; coding: utf-8 -*-
# PyInstaller onedir – baut selbstständiges Windows-/Linux-Paket.
from __future__ import annotations

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs

try:
    SPECDIR = Path(SPECPATH).resolve()
except NameError:
    SPECDIR = Path(SPEC).resolve().parent
REPO = SPECDIR.parent.parent
TOOLS = REPO / "tools"
BIN = TOOLS / "bin"
MODELS = TOOLS / "models"
I18N = SPECDIR / "i18n"
PI = REPO / "pi"

block_cipher = None

datas = []
binaries = []
hiddenimports = [
    "tools",
    "tools.transcript_gui",
    "tools.transcript_gui.main",
    "tools.transcript_gui.ui_main",
    "tools.transcript_gui.engines",
    "tools.transcript_gui.worker",
    "tools.transcript_gui.ssh_bridge",
    "tools.transcript_gui.settings",
    "tools.transcript_gui.i18n",
    "tools.transcript_gui.paths",
    "paramiko",
    "cryptography",
    "nacl",
    "bcrypt",
    "faster_whisper",
    "ctranslate2",
    "tokenizers",
    "huggingface_hub",
    "onnxruntime",
    "numpy",
    "av",
]

# i18n → _MEIPASS/transcript_gui_i18n
if I18N.is_dir():
    datas.append((str(I18N), "transcript_gui_i18n"))

# pi helpers for whisper.cpp
for name in ("transcripts.py", "runtime_home.py"):
    p = PI / name
    if p.is_file():
        datas.append((str(p), "pi"))

# tools/bin (ffmpeg, whisper-cli, DLLs)
if BIN.is_dir():
    datas.append((str(BIN), "bin"))

# ggml models into bundle; also copied beside EXE by build script
if MODELS.is_dir():
    datas.append((str(MODELS), "models"))

# heavy packages
for pkg in ("faster_whisper", "ctranslate2", "tokenizers", "PySide6"):
    try:
        tmp_d, tmp_b, tmp_h = collect_all(pkg)
        datas += tmp_d
        binaries += tmp_b
        hiddenimports += tmp_h
    except Exception as exc:  # noqa: BLE001
        print("collect_all skip", pkg, exc)

try:
    binaries += collect_dynamic_libs("ctranslate2")
except Exception:
    pass

# nvidia CUDA runtime DLLs from pip
try:
    import site

    roots = [Path(p) for p in site.getsitepackages()]
    try:
        roots.append(Path(site.getusersitepackages()))
    except Exception:
        pass
except Exception:
    roots = []

for root in roots:
    nvidia = root / "nvidia"
    if not nvidia.is_dir():
        continue
    for sub in ("cublas", "cuda_runtime", "cuda_nvrtc", "cudnn"):
        bin_d = nvidia / sub / "bin"
        if not bin_d.is_dir():
            continue
        for dll in bin_d.glob("*.dll" if os.name == "nt" else "lib*.so*"):
            binaries.append((str(dll), f"nvidia/{sub}/bin"))

a = Analysis(
    [str(SPECDIR / "main.py")],
    pathex=[str(REPO)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(SPECDIR / "rthook_paths.py")],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Aufzeichnen-Transcript",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Aufzeichnen-Transcript",
)
