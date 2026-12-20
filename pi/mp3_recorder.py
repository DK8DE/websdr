#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MP3-Aufnahme eines Relaiskanals.

Start bei Squelch-Öffnen (inkl. Vorlaufpuffer), Ende nach Squelch-Zu + Nachlauf.
Kodierung über lame (CLI). Metadaten als JSON-Sidecar.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue
from typing import Optional

import numpy as np

from app_log import get_logger  # noqa: E402
from mp3_check import probe_mp3, quarantine  # noqa: E402
from waveform import waveform_from_pcm_bytes  # noqa: E402

log = get_logger("RECORDER")


@dataclass
class RecordingMeta:
    """Metadaten zu einer abgeschlossenen Aufnahme (siehe PROJEKT.md)."""

    relay_id: str
    relay_name: str
    frequency_hz: float
    start_utc: str
    end_utc: str
    duration_s: float
    filename: str
    sample_rate: int
    bitrate_kbps: int
    waveform_file: str = ""

    def to_dict(self, *, extra: Optional[dict] = None) -> dict:
        d = {
            "relay_id": self.relay_id,
            "relay_name": self.relay_name,
            "frequency_hz": self.frequency_hz,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "duration_s": round(self.duration_s, 3),
            "filename": self.filename,
            "sample_rate": self.sample_rate,
            "bitrate_kbps": self.bitrate_kbps,
            "waveform_file": self.waveform_file,
        }
        if extra:
            for k, v in extra.items():
                if v is not None and v != "":
                    d[k] = v
        return d


@dataclass
class Mp3Recorder:
    """
    Ein Recorder pro Kanal.

    Audio als float oder int16 übergeben; intern int16 PCM → lame → MP3.
    """

    relay_id: str
    relay_name: str
    frequency_hz: float
    outdir: Path
    sample_rate: int = 16000
    bitrate_kbps: int = 32
    # NFM-Demod liefert Winkel ~±π; zu hoher Scale → Soft-Clip/Übersteuerung
    # (Live + MP3). Default konservativer; konfigurierbar unter audio.nfm_audio_scale.
    audio_scale: float = 6.5e3
    # Reine Rausch-Clips vor lame verwerfen (abschaltbar im SDR-Tab)
    discard_noise_only: bool = True
    # Lange Durchgänge in Segmente teilen (Minuten). 0 = aus.
    split_minutes: float = 5.0
    # Zusatzfelder im JSON-Sidecar (z. B. fmnet: tg, talker_call)
    meta_extra: Optional[dict] = None

    _active: bool = False
    _pcm: bytearray = field(default_factory=bytearray)
    _start_ts: float = 0.0
    _start_utc: str = ""

    @property
    def active(self) -> bool:
        return self._active

    def _split_max_bytes(self) -> int:
        mins = float(self.split_minutes or 0)
        if mins <= 0:
            return 0
        # int16 mono → 2 Byte/Sample
        return int(mins * 60.0 * self.sample_rate) * 2

    def start(self, prebuffer: Optional[np.ndarray] = None) -> None:
        """Neue Aufnahme beginnen; optional Vorlauf anhängen."""
        if self._active:
            self.finish()
        self._pcm = bytearray()
        self._start_ts = time.time()
        self._start_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self._active = True
        if prebuffer is not None and prebuffer.size:
            self.write(prebuffer)

    def write(self, audio: np.ndarray) -> None:
        """Audio-Block anhängen (float Demod oder int16)."""
        if not self._active or audio is None or len(audio) == 0:
            return
        a = np.asarray(audio)
        if np.issubdtype(a.dtype, np.floating):
            # Soft-Knee statt Hard-Clip: Rauschen/starke FM nicht als Rechteck
            y = a.astype(np.float32, copy=False) * np.float32(self.audio_scale)
            lim = np.float32(28000.0)
            y = lim * np.tanh(y / lim)
            pcm = np.clip(y, -32767, 32767).astype(np.int16)
        else:
            pcm = np.clip(a, -32767, 32767).astype(np.int16)
        self._pcm.extend(pcm.tobytes())
        self._maybe_split()

    def _maybe_split(self) -> None:
        """Bei langem OPEN: Segment abschließen und nahtlos weitermachen."""
        max_b = self._split_max_bytes()
        if max_b <= 0 or not self._active:
            return
        # Mehrere Segmente möglich, wenn ein Write-Block sehr groß wäre
        while self._active and len(self._pcm) >= max_b:
            chunk = bytes(self._pcm[:max_b])
            rest = self._pcm[max_b:]
            dur_s = (len(chunk) / 2) / float(self.sample_rate)
            end_utc = _shift_utc(self._start_utc, dur_s)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            job = _FinishJob(
                relay_id=self.relay_id,
                relay_name=self.relay_name,
                frequency_hz=self.frequency_hz,
                outdir=self.outdir,
                sample_rate=self.sample_rate,
                bitrate_kbps=self.bitrate_kbps,
                discard_noise_only=bool(self.discard_noise_only),
                pcm=chunk,
                start_utc=self._start_utc,
                end_utc=end_utc,
                stamp=stamp,
            )
            _submit(job)
            log.info(
                "%s: Split nach %.1f min → Segment gespeichert, Aufnahme läuft weiter",
                self.relay_name,
                float(self.split_minutes),
            )
            self._pcm = bytearray(rest)
            self._start_ts = time.time()
            self._start_utc = end_utc

    def finish(self) -> None:
        """Aufnahme abschließen; Kodierung läuft im Hintergrund-Thread."""
        if not self._active:
            return None
        self._active = False
        if len(self._pcm) < self.sample_rate:  # < 1 s verwerfen
            self._pcm = bytearray()
            return None

        job = _FinishJob(
            relay_id=self.relay_id,
            relay_name=self.relay_name,
            frequency_hz=self.frequency_hz,
            outdir=self.outdir,
            sample_rate=self.sample_rate,
            bitrate_kbps=self.bitrate_kbps,
            discard_noise_only=bool(self.discard_noise_only),
            pcm=bytes(self._pcm),
            start_utc=self._start_utc,
            end_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            meta_extra=dict(self.meta_extra) if self.meta_extra else None,
        )
        self._pcm = bytearray()
        _submit(job)
        return None


