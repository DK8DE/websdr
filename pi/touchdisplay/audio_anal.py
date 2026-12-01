#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peak/RMS/Histo/FFT/EQ-Bänder aus PCM16 mono @ 16 kHz (Display-Analyse)."""

from __future__ import annotations

import math
from typing import Any

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore

# Display-EQ: 18 Balken, 300 Hz … 5 kHz (logarithmisch)
# 1024 Samples ≈ 64 ms @ 16 kHz – genug Bin-Auflösung für 18 Bänder, spürbar flinker
MIN_ANAL_SAMPLES = 1024
ANAL_NFFT = 1024


def _eq_edges(n: int = 18, f_lo: float = 300.0, f_hi: float = 5000.0) -> list[float]:
    if n < 1:
        return [f_lo, f_hi]
    ratio = f_hi / f_lo
    return [f_lo * (ratio ** (i / n)) for i in range(n + 1)]


_EQ_EDGES = _eq_edges(18, 300.0, 5000.0)
EQ_BANDS: list[tuple[float, float]] = [
    (_EQ_EDGES[i], _EQ_EDGES[i + 1]) for i in range(len(_EQ_EDGES) - 1)
]


def _eq_label(hz: float) -> str:
    if hz >= 1000:
        v = hz / 1000.0
        return f"{v:.1f}k".replace(".0k", "k")
    return f"{int(round(hz))}"


EQ_LABELS: list[str] = []
for i in range(len(EQ_BANDS)):
    if i == 0:
        EQ_LABELS.append("300")
    elif i == len(EQ_BANDS) - 1:
        EQ_LABELS.append("5k")
    elif i % 2 == 0:
        EQ_LABELS.append(_eq_label((_EQ_EDGES[i] + _EQ_EDGES[i + 1]) * 0.5))
    else:
        EQ_LABELS.append("")


def _db(x: float) -> float:
    if not (x > 0):
        return -120.0
    return 20.0 * math.log10(x)


def analyze_pcm16(pcm: bytes, *, sample_rate: int = 16000, histo_bins: int = 48, fft_bins: int = 64) -> dict[str, Any]:
    """Kennwerte und Plot-Daten aus PCM16-LE-Mono.

    EQ-Bänder als absolute dB-Pegel (nicht Anteil am Maximum), damit die Anzeige
    bei Rauschen/Stille nicht wild springt.
    """
    empty = {
        "ok": False,
        "peak": 0.0,
        "rms": 0.0,
        "peak_db": -120.0,
        "rms_db": -120.0,
        "histo": [0.0] * histo_bins,
        "fft": [0.0] * fft_bins,
        "fft_hold": [0.0] * fft_bins,
        "bands": [-120.0] * len(EQ_BANDS),  # dB
        "band_labels": list(EQ_LABELS),
        "sr": sample_rate,
    }
    n = len(pcm) // 2 if pcm else 0
    if n < MIN_ANAL_SAMPLES:
        return empty

    if np is None:
        return empty

    samples = np.frombuffer(pcm, dtype="<i2", count=n).astype(np.float32) / 32768.0
    peak = float(np.max(np.abs(samples)))
    rms = float(np.sqrt(np.mean(samples * samples)))
    hist, _ = np.histogram(samples, bins=histo_bins, range=(-1.0, 1.0))
    hist_f = hist.astype(np.float32)
    hm = float(hist_f.max()) or 1.0
    histo = (hist_f / hm).tolist()

    # feste FFT-Länge (Potenz von 2), letzter Block – kurz für schnelle Reaktion
    nfft = ANAL_NFFT if n >= ANAL_NFFT else (1024 if n >= 1024 else 0)
    if nfft < 1024:
        return empty
    win = samples[-nfft:] * np.hanning(nfft)
    # Amplituden-Spektrum ≈ 0…1 FS (DC/Nyquist ohne 2×)
    raw = np.abs(np.fft.rfft(win))
    mag = raw * (2.0 / float(nfft))
    if mag.size > 0:
        mag[0] *= 0.5
    if mag.size > 1:
        mag[-1] *= 0.5
    freqs = np.fft.rfftfreq(nfft, d=1.0 / float(sample_rate))

    # FFT-Anzeige: log-Bänder 300 Hz…5 kHz (wie EQ), Werte in dBFS
    f_lo, f_hi = 300.0, 5000.0
    fft_edges = np.geomspace(f_lo, f_hi, int(fft_bins) + 1)
    fft_db: list[float] = []
    for i in range(int(fft_bins)):
        lo_f = float(fft_edges[i])
        hi_f = float(fft_edges[i + 1])
        sel = (freqs >= lo_f) & (freqs < hi_f)
        if i == int(fft_bins) - 1:
            sel = (freqs >= lo_f) & (freqs <= hi_f)
        if np.any(sel):
            # RMS über Bins im Band → dB
            band_mag = float(np.sqrt(np.mean(np.square(mag[sel]))))
            fft_db.append(_db(band_mag))
        else:
            fft_db.append(-120.0)

    # EQ: mittlere Leistung je Band → dB (gleiche Mag-Norm)
    power = np.square(mag)
    band_e = np.zeros(len(EQ_BANDS), dtype=np.float64)
    band_n = np.zeros(len(EQ_BANDS), dtype=np.float64)
    for i in range(1, power.size):
        hz = float(freqs[i])
        if hz < EQ_BANDS[0][0] or hz >= EQ_BANDS[-1][1]:
            continue
        p = float(power[i])
        for b, (lo, hi) in enumerate(EQ_BANDS):
            if lo <= hz < hi:
                band_e[b] += p
                band_n[b] += 1.0
                break
    bands_db: list[float] = []
    for b in range(len(EQ_BANDS)):
        if band_n[b] > 0:
            mean_p = band_e[b] / band_n[b]
        else:
            mean_p = 0.0
        bands_db.append(_db(math.sqrt(max(mean_p, 0.0))))

    return {
        "ok": True,
        "peak": peak,
        "rms": rms,
        "peak_db": _db(peak),
        "rms_db": _db(rms),
        "histo": histo,
        "fft": fft_db,  # dBFS, log 300…5k – Anzeige skaliert separat
        "bands": bands_db,
        "band_labels": list(EQ_LABELS),
        "sr": sample_rate,
    }


