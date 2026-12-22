#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transkript-Hilfen: Config, Sidecar, whisper.cpp-Aufruf."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from runtime_home import HOME

log = logging.getLogger("websdr.transcripts")

_PROG_RE = re.compile(r"progress\s*[:=]\s*(\d{1,3})\s*%", re.IGNORECASE)
_PROG_KV = "tr_prog:"  # + stem


def _subprocess_hidden_kwargs() -> dict[str, Any]:
    """Unter Windows kein Konsolenfenster (PC-GUI / frozen)."""
    if os.name != "nt":
        return {}
    return {
        "creationflags": int(
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    }

DEFAULT_VAD: dict[str, Any] = {
    "enabled": True,
    "prefilter": True,
    # Weich für NFM/Dialekt: 0.42 + Silero hat echte Durchgänge als „kein Sprache“ verworfen
    "threshold": 0.32,
    "min_speech_ms": 100,
    "min_silence_ms": 400,
    "speech_pad_ms": 400,
    "no_speech_thold": 0.55,
    "suppress_nst": False,
    "sweep_batch": 20,
    # Extra-Kern: parallel Schrott aussortieren (kurze Dateien), Whisper bleibt bei threads_max
    "sorter": True,
    # Nur kurze Clips (Squelch-Müll); ≥ ~1,5 Min / 5-Min-Splits → direkt Whisper
    "sorter_max_duration_s": 90.0,
    "model_path": str(HOME / "models" / "ggml-silero-v6.2.0.bin"),
}

TRANSCRIPT_MODES = ("local", "remote")

DEFAULT_CFG: dict[str, Any] = {
    "enabled": False,
    # local = Whisper auf dem Pi; remote = nur Queue, Transkription per PC-GUI
    "mode": "local",
    "engine": "whisper_cpp",
    "model": "base",
    "language": "de",
    "min_duration_s": 2.5,
    "threads": 2,
    # Dynamisch: bei großer Warteschlange und ruhigem Empfang bis threads_max
    "dynamic": False,
    "threads_max": 3,
    "dynamic_pending": 8,
    "nice": 15,
    "binary": str(HOME / "bin" / "whisper-cli.sh"),
    "model_path": str(HOME / "models" / "ggml-base.bin"),
    "publish": False,
    "vad": dict(DEFAULT_VAD),
    "backfill": {"enabled": True, "batch_size": 30, "order": "newest"},
    "live": {"enabled": False, "engine": "vosk", "model_path": ""},
}

# Relais ohne explizites Feld → Transkript an
RELAY_TRANSCRIPT_DEFAULT = True


def transcript_cfg(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    block = dict(DEFAULT_CFG)
    if isinstance(raw, dict):
        src = raw.get("transcript") if "transcript" in raw else raw
        if isinstance(src, dict):
            block.update(
                {
                    k: src[k]
                    for k in src
                    if k in DEFAULT_CFG or k in ("backfill", "live", "vad")
                }
            )
            if isinstance(src.get("backfill"), dict):
                bf = dict(DEFAULT_CFG["backfill"])
                bf.update(src["backfill"])
                block["backfill"] = bf
            if isinstance(src.get("live"), dict):
                lv = dict(DEFAULT_CFG["live"])
                lv.update(src["live"])
                block["live"] = lv
            vd0 = dict(DEFAULT_VAD)
            if isinstance(src.get("vad"), dict):
                vd0.update(src["vad"])
            block["vad"] = vd0
    model = str(block.get("model") or "base").strip().lower() or "base"
    if model not in ("tiny", "base", "small", "medium"):
        model = "base"
    block["model"] = model
    mp_raw = str(block.get("model_path") or "").strip()
    mp = Path(mp_raw).expanduser() if mp_raw else (HOME / "models" / f"ggml-{model}.bin")
    # Konventioneller Pfad unter models/ggml-*.bin folgt dem Modellnamen
    try:
        models_dir = (HOME / "models").resolve()
    except OSError:
        models_dir = HOME / "models"
    if mp.parent.resolve() == models_dir and mp.name.startswith("ggml-"):
        mp = HOME / "models" / f"ggml-{model}.bin"
    # Fehlendes Modell → vorhandenes Fallback (oft nur base installiert)
    if not mp.is_file():
        for cand in (model, "base", "small", "tiny", "medium"):
            p = HOME / "models" / f"ggml-{cand}.bin"
            if p.is_file():
                model = cand
                mp = p
                break
    block["model"] = model
    block["model_path"] = str(mp)
    block["min_duration_s"] = float(block.get("min_duration_s") or 2.5)
    block["threads"] = max(1, min(4, int(block.get("threads") or 2)))
    block["dynamic"] = bool(block.get("dynamic"))
    try:
        t_max = int(block.get("threads_max") or 4)
    except (TypeError, ValueError):
        t_max = 4
        block["threads_max"] = max(block["threads"], min(4, t_max))
    try:
        pend = int(block.get("dynamic_pending") or 8)
    except (TypeError, ValueError):
        pend = 8
    block["dynamic_pending"] = max(2, min(200, pend))
    block["nice"] = max(0, min(19, int(block.get("nice") or 15)))
    block["enabled"] = bool(block.get("enabled"))
    mode = str(block.get("mode") or "local").strip().lower() or "local"
    block["mode"] = mode if mode in TRANSCRIPT_MODES else "local"
    lang = str(block.get("language") or "de").strip().lower() or "de"
    if lang not in ("de", "en", "auto", "fr", "nl", "it", "es", "pl", "cs"):
        lang = "de"
    block["language"] = lang
    vd = dict(DEFAULT_VAD)
    if isinstance(block.get("vad"), dict):
        vd.update(block["vad"])
    vd["enabled"] = bool(vd.get("enabled", True))
    vd["prefilter"] = bool(vd.get("prefilter", True))
    try:
        vd["threshold"] = max(0.15, min(0.95, float(vd.get("threshold") or 0.32)))
    except (TypeError, ValueError):
        vd["threshold"] = 0.32
    try:
        vd["min_speech_ms"] = max(80.0, min(5000.0, float(vd.get("min_speech_ms") or 100)))
    except (TypeError, ValueError):
        vd["min_speech_ms"] = 100.0
    try:
        vd["min_silence_ms"] = max(50.0, min(2000.0, float(vd.get("min_silence_ms") or 400)))
    except (TypeError, ValueError):
        vd["min_silence_ms"] = 400.0
    try:
        vd["speech_pad_ms"] = max(0.0, min(1000.0, float(vd.get("speech_pad_ms") or 400)))
    except (TypeError, ValueError):
        vd["speech_pad_ms"] = 400.0
    try:
        # Höher = seltener als „kein Sprache“ verwerfen
        vd["no_speech_thold"] = max(0.1, min(0.95, float(vd.get("no_speech_thold") or 0.55)))
    except (TypeError, ValueError):
        vd["no_speech_thold"] = 0.55
    vd["suppress_nst"] = bool(vd.get("suppress_nst", False))
    try:
        vd["sweep_batch"] = max(0, min(100, int(vd.get("sweep_batch") or 20)))
    except (TypeError, ValueError):
        vd["sweep_batch"] = 20
    vd["sorter"] = bool(vd.get("sorter", True))
    try:
        vd["sorter_max_duration_s"] = max(
            15.0, min(240.0, float(vd.get("sorter_max_duration_s") or 90))
        )
    except (TypeError, ValueError):
        vd["sorter_max_duration_s"] = 90.0
    vmp = str(vd.get("model_path") or "").strip()
    vd["model_path"] = str(
        Path(vmp).expanduser() if vmp else (HOME / "models" / "ggml-silero-v6.2.0.bin")
    )
    block["vad"] = vd
    return block


def transcript_mode(cfg: dict[str, Any] | None = None) -> str:
    """local | remote – aus normalisierter transcript_cfg."""
    if cfg is None:
        return "local"
    mode = str(cfg.get("mode") or "local").strip().lower()
    return mode if mode in TRANSCRIPT_MODES else "local"


def transcript_queue_enabled(cfg: dict[str, Any] | None = None) -> bool:
    """Jobs einreihen (Relais-Auswahl) – lokal und remote."""
    return bool((cfg or {}).get("enabled"))


def transcript_local_worker_enabled(cfg: dict[str, Any] | None = None) -> bool:
    """Lokaler whisper.cpp-Dienst soll laufen."""
    return transcript_queue_enabled(cfg) and transcript_mode(cfg) == "local"


def transcript_hold_ramdisk(cfg: dict[str, Any] | None = None) -> bool:
    """Offene Jobs (pending/running): MP3 auf Ramdisk halten – Pi-Whisper und PC-GUI."""
    return transcript_queue_enabled(cfg)


def _vad_probe_model(cfg: dict[str, Any]) -> Optional[Path]:
    """Kleinstes verfügbares Whisper-Modell nur für Silero-VAD-Confirm (tiny zuerst)."""
    models = HOME / "models"
    for name in ("ggml-tiny.bin", "ggml-base.bin"):
        p = models / name
        try:
            if p.is_file() and p.stat().st_size > 1_000_000:
                return p
        except OSError:
            continue
    mp = Path(str(cfg.get("model_path") or "")).expanduser()
    try:
        if mp.is_file() and mp.stat().st_size > 1_000_000:
            return mp
    except OSError:
        pass
    return None


def _silero_confirm_speech(wav: Path, cfg: dict[str, Any]) -> tuple[str, str]:
    """
    Silero-VAD über whisper-cli (ohne teures small-Modell).
    Rückgabe: speech|skip|unavailable|error + Detail.
    Bei erkannter Sprache wird der Prozess nach dem VAD-Log abgebrochen (kein ASR).
    """
    vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
    vad_model = resolve_vad_model(cfg)
    if vad_model is None:
        return "unavailable", "kein Silero-Modell"
    binary = resolve_whisper_binary(cfg)
    if not binary:
        return "unavailable", "kein whisper-cli"
    model = _vad_probe_model(cfg)
    if model is None:
        return "unavailable", "kein Whisper-Modell für VAD"
    lang = str(cfg.get("language") or "de").strip() or "de"
    thr = float(vd.get("threshold") or 0.42)
    ms = int(float(vd.get("min_speech_ms") or 150))
    sil = int(float(vd.get("min_silence_ms") or 400))
    pad = int(float(vd.get("speech_pad_ms") or 400))
    seg_re = re.compile(
        r"Final speech segments after filtering:\s*(\d+)", re.IGNORECASE
    )
    with tempfile.TemporaryDirectory(prefix="websdr-silero-") as tmp:
        out_base = Path(tmp) / "out"
        cmd = [
            binary,
            "-m",
            str(model),
            "-f",
            str(wav),
            "-l",
            lang,
            "-t",
            "1",
            "-nt",
            "-oj",
            "-of",
            str(out_base),
            "--vad",
            "-vm",
            str(vad_model),
            "-vt",
            f"{thr:.2f}",
            "-vspd",
            str(ms),
            "-vsd",
            str(sil),
            "-vp",
            str(pad),
        ]
        if bool(vd.get("suppress_nst", False)):
            cmd.append("-sns")
        # Line-Buffering falls stdbuf vorhanden (VAD-Zeile früh lesen)
        if shutil.which("stdbuf"):
            cmd = ["stdbuf", "-oL", "-eL", *cmd]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                **_subprocess_hidden_kwargs(),
            )
        except OSError as exc:
            return "error", f"whisper start: {exc}"
        stderr_chunks: list[str] = []
        n_segs: Optional[int] = None
        try:
            assert proc.stderr is not None
            deadline = time.time() + 90.0
            while True:
                if time.time() > deadline:
                    proc.kill()
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    return "error", "Silero Timeout"
                line = proc.stderr.readline()
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                stderr_chunks.append(line)
                m = seg_re.search(line)
                if m:
                    n_segs = int(m.group(1))
                    if n_segs > 0:
                        # Sprache erkannt → ASR nicht nötig für den Sorter
                        proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                        return "speech", f"Silero {n_segs} Segmente"
                    # 0 Segmente: Prozess kurz auslaufen lassen (kein Encode)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                return "error", "Silero Timeout"
        except Exception as exc:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:
                pass
            return "error", f"Silero: {exc}"

        err_txt = "".join(stderr_chunks) + (proc.stderr.read() if proc.stderr else "")
        if n_segs is None:
            m2 = seg_re.search(err_txt)
            if m2:
                n_segs = int(m2.group(1))
        if n_segs is not None:
            if n_segs <= 0:
                return "skip", "kein Sprache (Silero)"
            return "speech", f"Silero {n_segs} Segmente"

        # Fallback: leeres JSON = kein Sprache
        js = out_base.with_suffix(".json")
        if not js.is_file():
            alt = Path(str(out_base) + ".json")
            js = alt if alt.is_file() else js
        if js.is_file():
            try:
                text, segs = _parse_whisper_json(js)
                if not text and not segs:
                    return "skip", "kein Sprache (Silero)"
                return "speech", "ok"
            except Exception as exc:  # noqa: BLE001
                return "error", f"Silero JSON: {exc}"
        if proc.returncode not in (0, None, -9, 9):
            return "error", (err_txt or "Silero fehlgeschlagen")[:200]
        # Unklar → Whisper entscheiden lassen
        return "speech", "Silero unklar"


def vad_precheck_mp3(mp3: Path, cfg: dict[str, Any]) -> tuple[str, str]:
    """
    Speech-Check vor Whisper: schneller Heuristik-Gate, danach Silero-Confirm.
    Rückgabe: (status, detail) mit status in speech|skip|error.
    """
    mp3 = Path(mp3)
    if not mp3.is_file():
        return "error", "MP3 fehlt"
    vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
    if not bool(vd.get("enabled", True)) or not bool(vd.get("prefilter", True)):
        return "speech", "vad aus"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "error", "ffmpeg fehlt"
    with tempfile.TemporaryDirectory(prefix="websdr-vad-") as tmp:
        wav = Path(tmp) / "audio.wav"
        try:
            r = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(mp3),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "wav",
                    str(wav),
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
                **_subprocess_hidden_kwargs(),
            )
        except subprocess.TimeoutExpired:
            return "error", "ffmpeg Timeout"
        if r.returncode != 0 or not wav.is_file():
            return "error", (r.stderr or "ffmpeg fehlgeschlagen")[:200]
        try:
            from speech_gate import probe_speech

            gate = probe_speech(
                wav,
                min_speech_ms=float(vd.get("min_speech_ms") or 250),
                threshold=float(vd.get("threshold") or 0.55),
            )
        except Exception as exc:  # noqa: BLE001
            gate = {"speech": True, "reason": f"gate-error ({exc})"}
        if not gate.get("speech"):
            return "skip", str(gate.get("reason") or "kein Sprache")

        # Heuristik oft zu freigiebig bei FM-Rauschen → Silero bestätigt
        st, detail = _silero_confirm_speech(wav, cfg)
        if st == "skip":
            return "skip", detail
        if st == "error":
            log.warning("Silero-Confirm: %s – weiter an Whisper", detail)
            return "speech", detail
        if st == "unavailable":
            return "speech", str(gate.get("reason") or "ok")
        return "speech", detail


