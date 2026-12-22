#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Betriebsdaten für das Config-Dashboard (AP8).

light: häufig (Dienste, SD, Last, Verbindungen ohne Netzwerk-Ping; Queue live)
heavy: seltener (Aufnahme-Zählung, USB-Mount-Details, Fehlerliste)
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from config_bundle import SOFTWARE_VERSION
from player_sources import get_player_cfg
from runtime_home import HOME
from sd_guard import (
    evaluate,
    free_space_gb,
    get_sd_guard_cfg,
    read_status as read_sd_status,
    thresholds_for_path,
    _is_tmpfs,
)
from services_ctl import all_statuses, restart_needed
from storage_fs import is_mount_usable, target_root
from storage_targets import (
    TARGETS,
    enabled_targets,
    get_storage,
)
from storage_usb import status_for_config
from ttl_cache import TtlCache, ttl_cache

STEM_DAY_RE = re.compile(r"_(\d{8})T")
# Dateiname …_YYYYMMDDTHHMMSSZ.mp3 → neueste Aufnahme ohne st_mtime
STEM_TS_RE = re.compile(r"_(\d{8}T\d{6})Z?")

# Config wird pro Request neu geladen → Schlüssel aus den relevanten Werten.
_STORAGE_CACHE = TtlCache(20.0, stale=180.0)
_CONN_CACHE = TtlCache(20.0, stale=180.0)
_STATS_CACHE = TtlCache(30.0, stale=300.0)


def _cfg_key(*parts: Any) -> str:
    return json.dumps(parts, sort_keys=True, default=str)


def _locale() -> str:
    try:
        from flask import g, has_request_context

        if has_request_context():
            return getattr(g, "locale", "de") or "de"
    except Exception:
        pass
    return "de"


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _run(cmd: list[str], timeout: float = 2.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (r.stdout or "").strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return ""


def system_info() -> dict[str, Any]:
    # CPU-Temp: sysfs zuerst (kein Subprozess)
    temp_c = None
    try:
        milli = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip())
        temp_c = round(milli / 1000.0, 1)
    except (OSError, ValueError):
        m = re.search(r"([\d.]+)", _run(["vcgencmd", "measure_temp"]))
        if m:
            temp_c = float(m.group(1))

    # Load
    load1 = load5 = load15 = None
    try:
        a, b, c = os.getloadavg()
        load1, load5, load15 = round(a, 2), round(b, 2), round(c, 2)
    except OSError:
        pass
    try:
        cpu_count = max(1, int(os.cpu_count() or 1))
    except (TypeError, ValueError):
        cpu_count = 1

    def _load_pct(val: Optional[float]) -> Optional[float]:
        if val is None:
            return None
        return round(min(100.0, max(0.0, (float(val) / cpu_count) * 100.0)), 0)

    # RAM
    mem_total = mem_avail = None
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                info[k] = v.strip()
        mem_total = int(info.get("MemTotal", "0").split()[0]) // 1024  # MB
        mem_avail = int(info.get("MemAvailable", "0").split()[0]) // 1024
    except (OSError, ValueError):
        pass
    mem_used_pct = (
        round(100 * (1 - mem_avail / mem_total), 0)
        if mem_total and mem_avail is not None
        else None
    )
    mem_free_pct = (
        round(100 * (mem_avail / mem_total), 0)
        if mem_total and mem_avail is not None
        else None
    )

    # Uptime
    uptime_s = None
    try:
        uptime_s = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        pass

    def _fmt_up(s: Optional[int]) -> str:
        if s is None:
            return "—"
        d, rem = divmod(int(s), 86400)
        h, rem = divmod(rem, 3600)
        m, _ = divmod(rem, 60)
        if d:
            return f"{d}d {h}h"
        if h:
            return f"{h}h {m}min"
        return f"{m} min"

    fan_present = False
    fan_rpm: Optional[int] = None
    fan_label = ""
    try:
        from fan_sensor import read_fan

        fan = read_fan()
        fan_present = bool(fan.get("present"))
        try:
            fan_rpm = int(fan["rpm"]) if fan.get("rpm") is not None else None
        except (TypeError, ValueError):
            fan_rpm = None
        fan_label = str(fan.get("label") or "")
    except Exception:
        pass

    out: dict[str, Any] = {
        "temp_c": temp_c,
        "fan_present": fan_present,
        "fan_rpm": fan_rpm,
        "fan_label": fan_label,
        "load": [load1, load5, load15],
        "load_pct": [_load_pct(load1), _load_pct(load5), _load_pct(load15)],
        "cpu_count": cpu_count,
        "mem_total_mb": mem_total,
        "mem_avail_mb": mem_avail,
        "mem_used_pct": mem_used_pct,
        "mem_free_pct": mem_free_pct,
        "uptime_s": uptime_s,
        "uptime_human": _fmt_up(uptime_s),
        "software_version": SOFTWARE_VERSION,
        **_system_slow(),
    }
    try:
        from cpu_monitor import snapshot as cpu_snapshot

        out.update(cpu_snapshot())
    except Exception:
        out.setdefault("cpu_cores", [0.0] * cpu_count)
        out.setdefault("cpu_history", {"t": [], "cores": []})
    return out


