#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Schneller Speech-Prefilter vor Whisper (kein großes Modell).

Ziel: reine Rausch-/Beep-/Kennungs-Clips in Millisekunden als „keine Sprache“
erkennen. Grenzfälle gehen weiter an whisper.cpp (+ Silero-VAD).
"""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

import numpy as np


def _read_wav_mono16(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        ch = int(w.getnchannels())
        sw = int(w.getsampwidth())
        sr = int(w.getframerate())
        n = int(w.getnframes())
        raw = w.readframes(n)
    if sw != 2:
        raise ValueError(f"nur 16-bit PCM, got sampwidth={sw}")
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def probe_speech(
    wav: Path,
    *,
    min_speech_ms: float = 250.0,
    threshold: float = 0.55,
) -> dict[str, Any]:
    """
    Liefert {speech: bool, speech_ms: float, reason: str, score: float}.

    threshold: 0..1 – höher = strengere „es ist Sprache“-Entscheidung
    (mehr Dateien werden übersprungen).
    """
    wav = Path(wav)
    try:
        x, sr = _read_wav_mono16(wav)
    except Exception as exc:  # noqa: BLE001
        return {
            "speech": True,
            "speech_ms": 0.0,
            "reason": f"wav unlesbar ({exc}) – Whisper entscheidet",
            "score": 1.0,
        }

    n = int(x.size)
    if n < max(1, int(sr * 0.35)):
        return {
            "speech": False,
            "speech_ms": 0.0,
            "reason": "zu kurz für Sprache",
            "score": 0.0,
        }

    # 20-ms-Fenster
    win = max(1, int(sr * 0.02))
    hop = win
    n_frames = max(1, (n - win) // hop + 1)
    # Peak-Norm (nur Analyse)
    peak = float(np.max(np.abs(x))) or 1.0
    x = x / peak

    rms = np.empty(n_frames, dtype=np.float64)
    zcr = np.empty(n_frames, dtype=np.float64)
    hp = np.empty(n_frames, dtype=np.float64)
    for i in range(n_frames):
        s = i * hop
        fr = x[s : s + win]
        if fr.size < win:
            fr = np.pad(fr, (0, win - fr.size))
        rms[i] = float(np.sqrt(np.mean(fr * fr)) + 1e-12)
        # Zero-crossing rate
        zcr[i] = float(np.mean(np.abs(np.diff(np.signbit(fr).astype(np.int8)))))
        # Hochton-Proxy (2. Diff) – NFM-Idle-Rauschen
        if fr.size >= 3:
            d2 = fr[2:] - 2.0 * fr[1:-1] + fr[:-2]
            hp[i] = float(np.sqrt(np.mean(d2 * d2)) + 1e-12)
        else:
            hp[i] = rms[i]

    # Idle-Hochton (oberes Perzentil) vs. Quieting
    idle_hp = float(np.percentile(hp, 75))
    quiet_frac = float(np.mean(hp < idle_hp * 0.85)) if idle_hp > 1e-9 else 0.0

    # Stille / Signal
    silence_thr = float(np.percentile(rms, 20)) * 1.8 + 1e-4
    active = rms > max(silence_thr, 0.02)

    # Sprache: aktive Frames mit „mittlerem“ ZCR (weder Sinuston noch Weißes Rauschen)
    # typ. Sprache ~0.02–0.25 bei 20ms/16k; reines Rauschen oft höher, Beeps niedriger
    z_lo = 0.02 + 0.01 * (1.0 - threshold)  # streng → engeres Band
    z_hi = 0.28 - 0.05 * (threshold - 0.5)
    speech_like = active & (zcr >= z_lo) & (zcr <= z_hi)

    # Modulation: Sprache hat Energiehügel; Dauerpieps/Kennung oft flacher
    if np.any(active):
        act_rms = rms[active]
        mod = float(np.std(act_rms) / (np.mean(act_rms) + 1e-9))
    else:
        mod = 0.0

    speech_ms = float(np.sum(speech_like) * (win / sr) * 1000.0)
    need_ms = max(80.0, float(min_speech_ms))

    # Score 0..1
    score = 0.0
    score += min(1.0, speech_ms / need_ms) * 0.55
    score += min(1.0, quiet_frac / 0.25) * 0.25  # etwas Quieting = eher Gespräch
    score += min(1.0, mod / 0.35) * 0.20

    # Harte Ablehnung: kaum Quieting und fast keine speech-like Frames
    if quiet_frac < 0.08 and speech_ms < need_ms * 0.5:
        return {
            "speech": False,
            "speech_ms": round(speech_ms, 1),
            "reason": "nur Rauschen (kein Quieting)",
            "score": round(score, 3),
        }

    # Strenge Schwelle: Score unter threshold → skip
    # (threshold 0.55 ≈ moderate Strenge)
    if score < float(threshold) or speech_ms < need_ms * (0.4 + 0.4 * threshold):
        why = "kaum Sprachanteil"
        if mod < 0.12 and speech_ms < need_ms:
            why = "gleichförmiges Signal (Kennung/Ton?)"
        if quiet_frac < 0.12:
            why = "Rauschen/Idle"
        return {
            "speech": False,
            "speech_ms": round(speech_ms, 1),
            "reason": why,
            "score": round(score, 3),
        }

    return {
        "speech": True,
        "speech_ms": round(speech_ms, 1),
        "reason": "ok",
        "score": round(score, 3),
    }
