#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Latenzarmer LiveHub-WAV-Client (PCM16 mono 16 kHz)."""

from __future__ import annotations

import logging
import struct
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

log = logging.getLogger("websdr.live_stream")

LIVE_BASE = "http://127.0.0.1:8090"


class StreamReader:
    """Ein Live-Kanal: liest PCM16 aus /live/<id>.wav?force=0."""

    def __init__(
        self,
        relay_id: str,
        *,
        sample_rate: int = 16000,
        force: bool = False,
        max_buffer_s: float = 0.5,
    ) -> None:
        self.relay_id = str(relay_id)
        self.sample_rate = int(sample_rate)
        self.force = bool(force)
        self.max_buffer_s = max(0.12, float(max_buffer_s))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._connected = False
        self._error = ""
        self.dropped = 0

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def error(self) -> str:
        return self._error

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"live-{self.relay_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        with self._lock:
            self._buf.clear()
        self._connected = False

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def read(self, nbytes: int) -> bytes:
        with self._lock:
            if len(self._buf) < nbytes:
                return b""
            out = bytes(self._buf[:nbytes])
            del self._buf[:nbytes]
            return out

    def peek_latest(self, nbytes: int) -> bytes:
        """Letzte N Bytes ohne Verbrauch (für Analyse)."""
        n = max(0, int(nbytes))
        with self._lock:
            if n <= 0 or not self._buf:
                return b""
            if len(self._buf) <= n:
                return bytes(self._buf)
            return bytes(self._buf[-n:])

    def available(self) -> int:
        with self._lock:
            return len(self._buf)

    def _run(self) -> None:
        force_q = "1" if self.force else "0"
        url = f"{LIVE_BASE}/live/{self.relay_id}.wav?force={force_q}"
        while not self._stop.is_set():
            try:
                req = urllib.request.Request(url, headers={"Connection": "close", "User-Agent": "websdr-local-audio/1"})
                # Kurzes Socket-Timeout: nach multi-rx-Neustart schnell neu verbinden
                with urllib.request.urlopen(req, timeout=3) as resp:
                    # WAV-Header überspringen (44 Bytes typisch)
                    header = resp.read(44)
                    if len(header) < 44 or header[:4] != b"RIFF":
                        # ggf. Raw-PCM – Header zurück in Puffer
                        if header:
                            with self._lock:
                                self._buf.extend(header)
                    else:
                        # data-Chunk finden falls Header länger
                        if b"data" in header:
                            idx = header.find(b"data")
                            if idx >= 0 and idx + 8 <= len(header):
                                # Rest nach data-size gehört zum PCM
                                rest = header[idx + 8 :]
                                if rest:
                                    with self._lock:
                                        self._buf.extend(rest)
                    self._connected = True
                    self._error = ""
                    carry = b""
                    while not self._stop.is_set():
                        chunk = resp.read(1024)  # ~32 ms, feine Granularität für geringen Jitter
                        if not chunk:
                            break
                        chunk = carry + chunk
                        if len(chunk) & 1:  # nur ganze 16-Bit-Samples übernehmen
                            carry = chunk[-1:]
                            chunk = chunk[:-1]
                        else:
                            carry = b""
                        with self._lock:
                            self._buf.extend(chunk)
                            # Überlaufschutz (Wiedergabe ~0,5 s, Analyse kürzer),
                            # immer auf gerader Byte-Grenze kürzen
                            max_b = int(self.sample_rate * 2 * self.max_buffer_s)
                            if len(self._buf) > max_b:
                                keep = int(max_b * 0.6)
                                drop = (len(self._buf) - keep) & ~1
                                del self._buf[:drop]
                                self.dropped += 1
            except Exception as e:
                self._connected = False
                self._error = str(e)
                log.debug("Stream %s: %s", self.relay_id, e)
                time.sleep(0.8)
                continue
            self._connected = False
            time.sleep(0.3)


def fetch_live_status() -> dict:
    try:
        with urllib.request.urlopen(f"{LIVE_BASE}/status", timeout=2) as resp:
            import json

            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return {}


def fetch_live_spectrum() -> dict:
    """HF-Spektrum vom LiveHub (hält wants_spectrum warm)."""
    try:
        with urllib.request.urlopen(f"{LIVE_BASE}/spectrum", timeout=2) as resp:
            import json

            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
