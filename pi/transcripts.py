#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transkript-Hilfen: Config, Sidecar, whisper.cpp-Aufruf."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

log = logging.getLogger("websdr.transcripts")

DEFAULT_VAD: dict[str, Any] = {
    "enabled": True,
    "prefilter": True,
    "threshold": 0.55,
    "min_speech_ms": 250,
    "sweep_batch": 20,
    # Extra-Kern: parallel Schrott aussortieren (kurze Dateien), Whisper bleibt bei threads_max
    "sorter": True,
    "sorter_max_duration_s": 300.0,
    "model_path": str(HOME / "models" / "ggml-silero-v6.2.0.bin"),
}

DEFAULT_CFG: dict[str, Any] = {
    "enabled": False,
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
    if mp.parent.resolve() == (HOME / "models").resolve() and mp.name.startswith("ggml-"):
        mp = HOME / "models" / f"ggml-{model}.bin"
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
        vd["threshold"] = max(0.15, min(0.95, float(vd.get("threshold") or 0.55)))
    except (TypeError, ValueError):
        vd["threshold"] = 0.55
    try:
        vd["min_speech_ms"] = max(80.0, min(5000.0, float(vd.get("min_speech_ms") or 250)))
    except (TypeError, ValueError):
        vd["min_speech_ms"] = 250.0
    try:
        vd["sweep_batch"] = max(0, min(100, int(vd.get("sweep_batch") or 20)))
    except (TypeError, ValueError):
        vd["sweep_batch"] = 20
    vd["sorter"] = bool(vd.get("sorter", True))
    try:
        vd["sorter_max_duration_s"] = max(
            15.0, min(600.0, float(vd.get("sorter_max_duration_s") or 300))
        )
    except (TypeError, ValueError):
        vd["sorter_max_duration_s"] = 300.0
    vmp = str(vd.get("model_path") or "").strip()
    vd["model_path"] = str(
        Path(vmp).expanduser() if vmp else (HOME / "models" / "ggml-silero-v6.2.0.bin")
    )
    block["vad"] = vd
    return block


def vad_precheck_mp3(mp3: Path, cfg: dict[str, Any]) -> tuple[str, str]:
    """
    Schneller Speech-Check ohne Whisper-Modell.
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
            return "speech", f"gate-error ({exc})"
        if not gate.get("speech"):
            return "skip", str(gate.get("reason") or "kein Sprache")
        return "speech", "ok"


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
    """True wenn multi_rx gerade öffnet/aufnimmt (CPU für Empfang schonen)."""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:8090/status", timeout=timeout) as resp:
            hub = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return False
    for ch in (hub.get("channels") or {}).values():
        if not isinstance(ch, dict):
            continue
        if ch.get("recording") or ch.get("open"):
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
    Ziel-Parallelität: Basis=threads, bei dynamic+Warteschlange+ruhigem RX bis threads_max.
    Bei Aufnahme/Squelch-Open zurück auf threads. Load zu hoch → nicht hochskalieren.
    """
    base = max(1, min(4, int(cfg.get("threads") or 2)))
    if not cfg.get("dynamic"):
        return base
    hi = max(base, min(4, int(cfg.get("threads_max") or 4)))
    thresh = max(2, int(cfg.get("dynamic_pending") or 8))
    pend = int(pending or 0)
    # Bei großem Rückstau Empfang nicht komplett ausbremsen – Basis behalten
    # wäre ok, aber nie unter Basis; ohne Stau bei RX auf Basis.
    if recording_busy and pend < thresh:
        return base
    if pend < thresh:
        return base
    # Keine Load-Bremse hier: Whisper selbst treibt die Last; Nice/CPUQuota +
    # recording_busy schützen den Empfang. Sonst bleibe man fälschlich bei Basis.
    return hi


def relay_wants_transcript(raw: Optional[dict[str, Any]], relay_id: str) -> bool:
    """Pro-Relais-Schalter (Default an). -in → Eltern-Relais."""
    rid = str(relay_id or "").strip()
    if rid.endswith("-in"):
        rid = rid[:-3]
    if not rid or not isinstance(raw, dict):
        return RELAY_TRANSCRIPT_DEFAULT
    for entry in raw.get("relays") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id") or "") == rid:
            if "transcript" not in entry:
                return RELAY_TRANSCRIPT_DEFAULT
            return bool(entry.get("transcript"))
    return RELAY_TRANSCRIPT_DEFAULT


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


def _whisper_timeout_s(mp3: Path, cfg: dict[str, Any], default: float = 1800) -> float:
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
    # base@1 Thread, oft 3–4 parallel auf dem Pi → deutlich langsamer als Echtzeit
    # 5‑Min-Clip braucht oft 12–20 Min; früherer Deckel 600s erzeugte Timeout-Sturm
    return max(120.0, min(float(default), 180.0 + dur * 5.0))


def _run_whisper(cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess:
    """Whisper in eigener Prozessgruppe – Timeout killt den ganzen Baum."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError:
        raise
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, 15)
        except (OSError, ProcessLookupError, AttributeError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            out, err = proc.communicate(timeout=8)
        except Exception:
            try:
                os.killpg(proc.pid, 9)
            except (OSError, ProcessLookupError, AttributeError):
                try:
                    proc.kill()
                except OSError:
                    pass
            out, err = "", ""
        raise subprocess.TimeoutExpired(cmd, timeout_s, output=out, stderr=err)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def transcribe_mp3(
    mp3: Path,
    cfg: dict[str, Any],
    *,
    timeout_s: float = 1800,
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

    with tempfile.TemporaryDirectory(prefix="websdr-tr-") as tmp:
        tmp_p = Path(tmp)
        wav = tmp_p / "audio.wav"
        # 16 kHz mono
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
        )
        if r.returncode != 0 or not wav.is_file():
            return False, "", [], (r.stderr or "ffmpeg fehlgeschlagen")[:300]

        vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
        vad_on = bool(vd.get("enabled", True))
        if vad_on and bool(vd.get("prefilter", True)):
            try:
                from speech_gate import probe_speech

                gate = probe_speech(
                    wav,
                    min_speech_ms=float(vd.get("min_speech_ms") or 250),
                    threshold=float(vd.get("threshold") or 0.55),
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
            "-oj",
            "-of", str(out_base),
            "-nt",  # no timestamps in stdout
            "-np",  # no prints progress noise where supported
        ]
        vad_model = resolve_vad_model(cfg) if vad_on else None
        if vad_model is not None:
            cmd.extend(
                [
                    "--vad",
                    "-vm",
                    str(vad_model),
                    "-vt",
                    str(float(vd.get("threshold") or 0.55)),
                    "-vspd",
                    str(int(float(vd.get("min_speech_ms") or 250))),
                    "-sns",  # Non-Speech-Tokens (Musik/Beeps) unterdrücken
                ]
            )
        try:
            r2 = _run_whisper(cmd, limit)
        except subprocess.TimeoutExpired:
            return False, "", [], "Timeout"
        except FileNotFoundError:
            return False, "", [], "whisper-cli nicht startbar"

        if r2.returncode != 0:
            # Retry ohne -np; VAD-Flags beibehalten
            cmd2 = [c for c in cmd if c != "-np"]
            try:
                r2 = _run_whisper(cmd2, limit)
            except subprocess.TimeoutExpired:
                return False, "", [], "Timeout"
            if r2.returncode != 0 and vad_model is not None:
                # Fallback: ohne VAD (ältere Builds / Modellprobleme)
                drop = {
                    "--vad",
                    "-vm",
                    str(vad_model),
                    "-vt",
                    str(float(vd.get("threshold") or 0.55)),
                    "-vspd",
                    str(int(float(vd.get("min_speech_ms") or 250))),
                    "-sns",
                }
                cmd3 = []
                skip_next = False
                for c in cmd2:
                    if skip_next:
                        skip_next = False
                        continue
                    if c in ("-vm", "-vt", "-vspd"):
                        skip_next = True
                        continue
                    if c in drop:
                        continue
                    cmd3.append(c)
                try:
                    r2 = _run_whisper(cmd3, limit)
                except subprocess.TimeoutExpired:
                    return False, "", [], "Timeout"
            if r2.returncode != 0:
                return False, "", [], (r2.stderr or r2.stdout or "whisper fehlgeschlagen")[:400]

        js = out_base.with_suffix(".json")
        if not js.is_file():
            # Manche Builds schreiben out.json direkt
            alt = Path(str(out_base) + ".json")
            js = alt if alt.is_file() else js
        if not js.is_file():
            return False, "", [], "whisper JSON fehlt"
        try:
            text, segs = _parse_whisper_json(js)
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError) as exc:
            return False, "", [], f"JSON parse: {exc}"
        if not text and not segs:
            if vad_on:
                return True, "", [], "SKIP:kein Sprache (Whisper-VAD)"
            return True, "", [], str(model.name)
        return True, text, segs, str(model.name)
