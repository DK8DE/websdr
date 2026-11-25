#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Leichte MP3-Integritätsprüfung vor Index/Upload.

Ressourcenschonend: Dateigröße, MPEG-Frame-Header, optionale Dauernähe.
Keine vollständige Dekodierung jeder Datei.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


# MPEG-1 Layer III Bitraten (kbps), Index laut Header
_BITRATE_MPEG1_L3 = [
    0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0
]
_SR_MPEG1 = [44100, 48000, 32000, 0]


@dataclass
class Mp3CheckResult:
    ok: bool
    reason: str = ""
    size: int = 0
    duration_s: float = 0.0
    frames: int = 0


def _find_first_frame(data: bytes) -> int:
    """Offset des ersten MPEG-Audio-Frames (0xFFE Sync)."""
    n = len(data)
    i = 0
    # ID3v2 überspringen
    if n >= 10 and data[0:3] == b"ID3":
        size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        i = 10 + size
    while i + 4 < n:
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            return i
        i += 1
    return -1


def _frame_len(header: bytes) -> Optional[int]:
    if len(header) < 4:
        return None
    b1, b2, b3 = header[1], header[2], header[3]
    version_id = (b1 >> 3) & 0x03  # 3 = MPEG1
    layer = (b1 >> 1) & 0x03  # 1 = Layer III
    bitrate_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    padding = (b2 >> 1) & 0x01
    if version_id != 3 or layer != 1:
        return None
    br = _BITRATE_MPEG1_L3[bitrate_idx]
    sr = _SR_MPEG1[sr_idx]
    if br <= 0 or sr <= 0:
        return None
    # MPEG1 Layer III: 144 * bitrate / sample_rate + padding
    return int(144 * (br * 1000) / sr) + padding


def probe_mp3(
    path: Path,
    *,
    expected_duration_s: Optional[float] = None,
    min_bytes: int = 256,
    duration_tol_ratio: float = 0.35,
    max_read: int = 512_000,
) -> Mp3CheckResult:
    """
    Prüft eine MP3-Datei grob auf Verwendbarkeit.

    - vorhanden und Größe > min_bytes
    - mindestens ein gültiger MPEG-1 Layer-III-Frame
    - optional: geschätzte Dauer nahe expected_duration_s
    """
    path = Path(path)
    if not path.is_file():
        return Mp3CheckResult(False, "Datei fehlt")
    try:
        size = path.stat().st_size
    except OSError as exc:
        return Mp3CheckResult(False, f"stat fehlgeschlagen: {exc}")
    if size < min_bytes:
        return Mp3CheckResult(False, f"Datei zu klein ({size} Byte)", size=size)

    try:
        with path.open("rb") as fh:
            data = fh.read(max_read)
    except OSError as exc:
        return Mp3CheckResult(False, f"Lesen fehlgeschlagen: {exc}", size=size)

    off = _find_first_frame(data)
    if off < 0:
        return Mp3CheckResult(False, "Kein MPEG-Frame gefunden", size=size)

    frames = 0
    duration = 0.0
    pos = off
    # nur im gelesenen Puffer wandern – reicht zur Plausibilität
    while pos + 4 <= len(data):
        fl = _frame_len(data[pos : pos + 4])
        if fl is None or fl < 24:
            # Sync verloren – neu suchen
            nxt = data.find(b"\xff", pos + 1)
            if nxt < 0:
                break
            pos = nxt
            continue
        # Sample-Rate für Dauer
        sr = _SR_MPEG1[(data[pos + 2] >> 2) & 0x03]
        if sr > 0:
            duration += 1152.0 / sr  # MPEG1 Layer III samples/frame
        frames += 1
        pos += fl
        if frames >= 400:  # genug für Schätzung
            break

    if frames < 1:
        return Mp3CheckResult(False, "Keine gültigen Frames", size=size)

    # Wenn nur ein Ausschnitt gelesen wurde: Dauer grob aus Bitrate hochrechnen
    if size > len(data) and frames >= 8:
        # Durchschnittsbitrate aus ersten Frames
        br_sum = 0
        br_n = 0
        p = off
        for _ in range(min(frames, 50)):
            if p + 4 > len(data):
                break
            fl = _frame_len(data[p : p + 4])
            if not fl:
                break
            br = _BITRATE_MPEG1_L3[(data[p + 2] >> 4) & 0x0F]
            if br:
                br_sum += br
                br_n += 1
            p += fl
        if br_n:
            avg_br = br_sum / br_n  # kbps
            duration = (size * 8.0) / (avg_br * 1000.0)

    # Harte Dauerprüfung nur über Dateigröße (Frame-Walk kann bei Sync-Verlust
    # zu kurz schätzen). Untergrenze ≈ 24 kbps, Obergrenze ≈ 320 kbps.
    if expected_duration_s is not None and expected_duration_s > 1.0:
        min_ok = expected_duration_s * (24_000 / 8.0) * 0.45
        max_ok = expected_duration_s * (320_000 / 8.0) * 1.6 + 4096
        if size < min_ok:
            return Mp3CheckResult(
                False,
                f"Datei zu klein für {expected_duration_s:.1f}s ({size} Byte)",
                size=size,
                duration_s=duration,
                frames=frames,
            )
        if size > max_ok:
            return Mp3CheckResult(
                False,
                f"Datei unplausibel groß für {expected_duration_s:.1f}s ({size} Byte)",
                size=size,
                duration_s=duration,
                frames=frames,
            )

    return Mp3CheckResult(True, "ok", size=size, duration_s=duration, frames=frames)


def quarantine(path: Path, reason: str, bad_dir: Optional[Path] = None) -> Path:
    """Fehlerhafte Datei nach recordings/bad/ verschieben (inkl. Sidecars)."""
    path = Path(path)
    target_dir = bad_dir or (path.parent / "bad")
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / path.name
    if dest.exists():
        dest = target_dir / f"{path.stem}_{int(path.stat().st_mtime)}{path.suffix}"
    path.rename(dest)
    note = target_dir / f"{dest.name}.error.txt"
    note.write_text(reason.strip() + "\n", encoding="utf-8")
    base = path.name[:-4] if path.name.endswith(".mp3") else path.stem
    for side_name in (f"{base}.json", f"{base}.waveform.json"):
        side = path.parent / side_name
        if side.is_file():
            side.rename(target_dir / side.name)
    return dest
