#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live-Mithören-Hub für multi_rx: WAV-Stream + Status-JSON pro Relais.

Läuft nur auf localhost (Flask proxyt mit Login).
"""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any, Optional
import urllib.parse
from urllib.parse import parse_qs, urlparse

import numpy as np


def wav_header(sample_rate: int, channels: int = 1, bits: int = 16) -> bytes:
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


def float_to_pcm16(audio: np.ndarray, scale: float) -> bytes:
    """Float-Demod → int16 mit Soft-Knee (wie Mp3Recorder)."""
    if audio.size == 0:
        return b""
    y = audio.astype(np.float32, copy=False) * np.float32(scale)
    lim = np.float32(28000.0)
    y = lim * np.tanh(y / lim)
    return np.clip(y, -32767, 32767).astype(np.int16).tobytes()


class LiveHub:
    """Verteilt Audio/Status von multi_rx an HTTP-Hörer."""

    def __init__(
        self,
        sample_rate: int,
        *,
        host: str = "127.0.0.1",
        port: int = 8090,
        audio_scale: float = 9.0e3,
        status_path: Optional[Path] = None,
    ):
        self.sample_rate = int(sample_rate)
        self.host = host
        self.port = int(port)
        self.audio_scale = float(audio_scale)
        self.status_path = status_path
        self._lock = threading.Lock()
        # relay_id -> list of client queues; each item is (queue, force: bool)
        self._clients: dict[str, list[tuple[Queue, bool]]] = {}
        self._status: dict[str, dict[str, Any]] = {}
        # receiver_id -> Spektrum-Snapshot (Bins je Kanal)
        self._spectrum: dict[str, dict[str, Any]] = {}
        # Spektrum-FFT nur rechnen, solange jemand /spectrum abfragt
        self._spectrum_want_until = 0.0
        self._header = wav_header(self.sample_rate)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._last_status_write = 0.0

    def register_channel(
        self,
        relay_id: str,
        name: str,
        frequency_hz: float,
        *,
        receiver_id: str = "",
        receiver_label: str = "",
        bandwidth_hz: float = 12_500.0,
        offset_hz: float = 0.0,
        center_hz: float = 0.0,
        sample_rate_hz: float = 0.0,
    ) -> None:
        with self._lock:
            self._clients.setdefault(relay_id, [])
            self._status[relay_id] = {
                "id": relay_id,
                "name": name,
                "frequency_hz": frequency_hz,
                "receiver_id": receiver_id or "",
                "receiver_label": receiver_label or receiver_id or "",
                "bandwidth_hz": float(bandwidth_hz),
                "offset_hz": float(offset_hz),
                "center_hz": float(center_hz),
                "sample_rate_hz": float(sample_rate_hz),
                "open": False,
                "recording": False,
                "level": 0.0,
                "threshold": 0.0,
                "idle_level": 0.0,
                "listeners": 0,
                "ts": time.time(),
            }

    def wants_spectrum(self) -> bool:
        """True bei Spektrum-Abfrage oder sobald jemand Live-Audio abnimmt."""
        with self._lock:
            if time.time() < self._spectrum_want_until:
                return True
            # Encoder hängt schon → Spektrum sofort mitrechnen (kein Warten auf _spec)
            return any(bool(v) for v in self._clients.values())

    def publish_spectrum(
        self,
        receiver_id: str,
        *,
        label: str,
        center_hz: float,
        sample_rate_hz: float,
        channels: list[dict[str, Any]],
    ) -> None:
        """HF-Ausschnitte eines Empfängers ablegen (channels: relay/freq/bw/open/bins)."""
        with self._lock:
            self._spectrum[receiver_id] = {
                "id": receiver_id,
                "label": label,
                "center": float(center_hz),
                "rate": float(sample_rate_hz),
                "ch": channels,
                "ts": time.time(),
            }

    def spectrum_snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._spectrum_want_until = time.time() + 3.0
            rx = [dict(v) for v in self._spectrum.values()]
            # offene Kanäle aus dem Live-Status anreichern
            for group in rx:
                for ch in group.get("ch") or []:
                    st = self._status.get(str(ch.get("relay") or ""))
                    if st:
                        ch["open"] = bool(st.get("open"))
                        ch["name"] = str(st.get("name") or ch.get("relay") or "")
                        ch["level"] = float(st.get("level") or 0.0)
            return {"ok": True, "rx": rx, "ts": time.time()}

    def has_listeners(self, relay_id: str) -> bool:
        with self._lock:
            return bool(self._clients.get(relay_id))

    def publish(
        self,
        relay_id: str,
        *,
        audio_open: np.ndarray,
        audio_force: np.ndarray,
        open_: bool,
        level: float,
        threshold: float,
        idle_level: float,
        recording: bool = False,
    ) -> None:
        """Audio + Squelch-/Aufnahme-Status für einen Kanal veröffentlichen."""
        pcm = (
            float_to_pcm16(audio_force, self.audio_scale)
            if audio_force.size
            else (
                float_to_pcm16(audio_open, self.audio_scale)
                if audio_open.size
                else b""
            )
        )
        self.publish_pcm16(
            relay_id,
            pcm,
            open_=open_,
            recording=recording,
            level=level,
            threshold=threshold,
            idle_level=idle_level,
        )

    def publish_pcm16(
        self,
        relay_id: str,
        pcm: bytes,
        *,
        open_: bool,
        recording: bool = False,
        level: float = 0.0,
        threshold: float = 0.0,
        idle_level: float = 0.0,
        name: str = "",
        frequency_hz: float = 0.0,
    ) -> None:
        """Bereits kodiertes PCM16 mono (FM-Netz, Ingest)."""
        with self._lock:
            if relay_id not in self._status:
                if name:
                    self.register_channel(relay_id, name, frequency_hz, bandwidth_hz=12_500.0)
                else:
                    return
            st = self._status.get(relay_id)
            if st is None:
                return
            st["open"] = bool(open_)
            st["recording"] = bool(recording)
            st["level"] = float(level)
            st["threshold"] = float(threshold)
            st["idle_level"] = float(idle_level)
            st["listeners"] = len(self._clients.get(relay_id, []))
            st["ts"] = time.time()
            clients = list(self._clients.get(relay_id, []))

        if not clients:
            return
        if not pcm:
            return
        silence = b""
        if not open_ and not all(f for _q, f in clients):
            silence = bytes(len(pcm))

        for q, force in clients:
            data = pcm if (force or open_) else silence
            try:
                q.put_nowait(data)
            except Full:
                try:
                    q.get_nowait()
                except Empty:
                    pass
                try:
                    q.put_nowait(data)
                except Full:
                    pass

        # Kein Status-Datei-Schreiben im Audio-Pfad (SD-I/O → Aussetzer)

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "sample_rate": self.sample_rate,
                "channels": {k: dict(v) for k, v in self._status.items()},
                "ts": time.time(),
            }

    def _add_client(self, relay_id: str, force: bool) -> Queue:
        # ~1,5 s Jitter-Puffer (15 × 100 ms), Client hält Latenz per Adaption klein
        q: Queue = Queue(maxsize=15)
        with self._lock:
            if relay_id not in self._clients:
                self._clients[relay_id] = []
            self._clients[relay_id].append((q, force))
            if relay_id in self._status:
                self._status[relay_id]["listeners"] = len(self._clients[relay_id])
        return q

    def _remove_client(self, relay_id: str, q: Queue) -> None:
        with self._lock:
            lst = self._clients.get(relay_id, [])
            self._clients[relay_id] = [(qq, f) for qq, f in lst if qq is not q]
            if relay_id in self._status:
                self._status[relay_id]["listeners"] = len(self._clients[relay_id])

    def start(self) -> None:
        hub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *a) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/")
                qs = parse_qs(parsed.query)

                if path in ("/status", "/live/status"):
                    body = json.dumps(hub.status_snapshot()).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path in ("/spectrum", "/live/spectrum"):
                    body = json.dumps(hub.spectrum_snapshot()).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                # /live/<id>.wav  oder  /live/<id>
                relay_id = None
                if path.startswith("/live/"):
                    rest = path[len("/live/") :]
                    if rest.endswith(".wav"):
                        rest = rest[:-4]
                    if rest and rest != "status":
                        relay_id = rest

                if relay_id is None:
                    self.send_error(404, "not found")
                    return

                with hub._lock:
                    if relay_id not in hub._status:
                        self.send_error(404, "unknown channel")
                        return

                force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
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

                q = hub._add_client(relay_id, force)
                try:
                    self.wfile.write(hub._header)
                    self.wfile.flush()
                    while True:
                        try:
                            data = q.get(timeout=30)
                        except Empty:
                            break
                        if data is None:
                            break
                        self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                finally:
                    hub._remove_client(relay_id, q)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/")
                if not path.startswith("/ingest/"):
                    self.send_error(404, "not found")
                    return
                relay_id = urllib.parse.unquote(path[len("/ingest/") :].strip("/"))
                if not relay_id:
                    self.send_error(400, "missing relay id")
                    return
                qs = parse_qs(parsed.query)
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                pcm = self.rfile.read(max(0, length))
                open_ = (qs.get("open") or ["0"])[0] in ("1", "true", "yes")
                recording = (qs.get("rec") or ["0"])[0] in ("1", "true", "yes")
                name = (qs.get("name") or [""])[0]
                try:
                    freq = float((qs.get("freq") or ["0"])[0] or 0)
                except ValueError:
                    freq = 0.0
                try:
                    level = float((qs.get("level") or ["0"])[0] or 0)
                except ValueError:
                    level = 0.0
                hub.publish_pcm16(
                    relay_id,
                    pcm,
                    open_=open_,
                    recording=recording,
                    level=level,
                    name=str(name),
                    frequency_hz=freq,
                )
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True

        self._server = Server((self.host, self.port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="live-hub",
            daemon=True,
        )
        self._thread.start()
        print(f"[live] Hub http://{self.host}:{self.port}/live/<id>.wav")

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
