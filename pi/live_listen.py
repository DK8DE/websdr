#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live-Mithören eines Relais über HTTP (WAV-Stream).

Standard: DB0XK Kalmit 145,700 MHz

  Auf dem Pi:
    python3 live_listen.py

  Am PC – Kompromiss Latenz/Stabilität (~0,5 s):

    vlc --network-caching=500 --live-caching=500 http://<PI-IP>:8080/
"""

from __future__ import annotations

import argparse
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Optional

import numpy as np

# Modul liegt neben diesem Skript auf dem Pi
sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_squelch import AudioSquelch, SquelchConfig  # noqa: E402
from mp3_recorder import Mp3Recorder  # noqa: E402


def wav_header(sample_rate: int, channels: int = 1, bits: int = 16) -> bytes:
    """WAV-Header mit großer Datenlänge für Streaming."""
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    data_size = 0x7FFFFFFF
    riff_size = data_size + 36
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits,
        b"data",
        data_size,
    )


def build_rtl_fm(freq_hz: float, gain: float, audio_rate: int, ppm: int) -> list[str]:
    # -s und -r identisch, sonst stimmt der WAV-Header nicht (dumpfer/verzerrter Ton)
    return [
        "rtl_fm",
        "-f",
        str(int(freq_hz)),
        "-M",
        "fm",
        "-s",
        str(audio_rate),
        "-r",
        str(audio_rate),
        "-g",
        str(gain),
        "-p",
        str(int(ppm)),
        "-F",
        "9",
        "-A",
        "fast",
        "-E",
        "dc",  # DC-Block → weniger Brummen
        "-",
    ]


def build_ctcss_filters(sample_rate: int):
    """
    Filterkette für NFM-Mithören:
    - Notch 67 Hz + 134 Hz (DB0XK-CTCSS)
    - Highpass 300 Hz (Brummen/CTCSS-Rest)
    - Lowpass 3200 Hz (Zischen / Rauschen oberhalb Sprache)
    """
    from scipy.signal import butter, iirnotch, sosfilt_zi, tf2sos

    fs = float(sample_rate)
    sections = []

    for f0, q in ((67.0, 25.0), (134.0, 20.0)):
        b, a = iirnotch(f0, q, fs=fs)
        sections.append(tf2sos(b, a))

    sos_hp = butter(4, 300.0, btype="highpass", fs=fs, output="sos")
    sections.append(sos_hp)
    # Sprachband endet ~3 kHz – darüber nur Zischen
    sos_lp = butter(4, 3200.0, btype="lowpass", fs=fs, output="sos")
    sections.append(sos_lp)

    sos = np.vstack(sections)
    zi = sosfilt_zi(sos)
    return sos, zi


def process_pcm(
    data: bytes,
    volume: float,
    filter_state: dict,
    sample_rate: int,
) -> bytes:
    """
    Audio nachbearbeiten:
    - DC entfernen
    - CTCSS-Notch 67/134 Hz + HP 300 Hz + LP 3200 Hz (scipy)
    - Lautstärke anheben
    """
    from scipy.signal import sosfilt

    if len(data) < 4:
        return data
    n = len(data) - (len(data) % 2)
    samples = np.frombuffer(data[:n], dtype=np.int16).astype(np.float64)

    mean = float(np.mean(samples))
    filter_state["dc"] = 0.95 * filter_state["dc"] + 0.05 * mean
    samples -= filter_state["dc"]

    if filter_state.get("sos") is None:
        sos, zi_proto = build_ctcss_filters(sample_rate)
        filter_state["sos"] = sos
        # zi skaliert mit erstem Sample
        filter_state["zi"] = zi_proto * samples[0]

    y, filter_state["zi"] = sosfilt(
        filter_state["sos"], samples, zi=filter_state["zi"]
    )

    y *= volume
    np.clip(y, -32767, 32767, out=y)
    return y.astype(np.int16).tobytes()


def main() -> int:
    p = argparse.ArgumentParser(description="Live-Mithören Relais (HTTP-WAV)")
    p.add_argument("--freq", type=float, default=145_700_000.0, help="Empfangsfrequenz Hz")
    p.add_argument("--name", type=str, default="DB0XK Kalmit")
    p.add_argument("--gain", type=float, default=40.2)
    p.add_argument(
        "--ppm",
        type=int,
        default=26,
        help="Frequenzkorrektur in ppm (DX Patrol / RTL-SDR Kristallfehler)",
    )
    p.add_argument(
        "--rate",
        type=int,
        default=24000,
        help="Audio-Abtastrate (muss zu rtl_fm -s/-r passen)",
    )
    p.add_argument(
        "--volume",
        type=float,
        default=8.0,
        help="Audio-Verstärkung nach Demodulation (Faktor)",
    )
    p.add_argument(
        "--squelch",
        type=float,
        default=0.0,
        help="Squelch-Schwellwert (0 = Auto-Kalibrierung aus Rauschen)",
    )
    p.add_argument("--hang", type=float, default=5.0, help="Squelch-Haltezeit Sekunden")
    p.add_argument("--tail", type=float, default=2.0, help="Squelch-Nachlauf Sekunden")
    p.add_argument(
        "--calibrate-s",
        type=float,
        default=4.0,
        help="Sekunden Rauschmessung für Auto-Squelch",
    )
    p.add_argument(
        "--sql-margin",
        type=float,
        default=0.96,
        help="Auto-Squelch: Öffnen bei level < Idle × margin (nahe 1 bei schwachem Quieting)",
    )
    p.add_argument("--no-squelch", action="store_true", help="Squelch deaktivieren")
    p.add_argument(
        "--record",
        action="store_true",
        help="MP3 websdr wenn Squelch öffnet",
    )
    p.add_argument(
        "--record-dir",
        type=str,
        default=str(Path.home() / "websdr" / "recordings"),
        help="Zielverzeichnis für MP3/JSON",
    )
    p.add_argument("--host", type=str, default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args()

    cmd = build_rtl_fm(args.freq, args.gain, args.rate, args.ppm)
    print(f"=== Live-Mithören: {args.name} ===")
    print(
        f"Frequenz: {args.freq/1e6:.4f} MHz | Gain: {args.gain} dB | "
        f"PPM: {args.ppm} | Audio: {args.rate} Hz | Vol: ×{args.volume}"
    )
    if args.no_squelch:
        print("Squelch: aus")
    elif args.squelch > 0:
        print(f"Squelch: manuell threshold={args.squelch} hang={args.hang}s tail={args.tail}s")
    else:
        print(f"Squelch: Auto-Kalibrierung ({args.calibrate_s}s Rauschen)")
    if args.record:
        print(f"Aufnahme: AN → {args.record_dir}")
    print(f"Stream:   http://<PI-IP>:{args.port}/")
    print(f"Filter:   Notch 67/134 Hz, HP 300 Hz, LP 3200 Hz")
    print(f"Befehl:   {' '.join(cmd)}")
    print()

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
    except FileNotFoundError:
        print("rtl_fm nicht gefunden.", file=sys.stderr)
        return 1

    def _pump_err() -> None:
        assert proc.stderr is not None
        for line in iter(proc.stderr.readline, b""):
            sys.stderr.write(line.decode(errors="replace"))
            sys.stderr.flush()

    threading.Thread(target=_pump_err, daemon=True).start()

    header = wav_header(args.rate)
    clients_lock = threading.Lock()
    clients: list[Queue] = []
    # Filterzustand: DC + CTCSS-Notch/Highpass (scipy)
    filter_state = {
        "dc": 0.0,
        "sos": None,
        "zi": None,
    }

    sq_cfg = SquelchConfig(
        threshold=float(args.squelch),
        hang_s=float(args.hang),
        tail_s=float(args.tail),
        prebuffer_s=0.5,
    )
    squelch = AudioSquelch(config=sq_cfg, sample_rate=float(args.rate))
    if not args.no_squelch and args.squelch <= 0:
        squelch.start_calibration()
    status_lock = threading.Lock()
    last_status_line = [""]

    recorder: Optional[Mp3Recorder] = None
    if args.record:
        relay_id = "kalmit" if "kalmit" in args.name.lower() or args.freq > 145_660_000 else "relay"
        recorder = Mp3Recorder(
            relay_id=relay_id,
            relay_name=args.name,
            frequency_hz=float(args.freq),
            outdir=Path(args.record_dir),
            sample_rate=int(args.rate),
            bitrate_kbps=64,
            audio_scale=1.0,  # bereits int16-Pegel
        )

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *a) -> None:
            print(f"[http] {self.address_string()} - {fmt % a}")

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

            q: Queue = Queue(maxsize=10)
            with clients_lock:
                clients.append(q)
            print(f"[http] Hörer verbunden ({len(clients)})")

            try:
                self.wfile.write(header)
                self.wfile.flush()
                while True:
                    try:
                        data = q.get(timeout=30)
                    except Empty:
                        print("[http] Timeout – keine Audiodaten")
                        break
                    if data is None:
                        break
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                with clients_lock:
                    if q in clients:
                        clients.remove(q)
                print(f"[http] Hörer getrennt ({len(clients)})")

    class LowLatencyServer(ThreadingHTTPServer):
        allow_reuse_address = True

    server = LowLatencyServer((args.host, args.port), Handler)

    def distribute() -> None:
        assert proc.stdout is not None
        chunk = max(1024, args.rate * 2 // 20)  # ~50 ms
        drop_count = 0
        t0 = time.time()
        calibrated = args.no_squelch or args.squelch > 0
        while True:
            data = proc.stdout.read(chunk)
            if not data:
                break

            # Roh-PCM → float für Squelch-Messung
            n = len(data) - (len(data) % 2)
            raw = np.frombuffer(data[:n], dtype=np.int16).astype(np.float64)

            if not args.no_squelch:
                gated, st, event = squelch.process(raw)
                if not calibrated and not squelch.calibrating:
                    calibrated = True
                if (
                    not calibrated
                    and squelch.calibrating
                    and (time.time() - t0) >= args.calibrate_s
                ):
                    thr = squelch.finish_calibration(margin=args.sql_margin)
                    print(
                        f"[squelch] Auto-Schwellwert: {thr:.2f} "
                        f"(margin={args.sql_margin}, hang={args.hang}s)"
                    )
                    calibrated = True
                if event:
                    print(f"[squelch] {event.upper()}  level={st.level:.2f} thr={st.threshold:.2f}")
                    if recorder is not None:
                        if event == "open":
                            pre = squelch.take_prebuffer()
                            recorder.start(pre)
                        elif event == "close":
                            recorder.finish()
                line = (
                    f"sql={'OPEN ' if st.open else 'CLOSE'} "
                    f"lvl={st.level:7.1f} thr={st.threshold:7.1f} "
                    f"idle={st.idle_level:7.1f}"
                )
                with status_lock:
                    last_status_line[0] = line
                # Hang: Session offen, aber ohne Träger → Stille (kein Rauschen)
                if gated.size:
                    out_f = gated
                else:
                    out_f = np.zeros_like(raw)
                pcm = np.clip(out_f, -32767, 32767).astype(np.int16).tobytes()
                data = process_pcm(
                    pcm,
                    args.volume if gated.size else 0.0,
                    filter_state,
                    args.rate,
                )
                # MP3: gefiltertes Audio (ohne Brummen/Zischen), nur bei offenem Squelch
                if recorder is not None and recorder.active and st.open and len(data) >= 2:
                    rec_samples = np.frombuffer(
                        data[: len(data) - (len(data) % 2)], dtype=np.int16
                    )
                    # Stream hat volume× – für Datei etwas zurücknehmen
                    rec_f = rec_samples.astype(np.float64) / max(args.volume, 1.0)
                    recorder.write(rec_f)
            else:
                data = process_pcm(data, args.volume, filter_state, args.rate)

            with clients_lock:
                snapshot = list(clients)
            for q in snapshot:
                try:
                    q.put_nowait(data)
                except Full:
                    try:
                        q.get_nowait()
                        drop_count += 1
                        if drop_count % 50 == 0:
                            print(
                                f"[stream] Puffer voll, Chunks verworfen "
                                f"(gesamt {drop_count})"
                            )
                    except Empty:
                        pass
                    try:
                        q.put_nowait(data)
                    except Full:
                        pass

    def status_printer() -> None:
        prev = ""
        while True:
            time.sleep(1.0)
            with status_lock:
                line = last_status_line[0]
            # Nur bei Zustandswechsel OPEN/CLOSE ausgeben (weniger Spam)
            if line and line[:10] != prev[:10]:
                print(f"[squelch] {line}")
                prev = line

    threading.Thread(target=distribute, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not args.no_squelch:
        threading.Thread(target=status_printer, daemon=True).start()

    print("Warte auf Hörer … Strg+C beendet.")
    print("Empfohlenes VLC (ca. 0,5 s Latenz, stabiler):")
    print(
        f"  vlc --network-caching=500 --live-caching=500 "
        f"http://<PI-IP>:{args.port}/"
    )
    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\nBeende …")
    finally:
        if recorder is not None and recorder.active:
            recorder.finish()
        with clients_lock:
            for q in clients:
                try:
                    q.put_nowait(None)
                except Full:
                    pass
        proc.kill()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
