# Runtime hook: HF-Cache, CUDA-Pfade, PyAV-Stub vor App-Start setzen.
from __future__ import annotations

import os
import sys
import types
from pathlib import Path


def _install_av_stub() -> None:
    """Slim-Bundles ohne PyAV: faster-whisper importiert av beim Laden."""
    if "av" in sys.modules:
        return
    try:
        import av  # noqa: F401

        return
    except Exception:
        pass
    av = types.ModuleType("av")
    audio = types.ModuleType("av.audio")
    resampler = types.ModuleType("av.audio.resampler")

    class AudioResampler:  # pragma: no cover
        def __init__(self, *args, **kwargs):
            raise RuntimeError("PyAV nicht gebündelt")

    resampler.AudioResampler = AudioResampler
    audio.resampler = resampler

    def _open(*args, **kwargs):  # pragma: no cover
        raise RuntimeError("PyAV nicht gebündelt")

    av.open = _open  # type: ignore[attr-defined]
    av.audio = audio  # type: ignore[attr-defined]
    sys.modules["av"] = av
    sys.modules["av.audio"] = audio
    sys.modules["av.audio.resampler"] = resampler


def _boot() -> None:
    _install_av_stub()
    if not getattr(sys, "frozen", False):
        return
    app = Path(sys.executable).resolve().parent
    meipass = Path(getattr(sys, "_MEIPASS", app))
    hf = app / "hf_cache"
    hf.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(hf))
    os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(hf / "hub"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    # nvidia/*/bin + bin (Bundle + neben EXE) auf PATH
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
    for bin_dir in (app / "bin", meipass / "bin"):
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
