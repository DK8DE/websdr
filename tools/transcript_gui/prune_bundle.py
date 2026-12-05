#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nach dem PyInstaller-Build unnötige Dateien löschen (Slim-Downloads)."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

# Ordner/Dateien relativ zum Bundle-Root (onedir)
DROP_DIR_NAMES = {
    "nvidia",
    "av",
    "av.libs",
    "onnxruntime",
    "qml",
    "PySide6/qml",
    "hf_cache",
}
DROP_NAME_SUBSTR = (
    "qtwebengine",
    "qt3d",
    "qtquick",
    "qtpdf",
    "qtmultimedia",
    "ffprobe",
    "llama.dll",
    "sdl2",
    "parakeet",
    "ggml-cpu-",
    "cublas",
    "cudart",
    "nvrtc",
)


def _should_drop(path: Path, root: Path) -> bool:
    rel = path.relative_to(root).as_posix().lower()
    name = path.name.lower()
    for d in DROP_DIR_NAMES:
        if rel == d.lower() or rel.startswith(d.lower() + "/"):
            return True
    for s in DROP_NAME_SUBSTR:
        if s in rel or s in name:
            return True
    return False


def prune(root: Path, *, keep_whisper: bool) -> tuple[int, int]:
    removed = 0
    bytes_freed = 0
    if not keep_whisper:
        # gesamtes whisper.cpp-Ökosystem
        for pattern in (
            "**/whisper-cli*",
            "**/whisper.dll",
            "**/ggml*.dll",
            "**/ggml*.so*",
            "**/libwhisper*",
            "**/libggml*",
            "models/**",
        ):
            for p in root.glob(pattern):
                if p.is_file():
                    bytes_freed += p.stat().st_size
                    p.unlink(missing_ok=True)
                    removed += 1
                elif p.is_dir():
                    for f in p.rglob("*"):
                        if f.is_file():
                            bytes_freed += f.stat().st_size
                            removed += 1
                    shutil.rmtree(p, ignore_errors=True)

    # von unten nach oben löschen
    all_paths = sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    for p in all_paths:
        if not p.exists():
            continue
        if p.is_dir():
            try:
                next(p.iterdir())
            except StopIteration:
                p.rmdir()
            except OSError:
                pass
            continue
        if _should_drop(p, root):
            try:
                bytes_freed += p.stat().st_size
            except OSError:
                pass
            p.unlink(missing_ok=True)
            removed += 1
    return removed, bytes_freed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle_dir", type=Path)
    ap.add_argument("--keep-whisper", action="store_true")
    args = ap.parse_args()
    root = args.bundle_dir.resolve()
    if not root.is_dir():
        print("not a dir:", root, file=sys.stderr)
        return 1
    n, b = prune(root, keep_whisper=args.keep_whisper)
    print(f"pruned {n} files, freed {b / (1024 * 1024):.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
