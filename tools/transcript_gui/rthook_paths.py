# Runtime hook: HF-Cache und CUDA-Pfade vor App-Start setzen.
from __future__ import annotations

import os
import sys
from pathlib import Path


def _boot() -> None:
    if not getattr(sys, "frozen", False):
        return
    app = Path(sys.executable).resolve().parent
    meipass = Path(getattr(sys, "_MEIPASS", app))
    hf = app / "hf_cache"
    hf.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(hf))
    os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(hf / "hub"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    # nvidia/*/bin aus Bundle auf PATH / LD_LIBRARY_PATH
    prepend: list[str] = []
    for root in (app / "nvidia", meipass / "nvidia"):
        if not root.is_dir():
            continue
        for sub in ("cublas", "cuda_runtime", "cuda_nvrtc", "cudnn"):
            b = root / sub / "bin"
            if b.is_dir():
                prepend.append(str(b))
        flat = root / "bin"
        if flat.is_dir():
            prepend.append(str(flat))
    bin_dir = meipass / "bin"
    if bin_dir.is_dir():
        prepend.append(str(bin_dir))
    if prepend:
        if os.name == "nt":
            os.environ["PATH"] = os.pathsep.join(prepend + [os.environ.get("PATH", "")])
            if hasattr(os, "add_dll_directory"):
                for p in prepend:
                    try:
                        os.add_dll_directory(p)
                    except OSError:
                        pass
        else:
            os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(
                prepend + [os.environ.get("LD_LIBRARY_PATH", "")]
            )


_boot()
