# -*- mode: python ; coding: utf-8 -*-
# PyInstaller onedir – möglichst klein (GitHub < 2 GiB, schnelle Downloads).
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
ASSETS = SPECDIR / "assets"
PI = REPO / "pi"
STAGING_BIN = SPECDIR / "_staging_bin"
ICON_ICO = ASSETS / "app.ico"
ICON_PNG = ASSETS / "app.png"

SLIM = os.environ.get("TRANSCRIPT_GUI_SLIM", "").strip() in ("1", "true", "yes")
WITH_CUDA = (not SLIM) and os.environ.get("TRANSCRIPT_GUI_WITH_CUDA", "1").strip() not in (
    "0",
    "false",
    "no",
)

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
    "tools.transcript_gui.batch_runner",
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
]

VERSION_FILE = REPO / "VERSION"
if VERSION_FILE.is_file():
    datas.append((str(VERSION_FILE), "."))

if I18N.is_dir():
    datas.append((str(I18N), "transcript_gui_i18n"))

if ASSETS.is_dir():
    datas.append((str(ASSETS), "assets"))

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

# Minimales bin/: Build-Skript legt Staging an (ffmpeg ± whisper-cli)
bin_src = STAGING_BIN if STAGING_BIN.is_dir() else BIN
if bin_src.is_dir():
    datas.append((str(bin_src), "bin"))

for pkg in ("faster_whisper", "ctranslate2", "tokenizers"):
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

if WITH_CUDA and not SLIM:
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
        for sub in ("cublas", "cuda_runtime", "cuda_nvrtc"):
            bin_d = nvidia / sub / "bin"
            if not bin_d.is_dir():
                continue
            for dll in bin_d.glob("*.dll" if os.name == "nt" else "lib*.so*"):
                binaries.append((str(dll), f"nvidia/{sub}/bin"))

excludes = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtBluetooth",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "av",
    "onnxruntime",
    "torch",
    "torchaudio",
    "tensorflow",
    "tkinter",
    "matplotlib",
    "scipy",
    "PIL",
    "pytest",
    "IPython",
]

a = Analysis(
    [str(SPECDIR / "main.py")],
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
            "qtwebengine",
            "qt3d",
            "/qml/",
            "translations/qtweb",
            "ffprobe",
            "llama.dll",
            "sdl2",
            "parakeet",
            "ggml-cpu-",
        ):
            if bad in p:
                return False
    return True


a.binaries = [b for b in a.binaries if _keep(str(b[0])) and _keep(str(b[1]))]
a.datas = [d for d in a.datas if _keep(str(d[0])) and _keep(str(d[1]))]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

_exe_icon = str(ICON_ICO) if ICON_ICO.is_file() else (str(ICON_PNG) if ICON_PNG.is_file() else None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Transcript",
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
    icon=_exe_icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Transcript",
)
