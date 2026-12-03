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

DEFAULT_CFG: dict[str, Any] = {
    "enabled": False,
    "engine": "whisper_cpp",
    "model": "base",
    "language": "de",
    "min_duration_s": 2.5,
    "threads": 2,
    "nice": 15,
    "binary": str(HOME / "bin" / "whisper-cli.sh"),
    "model_path": str(HOME / "models" / "ggml-base.bin"),
    "publish": False,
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
            block.update({k: src[k] for k in src if k in DEFAULT_CFG or k in ("backfill", "live")})
            if isinstance(src.get("backfill"), dict):
                bf = dict(DEFAULT_CFG["backfill"])
                bf.update(src["backfill"])
                block["backfill"] = bf
            if isinstance(src.get("live"), dict):
                lv = dict(DEFAULT_CFG["live"])
                lv.update(src["live"])
                block["live"] = lv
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
    block["nice"] = max(0, min(19, int(block.get("nice") or 15)))
    block["enabled"] = bool(block.get("enabled"))
    lang = str(block.get("language") or "de").strip().lower() or "de"
    if lang not in ("de", "en", "auto", "fr", "nl", "it", "es", "pl", "cs"):
        lang = "de"
    block["language"] = lang
    return block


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


def transcribe_mp3(
    mp3: Path,
    cfg: dict[str, Any],
    *,
    timeout_s: float = 600,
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
        # Manche Builds kennen -np nicht
        try:
            r2 = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "", [], "Timeout"
        except FileNotFoundError:
            return False, "", [], "whisper-cli nicht startbar"

        if r2.returncode != 0:
            # Retry ohne -np
            cmd2 = [c for c in cmd if c != "-np"]
            r2 = subprocess.run(
                cmd2,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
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
            return True, "", [], str(model.name)
        return True, text, segs, str(model.name)
