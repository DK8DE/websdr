#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Zeitplan für automatische Sicherungen (SQLite + Config-Bundle).

Läuft im Upload-Dienst über db_backup.maybe_backup(): lokal konfigurierte
Uhrzeiten (z. B. 23:00 oder 06:00/12:00/18:00/00:00) und optional alle N Tage.
Bei Erfolg optional Telegram (notify.events.backup).
"""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

import db

DEFAULT_BACKUP: dict[str, Any] = {
    "schedule_enabled": True,
    "interval_days": 1,
    "times": ["03:00"],
}

_TIME_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?$")
KV_LAST_SLOT = "backup_schedule_last_slot"
KV_LAST_DAY = "backup_schedule_last_day"
KV_LAST_INFO = "backup_schedule_info"


def _log(msg: str) -> None:
    try:
        from app_log import get_logger

        get_logger("BACKUP").info("%s", msg)
    except Exception:  # noqa: BLE001
        print(msg)


def parse_times(raw: Any) -> list[str]:
    """Liste 'HH:MM' normalisieren; '6' → 06:00; leer → Default."""
    items: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[,;\s]+", raw.strip())
        items = [p for p in parts if p]
    elif isinstance(raw, (list, tuple)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        m = _TIME_RE.match(item)
        if not m:
            continue
        h = int(m.group(1))
        mi = int(m.group(2) or 0)
        if h > 23 or mi > 59:
            continue
        key = f"{h:02d}:{mi:02d}"
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out or list(DEFAULT_BACKUP["times"])


def get_backup_cfg(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if raw is None:
        try:
            from config_loader import load_config

            raw = load_config().raw
        except Exception:  # noqa: BLE001
            raw = {}
    src = (raw or {}).get("backup") if isinstance(raw, dict) else {}
    if not isinstance(src, dict):
        src = {}
    out = deepcopy(DEFAULT_BACKUP)
    if "schedule_enabled" in src:
        out["schedule_enabled"] = bool(src.get("schedule_enabled"))
    try:
        days = int(src.get("interval_days", out["interval_days"]))
        out["interval_days"] = min(30, max(1, days))
    except (TypeError, ValueError):
        pass
    out["times"] = parse_times(src.get("times", out["times"]))
    return out


def times_to_form(times: list[str]) -> str:
    return ", ".join(times)


def _parse_hm(hm: str) -> time:
    h, m = hm.split(":")
    return time(int(h), int(m))


def _parse_slot(s: str) -> Optional[datetime]:
    s = (s or "").strip()
    if not s:
        return None
    tz = datetime.now().astimezone().tzinfo
    try:
        # lokal ohne Offset: 2026-12-04T23:00
        return datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=tz)
    except ValueError:
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
        except ValueError:
            return None


def _slot_id(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def _is_backup_day(d: date, last_day: Optional[date], interval_days: int) -> bool:
    if last_day is None:
        return True
    if d == last_day:
        return True
    return (d - last_day).days >= interval_days


def due_slot(
    bcfg: Optional[dict[str, Any]] = None,
    *,
    now_local: Optional[datetime] = None,
) -> Optional[datetime]:
    """Nächster fälliger Slot ≤ jetzt, oder None."""
    bcfg = bcfg or get_backup_cfg()
    if not bcfg.get("schedule_enabled"):
        return None
    now = now_local or datetime.now().astimezone()
    interval = int(bcfg.get("interval_days") or 1)
    times = parse_times(bcfg.get("times"))
    last_slot = _parse_slot(str(db.kv_get(KV_LAST_SLOT) or ""))
    last_day_s = str(db.kv_get(KV_LAST_DAY) or "").strip()
    last_day: Optional[date] = None
    if last_day_s:
        try:
            last_day = date.fromisoformat(last_day_s[:10])
        except ValueError:
            last_day = None

    lookback = timedelta(days=max(interval, 1) + 1)
    start = now - lookback
    candidates: list[datetime] = []
    d = start.date()
    while d <= now.date():
        if _is_backup_day(d, last_day, interval):
            for hm in times:
                slot = datetime.combine(d, _parse_hm(hm), tzinfo=now.tzinfo)
                if start < slot <= now:
                    candidates.append(slot)
        d += timedelta(days=1)
    candidates.sort()
    # Nur den jüngsten fälligen Slot (ein Nachholen nach Ausfall, kein Burst)
    due: Optional[datetime] = None
    for slot in candidates:
        if last_slot is None or slot > last_slot:
            due = slot
    return due


def next_slot_after(
    bcfg: Optional[dict[str, Any]] = None,
    *,
    now_local: Optional[datetime] = None,
) -> Optional[datetime]:
    """Nächster künftiger Slot (Anzeige in der UI)."""
    bcfg = bcfg or get_backup_cfg()
    if not bcfg.get("schedule_enabled"):
        return None
    now = now_local or datetime.now().astimezone()
    interval = int(bcfg.get("interval_days") or 1)
    times = sorted(parse_times(bcfg.get("times")), key=_parse_hm)
    last_day_s = str(db.kv_get(KV_LAST_DAY) or "").strip()
    last_day: Optional[date] = None
    if last_day_s:
        try:
            last_day = date.fromisoformat(last_day_s[:10])
        except ValueError:
            last_day = None
    d = now.date()
    for _ in range(interval + 370):
        if _is_backup_day(d, last_day, interval):
            for hm in times:
                slot = datetime.combine(d, _parse_hm(hm), tzinfo=now.tzinfo)
                if slot > now:
                    return slot
        d += timedelta(days=1)
    return None


def schedule_status(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    bcfg = get_backup_cfg(raw)
    now = datetime.now().astimezone()
    due = due_slot(bcfg, now_local=now) if bcfg.get("schedule_enabled") else None
    nxt = next_slot_after(bcfg, now_local=now)
    info = db.kv_get(KV_LAST_INFO) or {}
    if not isinstance(info, dict):
        info = {}
    return {
        "cfg": bcfg,
        "times_form": times_to_form(bcfg["times"]),
        "last_slot": str(db.kv_get(KV_LAST_SLOT) or ""),
        "last_day": str(db.kv_get(KV_LAST_DAY) or ""),
        "due": _slot_id(due) if due else "",
        "next": _slot_id(nxt) if nxt else "",
        "last_info": info,
        "now_local": now.strftime("%Y-%m-%d %H:%M"),
    }


def _notify_success(info: dict[str, Any]) -> None:
    try:
        from notify_telegram import _notify_enabled_for, send
    except Exception:  # noqa: BLE001
        return
    ok, _ncfg, _cfg = _notify_enabled_for("backup")
    if not ok:
        return
    name = str(info.get("name") or "?")
    size_kb = int(info.get("size") or 0) // 1024
    disks = info.get("disks") or []
    cfg_disks = info.get("config_disks") or []
    lines = [
        "WebSDR Sicherung OK",
        f"DB: {name} ({size_kb} kB)",
    ]
    if disks:
        lines.append("DB → " + ", ".join(str(x) for x in disks))
    if cfg_disks:
        lines.append("Config → " + ", ".join(str(x) for x in cfg_disks))
    elif info.get("config_ok"):
        lines.append("Config: lokal erfasst (kein USB/NAS gemountet)")
    lines.append(f"Dauer: {info.get('seconds', '?')} s")
    try:
        send("\n".join(lines))
    except Exception as exc:  # noqa: BLE001
        _log(f"Telegram Backup-Meldung fehlgeschlagen: {exc}")


def run_scheduled_backup(
    raw: Optional[dict[str, Any]] = None,
    *,
    tag: str = "scheduled",
    slot: Optional[datetime] = None,
    notify: bool = True,
) -> dict[str, Any]:
    """
    SQLite-Snapshot + Config-Bundle auf USB/NAS.
    Setzt Slot-Marker nur bei erfolgreicher DB-Sicherung.
    """
    import db_backup
    from storage_backup import mirror_all

    if raw is None:
        from config_loader import load_config

        raw = load_config().raw

    info = db_backup.backup_now(raw, tag=tag)
    info["config_disks"] = []
    info["config_ok"] = False
    if info.get("ok"):
        try:
            done = mirror_all(raw, force=True)
            info["config_disks"] = done
            info["config_ok"] = True
        except Exception as exc:  # noqa: BLE001
            info["config_error"] = str(exc)
            _log(f"Config-Spiegel fehlgeschlagen: {exc}")
        slot_dt = slot or datetime.now().astimezone()
        try:
            db.kv_set(KV_LAST_SLOT, _slot_id(slot_dt))
            db.kv_set(KV_LAST_DAY, slot_dt.date().isoformat())
            db.kv_set(
                KV_LAST_INFO,
                {
                    "ok": True,
                    "ts": info.get("ts"),
                    "name": info.get("name"),
                    "slot": _slot_id(slot_dt),
                    "disks": info.get("disks") or [],
                    "config_disks": info.get("config_disks") or [],
                    "seconds": info.get("seconds"),
                },
            )
        except Exception:  # noqa: BLE001
            pass
        if notify:
            _notify_success(info)
    else:
        try:
            db.kv_set(
                KV_LAST_INFO,
                {
                    "ok": False,
                    "ts": info.get("ts"),
                    "error": info.get("error"),
                    "slot": _slot_id(slot) if slot else "",
                },
            )
        except Exception:  # noqa: BLE001
            pass
    return info


def maybe_run(raw: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """Vom Upload-Dienst: fälligen Slot ausführen, sonst nur DB auf neue Platten spiegeln."""
    import db_backup

    bcfg = get_backup_cfg(raw)
    if bcfg.get("schedule_enabled"):
        slot = due_slot(bcfg)
        if slot is not None:
            _log(f"Geplante Sicherung fällig ({_slot_id(slot)})")
            return run_scheduled_backup(raw, tag="scheduled", slot=slot, notify=True)
        # Kein neuer Snapshot – vorhandene DB-Snapshots ggf. nachziehen
        mirrored = db_backup.mirror_latest(raw)
        if mirrored:
            _log(f"DB-Sicherung auf {', '.join(mirrored)} nachgezogen")
        return None

    # Plan aus: bisheriges Verhalten (alle 24 h)
    return db_backup.maybe_backup_interval(raw)
