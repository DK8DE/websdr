#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Config-/Branding-Backup auf angehakte USB/NAS-Ziele.

  <root>/backup/config-bundle.json
  <root>/backup/branding/   (Logos + branding.json)
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from config_bundle import apply_import, build_export, validate_bundle
from config_loader import load_config, save_config
from player_branding import site_dir
from player_sources import fs_roots
from runtime_home import HOME
from storage_targets import get_storage

BUNDLE_NAME = "config-bundle.json"
BACKUP_DIRNAME = "backup"
BRANDING_DIRNAME = "branding"
LOGO_NAMES = ("logo-dark.jpg", "logo-light.jpg", "branding.json", "favicon.ico")


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def backup_include_secrets(raw: Optional[dict[str, Any]] = None) -> bool:
    raw = raw if isinstance(raw, dict) else load_config().raw
    return bool(get_storage(raw).get("backup_include_secrets", True))


def only_ftp_targets(raw: Optional[dict[str, Any]] = None) -> bool:
    """True wenn nur FTP angehakt ist (kein USB/NAS)."""
    st = get_storage(raw if isinstance(raw, dict) else load_config().raw)
    disk = [k for k in ("usb", "nas") if bool((st.get(k) or {}).get("enabled"))]
    ftp = bool((st.get("ftp") or {}).get("enabled"))
    return ftp and not disk


def needs_manual_export_reminder(raw: Optional[dict[str, Any]] = None) -> bool:
    raw = raw if isinstance(raw, dict) else load_config().raw
    st = get_storage(raw)
    if not only_ftp_targets(raw):
        return False
    return not bool(st.get("backup_manual_export_acked"))


def mark_manual_export_acked(raw: Optional[dict[str, Any]] = None) -> None:
    cfg = load_config()
    if isinstance(raw, dict):
        cfg.raw = raw
    storage = get_storage(cfg.raw)
    storage["backup_manual_export_acked"] = True
    cfg.raw["storage"] = storage
    save_config(cfg, cfg.path or (HOME / "config.json"))


def set_backup_include_secrets(enabled: bool, *, mirror_now: bool = True) -> list[str]:
    cfg = load_config()
    cfg.raw.setdefault("storage", {})["backup_include_secrets"] = bool(enabled)
    save_config(cfg, cfg.path or (HOME / "config.json"))
    if mirror_now:
        return mirror_all(cfg.raw)
    return []


def bundle_path(root: Path) -> Path:
    return root / BACKUP_DIRNAME / BUNDLE_NAME


def branding_backup_dir(root: Path) -> Path:
    return root / BACKUP_DIRNAME / BRANDING_DIRNAME