@dataclass
class _FinishJob:
    relay_id: str
    relay_name: str
    frequency_hz: float
    outdir: Path
    sample_rate: int
    bitrate_kbps: int
    pcm: bytes
    start_utc: str
    end_utc: str
    stamp: str
    discard_noise_only: bool = True
    meta_extra: Optional[dict] = None


_jobs: "Queue[Optional[_FinishJob]]" = Queue()
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()


def _submit(job: _FinishJob) -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_worker_loop, name="mp3-encode", daemon=True)
            _worker.start()
    _jobs.put(job)


def _worker_loop() -> None:
    while True:
        job = _jobs.get()
        try:
            if job is None:
                return
            _encode(job)
        except Exception as exc:  # noqa: BLE001
            print(f"[rec] Fehler beim Abschließen: {exc}")
        finally:
            _jobs.task_done()


def wait_for_pending() -> None:
    """Beim Beenden: offene Kodierungen abarbeiten."""
    _jobs.join()


def _trim_silence(
    pcm: bytes, sample_rate: int, silence_rms: float = 400.0, pad_s: float = 0.12
) -> tuple[bytes, float, float]:
    """
    Stille und Nachlauf-Rauschen abschneiden.

    NFM: Gespräch = Quieting (leise), Idle/Nachlauf = Rauschen (laut).
    - vorne/hinten: reine Stille (Nullen vom Hang) weg
    - hinten zusätzlich: laute Rauschfenster (Nachlauf) weg
    Liefert (pcm, vorne_abgeschnitten_s, hinten_abgeschnitten_s).
    """
    samples = np.frombuffer(pcm, dtype=np.int16)
    if samples.size < sample_rate // 5:
        return pcm, 0.0, 0.0
    win = max(1, sample_rate // 50)  # 20-ms-Fenster
    n = (len(samples) // win) * win
    frames = samples[:n].reshape(-1, win).astype(np.float32)
    rms = np.sqrt(np.mean(frames * frames, axis=1))

    # 1) Stille (sehr leise / Nullen vom Hang) am Rand entfernen
    not_silent = rms > silence_rms
    if not np.any(not_silent):
        return b"", 0.0, float(len(samples) / sample_rate)
    first = int(np.argmax(not_silent))
    last = len(not_silent) - 1 - int(np.argmax(not_silent[::-1]))

    # 2) Nachlauf-Rauschen (NFM): Gespräch = Quieting = leise, Idle = laut.
    #    Schwelle am unteren Teil der aktiven Fenster – nicht am 85%-Peak,
    #    sonst bleibt typisches Endrauschen unter dem Peak stehen.
    body = rms[first : last + 1]
    min_noise_frames = max(1, int(0.25 * sample_rate / win))
    active = body[body > silence_rms]
    if active.size > min_noise_frames + 5:
        quiet_ref = float(np.percentile(active, 40))
        noise_thr = max(silence_rms * 5.0, quiet_ref * 2.2)
        k = last
        while k > first and rms[k] >= noise_thr:
            k -= 1
        if last - k >= min_noise_frames:
            last = k

    pad = max(0, int(pad_s * sample_rate / win))
    first = max(0, first - pad)
    last = min(len(rms) - 1, last + pad)
    if last < first:
        return b"", 0.0, float(len(samples) / sample_rate)
    out = samples[first * win : (last + 1) * win]
    lead_s = first * win / sample_rate
    trail_s = (len(samples) - (last + 1) * win) / sample_rate
    return out.tobytes(), lead_s, trail_s


def _shift_utc(utc: str, delta_s: float) -> str:
    """ISO-UTC-Zeitstempel um delta_s verschieben."""
    try:
        dt = datetime.fromisoformat(utc.replace("Z", "+00:00"))
    except ValueError:
        return utc
    from datetime import timedelta

    return (dt + timedelta(seconds=delta_s)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _is_noise_only(pcm: bytes, sample_rate: int) -> bool:
    """
    True, wenn die PCM fast nur Idle-Rauschen enthält (kein Quieting).

    NFM: Träger → Hochton-Rauschen sinkt. Reine False-OPEN-Clips bleiben
    durchgehend laut im Hochton – die verwerfen wir vor lame.
    """
    samples = np.frombuffer(pcm, dtype=np.int16)
    n_samp = int(samples.size)
    if n_samp < sample_rate:  # < 1 s
        return True
    # float-Demod-Skala ist weg; int16 nutzen – 2× Diff wie AudioSquelch
    x = samples.astype(np.float32)
    win = max(1, sample_rate // 50)  # 20 ms
    n = (n_samp // win) * win
    if n < win * 10:
        return True
    frames = x[:n].reshape(-1, win)
    # Hochton-RMS je Fenster (2. Differenz)
    d2 = frames[:, 2:] - 2.0 * frames[:, 1:-1] + frames[:, :-2]
    hp = np.sqrt(np.mean(d2 * d2, axis=1))
    if hp.size < 8:
        return True
    # Robustes Idle: oberes Perzentil; Quieting = deutlich darunter
    idle = float(np.percentile(hp, 75))
    if idle <= 1e-6:
        return True
    quiet_thr = idle * 0.85
    quiet_frac = float(np.mean(hp < quiet_thr))
    # Wenig Quieting → praktisch nur Rauschen
    return quiet_frac < 0.12


def _encode(job: _FinishJob) -> Optional[RecordingMeta]:
    pcm, lead_s, trail_s = _trim_silence(job.pcm, job.sample_rate)
    min_bytes = int(job.sample_rate * 1.5) * 2  # < ~1,5 s nach Trimmen
    if len(pcm) < min_bytes:
        log.info("%s: nach Stille-Trim zu kurz, verworfen", job.relay_name)
        return None
    if job.discard_noise_only and _is_noise_only(pcm, job.sample_rate):
        log.info("%s: nur Rauschen, verworfen", job.relay_name)
        return None
    if lead_s > 0.05 or trail_s > 0.05:
        log.info(
            "%s: Stille abgeschnitten vorne %.1fs hinten %.1fs",
            job.relay_name,
            lead_s,
            trail_s,
        )
    start_utc = _shift_utc(job.start_utc, lead_s) if lead_s > 0.05 else job.start_utc
    end_utc = _shift_utc(job.end_utc, -trail_s) if trail_s > 0.05 else job.end_utc
    duration_s = len(pcm) / 2 / job.sample_rate
    base = f"{job.relay_id}_{job.stamp}"
    # Layout: recordings/<relay>/<YYYY-MM-DD>/ – kein riesiges flaches Verzeichnis
    rel_dir = f"{job.relay_id}/{start_utc[:10]}"
    rec_dir = job.outdir / rel_dir
    rec_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = rec_dir / f"{base}.mp3"
    json_path = rec_dir / f"{base}.json"

    # nice 5: über Whisper (15), unter Demod (0/-5); q7 reicht bei 32 kbps
    cmd = [
        "nice",
        "-n",
        "5",
        "lame",
        "--quiet",
        "-q",
        "7",
        "-r",
        "-s",
        str(job.sample_rate / 1000.0),  # kHz
        "--bitwidth",
        "16",
        "-m",
        "m",
        "--signed",
        "--little-endian",
        "-b",
        str(job.bitrate_kbps),
        "-",
        str(mp3_path),
    ]
    try:
        subprocess.run(cmd, input=pcm, check=True, capture_output=True)
    except FileNotFoundError:
        log.error("lame nicht gefunden – bitte installieren: sudo apt install lame")
        return None
    except subprocess.CalledProcessError as exc:
        log.error("lame Fehler: %s", exc.stderr.decode(errors="replace"))
        return None

    check = probe_mp3(mp3_path, expected_duration_s=duration_s)
    if not check.ok:
        log.error(
            "%s: MP3-Prüfung fehlgeschlagen (%s) – %s",
            job.relay_name,
            check.reason,
            mp3_path.name,
        )
        try:
            quarantine(mp3_path, check.reason, job.outdir / "bad")
        except OSError as exc:
            log.error("Quarantäne fehlgeschlagen: %s", exc)
            mp3_path.unlink(missing_ok=True)
        return None

    wf_name = f"{base}.waveform.json"
    wf_path = rec_dir / wf_name
    try:
        wf = waveform_from_pcm_bytes(pcm, job.sample_rate, wf_path)
        log.debug("Waveform: %s (%s Punkte)", wf_name, wf.get("points", 0))
    except Exception as exc:  # noqa: BLE001
        log.warning("Waveform fehlgeschlagen: %s", exc)
        wf_name = ""

    meta = RecordingMeta(
        relay_id=job.relay_id,
        relay_name=job.relay_name,
        frequency_hz=job.frequency_hz,
        start_utc=start_utc,
        end_utc=end_utc,
        duration_s=duration_s,
        filename=mp3_path.name,
        sample_rate=job.sample_rate,
        bitrate_kbps=job.bitrate_kbps,
        waveform_file=wf_name,
    )
    sidecar = meta.to_dict(extra=job.meta_extra)
    json_path.write_text(
        json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    log.info("%s: %s (%.1fs, %s Byte)", job.relay_name, mp3_path.name, duration_s, check.size)

    # Katalog (SQLite): Aufnahme + Zustellzeilen – der Upload-Dienst scannt nichts mehr
    try:
        import db

        db.register_recording(
            sidecar,
            meta_name=json_path.name,
            rel_dir=rel_dir,
            size=int(check.size or 0),
        )
        # Transkript-Warteschlange (asynchroner Worker)
        try:
            from config_loader import load_config
            from transcripts import transcript_cfg

            raw_cfg = load_config().raw
            tcfg = transcript_cfg(raw_cfg)
            if tcfg.get("enabled"):
                from transcripts import relay_wants_transcript

                stem = Path(json_path).stem
                if not relay_wants_transcript(raw_cfg, job.relay_id):
                    db.enqueue_transcript(
                        stem,
                        duration_s=float(duration_s or 0),
                        min_duration_s=float(tcfg.get("min_duration_s") or 2.5),
                        skip_reason="Relais: Transkript aus",
                    )
                else:
                    db.enqueue_transcript(
                        stem,
                        duration_s=float(duration_s or 0),
                        min_duration_s=float(tcfg.get("min_duration_s") or 2.5),
                    )
        except Exception as tr_exc:  # noqa: BLE001
            log.debug("Transkript-Enqueue: %s", tr_exc)
    except Exception as exc:  # noqa: BLE001
        log.error("Katalog-Eintrag fehlgeschlagen (Rescan holt nach): %s", exc)

    try:
        from json_index import update_index_after_recording

        update_index_after_recording(json_path)
    except Exception as exc:  # noqa: BLE001
        log.error("Index-Update fehlgeschlagen: %s", exc)

    return meta