@ttl_cache(30.0, stale=600.0)
def _system_slow() -> dict[str, Any]:
    """Subprozess-Werte (IP, Throttle, Zeitsync) – ändern sich selten."""
    # IP (erste nicht-lo IPv4)
    ips: list[str] = []
    try:
        out = _run(["hostname", "-I"])
        ips = [x for x in out.split() if "." in x][:3]
    except Exception:
        pass

    # OS
    os_pretty = ""
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                os_pretty = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        pass
    hostname = socket.gethostname()

    # Throttle / Undervoltage (vcgencmd get_throttled Bitmaske)
    # https://www.raspberrypi.com/documentation/computers/os.html#get_throttled
    throttled_raw = _run(["vcgencmd", "get_throttled"])
    throttled_hex = None
    undervoltage = False
    throttled_now = False
    throttle_ok = True
    throttle_label = "OK"
    throttle_detail = "Netzteil OK"
    throttle_flags: list[str] = []
    m = re.search(r"0x([0-9a-fA-F]+)", throttled_raw)
    if m:
        throttled_hex = "0x" + m.group(1)
        val = int(m.group(1), 16)
        bits = [
            (0x1, True, "Unterspannung jetzt – Netzteil/Kabel prüfen"),
            (0x2, True, "CPU gerade frequenzbegrenzt (ARM)"),
            (0x4, True, "Aktuell gedrosselt"),
            (0x8, True, "Soft-Temp-Limit jetzt aktiv"),
            (0x10000, False, "Unterspannung seit Boot aufgetreten"),
            (0x20000, False, "CPU war frequenzbegrenzt seit Boot"),
            (0x40000, False, "War gedrosselt seit Boot"),
            (0x80000, False, "Soft-Temp-Limit seit Boot"),
        ]
        now_bits = []
        past_bits = []
        for mask, is_now, text in bits:
            if val & mask:
                throttle_flags.append(text)
                (now_bits if is_now else past_bits).append(text)
        undervoltage = bool(val & 0x1) or bool(val & 0x10000)
        throttled_now = bool(val & 0xF)  # aktuelle Bits 0–3
        throttle_ok = val == 0
        if throttle_ok:
            throttle_label = "OK"
            throttle_detail = "Netzteil OK"
        elif throttled_now:
            throttle_label = "nicht OK"
            throttle_detail = "; ".join(now_bits) if now_bits else "nicht OK"
            if past_bits:
                throttle_detail += " · früher: " + "; ".join(past_bits)
        else:
            throttle_label = "nicht OK"
            throttle_detail = "; ".join(past_bits) if past_bits else "nicht OK"

    # Zeitsync (key=value parsen – Reihenfolge von --value ist unzuverlässig)
    ntp_sync = None
    timezone = ""
    timedate = _run(["timedatectl", "show", "-p", "NTPSynchronized", "-p", "Timezone"])
    for line in timedate.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k == "NTPSynchronized":
            ntp_sync = v.lower() in ("yes", "true", "1")
        elif k == "Timezone":
            timezone = v
    if ntp_sync is None:
        st = _run(["timedatectl", "status"])
        if "System clock synchronized: yes" in st or "NTP synchronized: yes" in st:
            ntp_sync = True
        elif "System clock synchronized: no" in st or "NTP synchronized: no" in st:
            ntp_sync = False
        for line in st.splitlines():
            if "Time zone:" in line:
                timezone = line.split("Time zone:", 1)[1].strip().split()[0]
                break

    return {
        "ips": ips,
        "hostname": hostname,
        "os": os_pretty or "Linux",
        "throttled": throttled_hex,
        "undervoltage": undervoltage,
        "throttled_now": throttled_now,
        "throttle_ok": throttle_ok,
        "throttle_label": throttle_label,
        "throttle_detail": throttle_detail,
        "throttle_flags": throttle_flags,
        "ntp_sync": ntp_sync,
        "timezone": timezone,
    }


def storage_snapshot(cfg) -> dict[str, Any]:
    key = _cfg_key(get_storage(cfg.raw), get_sd_guard_cfg(cfg.raw), str(cfg.recordings_dir))
    return _STORAGE_CACHE.get(key, lambda: _storage_snapshot(cfg))


def _storage_snapshot(cfg) -> dict[str, Any]:
    storage = get_storage(cfg.raw)
    # System-SD: Home/App-Verzeichnis (nicht die Ramdisk-Aufnahmen)
    sd_path = Path(HOME) if Path(HOME).exists() else Path.home()
    try:
        sd_free, sd_total = free_space_gb(sd_path)
    except OSError:
        sd_free, sd_total = free_space_gb(Path.home())

    rec_dir = cfg.recordings_dir if cfg.recordings_dir.exists() else sd_path
    ram_present = _is_tmpfs(rec_dir)
    base_cfg = get_sd_guard_cfg(cfg.raw)
    live = read_sd_status() or {}
    was_stopped = live.get("state") == "storage_stop"

    # Aufnahme-Wache: Ramdisk oder (Legacy) SD-Recordings-Pfad
    guard_path = rec_dir
    guard_free, guard_total = free_space_gb(guard_path)
    guard_cfg = thresholds_for_path(guard_path, base_cfg)
    guard_eval = evaluate(guard_free, guard_cfg, was_stopped=was_stopped)

    # SD-Füllstand-Alarm (Telegram disk): echte SD mit SD-Schwellen
    sd_eval = evaluate(sd_free, base_cfg, was_stopped=False)

    ram_block: dict[str, Any] = {
        "present": bool(ram_present),
        "path": str(rec_dir) if ram_present else "",
        "free_gb": None,
        "total_gb": None,
        "state": "normal",
        "message": "",
        "warn_gb": guard_cfg["warn_gb"],
        "stop_gb": guard_cfg["stop_gb"],
        "resume_gb": guard_cfg["resume_gb"],
    }
    if ram_present:
        ram_block.update(
            {
                "free_gb": round(guard_free, 2),
                "total_gb": round(guard_total, 2),
                "state": guard_eval.state,
                "message": guard_eval.message,
            }
        )

    usb_cfg = storage.get("usb") or {}
    usb_st = status_for_config(usb_cfg, include_disks=False)
    usb_free = usb_st.get("free_gb")
    usb_total = None
    if usb_cfg.get("enabled") and usb_st.get("mounted"):
        try:
            root = target_root(usb_cfg.get("mount_point") or "", str(usb_cfg.get("subdir") or ""))
            if root.exists():
                u = free_space_gb(root)
                usb_free, usb_total = round(u[0], 1), round(u[1], 1)
        except OSError:
            pass

    nas_cfg = storage.get("nas") or {}
    nas_ok = False
    nas_msg = "deaktiviert"
    nas_free = None
    nas_total = None
    if nas_cfg.get("enabled"):
        mp = Path(str(nas_cfg.get("mount_point") or "/mnt/websdr-nas"))
        ok, msg = is_mount_usable(mp)
        nas_ok, nas_msg = ok, msg
        if ok:
            try:
                # Belegung des CIFS-Volumes (nicht nur Unterordner-Quota)
                u = free_space_gb(mp)
                nas_free, nas_total = round(u[0], 1), round(u[1], 1)
            except OSError as exc:
                nas_msg = f"Belegung nicht lesbar: {exc}"

    # sd.state: bei Ramdisk die SD-Belegung (disk-Notify); Aufnahme-Stopp liegt unter ram.*
    # Ohne Ramdisk bleibt die Wache auf sd (Legacy).
    if ram_present:
        sd_state, sd_msg = sd_eval.state, sd_eval.message
        sd_warn, sd_stop, sd_resume = (
            float(base_cfg["warn_gb"]),
            float(base_cfg["stop_gb"]),
            float(base_cfg["resume_gb"]),
        )
    else:
        sd_state, sd_msg = guard_eval.state, guard_eval.message
        sd_warn = float(guard_cfg["warn_gb"])
        sd_stop = float(guard_cfg["stop_gb"])
        sd_resume = float(guard_cfg["resume_gb"])

    return {
        "sd": {
            "free_gb": round(sd_free, 1),
            "total_gb": round(sd_total, 1),
            "state": sd_state,
            "message": sd_msg,
            "warn_gb": sd_warn,
            "stop_gb": sd_stop,
            "resume_gb": sd_resume,
        },
        "ram": ram_block,
        "usb": {
            "enabled": bool(usb_cfg.get("enabled")),
            "usable": bool(usb_st.get("mounted")),
            "message": usb_st.get("message") or "",
            "free_gb": usb_free,
            "total_gb": usb_total,
            "min_free_gb": float(usb_cfg.get("min_free_gb") or 0),
            # kein erfundener FTP-Free-Wert
        },
        "nas": {
            "enabled": bool(nas_cfg.get("enabled")),
            "usable": nas_ok,
            "message": nas_msg,
            "free_gb": nas_free,
            "total_gb": nas_total,
        },
        "ftp": {
            "enabled": bool((storage.get("ftp") or {}).get("enabled")),
            # absichtlich kein free_gb
        },
    }


