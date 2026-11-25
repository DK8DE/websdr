#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dual-NFM-Empfänger für einen RTL-SDR (DX Patrol).

Ein gemeinsamer IQ-Strom, zwei unabhängige NFM-Kanäle (Frequenzversatz
relativ zur Mittenfrequenz). Prototyp für Phase 1 – Empfang.

Aufrufbeispiel:
  python3 dual_nfm_rx.py --seconds 20
  python3 dual_nfm_rx.py --seconds 30 --write-audio
"""

from __future__ import annotations

import argparse
import array
import math
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Full, Queue

import numpy as np

try:
    from rtlsdr import RtlSdr
except ImportError:
    print("pyrtlsdr fehlt. Installieren: pip3 install --user pyrtlsdr", file=sys.stderr)
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_squelch import AudioSquelch, SquelchConfig  # noqa: E402


# ---------------------------------------------------------------------------
# Standard-Relais (vorläufig, siehe PROJEKT.md)
# ---------------------------------------------------------------------------
DEFAULT_CENTER_HZ = 145_662_500.0
# 256 kS/s reicht für ±37,5 kHz Offset und entlastet den Pi spürbar
DEFAULT_SAMPLE_RATE = 256_000.0
DEFAULT_GAIN = 40.2
DEFAULT_AUDIO_RATE = 16_000.0

DEFAULT_CHANNELS = (
    {"id": "heidelberg", "name": "Heidelberg", "freq_hz": 145_625_000.0},
    {"id": "kalmit", "name": "Kalmit", "freq_hz": 145_700_000.0},
)


@dataclass
class ChannelState:
    """Laufender Zustand eines Empfangskanals."""

    id: str
    name: str
    freq_hz: float
    offset_hz: float
    # Restphase für kontinuierliches Mischen über Blockgrenzen
    mix_phase: float = 0.0
    # Letztes IQ-Sample für FM-Differenz über Blockgrenzen
    last_iq: complex = 0j
    has_last: bool = False
    # Einfacher IIR-Rauschschätzer (Audio-Leistung)
    audio_power_ema: float = 0.0
    blocks: int = 0
    # Optionale Audio-Ausgabe (int16)
    audio_out: array.array = field(default_factory=lambda: array.array("h"))
    squelch: AudioSquelch = field(default_factory=AudioSquelch)
    opens: int = 0
    closes: int = 0


def process_channel(
    ch: ChannelState,
    iq: np.ndarray,
    sample_rate: float,
    audio_rate: float,
    write_audio: bool,
) -> tuple[float, bool]:
    """
    Einen IQ-Block auf einen Kanal mischen, boxcar-dezimieren, NFM demodulieren,
    Audio-Squelch anwenden.

    Rückgabe: (RMS des Demod-Audios, squelch_open).
    """
    n = len(iq)
    decim = int(round(sample_rate / audio_rate))
    if decim < 1:
        decim = 1

    # Mischer: Frequenzversatz → Basisband (phasenkohärent über Blöcke)
    dphi = -2.0 * math.pi * ch.offset_hz / sample_rate
    ang = (ch.mix_phase + dphi * np.arange(n, dtype=np.float32)).astype(np.float32)
    ch.mix_phase = (ch.mix_phase + dphi * n) % (2.0 * math.pi)
    mixed = iq * (np.cos(ang) + 1j * np.sin(ang))

    # Schnelle Boxcar-Dezimierung (Mittelung) statt langer FIR
    usable = (len(mixed) // decim) * decim
    if usable < decim:
        return 0.0, False
    bb = mixed[:usable].reshape(-1, decim).mean(axis=1)

    # NFM: Phasenunterschied aufeinanderfolgender Samples
    if ch.has_last:
        seq = np.empty(len(bb) + 1, dtype=np.complex128)
        seq[0] = ch.last_iq
        seq[1:] = bb
    else:
        seq = bb
        if len(seq) < 2:
            return 0.0, False
    ch.last_iq = complex(bb[-1])
    ch.has_last = True

    prod = seq[1:] * np.conj(seq[:-1])
    audio = np.angle(prod).astype(np.float64)
    audio -= np.mean(audio)

    rms = float(np.sqrt(np.mean(audio * audio))) if len(audio) else 0.0
    power = rms * rms
    alpha = 0.2
    ch.audio_power_ema = (1 - alpha) * ch.audio_power_ema + alpha * power
    ch.blocks += 1

    gated, st, event = ch.squelch.process(audio)
    if event == "open":
        ch.opens += 1
        # Vorlauf für spätere Recorder-Anbindung bereithalten
        _ = ch.squelch.take_prebuffer()
    elif event == "close":
        ch.closes += 1

    if write_audio and len(gated) and st.open:
        scaled = np.clip(gated * 1.5e4, -32767, 32767).astype(np.int16)
        ch.audio_out.frombytes(scaled.tobytes())

    return rms, st.open


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Dual-NFM RTL-SDR Empfänger (Prototyp)")
    p.add_argument("--center", type=float, default=DEFAULT_CENTER_HZ, help="Mittenfrequenz Hz")
    p.add_argument("--rate", type=float, default=DEFAULT_SAMPLE_RATE, help="SDR-Abtastrate Hz")
    p.add_argument("--audio-rate", type=float, default=DEFAULT_AUDIO_RATE, help="Audio-Abtastrate Hz")
    p.add_argument("--gain", type=float, default=DEFAULT_GAIN, help="Tuner-Gain dB")
    p.add_argument(
        "--ppm",
        type=int,
        default=26,
        help="Frequenzkorrektur ppm (Kristallfehler DX Patrol)",
    )
    p.add_argument("--seconds", type=float, default=15.0, help="Laufzeit Sekunden")
    p.add_argument("--block-ms", type=float, default=100.0, help="Blocklänge Millisekunden")
    p.add_argument("--write-audio", action="store_true", help="Roh-Audio (s16) speichern")
    p.add_argument("--outdir", type=str, default=str(Path.home() / "websdr" / "tests"))
    p.add_argument(
        "--squelch",
        type=float,
        default=0.0,
        help="Squelch-Schwellwert (0 = Auto nach Kalibrierphase)",
    )
    p.add_argument("--hang", type=float, default=4.0, help="Squelch-Haltezeit s")
    p.add_argument("--tail", type=float, default=2.0, help="Squelch-Nachlauf s")
    p.add_argument("--calibrate-s", type=float, default=4.0, help="Auto-Squelch Kalibrierzeit")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    decim = int(round(args.rate / args.audio_rate))

    channels = []
    for spec in DEFAULT_CHANNELS:
        offset = spec["freq_hz"] - args.center
        sq = AudioSquelch(
            config=SquelchConfig(
                threshold=float(args.squelch),
                hang_s=float(args.hang),
                tail_s=float(args.tail),
                prebuffer_s=0.5,
            ),
            sample_rate=float(args.audio_rate),
        )
        if args.squelch <= 0:
            sq.start_calibration()
        channels.append(
            ChannelState(
                id=spec["id"],
                name=spec["name"],
                freq_hz=spec["freq_hz"],
                offset_hz=offset,
                squelch=sq,
            )
        )

    print("=== Dual-NFM Empfänger ===")
    print(
        f"Mitte: {args.center/1e6:.4f} MHz | Rate: {args.rate/1e3:.0f} kS/s | "
        f"Gain: {args.gain} dB | PPM: {args.ppm}"
    )
    print(f"Audio: {args.audio_rate:.0f} Hz (Dezimierung {decim}:1)")
    for ch in channels:
        print(
            f"  Kanal {ch.name}: {ch.freq_hz/1e6:.4f} MHz  "
            f"(Offset {ch.offset_hz/1e3:+.1f} kHz)"
        )
    print()

    sdr = RtlSdr()
    reader_stop = threading.Event()
    iq_queue: Queue = Queue(maxsize=4)
    reader_error: list = []

    def reader_loop() -> None:
        """Liest SDR parallel zur DSP, damit USB-Zeit und CPU überlappen."""
        try:
            while not reader_stop.is_set():
                samples = sdr.read_samples(block_len)
                iq = np.asarray(samples, dtype=np.complex64)
                while not reader_stop.is_set():
                    try:
                        iq_queue.put(iq, timeout=0.2)
                        break
                    except Full:
                        # DSP zu langsam – ältesten Block verwerfen
                        try:
                            iq_queue.get_nowait()
                        except Empty:
                            pass
        except Exception as exc:  # noqa: BLE001 – an Main melden
            reader_error.append(exc)
            reader_stop.set()

    try:
        sdr.sample_rate = args.rate
        sdr.center_freq = args.center
        sdr.gain = args.gain
        # PPM-Korrektur gegen Kristallfehler (wichtig für NFM)
        try:
            sdr.freq_correction = args.ppm
        except Exception as exc:  # ältere pyrtlsdr-Versionen
            print(f"Hinweis: freq_correction nicht gesetzt ({exc})")

        block_len = int(args.rate * (args.block_ms / 1000.0))
        block_len = max(block_len, 8192)
        block_len = (block_len // decim) * decim

        t_end = time.time() + args.seconds
        t0 = time.time()
        report_every = 1.0
        next_report = t0 + report_every
        rms_acc = {ch.id: [] for ch in channels}
        samples_total = 0

        reader = threading.Thread(target=reader_loop, name="sdr-reader", daemon=True)
        reader.start()

        print("Empfang läuft … (Strg+C zum Abbrechen)")
        calibrated = args.squelch > 0
        while time.time() < t_end and not reader_stop.is_set():
            try:
                iq = iq_queue.get(timeout=1.0)
            except Empty:
                if reader_error:
                    raise reader_error[0]
                continue

            samples_total += len(iq)
            qsize = iq_queue.qsize()

            open_flags = {}
            for ch in channels:
                rms, is_open = process_channel(
                    ch, iq, args.rate, args.audio_rate, args.write_audio
                )
                rms_acc[ch.id].append(rms)
                open_flags[ch.id] = is_open

            now = time.time()
            if not calibrated and (now - t0) >= args.calibrate_s:
                for ch in channels:
                    if ch.squelch.calibrating:
                        thr = ch.squelch.finish_calibration(margin=0.82)
                        print(f"[squelch] {ch.name}: Auto-Schwellwert {thr:.5f}")
                calibrated = True

            if now >= next_report:
                parts = []
                for ch in channels:
                    recent = rms_acc[ch.id][
                        -max(1, int(report_every / (args.block_ms / 1000.0))) :
                    ]
                    avg = sum(recent) / len(recent) if recent else 0.0
                    db = 20 * math.log10(avg + 1e-12)
                    sql = "OPEN" if open_flags.get(ch.id) else "CLOSE"
                    lvl = ch.squelch.level_ema
                    thr = ch.squelch.config.threshold
                    parts.append(
                        f"{ch.name}:{sql} lvl={lvl:.4f}/{thr:.4f} aud={db:5.1f}dB"
                    )
                elapsed = now - t0
                rf_sec = samples_total / args.rate
                realtime = rf_sec / elapsed if elapsed > 0 else 0.0
                print(
                    f"[{elapsed:5.1f}s] x{realtime:.2f} q={qsize}  "
                    + "  |  ".join(parts)
                )
                next_report = now + report_every

        reader_stop.set()
        reader.join(timeout=2.0)

        print("\nFertig.")
        for ch in channels:
            vals = rms_acc[ch.id]
            if vals:
                avg = sum(vals) / len(vals)
                print(
                    f"  {ch.name}: Mittel-RMS={avg:.5f}  "
                    f"Blöcke={ch.blocks}  opens={ch.opens} closes={ch.closes}  "
                    f"thr={ch.squelch.config.threshold:.5f}"
                )
            if args.write_audio and len(ch.audio_out):
                path = outdir / f"dual_{ch.id}.s16"
                with open(path, "wb") as f:
                    ch.audio_out.tofile(f)
                print(f"  Audio geschrieben: {path} ({len(ch.audio_out)} Samples)")

    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        reader_stop.set()
    finally:
        reader_stop.set()
        try:
            sdr.close()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
