#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-Kanal NFM-Empfänger / Rekorder (1 SDR, N Relais aus config.json).

- Beliebig viele aktivierte Relais (Begrenzung: Bandbreite + CPU)
- Pro Kanal: Filter, Squelch, optional MP3 + Waveform
- Mittenfrequenz automatisch oder manuell aus Config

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
from config_loader import AppConfig, load_config  # noqa: E402
from iq_channel import FftChannelizer, bytes_to_iq, cutoff_from_channel_bw  # noqa: E402
from live_hub import LiveHub  # noqa: E402
from mp3_recorder import Mp3Recorder, wait_for_pending  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from sd_notify import watchdog as sd_watchdog  # noqa: E402
from sd_notify import watchdog_interval_s  # noqa: E402
from sdr_device import (  # noqa: E402
    hardware_freq_hz,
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
    last_iq: complex = 0j
    has_last: bool = False
    squelch: AudioSquelch = field(default_factory=AudioSquelch)
    audio_filter: Optional[ChannelAudioFilter] = None
    live_filter: Optional[ChannelAudioFilter] = None
    recorder: Optional[Mp3Recorder] = None
    opens: int = 0
    closes: int = 0
    calibrate_s: float = 4.0


def fm_demod(ch: RuntimeChannel, bb: np.ndarray) -> np.ndarray:
    """Kanal-IQ auf Audiorate (aus dem FftChannelizer) → NFM-Demod → float32-Audio."""
    if bb.size < 1:
        return np.zeros(0, dtype=np.float32)

    bb64 = bb.astype(np.complex64, copy=False)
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
    audio -= float(np.mean(audio))
    return audio


def build_runtime_channels(cfg: AppConfig) -> list[RuntimeChannel]:
    center = cfg.center_freq_hz()
    audio_rate = int(cfg.audio_rate_hz)
    channels: list[RuntimeChannel] = []

    for r in cfg.channels:
        sq = r.squelch
        squelch = AudioSquelch(
            config=SquelchConfig(
                threshold=float(sq.get("threshold") or 0),
                open_ratio=float(sq.get("open_ratio", 0.96)),
                close_ratio=float(sq.get("close_ratio", 0.985)),
                hang_s=float(sq.get("hang_s", 5.0)),
                tail_s=float(sq.get("tail_s", 2.0)),
                prebuffer_s=float(sq.get("prebuffer_s", 0.5)),
            ),
            sample_rate=float(audio_rate),
        )
        if float(sq.get("threshold") or 0) <= 0:
            squelch.start_calibration()

        recorder = None
        if r.record:
            recorder = Mp3Recorder(
                relay_id=r.id,
                relay_name=r.name,
                frequency_hz=r.frequency_hz,
                outdir=cfg.recordings_dir,
                sample_rate=audio_rate,
                bitrate_kbps=int(cfg.audio.get("mp3_bitrate_kbps", 32)),
                audio_scale=9.0e3,
                discard_noise_only=bool(cfg.audio.get("discard_noise_only", True)),
            )

        filt = ChannelAudioFilter(audio_rate, r.filter)
        channels.append(
            RuntimeChannel(
                relay_id=r.id,
                name=r.name,
                frequency_hz=r.frequency_hz,
                offset_hz=r.frequency_hz - center,
                record=r.record,
                squelch=squelch,
                audio_filter=filt,
                live_filter=ChannelAudioFilter(audio_rate, r.filter),
                recorder=recorder,
                calibrate_s=float(sq.get("calibrate_s", 4.0)),
            )
        )
    return channels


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

    enabled = cfg.enabled_relays
    if not enabled:
        log.error("Keine aktivierten Relais in der Config.")
        return 1

    storage = get_storage(cfg.raw)
    if not any_target_enabled(storage):
        log.error(
            "Kein Speicherziel aktiv (FTP/USB/NAS) – Empfang startet nicht. "
            "Unter Speicher mindestens ein Ziel einschalten."
        )
        return 1
    log.info("Speicherziele: %s", ", ".join(enabled_targets(storage)))

    center = cfg.center_freq_hz()  # Amateurfunk-Mitte (Anzeige)
    hw_off = float(cfg.sdr.get("hardware_offset_hz") or 0.0)
    for w in cfg.validate_bandwidth():
        log.warning("%s", w)
    for w in validate_center_with_offset(
        center,
        hw_off,
        cfg.sample_rate_hz,
        [r.frequency_hz for r in cfg.channels],
    ):
        if "außerhalb" in w or "Hardwarefrequenz" in w:
            log.warning("%s", w)
        else:
            log.info("%s", w)

    channels = build_runtime_channels(cfg)
    cfg.recordings_dir.mkdir(parents=True, exist_ok=True)

    live = LiveHub(
        sample_rate=int(cfg.audio_rate_hz),
        host="127.0.0.1",
        port=int(cfg.raw.get("live", {}).get("port", 8090)),
        audio_scale=float(cfg.raw.get("live", {}).get("audio_scale", 9.0e3)),
        status_path=Path.home() / "websdr" / "live_status.json",
    )
    for ch in channels:
        live.register_channel(ch.relay_id, ch.name, ch.frequency_hz)
    live.start()

    hw_center = hardware_freq_hz(center, hw_off)
    log.info(
        "SDR %s | Empfang-Mitte %.4f MHz | Hardware-LO %.4f MHz | "
        "%.0f kS/s | Gain %.1f | PPM %s | Offset %+.0f Hz",
        cfg.sdr.get("driver", "rtl-sdr"),
        center / 1e6,
        hw_center / 1e6,
        cfg.sample_rate_hz / 1e3,
        cfg.gain_db,
        cfg.ppm,
        hw_off,
    )
    ch_bw = float(cfg.sdr.get("channel_bw_hz", 12500))
    for ch in channels:
        log.info(
            "Kanal %s %s %.4f MHz (ZF %+.1f kHz) record=%s",
            ch.relay_id,
            ch.name,
            ch.frequency_hz / 1e6,
            ch.offset_hz / 1e3,
            ch.record,
        )

    try:
        sdr = open_sdr_from_config(cfg.sdr, center, cfg.sample_rate_hz)
    except Exception as exc:
        log.error("SDR konnte nicht geöffnet werden: %s", exc)
        try:
            live.stop()
        except Exception:
            pass
        return 1

    reader_stop = threading.Event()
    raw_queue: Queue = Queue(maxsize=8)
    reader_error: list = []
    dropped = [0]

    # ZF-Offsets relativ zur Amateurfunk-Mitte (nicht zur Hardware-LO)
    decim = max(1, int(round(cfg.sample_rate_hz / cfg.audio_rate_hz)))
    # Bei ≥1 MS/s reicht 4096: weniger FFT-Last, Decim muss aufgehen
    nfft = 4096 if cfg.sample_rate_hz >= 1_000_000 else 8192
    while nfft % decim or (nfft // 8) % decim:
        nfft *= 2
        if nfft > 16384:
            nfft = 8192
            break
    channelizer = FftChannelizer(
        cfg.sample_rate_hz,
        decim,
        [ch.offset_hz for ch in channels],
        cutoff_hz=cutoff_from_channel_bw(ch_bw),
        nfft=nfft,
    )
    log.info("Channelizer FFT=%d Decim=%d (%.0f kS/s → %d Hz)", nfft, decim, cfg.sample_rate_hz / 1e3, int(cfg.audio_rate_hz))

    block_ms = float(cfg.sdr.get("block_ms", 100))
    block_len = int(cfg.sample_rate_hz * (block_ms / 1000.0))
    block_len = max(block_len, 8192)
    # librtlsdr: Pufferlänge in Bytes Vielfaches von 512 → Samples Vielfaches von 256
    step = decim * 256 // math.gcd(decim, 256)
    block_len = max(step, (block_len // step) * step)

    def on_bytes(values, _ctx) -> None:
        # Puffer wird von librtlsdr wiederverwendet → kopieren
        data = bytes(values)
        try:
            raw_queue.put_nowait(data)
        except Full:
            try:
                raw_queue.get_nowait()
            except Empty:
                pass
            dropped[0] += 1
            try:
                raw_queue.put_nowait(data)
            except Full:
                pass

    def reader_loop() -> None:
        try:
            sdr.start_async(on_bytes, num_bytes=block_len * 2)
        except Exception as exc:  # noqa: BLE001
            if not reader_stop.is_set():
                reader_error.append(exc)
        finally:
            reader_stop.set()

    try:
        t0 = time.time()
        t_end = t0 + args.seconds if args.seconds > 0 else None
        next_report = t0 + 1.0
        next_watchdog = t0
        wd_every = watchdog_interval_s()
        samples_total = 0
        calibrated = {ch.relay_id: False for ch in channels}

        reader = threading.Thread(target=reader_loop, name="sdr-reader", daemon=True)
        reader.start()
        sd_ready()
        guard = SdGuard(cfg.recordings_dir, cfg.raw)
        guard_state = guard.status.state
        log.info(
            "Empfang läuft (%s, Mitte %.4f MHz, LO %.4f MHz, %.0f kS/s, %d Kanäle) · %s",
            sdr.device_label,
            sdr.receive_center_hz / 1e6,
            sdr.center_freq_hz / 1e6,
            cfg.sample_rate_hz / 1e3,
            len(channels),
            guard.status.message,
        )

        while not reader_stop.is_set() and not stop.is_set():
            if t_end is not None and time.time() >= t_end:
                break
            try:
                iq = bytes_to_iq(raw_queue.get(timeout=1.0))
            except Empty:
                if reader_error:
                    raise reader_error[0]
                if wd_every and time.time() >= next_watchdog:
                    sd_watchdog()
                    next_watchdog = time.time() + wd_every
                # Speicher auch in Pausenzeiten prüfen
                gst = guard.check()
                if gst.state != guard_state:
                    log.warning("SD-Wache: %s → %s (%s)", guard_state, gst.state, gst.message)
                    guard_state = gst.state
                    if not gst.recording_allowed:
                        for ch in channels:
                            if ch.recorder is not None and ch.recorder.active:
                                log.warning("%s: Aufnahme wegen Speicherstopp beendet", ch.relay_id)
                                ch.recorder.finish()
                continue

            samples_total += len(iq)
            now = time.time()
            if wd_every and now >= next_watchdog:
                sd_watchdog()
                next_watchdog = now + wd_every

            gst = guard.check()
            if gst.state != guard_state:
                log.warning("SD-Wache: %s → %s (%s)", guard_state, gst.state, gst.message)
                guard_state = gst.state
                if not gst.recording_allowed:
                    for ch in channels:
                        if ch.recorder is not None and ch.recorder.active:
                            log.warning("%s: Aufnahme wegen Speicherstopp beendet", ch.relay_id)
                            ch.recorder.finish()

            audios = [fm_demod(c, bb) for c, bb in zip(channels, channelizer.process(iq))]

            for ch, audio in zip(channels, audios):
                if audio.size == 0:
                    continue

                gated, st, event = ch.squelch.process(audio)

                if not calibrated[ch.relay_id] and ch.squelch.calibrating:
                    if (now - t0) >= ch.calibrate_s:
                        thr = ch.squelch.finish_calibration(
                            margin=float(ch.squelch.config.open_ratio)
                        )
                        calibrated[ch.relay_id] = True
                        log.info(
                            "%s: Auto-Squelch thr=%.4f idle=%.4f",
                            ch.relay_id,
                            thr,
                            ch.squelch.idle_level,
                        )

                if event == "open":
                    ch.opens += 1
                    if not guard.recording_allowed:
                        log.warning(
                            "%s OPEN ignoriert (Speicherstopp, %.1f GB frei)",
                            ch.relay_id,
                            guard.status.free_gb,
                        )
                    else:
                        log.info("%s OPEN lvl=%.4f", ch.relay_id, st.level)
                        if ch.recorder is not None:
                            pre = ch.squelch.take_prebuffer()
                            if ch.audio_filter is not None and pre.size:
                                pre = ch.audio_filter.process_float(pre)
                            ch.recorder.start(pre)
                elif event == "close":
                    ch.closes += 1
                    log.info("%s CLOSE lvl=%.4f", ch.relay_id, st.level)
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

                # Live: Filter/PCM nur bei Hörern – sonst nur Status (spart CPU)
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
                    open_=bool(st.open),
                    level=float(st.level),
                    threshold=float(st.threshold),
                    idle_level=float(st.idle_level),
                )

            if now >= next_report:
                elapsed = now - t0
                rf = samples_total / cfg.sample_rate_hz
                rt = rf / elapsed if elapsed > 0 else 0
                parts = []
                for ch in channels:
                    st = "OPEN" if ch.squelch.state.value == "open" else "CLOSE"
                    rec = "REC" if (ch.recorder and ch.recorder.active) else "---"
                    parts.append(f"{ch.relay_id}:{st}/{rec}")
                log.debug(
                    "%.1fs x%.2f verworfen=%s q=%s %s",
                    elapsed,
                    rt,
                    dropped[0],
                    raw_queue.qsize(),
                    "  ".join(parts),
                )
                next_report = now + 5.0

    except Exception:
        log.exception("Empfang abgebrochen durch Fehler")
        raise
    finally:
        sd_stopping()
        reader_stop.set()
        stop.set()
        try:
            sdr.cancel_async()
        except Exception:
            pass
        for ch in channels:
            if ch.recorder is not None and ch.recorder.active:
                ch.recorder.finish()
        wait_for_pending()
        try:
            live.stop()
        except Exception:
            pass
        try:
            sdr.close()
        except Exception:
            pass
        log.info("Empfang beendet")

    for ch in channels:
        log.info("%s: opens=%s closes=%s", ch.relay_id, ch.opens, ch.closes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
