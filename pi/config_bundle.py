#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Config-Bundle Export / Import / Factory-Reset (AP7).

Enthält config.json (inkl. local_audio + touchdisplay + notify-Flags) +
ftp/nas/telegram (optional Secrets) + optional auth + local_audio_state.
Kein Netzwerk (NM), keine MP3s, kein upload_state / notify_state.
Logos: separat über storage_backup branding/.
"""

from __future__ import annotations

import json
import shutil
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from config_loader import load_config, save_config
from ftp_creds import default_cred, load_cred, save_cred
from storage_nas import default_nas_cred, load_nas_cred, save_nas_cred


def _load_telegram_cred() -> dict[str, str]:
    try:
        from notify_telegram import load_cred as _tg_load

        return dict(_tg_load() or {})
    except Exception:
        return {"bot_token": "", "chat_id": ""}


def _strip_telegram(cred: dict[str, Any]) -> dict[str, Any]:
    return {
        "has_bot_token": bool(cred.get("bot_token")),
        "has_chat_id": bool(cred.get("chat_id")),
        "chat_id": str(cred.get("chat_id") or "") if cred.get("chat_id") else "",
    }


def _clear_telegram_cred() -> None:
    try:
        from notify_telegram import CRED_PATH

        CRED_PATH.unlink(missing_ok=True)
    except Exception:
        pass


FORMAT_VERSION = 1
MAX_IMPORT_BYTES = 1_500_000  # ~1.5 MB

from runtime_home import HOME  # noqa: E402

BUNDLE_BACKUP_DIR = HOME / "config_backups"
LOCAL_AUDIO_STATE_NAME = "local_audio_state.json"
# Sidecar-Dateien neben config.json (Admin-Zugangsdaten / State)
SIDECAR_FILES = (
    "config.json",
    "ftp.json",
    "nas.json",
    "telegram.json",
    "auth.json",
    LOCAL_AUDIO_STATE_NAME,
)


def _software_version() -> str:
    here = Path(__file__).resolve()
    for p in (HOME / "VERSION", here.parents[1] / "VERSION", here.parents[2] / "VERSION"):
        try:
            v = p.read_text(encoding="utf-8").strip()
            if v:
                return f"websdr-{v}"
        except (OSError, IndexError):
            continue
    return "websdr-1.0.0"


SOFTWARE_VERSION = _software_version()


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_file() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def export_filename(*, includes_secrets: bool) -> str:
    kind = "full" if includes_secrets else "safe"
    return f"websdr-config-{kind}-{_utc_file()}.json"


def _strip_ftp(cred: dict[str, Any]) -> dict[str, Any]:
    out = {k: cred.get(k) for k in ("host", "port", "user", "remote_dir", "secure", "verify_tls", "passive")}
    out["has_password"] = bool(cred.get("password"))
    return out


def _strip_nas(cred: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: cred.get(k) or ""
        for k in ("server", "share", "subdir", "username", "domain", "vers")
    }
    out["has_password"] = bool(cred.get("password"))
    return out


def _load_local_audio_state() -> Optional[dict[str, Any]]:
    path = HOME / LOCAL_AUDIO_STATE_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    relays = data.get("monitored_relays")
    if not isinstance(relays, list):
        relays = []
    try:
        volume = max(0, min(100, int(data.get("volume", 50))))
    except (TypeError, ValueError):
        volume = 50
    return {
        "monitored_relays": [str(x) for x in relays if str(x).strip()],
        "muted": bool(data.get("muted")),
        "volume": volume,
    }


def _save_local_audio_state(data: Optional[dict[str, Any]]) -> None:
    path = HOME / LOCAL_AUDIO_STATE_NAME
    if not isinstance(data, dict):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    relays = data.get("monitored_relays")
    if not isinstance(relays, list):
        relays = []
    try:
        volume = max(0, min(100, int(data.get("volume", 50))))
    except (TypeError, ValueError):
        volume = 50
    payload = {
        "monitored_relays": [str(x) for x in relays if str(x).strip()],
        "muted": bool(data.get("muted")),
        "volume": volume,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def build_export(*, includes_secrets: bool, include_auth: bool = False) -> dict[str, Any]:
    cfg = load_config()
    ftp = load_cred()
    nas = load_nas_cred()
    # Display/Audio-Defaults sicherstellen, falls ältere Configs Lücken haben
    try:
        from touchdisplay.display_config import get_local_audio_cfg, get_touchdisplay_cfg

        raw = deepcopy(cfg.raw)
        raw["local_audio"] = get_local_audio_cfg(raw)
        raw["touchdisplay"] = get_touchdisplay_cfg(raw)
    except Exception:
        raw = deepcopy(cfg.raw)
    if not includes_secrets:
        try:
            from fmnet_config import strip_fmnet_secrets

            strip_fmnet_secrets(raw)
        except Exception:
            pass
    bundle: dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "software_version": SOFTWARE_VERSION,
        "exported_at": _utc(),
        "includes_secrets": bool(includes_secrets),
        "network_note": "not_included",
        "config": raw,
        "ftp": deepcopy(ftp) if includes_secrets else _strip_ftp(ftp),
        "nas": deepcopy(nas) if includes_secrets else _strip_nas(nas),
        "telegram": (
            deepcopy(_load_telegram_cred())
            if includes_secrets
            else _strip_telegram(_load_telegram_cred())
        ),
        "auth": None,
        "local_audio_state": _load_local_audio_state(),
    }
    # Secrets-Schutz: config selbst hat keine Kennwörter
    if includes_secrets and include_auth:
        auth_path = HOME / "auth.json"
        try:
            auth = json.loads(auth_path.read_text(encoding="utf-8"))
            if isinstance(auth, dict) and auth.get("password_hash"):
                bundle["auth"] = {
                    "username": auth.get("username"),
                    "password_hash": auth.get("password_hash"),
                    "must_change_password": bool(auth.get("must_change_password")),
                }
        except (OSError, json.JSONDecodeError):
            bundle["auth"] = None
    return bundle


def validate_bundle(data: Any) -> tuple[bool, str]:
    if not isinstance(data, dict):
        return False, "Ungültiges JSON-Objekt."
    try:
        fv = int(data.get("format_version") or 0)
    except (TypeError, ValueError):
        return False, "format_version fehlt oder ungültig."
    if fv < 1 or fv > FORMAT_VERSION:
        return False, f"Nicht unterstützte format_version: {fv}"
    cfg = data.get("config")
    if not isinstance(cfg, dict):
        return False, "Feld „config“ fehlt."
    for key in ("sdr", "audio", "paths", "relays"):
        if key not in cfg:
            return False, f"config.{key} fehlt."
    relays = cfg.get("relays")
    if not isinstance(relays, list):
        return False, "config.relays muss eine Liste sein."
    for i, r in enumerate(relays):
        if not isinstance(r, dict):
            return False, f"Relais[{i}] ungültig."
        if not r.get("id"):
            return False, f"Relais[{i}] ohne id."
        try:
            float(r.get("frequency_hz"))
        except (TypeError, ValueError):
            return False, f"Relais {r.get('id')}: frequency_hz ungültig."
    if "ftp" in data and data["ftp"] is not None and not isinstance(data["ftp"], dict):
        return False, "ftp ungültig."
    if "nas" in data and data["nas"] is not None and not isinstance(data["nas"], dict):
        return False, "nas ungültig."
    if "telegram" in data and data["telegram"] is not None and not isinstance(
        data["telegram"], dict
    ):
        return False, "telegram ungültig."
    if data.get("auth") is not None and not isinstance(data["auth"], dict):
        return False, "auth ungültig."
    las = data.get("local_audio_state")
    if las is not None and not isinstance(las, dict):
        return False, "local_audio_state ungültig."
    return True, "ok"


def _snapshot_current() -> Path:
    """Komplettes Pre-Import/Reset-Backup (config + alle Admin-Sidecars)."""
    BUNDLE_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = _utc_file()
    dest = BUNDLE_BACKUP_DIR / f"bundle-{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    for name in SIDECAR_FILES:
        src = HOME / name
        if src.is_file():
            shutil.copy2(src, dest / name)
    meta = {"saved_utc": _utc(), "files": [p.name for p in dest.iterdir()]}
    (dest / "manifest.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return dest


def _restore_snapshot(snap: Path) -> None:
    for name in SIDECAR_FILES:
        src = snap / name
        dst = HOME / name
        if src.is_file():
            shutil.copy2(src, dst)
        elif name in (LOCAL_AUDIO_STATE_NAME, "telegram.json") and dst.is_file():
            try:
                dst.unlink()
            except OSError:
                pass


def parse_upload(raw: bytes) -> tuple[Optional[dict[str, Any]], str]:
    if len(raw) > MAX_IMPORT_BYTES:
        return None, f"Datei zu groß (max. {MAX_IMPORT_BYTES // 1000} KB)."
    if not raw.strip():
        return None, "Leere Datei."
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"JSON ungültig: {exc}"
    ok, msg = validate_bundle(data)
    if not ok:
        return None, msg
    return data, "ok"


def apply_import(
    bundle: dict[str, Any],
    *,
    import_secrets: bool,
    import_auth: bool,
    replace_relays: bool,
    confirm_network_note: bool,
    restore_source: Optional[str] = None,
) -> tuple[bool, str]:
    """
    Import anwenden. Netzwerk wird nie geändert.
    confirm_network_note: Nutzer bestätigt, dass Netz unverändert bleibt.
    restore_source: usb/nas – steuert Sanitize (fehlende Platten abschalten).
    """
    if not confirm_network_note:
        return False, "Bitte bestätigen: Netzwerk-Einstellungen werden nicht importiert."

    ok, msg = validate_bundle(bundle)
    if not ok:
        return False, msg

    snap = _snapshot_current()
    try:
        cfg_raw = deepcopy(bundle["config"])
        # Keine internen Flags aus Bundle
        cfg_raw.pop("_allow_relay_delete", None)

        # Relais-Schutz: ohne replace bestehende fehlende IDs behalten
        if not replace_relays:
            try:
                cur = json.loads((HOME / "config.json").read_text(encoding="utf-8"))
                old_relays = cur.get("relays") or []
                new_relays = list(cfg_raw.get("relays") or [])
                have = {str(r.get("id")) for r in new_relays if isinstance(r, dict)}
                for r in old_relays:
                    rid = str((r or {}).get("id") or "")
                    if rid and rid not in have:
                        new_relays.append(r)
                        have.add(rid)
                cfg_raw["relays"] = new_relays
            except (OSError, json.JSONDecodeError):
                pass
        else:
            cfg_raw["_allow_relay_delete"] = True

        # Über load_config/save_config (Validierung + Backup)
        # Temporär schreiben und laden
        tmp_cfg = HOME / "config.json.import-tmp"
        tmp_cfg.write_text(
            json.dumps(cfg_raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        try:
            loaded = load_config(tmp_cfg)
        finally:
            try:
                tmp_cfg.unlink(missing_ok=True)
            except OSError:
                pass

        # Speichern in echte Config
        loaded.path = HOME / "config.json"
        loaded.raw = cfg_raw
        if replace_relays:
            loaded.raw["_allow_relay_delete"] = True
        save_config(loaded, HOME / "config.json")

        # FTP
        ftp_in = bundle.get("ftp")
        if isinstance(ftp_in, dict):
            cur_ftp = load_cred()
            merged = default_cred()
            merged.update(cur_ftp)
            for k in ("host", "port", "user", "remote_dir", "secure", "verify_tls", "passive"):
                if k in ftp_in:
                    merged[k] = ftp_in[k]
            if import_secrets and bundle.get("includes_secrets") and "password" in ftp_in:
                merged["password"] = ftp_in.get("password") or ""
            save_cred(merged)

        # NAS
        nas_in = bundle.get("nas")
        if isinstance(nas_in, dict):
            cur_nas = load_nas_cred()
            merged_n = default_nas_cred()
            merged_n.update(cur_nas)
            for k in ("server", "share", "subdir", "username", "domain", "vers"):
                if k in nas_in:
                    merged_n[k] = nas_in[k]
            if import_secrets and bundle.get("includes_secrets") and "password" in nas_in:
                merged_n["password"] = nas_in.get("password") or ""
            save_nas_cred(merged_n)

        # Telegram (Chat-ID immer; Bot-Token nur mit Secrets)
        tg_in = bundle.get("telegram")
        if isinstance(tg_in, dict):
            try:
                from notify_telegram import save_cred as save_tg_cred

                kw: dict[str, Any] = {}
                if tg_in.get("chat_id"):
                    kw["chat_id"] = str(tg_in.get("chat_id") or "")
                if (
                    import_secrets
                    and bundle.get("includes_secrets")
                    and tg_in.get("bot_token")
                ):
                    kw["bot_token"] = str(tg_in.get("bot_token") or "")
                if kw:
                    save_tg_cred(**kw)
            except Exception:
                pass

        # Auth
        if import_auth and isinstance(bundle.get("auth"), dict) and bundle["auth"].get("password_hash"):
            from auth_store import save_auth

            a = bundle["auth"]
            save_auth(
                {
                    "username": a.get("username") or "Admin",
                    "password_hash": a["password_hash"],
                    "must_change_password": bool(a.get("must_change_password", False)),
                }
            )

        # Display-Playliste / Mute (optional in neueren Bundles)
        if "local_audio_state" in bundle:
            _save_local_audio_state(bundle.get("local_audio_state"))

        # Fehlende USB/NAS-Ziele abschalten (Einstellungen bleiben)
        from storage_targets import sanitize_storage_targets

        loaded = load_config(HOME / "config.json")
        notes = sanitize_storage_targets(loaded.raw, restore_source=restore_source)
        if notes:
            save_config(loaded, HOME / "config.json")

        msg_out = f"Import OK. Backup: {snap.name}. Netzwerk unverändert (NetworkManager)."
        if notes:
            msg_out += " " + " · ".join(notes)
        n_rel = len(
            [
                r
                for r in (loaded.raw.get("relays") or [])
                if isinstance(r, dict) and r.get("id")
            ]
        )
        msg_out += f" Relais: {n_rel}."
        return True, msg_out
    except Exception as exc:  # noqa: BLE001
        try:
            _restore_snapshot(snap)
        except Exception:
            pass
        return False, f"Import fehlgeschlagen, alter Stand wiederhergestellt: {exc}"


def factory_defaults_path() -> Path:
    candidates = [
        HOME / "config.factory.json",
        Path(__file__).resolve().parent / "config.factory.json",
        Path(__file__).resolve().parent / "config.json",  # bin-Vorlage
        HOME / "bin" / "config.json",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


def factory_reset(*, confirm_phrase: str) -> tuple[bool, str]:
    if (confirm_phrase or "").strip().upper() != "RESET":
        return False, "Bitte zur Bestätigung RESET eingeben."

    snap = _snapshot_current()
    try:
        src = factory_defaults_path()
        if not src.is_file():
            return False, f"Factory-Vorlage fehlt: {src}"
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "relays" not in raw:
            return False, "Factory-Vorlage ungültig."
        tmp = HOME / "config.json.factory-tmp"
        tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        loaded = load_config(tmp)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        loaded.raw["_allow_relay_delete"] = True
        save_config(loaded, HOME / "config.json")

        save_cred(default_cred())
        save_nas_cred(default_nas_cred())
        _clear_telegram_cred()

        from auth_store import DEFAULT_PASSWORD, DEFAULT_USER, save_auth
        from werkzeug.security import generate_password_hash

        save_auth(
            {
                "username": DEFAULT_USER,
                "password_hash": generate_password_hash(DEFAULT_PASSWORD),
                "must_change_password": True,
            }
        )
        _save_local_audio_state(None)

        return (
            True,
            f"Factory-Reset nur Config/Creds/Auth/Telegram. Aufnahmen unangetastet. Backup: {snap.name}.",
        )
    except Exception as exc:  # noqa: BLE001
        try:
            _restore_snapshot(snap)
        except Exception:
            pass
        return False, f"Factory-Reset fehlgeschlagen, Rollback: {exc}"
