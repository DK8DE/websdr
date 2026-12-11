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
    noise = float(np.percentile(pwr_db[mask], noise_pct))
    snr = float(pwr_db[j] - noise)
    # FM-Spektrum ist symmetrisch zum Träger → Leistungsschwerpunkt um den Peak
    near = local[np.abs(freqs[local] - freqs[j]) <= 6_250.0]
    rel = pwr_db[near] - noise
    w = np.where(rel >= 6.0, 10.0 ** (rel / 10.0), 0.0)
    peak = float(np.sum(w * freqs[near]) / np.sum(w)) if w.sum() > 0 else float(freqs[j])
    return peak, snr, peak - target_hz


def _fm_carrier_offset_hz(
    iq: np.ndarray,
    sample_rate_hz: float,
    offset_hz: float,
    *,
    half_bw_hz: float = 8_000.0,
) -> Optional[float]:
    """
    Trägerablage per FM-Diskriminator: Mittel der Momentanfrequenz
    (Sprache/CTCSS mittelwertfrei). Nur starke Samples (Träger an).
    """
    fs = float(sample_rate_hz)
    n = iq.size
    t = np.arange(n, dtype=np.float64)
    x = iq * np.exp(-2j * np.pi * float(offset_hz) / fs * t).astype(np.complex64)
    X = np.fft.fft(x)
    f = np.fft.fftfreq(n, d=1.0 / fs)
    X[np.abs(f) > half_bw_hz] = 0
    dec = max(1, int(fs // (4.0 * half_bw_hz)))
    y = np.fft.ifft(X)[::dec]
    fs2 = fs / dec
    mag = np.abs(y[1:]) ** 2
    gate = mag > 10.0 * float(np.percentile(mag, 10))
    if int(gate.sum()) < int(0.05 * mag.size):
        return None
    inst = np.angle(y[1:] * np.conj(y[:-1])) * fs2 / (2.0 * np.pi)
    return float(np.mean(inst[gate]))


def estimate_ppm_from_iq(
    iq: np.ndarray,
    *,
    center_hz: float,
    sample_rate_hz: float,
    targets: Sequence[tuple[str, float]],
    window_hz: float = 11_000.0,
    min_snr_db: float = 10.0,
    half_bw_frac: float = 0.45,
    max_spread_ppm: float = 3.0,
) -> PpmCalResult:
    """
    IQ (ohne Hardware-PPM) → PPM-Schätzung.
    ppm > 0: Peak liegt zu hoch → Soft-PPM digital (Kanal-ZF anheben, LO fest).
    """
    iq = np.asarray(iq, dtype=np.complex64).ravel()
    if iq.size < 4096:
        return PpmCalResult(0, [], center_hz, sample_rate_hz, "zu wenig Samples")

    # Gemittelte Spektren (Welch): FM-Modulation/Rauschen glätten
    n = int(min(65536, 2 ** int(np.floor(np.log2(iq.size)))))
    segs = max(1, iq.size // n)
    win = np.hanning(n).astype(np.float32)
    acc = np.zeros(n, dtype=np.float64)
    for k in range(segs):
        seg = iq[k * n:(k + 1) * n]
        acc += np.abs(np.fft.fft(seg * win)) ** 2
    pwr = 10.0 * np.log10(np.fft.fftshift(acc) + 1e-12)
    freqs = np.fft.fftshift(np.fft.fftfreq(n, d=1.0 / float(sample_rate_hz))) + float(center_hz)

    half = float(sample_rate_hz) * float(half_bw_frac)
    tlist = [(str(nm), float(tf)) for nm, tf in targets]
    hits: list[PpmHit] = []
    for name, tf in tlist:
        if abs(tf - center_hz) > half:
            continue
        # Suchfenster nie bis zum Nachbar-Relais (z. B. 145,600 / 145,625)
        others = [abs(o - tf) for _, o in tlist if abs(o - tf) > 1.0]
        win_hz = min(float(window_hz), 0.45 * min(others)) if others else float(window_hz)
        found = _nearest_peak(freqs, pwr, tf, window_hz=win_hz, noise_pct=30.0)
        if found is None:
            continue
        peak, snr, err = found
        if snr < min_snr_db:
            continue
        # Feinmessung per Diskriminator, zweimal nachzentriert
        base = tf - float(center_hz)
        for _ in range(2):
            d = _fm_carrier_offset_hz(iq, sample_rate_hz, base + err)
            if d is None:
                break
            err += d
        peak = tf + err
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

    # Konsens: Cluster um den stärksten Träger, Ausreißer (Störer) verwerfen
    best = max(hits, key=lambda h: h.snr_db)
    hits = [h for h in hits if abs(h.ppm - best.ppm) <= max_spread_ppm]
    hits.sort(key=lambda h: -h.snr_db)
    ppms = np.array([h.ppm for h in hits], dtype=np.float64)
    wts = np.array([10.0 ** (h.snr_db / 20.0) for h in hits], dtype=np.float64)
    med = float(np.sum(ppms * wts) / np.sum(wts))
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
    num_samples: int = 2 * 1024 * 1024,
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
        sdr.read_samples(256 * 1024)  # Einschwingen nach Tuning verwerfen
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