def _rx_display_label(rx: dict) -> str:
    """Kurzlabel für Verbindungen-Tabelle (ohne USB-Scan)."""
    rid = str(rx.get("id") or "").strip()
    driver = str(rx.get("driver") or "rtl-sdr").strip().lower()
    serial = str(rx.get("serial") or "").strip()
    # HackRF-Seriennummern sind oft 32 Hex – nur Ende zeigen
    if "hackrf" in driver and len(serial) > 12:
        serial = serial[-8:]
    if "hackrf" in driver:
        base = f"HackRF …{serial}" if serial else "HackRF One"
    else:
        base = f"RTL-SDR SN {serial}" if serial else "RTL-SDR"
    return f"{rid}: {base}" if rid else base


def connections(cfg) -> dict[str, Any]:
    loc = _locale()
    rx_sig = tuple(
        (
            str(r.get("id") or ""),
            str(r.get("driver") or ""),
            str(r.get("serial") or ""),
            bool(r.get("enabled", True)),
        )
        for r in (getattr(cfg, "receivers", None) or [])
    )
    key = _cfg_key(
        loc, get_storage(cfg.raw), get_player_cfg(cfg.raw), rx_sig or (cfg.sdr or {}).get("serial")
    )
    return _CONN_CACHE.get(key, lambda: _connections(cfg, loc))


