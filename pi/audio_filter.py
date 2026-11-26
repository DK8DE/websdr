#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audio-Filterkette aus Config (Notch / Highpass / Lowpass).

Wird pro Relais unterschiedlich parametriert (z.B. CTCSS nur bei DB0XK).
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np


def build_sos_from_config(sample_rate: int, filt: dict[str, Any]) -> Optional[np.ndarray]:
    """SOS-Matrix aus Filter-Dict bauen; None wenn nichts zu filtern."""
    from scipy.signal import butter, iirnotch, tf2sos

    fs = float(sample_rate)
    sections = []

    for f0 in filt.get("notch_hz") or []:
        f0 = float(f0)
        if f0 <= 0 or f0 >= fs / 2:
            continue
        b, a = iirnotch(f0, 25.0, fs=fs)
        sections.append(tf2sos(b, a))

    hp = float(filt.get("highpass_hz") or 0)
    if hp > 0 and hp < fs / 2:
        sections.append(butter(4, hp, btype="highpass", fs=fs, output="sos"))

    lp = float(filt.get("lowpass_hz") or 0)
    if lp > 0 and lp < fs / 2:
        sections.append(butter(4, lp, btype="lowpass", fs=fs, output="sos"))

    if not sections:
        return None
    return np.vstack(sections)


class ChannelAudioFilter:
    """Zustandsbehafteter Filter für einen Kanal."""

    def __init__(self, sample_rate: int, filt: dict[str, Any]):
        from scipy.signal import sosfilt_zi

        self.sample_rate = sample_rate
        sos = build_sos_from_config(sample_rate, filt)
        self.sos = sos.astype(np.float32) if sos is not None else None
        self.zi = None
        if self.sos is not None:
            self.zi = sosfilt_zi(self.sos).astype(np.float32)
            self._zi_ready = False

    def process_int16(self, pcm: np.ndarray) -> np.ndarray:
        from scipy.signal import sosfilt

        if self.sos is None or pcm.size == 0:
            return pcm
        x = pcm.astype(np.float32)
        if not self._zi_ready:
            self.zi = self.zi * np.float32(x[0])
            self._zi_ready = True
        y, self.zi = sosfilt(self.sos, x, zi=self.zi)
        return np.clip(y, -32767, 32767).astype(np.int16)

    def process_float(self, audio: np.ndarray) -> np.ndarray:
        from scipy.signal import sosfilt

        if self.sos is None or audio.size == 0:
            return audio
        x = audio.astype(np.float32, copy=False)
        if not self._zi_ready:
            self.zi = self.zi * np.float32(x[0])
            self._zi_ready = True
        y, self.zi = sosfilt(self.sos, x, zi=self.zi)
        return y
