#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PPM aus bekannten Relais-QRGs schätzen (Soft-Korrektur, kein freq_correction).

Voraussetzung: Stick frei (multi-rx gestoppt), mindestens ein Träger nahe einer
Ziel-QRG. Ergebnis = ganzzahliges PPM für receivers[].ppm / sdr.ppm.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

import numpy as np


@dataclass
class PpmHit:
    name: str
    target_hz: float
    peak_hz: float
    err_hz: float
    ppm: float
    snr_db: float


@dataclass
class PpmCalResult:
    ppm: int
    hits: list[PpmHit]
    center_hz: float
    sample_rate_hz: float
    message: str = ""


def _nearest_peak(
    freqs: np.ndarray,
    pwr_db: np.ndarray,
    target_hz: float,
    *,
    window_hz: float,
    noise_pct: float = 50.0,
) -> Optional[tuple[float, float, float]]:
    """peak_hz, snr_db, err_hz oder None."""
    mask = np.abs(freqs - target_hz) <= window_hz
    if not np.any(mask):
        return None
    local = np.where(mask)[0]
    j = int(local[np.argmax(pwr_db[local])])
    peak = float(freqs[j])
    noise = float(np.percentile(pwr_db[mask], noise_pct))
    snr = float(pwr_db[j] - noise)
    return peak, snr, peak - target_hz


def estimate_ppm_from_iq(
    iq: np.ndarray,
    *,
    center_hz: float,
    sample_rate_hz: float,
    targets: Sequence[tuple[str, float]],
    window_hz: float = 25_000.0,
    min_snr_db: float = 8.0,
    half_bw_frac: float = 0.45,
) -> PpmCalResult:
    """
    IQ (ohne Hardware-PPM) → PPM-Schätzung.
    ppm > 0: Peak liegt zu hoch → LO anheben (Soft: center*(1+ppm/1e6)).
    """
    iq = np.asarray(iq, dtype=np.complex64).ravel()
    if iq.size < 4096:
        return PpmCalResult(0, [], center_hz, sample_rate_hz, "zu wenig Samples")

    n = int(2 ** int(np.floor(np.log2(min(iq.size, 512 * 1024)))))
    chunk = iq[-n:]
    win = np.hanning(n).astype(np.float32)
    spec = np.fft.fftshift(np.fft.fft(chunk * win))
    pwr = 20.0 * np.log10(np.abs(spec) + 1e-12)
    freqs = np.fft.fftshift(np.fft.fftfreq(n, d=1.0 / float(sample_rate_hz))) + float(center_hz)

    half = float(sample_rate_hz) * float(half_bw_frac)
    hits: list[PpmHit] = []
    for name, tf in targets:
        tf = float(tf)
        if abs(tf - center_hz) > half:
            continue
        found = _nearest_peak(freqs, pwr, tf, window_hz=window_hz)
        if found is None:
            continue
        peak, snr, err = found
        if snr < min_snr_db:
            continue
        ppm = err / tf * 1e6
        hits.append(
            PpmHit(
                name=str(name),
                target_hz=tf,
                peak_hz=peak,
                err_hz=err,
                ppm=float(ppm),
                snr_db=snr,
            )
        )

    if not hits:
        return PpmCalResult(
            0,
            [],
            center_hz,
            sample_rate_hz,
            "Kein starker Träger nahe einer Relais-QRG – Sender muss aktiv sein.",
        )

    # Ausreißer: Median der PPM-Werte
    ppms = np.array([h.ppm for h in hits], dtype=np.float64)
    med = float(np.median(ppms))
    ppm_i = int(round(med))
    # Sehr kleine Werte → 0 (Messrauschen)
    if abs(ppm_i) <= 1 and abs(med) < 1.5:
        ppm_i = 0
    return PpmCalResult(ppm_i, hits, center_hz, sample_rate_hz, "")


def capture_rtl_iq(
    *,
    device_index: int,
    center_hz: float,
    sample_rate_hz: float,
    gain_db: float,
    num_samples: int = 512 * 1024,
    hardware_offset_hz: float = 0.0,
) -> np.ndarray:
    """Kurz IQ lesen – absichtlich ohne freq_correction (FC0013-sicher)."""
    from rtlsdr import RtlSdr

    from sdr_device import hardware_freq_hz

    sdr = RtlSdr(device_index=int(device_index))
    try:
        sdr.sample_rate = float(sample_rate_hz)
        sdr.center_freq = hardware_freq_hz(center_hz, hardware_offset_hz)
        try:
            sdr.gain = float(gain_db)
        except Exception:
            pass
        return np.asarray(sdr.read_samples(int(num_samples)), dtype=np.complex64)
    finally:
        try:
            sdr.close()
        except Exception:
            pass


def calibrate_rtl_receiver(
    *,
    device_index: int,
    center_hz: float,
    sample_rate_hz: float,
    gain_db: float,
    targets: Iterable[tuple[str, float]],
    hardware_offset_hz: float = 0.0,
) -> PpmCalResult:
    iq = capture_rtl_iq(
        device_index=device_index,
        center_hz=center_hz,
        sample_rate_hz=sample_rate_hz,
        gain_db=gain_db,
        hardware_offset_hz=hardware_offset_hz,
    )
    return estimate_ppm_from_iq(
        iq,
        center_hz=center_hz,
        sample_rate_hz=sample_rate_hz,
        targets=list(targets),
    )