def resolve_vad_model(cfg: dict[str, Any]) -> Optional[Path]:
    """Pfad zum Silero-VAD-Modell, wenn vorhanden."""
    vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
    p = Path(str(vd.get("model_path") or "")).expanduser()
    if p.is_file() and p.stat().st_size > 10_000:
        return p
    fallback = HOME / "models" / "ggml-silero-v6.2.0.bin"
    if fallback.is_file() and fallback.stat().st_size > 10_000:
        return fallback
    return None


def rx_recording_busy(*, timeout: float = 1.5) -> bool:
    """
    True wenn gerade eine Aufnahme läuft (CPU/USB kritisch).

    Nicht: bloßes Squelch-open oder Live-Listener. Das lokale Display hält oft
    dauerhaft Streams offen – sonst bleibt Whisper für immer bei Ziel=0.
    """
    import json
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:8090/status", timeout=timeout) as resp:
            hub = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return False
    for ch in (hub.get("channels") or {}).values():
        if isinstance(ch, dict) and ch.get("recording"):
            return True
    return False


def desired_transcript_slots(
    cfg: dict[str, Any],
    *,
    pending: int,
    recording_busy: bool,
    load1: Optional[float] = None,
    cpu_count: Optional[int] = None,
) -> int:
    """
    Ziel-Parallelität: Basis=threads, bei dynamic+Warteschlange bis threads_max.
    Empfang/Live und hohe Load haben Vorrang – sonst stirbt der RTL-USB-Stick.
    """
    base = max(1, min(4, int(cfg.get("threads") or 2)))
    try:
        if load1 is None:
            load1 = os.getloadavg()[0]
    except Exception:
        load1 = None
    try:
        if cpu_count is None:
            cpu_count = max(1, (os.cpu_count() or 1))
    except Exception:
        cpu_count = 1
    pend = int(pending or 0)
    # Während Aufnahme: max. 1 Slot (Stau abbauen), nie volle Parallelität
    if recording_busy:
        if pend <= 0:
            return 0
        if load1 is not None and cpu_count and float(load1) >= max(1.6, float(cpu_count) * 0.75):
            return 0
        return 1
    # Harte Bremse: bei Volllast nichts Neues starten
    if load1 is not None and cpu_count and float(load1) >= max(1.8, float(cpu_count) * 0.85):
        return 0
    if not cfg.get("dynamic"):
        return base
    # Pi ≤4 Kerne: nie mehr als 2 Whisper gleichzeitig
    hi = max(base, min(2 if cpu_count <= 4 else 4, int(cfg.get("threads_max") or 4)))
    thresh = max(2, int(cfg.get("dynamic_pending") or 8))
    if pend < thresh:
        return base
    if load1 is not None and cpu_count and float(load1) >= max(1.2, float(cpu_count) * 0.55):
        return base
    return hi