class PeakHold:
    """FFT Peak-Hold mit zügigem Abklingen (~1 s Halbwertszeit bei 20 fps)."""

    def __init__(self, n: int = 64, *, decay: float = 0.97) -> None:
        self.n = n
        self.decay = max(0.9, min(0.999, float(decay)))
        self.hold = [0.0] * n

    def update(self, fft: list[float]) -> list[float]:
        if len(fft) != self.n:
            self.n = len(fft)
            self.hold = [0.0] * self.n
        d = self.decay
        for i, v in enumerate(fft):
            if v > self.hold[i]:
                self.hold[i] = float(v)
            else:
                self.hold[i] *= d
        return list(self.hold)


class BandEma:
    """EQ-Glättung mit schnellem Anstieg und etwas langsamerem Abfall."""

    def __init__(
        self,
        n: int,
        *,
        attack: float = 0.55,
        release: float = 0.28,
        alpha: float | None = None,
    ) -> None:
        self.n = n
        if alpha is not None:
            a = max(0.05, min(1.0, float(alpha)))
            self.attack = a
            self.release = a
        else:
            self.attack = max(0.05, min(1.0, float(attack)))
            self.release = max(0.05, min(1.0, float(release)))
        self.values = [-120.0] * n
        self._init = False

    def update(self, bands_db: list[float]) -> list[float]:
        if len(bands_db) != self.n:
            self.n = len(bands_db)
            self.values = [-120.0] * self.n
            self._init = False
        if not self._init:
            self.values = [float(v) for v in bands_db]
            self._init = True
            return list(self.values)
        atk, rel = self.attack, self.release
        for i, v in enumerate(bands_db):
            cur = self.values[i]
            a = atk if float(v) >= cur else rel
            self.values[i] = cur * (1.0 - a) + float(v) * a
        return list(self.values)


class BandScale:
    """Absolute dB → Anzeigehöhen 0…1 über adaptiven Rauschboden/Decke.

    Nur-Rauschen bleibt unten (flaches Spektrum nahe Floor). Sprache hebt die
    Decke → Balken zeigen die Form, ohne feste Skala die alles in den Anschlag drückt.
    """

    def __init__(self, *, min_span_db: float = 24.0) -> None:
        self.min_span_db = max(12.0, float(min_span_db))
        self.floor = -90.0
        self.ceil = -50.0
        self._init = False

    def reset(self) -> None:
        self.floor = -90.0
        self.ceil = -50.0
        self._init = False

    def update(self, bands_db: list[float]) -> list[float]:
        if not bands_db:
            return []
        vals = [float(v) for v in bands_db]
        ordered = sorted(vals)
        n = len(ordered)
        # robust: unteres Viertel ≈ Rauschboden, Maximum ≈ aktueller Peak
        floor_est = ordered[max(0, (n - 1) // 4)]
        ceil_est = ordered[-1]

        if not self._init:
            self.floor = floor_est
            self.ceil = max(ceil_est, self.floor + self.min_span_db)
            self._init = True
        else:
            self.floor = self.floor * 0.97 + floor_est * 0.03
            if ceil_est > self.ceil:
                self.ceil = self.ceil * 0.45 + ceil_est * 0.55
            else:
                self.ceil = self.ceil * 0.988 + ceil_est * 0.012

        lo = self.floor - 3.0  # Rauschen etwas unter Anzeige-Null
        hi = max(self.ceil, lo + self.min_span_db)
        span = hi - lo
        out: list[float] = []
        for v in vals:
            # Soft-Gate: erst ab ~2 dB über Floor sichtbar
            pct = (v - (lo + 2.0)) / span
            out.append(max(0.0, min(1.0, pct)))
        return out
