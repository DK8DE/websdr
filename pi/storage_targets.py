#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unabhängige Speicherziele: usb / nas / ftp.

Priorität der Zustellung: zuerst USB/HDD, dann NAS, zuletzt FTP.

Config unter config.json → "storage":
  {
    "usb": {"enabled": false, "uuid": "", "mount_point": "/mnt/websdr-usb",
            "subdir": "websdr", "min_free_gb": 10, "target_free_gb": 20,
            "cleanup_enabled": true},
    "nas": {"enabled": false, "mount_point": "/mnt/websdr-nas",
            "subdir": "websdr"},
    "ftp": {"enabled": true},
    "ignore_nas_if_ftp_ok": false
  }
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Optional

# Reihenfolge = Speicher-Priorität (lokal zuerst)
TARGETS = ("usb", "nas", "ftp")

DEFAULT_STORAGE: dict[str, Any] = {
    "ftp": {"enabled": True},
    "usb": {
        "enabled": False,
        "uuid": "",
        "mount_point": "/mnt/websdr-usb",
        "subdir": "websdr",
        "min_free_gb": 10.0,
        "target_free_gb": 20.0,
        "cleanup_enabled": True,
        "retention_days": 0,  # 0 = unendlich
    },
    "nas": {
        "enabled": False,
        "mount_point": "/mnt/websdr-nas",
        "subdir": "websdr",
        "retention_days": 0,  # 0 = unendlich
    },
    "ignore_nas_if_ftp_ok": False,
    # Ziel-Backups (USB/NAS): Passwörter mit aufnehmen (Standard an)
    "backup_include_secrets": True,
    # Nutzer hat manuellen Config-Export bestätigt (nur-FTP-Hinweis)
    "backup_manual_export_acked": False,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_storage(raw: dict[str, Any]) -> dict[str, Any]:
    """storage-Abschnitt mit Defaults mergen."""
    out = deepcopy(DEFAULT_STORAGE)
    src = raw.get("storage") if isinstance(raw.get("storage"), dict) else {}
    for key in TARGETS:
        if isinstance(src.get(key), dict):
            out[key].update(src[key])
            out[key]["enabled"] = bool(out[key].get("enabled", False))
    out["ignore_nas_if_ftp_ok"] = bool(src.get("ignore_nas_if_ftp_ok", False))
    if "backup_include_secrets" in src:
        out["backup_include_secrets"] = bool(src.get("backup_include_secrets"))
    else:
        out["backup_include_secrets"] = True
    out["backup_manual_export_acked"] = bool(src.get("backup_manual_export_acked", False))
    for key in ("usb", "nas"):
        try:
            out[key]["retention_days"] = max(0, int(float((out[key] or {}).get("retention_days") or 0)))
        except (TypeError, ValueError):
            out[key]["retention_days"] = 0
    # Abwärtskompatibel: altes upload.enabled
    up = raw.get("upload") if isinstance(raw.get("upload"), dict) else {}
    if "ftp" not in (src or {}) and "enabled" in up:
        out["ftp"]["enabled"] = bool(up.get("enabled", True))
    return out


def enabled_targets(storage: dict[str, Any]) -> list[str]:
    return [t for t in TARGETS if bool((storage.get(t) or {}).get("enabled"))]


def any_target_enabled(storage: dict[str, Any]) -> bool:
    return bool(enabled_targets(storage))


def sanitize_storage_targets(
    raw: dict[str, Any],
    *,
    restore_source: Optional[str] = None,
) -> list[str]:
    """
    Nach Import/Restore: nicht verfügbare USB/NAS-Ziele abschalten, Config behalten.

    restore_source: „usb“/„nas“ – Restore-Quelle bleibt bevorzugt an, wenn sie mountbar ist.
    """
    from pathlib import Path

    from storage_fs import is_mount_usable

    notes: list[str] = []
    storage = get_storage(raw)
    src = (restore_source or "").strip().lower()

    usb = dict(storage.get("usb") or {})
    if usb.get("enabled"):
        mp = Path(str(usb.get("mount_point") or DEFAULT_STORAGE["usb"]["mount_point"]))
        uuid = str(usb.get("uuid") or "")
        ok, msg = is_mount_usable(mp, expect_uuid=uuid)
        if not ok and src == "usb":
            # Quelle war USB: UUID ggf. neu – ohne UUID nochmals prüfen
            ok, msg = is_mount_usable(mp)
        if not ok:
            usb["enabled"] = False
            notes.append(f"USB deaktiviert ({msg})")
    storage["usb"] = usb

    nas = dict(storage.get("nas") or {})
    if nas.get("enabled"):
        mp = Path(str(nas.get("mount_point") or DEFAULT_STORAGE["nas"]["mount_point"]))
        ok, msg = is_mount_usable(mp)
        if not ok:
            try:
                from storage_nas import ensure_mounted

                ok, msg = ensure_mounted(nas)
            except Exception as exc:  # noqa: BLE001
                ok, msg = False, str(exc)
        if not ok:
            nas["enabled"] = False
            notes.append(f"NAS deaktiviert ({msg})")
    storage["nas"] = nas

    raw["storage"] = storage
    return notes


def default_target_status(status: str = "pending") -> dict[str, Any]:
    return {
        "status": status,
        "attempts": 0,
        "last_error": "",
        "updated_utc": "",
    }


def migrate_recording_entry(entry: Any) -> dict[str, Any]:
    """Altes Format {day,relay,uploaded_utc} → targets.ftp=completed.

    Wichtig: Nur uploaded_utc bedeutet „FTP war fertig“. Bloßes day/relay
    (neue Aufnahme ohne targets) darf FTP NICHT auf completed setzen – sonst
    überspringt die Queue den Upload, bis der Remote-Abgleich Minuten später
    nachbessert.
    """
    if not isinstance(entry, dict):
        return {
            "day": "",
            "relay": "",
            "targets": {t: default_target_status("disabled") for t in TARGETS},
        }
    if "targets" in entry and isinstance(entry["targets"], dict):
        targets = {}
        for t in TARGETS:
            cur = entry["targets"].get(t) or {}
            targets[t] = {
                "status": str(cur.get("status") or "pending"),
                "attempts": int(cur.get("attempts") or 0),
                "last_error": str(cur.get("last_error") or ""),
                "updated_utc": str(cur.get("updated_utc") or ""),
            }
        return {
            "day": str(entry.get("day") or ""),
            "relay": str(entry.get("relay") or ""),
            "targets": targets,
        }
    # Altformat ohne targets: FTP nur bei uploaded_utc als erledigt werten
    targets = {t: default_target_status("disabled") for t in TARGETS}
    if entry.get("uploaded_utc"):
        targets["ftp"] = {
            "status": "completed",
            "attempts": 0,
            "last_error": "",
            "updated_utc": str(entry.get("uploaded_utc") or utc_now()),
        }
    return {
        "day": str(entry.get("day") or ""),
        "relay": str(entry.get("relay") or ""),
        "targets": targets,
    }


def ensure_entry_targets(
    entry: dict[str, Any], enabled: list[str]
) -> dict[str, Any]:
    """Für aktivierte Ziele pending setzen, deaktivierte als disabled markieren."""
    entry = migrate_recording_entry(entry)
    for t in TARGETS:
        st = entry["targets"].setdefault(t, default_target_status("pending"))
        if t not in enabled:
            st["status"] = "disabled"
            st["last_error"] = ""
        elif st.get("status") == "disabled":
            st["status"] = "pending"
            st["updated_utc"] = ""
    return entry


def target_done(entry: dict[str, Any], name: str) -> bool:
    entry = migrate_recording_entry(entry)
    return (entry["targets"].get(name) or {}).get("status") == "completed"


def all_required_done(entry: dict[str, Any], enabled: list[str], storage: dict[str, Any]) -> bool:
    """True, wenn alle Pflichtziele erledigt (NAS optional ignorierbar nach FTP)."""
    entry = migrate_recording_entry(entry)
    ignore_nas = bool(storage.get("ignore_nas_if_ftp_ok")) and target_done(entry, "ftp")
    for t in enabled:
        if t == "nas" and ignore_nas:
            continue
        if not target_done(entry, t):
            return False
    return True


def mark_target(
    entry: dict[str, Any],
    name: str,
    *,
    status: str,
    error: str = "",
    bump_attempt: bool = False,
) -> dict[str, Any]:
    entry = migrate_recording_entry(entry)
    t = entry["targets"].setdefault(name, default_target_status())
    if bump_attempt:
        t["attempts"] = int(t.get("attempts") or 0) + 1
    t["status"] = status
    t["last_error"] = error[:500] if error else ""
    t["updated_utc"] = utc_now()
    return entry


def needs_delivery(entry: Optional[dict[str, Any]], name: str, enabled: list[str]) -> bool:
    if name not in enabled:
        return False
    if entry is None:
        return True
    entry = migrate_recording_entry(entry)
    st = (entry["targets"].get(name) or {}).get("status")
    return st in ("pending", "error", "", None)


def local_priors_ready_for_ftp(entry: Optional[dict[str, Any]], enabled: list[str]) -> bool:
    """
    FTP erst, wenn USB (falls aktiv) nicht mehr 'pending' ist.

    NAS blockiert FTP bewusst nicht: CIFS kann langsam/voll sein und würde sonst
    die Online-Warteschlange unnötig stauen. USB bleibt die schnelle lokale Priorität;
    completed/error/disabled → FTP darf (defektes USB blockiert nicht dauerhaft).
    """
    if entry is None:
        # Noch kein State → erst USB anlegen/abarbeiten, falls aktiv
        return "usb" not in enabled
    entry = migrate_recording_entry(entry)
    if "usb" not in enabled:
        return True
    st = (entry["targets"].get("usb") or {}).get("status")
    return st not in ("pending", "", None)