def _system_load_high(*, floor: float = 1.5) -> bool:
    try:
        load1 = float(os.getloadavg()[0])
        cpus = max(1, (os.cpu_count() or 1))
        return load1 >= max(floor, cpus * 0.7)
    except Exception:
        return False


def relay_wants_transcript(raw: Optional[dict[str, Any]], relay_id: str) -> bool:
    """Pro Relais: Ausgabe (`transcript`) und Eingabe (`transcript_input`) getrennt.

    Default: Ausgabe an, Eingabe aus (Eingabe ist meist dasselbe Gespräch).
    """
    rid = str(relay_id or "").strip()
    is_input = rid.endswith("-in")
    parent = rid[:-3] if is_input else rid
    if not parent or not isinstance(raw, dict):
        return False if is_input else RELAY_TRANSCRIPT_DEFAULT
    for entry in raw.get("relays") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id") or "") != parent:
            continue
        if is_input:
            # Explizit speichern; fehlt der Key → aus (nicht mehr vom Ausgabe-Haken erben)
            return bool(entry.get("transcript_input", False))
        if "transcript" not in entry:
            return RELAY_TRANSCRIPT_DEFAULT
        return bool(entry.get("transcript"))
    for entry in raw.get("fmnet_channels") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id") or "") != rid:
            continue
        if "transcript" not in entry:
            return RELAY_TRANSCRIPT_DEFAULT
        return bool(entry.get("transcript"))
    return False if is_input else RELAY_TRANSCRIPT_DEFAULT


