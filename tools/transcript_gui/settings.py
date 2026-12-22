#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Persistente Einstellungen der PC-Transkript-GUI."""

from __future__ import annotations

import json
import os
import platform
import uuid
from pathlib import Path
from typing import Any

ENGINES = ("faster_whisper", "whisper_cpp")
MODELS = ("small", "base", "tiny")
DEVICES = ("auto", "cuda", "cpu")
UI_LANGS = ("system", "de", "en")
TRANSCRIPT_LANGS = ("de", "en")


def _default_engine() -> str:
    """armv7/armhf: kein ctranslate2-Wheel → whisper.cpp als Default."""
    forced = str(os.environ.get("TRANSCRIPT_DEFAULT_ENGINE") or "").strip().lower()
    if forced in ENGINES:
        return forced
    mach = (platform.machine() or "").lower()
    if mach in ("armv7l", "armv6l", "armhf"):
        return "whisper_cpp"
    return "faster_whisper"


DEFAULTS: dict[str, Any] = {
    "pi_host": "192.168.0.40",
    "ssh_port": 22,
    "ssh_user": "dk8de",
    "ssh_password": "",
    "ssh_key_path": "",
    "pis": [],
    # automatisch nach „Verbinden“
    "audio_mode": "ssh",
    "ssh_recordings_root": "",
    "storage_target": "",
    "storage_label": "",
    "engine": _default_engine(),
    "model": "small",
    "device": "auto",
    "language": "de",
    "ui_lang": "system",
    "threads": max(1, min(8, (os.cpu_count() or 4) - 1)),
    "write_local_sidecar": False,
    # Queue-Polling & Auto-Abarbeiten
    "auto_refresh_sec": 10,
    "auto_process_enabled": False,
    "auto_process_threshold": 4,
    # Legacy-Felder (werden beim Laden gemappt)
    "pi_port": 8088,
    "pi_https": False,
    "pi_user": "",
    "pi_password": "",
    "local_root": "",
}


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / "Transcript"
    d.mkdir(parents=True, exist_ok=True)
    path = d / "transcript_gui.json"
    # Legacy: frühere Config unter ~/.config/Aufzeichnen/
    if not path.is_file():
        legacy = Path(base) / "Aufzeichnen" / "transcript_gui.json"
        if legacy.is_file():
            try:
                path.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                return legacy
    return path


def new_pi_id() -> str:
    return uuid.uuid4().hex[:12]


def normalize_pi_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    host = str(raw.get("host") or raw.get("pi_host") or "").strip()
    if not host:
        return None
    try:
        port = int(raw.get("port") or raw.get("ssh_port") or 22)
    except (TypeError, ValueError):
        port = 22
    pid = str(raw.get("id") or "").strip() or new_pi_id()
    name = str(raw.get("name") or "").strip() or host
    user = str(raw.get("user") or raw.get("ssh_user") or "dk8de").strip() or "dk8de"
    password = str(raw.get("password") or raw.get("ssh_password") or "")
    enabled = bool(raw.get("enabled", True))
    return {
        "id": pid,
        "name": name,
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "enabled": enabled,
        "ssh_recordings_root": str(raw.get("ssh_recordings_root") or ""),
        "storage_target": str(raw.get("storage_target") or ""),
        "storage_label": str(raw.get("storage_label") or ""),
    }


def legacy_pi_from_flat(data: dict[str, Any]) -> dict[str, Any] | None:
    host = str(data.get("pi_host") or "").strip()
    if not host:
        return None
    return normalize_pi_entry(
        {
            "id": "legacy",
            "name": host,
            "host": host,
            "port": data.get("ssh_port") or 22,
            "user": data.get("ssh_user") or "dk8de",
            "password": data.get("ssh_password") or "",
            "enabled": True,
            "ssh_recordings_root": data.get("ssh_recordings_root") or "",
            "storage_target": data.get("storage_target") or "",
            "storage_label": data.get("storage_label") or "",
        }
    )


