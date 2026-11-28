#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ALSA-Ausgabe: Lautstärke, Mute, Fade, Testton, Hotplug."""

from __future__ import annotations

import logging
import math
import struct
import subprocess
import threading
import time
from typing import Optional

from .audio_devices import resolve_device
from .live_stream import StreamReader

log = logging.getLogger("websdr.local_audio")


def _cosine_fade(n: int, fade_in: bool) -> list[float]:
    if n <= 0:
        return []
    out = []
    for i in range(n):
        # 0..1
        t = (i + 1) / (n + 1)
        w = 0.5 - 0.5 * math.cos(math.pi * t)
        out.append(w if fade_in else (1.0 - w))
    return out


class AlsaOutputSink:
    """Summiert/skaliert Streams und schreibt auf plughw."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._device = ""
        self._volume = 50
        self._muted = False
        self._playing = False
        self._latency_ms = 100
        self._relay_id = ""
        self._stream: Optional[StreamReader] = None
        self._aplay: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._error = ""
        self._fade_samples = 0
        self._fade_weights: list[float] = []
        self._fade_in = True
        self._test_until = 0.0
        self._sample_rate = 16000
        self._last_device_ok = False

    def status(self) -> dict:
        with self._lock:
            return {
                "playing": self._playing,
                "muted": self._muted,
                "volume": self._volume,
                "device": self._device,
                "relay_id": self._relay_id,
                "error": self._error,
                "device_ok": self._last_device_ok,
                "latency_ms": self._latency_ms,
                "stream_connected": bool(self._stream and self._stream.connected),
            }

    def configure(self, *, device: str, volume: int, latency_ms: int = 100) -> None:
        with self._lock:
            self._device = str(device or "").strip()
            self._volume = max(0, min(100, int(volume)))
            self._latency_ms = max(40, min(400, int(latency_ms)))

    def set_volume(self, volume: int) -> None:
        with self._lock:
            self._volume = max(0, min(100, int(volume)))

    def set_mute(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)

    def toggle_mute(self) -> bool:
        with self._lock:
            self._muted = not self._muted
            return self._muted

    def _start_fade(self, fade_in: bool) -> None:
        n = int(self._sample_rate * 0.008)  # 8 ms
        self._fade_samples = n
        self._fade_weights = _cosine_fade(n, fade_in)
        self._fade_in = fade_in

    def play(self, relay_id: str) -> None:
        relay_id = str(relay_id or "").strip()
        if not relay_id:
            return
        with self._lock:
            same = self._playing and self._relay_id == relay_id
            if same:
                return
            old = self._stream
            self._relay_id = relay_id
            self._playing = True
            self._start_fade(True)
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        self._ensure_worker()
        stream = StreamReader(relay_id)
        stream.start()
        with self._lock:
            self._stream = stream

    def stop(self) -> None:
        with self._lock:
            self._playing = False
            self._relay_id = ""
            stream = self._stream
            self._stream = None
            self._start_fade(False)
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass

    def switch_relay(self, relay_id: str) -> None:
        relay_id = str(relay_id or "").strip()
        if not relay_id:
            return
        with self._lock:
            was = self._playing
            old = self._stream
            self._relay_id = relay_id
            self._start_fade(True)
            if old is not None:
                try:
                    old.clear()
                except Exception:
                    pass
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        if was:
            stream = StreamReader(relay_id)
            stream.start()
            with self._lock:
                self._stream = stream
                self._playing = True
            self._ensure_worker()

    def play_test_tone(self, seconds: float = 1.5) -> None:
        with self._lock:
            self._test_until = time.time() + max(0.3, float(seconds))
            self._start_fade(True)
        self._ensure_worker()

    def shutdown(self) -> None:
        self.stop()
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        self._close_aplay()

    def _ensure_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="alsa-out", daemon=True)
        self._thread.start()

    def _close_aplay(self) -> None:
        p = self._aplay
        self._aplay = None
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except Exception:
            pass
        try:
            p.terminate()
        except Exception:
            pass
        try:
            p.wait(timeout=1.5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def _open_aplay(self, device: str) -> bool:
        self._close_aplay()
        resolved = resolve_device(device)
        if resolved is None:
            self._error = "Kein ALSA-Ausgabegerät"
            self._last_device_ok = False
            return False
        plug = resolved.stable_id
        # Blockgröße aus Latenz
        period_ms = max(20, min(80, self._latency_ms // 2))
        try:
            self._aplay = subprocess.Popen(
                [
                    "aplay",
                    "-q",
                    "-t",
                    "raw",
                    "-f",
                    "S16_LE",
                    "-c",
                    "1",
                    "-r",
                    str(self._sample_rate),
                    "-D",
                    plug,
                    "--buffer-time",
                    str(self._latency_ms * 1000),
                    "--period-time",
                    str(period_ms * 1000),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            # Pipe klein halten (Standard 64 KB = 2 s!): sonst läuft der Worker der Karte davon,
            # die Latenz steigt und Lücken werden als Stille-Blöcke eingefügt.
            try:
                import fcntl

                fcntl.fcntl(self._aplay.stdin.fileno(), 1031, 4096)  # F_SETPIPE_SZ
            except Exception as e:  # pragma: no cover
                log.debug("F_SETPIPE_SZ: %s", e)
            self._device = plug
            self._last_device_ok = True
            self._error = ""
            log.info("ALSA geöffnet: %s (%s)", plug, resolved.name)
            return True
        except Exception as e:
            self._error = str(e)
            self._last_device_ok = False
            log.warning("ALSA open fehlgeschlagen: %s", e)
            return False

    def _scale_pcm(self, pcm: bytes, volume: int, muted: bool) -> bytes:
        if muted or volume <= 0:
            return b"\x00" * len(pcm)
        gain = (volume / 100.0) ** 1.5  # wahrnehmungsnäher
        n = len(pcm) // 2
        samples = struct.unpack("<" + "h" * n, pcm[: n * 2])
        out = []
        fade = self._fade_weights
        fi = 0
        for s in samples:
            v = float(s) * gain
            if self._fade_samples > 0 and fade:
                w = fade[min(fi, len(fade) - 1)]
                v *= w
                fi += 1
                self._fade_samples -= 1
                if self._fade_samples <= 0:
                    self._fade_weights = []
            if v > 32767:
                v = 32767
            elif v < -32768:
                v = -32768
            out.append(int(v))
        return struct.pack("<" + "h" * len(out), *out)

    def _gen_tone(self, nbytes: int, freq: float = 800.0) -> bytes:
        n = nbytes // 2
        t0 = time.time()
        out = []
        for i in range(n):
            t = t0 + i / self._sample_rate
            v = int(8000 * math.sin(2 * math.pi * freq * t))
            out.append(v)
        return struct.pack("<" + "h" * n, *out)

    def _worker(self) -> None:
        block_ms = 20
        block_bytes = int(self._sample_rate * 2 * block_ms / 1000)
        silence_bytes = block_bytes // 2  # 10 ms Stille beim Puffern
        buffering = True
        last_stream = None
        while not self._stop.is_set():
            with self._lock:
                playing = self._playing
                testing = time.time() < self._test_until
                device = self._device
                volume = self._volume
                muted = self._muted
                stream = self._stream

            if not playing and not testing:
                self._close_aplay()
                time.sleep(0.05)
                continue

            if self._aplay is None or self._aplay.poll() is not None:
                if not self._open_aplay(device):
                    time.sleep(1.0)
                    continue

            if testing:
                pcm = self._gen_tone(block_bytes)
            else:
                if stream is not last_stream:
                    last_stream = stream
                    buffering = True
                pcm = b""
                if stream is not None:
                    avail = stream.available()
                    # Jitter-Puffer: erst ab Ziel-Füllstand abspielen, bei Unterlauf neu puffern
                    # (Hysterese) – statt zerhackter Fragmente mit langen Stillepausen.
                    prebuf = int(self._sample_rate * 2 * self._latency_ms / 1000)
                    if buffering and avail >= prebuf:
                        buffering = False
                    elif not buffering and avail < block_bytes:
                        buffering = True
                    if not buffering:
                        pcm = stream.read(block_bytes)
                if not pcm:
                    pcm = b"\x00" * silence_bytes

            pcm = self._scale_pcm(pcm, volume, muted and not testing)
            try:
                assert self._aplay is not None and self._aplay.stdin is not None
                self._aplay.stdin.write(pcm)
                self._aplay.stdin.flush()
            except Exception as e:
                log.warning("ALSA Schreibfehler (Hotplug?): %s", e)
                self._error = str(e)
                self._last_device_ok = False
                self._close_aplay()
                time.sleep(0.5)

        self._close_aplay()
