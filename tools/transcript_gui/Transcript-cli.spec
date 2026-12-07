# -*- mode: python ; coding: utf-8 -*-
# PyInstaller onedir – Linux CLI (ohne PySide6), console=True.
from __future__ import annotations

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

try:
    SPECDIR = Path(SPECPATH).resolve()
except NameError:
    SPECDIR = Path(SPEC).resolve().parent
REPO = SPECDIR.parent.parent
TOOLS = REPO / "tools"
BIN = TOOLS / "bin"
I18N = SPECDIR / "i18n"
PI = REPO / "pi"
STAGING_BIN = SPECDIR / "_staging_bin"

SLIM = os.environ.get("TRANSCRIPT_GUI_SLIM", "").strip() in ("1", "true", "yes")

block_cipher = None
datas = []
binaries = []
hiddenimports = [
    "tools",
    "tools.transcript_gui",
    "tools.transcript_gui.cli",
    "tools.transcript_gui.tui_setup",
    "tools.transcript_gui.batch_runner",
    "tools.transcript_gui.engines",
    "tools.transcript_gui.ssh_bridge",
    "tools.transcript_gui.settings",
    "tools.transcript_gui.i18n",
    "tools.transcript_gui.paths",
    "tools.transcript_gui.runtime_fetch",
    "tools.transcript_gui.version",
    "tools.transcript_gui.update_check",
    "paramiko",
    "cryptography",
    "nacl",
    "bcrypt",
    "faster_whisper",
    "ctranslate2",
    "tokenizers",
    "huggingface_hub",
    "numpy",
    "textual",
    "rich",
]

VERSION_FILE = REPO / "VERSION"
if VERSION_FILE.is_file():
    datas.append((str(VERSION_FILE), "."))

if I18N.is_dir():
    datas.append((str(I18N), "transcript_gui_i18n"))

for name in (
    "transcripts.py",
    "runtime_home.py",
    "callsign_search.py",
    "ham_prompt.py",
    "ham_polish.py",
    "ham_vocab.json",
):
    p = PI / name
    if p.is_file():
        datas.append((str(p), "pi"))

bin_src = STAGING_BIN if STAGING_BIN.is_dir() else BIN
if bin_src.is_dir():
    datas.append((str(bin_src), "bin"))

for pkg in ("faster_whisper", "ctranslate2", "tokenizers", "textual", "rich"):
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

excludes = [
    "PySide6",
    "PyQt5",
    "PyQt6",
    "tkinter",
    "matplotlib",
    "scipy",
    "PIL",
    "pytest",
    "IPython",
    "av",
    "onnxruntime",
    "torch",
    "tensorflow",
]

a = Analysis(
    [str(SPECDIR / "cli.py")],
    pathex=[str(REPO)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(SPECDIR / "rthook_paths.py")],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)


def _keep(path_str: str) -> bool:
    p = path_str.replace("\\", "/").lower()
    if SLIM:
        for bad in (
            "/nvidia/",
            "cublas",
            "cudart",
            "nvrtc",
            "/av/",
            "av.libs",
            "onnxruntime",
            "pyside6",
            "qtwebengine",
            "/qml/",
        ):
            if bad in p:
                return False
    return True


a.binaries = [b for b in a.binaries if _keep(str(b[0])) and _keep(str(b[1]))]
a.datas = [d for d in a.datas if _keep(str(d[0])) and _keep(str(d[1]))]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Transcript-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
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
    name="Transcript-cli",
)
