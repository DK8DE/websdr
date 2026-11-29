#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveform-Daten für MP3-Aufnahmen (Min/Max-Peaks).

Kompakt für die Web-Zeitleiste – Browser braucht die MP3 nicht zum Zeichnen.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional, Union

import numpy as np


def compute_waveform_peaks(
    pcm: np.ndarray,
    sample_rate: int,
    points_per_second: float = 80.0,
    max_points: int = 2000,
) -> dict:
    """
    Aus int16/float-PCM Min/Max-Peaks erzeugen.

    Rückgabe-Dict:
      version, sample_rate, duration_s, points, min, max, rms  (Werte -1..1 bzw. 0..1)

    Die Spitzenwerte liegen bei FM-Sprache fast immer am Anschlag; die Zeitleiste
    zeichnet deshalb den Effektivwert (rms), der Silben und Pausen erkennen lässt.
    """
    a = np.asarray(pcm)
    if a.dtype == np.int16:
        x = a.astype(np.float32) / np.float32(32768.0)
    elif np.issubdtype(a.dtype, np.floating):
        x = a.astype(np.float32, copy=False)
        peak = float(np.max(np.abs(x))) if x.size else 1.0
        if peak > 1.5:  # grob unskaliert
            x = x / np.float32(32768.0)
        x = np.clip(x, -1.0, 1.0)
    else:
        x = a.astype(np.float32) / np.float32(32768.0)

    n = int(x.size)
    duration_s = n / float(sample_rate) if sample_rate > 0 else 0.0
    if n == 0:
        return {
            "version": 1,
            "sample_rate": sample_rate,
            "duration_s": 0.0,
            "points": 0,
            "min": [],
            "max": [],
            "rms": [],
        }

    target = int(max(1, round(duration_s * points_per_second)))
    target = min(max_points, max(32, target))
    # Blockgröße so wählen, dass wir ~target Peaks bekommen
    block = max(1, n // target)
    usable = (n // block) * block
    if usable < block:
        mins = [float(np.min(x))]
        maxs = [float(np.max(x))]
        rmss = [float(np.sqrt(np.mean(x ** 2)))]
    else:
        shaped = x[:usable].reshape(-1, block)
        mins = shaped.min(axis=1)
        maxs = shaped.max(axis=1)
        rmss = np.sqrt((shaped ** 2).mean(axis=1))
        # Rest anhängen
        if usable < n:
            rest = x[usable:]
            mins = np.concatenate([mins, [np.min(rest)]])
            maxs = np.concatenate([maxs, [np.max(rest)]])
            rmss = np.concatenate([rmss, [np.sqrt(np.mean(rest ** 2))]])

    # Auf 3 Nachkommastellen – klein & ausreichend für Canvas
    min_list = [round(float(v), 3) for v in mins]
    max_list = [round(float(v), 3) for v in maxs]
    rms_list = [round(float(v), 3) for v in rmss]

    return {
        "version": 2,
        "sample_rate": sample_rate,
        "duration_s": round(duration_s, 3),
        "points": len(min_list),
        "min": min_list,
        "max": max_list,
        "rms": rms_list,
    }


def write_waveform_json(path: Path, waveform: dict) -> Path:
    path = Path(path)
    path.write_text(
        json.dumps(waveform, separators=(",", ":"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def waveform_from_pcm_bytes(
    pcm_bytes: bytes,
    sample_rate: int,
    out_path: Path,
) -> dict:
    """PCM (s16le mono) → Waveform-Datei."""
    pcm = np.frombuffer(pcm_bytes, dtype=np.int16)
    wf = compute_waveform_peaks(pcm, sample_rate)
    write_waveform_json(out_path, wf)
    return wf


def waveform_from_mp3(
    mp3_path: Path,
    sample_rate_hint: int = 24000,
    out_path: Optional[Path] = None,
) -> Optional[dict]:
    """
    Bestehende MP3 nachträglich: lame → raw PCM → Waveform.
    """
    mp3_path = Path(mp3_path)
    if out_path is None:
        out_path = mp3_path.with_suffix(".waveform.json")

    # lame dekodiert nach stdout als s16le wenn --decode und target -
    # zuverlässiger: nach temporärem raw mit fester Rate
    cmd = [
        "lame",
        "--quiet",
        "--decode",
        str(mp3_path),
        "-",  # WAV nach stdout
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"Waveform-Decode fehlgeschlagen: {exc}")
        return None

    wav = proc.stdout
    # RIFF-WAV parsen: ab data-chunk
    pcm, sr = _pcm_from_wav_bytes(wav)
    if pcm is None:
        # Fallback: alles ab Byte 44
        if len(wav) > 44:
            pcm = np.frombuffer(wav[44:], dtype=np.int16)
            sr = sample_rate_hint
        else:
            return None

    wf = compute_waveform_peaks(pcm, sr or sample_rate_hint)
    write_waveform_json(out_path, wf)
    return wf


def _pcm_from_wav_bytes(data: bytes) -> tuple[Optional[np.ndarray], int]:
    """Minimales WAV-Parsing (PCM s16le mono/stereo→mono)."""
    if len(data) < 44 or data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None, 0
    # fmt chunk suchen
    pos = 12
    sample_rate = 0
    channels = 1
    bits = 16
    pcm_data = None
    while pos + 8 <= len(data):
        chunk_id = data[pos : pos + 4]
        chunk_size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        pos += 8
        chunk = data[pos : pos + chunk_size]
        if chunk_id == b"fmt ":
            channels = int.from_bytes(chunk[2:4], "little")
            sample_rate = int.from_bytes(chunk[4:8], "little")
            bits = int.from_bytes(chunk[14:16], "little")
        elif chunk_id == b"data":
            if bits == 16:
                pcm_data = np.frombuffer(chunk, dtype=np.int16)
                if channels == 2 and pcm_data.size >= 2:
                    pcm_data = pcm_data.reshape(-1, 2).mean(axis=1).astype(np.int16)
            break
        pos += chunk_size + (chunk_size % 2)  # word align
    return pcm_data, sample_rate


def backfill_directory(directory: Union[str, Path], force: bool = False) -> int:
    """Für alle MP3 ohne .waveform.json nachträglich erzeugen (force: alle neu)."""
    directory = Path(directory)
    count = 0
    for mp3 in sorted(directory.rglob("*.mp3")):
        wf_path = mp3.with_suffix(".waveform.json")
        if wf_path.exists() and not force:
            continue
        print(f"Waveform nachziehen: {mp3.name}")
        if waveform_from_mp3(mp3, out_path=wf_path):
            # JSON-Metadaten ergänzen falls vorhanden
            meta_path = mp3.with_suffix(".json")
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    meta["waveform_file"] = wf_path.name
                    meta_path.write_text(
                        json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                except json.JSONDecodeError:
                    pass
            count += 1
            print(f"  → {wf_path.name}")
    return count


if __name__ == "__main__":
    import sys

    args = [a for a in sys.argv[1:] if a != "--force"]
    d = Path(args[0]) if args else Path.home() / "websdr" / "recordings"
    n = backfill_directory(d, force="--force" in sys.argv)
    print(f"Fertig: {n} Waveform(s)")