def sidecar_path(mp3_or_dir: Path, stem: str) -> Path:
    p = Path(mp3_or_dir)
    if p.is_file():
        return p.with_name(f"{stem}.transcript.json")
    return p / f"{stem}.transcript.json"


def write_sidecar(
    path: Path,
    *,
    stem: str,
    text: str,
    segments: list[dict[str, Any]],
    lang: str = "",
    model: str = "",
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "stem": stem,
        "text": text or "",
        "lang": lang or "",
        "model": model or "",
        "segments": [
            {
                "start_s": float(s.get("start_s") or 0),
                "end_s": float(s.get("end_s") or 0),
                "text": str(s.get("text") or ""),
            }
            for s in (segments or [])
            if str(s.get("text") or "").strip()
        ],
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _loads_json_bytes(raw: bytes) -> Any:
    """JSON laden; Whisper/ältere Sidecars können CP1252 statt UTF-8 sein."""
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    return json.loads(text)


def load_sidecar(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = _loads_json_bytes(Path(path).read_bytes())
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None


def resolve_whisper_binary(cfg: dict[str, Any]) -> Optional[str]:
    name = str(cfg.get("binary") or "whisper-cli").strip() or "whisper-cli"
    p = Path(name).expanduser()
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    found = shutil.which(name)
    if found:
        return found
    # Häufige Install-Pfade (Wrapper mit LD_LIBRARY_PATH zuerst)
    for cand in (
        HOME / "bin" / "whisper-cli.sh",
        HOME / "bin" / "whisper-cli",
        HOME / "models" / "whisper-cli",
        Path("/usr/local/bin/whisper-cli"),
        Path.home() / "whisper.cpp" / "build" / "bin" / "whisper-cli",
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    # Legacy-Name
    legacy = shutil.which("main") or shutil.which("whisper")
    return legacy


def _parse_whisper_json(path: Path) -> tuple[str, list[dict[str, Any]]]:
    data = _loads_json_bytes(path.read_bytes())
    # whisper.cpp -oj: { transcription: [...], transcription: } oder { transcription: "..." }
    # Neuere Versionen: { "transcription": [ {timestamps, text} ] } oder result mit "transcription"
    segs: list[dict[str, Any]] = []
    full_parts: list[str] = []

    def add_seg(start: float, end: float, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        segs.append({"start_s": float(start), "end_s": float(end), "text": text})
        full_parts.append(text)

    if isinstance(data, dict):
        # Format: {"transcription":[{"timestamps":{"from":"00:00:00.000","to":...},"text":"..."}]}
        items = data.get("transcription")
        if isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    continue
                text = str(it.get("text") or "")
                ts = it.get("timestamps") or {}
                start = _ts_to_s(ts.get("from")) if isinstance(ts, dict) else float(it.get("offsets", {}).get("from", 0) or 0) / 1000.0
                end = _ts_to_s(ts.get("to")) if isinstance(ts, dict) else float(it.get("offsets", {}).get("to", 0) or 0) / 1000.0
                if isinstance(it.get("offsets"), dict) and "from" in it["offsets"]:
                    start = float(it["offsets"]["from"]) / 1000.0
                    end = float(it["offsets"].get("to") or it["offsets"]["from"]) / 1000.0
                add_seg(start, end, text)
        elif isinstance(items, str):
            full_parts.append(items.strip())
        # Alternative: segments[]
        for it in data.get("segments") or []:
            if not isinstance(it, dict):
                continue
            add_seg(float(it.get("start") or 0), float(it.get("end") or 0), str(it.get("text") or ""))
        if not segs and data.get("text"):
            full_parts.append(str(data["text"]).strip())
    text = " ".join(full_parts).strip() or " ".join(s["text"] for s in segs).strip()
    return text, segs


def _ts_to_s(val: Any) -> float:
    """'00:00:01.200' oder Sekunden-Zahl → float Sekunden."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        pass
    parts = s.replace(",", ".").split(":")
    try:
        parts_f = [float(p) for p in parts]
    except ValueError:
        return 0.0
    if len(parts_f) == 3:
        return parts_f[0] * 3600 + parts_f[1] * 60 + parts_f[2]
    if len(parts_f) == 2:
        return parts_f[0] * 60 + parts_f[1]
    return parts_f[0] if parts_f else 0.0


def set_transcript_progress(
    stem: str,
    pct: float,
    *,
    phase: str = "whisper",
    worker: str = "",
    duration_s: float = 0.0,
) -> None:
    """Fortschritt eines laufenden Jobs fürs Dashboard (0–99)."""
    stem = str(stem or "").strip()
    if not stem:
        return
    phase_s = str(phase or "")[:24]
    worker_s = str(worker or "").strip().lower()[:16]
    if not worker_s:
        # vad/silero = VAD-Sorter; sonst Whisper-Worker (auch Gate/ffmpeg darin)
        worker_s = (
            "vad"
            if phase_s in ("vad", "vad-sorter", "silero", "gate")
            else "whisper"
        )
    try:
        import db

        db.kv_set(
            f"{_PROG_KV}{stem}",
            {
                "pct": max(0, min(99, int(pct))),
                "phase": phase_s,
                "worker": worker_s,
                "duration_s": float(duration_s or 0),
                "ts": time.time(),
            },
        )
    except Exception:  # noqa: BLE001
        pass


def clear_transcript_progress(stem: str) -> None:
    stem = str(stem or "").strip()
    if not stem:
        return
    try:
        import db

        db.kv_del(f"{_PROG_KV}{stem}")
    except Exception:  # noqa: BLE001
        pass


def get_transcript_progress(stem: str) -> dict[str, Any]:
    try:
        import db

        d = db.kv_get(f"{_PROG_KV}{stem}") or {}
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _parse_progress_line(line: str) -> Optional[int]:
    m = _PROG_RE.search(line or "")
    if not m:
        return None
    try:
        return max(0, min(99, int(m.group(1))))
    except ValueError:
        return None


def _whisper_timeout_s(mp3: Path, cfg: dict[str, Any], default: float = 3600) -> float:
    """Timeout an Dateilänge anpassen (lange Splits sonst blockieren die Queue)."""
    try:
        dur = float(cfg.get("_duration_s") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0:
        try:
            # Rohschätzung: WAV später; MP3-Größe grob
            sz = mp3.stat().st_size
            dur = max(1.0, sz / 4000.0)  # ~32 kbit/s
        except OSError:
            dur = 60.0
    # Pi mit 3 parallelen Jobs: Wandzeit ≈ Parallelität × Einzel-Job.
    # 5‑Min-Clip allein ~10–15 Min, zu dritt oft 30–45 Min → 8× + Puffer, Deckel 60 Min
    return max(900.0, min(float(default), 240.0 + dur * 8.0))


def _run_whisper(
    cmd: list[str],
    timeout_s: float,
    *,
    on_progress: Optional[Callable[[int], None]] = None,
) -> subprocess.CompletedProcess:
    """Whisper in eigener Prozessgruppe – Timeout killt den ganzen Baum."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            bufsize=1,
            **_subprocess_hidden_kwargs(),
        )
    except FileNotFoundError:
        raise

    out_chunks: list[str] = []
    err_chunks: list[str] = []
    last_pct = [-1]

    def _emit(chunk: str) -> None:
        if on_progress is None or not chunk:
            return
        pct = _parse_progress_line(chunk)
        if pct is None or pct == last_pct[0] or pct < last_pct[0]:
            return
        last_pct[0] = pct
        try:
            on_progress(pct)
        except Exception:  # noqa: BLE001
            pass

    def _reader(stream, sink: list[str]) -> None:
        # Whisper -pp schreibt oft mit \\r ohne Newline → zeichenweise lesen
        buf = ""
        try:
            while True:
                ch = stream.read(1)
                if ch == "":
                    break
                sink.append(ch)
                if ch in ("\n", "\r"):
                    _emit(buf)
                    buf = ""
                else:
                    buf += ch
                    # Zwischendurch auch ohne Zeilenende parsen (progress = 42%)
                    if ch == "%" and "progress" in buf.lower():
                        _emit(buf)
            if buf:
                _emit(buf)
        except Exception:  # noqa: BLE001
            pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass

    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()
    # Whisper -pp meldet oft selten/gar nicht unter Last → Zeitschätzung als Fallback
    stop_tick = threading.Event()

    def _ticker() -> None:
        t0 = time.time()
        # erwartete Wandzeit: ca. 70 % des Timeouts (Timeout enthält Puffer)
        expect = max(45.0, float(timeout_s) * 0.70)
        while not stop_tick.wait(2.0):
            if on_progress is None:
                continue
            est = min(95, int(100.0 * (time.time() - t0) / expect))
            if est <= last_pct[0]:
                continue
            last_pct[0] = est
            try:
                on_progress(est)
            except Exception:  # noqa: BLE001
                pass

    t_tick = threading.Thread(target=_ticker, daemon=True)
    if on_progress is not None:
        t_tick.start()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, 15)
        except (OSError, ProcessLookupError, AttributeError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=8)
        except Exception:
            try:
                os.killpg(proc.pid, 9)
            except (OSError, ProcessLookupError, AttributeError):
                try:
                    proc.kill()
                except OSError:
                    pass
        stop_tick.set()
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        out = "".join(out_chunks)
        err = "".join(err_chunks)
        raise subprocess.TimeoutExpired(cmd, timeout_s, output=out, stderr=err)
    stop_tick.set()
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    return subprocess.CompletedProcess(
        cmd, proc.returncode, "".join(out_chunks), "".join(err_chunks)
    )


def transcribe_mp3(
    mp3: Path,
    cfg: dict[str, Any],
    *,
    timeout_s: float = 3600,
) -> tuple[bool, str, list[dict[str, Any]], str]:
    """
    MP3 → Text + Segmente via whisper.cpp.
    Returns (ok, text, segments, error_or_model).
    """
    mp3 = Path(mp3)
    if not mp3.is_file():
        return False, "", [], "MP3 fehlt"
    binary = resolve_whisper_binary(cfg)
    model = Path(str(cfg.get("model_path") or "")).expanduser()
    if not binary:
        return False, "", [], "whisper-cli nicht gefunden"
    if not model.is_file():
        return False, "", [], f"Modell fehlt: {model}"

    lang = str(cfg.get("language") or "de").strip() or "de"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "", [], "ffmpeg fehlt"

    limit = _whisper_timeout_s(mp3, cfg, default=timeout_s)
    prog_stem = str(cfg.get("_progress_stem") or "").strip()
    try:
        dur_hint = float(cfg.get("_duration_s") or 0)
    except (TypeError, ValueError):
        dur_hint = 0.0

    def _pct(p: int, phase: str = "whisper") -> None:
        if prog_stem:
            set_transcript_progress(
                prog_stem,
                p,
                phase=phase,
                worker="whisper",
                duration_s=dur_hint,
            )

    if prog_stem:
        _pct(1, "ffmpeg")
    with tempfile.TemporaryDirectory(prefix="websdr-tr-") as tmp:
        tmp_p = Path(tmp)
        wav = tmp_p / "audio.wav"
        # 16 kHz mono + leichte Bandbegrenzung/AGC (NFM, ungleiche Lautstärken/Dialekte)
        r = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-i", str(mp3),
                "-ac", "1", "-ar", "16000",
                "-af", "highpass=f=100,lowpass=f=5800,dynaudnorm=f=75:g=12:p=0.9",
                "-f", "wav",
                str(wav),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            **_subprocess_hidden_kwargs(),
        )
        if r.returncode != 0 or not wav.is_file():
            # Fallback ohne Filter (ältere ffmpeg / Filter fehlt)
            r = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-i", str(mp3),
                    "-ac", "1", "-ar", "16000", "-f", "wav",
                    str(wav),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                **_subprocess_hidden_kwargs(),
            )
        if r.returncode != 0 or not wav.is_file():
            return False, "", [], (r.stderr or "ffmpeg fehlgeschlagen")[:300]

        vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
        vad_on = bool(vd.get("enabled", True))
        thr = float(vd.get("threshold") or 0.42)
        min_speech_ms = float(vd.get("min_speech_ms") or 150)
        min_silence_ms = float(vd.get("min_silence_ms") or 400)
        speech_pad_ms = float(vd.get("speech_pad_ms") or 400)
        no_speech_thold = float(vd.get("no_speech_thold") or 0.45)
        suppress_nst = bool(vd.get("suppress_nst", False))
        if vad_on and bool(vd.get("prefilter", True)):
            if prog_stem:
                _pct(3, "vad")
            try:
                from speech_gate import probe_speech

                gate = probe_speech(
                    wav,
                    min_speech_ms=min_speech_ms,
                    threshold=thr,
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("speech_gate: %s", exc)
                gate = {"speech": True, "reason": "gate-error", "speech_ms": 0.0}
            if not gate.get("speech"):
                reason = str(gate.get("reason") or "kein Sprache")
                ms = gate.get("speech_ms")
                log.info(
                    "%s: VAD-Prefilter skip (%s, ~%sms)",
                    mp3.name,
                    reason,
                    ms,
                )
                return True, "", [], f"SKIP:{reason}"

        out_base = tmp_p / "out"
        # Worker setzt threads=1 je parallelem Job; Direktaufruf darf bis 4
        threads = max(1, min(4, int(cfg.get("threads") or 2)))
        cmd = [
            binary,
            "-m", str(model),
            "-f", str(wav),
            "-l", lang,
            "-t", str(threads),
            "-mc", "0",  # kein Vortext-Kontext → weniger Wiederholungsschleifen
            "-nth", f"{no_speech_thold:.2f}",
            "-et", "2.80",
            "-lpt", "-1.20",
            "-oj",
            "-of", str(out_base),
            "-nt",  # no timestamps in stdout
            "-pp",  # Fortschritt für Dashboard
        ]
        try:
            from ham_prompt import ham_initial_prompt

            _hp = ham_initial_prompt().strip()
        except Exception:  # noqa: BLE001
            _hp = ""
        if _hp:
            cmd.extend(["--prompt", _hp])
        vad_model = resolve_vad_model(cfg) if vad_on else None
        vad_args: list[str] = []
        if vad_model is not None:
            vad_args = [
                "--vad",
                "-vm",
                str(vad_model),
                "-vt",
                f"{thr:.2f}",
                "-vspd",
                str(int(min_speech_ms)),
                "-vsd",
                str(int(min_silence_ms)),
                "-vp",
                str(int(speech_pad_ms)),
            ]
            if suppress_nst:
                vad_args.append("-sns")
            cmd.extend(vad_args)
        if prog_stem:
            _pct(5, "whisper")

        def _on_prog(p: int) -> None:
            # Whisper 0–100 → Dashboard 5–99
            _pct(5 + int(p * 0.94), "whisper")

        def _strip_vad_args(argv: list[str]) -> list[str]:
            drop = {"--vad", "-sns", "-vm", "-vt", "-vspd", "-vsd", "-vp"}
            out: list[str] = []
            skip_next = False
            for c in argv:
                if skip_next:
                    skip_next = False
                    continue
                if c in ("-vm", "-vt", "-vspd", "-vsd", "-vp"):
                    skip_next = True
                    continue
                if c in drop:
                    continue
                out.append(c)
            return out

        def _read_whisper_json() -> tuple[str, list]:
            js = out_base.with_suffix(".json")
            if not js.is_file():
                alt = Path(str(out_base) + ".json")
                js = alt if alt.is_file() else js
            if not js.is_file():
                raise FileNotFoundError("whisper JSON fehlt")
            return _parse_whisper_json(js)

        try:
            r2 = _run_whisper(cmd, limit, on_progress=_on_prog if prog_stem else None)
        except subprocess.TimeoutExpired:
            return False, "", [], "Timeout"
        except FileNotFoundError:
            return False, "", [], "whisper-cli nicht startbar"

        if r2.returncode != 0:
            # Retry ohne -pp (ältere Builds); VAD-Flags beibehalten
            cmd2 = [c for c in cmd if c != "-pp"]
            try:
                r2 = _run_whisper(
                    cmd2, limit, on_progress=_on_prog if prog_stem else None
                )
            except subprocess.TimeoutExpired:
                return False, "", [], "Timeout"
            if r2.returncode != 0 and vad_model is not None:
                # Fallback: ohne VAD (ältere Builds / Modellprobleme)
                try:
                    r2 = _run_whisper(
                        _strip_vad_args(cmd2),
                        limit,
                        on_progress=_on_prog if prog_stem else None,
                    )
                except subprocess.TimeoutExpired:
                    return False, "", [], "Timeout"
            if r2.returncode != 0:
                return False, "", [], (r2.stderr or r2.stdout or "whisper fehlgeschlagen")[:400]

        try:
            text, segs = _read_whisper_json()
        except FileNotFoundError:
            return False, "", [], "whisper JSON fehlt"
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError) as exc:
            return False, "", [], f"JSON parse: {exc}"

        # Silero-VAD verwirft oft NFM/Dialekt → einmal ohne VAD nachziehen,
        # aber nicht unter Last (zweiter Whisper-Lauf killt RTL-USB am Pi).
        if (not text and not segs) and vad_model is not None:
            try:
                wav_s = float(wav.stat().st_size) / (16000 * 2)  # grob PCM 16-bit mono
            except OSError:
                wav_s = 0.0
            allow_retry = wav_s >= 3.0 and not _system_load_high() and not rx_recording_busy(
                timeout=0.4
            )
            if allow_retry:
                log.info("%s: Whisper leer mit VAD – Retry ohne Silero-VAD", mp3.name)
                if prog_stem:
                    _pct(50, "whisper-novad")
                try:
                    r3 = _run_whisper(
                        _strip_vad_args([c for c in cmd if c != "-pp"]),
                        limit,
                        on_progress=_on_prog if prog_stem else None,
                    )
                except subprocess.TimeoutExpired:
                    return False, "", [], "Timeout"
                if r3.returncode == 0:
                    try:
                        text, segs = _read_whisper_json()
                    except Exception:  # noqa: BLE001
                        pass
            elif wav_s >= 3.0:
                log.info(
                    "%s: Whisper leer mit VAD – Retry übersprungen (Last/Empfang)",
                    mp3.name,
                )

        if prog_stem:
            _pct(99, "done")
        if not text and not segs:
            if vad_on:
                return True, "", [], "SKIP:kein Sprache (Whisper-VAD)"
            return True, "", [], str(model.name)
        try:
            from ham_polish import polish_transcript_result

            text, segs = polish_transcript_result(text or "", segs or [])
        except Exception as exc:  # noqa: BLE001
            log.debug("ham_polish: %s", exc)
        return True, text, segs, str(model.name)
