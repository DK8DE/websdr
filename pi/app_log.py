#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Zentrales Logging für alle WebSDR-Komponenten.

- UTC-Zeitstempel, Komponente, Stufe
- Datei unter ~/websdr/logs/ + parallel stdout (journald)
- Rotation nach Dateigröße und Gesamtkontingent (SD-Schutz)
- Löschen von Dateien älter als retain_days (Standard 90)

Kein Passwort und keine Zugangsdaten in Nachrichten schreiben.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional, Union

from runtime_home import HOME, SERVICE_PREFIX  # noqa: E402

# Defaults – überschreibbar über config.json → "logging"
DEFAULT_LEVEL = "INFO"
DEFAULT_DIR = str(HOME / "logs")
DEFAULT_MAX_FILE_MB = 5.0
DEFAULT_MAX_TOTAL_MB = 200.0
DEFAULT_RETAIN_DAYS = 90
LOG_BASENAME = f"{SERVICE_PREFIX}.log"

_lock = threading.Lock()
_configured = False
_log_dir: Path = HOME / "logs"
_retain_days = DEFAULT_RETAIN_DAYS
_max_total_bytes = int(DEFAULT_MAX_TOTAL_MB * 1024 * 1024)
_last_cleanup = 0.0

_TS_RE = None  # lazy: datetime am Zeilenanfang


class UtcFormatter(logging.Formatter):
    """Zeitstempel immer in UTC mit Z-Suffix."""

    def formatTime(self, record: logging.LogRecord, datefmt: Optional[str] = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(str(path))).resolve()


def _level_from_name(name: str) -> int:
    return getattr(logging, str(name).upper(), logging.INFO)


def cleanup_logs(
    log_dir: Optional[Path] = None,
    *,
    retain_days: Optional[int] = None,
    max_total_bytes: Optional[int] = None,
) -> dict[str, int]:
    """
    Alte und überzählige Logdateien entfernen.

    1) Dateien älter als retain_days löschen
    2) Wenn Gesamtsumme > max_total: älteste zuerst löschen
    """
    global _last_cleanup
    directory = Path(log_dir) if log_dir else _log_dir
    days = int(retain_days if retain_days is not None else _retain_days)
    budget = int(max_total_bytes if max_total_bytes is not None else _max_total_bytes)
    deleted_age = 0
    deleted_size = 0
    if not directory.is_dir():
        return {"deleted_age": 0, "deleted_size": 0, "bytes": 0}

    now = time.time()
    cutoff = now - max(1, days) * 86400
    files = [p for p in directory.iterdir() if p.is_file() and p.suffix in (".log", ".txt")]
    # auch RotatingFileHandler-Backups: app.log.1
    files += [
        p
        for p in directory.iterdir()
        if p.is_file() and ".log." in p.name and p not in files
    ]
    # einzigartige Pfade
    seen: set[Path] = set()
    uniq: list[Path] = []
    for p in files:
        rp = p.resolve()
        if rp in seen:
            continue
        seen.add(rp)
        uniq.append(p)

    for p in list(uniq):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
                deleted_age += 1
                uniq.remove(p)
        except OSError:
            pass

    # nach Alter sortiert (älteste zuerst), Gesamtsumme begrenzen
    def _stat_mtime_size(p: Path) -> tuple[float, int]:
        try:
            st = p.stat()
            return st.st_mtime, st.st_size
        except OSError:
            return 0.0, 0

    enriched = [(p, *_stat_mtime_size(p)) for p in uniq if p.exists()]
    enriched.sort(key=lambda t: t[1])  # mtime aufsteigend
    total = sum(sz for _, _, sz in enriched)
    for p, _, sz in enriched:
        if total <= budget:
            break
        try:
            p.unlink(missing_ok=True)
            total -= sz
            deleted_size += 1
        except OSError:
            pass

    _last_cleanup = now
    return {"deleted_age": deleted_age, "deleted_size": deleted_size, "bytes": max(0, total)}


