#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP3-Wiedergabe auf ALSA (ffmpeg → PCM16 16 kHz mono) – blockiert Live-Audio."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .audio_devices import resolve_device

log = logging.getLogger("websdr.file_player")

SAMPLE_RATE = 16000


def _ffmpeg_bin() -> Optional[str]:
    return shutil.which("ffmpeg")


class FilePlayer:
    """Einzelne MP3-Datei abspielen; hält Live-Ausgabe währenddessen fest."""

    def __init__(self, live_sink: Any = None) -> None:
        self._live = live_sink
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._playing = False
        self._paused = False
        self._path = ""
        self._relay_id = ""
        self._start_s = 0.0
        self._position_s = 0.0
        self._duration_s = 0.0
        self._t0 = 0.0
        self._error = ""
        self._device = ""
        self._volume = 50
        self._muted = False
        self._auto_release = True
        # Callback bei natürlichem Ende: True = nächste Datei gestartet (kein Live-Resume)
        self._on_ended: Optional[Callable[[dict[str, Any]], bool]] = None
        # PCM-Ringpuffer für Display-Analyse (16 kHz mono s16le)
        self._anal_lock = threading.Lock()
        self._anal_buf = bytearray()
        self._anal_max = SAMPLE_RATE * 2 // 4  # ~0.25 s

    def attach_live(self, live_sink: Any) -> None:
        self._live = live_sink

    def peek_pcm(self, nbytes: int = 3072) -> bytes:
        """Letzte PCM-Bytes der laufenden Wiedergabe (für Audio-Analyse)."""
        n = max(0, int(nbytes))
        if n <= 0:
            return b""
        with self._anal_lock:
            if not self._anal_buf:
                return b""
            if len(self._anal_buf) <= n:
                return bytes(self._anal_buf)
            return bytes(self._anal_buf[-n:])

    def _clear_anal_buf(self) -> None:
        with self._anal_lock:
            self._anal_buf.clear()

    def _push_anal(self, chunk: bytes) -> None:
        if not chunk:
            return
        with self._anal_lock:
            self._anal_buf.extend(chunk)
            overflow = len(self._anal_buf) - self._anal_max
            if overflow > 0:
                del self._anal_buf[:overflow]

    def set_on_ended(self, cb: Optional[Callable[[dict[str, Any]], bool]]) -> None:
        self._on_ended = cb

    def configure(self, *, device: str = "", volume: int = 50) -> None:
        with self._lock:
            if device:
                self._device = str(device)
            self._volume = max(0, min(100, int(volume)))

    def set_volume(self, volume: int) -> None:
        with self._lock:
            self._volume = max(0, min(100, int(volume)))

    def set_mute(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)

    def status(self) -> dict[str, Any]:
        with self._lock:
            pos = self._position_s
            if self._playing and not self._paused and self._t0 > 0:
                pos = self._start_s + max(0.0, time.time() - self._t0)
            return {
                "playing": self._playing and not self._paused,
                "active": self._playing,
                "paused": self._paused,
                "path": self._path,
                "relay_id": self._relay_id,
                "position_s": pos,
                "duration_s": self._duration_s,
                "error": self._error,
            }

    def play(self, path: str | Path, *, start_s: float = 0.0, relay_id: str = "", duration_s: float = 0.0) -> bool:
        path = str(Path(path))
        if not path or not Path(path).is_file():
            self._error = "Datei fehlt"
            return False
        # Seek/Resume: Live nicht freigeben, solange File-Playback weitergeht
        self.stop(release_live=False)
        live = self._live
        if live is not None:
            try:
                live.suspend_for_file()
            except Exception as e:
                log.debug("suspend live: %s", e)
        with self._lock:
            self._path = path
            self._relay_id = str(relay_id or "")
            self._start_s = max(0.0, float(start_s))
            self._position_s = self._start_s
            self._duration_s = max(0.0, float(duration_s))
            self._paused = False
            self._playing = True
            self._auto_release = True
            self._error = ""
            self._stop.clear()
        self._clear_anal_buf()
        self._thread = threading.Thread(target=self._run, name="file-player", daemon=True)
        self._thread.start()
        return True

    def seek(self, position_s: float) -> bool:
        st = self.status()
        if not st.get("active") or not self._path:
            return False
        path = self._path
        rid = self._relay_id
        dur = self._duration_s
        self.stop(release_live=False)
        return self.play(path, start_s=max(0.0, float(position_s)), relay_id=rid, duration_s=dur)

    def pause(self) -> None:
        # ffmpeg-Pipe pausieren = Prozess stoppen und Position merken
        st = self.status()
        if not st.get("playing"):
            return
        pos = float(st.get("position_s") or 0)
        with self._lock:
            self._position_s = pos
            self._paused = True
            self._playing = True  # active but paused
            self._t0 = 0.0
        # _stop setzen, damit _run kein Auto-Next auslöst
        self._stop.set()
        self._kill_proc()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None
        self._clear_anal_buf()

    def resume(self) -> bool:
        st = self.status()
        if not st.get("active") or not st.get("paused"):
            return False
        return self.play(
            self._path,
            start_s=float(st.get("position_s") or 0),
            relay_id=str(st.get("relay_id") or ""),
            duration_s=float(st.get("duration_s") or 0),
        )

    def stop(self, *, release_live: bool = True) -> None:
        # _playing sofort aus → _run-finally startet kein Auto-Next
        with self._lock:
            self._auto_release = bool(release_live)
            self._playing = False
            self._paused = False
            self._t0 = 0.0
        self._stop.set()
        self._kill_proc()
        self._clear_anal_buf()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None
        with self._lock:
            if release_live:
                self._path = ""
                self._relay_id = ""
        if release_live and self._live is not None:
            try:
                self._live.resume_after_file()
            except Exception as e:
                log.debug("resume live: %s", e)

    def _kill_proc(self) -> None:
        p = self._proc
        self._proc = None
        if p is None:
            return
        try:
            p.terminate()
        except Exception:
            pass
        try:
            p.wait(timeout=1.0)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def _run(self) -> None:
        with self._lock:
            path = self._path
            start_s = self._start_s
            device = self._device
            volume = self._volume
            muted = self._muted
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            with self._lock:
                self._error = "ffmpeg fehlt"
                self._playing = False
            log.error("FilePlayer: ffmpeg nicht installiert")
            if self._live is not None:
                try:
                    self._live.resume_after_file()
                except Exception:
                    pass
            return
        resolved = resolve_device(device)
        if resolved is None:
            with self._lock:
                self._error = "Kein ALSA-Gerät"
                self._playing = False
            log.error("FilePlayer: kein ALSA-Gerät (%r)", device)
            if self._live is not None:
                try:
                    self._live.resume_after_file()
                except Exception:
                    pass
            return
        plug = resolved.stable_id
        natural_end = False
        # Lautstärke als ffmpeg volume filter
        gain = 0.0 if muted or volume <= 0 else (volume / 100.0) ** 1.5
        vol_f = f"volume={gain:.4f}"
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-i",
            path,
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-f",
            "s16le",
            "-af",
            vol_f,
            "-acodec",
            "pcm_s16le",
            "pipe:1",
        ]
        aplay_cmd = [
            "aplay",
            "-q",
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(SAMPLE_RATE),
            "-D",
            plug,
        ]
        try:
            ff = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            ap = subprocess.Popen(
                aplay_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._proc = ap
            with self._lock:
                self._t0 = time.time()

            def _tee() -> None:
                out = ff.stdout
                inp = ap.stdin
                if out is None or inp is None:
                    return
                try:
                    while not self._stop.is_set():
                        chunk = out.read(4096)
                        if not chunk:
                            break
                        self._push_anal(chunk)
                        try:
                            inp.write(chunk)
                        except BrokenPipeError:
                            break
                finally:
                    try:
                        inp.close()
                    except Exception:
                        pass
                    try:
                        out.close()
                    except Exception:
                        pass

            tee = threading.Thread(target=_tee, name="file-player-tee", daemon=True)
            tee.start()
            # Nur natürliches Dateiende → Auto-Next; Stop/Pause setzen _stop
            natural_end = False
            while True:
                if self._stop.is_set():
                    natural_end = False
                    break
                if ap.poll() is not None:
                    natural_end = True
                    break
                time.sleep(0.05)
            self._stop.set()
            self._kill_proc()
            try:
                tee.join(timeout=0.5)
            except Exception:
                pass
            try:
                ff.terminate()
                ff.wait(timeout=0.5)
            except Exception:
                try:
                    ff.kill()
                except Exception:
                    pass
            self._clear_anal_buf()
        except FileNotFoundError as e:
            natural_end = False
            with self._lock:
                self._error = "ffmpeg/aplay fehlt"
                self._playing = False
            log.error("FilePlayer: Binary fehlt: %s", e)
        except Exception as e:
            natural_end = False
            with self._lock:
                self._error = str(e)
                self._playing = False
            log.warning("FilePlayer: %s", e)
        finally:
            release = False
            ended_info: Optional[dict[str, Any]] = None
            with self._lock:
                if natural_end and self._playing and not self._paused:
                    ended_info = {
                        "path": self._path,
                        "relay_id": self._relay_id,
                        "position_s": self._start_s + max(0.0, time.time() - self._t0) if self._t0 else self._position_s,
                        "duration_s": self._duration_s,
                    }
                    self._playing = False
                    self._paused = False
                    self._t0 = 0.0
                    self._path = ""
                    self._relay_id = ""
                    release = bool(self._auto_release)
                elif not natural_end:
                    # Stop/Pause: Zustand kommt von außen; kein Auto-Next
                    pass
            continued = False
            if release and ended_info is not None and self._on_ended is not None:
                try:
                    continued = bool(self._on_ended(ended_info))
                except Exception as e:
                    log.debug("on_ended: %s", e)
                    continued = False
            if release and not continued and self._live is not None:
                try:
                    self._live.resume_after_file()
                except Exception:
                    pass