def _atomic_write_json(path: Path, data: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    tmp.replace(path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _copy_branding_to(root: Path) -> int:
    site = site_dir()
    if not site.is_dir():
        return 0
    dest = branding_backup_dir(root)
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for name in LOGO_NAMES:
        src = site / name
        if not src.is_file():
            continue
        target = dest / name
        tmp = target.with_name(target.name + ".tmp")
        shutil.copy2(src, tmp)
        tmp.replace(target)
        n += 1
    return n


def write_bundle_to_root(
    root: Path,
    raw: Optional[dict[str, Any]] = None,
    *,
    include_secrets: Optional[bool] = None,
) -> Path:
    raw = raw if isinstance(raw, dict) else load_config().raw
    if include_secrets is None:
        include_secrets = backup_include_secrets(raw)
    bundle = build_export(includes_secrets=include_secrets, include_auth=include_secrets)
    path = bundle_path(root)
    _atomic_write_json(path, bundle, mode=0o600)
    _copy_branding_to(root)
    return path


def mirror_all(raw: Optional[dict[str, Any]] = None) -> list[str]:
    """Bundle (+ Branding) auf alle angehakten gemounteten Ziele schreiben."""
    raw = raw if isinstance(raw, dict) else load_config().raw
    done: list[str] = []
    secrets = backup_include_secrets(raw)
    for name, root in fs_roots(raw):
        try:
            write_bundle_to_root(root, raw, include_secrets=secrets)
            done.append(name)
        except OSError:
            continue
    return done


def mirror_if_stale(raw: Optional[dict[str, Any]] = None, *, max_age_s: float = 3600) -> list[str]:
    """Nachzieh: fehlende oder ältere Bundles aktualisieren."""
    raw = raw if isinstance(raw, dict) else load_config().raw
    done: list[str] = []
    now = datetime.now(timezone.utc).timestamp()
    for name, root in fs_roots(raw):
        path = bundle_path(root)
        try:
            if path.is_file():
                age = now - path.stat().st_mtime
                if age < max_age_s:
                    continue
            write_bundle_to_root(root, raw)
            done.append(name)
        except OSError:
            continue
    return done


def read_bundle_file(path: Path) -> tuple[Optional[dict[str, Any]], str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, str(exc)
    if len(raw) > 1_500_000:
        return None, "Bundle zu groß"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"JSON ungültig: {exc}"
    ok, msg = validate_bundle(data)
    if not ok:
        return None, msg
    return data, "ok"


def list_disk_bundles(raw: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Gefundene Bundles auf gemounteten angehakten Zielen."""
    raw = raw if isinstance(raw, dict) else load_config().raw
    out: list[dict[str, Any]] = []
    for name, root in fs_roots(raw):
        path = bundle_path(root)
        if not path.is_file():
            continue
        data, msg = read_bundle_file(path)
        if data is None:
            out.append(
                {
                    "source": name,
                    "path": str(path),
                    "ok": False,
                    "error": msg,
                    "exported_at": "",
                    "includes_secrets": False,
                    "relay_count": 0,
                    "callsign": "",
                }
            )
            continue
        cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
        relays = cfg.get("relays") if isinstance(cfg.get("relays"), list) else []
        out.append(
            {
                "source": name,
                "path": str(path),
                "ok": True,
                "error": "",
                "exported_at": str(data.get("exported_at") or ""),
                "includes_secrets": bool(data.get("includes_secrets")),
                "relay_count": len(relays),
                "callsign": str(cfg.get("station_callsign") or ""),
                "software_version": str(data.get("software_version") or ""),
            }
        )
    return out


def local_config_mtime_iso() -> str:
    p = HOME / "config.json"
    try:
        ts = p.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return ""


def bundle_older_than_local(exported_at: str) -> bool:
    """True wenn Bundle-Zeitstempel älter als lokale config.json."""
    local = local_config_mtime_iso()
    if not exported_at or not local:
        return False
    return exported_at < local


def restore_bundle_from_source(
    source: str,
    raw: Optional[dict[str, Any]] = None,
    *,
    replace_relays: bool = True,
) -> tuple[bool, str]:
    raw = raw if isinstance(raw, dict) else load_config().raw
    source = (source or "").strip().lower()
    for name, root in fs_roots(raw):
        if name != source:
            continue
        data, msg = read_bundle_file(bundle_path(root))
        if data is None:
            return False, msg
        has_secrets = bool(data.get("includes_secrets"))
        ok, imsg = apply_import(
            data,
            import_secrets=has_secrets,
            import_auth=has_secrets and isinstance(data.get("auth"), dict),
            replace_relays=replace_relays,
            confirm_network_note=True,
        )
        if ok:
            # Branding zurück
            bdir = branding_backup_dir(root)
            site = site_dir()
            site.mkdir(parents=True, exist_ok=True)
            if bdir.is_dir():
                for name_f in LOGO_NAMES:
                    src = bdir / name_f
                    if src.is_file():
                        shutil.copy2(src, site / name_f)
        return ok, imsg
    return False, f"Kein Bundle für Quelle „{source}“."


def restore_index_from_root(root: Path, index_dir: Path) -> tuple[int, str]:
    """data/ vom Archiv → lokaler Index. Fallback: nichts wenn data fehlt."""
    src = root / "data"
    if not src.is_dir():
        return 0, "Kein data/-Ordner auf dem Ziel"
    index_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for path in src.rglob("*"):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        rel = path.relative_to(src)
        dest = index_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copy2(path, tmp)
        tmp.replace(dest)
        n += 1
    return n, "ok"
