#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Persistente Einstellungen der PC-Transkript-GUI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ENGINES = ("faster_whisper", "whisper_cpp")
MODELS = ("small", "base", "tiny")
DEVICES = ("auto", "cuda", "cpu")

DEFAULTS: dict[str, Any] = {
    "pi_host": "192.168.0.40",
    "ssh_port": 22,
    "ssh_user": "dk8de",
    "ssh_password": "",
    "ssh_key_path": "",
    # automatisch nach „Verbinden“
    "audio_mode": "ssh",
    "ssh_recordings_root": "",
    "storage_target": "",
    "storage_label": "",
    "engine": "faster_whisper",
    "model": "small",
    "device": "auto",
    "language": "de",
    "threads": max(1, min(8, (os.cpu_count() or 4) - 1)),
    "write_local_sidecar": False,
    # Legacy-Felder (werden beim Laden gemappt)
    "pi_port": 8088,
    "pi_https": False,
    "pi_user": "",
    "pi_password": "",
    "local_root": "",
}


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / "Aufzeichnen"
    d.mkdir(parents=True, exist_ok=True)
    return d / "transcript_gui.json"


def load_settings() -> dict[str, Any]:
    path = settings_path()
    data = dict(DEFAULTS)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    # Legacy: früher Web-Login-Felder → SSH-User/Pass
    if not str(data.get("ssh_user") or "").strip():
        legacy_user = str(data.get("pi_user") or "").strip()
        if legacy_user and legacy_user.lower() != "admin":
            data["ssh_user"] = legacy_user
    if not str(data.get("ssh_password") or "") and data.get("pi_password"):
        # nur übernehmen wenn kein ssh_password gesetzt
        if str(data.get("pi_user") or "").lower() != "admin":
            data["ssh_password"] = str(data.get("pi_password") or "")
    eng = str(data.get("engine") or "faster_whisper")
    data["engine"] = eng if eng in ENGINES else "faster_whisper"
    model = str(data.get("model") or "small").lower()
    data["model"] = model if model in MODELS else "small"
    dev = str(data.get("device") or "auto").lower()
    data["device"] = dev if dev in DEVICES else "auto"
    data["audio_mode"] = "ssh"
    try:
        data["ssh_port"] = int(data.get("ssh_port") or 22)
    except (TypeError, ValueError):
        data["ssh_port"] = 22
    try:
        data["threads"] = max(1, min(16, int(data.get("threads") or 4)))
    except (TypeError, ValueError):
        data["threads"] = 4
    data["ssh_user"] = str(data.get("ssh_user") or "dk8de").strip() or "dk8de"
    return data


def save_settings(data: dict[str, Any]) -> Path:
    merged = load_settings()
    merged.update(data or {})
    path = settings_path()
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
