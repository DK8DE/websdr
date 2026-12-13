#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transkriptions-Engines: faster-whisper und whisper.cpp."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from .i18n import t
from .paths import (
    bin_dir,
    bin_search_dirs,
    ensure_runtime_env,
    models_dir,
    nvidia_bundle_dirs,
    pi_code_dir,
)

MODELS = ("tiny", "base", "small")
_FW_SAMPLE_RATE = 16000

_FW_MODEL = None
_FW_KEY: tuple[str, str, str] | None = None
_CUDA_DLL_PATHS_DONE = False
_ACTIVE_PROCS: list[subprocess.Popen] = []
_ACTIVE_LOCK = threading.Lock()


def _subprocess_hidden_kwargs() -> dict[str, Any]:
    """Kein Konsolenfenster bei GUI-Start (Windows ffmpeg/whisper-cli)."""
    if os.name != "nt":
        return {}
    return {
        "creationflags": int(
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    }


def cancel_active_subprocesses() -> None:
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _run_hidden(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    kw = dict(kwargs)
    kw.pop("check", None)  # Popen kennt check nicht
    kw.update(_subprocess_hidden_kwargs())
    proc = subprocess.Popen(cmd, **kw)
    with _ACTIVE_LOCK:
        _ACTIVE_PROCS.append(proc)
    try:
        out, err = proc.communicate()
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    finally:
        with _ACTIVE_LOCK:
            try:
                _ACTIVE_PROCS.remove(proc)
            except ValueError:
                pass


def _nvidia_cuda_bin_dirs() -> list[Path]:
    """pip-Pakete + Bundle-nvidia/*/bin."""
    dirs: list[Path] = list(nvidia_bundle_dirs())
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
            if bin_d.is_dir():
                dirs.append(bin_d)
    # dedupe
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        s = str(d)
        if s not in seen:
            seen.add(s)
            out.append(d)
    return out


def ensure_cuda_dll_path() -> None:
    """cuBLAS/cudart aus pip/Bundle für CTranslate2 sichtbar machen."""
    global _CUDA_DLL_PATHS_DONE
    if _CUDA_DLL_PATHS_DONE:
        return
    if os.name != "nt":
        # Linux: LD_LIBRARY_PATH für Bundle-Libs
        bins = _nvidia_cuda_bin_dirs()
        if bins:
            parts = (os.environ.get("LD_LIBRARY_PATH") or "").split(os.pathsep)
            prepend = [str(d) for d in bins if str(d) not in parts]
            if prepend:
                os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(prepend + parts)
        _CUDA_DLL_PATHS_DONE = True
        return
    bins = _nvidia_cuda_bin_dirs()
    if not bins:
        _CUDA_DLL_PATHS_DONE = True
        return
    path_parts = (os.environ.get("PATH") or "").split(os.pathsep)
    prepend: list[str] = []
    for d in bins:
        s = str(d)
        if s not in path_parts:
            prepend.append(s)
        try:
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(s)
        except OSError:
            pass
    if prepend:
        os.environ["PATH"] = os.pathsep.join(prepend + path_parts)
    _CUDA_DLL_PATHS_DONE = True


def ensure_av_stub() -> None:
    """Slim-EXE ohne PyAV: Package-Import von faster-whisper braucht trotzdem ``av``."""
    if "av" in sys.modules:
        return
    try:
        import av  # noqa: F401

        return
    except Exception:
        pass
    import types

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


def ensure_tools_path() -> None:
    ensure_runtime_env()
    ensure_av_stub()
    path = os.environ.get("PATH") or ""
    parts = path.split(os.pathsep) if path else []
    prepend: list[str] = []
    for b in bin_search_dirs():
        bin_s = str(b)
        if bin_s not in parts and bin_s not in prepend:
            prepend.append(bin_s)
        try:
            if hasattr(os, "add_dll_directory") and b.is_dir():
                os.add_dll_directory(bin_s)
        except OSError:
            pass
    if prepend:
        os.environ["PATH"] = os.pathsep.join(prepend + parts)
    ensure_cuda_dll_path()
    pi = pi_code_dir()
    if pi.is_dir() and str(pi) not in sys.path:
        sys.path.insert(0, str(pi))


def _ffmpeg_bin() -> str:
    ensure_tools_path()
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for b in bin_search_dirs():
        local = b / name
        if local.is_file():
            return str(local)
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError(t("eng.ffmpeg_missing", path=str(bin_dir())))


def load_audio_f32_mono(
    path: Path,
    sample_rate: int = _FW_SAMPLE_RATE,
    *,
    radio_eq: bool = False,
):
    """MP3/WAV → float32 mono via ffmpeg (umgeht PyAV/faster-whisper metadata_errors)."""
    import numpy as np

    cmd = [
        _ffmpeg_bin(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(int(sample_rate)),
    ]
    if radio_eq:
        # NFM/Dialekt: Band begrenzen + leichte AGC vor Whisper
        cmd.extend(["-af", "highpass=f=100,lowpass=f=5800,dynaudnorm=f=75:g=12:p=0.9"])
    cmd.extend(
        [
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-",
        ]
    )
    proc = _run_hidden(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
    )
    if proc.returncode != 0 and radio_eq:
        # ältere ffmpeg ohne dynaudnorm → ohne Filter erneut
        return load_audio_f32_mono(path, sample_rate, radio_eq=False)
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or t("eng.ffmpeg_exit", code=proc.returncode))
    if not proc.stdout:
        raise RuntimeError(t("eng.ffmpeg_empty"))
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def faster_whisper_available() -> bool:
    ensure_av_stub()
    try:
        import faster_whisper  # noqa: F401

        return True
    except Exception:
        return False


def faster_whisper_import_error() -> str:
    ensure_av_stub()
    try:
        import faster_whisper  # noqa: F401

        return ""
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


_CUDA_USABLE: bool | None = None


def _cublas_loadable() -> bool:
    """True wenn cuBLAS ladbar ist (GPU-Treiber allein reicht nicht)."""
    ensure_cuda_dll_path()
    try:
        import ctypes

        if os.name == "nt":
            for name in ("cublas64_12.dll", "cublas64_11.dll", "cublas64_10.dll"):
                try:
                    ctypes.WinDLL(name)
                    return True
                except OSError:
                    continue
            for d in _nvidia_cuda_bin_dirs():
                dll = d / "cublas64_12.dll"
                if dll.is_file():
                    try:
                        ctypes.WinDLL(str(dll))
                        return True
                    except OSError:
                        continue
            return False
        # Linux: libcublas aus pip-nvidia oder System
        for name in ("libcublas.so.12", "libcublas.so.11", "libcublas.so"):
            try:
                ctypes.CDLL(name)
                return True
            except OSError:
                continue
        for d in _nvidia_cuda_bin_dirs():
            for pat in ("libcublas.so.12", "libcublas.so.11", "libcublas.so*"):
                for dll in sorted(d.glob(pat)):
                    try:
                        ctypes.CDLL(str(dll))
                        return True
                    except OSError:
                        continue
    except Exception:
        return False
    return False


def reset_cuda_cache() -> None:
    global _CUDA_USABLE, _CUDA_DLL_PATHS_DONE
    _CUDA_USABLE = None
    _CUDA_DLL_PATHS_DONE = False


def cuda_device_present() -> bool:
    ensure_cuda_dll_path()
    try:
        import ctranslate2

        return int(getattr(ctranslate2, "get_cuda_device_count", lambda: 0)() or 0) >= 1
    except Exception:
        return False


def cuda_runtime_usable() -> bool:
    """GPU + CTranslate2 + cuBLAS (für Inference nötig). Ergebnis wird gecacht."""
    global _CUDA_USABLE
    if _CUDA_USABLE is not None:
        return _CUDA_USABLE
    ensure_cuda_dll_path()
    ok = False
    try:
        if not cuda_device_present():
            ok = False
        elif not _cublas_loadable():
            ok = False
        else:
            ok = True
    except Exception:
        ok = False
    _CUDA_USABLE = ok
    return ok


def ensure_cuda_for_device(preferred: str = "auto", progress=None) -> None:
    """Bei auto/cuda fehlende cuBLAS-DLLs nachziehen (System-Link oder Download)."""
    pref = (preferred or "auto").lower()
    if pref == "cpu":
        return
    if cuda_runtime_usable():
        return
    if not cuda_device_present():
        return
    try:
        from .runtime_fetch import ensure_cuda_libs

        if ensure_cuda_libs(progress):
            reset_cuda_cache()
            ensure_cuda_dll_path()
    except Exception:
        pass


def detect_device(preferred: str = "auto") -> tuple[str, str]:
    """Returns (device, compute_type)."""
    pref = (preferred or "auto").lower()
    if pref == "cpu":
        return "cpu", "int8"
    cuda_ok = cuda_runtime_usable()
    if pref == "cuda":
        if not cuda_ok:
            raise RuntimeError(t("eng.cuda_need"))
        return "cuda", "float16"
    if cuda_ok:
        return "cuda", "float16"
    return "cpu", "int8"


def ggml_model_path(model: str) -> Path:
    model = (model or "small").lower()
    if model not in MODELS:
        model = "small"
    return models_dir() / f"ggml-{model}.bin"


def _whisper_cli() -> Path:
    from .runtime_fetch import find_whisper_cli

    found = find_whisper_cli()
    if found is not None:
        return found
    return bin_dir() / ("whisper-cli.exe" if os.name == "nt" else "whisper-cli")


def ensure_engine_ready(
    engine: str,
    model: str,
    device: str = "auto",
    *,
    fetch: bool = True,
    progress=None,
) -> str:
    """Fehlende Runtime-Teile ggf. nachladen. Leerer String = OK."""
    model = (model or "small").lower()
    if model not in MODELS:
        return t("eng.unknown_model", model=model)
    engine = (engine or "faster_whisper").lower()
    ensure_tools_path()
    if engine == "faster_whisper":
        if not faster_whisper_available():
            detail = faster_whisper_import_error()
            base = t("eng.fw_missing")
            return f"{base}" + (f"\n{detail}" if detail else "")
        if fetch:
            ensure_cuda_for_device(device, progress)
        try:
            detect_device(device)
        except Exception as exc:  # noqa: BLE001
            return str(exc)
        return ""
    # whisper.cpp: CLI + Modell automatisch nachziehen
    if fetch:
        try:
            from .runtime_fetch import ensure_whisper_cpp_runtime

            ensure_whisper_cpp_runtime(model, progress)
        except Exception as exc:  # noqa: BLE001
            return t("eng.fetch_fail", err=str(exc))
    return check_engine_ready(engine, model, device)


def check_engine_ready(engine: str, model: str, device: str = "auto") -> str:
    """Leerer String = OK, sonst Fehlermeldung (ohne Download)."""
    model = (model or "small").lower()
    if model not in MODELS:
        return t("eng.unknown_model", model=model)
    engine = (engine or "faster_whisper").lower()
    if engine == "faster_whisper":
        if not faster_whisper_available():
            detail = faster_whisper_import_error()
            base = t("eng.fw_missing")
            return f"{base}" + (f"\n{detail}" if detail else "")
        try:
            detect_device(device)
        except Exception as exc:  # noqa: BLE001
            return str(exc)
        return ""
    ensure_tools_path()
    cli = _whisper_cli()
    if not cli.is_file():
        return t("eng.cli_missing", path=str(bin_dir()))
    mp = ggml_model_path(model)
    if not mp.is_file():
        return t("eng.model_missing", path=str(mp))
    return ""


def _segments_from_fw(segments_iter) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    segs: list[dict[str, Any]] = []
    for seg in segments_iter:
        t_ = str(getattr(seg, "text", "") or "").strip()
        if not t_:
            continue
        start_s = float(getattr(seg, "start", 0.0) or 0.0)
        end_s = float(getattr(seg, "end", start_s) or start_s)
        parts.append(t_)
        segs.append({"start_s": start_s, "end_s": end_s, "text": t_})
    text = " ".join(parts).strip()
    return text, segs


def _load_fw_model(model: str, dev: str, ctype: str, threads: int):
    ensure_av_stub()
    from faster_whisper.transcribe import WhisperModel

    return WhisperModel(
        model,
        device=dev,
        compute_type=ctype,
        cpu_threads=max(1, int(threads or 4)),
    )


def transcribe_faster_whisper(
    mp3: Path,
    *,
    model: str = "small",
    language: str = "de",
    device: str = "auto",
    threads: int = 4,
) -> tuple[bool, str, list[dict[str, Any]], str]:
    global _FW_MODEL, _FW_KEY, _CUDA_USABLE
    ensure_tools_path()
    model = (model or "small").lower()
    if model not in MODELS:
        model = "small"
    pref = (device or "auto").lower()
    dev, ctype = detect_device(pref)
    key = (model, dev, ctype)
    if _FW_MODEL is None or _FW_KEY != key:
        _FW_MODEL = _load_fw_model(model, dev, ctype, threads)
        _FW_KEY = key
    assert _FW_MODEL is not None
    audio = load_audio_f32_mono(Path(mp3), radio_eq=True)
    # Peak-Norm: leisere Dialektstimmen sonst oft unter no_speech_threshold
    try:
        import numpy as np

        peak = float(np.max(np.abs(audio))) if getattr(audio, "size", 0) else 0.0
        if peak > 1e-4:
            audio = audio * (0.92 / peak)
    except Exception:  # noqa: BLE001
        pass
    try:
        from ham_prompt import ham_initial_prompt

        _prompt = ham_initial_prompt().strip() or None
    except Exception:  # noqa: BLE001
        _prompt = None

    def _fw_run(*, use_vad: bool):
        segments_iter, _info = _FW_MODEL.transcribe(
            audio,
            language=(language or "de") or None,
            vad_filter=use_vad,
            vad_parameters={
                "threshold": 0.28,
                "min_silence_duration_ms": 450,
                "min_speech_duration_ms": 100,
                "speech_pad_ms": 450,
            }
            if use_vad
            else None,
            beam_size=5,
            best_of=5,
            temperature=[0.0, 0.2, 0.4, 0.6],
            no_speech_threshold=0.55,
            compression_ratio_threshold=2.6,
            log_prob_threshold=-1.2,
            initial_prompt=_prompt,
            condition_on_previous_text=False,
        )
        return _segments_from_fw(segments_iter)

    try:
        text, segs = _fw_run(use_vad=True)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        cuda_lib_missing = "cublas" in msg.lower() or "cudnn" in msg.lower()
        if not (dev == "cuda" and cuda_lib_missing and pref != "cuda"):
            raise
        _CUDA_USABLE = False
        _FW_MODEL = None
        _FW_KEY = None
        dev, ctype = "cpu", "int8"
        key = (model, dev, ctype)
        _FW_MODEL = _load_fw_model(model, dev, ctype, threads)
        _FW_KEY = key
        text, segs = _fw_run(use_vad=True)
    # Silero-VAD im faster-whisper schneidet NFM/Dialekt oft komplett weg
    if not (text or "").strip() and not segs:
        try:
            text, segs = _fw_run(use_vad=False)
        except Exception:  # noqa: BLE001
            pass
    try:
        from ham_polish import polish_transcript_result

        text, segs = polish_transcript_result(text or "", segs or [])
    except Exception:  # noqa: BLE001
        pass
    model_id = f"{model}@faster-whisper/{dev}"
    return True, text, segs, model_id


def transcribe_whisper_cpp(
    mp3: Path,
    *,
    model: str = "small",
    language: str = "de",
    threads: int = 4,
) -> tuple[bool, str, list[dict[str, Any]], str]:
    ensure_tools_path()
    from transcripts import transcribe_mp3

    model = (model or "small").lower()
    if model not in MODELS:
        model = "small"
    mp = ggml_model_path(model)
    if not mp.is_file():
        return False, "", [], t("eng.model_missing", path=str(mp))
    binary = _whisper_cli()
    cfg = {
        "enabled": True,
        "language": language or "de",
        "threads": max(1, int(threads or 4)),
        "min_duration_s": 0,
        "binary": str(binary),
        "model_path": str(mp),
        "model": model,
        "vad": {
            "enabled": False,
            "prefilter": False,
            "threshold": 0.42,
            "min_speech_ms": 150,
            "min_silence_ms": 400,
            "speech_pad_ms": 400,
            "no_speech_thold": 0.45,
            "suppress_nst": False,
        },
    }
    ok, text, segs, err_or_model = transcribe_mp3(Path(mp3), cfg)
    if not ok:
        return False, "", [], str(err_or_model or t("eng.cpp_fail"))
    info = str(err_or_model or "")
    if info.startswith("SKIP:"):
        return True, "", [], f"empty:{info[5:].strip()[:40]}"
    model_id = f"{model}@whisper.cpp"
    return True, text or "", segs or [], model_id


def transcribe(
    mp3: Path,
    *,
    engine: str,
    model: str = "small",
    language: str = "de",
    device: str = "auto",
    threads: int = 4,
) -> tuple[bool, str, list[dict[str, Any]], str]:
    eng = (engine or "faster_whisper").lower()
    err = ensure_engine_ready(eng, model, device, fetch=True)
    if err:
        return False, "", [], err
    if eng == "whisper_cpp":
        return transcribe_whisper_cpp(
            mp3, model=model, language=language, threads=threads
        )
    return transcribe_faster_whisper(
        mp3, model=model, language=language, device=device, threads=threads
    )


def write_local_sidecar(
    mp3: Path,
    *,
    stem: str,
    text: str,
    segments: list[dict[str, Any]],
    lang: str,
    model: str,
) -> Path:
    ensure_tools_path()
    from transcripts import sidecar_path, write_sidecar

    side = sidecar_path(mp3, stem)
    return write_sidecar(
        side, stem=stem, text=text, segments=segments, lang=lang, model=model
    )
