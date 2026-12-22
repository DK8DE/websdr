#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-Kanal NFM-Empfänger / Rekorder (1..N Empfänger, N Relais aus config.json).

- Beliebig viele aktivierte Relais (Begrenzung: Bandbreite + CPU)
- Mehrere Empfänger (RTL-SDR, HackRF) parallel für verschiedene Bereiche
- Pro Kanal: Filter, Squelch, optional MP3 + Waveform

  python3 multi_rx.py
  python3 multi_rx.py --config ~/websdr/config.json --seconds 60
"""

from __future__ import annotations

import argparse
import math
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app_log import configure_logging, get_logger  # noqa: E402
from audio_filter import ChannelAudioFilter  # noqa: E402
from audio_squelch import AudioSquelch, SquelchConfig  # noqa: E402
from config_loader import AppConfig, RelayChannel, load_config  # noqa: E402
from iq_channel import (  # noqa: E402
    FftChannelizer,
    MixerBank,
    cutoff_from_channel_bw,
    default_bw_for_modulation,
    normalize_modulation,
)
from live_hub import LiveHub  # noqa: E402
from mp3_recorder import Mp3Recorder, wait_for_pending  # noqa: E402
from runtime_home import HOME  # noqa: E402
from sd_notify import ProgressWatch  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from sd_notify import watchdog as sd_watchdog  # noqa: E402
from sd_notify import watchdog_interval_s  # noqa: E402
from sdr_device import (  # noqa: E402
    hardware_freq_hz,
    soft_ppm_channel_offset_hz,
    open_sdr_from_config,
    validate_center_with_offset,
)
from sd_guard import SdGuard  # noqa: E402
from storage_targets import any_target_enabled, enabled_targets, get_storage  # noqa: E402


@dataclass
class RuntimeChannel:
    """Laufzeitzustand eines Relaiskanals."""

    relay_id: str
    name: str
    frequency_hz: float
    offset_hz: float
    record: bool
    modulation: str = "nfm"
    bandwidth_hz: float = 12_500.0
    last_iq: complex = 0j
    has_last: bool = False
    squelch: AudioSquelch = field(default_factory=AudioSquelch)
    audio_filter: Optional[ChannelAudioFilter] = None
    live_filter: Optional[ChannelAudioFilter] = None
    recorder: Optional[Mp3Recorder] = None
    opens: int = 0
    closes: int = 0
    calibrate_s: float = 4.0
    fm_dc: float = 0.0  # Diskriminator-Mittel (rad/Sample) = Trägerablage für AFC
    if_power: float = 0.0  # mean(|bb|²) – FM-Trägerenergie im Kanal


def fm_demod(ch: RuntimeChannel, bb: np.ndarray) -> np.ndarray:
    """Kanal-IQ → FM-Demod (NFM/WFM) → float32-Audio."""
    if bb.size < 1:
        ch.if_power = 0.0
        return np.zeros(0, dtype=np.float32)

    bb64 = bb.astype(np.complex64, copy=False)
    # ZF-Leistung vor Demod: echter Träger hebt |IQ|² klar über Idle-Rauschen
    ch.if_power = float(np.mean(bb64.real * bb64.real + bb64.imag * bb64.imag))
    if ch.has_last:
        seq = np.empty(len(bb64) + 1, dtype=np.complex64)
        seq[0] = np.complex64(ch.last_iq)
        seq[1:] = bb64
    else:
        seq = bb64
        if len(seq) < 2:
            return np.zeros(0, dtype=np.float32)
    ch.last_iq = complex(bb64[-1])
    ch.has_last = True

    d = seq[1:] * np.conj(seq[:-1])
    audio = np.arctan2(d.imag, d.real).astype(np.float32, copy=False)
    ch.fm_dc = float(np.mean(audio))
    audio -= ch.fm_dc
    # WFM: etwas mehr Hub → leiser skalieren
    if ch.modulation == "wfm":
        audio *= 0.55
    return audio


class SoftAfc:
    """
    Digitale AFC: gemeinsame Quarzdrift aller Kanäle eines Sticks aus der
    FM-Trägerablage (Diskriminator-Mittel bei offenem Träger). Korrigiert
    nur die Kanal-ZF – der LO bleibt fest (FC0013 ruckelt sonst).
    """

    WINDOW_S = 4.0        # so viel Trägerzeit (je Kanal) mitteln, bevor nachgeführt wird
    MIN_INTERVAL_S = 10.0 # Drift ist langsam – nie öfter nachführen
    MIN_STEP_HZ = 150.0   # kleinere Ablagen ignorieren (stört FM nicht)
    MAX_STEP_HZ = 300.0   # je Schritt; Ausreißer/Rauschen können nicht weglaufen
    MAX_ERR_HZ = 4_000.0
    MAX_PPM = 80.0
    QUIET_RATIO = 0.75    # nur klar gequietschte Träger (level < idle*ratio)
    HOLD_S = 0.5          # nach Nachführung: Umschalt-Knacks nicht mitmessen

    def __init__(self, center_hz: float, ppm: float, audio_rate_hz: float):
        self.center = float(center_hz)
        self.ppm = float(ppm)
        self.fs = float(audio_rate_hz)
        self._acc: dict[str, list[float]] = {}  # relay_id → [sum_err*s, s]
        self._last_update = 0.0
        self._hold_until = 0.0

    def feed(self, relay_id: str, dc_rad: float, seconds: float, now: float) -> None:
        if now < self._hold_until or seconds <= 0:
            return
        err = float(dc_rad) * self.fs / (2.0 * math.pi)
        if abs(err) > self.MAX_ERR_HZ:
            return
        a = self._acc.setdefault(relay_id, [0.0, 0.0])
        a[0] += err * seconds
        a[1] += seconds

    def update(self, now: float) -> Optional[float]:
        """Neue Soft-PPM, wenn nachgeführt werden soll, sonst None."""
        if now - self._last_update < self.MIN_INTERVAL_S:
            return None
        ready = [s / t for s, t in self._acc.values() if t >= self.WINDOW_S]
        if not ready:
            return None
        self._acc.clear()
        self._last_update = now
        # Median über Kanäle: ein gestörter Kanal kippt das Ergebnis nicht
        err = float(np.median(ready))
        if abs(err) < self.MIN_STEP_HZ:
            return None
        step = max(-self.MAX_STEP_HZ, min(self.MAX_STEP_HZ, 0.8 * err))
        new = self.ppm + step / self.center * 1e6
        new = max(-self.MAX_PPM, min(self.MAX_PPM, new))
        if abs(new - self.ppm) < 0.05:
            return None
        self.ppm = new
        self._hold_until = now + self.HOLD_S
        return new

    def offset_hz(self, frequency_hz: float) -> float:
        return (float(frequency_hz) - self.center) + self.center * self.ppm * 1e-6


_AFC_STATE = HOME / "afc_state.json"


def _afc_load(rid: str, serial: str, base_ppm: int) -> Optional[float]:
    """
    Zuletzt gelernte Soft-PPM (gleicher Stick) – Neustart startet warm.
    Neuer PPM-Wert in der Config (Kalibrierung) verwirft den gelernten.
    """
    try:
        import json

        st = json.loads(_AFC_STATE.read_text(encoding="utf-8")).get(rid) or {}
        if str(st.get("serial") or "") != str(serial or ""):
            return None
        if int(st.get("base", 0)) != int(base_ppm):
            return None
        v = float(st.get("ppm"))
        return v if abs(v) <= SoftAfc.MAX_PPM else None
    except Exception:  # noqa: BLE001
        return None


def _afc_save(rid: str, serial: str, base_ppm: int, ppm: float) -> None:
    try:
        import json

        try:
            data = json.loads(_AFC_STATE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        data[rid] = {
            "serial": str(serial or ""),
            "base": int(base_ppm),
            "ppm": round(float(ppm), 2),
        }
        tmp = _AFC_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(_AFC_STATE)
    except Exception:  # noqa: BLE001
        pass


def ssb_demod(ch: RuntimeChannel, bb: np.ndarray) -> np.ndarray:
    """USB/LSB aus komplexem Basisband (Kanal bereits auf Träger zentriert)."""
    if bb.size < 1:
        ch.if_power = 0.0
        return np.zeros(0, dtype=np.float32)
    bb64 = bb.astype(np.complex64, copy=False)
    ch.if_power = float(np.mean(bb64.real * bb64.real + bb64.imag * bb64.imag))

    if ch.modulation == "lsb":
        bb64 = np.conj(bb64)
    audio = np.real(bb64).astype(np.float32, copy=False)
    # DC weg + starke Verstärkung (ZF-SSB-Pegel ist oft winzig)
    audio -= float(np.mean(audio))
    audio *= 150.0
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 1.0:
        audio *= 0.95 / peak
    return audio


def demodulate(ch: RuntimeChannel, bb: np.ndarray) -> np.ndarray:
    if ch.modulation in ("usb", "lsb"):
        return ssb_demod(ch, bb)
    return fm_demod(ch, bb)


# HF-Spektrum für den öffentlichen Player (Ausschnitte um die QRGs)
# Leicht halten: FFT/HTTPS konkurrieren sonst mit dem Live-Encoder → Ton stockt.
# Feinheit kommt vor allem aus der Browser-Interpolation (spectrum.js).
_SPEC_NFFT = 4096
_SPEC_BINS = 96
_SPEC_EVERY_S = 0.4  # Spec nicht gegen Live-Audio-Push konkurrieren lassen


def _resample_spectrum_bins(region: np.ndarray, out_bins: int) -> list[int]:
    """Region → feste Bin-Zahl: Downsample per Max, Upsample per Linear-Interp."""
    if out_bins <= 0:
        return []
    if region.size <= 0:
        return [0] * out_bins
    if region.size == out_bins:
        return [int(v) for v in region.tolist()]
    if region.size > out_bins:
        edges = np.linspace(0, region.size, out_bins + 1).astype(int)
        return [
            int(np.max(region[edges[k] : edges[k + 1]]))
            for k in range(out_bins)
        ]
    x_old = np.linspace(0.0, 1.0, region.size, dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, out_bins, dtype=np.float64)
    y = np.interp(x_new, x_old, region.astype(np.float64))
    return [int(v) for v in np.clip(y, 0, 255)]


def _spectrum_slices(
    iq: np.ndarray,
    channels: list[RuntimeChannel],
    sample_rate: float,
    *,
    nfft: int = _SPEC_NFFT,
    out_bins: int = _SPEC_BINS,
) -> list[dict]:
    """
    FFT über einen IQ-Block → je Kanal ein quantisierter Ausschnitt (0..255).
    Spanne je QRG ≈ 2 × bandwidth_hz, verdichtet/interpoliert auf out_bins.
    """
    if iq.size < 256 or sample_rate <= 0:
        return []
    n = min(nfft, int(2 ** int(math.floor(math.log2(max(256, iq.size))))))
    if n < 256:
        return []
    chunk = np.asarray(iq[-n:], dtype=np.complex64)
    win = np.hanning(n).astype(np.float32)
    spec = np.fft.fftshift(np.fft.fft(chunk * win))
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float64)
    # dB, robust gegen Nullen
    db = 10.0 * np.log10(np.maximum(power, 1e-20))
    # relative Skala: Perzentile → 0..255 (Rauschteppich sichtbar, Peaks nicht geklippt)
    floor = float(np.percentile(db, 15))
    ceil = float(np.percentile(db, 99.5))
    span = max(12.0, ceil - floor)
    scaled = np.clip((db - floor) / span * 255.0, 0, 255).astype(np.uint8)

    hz_per_bin = sample_rate / n
    out: list[dict] = []
    for ch in channels:
        half = max(ch.bandwidth_hz, 5_000.0)  # Spanne ≈ 2×BW
        f0 = ch.offset_hz - half
        f1 = ch.offset_hz + half
        i0 = int(round((f0 + sample_rate / 2) / hz_per_bin))
        i1 = int(round((f1 + sample_rate / 2) / hz_per_bin))
        i0 = max(0, min(n - 2, i0))
        i1 = max(i0 + 2, min(n, i1))
        region = scaled[i0:i1]
        bins = _resample_spectrum_bins(region, out_bins)
        out.append(
            {
                "relay": ch.relay_id,
                "freq": float(ch.frequency_hz),
                "bw": float(ch.bandwidth_hz),
                "bins": bins,
            }
        )
    return out


def _choose_fft_params(
    rate_hz: float, audio_hz: float, decim: int
) -> tuple[int, int, float]:
    """
    nfft (2er-Potenz), decim, ggf. angepasste sample_rate.

    nfft und overlap=nfft/8 müssen durch decim teilbar sein → nfft % (8*decim)==0.
    Ohne 2er-Potenz (z. B. nfft=5000 bei decim=125) ist die FFT auf dem Pi zu teuer.
    """
    audio = max(1.0, float(audio_hz))
    d = max(1, int(decim))
    rate = float(rate_hz)
    # 4096 bei ≥1 MS/s: auf dem Pi oft günstiger als 16k-FFTs
    if rate >= 1_000_000:
        target = 4096
    else:
        target = 8192

    def _pot_nfft(dec: int, tgt: int) -> Optional[int]:
        st = 8 * dec
        n = 1
        while n < max(tgt, st):
            n *= 2
        while n <= 65536:
            if n % st == 0:
                return n
            n *= 2
        return None

    nfft = _pot_nfft(d, target)
    if nfft is not None:
        return nfft, d, rate

    # Dezimierung auf nächste 2er-Potenz anheben → Rate = audio * decim
    d2 = 1 << max(1, (d - 1).bit_length())
    if d2 < d:
        d2 *= 2
    d2 = max(d2, 64)
    nfft = _pot_nfft(d2, target) or (d2 * 8)
    return int(nfft), int(d2), float(audio * d2)


# Idle-Pegel über USB-Reconnect behalten (sonst 4s Stummschaltung je Drop)
_SQUELCH_IDLE: dict[str, float] = {}
_SQUELCH_IF_IDLE: dict[str, float] = {}


def build_runtime_channels(
    cfg: AppConfig,
    relay_channels: list[RelayChannel],
    center: float,
    *,
    recording_enabled: bool = True,
    ppm: int = 0,
) -> list[RuntimeChannel]:
    audio_rate = int(cfg.audio_rate_hz)
    channels: list[RuntimeChannel] = []
    ppm_i = int(ppm or 0)

    for r in relay_channels:
        mod = normalize_modulation(r.modulation)
        bw = float(r.bandwidth_hz) if float(r.bandwidth_hz or 0) > 0 else default_bw_for_modulation(mod)
        is_ssb = mod in ("usb", "lsb")
        sq = r.squelch
        if is_ssb:
            # Power-Squelch: open_ratio muss > 1 sein (NFM-Defaults ~0.96 wären falsch)
            open_ratio = float(sq.get("open_ratio") or 0)
            if open_ratio < 1.05:
                open_ratio = 3.0
            close_ratio = float(sq.get("close_ratio") or 0)
            if close_ratio < 1.05 or close_ratio >= open_ratio:
                close_ratio = max(1.2, open_ratio * (2.0 / 3.0))
            sense = "power"
        else:
            open_ratio = float(sq.get("open_ratio", 0.96))
            close_ratio = float(sq.get("close_ratio", 0.985))
            sense = "quieting"
        use_carrier = bool(sq.get("use_carrier", True)) if not is_ssb else False
        try:
            carrier_ratio = float(sq.get("carrier_ratio") or 2.5)
        except (TypeError, ValueError):
            carrier_ratio = 2.5
        try:
            carrier_close = float(sq.get("carrier_close_ratio") or 1.6)
        except (TypeError, ValueError):
            carrier_close = 1.6
        carrier_ratio = max(1.2, carrier_ratio)
        carrier_close = max(1.05, min(carrier_close, carrier_ratio * 0.95))
        squelch = AudioSquelch(
            config=SquelchConfig(
                sense=sense,
                threshold=float(sq.get("threshold") or 0),
                open_ratio=open_ratio,
                close_ratio=close_ratio,
                hang_s=float(sq.get("hang_s", 5.0)),
                tail_s=float(sq.get("tail_s", 2.0)),
                prebuffer_s=float(sq.get("prebuffer_s", 0.5)),
                use_carrier=use_carrier,
                carrier_ratio=carrier_ratio,
                carrier_close_ratio=carrier_close,
            ),
            sample_rate=float(audio_rate),
        )
        if float(sq.get("threshold") or 0) <= 0:
            warm = float(_SQUELCH_IDLE.get(r.id) or 0.0)
            warm_if = float(_SQUELCH_IF_IDLE.get(r.id) or 0.0)
            if warm > 0.05:
                squelch.idle_level = warm
                if warm_if > 0:
                    squelch.idle_if_power = warm_if
                squelch.calibrating = False
            else:
                squelch.start_calibration()

        recorder = None
        # Ohne Speicherziel (FTP/USB/NAS) nur Live-Mithören – kein Mp3Recorder.
        if r.record and recording_enabled:
            try:
                split_min = float(cfg.audio.get("split_minutes", 5))
            except (TypeError, ValueError):
                split_min = 5.0
            try:
                nfm_scale = float(cfg.audio.get("nfm_audio_scale") or 6500)
            except (TypeError, ValueError):
                nfm_scale = 6500.0
            try:
                ssb_scale = float(cfg.audio.get("ssb_audio_scale") or 20000)
            except (TypeError, ValueError):
                ssb_scale = 20000.0
            recorder = Mp3Recorder(
                relay_id=r.id,
                relay_name=r.name,
                frequency_hz=r.frequency_hz,
                outdir=cfg.recordings_dir,
                sample_rate=audio_rate,
                bitrate_kbps=int(cfg.audio.get("mp3_bitrate_kbps", 32)),
                audio_scale=ssb_scale if is_ssb else nfm_scale,
                # Noise-Gate ist NFM-Quieting – bei SSB aus
                discard_noise_only=(
                    bool(cfg.audio.get("discard_noise_only", True)) and not is_ssb
                ),
                split_minutes=max(0.0, split_min),
            )

        filt = ChannelAudioFilter(audio_rate, r.filter)
        channels.append(
            RuntimeChannel(
                relay_id=r.id,
                name=r.name,
                frequency_hz=r.frequency_hz,
                offset_hz=soft_ppm_channel_offset_hz(r.frequency_hz, center, ppm_i),
                record=r.record,
                modulation=mod,
                bandwidth_hz=bw,
                squelch=squelch,
                audio_filter=filt,
                live_filter=ChannelAudioFilter(audio_rate, r.filter),
                recorder=recorder,
                calibrate_s=float(sq.get("calibrate_s", 4.0)),
            )
        )
    return channels


def _sanitize_idle_levels(
    rid: str,
    channels: list[RuntimeChannel],
    calibrated: dict[str, bool],
    log,
) -> None:
    """
    Kanäle eines Sticks haben ähnliches Idle-Rauschen.
    - Zu tief (Träger bei Kalibrierung) → Median hochsetzen
    - Zu hoch (Noise-Spikes haben Idle aufgeblasen) → Median kappen
      Schon etwa 12 % über dem Median reicht: open_ratio 0.92 und
      close_ratio 0.97 lassen das normale Rauschen sonst unter beiden
      Schwellen, die SQL bleibt offen.
    """
    cal = [
        c for c in channels
        if calibrated.get(c.relay_id)
        and not c.squelch.is_power_sense
        and c.squelch.config.threshold <= 0
        and c.squelch.idle_level > 0
    ]
    if len(cal) < 3:
        return
    med = float(np.median([c.squelch.idle_level for c in cal]))
    if med <= 0:
        return
    for c in cal:
        idle = float(c.squelch.idle_level)
        if idle < 0.6 * med:
            log.info(
                "[%s] %s: Auto-Squelch Idle zu niedrig "
                "(idle %.4f) → idle %.4f",
                rid,
                c.relay_id,
                idle,
                med,
            )
            c.squelch.idle_level = med
            _SQUELCH_IDLE[c.relay_id] = med
        elif idle > 1.12 * med:
            log.info(
                "[%s] %s: Auto-Squelch Idle aufgeblasen "
                "(idle %.4f) → idle %.4f",
                rid,
                c.relay_id,
                idle,
                med,
            )
            c.squelch.idle_level = med
            _SQUELCH_IDLE[c.relay_id] = med


def run_receiver_pipeline(
    *,
    rx: dict,
    cfg: AppConfig,
    relay_channels: list[RelayChannel],
    live: LiveHub,
    guard: SdGuard,
    stop: threading.Event,
    seconds: float,
    recording_enabled: bool = True,
    iq_progress: Optional[ProgressWatch] = None,
) -> None:
    """Ein Empfänger: IQ → Channelizer → Demod/Squelch/Rekorder."""
    log = get_logger("RECORDER")
    rid = str(rx.get("id") or "rx")
    if not relay_channels:
        log.info("Empfänger %s: keine Kanäle – übersprungen", rid)
        return

    center = cfg.center_freq_for(rx, relay_channels)
    rate = cfg.sample_rate_for(rx, relay_channels)
    audio_hz = float(cfg.audio_rate_hz)
    # Vor dem Öffnen auf FFT-freundliche Rate snappen (HackRF 2 MS/s → 2,048 MS/s)
    _decim0 = max(1, int(round(float(rate) / audio_hz)))
    _nfft0, _decim1, rate = _choose_fft_params(float(rate), audio_hz, _decim0)
    hw_off = float(rx.get("hardware_offset_hz") or 0.0)
    driver = str(rx.get("driver") or "rtl-sdr")

    for w in validate_center_with_offset(
        center,
        hw_off,
        rate,
        [c.frequency_hz for c in relay_channels],
        driver=driver,
    ):
        if "außerhalb" in w or "Hardwarefrequenz" in w:
            log.warning("[%s] %s", rid, w)
        else:
            log.info("[%s] %s", rid, w)

    ppm_i = int(rx.get("ppm") or 0)
    channels = build_runtime_channels(
        cfg,
        relay_channels,
        center,
        recording_enabled=recording_enabled,
        ppm=ppm_i,
    )
    afc_on = bool(rx.get("afc", True)) and any(
        ch.modulation in ("nfm", "wfm") for ch in channels
    )
    rx_serial = str(rx.get("serial") or "")
    afc_start = float(ppm_i)
    if afc_on:
        learned = _afc_load(rid, rx_serial, ppm_i)
        if learned is not None:
            afc_start = learned
            for ch in channels:
                ch.offset_hz = (ch.frequency_hz - center) + center * learned * 1e-6
    try:
        sdr = open_sdr_from_config(rx, center, rate)
    except Exception as exc:
        log.error("[%s] SDR konnte nicht geöffnet werden: %s", rid, exc)
        return

    actual_rate = float(sdr.sample_rate_hz) or rate
    reader_stop = threading.Event()
    iq_queue: Queue = Queue(maxsize=8)
    reader_error: list = []
    dropped = [0]

    decim = max(1, int(round(actual_rate / audio_hz)))
    nfft, decim, snap_rate = _choose_fft_params(actual_rate, audio_hz, decim)
    if abs(snap_rate - actual_rate) / max(actual_rate, 1.0) > 0.01:
        log.warning(
            "[%s] Gerät liefert %.0f kS/s, FFT braucht %.0f – Channelizer ggf. suboptimal",
            rid,
            actual_rate / 1e3,
            snap_rate / 1e3,
        )
    cutoffs = [
        cutoff_from_channel_bw(ch.bandwidth_hz, modulation=ch.modulation)
        for ch in channels
    ]
    offsets = [ch.offset_hz for ch in channels]
    # Bei ≥~2 MS/s (HackRF-Minimum) ist Mixer+FIR für wenige Kanäle oft leichter als FFT
    use_mixer = actual_rate >= 1_800_000 and len(channels) <= 4
    if use_mixer:
        log.info(
            "[%s] MixerBank %d Kanäle decim=%d @ %.0f kS/s",
            rid,
            len(channels),
            decim,
            actual_rate / 1e3,
        )
        channelizer = MixerBank(actual_rate, decim, offsets, cutoff_hz=cutoffs)
    else:
        log.info(
            "[%s] Channelizer decim=%d nfft=%d @ %.0f kS/s",
            rid,
            decim,
            nfft,
            actual_rate / 1e3,
        )
        channelizer = FftChannelizer(
            actual_rate,
            decim,
            offsets,
            cutoff_hz=cutoffs,
            nfft=nfft,
        )

    afc: Optional[SoftAfc] = None
    if afc_on:
        afc = SoftAfc(center, afc_start, actual_rate / decim)

    block_ms = float(rx.get("block_ms", 100))
    block_len = int(actual_rate * (block_ms / 1000.0))
    block_len = max(block_len, 8192)
    step = decim * 256 // math.gcd(decim, 256)
    block_len = max(step, (block_len // step) * step)

    def on_iq(iq: np.ndarray) -> None:
        try:
            iq_queue.put_nowait(iq)
        except Full:
            try:
                iq_queue.get_nowait()
            except Empty:
                pass
            dropped[0] += 1
            try:
                iq_queue.put_nowait(iq)
            except Full:
                pass

    def reader_loop() -> None:
        try:
            sdr.start_samples_async(on_iq, num_samples=block_len)
        except Exception as exc:  # noqa: BLE001
            if not reader_stop.is_set() and not stop.is_set():
                reader_error.append(exc)
        finally:
            reader_stop.set()

    hw_center = hardware_freq_hz(center, hw_off)
    ppm_corr_hz = float(center) * float(ppm_i) * 1e-6 if ppm_i else 0.0
    log.info(
        "[%s] %s | Empfang %.4f MHz | LO %.4f MHz | %.0f kS/s | %d Kanäle%s",
        rid,
        sdr.device_label,
        center / 1e6,
        hw_center / 1e6,
        actual_rate / 1e3,
        len(channels),
        (f" | Soft-PPM {ppm_i} (ZF {ppm_corr_hz:+.0f} Hz, LO fest)" if ppm_i else "")
        + (f" | AFC an (Start {afc_start:+.1f} PPM)" if afc is not None else ""),
    )
    for ch in channels:
        log.info(
            "[%s] Kanal %s %s %.4f MHz %s (ZF %+.1f kHz, BW %.1f kHz)",
            rid,
            ch.relay_id,
            ch.name,
            ch.frequency_hz / 1e6,
            ch.modulation.upper(),
            ch.offset_hz / 1e3,
            ch.bandwidth_hz / 1e3,
        )

    reader = threading.Thread(target=reader_loop, name=f"sdr-{rid}", daemon=True)
    reader.start()

    t0 = time.time()
    t_end = t0 + seconds if seconds > 0 else None
    next_report = t0 + 5.0
    next_spec = t0
    samples_total = 0
    # Warm-Start nach USB-Reconnect: Idle schon gesetzt → nicht 4s stumm kalibrieren
    calibrated = {ch.relay_id: (not ch.squelch.calibrating) for ch in channels}
    cal_checked = all(calibrated.values())
    last_idle_sanitize = 0.0
    if cal_checked:
        _sanitize_idle_levels(rid, channels, calibrated, log)
        last_idle_sanitize = time.time()
    guard_state = guard.status.state
    rx_label = str(rx.get("name") or rx.get("serial") or sdr.device_label or rid)

    # Spektrum-FFT auslagern: max. 1 ausstehender Auftrag, Demod bleibt flüssig
    spec_jobs: Queue = Queue(maxsize=1)

    def _spec_worker() -> None:
        while not reader_stop.is_set() and not stop.is_set():
            try:
                chunk = spec_jobs.get(timeout=0.4)
            except Empty:
                continue
            try:
                slices = _spectrum_slices(chunk, channels, actual_rate)
                if slices:
                    live.publish_spectrum(
                        rid,
                        label=rx_label,
                        center_hz=center,
                        sample_rate_hz=actual_rate,
                        channels=slices,
                    )
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(
        target=_spec_worker, name=f"spec-{rid}", daemon=True
    ).start()

    try:
        while not reader_stop.is_set() and not stop.is_set():
            if t_end is not None and time.time() >= t_end:
                break
            try:
                iq = iq_queue.get(timeout=1.0)
            except Empty:
                if reader_error:
                    raise reader_error[0]
                continue

            samples_total += len(iq)
            if iq_progress is not None:
                iq_progress.mark()
            now = time.time()

            # HF-Spektrum für alle Kanäle dieses Empfängers, sobald jemand Spektrum will
            if now >= next_spec and live.wants_spectrum():
                next_spec = now + _SPEC_EVERY_S
                try:
                    n = min(_SPEC_NFFT, int(iq.size))
                    if n >= 512:
                        # copy=True: Worker parallel zur Demod-Runde
                        spec_jobs.put_nowait(
                            np.array(iq[-n:], dtype=np.complex64, copy=True)
                        )
                except Full:
                    pass
            elif now >= next_spec:
                next_spec = now + _SPEC_EVERY_S

            gst = guard.check()
            if gst.state != guard_state:
                log.warning(
                    "[%s] SD-Wache: %s → %s (%s)",
                    rid,
                    guard_state,
                    gst.state,
                    gst.message,
                )
                guard_state = gst.state
                if not gst.recording_allowed:
                    for ch in channels:
                        if ch.recorder is not None and ch.recorder.active:
                            ch.recorder.finish()

            audios = [demodulate(c, bb) for c, bb in zip(channels, channelizer.process(iq))]

            for ch, audio in zip(channels, audios):
                if audio.size == 0:
                    continue

                gated, st, event = ch.squelch.process(
                    audio,
                    if_power=(
                        float(ch.if_power)
                        if ch.modulation in ("nfm", "wfm")
                        else None
                    ),
                )

                if (
                    afc is not None
                    and ch.modulation in ("nfm", "wfm")
                    and bool(getattr(st, "carrier", st.open))
                    and st.idle_level > 0
                    and st.level < st.idle_level * SoftAfc.QUIET_RATIO
                ):
                    afc.feed(ch.relay_id, ch.fm_dc, audio.size / afc.fs, now)

                if not calibrated[ch.relay_id] and ch.squelch.calibrating:
                    if (now - t0) >= ch.calibrate_s:
                        margin = float(ch.squelch.config.open_ratio)
                        thr = ch.squelch.finish_calibration(margin=margin)
                        calibrated[ch.relay_id] = True
                        if ch.squelch.idle_level > 0.05:
                            _SQUELCH_IDLE[ch.relay_id] = float(ch.squelch.idle_level)
                        if ch.squelch.idle_if_power > 0:
                            _SQUELCH_IF_IDLE[ch.relay_id] = float(
                                ch.squelch.idle_if_power
                            )
                        log.info(
                            "[%s] %s: Auto-Squelch thr=%.4f idle=%.4f if_idle=%.3g "
                            "carrier=%s×%.2f",
                            rid,
                            ch.relay_id,
                            thr,
                            ch.squelch.idle_level,
                            ch.squelch.idle_if_power,
                            ch.squelch.config.use_carrier,
                            ch.squelch.config.carrier_ratio,
                        )

                if event == "open":
                    ch.opens += 1
                    if not guard.recording_allowed:
                        log.warning(
                            "[%s] %s OPEN ignoriert (Speicherstopp)",
                            rid,
                            ch.relay_id,
                        )
                    else:
                        log.info(
                            "[%s] %s OPEN lvl=%.4f if=%.3g",
                            rid,
                            ch.relay_id,
                            st.level,
                            getattr(st, "if_power", 0.0),
                        )
                        if ch.recorder is not None:
                            pre = ch.squelch.take_prebuffer()
                            if ch.audio_filter is not None and pre.size:
                                pre = ch.audio_filter.process_float(pre)
                            ch.recorder.start(pre)
                elif event == "close":
                    ch.closes += 1
                    log.info(
                        "[%s] %s CLOSE lvl=%.4f if=%.3g",
                        rid,
                        ch.relay_id,
                        st.level,
                        getattr(st, "if_power", 0.0),
                    )
                    if ch.recorder is not None:
                        ch.recorder.finish()

                if (
                    ch.recorder is not None
                    and ch.recorder.active
                    and st.open
                    and gated.size
                    and guard.recording_allowed
                ):
                    to_rec = gated
                    if ch.audio_filter is not None:
                        to_rec = ch.audio_filter.process_float(to_rec)
                    ch.recorder.write(to_rec)

                listening = live.has_listeners(ch.relay_id)
                if listening:
                    live_f = audio
                    if ch.live_filter is not None:
                        live_f = ch.live_filter.process_float(audio)
                else:
                    live_f = audio[:0]
                live.publish(
                    ch.relay_id,
                    audio_open=live_f,
                    audio_force=live_f,
                    # Live-Mithören: sofort stumm wenn Träger weg (kein Hang/Tail wie Aufnahme)
                    open_=bool(getattr(st, "carrier", st.open)),
                    level=float(st.level),
                    threshold=float(st.threshold),
                    idle_level=float(st.idle_level),
                    recording=bool(ch.recorder and ch.recorder.active),
                )

            if not cal_checked and any(calibrated.values()) and not any(
                c.squelch.calibrating for c in channels
            ):
                cal_checked = True
                _sanitize_idle_levels(rid, channels, calibrated, log)
                last_idle_sanitize = now
            elif cal_checked and (now - last_idle_sanitize) >= 30.0:
                _sanitize_idle_levels(rid, channels, calibrated, log)
                last_idle_sanitize = now

            if afc is not None:
                new_ppm = afc.update(now)
                if new_ppm is not None:
                    for i, ch in enumerate(channels):
                        ch.offset_hz = afc.offset_hz(ch.frequency_hz)
                        channelizer.set_offset(i, ch.offset_hz)
                    _afc_save(rid, rx_serial, ppm_i, new_ppm)
                    log.info(
                        "[%s] AFC: Soft-PPM %.1f (ZF %+.0f Hz, LO fest)",
                        rid,
                        new_ppm,
                        center * new_ppm * 1e-6,
                    )

            if now >= next_report:
                elapsed = now - t0
                rf = samples_total / actual_rate if actual_rate else 0
                rt = rf / elapsed if elapsed > 0 else 0
                parts = []
                for ch in channels:
                    st = "OPEN" if ch.squelch.state.value == "open" else "CLOSE"
                    rec = "REC" if (ch.recorder and ch.recorder.active) else "---"
                    parts.append(f"{ch.relay_id}:{st}/{rec}")
                log.debug(
                    "[%s] %.1fs x%.2f drop=%s %s",
                    rid,
                    elapsed,
                    rt,
                    dropped[0],
                    "  ".join(parts),
                )
                next_report = now + 5.0
    except Exception:
        log.exception("[%s] Empfang abgebrochen", rid)
        raise
    finally:
        reader_stop.set()
        try:
            sdr.cancel_async()
        except Exception:
            pass
        for ch in channels:
            if ch.recorder is not None and ch.recorder.active:
                ch.recorder.finish()
            log.info("[%s] %s: opens=%s closes=%s", rid, ch.relay_id, ch.opens, ch.closes)
        try:
            sdr.close()
        except Exception:
            pass
        log.info("[%s] Empfang beendet", rid)


def main() -> int:
    p = argparse.ArgumentParser(description="Multi-Kanal Relais-Aufzeichnung")
    p.add_argument("--config", type=str, default=None, help="Pfad zur config.json")
    p.add_argument("--seconds", type=float, default=0, help="Laufzeit (0 = endlos)")
    args = p.parse_args()

    cfg = load_config(Path(args.config) if args.config else None)
    configure_logging("RECORDER", cfg.raw)
    log = get_logger("RECORDER")

    stop = threading.Event()

    def _request_stop(signum: int, _frame) -> None:
        log.info("Signal %s – fahre Empfang herunter", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)

    def _idle_until_stop(reason: str) -> int:
        """Dienst aktiv halten (Type=notify + Watchdog), ohne Empfang."""
        log.warning("%s", reason)
        sd_ready()
        wd_every = watchdog_interval_s() or 25.0
        while not stop.wait(wd_every):
            sd_watchdog()
        sd_stopping()
        return 0

    enabled = cfg.enabled_relays
    if not enabled:
        # Nicht mit exit 1 beenden: sonst systemd „failed“ + Start-Limit nach SDR-Setup
        # auf Frischinstallationen ohne aktives Relais.
        return _idle_until_stop(
            "Keine aktivierten Relais – Empfang pausiert. "
            "Unter Relais mindestens eines aktivieren, dann Dienst neu starten."
        )

    storage = get_storage(cfg.raw)
    recording_enabled = any_target_enabled(storage)
    if recording_enabled:
        log.info("Speicherziele: %s", ", ".join(enabled_targets(storage)))
    else:
        log.info(
            "Kein Speicherziel aktiv (FTP/USB/NAS) – Nur Live-Mithören "
            "(Web/Display); Aufnahmen werden verworfen."
        )

    for w in cfg.validate_bandwidth():
        log.warning("%s", w)

    receivers = cfg.enabled_receivers
    if not receivers:
        return _idle_until_stop(
            "Keine Empfänger konfiguriert – Empfang pausiert. "
            "Unter SDR einen Empfänger hinzufügen, dann Dienst neu starten."
        )

    if recording_enabled:
        cfg.recordings_dir.mkdir(parents=True, exist_ok=True)

    live = LiveHub(
        sample_rate=int(cfg.audio_rate_hz),
        host="127.0.0.1",
        port=int(cfg.raw.get("live", {}).get("port", 8090)),
        audio_scale=float(
            (cfg.raw.get("live") or {}).get("audio_scale")
            or (cfg.audio or {}).get("nfm_audio_scale")
            or 6500
        ),
        status_path=HOME / "live_status.json",
    )
    for ch in cfg.channels:
        rid = cfg.resolve_receiver_id(ch)
        rx = cfg.receiver_by_id(rid) or {}
        chs = cfg.channels_for_receiver(rid)
        center = cfg.center_freq_for(rx or cfg.sdr, chs) if chs else float(ch.frequency_hz)
        rate = cfg.sample_rate_for(rx or cfg.sdr, chs) if chs else 0.0
        label = str((rx or {}).get("name") or (rx or {}).get("serial") or rid)
        live.register_channel(
            ch.id,
            ch.name,
            ch.frequency_hz,
            receiver_id=rid,
            receiver_label=label,
            bandwidth_hz=float(ch.bandwidth_hz or 12_500),
            offset_hz=float(ch.frequency_hz) - float(center),
            center_hz=float(center),
            sample_rate_hz=float(rate),
        )
    from fmnet_config import fmnet_live_relays

    for r in fmnet_live_relays(cfg.raw or {}):
        live.register_channel(
            r.id,
            r.name,
            float(r.frequency_hz),
            bandwidth_hz=12_500.0,
            sample_rate_hz=16_000.0,
        )
    live.start()

    guard = SdGuard(cfg.recordings_dir, cfg.raw)
    log.info(
        "Empfang startet: %d Empfänger, %d Relais · %s%s",
        len(receivers),
        len(enabled),
        guard.status.message,
        "" if recording_enabled else " · Nur Live",
    )

    pipelines: list[threading.Thread] = []
    errors: list[BaseException] = []
    iq_progress = ProgressWatch()
    # Kein IQ trotz laufender Pipeline → USB/Soapy hängt; Exit → systemd neu
    iq_stall_s = float((cfg.raw.get("sdr") or {}).get("iq_stall_s") or 120.0)
    iq_stall_s = max(30.0, iq_stall_s)
    stalled = False

    def _run_one(rx: dict) -> None:
        rid = str(rx.get("id") or "")
        chs = cfg.channels_for_receiver(rid)
        backoff = 2.0
        while not stop.is_set():
            try:
                run_receiver_pipeline(
                    rx=rx,
                    cfg=cfg,
                    relay_channels=chs,
                    live=live,
                    guard=guard,
                    stop=stop,
                    seconds=float(args.seconds or 0),
                    recording_enabled=recording_enabled,
                    iq_progress=iq_progress,
                )
                return
            except BaseException as exc:  # noqa: BLE001
                msg = str(exc).lower()
                usb_blip = any(
                    s in msg
                    for s in (
                        "libusb",
                        "not_found",
                        "no device",
                        "usb",
                        "busy",
                        "pipe",
                        "overflow",
                    )
                )
                if usb_blip and not stop.is_set():
                    log.error(
                        "[%s] USB/SDR-Fehler – Pipeline neu in %.0fs: %s",
                        rid,
                        backoff,
                        exc,
                    )
                    # Kurz warten bis Stick wieder da (Disconnect/Reconnect)
                    t_end = time.time() + backoff
                    while time.time() < t_end and not stop.is_set():
                        time.sleep(0.2)
                    backoff = min(20.0, backoff * 1.5)
                    continue
                errors.append(exc)
                stop.set()
                return

    for rx in receivers:
        rid = str(rx.get("id") or "")
        chs = cfg.channels_for_receiver(rid)
        if not chs:
            log.info("Empfänger %s ohne zugewiesene Kanäle – startet nicht", rid)
            continue
        t = threading.Thread(target=_run_one, args=(rx,), name=f"pipeline-{rid}", daemon=True)
        pipelines.append(t)
        t.start()

    if not pipelines:
        log.error("Kein Empfänger mit Kanälen – nichts zu starten.")
        try:
            live.stop()
        except Exception:
            pass
        return 1

    sd_ready()
    wd_every = watchdog_interval_s()
    next_watchdog = time.time()
    try:
        while any(t.is_alive() for t in pipelines) and not stop.is_set():
            time.sleep(0.5)
            idle = iq_progress.idle_s()
            if idle > iq_stall_s:
                log.error(
                    "Empfang stockt: kein IQ seit %.0fs (Limit %.0fs) – Neustart",
                    idle,
                    iq_stall_s,
                )
                try:
                    from notify_telegram import alert_restart

                    alert_restart(
                        "multi-rx",
                        f"Kein IQ seit {idle:.0f}s (Limit {iq_stall_s:.0f}s).",
                    )
                except Exception:
                    pass
                stalled = True
                stop.set()
                break
            if wd_every and time.time() >= next_watchdog:
                sd_watchdog()
                next_watchdog = time.time() + wd_every
            guard.check()
    finally:
        stop.set()
        sd_stopping()
        for t in pipelines:
            t.join(timeout=15)
        wait_for_pending()
        try:
            live.stop()
        except Exception:
            pass
        log.info("Empfang beendet")

    if stalled:
        return 1
    if errors:
        for exc in errors:
            log.error("Pipeline-Fehler: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