def configure_logging(
    component: str = "APP",
    config: Optional[dict[str, Any]] = None,
    *,
    force: bool = False,
) -> logging.Logger:
    """
    Root-Logging einmalig einrichten; gibt Logger für `component` zurück.

    config: Ausschnitt config.json["logging"] oder komplettes raw.
    """
    global _configured, _log_dir, _retain_days, _max_total_bytes

    raw = config or {}
    if "logging" in raw and isinstance(raw["logging"], dict):
        lg = raw["logging"]
    else:
        lg = raw

    level_name = str(lg.get("level", DEFAULT_LEVEL))
    log_dir = _expand(str(lg.get("dir", DEFAULT_DIR)))
    max_file_mb = float(lg.get("max_file_mb", DEFAULT_MAX_FILE_MB))
    max_total_mb = float(lg.get("max_total_mb", DEFAULT_MAX_TOTAL_MB))
    retain_days = int(lg.get("retain_days", DEFAULT_RETAIN_DAYS))

    with _lock:
        _log_dir = log_dir
        _retain_days = max(1, retain_days)
        _max_total_bytes = max(1_000_000, int(max_total_mb * 1024 * 1024))

        if _configured and not force:
            cleanup_logs()
            return get_logger(component)

        log_dir.mkdir(parents=True, exist_ok=True)
        cleanup_logs(log_dir, retain_days=_retain_days, max_total_bytes=_max_total_bytes)

        root = logging.getLogger()
        root.handlers.clear()
        root.setLevel(_level_from_name(level_name))

        fmt = UtcFormatter(
            fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
        )

        # Datei: Größe begrenzen; Anzahl Backups aus Gesamtkontingent
        max_bytes = max(256_000, int(max_file_mb * 1024 * 1024))
        backup_count = max(1, int(_max_total_bytes // max_bytes) - 1)
        file_path = log_dir / LOG_BASENAME
        fh = RotatingFileHandler(
            file_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        fh.setLevel(_level_from_name(level_name))
        root.addHandler(fh)

        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        sh.setLevel(_level_from_name(level_name))
        root.addHandler(sh)

        _configured = True

    return get_logger(component)


def get_logger(component: str) -> logging.Logger:
    """Logger für eine Komponente (z. B. RECORDER, UPLOAD, WEB)."""
    name = str(component or "APP").upper().replace(" ", "_")
    return logging.getLogger(name)


def maybe_cleanup(min_interval_s: float = 3600.0) -> None:
    """Gelegentliche Bereinigung (z. B. aus Upload-Schleife)."""
    global _last_cleanup
    if time.time() - _last_cleanup < min_interval_s:
        return
    cleanup_logs()


def _log_files(directory: Path) -> list[Path]:
    """Rotierte Hauptdatei(en): aufzeichnen.log / websdr.log (+ .1…)."""
    names = [LOG_BASENAME]
    # Legacy-Namen mitlesen, falls Prefix gewechselt wurde
    for alt in ("aufzeichnen.log", "websdr.log"):
        if alt not in names:
            names.append(alt)
    parts: list[Path] = []
    seen: set[Path] = set()
    for base in names:
        for i in range(9, 0, -1):
            p = directory / f"{base}.{i}"
            if p.is_file():
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    parts.append(p)
        primary = directory / base
        if primary.is_file():
            rp = primary.resolve()
            if rp not in seen:
                seen.add(rp)
                parts.append(primary)
    return parts


def _parse_line_ts(line: str) -> Optional[datetime]:
    """UTC-Zeitstempel am Zeilenanfang (2026-11-26T21:48:06Z)."""
    global _TS_RE
    import re

    if _TS_RE is None:
        _TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)Z?\b")
    m = _TS_RE.match(line)
    if not m:
        return None
    raw = m.group(1)
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def read_log_tail(
    lines: int = 200,
    *,
    level: Optional[str] = None,
    component: Optional[str] = None,
    log_dir: Optional[Union[str, Path]] = None,
) -> list[str]:
    """Letzte Zeilen aus dem Haupt-Log (+ Rotation), optional gefiltert."""
    directory = Path(log_dir) if log_dir else _log_dir
    collected: list[str] = []
    for p in _log_files(directory):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        collected.extend(text.splitlines())

    if level:
        lv = level.upper()
        collected = [ln for ln in collected if f"[{lv}]" in ln]
    if component:
        comp = component.upper()
        collected = [ln for ln in collected if f"[{comp}]" in ln]

    if lines > 0:
        collected = collected[-lines:]
    return collected


def export_logs(
    from_utc: datetime,
    to_utc: datetime,
    *,
    level: Optional[str] = None,
    component: Optional[str] = None,
    log_dir: Optional[Union[str, Path]] = None,
    max_lines: int = 200_000,
) -> list[str]:
    """
    Logzeilen im Zeitraum [from_utc, to_utc] (UTC, inklusiv).
    Zeilen ohne Zeitstempel werden übersprungen.
    """
    if from_utc.tzinfo is None:
        from_utc = from_utc.replace(tzinfo=timezone.utc)
    if to_utc.tzinfo is None:
        to_utc = to_utc.replace(tzinfo=timezone.utc)
    if to_utc < from_utc:
        from_utc, to_utc = to_utc, from_utc

    directory = Path(log_dir) if log_dir else _log_dir
    out: list[str] = []
    lv = level.upper() if level else None
    comp = component.upper() if component else None

    for p in _log_files(directory):
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.rstrip("\n\r")
                if not line:
                    continue
                ts = _parse_line_ts(line)
                if ts is None:
                    continue
                if ts < from_utc or ts > to_utc:
                    continue
                if lv and f"[{lv}]" not in line:
                    continue
                if comp and f"[{comp}]" not in line:
                    continue
                out.append(line)
                if len(out) >= max_lines:
                    return out
    return out


def log_disk_usage(log_dir: Optional[Path] = None) -> dict[str, float]:
    """Aktuelle Log-Nutzung in MB."""
    directory = Path(log_dir) if log_dir else _log_dir
    total = 0
    count = 0
    if directory.is_dir():
        for p in directory.iterdir():
            if p.is_file():
                try:
                    total += p.stat().st_size
                    count += 1
                except OSError:
                    pass
    return {
        "files": float(count),
        "mb": total / (1024 * 1024),
        "max_total_mb": _max_total_bytes / (1024 * 1024),
        "retain_days": float(_retain_days),
    }