def normalize_pis(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_list = data.get("pis")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw_list, list) and raw_list:
        for item in raw_list:
            pi = normalize_pi_entry(item)
            if pi is None:
                continue
            if pi["id"] in seen:
                pi["id"] = new_pi_id()
            seen.add(pi["id"])
            out.append(pi)
    if not out:
        legacy = legacy_pi_from_flat(data)
        if legacy is not None:
            out.append(legacy)
    return out


def enabled_pis(data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if data is None:
        data = load_settings()
    return [p for p in normalize_pis(data) if p.get("enabled") and p.get("host")]


def pi_settings_probe(
    pi: dict[str, Any], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Settings-Dict für connect_and_discover / SshBridge (ein Pi)."""
    root = settings if isinstance(settings, dict) else {}
    return {
        "pi_host": str(pi.get("host") or ""),
        "ssh_user": str(pi.get("user") or "dk8de"),
        "ssh_password": str(pi.get("password") or ""),
        "ssh_port": int(pi.get("port") or 22),
        "ssh_key_path": str(pi.get("key_path") or root.get("ssh_key_path") or ""),
        "ssh_recordings_root": str(pi.get("ssh_recordings_root") or ""),
        "storage_target": str(pi.get("storage_target") or ""),
        "storage_label": str(pi.get("storage_label") or ""),
    }


def sync_legacy_from_pis(data: dict[str, Any]) -> None:
    """Erstes/enabled Pi → Legacy-Felder (Kompatibilität)."""
    pis = normalize_pis(data)
    data["pis"] = pis
    primary = next((p for p in pis if p.get("enabled")), pis[0] if pis else None)
    if primary is None:
        return
    data["pi_host"] = primary["host"]
    data["ssh_user"] = primary["user"]
    data["ssh_password"] = primary["password"]
    data["ssh_port"] = primary["port"]
    if primary.get("ssh_recordings_root"):
        data["ssh_recordings_root"] = primary["ssh_recordings_root"]
    if primary.get("storage_target"):
        data["storage_target"] = primary["storage_target"]
    if primary.get("storage_label"):
        data["storage_label"] = primary["storage_label"]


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
        if str(data.get("pi_user") or "").lower() != "admin":
            data["ssh_password"] = str(data.get("pi_password") or "")
    eng = str(data.get("engine") or "faster_whisper")
    data["engine"] = eng if eng in ENGINES else "faster_whisper"
    model = str(data.get("model") or "small").lower()
    data["model"] = model if model in MODELS else "small"
    dev = str(data.get("device") or "auto").lower()
    data["device"] = dev if dev in DEVICES else "auto"
    lang = str(data.get("language") or "de").strip().lower()
    data["language"] = lang if lang in TRANSCRIPT_LANGS else "de"
    data["audio_mode"] = "ssh"
    try:
        data["ssh_port"] = int(data.get("ssh_port") or 22)
    except (TypeError, ValueError):
        data["ssh_port"] = 22
    try:
        data["threads"] = max(1, min(16, int(data.get("threads") or 4)))
    except (TypeError, ValueError):
        data["threads"] = 4
    try:
        data["auto_refresh_sec"] = max(5, min(120, int(data.get("auto_refresh_sec") or 10)))
    except (TypeError, ValueError):
        data["auto_refresh_sec"] = 10
    try:
        data["auto_process_threshold"] = max(1, min(500, int(data.get("auto_process_threshold") or 4)))
    except (TypeError, ValueError):
        data["auto_process_threshold"] = 4
    data["auto_process_enabled"] = bool(data.get("auto_process_enabled"))
    data["ssh_user"] = str(data.get("ssh_user") or "dk8de").strip() or "dk8de"
    ui = str(data.get("ui_lang") or "system").strip().lower()
    data["ui_lang"] = ui if ui in UI_LANGS else "system"
    sync_legacy_from_pis(data)
    return data


def save_settings(data: dict[str, Any]) -> Path:
    merged = load_settings()
    merged.update(data or {})
    if "pis" in (data or {}):
        merged["pis"] = [
            p for p in (normalize_pi_entry(x) for x in (data.get("pis") or [])) if p
        ]
    sync_legacy_from_pis(merged)
    path = settings_path()
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
