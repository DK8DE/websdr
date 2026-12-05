#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ALSA-Ausgabe: Lautstärke, Mute, Fade, Testton, Hotplug."""

from __future__ import annotations

import logging
import math
import os
import select
import struct
import subprocess
import threading
import time
from typing import Callable, Optional

from .audio_devices import resolve_device
from .live_stream import StreamReader, fetch_live_status

log = logging.getLogger("websdr.local_audio")

PersistFn = Callable[[dict], None]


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

    def __init__(self, on_runtime_change: Optional[PersistFn] = None) -> None:
        self._lock = threading.Lock()
        self._device = ""
        self._volume = 50
        self._muted = False
        self._playing = False
        self._latency_ms = 100
        self._relay_id = ""
        self._monitored: list[str] = []
        self._stream: Optional[StreamReader] = None
        self._aplay: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._error = ""
        self._fade_samples = 0
        self._fade_weights: list[float] = []
        self._fade_in = True
        self._test_until = 0.0
        self._sample_rate = 16000
        self._last_device_ok = False
        self._on_runtime_change = on_runtime_change
        self._persist_suppress = False
        self._file_hold = False  # True: Dateiwiedergabe hat ALSA – kein Live

    def status(self) -> dict:
        with self._lock:
            dev = self._device
            last_ok = self._last_device_ok
            err = self._error
            playing = self._playing and not self._file_hold
            muted = self._muted
            volume = self._volume
            relay_id = "" if self._file_hold else self._relay_id
            monitored = list(self._monitored)
            monitoring = bool(self._monitored) and not self._file_hold
            latency_ms = self._latency_ms
            stream_connected = bool(self._stream and self._stream.connected)
            file_hold = self._file_hold
        # Präsenz unabhängig von offenem aplay (Idle ≠ fehlendes Gerät)
        present = bool(resolve_device(dev)) if str(dev or "").strip() else False
        return {
            "playing": playing,
            "muted": muted,
            "volume": volume,
            "device": dev,
            "relay_id": relay_id,
            "monitored_relays": monitored,
            "monitoring": monitoring,
            "error": err,
            "device_ok": present or last_ok,
            "latency_ms": latency_ms,
            "stream_connected": stream_connected,
            "file_hold": file_hold,
        }

    def suspend_for_file(self) -> None:
        """Live-Ausgabe freigeben (ALSA), Beobachtungsliste behalten."""
        stop_stream = None
        with self._lock:
            self._file_hold = True
            stop_stream = self._stream
            self._stream = None
            self._relay_id = ""
        if stop_stream is not None:
            try:
                stop_stream.stop()
            except Exception:
                pass
        # Worker schließt aplay bei file_hold
        for _ in range(30):
            with self._lock:
                if self._aplay is None:
                    break
            time.sleep(0.02)

    def resume_after_file(self) -> None:
        with self._lock:
            self._file_hold = False
            self._playing = bool(self._monitored)
        if self._monitored:
            self._ensure_worker()
            self._ensure_monitor()
        self._notify_runtime()

    def _notify_runtime(self) -> None:
        if self._persist_suppress or not self._on_runtime_change:
            return
        try:
            self._on_runtime_change(self.status())
        except Exception as e:
            log.debug("runtime persist: %s", e)

    def configure(self, *, device: str, volume: int, latency_ms: int = 100) -> None:
        with self._lock:
            self._device = str(device or "").strip()
            self._volume = max(0, min(100, int(volume)))
            self._latency_ms = max(40, min(400, int(latency_ms)))

    def set_volume(self, volume: int) -> None:
        with self._lock:
            self._volume = max(0, min(100, int(volume)))
        self._notify_runtime()

    def set_mute(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)
        self._notify_runtime()

    def toggle_mute(self) -> bool:
        with self._lock:
            self._muted = not self._muted
            muted = self._muted
        self._notify_runtime()
        return muted

    def _start_fade(self, fade_in: bool) -> None:
        n = int(self._sample_rate * 0.008)  # 8 ms
        self._fade_samples = n
        self._fade_weights = _cosine_fade(n, fade_in)
        self._fade_in = fade_in

    def play(self, relay_id: str) -> None:
        """Kompatibler Einzelkanal-Start: ersetzt die Beobachtungsliste."""
        relay_id = str(relay_id or "").strip()
        if not relay_id:
            return
        with self._lock:
            if self._file_hold:
                return
            self._monitored = [relay_id]
            self._playing = True
        self._ensure_worker()
        self._ensure_monitor()
        self._notify_runtime()

    def set_monitored(self, relay_ids: list[str]) -> list[str]:
        """Beobachtungsliste setzen (z. B. nach Neustart wiederherstellen)."""
        clean: list[str] = []
        seen: set[str] = set()
        for raw in relay_ids or []:
            rid = str(raw or "").strip()
            if not rid or rid in seen:
                continue
            seen.add(rid)
            clean.append(rid)
        stop_stream = None
        with self._lock:
            self._monitored = clean
            self._playing = bool(clean)
            if self._relay_id and self._relay_id not in clean:
                stop_stream = self._stream
                self._stream = None
                self._relay_id = ""
            monitored = list(self._monitored)
        if stop_stream is not None:
            stop_stream.stop()
        if monitored:
            self._ensure_worker()
            self._ensure_monitor()
        self._notify_runtime()
        return monitored

    def toggle_monitor(self, relay_id: str) -> list[str]:
        """Relais zur Scan-Liste hinzufügen/entfernen."""
        relay_id = str(relay_id or "").strip()
        if not relay_id:
            return self.status().get("monitored_relays", [])
        stop_stream = None
        with self._lock:
            if self._file_hold and relay_id not in self._monitored:
                # Während Dateiwiedergabe kein neues Live-Mithören starten
                return list(self._monitored)
            if relay_id in self._monitored:
                self._monitored.remove(relay_id)
                if self._relay_id == relay_id:
                    stop_stream = self._stream
                    self._stream = None
                    self._relay_id = ""
            else:
                self._monitored.append(relay_id)
            self._playing = bool(self._monitored) and not self._file_hold
            monitored = list(self._monitored)
        if stop_stream is not None:
            stop_stream.stop()
        if monitored:
            self._ensure_worker()
            self._ensure_monitor()
        self._notify_runtime()
        return monitored

    def stop(self) -> None:
        with self._lock:
            self._playing = False
            self._monitored.clear()
            self._relay_id = ""
            stream = self._stream
            self._stream = None
            self._start_fade(False)
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
        self._notify_runtime()

    def switch_relay(self, relay_id: str) -> None:
        self.play(relay_id)

    def play_test_tone(self, seconds: float = 1.5) -> None:
        with self._lock:
            self._test_until = time.time() + max(0.3, float(seconds))
            self._start_fade(True)
        self._ensure_worker()

    def shutdown(self) -> None:
        # Persistenz unterdrücken: stop() leert die Play-Liste nur im Speicher.
        # Die Datei wurde vom LocalPanel zuvor bereits mit dem letzten Stand geschrieben;
        # sonst würde ein verzögertes Notify die Liste beim Neustart löschen.
        self._persist_suppress = True
        try:
            self.stop()
        finally:
            self._persist_suppress = True
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        mt = self._monitor_thread
        if mt and mt.is_alive():
            mt.join(timeout=2.0)
        self._monitor_thread = None
        self._close_aplay()

    def _ensure_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="alsa-out", daemon=True)
        self._thread.start()

    def _ensure_monitor(self) -> None:
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._stop.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_worker, name="audio-priority", daemon=True
        )
        self._monitor_thread.start()

    def _set_active_relay(self, relay_id: str, *, force: bool = False) -> None:
        """Aktiven Stream wechseln; wird nur vom Prioritäts-Thread aufgerufen."""
        relay_id = str(relay_id or "")
        with self._lock:
            if relay_id == self._relay_id and not force:
                return
            old = self._stream
            self._stream = None
            self._relay_id = relay_id
            self._start_fade(True)
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        if not relay_id:
            return
        stream = StreamReader(relay_id)
        stream.start()
        with self._lock:
            # Auswahl kann während des Verbindungsaufbaus entfernt worden sein
            if relay_id in self._monitored and not self._relay_id:
                self._relay_id = relay_id
            if self._relay_id == relay_id and relay_id in self._monitored:
                self._stream = stream
            else:
                stream.stop()

    def _monitor_worker(self) -> None:
        """Erstes offene Relais gewinnt; weitere Signale warten bis es schließt.

        Nach multi-rx-/LiveHub-Neustart: leeren Status erkennen, toten Stream
        verwerfen und bei wiederkehrendem Hub neu verbinden (ohne Display-Neustart).
        """
        previous_open: set[str] = set()
        hub_down = False
        stale_ticks = 0
        while not self._stop.is_set():
            with self._lock:
                monitored = list(self._monitored)
                active = self._relay_id
                stream_ok = bool(self._stream and self._stream.connected)
                file_hold = self._file_hold
            if file_hold:
                if active:
                    self._set_active_relay("")
                time.sleep(0.1)
                continue
            if not monitored:
                previous_open.clear()
                hub_down = False
                stale_ticks = 0
                time.sleep(0.1)
                continue
            live = fetch_live_status()
            channels = live.get("channels") if isinstance(live, dict) else {}
            if not isinstance(channels, dict) or not channels:
                # LiveHub weg (Empfang neu gestartet) → aktiven Stream sofort lösen
                if not hub_down:
                    log.info("LiveHub nicht erreichbar – Mithören pausiert")
                hub_down = True
                previous_open.clear()
                stale_ticks = 0
                if active:
                    self._set_active_relay("")
                time.sleep(0.15)
                continue
            if hub_down:
                log.info("LiveHub wieder da – Mithören verbindet neu")
                hub_down = False
                previous_open.clear()
                stale_ticks = 0
                if active:
                    # Alten Stream verwerfen; Auswahl läuft unten neu
                    self._set_active_relay("")
                    active = ""
            open_now = {
                rid for rid in monitored
                if isinstance(channels.get(rid), dict) and bool(channels[rid].get("open"))
            }
            if active and active in open_now:
                if stream_ok:
                    stale_ticks = 0
                    previous_open = open_now
                    time.sleep(0.08)
                    continue
                # Kanal offen, Stream tot (z. B. nach Hub-Neustart ohne leeren Status)
                stale_ticks += 1
                if stale_ticks >= 3:
                    log.info("Stream %s tot trotz OPEN – Neuverbindung", active)
                    self._set_active_relay(active, force=True)
                    stale_ticks = 0
                previous_open = open_now
                time.sleep(0.08)
                continue
            stale_ticks = 0
            if active:
                self._set_active_relay("")
            newly_open = [rid for rid in monitored if rid in open_now and rid not in previous_open]
            candidates = newly_open or [rid for rid in monitored if rid in open_now]
            if candidates:
                self._set_active_relay(candidates[0])
            previous_open = open_now
            time.sleep(0.08)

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

                fd = self._aplay.stdin.fileno()
                fcntl.fcntl(fd, 1031, 4096)  # F_SETPIPE_SZ
                # Nonblock: voller Pipe darf den Display-Prozess nicht ewig blockieren
                flags = fcntl.fcntl(fd, fcntl.F_GETFL)
                fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
            except Exception as e:  # pragma: no cover
                log.debug("aplay stdin flags: %s", e)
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

            with self._lock:
                file_hold = self._file_hold
            if file_hold or (not playing and not testing):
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
                self._write_aplay(pcm)
            except Exception as e:
                log.warning("ALSA Schreibfehler (Hotplug?): %s", e)
                self._error = str(e)
                self._last_device_ok = False
                self._close_aplay()
                time.sleep(0.5)

        self._close_aplay()

    def _write_aplay(self, pcm: bytes) -> None:
        """Nonblocking schreiben; bei vollem Pipe kurz warten, sonst aplay neu."""
        assert self._aplay is not None and self._aplay.stdin is not None
        fd = self._aplay.stdin.fileno()
        view = memoryview(pcm)
        offset = 0
        deadline = time.monotonic() + 0.35
        while offset < len(view):
            if self._stop.is_set():
                return
            try:
                n = os.write(fd, view[offset:])
                if n:
                    offset += n
                    continue
            except BlockingIOError:
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("aplay stdin voll / blockiert")
            ready, _, _ = select.select([], [fd], [], min(0.05, remaining))
            if not ready:
                raise TimeoutError("aplay stdin Timeout")