def probe_local_panel(cfg=None, timeout: float = 0.6) -> dict[str, Any]:
    """Kurzstatus von local_panel (8091): Display/Audio ohne Flask-Abhängigkeit."""
    import urllib.request

    from touchdisplay.display_config import get_local_audio_cfg, get_touchdisplay_cfg, panel_wanted

    raw = getattr(cfg, "raw", None) if cfg is not None else {}
    if not isinstance(raw, dict):
        raw = {}
    la_cfg = get_local_audio_cfg(raw)
    td_cfg = get_touchdisplay_cfg(raw)
    out: dict[str, Any] = {
        "reachable": False,
        "service_wanted": panel_wanted(raw),
        "display_ok": False,
        "display_standby": False,
        "audio_ok": False,
        "audio_enabled": bool(la_cfg.get("enabled")),
        "display_enabled": bool(td_cfg.get("enabled")),
        "state_key": "off",  # active | standby | off | disabled
        "error": "",
    }
    if not out["service_wanted"]:
        out["state_key"] = "disabled"
        return out
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8091/status",
            headers={"Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        out["error"] = str(e)
        out["state_key"] = "off"
        return out
    if not isinstance(data, dict):
        out["state_key"] = "off"
        return out
    out["reachable"] = True
    la = data.get("local_audio") if isinstance(data.get("local_audio"), dict) else {}
    td = data.get("touchdisplay") if isinstance(data.get("touchdisplay"), dict) else {}
    la_rt = la.get("runtime") if isinstance(la.get("runtime"), dict) else {}
    td_rt = td.get("runtime") if isinstance(td.get("runtime"), dict) else {}
    out["audio_enabled"] = bool(la.get("enabled", out["audio_enabled"]))
    out["display_enabled"] = bool(td.get("enabled", out["display_enabled"]))
    out["service_wanted"] = bool(data.get("wanted", out["service_wanted"]))
    # device_ok im Runtime war nur True während offenem aplay → Idle wirkte wie „kein USB“.
    # Maßgeblich: Gerät konfiguriert und in ALSA auflösbar (device_resolved / nicht missing).
    if out["audio_enabled"]:
        if la.get("device_resolved") is not None:
            out["audio_ok"] = True
        elif la.get("device_missing"):
            out["audio_ok"] = False
        else:
            # Fallback: Runtime-Flag oder leeres device
            out["audio_ok"] = bool(la_rt.get("device_ok")) or not str(la.get("device") or "").strip()
    else:
        out["audio_ok"] = True
    out["display_ok"] = bool(td_rt.get("ok"))
    out["display_standby"] = bool(td_rt.get("standby"))
    err = data.get("error") or la_rt.get("error") or td_rt.get("error") or ""
    out["error"] = str(err) if err else ""
    if out["display_ok"] and out["display_standby"]:
        out["state_key"] = "standby"
    elif out["display_ok"]:
        out["state_key"] = "active"
    elif out["reachable"] and out["audio_enabled"] and not out["display_enabled"]:
        # Nur Audio ohne Touchdisplay
        out["state_key"] = "active" if out["audio_ok"] else "off"
    else:
        out["state_key"] = "off"
    return out


_DB_QC: dict[str, Any] = {"t": 0.0, "ok": True, "msg": "", "running": False}
_DB_QC_EVERY_S = 6 * 3600.0
_DB_BACKUP_STALE_S = 3 * 24 * 3600.0


def _db_quick_check_cached() -> tuple[bool, str]:
    """quick_check höchstens alle 6 h (im Hintergrund), sonst letztes Ergebnis."""
    import threading

    now = time.time()
    if (now - float(_DB_QC["t"])) >= _DB_QC_EVERY_S and not _DB_QC["running"]:
        _DB_QC["running"] = True

        def _work() -> None:
            try:
                import db

                ok, msg = db.integrity_ok(quick=True)
                _DB_QC.update(ok=ok, msg=msg)
            except Exception as exc:  # noqa: BLE001
                _DB_QC.update(ok=False, msg=str(exc)[:200])
            finally:
                _DB_QC["t"] = time.time()
                _DB_QC["running"] = False

        threading.Thread(target=_work, daemon=True, name="db-quickcheck").start()
    return bool(_DB_QC["ok"]), str(_DB_QC["msg"])


def _age_text(seconds: float, loc: str) -> str:
    from i18n_lib import t as i18n_t

    s = max(0, int(seconds))
    if s < 5400:
        return i18n_t("conn.age_min", loc, n=max(1, s // 60))
    if s < 48 * 3600:
        return i18n_t("conn.age_h", loc, n=s // 3600)
    return i18n_t("conn.age_d", loc, n=s // 86400)


def db_health(loc: str = "de") -> dict[str, Any]:
    """Zustand der eingebetteten SQLite-Katalog-Datenbank (leicht, ohne Voll-Scan)."""
    from i18n_lib import t as i18n_t

    out: dict[str, Any] = {
        "ok": False,
        "state": "error",
        "detail": "",
        "size_kb": 0,
        "recordings": 0,
        "last_ts": "",
        "last_name": "",
        "migrating": False,
        "task": {},
    }
    try:
        import db

        conn = db.get_conn()
        conn.execute("SELECT 1").fetchone()
        out["size_kb"] = db.db_size_bytes() // 1024
        out["recordings"] = int(conn.execute("SELECT COUNT(*) FROM recordings").fetchone()[0])
        binfo = db.kv_get("db_backup_info") or {}
        out["last_ts"] = str(binfo.get("ts") or "")
        out["last_name"] = str(binfo.get("name") or "")
        out["task"] = db.kv_get("db_task") or {}
        migrating = not db.kv_get("legacy_import_done")
        out["migrating"] = migrating
        qc_ok, qc_msg = _db_quick_check_cached()
    except Exception as exc:  # noqa: BLE001
        out["detail"] = i18n_t("conn.db_err", loc, err=str(exc)[:160])
        return out

    size = f"{out['size_kb'] / 1024:.1f} MB" if out["size_kb"] >= 1024 else f"{out['size_kb']} kB"
    parts = ["SQLite", size, i18n_t("conn.db_recs", loc, n=out["recordings"])]
    problem = ""
    if migrating:
        parts.append(i18n_t("conn.db_migrating", loc))
    elif not qc_ok:
        problem = i18n_t("conn.db_err", loc, err=qc_msg)
    elif binfo and binfo.get("ok") is False:
        problem = i18n_t("conn.db_backup_err", loc, err=str(binfo.get("error") or "?")[:120])
    if out["last_ts"]:
        try:
            t0 = datetime.strptime(out["last_ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - t0).total_seconds()
            parts.append(i18n_t("conn.db_backup_age", loc, age=_age_text(age, loc)))
            if not migrating and not problem and age > _DB_BACKUP_STALE_S:
                problem = i18n_t("conn.db_backup_old", loc, age=_age_text(age, loc))
        except ValueError:
            pass
    else:
        parts.append(i18n_t("conn.db_no_backup", loc))
    task = out["task"] if isinstance(out["task"], dict) else {}
    if task.get("state") == "running":
        parts.append(i18n_t("conn.db_task_running", loc, name=str(task.get("name") or "")))
    out["ok"] = not problem
    out["state"] = "ok" if out["ok"] else "error"
    out["detail"] = problem + " · " + " · ".join(parts) if problem else " · ".join(parts)
    return out


def _connections(cfg, loc: str = "de") -> dict[str, Any]:
    storage = get_storage(cfg.raw)
    player = get_player_cfg(cfg.raw)
    services = {s["key"]: s for s in all_statuses()}

    # SDR: alle receivers[] – bei laufendem Empfang kein USB-Scan (blockiert).
    sdr_ok = False
    sdr_label = "kein Gerät"
    rx_active = False
    try:
        rx_active = (services.get("multi-rx") or {}).get("active") == "active"
    except Exception:
        rx_active = False
    receivers = list(getattr(cfg, "receivers", None) or [])
    if not receivers and (cfg.sdr or {}):
        receivers = [dict(cfg.sdr)]
    try:
        enabled = [r for r in receivers if r.get("enabled", True)]
        disabled = [r for r in receivers if not r.get("enabled", True)]
        if rx_active:
            parts = [_rx_display_label(r) for r in enabled] or ["Empfang aktiv"]
            for r in disabled:
                parts.append(f"{_rx_display_label(r)} (aus)")
            sdr_ok = bool(enabled)
            sdr_label = " · ".join(parts) if parts else "kein Empfänger"
        else:
            from sdr_device import list_sdr_devices

            found = list_sdr_devices()
            found_labs = [getattr(d, "label", None) or str(getattr(d, "serial", "") or d) for d in found]
            if enabled:
                parts = []
                for r in enabled:
                    parts.append(_rx_display_label(r))
                if found_labs:
                    sdr_ok = True
                    sdr_label = " · ".join(parts) + f" · erkannt: {len(found)}"
                else:
                    sdr_label = " · ".join(parts) + " · nicht gefunden"
            elif found_labs:
                sdr_ok = True
                sdr_label = " · ".join(found_labs)
            else:
                sdr_label = "nicht gefunden"
    except Exception:
        if rx_active and receivers:
            sdr_ok = True
            sdr_label = " · ".join(_rx_display_label(r) for r in receivers if r.get("enabled", True)) or "SDR (in Betrieb)"
        elif rx_active:
            sdr_ok = True
            sdr_label = "SDR (in Betrieb)"
        else:
            sdr_label = "Prüfung fehlgeschlagen"

    from i18n_lib import t as i18n_t
    from ftp_creds import load_cred
    from storage_nas import load_nas_cred, unc_path

    not_configured = i18n_t("conn.not_configured", loc)
    not_enabled = i18n_t("conn.not_enabled", loc)

    ftp = storage.get("ftp") or {}
    cred = load_cred()
    ftp_configured = bool(cred.get("host") and cred.get("user"))
    ftp_on = bool(ftp.get("enabled"))
    if not ftp_configured:
        ftp_detail = not_configured
        ftp_ok = False
    elif not ftp_on:
        ftp_detail = not_enabled
        ftp_ok = False
    else:
        ftp_detail = str(cred.get("host") or "—")
        ftp_ok = True

    usb = storage.get("usb") or {}
    usb_st = status_for_config(usb, include_disks=False)
    usb_configured = bool(str(usb.get("uuid") or usb_st.get("uuid") or "").strip())
    usb_on = bool(usb.get("enabled"))
    if not usb_configured:
        usb_detail = not_configured
        usb_ok = False
    elif not usb_on:
        usb_detail = not_enabled
        usb_ok = False
    else:
        usb_mp = str(usb_st.get("mount_point") or usb.get("mount_point") or "").strip()
        usb_detail = usb_mp or (
            usb_st.get("message") or ("OK" if usb_st.get("mounted") else "nicht gemountet")
        )
        usb_ok = bool(usb_st.get("mounted"))

    nas = storage.get("nas") or {}
    nas_cred = load_nas_cred()
    nas_configured = bool(nas_cred.get("server") and nas_cred.get("share"))
    nas_on = bool(nas.get("enabled"))
    nas_ok = False
    if not nas_configured:
        nas_detail = not_configured
    elif not nas_on:
        nas_detail = not_enabled
    else:
        share = unc_path(nas_cred)
        sub = str(nas_cred.get("subdir") or nas.get("subdir") or "").strip().strip("/")
        nas_detail = f"{share}/{sub}" if sub else share
        nas_mp = Path(str(nas.get("mount_point") or "/mnt/websdr-nas"))
        nas_ok, nas_msg = is_mount_usable(nas_mp)
        if not nas_ok and nas_msg:
            nas_detail = f"{nas_detail} · {nas_msg}"

    def _svc(key: str) -> dict[str, Any]:
        s = services.get(key) or {}
        return {
            "active": s.get("active") == "active",
            "state": s.get("active") or "unknown",
            "enabled": s.get("enabled_bool"),
        }

    def _conn(enabled: bool, ok: bool, detail: str, *, disabled_ok: bool = True) -> dict[str, Any]:
        if not enabled:
            return {"state": "disabled", "ok": True if disabled_ok else False, "detail": detail or not_enabled}
        return {"state": "ok" if ok else "error", "ok": ok, "detail": detail}

    # Zeitserver / NTP-Sync
    ntp_enabled = False
    ntp_sync = False
    ntp_servers = ""
    try:
        from time_ctl import ntp_brief

        ts = ntp_brief()
        ntp_enabled = bool(ts.get("ntp_enabled"))
        ntp_sync = bool(ts.get("ntp_synchronized"))
        ntp_servers = str(ts.get("ntp_servers") or "").strip()
        if not ntp_servers:
            # Runtime-Server aus timesyncd, falls Config leer
            out = _run(["timedatectl", "show-timesync", "-p", "ServerName"])
            for line in (out or "").splitlines():
                if line.startswith("ServerName="):
                    ntp_servers = line.split("=", 1)[1].strip()
                    break
    except Exception:
        pass

    if not ntp_enabled:
        ntp_detail = i18n_t("conn.ntp_off", loc)
        ntp_ok = False
    else:
        sync_lab = i18n_t("conn.ntp_sync", loc) if ntp_sync else i18n_t("conn.ntp_not_sync", loc)
        ntp_detail = f"{ntp_servers or '—'} · {sync_lab}"
        ntp_ok = ntp_sync

    panel = probe_local_panel(cfg)
    disp_svc = _svc("display")
    if not panel.get("service_wanted"):
        display_conn = _conn(False, True, i18n_t("conn.display_off", loc))
        audio_conn = _conn(False, True, i18n_t("conn.audio_off", loc))
    else:
        if panel.get("display_enabled"):
            if panel.get("display_ok") and panel.get("display_standby"):
                d_detail = i18n_t("display.state_standby", loc)
                d_ok = True
            elif panel.get("display_ok"):
                d_detail = i18n_t("display.state_active", loc)
                d_ok = True
            else:
                d_detail = panel.get("error") or i18n_t("display.state_off", loc)
                d_ok = False
            display_conn = _conn(True, d_ok and disp_svc.get("active"), d_detail)
        else:
            display_conn = _conn(False, True, i18n_t("conn.display_off", loc))
        if panel.get("audio_enabled"):
            a_detail = (
                i18n_t("conn.audio_ok", loc)
                if panel.get("audio_ok")
                else (panel.get("error") or i18n_t("conn.audio_bad", loc))
            )
            audio_conn = _conn(True, bool(panel.get("audio_ok")) and disp_svc.get("active"), a_detail)
        else:
            audio_conn = _conn(False, True, i18n_t("conn.audio_off", loc))

    return {
        "sdr": _conn(True, sdr_ok and rx_active, sdr_label, disabled_ok=False),
        "usb": _conn(usb_on, usb_ok, usb_detail),
        "nas": _conn(nas_on, nas_ok, nas_detail),
        "ftp": _conn(ftp_on, ftp_ok, ftp_detail),
        "db": (lambda h: {"state": h["state"], "ok": h["ok"], "detail": h["detail"]})(db_health(loc)),
        "ntp": _conn(True, ntp_ok if ntp_enabled else False, ntp_detail, disabled_ok=False),
        "player": (
            {"state": "ok", "ok": True, "detail": i18n_t("conn.player_on", loc)}
            if player.get("enabled")
            else {"state": "disabled", "ok": True, "detail": i18n_t("conn.player_off", loc)}
        ),
        "display": display_conn,
        "local_audio": audio_conn,
        "services": {
            "multi-rx": _svc("multi-rx"),
            "upload": _svc("upload"),
            "web": _svc("web"),
            "display": disp_svc,
            "transcript": _svc("transcript"),
            "fmnet-rx": _svc("fmnet-rx"),
        },
    }


def _live_queue(cfg) -> dict[str, Any]:
    """Zustell-Queue immer frisch (billig: GROUP BY deliveries) – nicht cachen."""
    import db

    queue: dict[str, Any] = {
        t: {"pending": 0, "error": 0, "open": 0, "completed": 0, "disabled": 0}
        for t in TARGETS
    }
    try:
        if not db.kv_get("legacy_import_done"):
            return queue
        en = set(enabled_targets(get_storage(cfg.raw)))
        counts = db.queue_counts()
        for t in TARGETS:
            c = counts.get(t) or {}
            if t not in en:
                queue[t]["disabled"] = sum(int(v) for v in c.values())
                continue
            dis = int(c.get("disabled", 0))
            queue[t]["completed"] = int(c.get("completed", 0))
            queue[t]["error"] = int(c.get("error", 0))
            queue[t]["pending"] = int(c.get("pending", 0)) + queue[t]["error"] + dis
            queue[t]["open"] = queue[t]["pending"]
    except Exception:
        pass
    return queue


def recording_stats(cfg, *, heavy: bool) -> dict[str, Any]:
    # Stabiler Schlüssel – TTL/stale steuern Frische (State-Datei ändert sich oft).
    # Queue immer live darüberlegen: sonst wirken NAS/FTP „gleichzeitig fertig“,
    # weil Heavy+Cache nur alle ~45 s aktualisieren.
    key = _cfg_key(heavy, str(cfg.recordings_dir), get_storage(cfg.raw) if heavy else None)
    base = _STATS_CACHE.get(
        key, lambda: _recording_stats(cfg, heavy=heavy), seconds=45.0 if heavy else 20.0
    )
    out = dict(base)
    out["queue"] = _live_queue(cfg)
    return out


def _fmt_duration_s(seconds: float) -> str:
    try:
        s = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        s = 0
    m, sec = divmod(s, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def _fmt_local_when(start_utc: str = "", stem: str = "") -> str:
    """Aufnahmezeit lokal: TT.MM.JJJJ HH:MM:SS."""
    local_tz = datetime.now().astimezone().tzinfo or timezone.utc
    dt: Optional[datetime] = None
    raw = (start_utc or "").strip()
    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            except ValueError:
                dt = None
    if dt is None and stem:
        iso = _ts_from_stem(stem)
        if iso:
            try:
                dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            except ValueError:
                dt = None
    if dt is None:
        return "—"
    return dt.astimezone(local_tz).strftime("%d.%m.%Y %H:%M:%S")


def _transcript_job_row(
    stem: str,
    rec: Any,
    *,
    pct: Optional[int] = None,
    updated_utc: str = "",
    status: str = "",
    error: str = "",
    worker: str = "",
    phase: str = "",
    pending_state: str = "",
) -> dict[str, Any]:
    relay = ""
    relay_name = ""
    day = ""
    start_utc = ""
    dur = 0.0
    if rec is not None:
        try:
            relay = str(rec["relay"] or "")
            relay_name = str(rec["relay_name"] or "") or relay
            day = str(rec["day"] or "")
            start_utc = str(rec["start_utc"] or "")
            dur = float(rec["duration_s"] or 0)
        except Exception:
            pass
    from urllib.parse import quote

    when = _fmt_local_when(start_utc, stem)
    worker_s = str(worker or "").strip().lower()
    phase_s = str(phase or "").strip().lower()
    if worker_s not in ("vad", "whisper"):
        if phase_s in ("vad", "vad-sorter", "silero", "gate"):
            worker_s = "vad"
        elif phase_s or worker_s:
            worker_s = "whisper"
        else:
            worker_s = ""
    return {
        "stem": stem,
        "relay": relay,
        "relay_name": relay_name or relay or "—",
        "day": day,
        "start_utc": start_utc,
        "when": when,
        "duration_s": dur,
        "duration": _fmt_duration_s(dur),
        "pct": pct,
        "updated_utc": updated_utc or "",
        "status": status or "",
        "error": (error or "")[:200],
        "worker": worker_s,
        "phase": str(phase or "")[:24],
        "pending_state": str(pending_state or "")[:24],
        "play_url": f"/api/transcript/audio/{quote(stem, safe='')}" if stem else "",
    }


def transcript_status(cfg) -> dict[str, Any]:
    """Warteschlange / Fortschritt der lokalen Transkripte fürs Dashboard."""
    from transcripts import transcript_cfg

    tcfg = transcript_cfg(cfg.raw if hasattr(cfg, "raw") else cfg)
    mode = str(tcfg.get("mode") or "local")
    out: dict[str, Any] = {
        "enabled": bool(tcfg.get("enabled")),
        "mode": mode,
        "remote": mode == "remote",
        "model": str(tcfg.get("model") or ""),
        "language": str(tcfg.get("language") or ""),
        "threads": max(1, min(4, int(tcfg.get("threads") or 2))),
        "dynamic": bool(tcfg.get("dynamic")),
        "threads_max": max(1, min(4, int(tcfg.get("threads_max") or tcfg.get("threads") or 2))),
        "slots": max(1, min(4, int(tcfg.get("threads") or 2))),
        "counts": {
            "pending": 0,
            "running": 0,
            "done": 0,
            "error": 0,
            "skipped": 0,
        },
        "running_stem": "",
        "running_stems": [],
        "running_jobs": [],
        "pending_jobs": [],
        "error_jobs": [],
        "last_stem": "",
        "last_status": "",
        "last_text": "",
        "last_error": "",
        "last_updated": "",
        "service_active": False,
        "service_state": "unknown",
    }
    try:
        for s in all_statuses():
            if s.get("key") == "transcript":
                out["service_active"] = s.get("active") == "active"
                out["service_state"] = str(s.get("active") or "unknown")
                break
    except Exception:
        pass
    try:
        import db

        counts = db.transcript_counts()
        out["counts"] = counts
        running_n = int(counts.get("running") or 0)
        pending_n = int(counts.get("pending") or 0)
        # Aktuelles Slot-Ziel live berechnen (kv kann hinterherhinken)
        try:
            from transcripts import desired_transcript_slots, rx_recording_busy

            busy = rx_recording_busy() if out["dynamic"] else False
            target = desired_transcript_slots(
                tcfg,
                pending=pending_n + running_n,
                recording_busy=busy,
            )
        except Exception:  # noqa: BLE001
            slot_info = db.kv_get("transcript_slots") or {}
            try:
                target = int((slot_info or {}).get("target") or out["threads"])
            except (TypeError, ValueError):
                target = out["threads_max"] if out["dynamic"] else out["threads"]
            busy = bool((slot_info or {}).get("busy")) if isinstance(slot_info, dict) else False
        # Anzeige: Whisper-Ziel + optional 1 VAD-Sorter (4. Kern)
        vd = tcfg.get("vad") if isinstance(tcfg.get("vad"), dict) else {}
        sorter = 1 if (vd.get("enabled", True) and vd.get("sorter", True)) else 0
        try:
            slot_info = db.kv_get("transcript_slots") or {}
            if isinstance(slot_info, dict) and "sorter" in slot_info:
                sorter = 1 if slot_info.get("sorter") else 0
        except Exception:
            pass
        cap = max(1, min(4, int(target) + int(sorter)))
        out["slots"] = max(cap, min(4, running_n)) if running_n else cap
        out["slots_target"] = max(1, min(4, int(target)))
        out["sorter"] = bool(sorter)
        out["rx_busy"] = bool(busy)
        from transcripts import get_transcript_progress

        runs = db.get_conn().execute(
            "SELECT stem, updated_utc FROM transcripts WHERE status='running' "
            "ORDER BY updated_utc ASC LIMIT 8"
        ).fetchall()
        jobs: list[dict[str, Any]] = []
        labels: list[str] = []
        for r in runs:
            stem = str(r["stem"] or "")
            if not stem:
                continue
            rec = db.get_recording(stem)
            prog = get_transcript_progress(stem)
            pct_w: Optional[int] = None
            try:
                if prog.get("pct") is not None:
                    pct_w = max(0, min(99, int(prog.get("pct"))))
            except (TypeError, ValueError):
                pct_w = None
            try:
                dur = float(prog.get("duration_s") or 0)
            except (TypeError, ValueError):
                dur = 0.0
            if dur <= 0 and rec is not None:
                try:
                    dur = float(rec["duration_s"] or 0)
                except Exception:
                    dur = 0.0
            expect = max(120.0, 240.0 + dur * 8.0)
            pct_t: Optional[int] = None
            try:
                u = str(r["updated_utc"] or "")
                t0 = datetime.strptime(u[:19], "%Y-%m-%dT%H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                elapsed = (datetime.now(timezone.utc) - t0).total_seconds()
                pct_t = max(1, min(95, int(100.0 * elapsed / expect)))
            except Exception:
                pct_t = None
            if pct_w is not None and pct_t is not None:
                pct = max(pct_w, pct_t)
            else:
                pct = pct_w if pct_w is not None else pct_t
            phase = str(prog.get("phase") or "")
            worker = str(prog.get("worker") or "")
            if not worker:
                worker = (
                    "vad"
                    if phase.lower() in ("vad", "vad-sorter", "silero", "gate")
                    else "whisper"
                )
            # VAD-Sorter: Zeit-Schätzung nicht wie Whisper hochzählen
            if worker == "vad" and pct_w is not None:
                pct = pct_w
            elif worker == "vad":
                pct = 10
            row_j = _transcript_job_row(
                stem,
                rec,
                pct=pct,
                updated_utc=str(r["updated_utc"] or ""),
                worker=worker,
                phase=phase,
            )
            jobs.append(row_j)
            wlab = "VAD" if worker == "vad" else "Whisper"
            labels.append(
                f"{stem}  {wlab} {pct}%" if pct is not None else f"{stem}  {wlab}"
            )
        out["running_jobs"] = jobs
        out["running_stems"] = labels
        out["running_stem"] = " · ".join(labels)

        pending_rows = db.get_conn().execute(
            "SELECT stem, updated_utc, error FROM transcripts WHERE status='pending' "
            "ORDER BY updated_utc ASC LIMIT 40"
        ).fetchall()
        pending_jobs: list[dict[str, Any]] = []
        for r in pending_rows:
            stem = str(r["stem"] or "")
            if not stem:
                continue
            err = str(r["error"] or "")
            pending_jobs.append(
                _transcript_job_row(
                    stem,
                    db.get_recording(stem),
                    updated_utc=str(r["updated_utc"] or ""),
                    pending_state="vad_ok" if err.startswith("vad:ok") else "",
                )
            )
        out["pending_jobs"] = pending_jobs

        err_rows = db.get_conn().execute(
            "SELECT stem, status, error, updated_utc FROM transcripts "
            "WHERE status IN ('error','skipped') "
            "ORDER BY updated_utc DESC LIMIT 40"
        ).fetchall()
        error_jobs: list[dict[str, Any]] = []
        for r in err_rows:
            stem = str(r["stem"] or "")
            if not stem:
                continue
            error_jobs.append(
                _transcript_job_row(
                    stem,
                    db.get_recording(stem),
                    updated_utc=str(r["updated_utc"] or ""),
                    status=str(r["status"] or ""),
                    error=str(r["error"] or ""),
                )
            )
        out["error_jobs"] = error_jobs
    except Exception as exc:  # noqa: BLE001
        out["last_error"] = str(exc)[:160]
    return out


def _ts_from_stem(name: str) -> str:
    """YYYYMMDDTHHMMSS aus Dateiname → ISO-UTC; leer wenn nicht parsebar."""
    m = STEM_TS_RE.search(name)
    if not m:
        return ""
    raw = m.group(1)
    try:
        dt = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ""


def _recording_stats(cfg, *, heavy: bool) -> dict[str, Any]:
    """Kennzahlen aus der SQLite-Katalog-DB (indizierte Abfragen, kein Dateiscan)."""
    import db

    today = _utc_today()
    queue: dict[str, Any] = {
        t: {"pending": 0, "error": 0, "open": 0, "completed": 0, "disabled": 0}
        for t in TARGETS
    }
    last_errors: list[str] = []
    total = today_n = 0
    last_name = last_utc = ""
    migrating = False
    try:
        if not db.kv_get("legacy_import_done"):
            migrating = True
        else:
            st = db.recording_stats(today)
            total, today_n = int(st["total"]), int(st["today"])
            last_name = str(st["last_name"] or "")
            last_utc = str(st["last_utc"] or "")
            if heavy:
                en = set(enabled_targets(get_storage(cfg.raw)))
                counts = db.queue_counts()
                for t in TARGETS:
                    c = counts.get(t) or {}
                    if t not in en:
                        queue[t]["disabled"] = sum(int(v) for v in c.values())
                        continue
                    dis = int(c.get("disabled", 0))  # aktiviertes Ziel: noch nicht abgeglichen → offen
                    queue[t]["completed"] = int(c.get("completed", 0))
                    queue[t]["error"] = int(c.get("error", 0))
                    queue[t]["pending"] = int(c.get("pending", 0)) + queue[t]["error"] + dis
                    queue[t]["open"] = queue[t]["pending"]
                for t, err in db.last_errors(5):
                    last_errors.append(f"{t}: {str(err)[:120]}")
    except Exception as exc:  # noqa: BLE001
        last_errors.append(f"Katalog-DB: {exc}")

    out = {
        "today": today_n,
        "total": total,
        "last_recording": last_name,
        "last_recording_utc": last_utc,
        "queue": queue,
        "last_errors": last_errors,
    }
    if migrating:
        out["migrating"] = True
    return out


def build_dashboard(cfg, *, heavy: bool = True) -> dict[str, Any]:
    try:
        center = cfg.center_freq_hz()
    except ValueError:
        center = 0.0

    # Teure Teile parallel – cold start sonst Summe aus systemctl/NTP/SD-Scan
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=7) as pool:
        f_store = pool.submit(storage_snapshot, cfg)
        f_conn = pool.submit(connections, cfg)
        f_stats = pool.submit(recording_stats, cfg, heavy=heavy)
        f_svcs = pool.submit(all_statuses)
        f_sys = pool.submit(system_info)
        f_panel = pool.submit(probe_local_panel, cfg)
        f_tr = pool.submit(transcript_status, cfg)
        store = f_store.result()
        conn = f_conn.result()
        stats = f_stats.result()
        svcs = f_svcs.result()
        system = f_sys.result()
        panel = f_panel.result()
        transcript = f_tr.result()

    multi = next((s for s in svcs if s["key"] == "multi-rx"), {})

    channels = list(cfg.channels)
    active_outputs = sum(1 for c in channels if c.kind != "input")
    active_inputs = sum(1 for c in channels if c.kind == "input")
    from i18n_lib import t as i18n_t

    loc = _locale()

    relay_parts: list[str] = []
    if active_inputs:
        relay_parts.append(i18n_t("dash.inputs", loc, n=active_inputs))
    if active_outputs:
        relay_parts.append(i18n_t("dash.outputs", loc, n=active_outputs))
    if not relay_parts:
        relay_parts.append(i18n_t("common.none", loc))

    sk = str(panel.get("state_key") or "off")
    if sk == "standby":
        display_label = i18n_t("display.state_standby", loc)
    elif sk == "active":
        display_label = i18n_t("display.state_active", loc)
    elif sk == "disabled":
        display_label = i18n_t("common.off", loc)
    else:
        display_label = i18n_t("display.state_off", loc)

    # Frischen Panel-Status in Verbindungen spiegeln (Cache von connections sonst bis 20 s alt)
    try:
        disp_svc = (conn.get("services") or {}).get("display") or {}
        if not panel.get("service_wanted"):
            conn["display"] = {"state": "disabled", "ok": True, "detail": i18n_t("conn.display_off", loc)}
            conn["local_audio"] = {"state": "disabled", "ok": True, "detail": i18n_t("conn.audio_off", loc)}
        else:
            if panel.get("display_enabled"):
                if panel.get("display_ok") and panel.get("display_standby"):
                    d_detail, d_ok = i18n_t("display.state_standby", loc), True
                elif panel.get("display_ok"):
                    d_detail, d_ok = i18n_t("display.state_active", loc), True
                else:
                    d_detail, d_ok = (panel.get("error") or i18n_t("display.state_off", loc)), False
                conn["display"] = {
                    "state": "ok" if d_ok and disp_svc.get("active") else "error",
                    "ok": bool(d_ok and disp_svc.get("active")),
                    "detail": d_detail,
                }
            else:
                conn["display"] = {"state": "disabled", "ok": True, "detail": i18n_t("conn.display_off", loc)}
            if panel.get("audio_enabled"):
                a_ok = bool(panel.get("audio_ok")) and bool(disp_svc.get("active"))
                conn["local_audio"] = {
                    "state": "ok" if a_ok else "error",
                    "ok": a_ok,
                    "detail": i18n_t("conn.audio_ok", loc) if panel.get("audio_ok") else (panel.get("error") or i18n_t("conn.audio_bad", loc)),
                }
            else:
                conn["local_audio"] = {"state": "disabled", "ok": True, "detail": i18n_t("conn.audio_off", loc)}
    except Exception:
        pass

    return {
        "ts": time.time(),
        "heavy": heavy,
        "service": multi.get("active") or "unknown",
        "enabled_relays": len(cfg.enabled_relays),
        "total_relays": len(cfg.relays),
        "active_inputs": active_inputs,
        "active_outputs": active_outputs,
        "relays_line": " · ".join(relay_parts),
        "recording_count": stats["total"],
        "disk_free_gb": store["sd"]["free_gb"],
        "disk_total_gb": store["sd"]["total_gb"],
        "ram_present": bool((store.get("ram") or {}).get("present")),
        "ram_free_gb": (store.get("ram") or {}).get("free_gb"),
        "ram_total_gb": (store.get("ram") or {}).get("total_gb"),
        # Aufnahme-Wache: Ramdisk wenn aktiv, sonst SD/Recordings
        "sd_state": (
            (store.get("ram") or {}).get("state")
            if (store.get("ram") or {}).get("present")
            else store["sd"]["state"]
        ),
        "sd_message": (
            (store.get("ram") or {}).get("message")
            if (store.get("ram") or {}).get("present")
            else store["sd"]["message"]
        ),
        "center_mhz": center / 1e6 if center else 0.0,
        "sample_rate_ks": cfg.sample_rate_hz / 1e3 if cfg.channels else 0.0,
        "bandwidth_warnings": cfg.validate_bandwidth() if cfg.enabled_relays else [],
        "restart_needed": restart_needed(),
        "system": system,
        "storage": store,
        "connections": conn,
        "stats": stats,
        "transcript": transcript,
        "services": svcs,
        "display": {
            "state_key": sk,
            "label": display_label,
            "standby": bool(panel.get("display_standby")),
            "ok": bool(panel.get("display_ok")),
            "audio_ok": bool(panel.get("audio_ok")),
        },
    }
