#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dateisystem-Ziel (USB-Mount oder NAS-Mount): gleiche Struktur wie FTP.

  <root>/<subdir>/rec/<relay>/<YYYY-MM-DD>/<dateien>
  <root>/<subdir>/data/...   (optional Index später)

Atomar: erst .tmp, dann rename. Nie schreiben, wenn Mount-Punkt leer/auf SD liegt.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from json_index import remote_recording_dir


def is_mount_usable(mount_point: Path, *, expect_uuid: str = "") -> tuple[bool, str]:
    """Prüft, ob mount_point ein echtes Fremd-Dateisystem ist (nicht die SD-Wurzel)."""
    mp = Path(mount_point)
    if not mp.exists():
        return False, f"Mount-Punkt fehlt: {mp}"
    if not mp.is_dir():
        return False, f"Kein Verzeichnis: {mp}"
    try:
        if not os.path.ismount(str(mp)):
            return False, f"Nicht gemountet: {mp} (Schutz vor Schreiben auf die SD-Karte)"
    except OSError as exc:
        return False, f"Mount-Prüfung fehlgeschlagen: {exc}"
    if expect_uuid:
        # blkid /dev/disk/by-uuid/<uuid> sollte auf denselben Device zeigen
        by_uuid = Path(f"/dev/disk/by-uuid/{expect_uuid}")
        if not by_uuid.exists():
            return False, f"UUID {expect_uuid} nicht gefunden"
        try:
            # st_dev des Mounts vs. des UUID-Geräts – grob über findmnt
            import subprocess

            out = subprocess.run(
                ["findmnt", "-n", "-o", "UUID", str(mp)],
                capture_output=True,
                text=True,
                check=False,
            )
            got = (out.stdout or "").strip()
            if got and got != expect_uuid:
                return False, f"Mount hat UUID {got}, erwartet {expect_uuid}"
        except FileNotFoundError:
            pass
    return True, "ok"


def target_root(mount_point: str | Path, subdir: str) -> Path:
    base = Path(mount_point)
    sub = (subdir or "").strip().strip("/")
    return base / sub if sub else base


def _atomic_copy(src: Path, dest: Path, *, skip_same_size: bool = True) -> bool:
    """Kopiert src → dest. True wenn geschrieben, False wenn übersprungen."""
    if skip_same_size and dest.is_file():
        try:
            if dest.stat().st_size == src.stat().st_size:
                return False
        except OSError:
            pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        shutil.copy2(src, tmp)
        if tmp.stat().st_size != src.stat().st_size:
            raise IOError(f"Größe nach Kopie falsch: {dest.name}")
        tmp.replace(dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return True


def deliver_recording(
    *,
    recordings_dir: Path,
    meta: dict,
    meta_path: Path,
    mount_point: str | Path,
    subdir: str,
    expect_uuid: str = "",
    skip_mount_check: bool = False,
) -> None:
    """MP3 (+ Waveform) + Metadaten auf USB/NAS legen."""
    if not skip_mount_check:
        ok, msg = is_mount_usable(Path(mount_point), expect_uuid=expect_uuid)
        if not ok:
            raise IOError(msg)

    relay = str(meta.get("relay_id") or "unknown")
    if relay == "kalmit":
        relay = "db0xk"
    from json_index import recording_day

    day = recording_day(meta)
    if not day:
        raise IOError("Kein start_utc in Metadaten")

    root = target_root(mount_point, subdir)
    rdir = root / remote_recording_dir(relay, day)
    files: list[Path] = [recordings_dir / (meta.get("filename") or f"{meta_path.stem}.mp3")]
    wf = meta.get("waveform_file")
    if wf and (recordings_dir / wf).is_file():
        files.append(recordings_dir / wf)
    tr = recordings_dir / f"{meta_path.stem}.transcript.json"
    if tr.is_file():
        files.append(tr)
    # MP3 zuerst, Meta zuletzt
    for f in files:
        if not f.is_file():
            raise IOError(f"Quelle fehlt: {f.name}")
        _atomic_copy(f, rdir / f.name)
    _atomic_copy(meta_path, rdir / meta_path.name)


def write_probe(mount_point: str | Path, subdir: str = "", expect_uuid: str = "") -> tuple[bool, str]:
    """Schreib-/Lese-/Löschtest im Zielverzeichnis."""
    ok, msg = is_mount_usable(Path(mount_point), expect_uuid=expect_uuid)
    if not ok:
        return False, msg
    root = target_root(mount_point, subdir)
    root.mkdir(parents=True, exist_ok=True)
    probe = root / ".websdr_probe.txt"
    try:
        probe.write_text("ok\n", encoding="utf-8")
        if probe.read_text(encoding="utf-8") != "ok\n":
            return False, "Lesetest fehlgeschlagen"
        probe.unlink()
        return True, f"Schreibtest ok in {root}"
    except OSError as exc:
        return False, f"Schreibtest fehlgeschlagen: {exc}"
    finally:
        if probe.exists():
            try:
                probe.unlink()
            except OSError:
                pass


def free_gb(path: Path) -> float:
    try:
        u = shutil.disk_usage(str(path))
        return u.free / (1024**3)
    except OSError:
        return 0.0
