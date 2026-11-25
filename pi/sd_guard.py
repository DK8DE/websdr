#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SD-Karten-Speicherwache.

Zustände (nur Aufnahme, Upload läuft weiter):
  normal       – Aufnehmen erlaubt
  warn         – unter Warnschwelle, Aufnehmen noch erlaubt
  storage_stop – unter Stopp-Schwelle bzw. noch nicht wieder ≥ Wiederanlauf

Hysterese: Stopp bei free < stop_gb, wieder erlaubt erst bei free ≥ resume_gb.
Der systemd-Dienst wird hier nie gestartet – manueller Stopp bleibt Stopp.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

HOME = Path.home() / "websdr"
STATUS_PATH = HOME / "sd_guard.json"

DEFAULTS = {
    "warn_gb": 2.0,
    "stop_gb": 1.0,
    "resume_gb": 3.0,
    "check_interval_s": 30.0,
}


@dataclass
class SdGuardStatus:
    free_gb: float
    total_gb: float
    state: str  # normal | warn | storage_stop
    recording_allowed: bool
    warn_gb: float
    stop_gb: float
    resume_gb: float
    message: str
    updated_utc: str


def _utc() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_sd_guard_cfg(raw: dict[str, Any]) -> dict[str, float]:
    src = raw.get("sd_guard") if isinstance(raw.get("sd_guard"), dict) else {}
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in src:
            try:
                out[k] = float(src[k])
            except (TypeError, ValueError):
                pass
    # Plausibilität: resume >= stop, warn >= stop
    if out["resume_gb"] < out["stop_gb"]:
        out["resume_gb"] = out["stop_gb"]
    if out["warn_gb"] < out["stop_gb"]:
        out["warn_gb"] = out["stop_gb"]
    if out["check_interval_s"] < 5:
        out["check_interval_s"] = 5.0
    return out


def free_space_gb(path: Path) -> tuple[float, float]:
    """(free_gb, total_gb) für den Datenträger von path."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    u = shutil.disk_usage(str(path))
    return u.free / (1024**3), u.total / (1024**3)


def evaluate(
    free_gb: float,
    cfg: dict[str, float],
    *,
    was_stopped: bool,
) -> SdGuardStatus:
    """Zustand aus freiem Speicher und bisherigem Stopp-Flag berechnen."""
    warn_gb = float(cfg["warn_gb"])
    stop_gb = float(cfg["stop_gb"])
    resume_gb = float(cfg["resume_gb"])

    if was_stopped:
        if free_gb >= resume_gb:
            state = "warn" if free_gb < warn_gb else "normal"
            allowed = True
            msg = f"Wiederanlauf: {free_gb:.1f} GB frei (≥ {resume_gb:.1f} GB)"
        else:
            state = "storage_stop"
            allowed = False
            msg = (
                f"Speicherstopp aktiv: {free_gb:.1f} GB frei "
                f"(Wiederanlauf ab {resume_gb:.1f} GB)"
            )
    elif free_gb < stop_gb:
        state = "storage_stop"
        allowed = False
        msg = f"Speicherstopp: nur {free_gb:.1f} GB frei (< {stop_gb:.1f} GB)"
    elif free_gb < warn_gb:
        state = "warn"
        allowed = True
        msg = f"Speicherwarnung: {free_gb:.1f} GB frei (< {warn_gb:.1f} GB)"
    else:
        state = "normal"
        allowed = True
        msg = f"Speicher OK: {free_gb:.1f} GB frei"

    return SdGuardStatus(
        free_gb=round(free_gb, 3),
        total_gb=0.0,
        state=state,
        recording_allowed=allowed,
        warn_gb=warn_gb,
        stop_gb=stop_gb,
        resume_gb=resume_gb,
        message=msg,
        updated_utc=_utc(),
    )


def write_status(status: SdGuardStatus, path: Path = STATUS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "free_gb": status.free_gb,
        "total_gb": status.total_gb,
        "state": status.state,
        "recording_allowed": status.recording_allowed,
        "warn_gb": status.warn_gb,
        "stop_gb": status.stop_gb,
        "resume_gb": status.resume_gb,
        "message": status.message,
        "updated_utc": status.updated_utc,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_status(path: Path = STATUS_PATH) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


class SdGuard:
    """Periodische Prüfung für multi_rx."""

    def __init__(self, recordings_dir: Path, raw_config: dict[str, Any]) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.cfg = get_sd_guard_cfg(raw_config)
        self._lock = threading.Lock()
        self._stopped = False
        self._last_check = 0.0
        self._status = self.check(force=True)

    def reload_config(self, raw_config: dict[str, Any]) -> None:
        with self._lock:
            self.cfg = get_sd_guard_cfg(raw_config)

    def check(self, force: bool = False) -> SdGuardStatus:
        with self._lock:
            now = time.time()
            if not force and (now - self._last_check) < self.cfg["check_interval_s"]:
                return self._status
            free, total = free_space_gb(self.recordings_dir)
            st = evaluate(free, self.cfg, was_stopped=self._stopped)
            st.total_gb = round(total, 3)
            # Hysterese-Flag pflegen
            if st.state == "storage_stop":
                self._stopped = True
            elif st.recording_allowed and free >= self.cfg["resume_gb"]:
                self._stopped = False
            self._status = st
            self._last_check = now
            try:
                write_status(st)
            except OSError:
                pass
            return st

    @property
    def recording_allowed(self) -> bool:
        return self.check().recording_allowed

    @property
    def status(self) -> SdGuardStatus:
        return self.check()
