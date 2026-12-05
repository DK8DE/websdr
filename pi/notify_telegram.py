#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram-Meldungen bei Störungen (Empfang, Speicherziele, Datenbank, Speicherplatz,
Temperatur), automatischen Dienst-Neustarts und optionalem Tagesbericht (Mitternacht).

Der Pi sendet nur ausgehend per HTTPS an api.telegram.org – keine eingehende Verbindung nötig.
Ein Wächter-Thread im Upload-Dienst prüft jede Minute; erst wenn eine Störung länger als
`delay_min` besteht, geht eine Meldung raus (keine Fehlalarme bei Kurzausfällen), dazu eine
Entwarnung und optional eine Erinnerung. Auto-Neustarts werden sofort gemeldet.
Der Tagesbericht geht standardmäßig um 0:00 Lokalzeit für den Vortag raus.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from app_log import get_logger
from runtime_home import HOME

CRED_PATH = HOME / "telegram.json"
STATE_PATH = HOME / "run" / "notify_state.json"
RESTART_MARK_PATH = HOME / "run" / "notify_restart_marks.json"
API = "https://api.telegram.org"
CHECK_EVERY_S = 60.0
# Nach Stall-Selbstmeldung kein zweiter NRestarts-Alarm
RESTART_DEDUP_S = 180.0
# Tagesbericht: kurz nach Mitternacht (Lokalzeit), Nachholen bis Abend ok
DAILY_SEND_UNTIL_HOUR = 23

EVENT_KEYS = (
    "rx",
    "services",
    "restarts",
    "daily",
    "storage",
    "db",
    "disk",
    "fill",
    "temp",
    "audio",
    "backup",
    "fan",
)
DEFAULT_NOTIFY: dict[str, Any] = {
    "telegram_enabled": False,
    # fan standardmäßig aus – ohne Sensor sonst leicht Fehlalarme
    "events": {k: (k != "fan") for k in EVENT_KEYS},
    "delay_min": 3,
    "reminder_h": 6,
    "recovery": True,
    "temp_c": 80,
    "pending_min": 20,
    # NAS/USB-Füllstand (gemeinsame Grenzen, wenn Ziel aktiv)
    "archive_warn_pct": 90,
    "archive_error_pct": 98,
    # Lokalzeit-Stunde für Tagesbericht (0 = Mitternacht)
    "daily_hour": 0,
    # Lüfter: Alarm nur wenn Sensor da, Temp ≥ expect und RPM unter Minimum
    "fan_min_rpm": 200,
    "fan_expect_temp_c": 55,
}

SERVICE_NOTIFY_LABELS = {
    "multi-rx": "Empfang (multi-rx)",
    "upload": "Upload",
    "web": "Config-Web",
    "display": "Display & Audio",
    "transcript": "Transkript (Whisper)",
}


def _log(msg: str) -> None:
    get_logger("NOTIFY").info(msg)


def get_notify_cfg(raw: dict[str, Any]) -> dict[str, Any]:
    src = (raw or {}).get("notify") or {}
    out = json.loads(json.dumps(DEFAULT_NOTIFY))
    out["telegram_enabled"] = bool(src.get("telegram_enabled"))
    ev = src.get("events") if isinstance(src.get("events"), dict) else {}
    out["events"] = {k: bool(ev.get(k, k != "fan")) for k in EVENT_KEYS}
    for key, lo, hi, cast in (
        ("delay_min", 1, 120, int),
        ("reminder_h", 0, 168, int),
        ("temp_c", 60, 95, int),
        ("pending_min", 5, 720, int),
        ("archive_warn_pct", 50, 99, int),
        ("archive_error_pct", 51, 100, int),
        ("daily_hour", 0, 23, int),
        ("fan_min_rpm", 50, 5000, int),
        ("fan_expect_temp_c", 40, 90, int),
    ):
        try:
            out[key] = min(hi, max(lo, cast(src.get(key, out[key]))))
        except (TypeError, ValueError):
            pass
    # Fehlergrenze nicht unter Warnung
    if out["archive_error_pct"] < out["archive_warn_pct"]:
        out["archive_error_pct"] = out["archive_warn_pct"]
    out["recovery"] = bool(src.get("recovery", True))
    return out


# ---------------------------------------------------------------- Zugangsdaten (0600, getrennte Datei)

def load_cred() -> dict[str, str]:
    try:
        d = json.loads(CRED_PATH.read_text(encoding="utf-8"))
        return {"bot_token": str(d.get("bot_token") or ""), "chat_id": str(d.get("chat_id") or "")}
    except (OSError, ValueError):
        return {"bot_token": "", "chat_id": ""}


def save_cred(*, bot_token: Optional[str] = None, chat_id: Optional[str] = None) -> None:
    cur = load_cred()
    if bot_token is not None and bot_token.strip():
        cur["bot_token"] = bot_token.strip()
    if chat_id is not None:
        cur["chat_id"] = chat_id.strip()
    CRED_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CRED_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(CRED_PATH)


def configured() -> bool:
    c = load_cred()
    return bool(c["bot_token"] and c["chat_id"])


# ---------------------------------------------------------------- Telegram-API

def _api(token: str, method: str, payload: Optional[dict] = None, timeout: float = 12.0) -> dict[str, Any]:
    url = f"{API}/bot{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"} if data else {}, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": f"HTTP {exc.code}"}
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return {"ok": False, "description": str(getattr(exc, "reason", exc))}


def send(text: str, *, token: str = "", chat_id: str = "") -> tuple[bool, str]:
    cred = load_cred()
    token = token or cred["bot_token"]
    chat_id = chat_id or cred["chat_id"]
    if not token or not chat_id:
        return False, "Bot-Token oder Chat-ID fehlt"
    r = _api(token, "sendMessage", {"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True})
    if r.get("ok"):
        return True, "gesendet"
    return False, str(r.get("description") or "Fehler")


def _notify_enabled_for(event: str) -> tuple[bool, dict[str, Any], Any]:
    """(aktiv?, ncfg, cfg) – cfg kann None sein bei Ladefehler."""
    try:
        from config_loader import load_config

        cfg = load_config()
        ncfg = get_notify_cfg(cfg.raw)
    except Exception:  # noqa: BLE001
        return False, {}, None
    if not ncfg.get("telegram_enabled") or not configured():
        return False, ncfg, cfg
    if not (ncfg.get("events") or {}).get(event, True):
        return False, ncfg, cfg
    return True, ncfg, cfg


def _mark_restart_alert(service_key: str) -> None:
    try:
        RESTART_MARK_PATH.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {}
        try:
            data = json.loads(RESTART_MARK_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data[service_key] = time.time()
        tmp = RESTART_MARK_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(RESTART_MARK_PATH)
    except OSError:
        pass


def _recent_restart_alert(service_key: str, *, within_s: float = RESTART_DEDUP_S) -> bool:
    try:
        data = json.loads(RESTART_MARK_PATH.read_text(encoding="utf-8"))
        ts = float((data or {}).get(service_key) or 0)
        return bool(ts) and (time.time() - ts) < within_s
    except (OSError, ValueError, TypeError):
        return False


def alert_restart(service_key: str, reason: str) -> None:
    """
    Sofort-Meldung vor geplantem Auto-Neustart (Stall/Watchdog-Selbstausstieg).
    Fehler beim Senden dürfen den Neustart nicht blockieren.
    """
    try:
        ok, _ncfg, cfg = _notify_enabled_for("restarts")
        if not ok:
            return
        raw = cfg.raw if cfg is not None else {}
        label = _station_label(raw)
        svc = SERVICE_NOTIFY_LABELS.get(service_key, service_key)
        text = f"♻️ {label}\n{svc} wird neu gestartet.\n{reason}".strip()
        _mark_restart_alert(service_key)
        good, msg = send(text)
        _log(f"Neustart-Alarm {service_key}: {'ok' if good else msg}")
    except Exception as exc:  # noqa: BLE001
        get_logger("NOTIFY").warning("Neustart-Alarm fehlgeschlagen: %s", exc)


def bot_info(token: str) -> tuple[bool, str]:
    r = _api(token, "getMe")
    if r.get("ok"):
        u = (r.get("result") or {}).get("username") or ""
        return True, f"@{u}" if u else "Bot"
    return False, str(r.get("description") or "Token ungültig")


def _chat_from_updates(updates: Any) -> Optional[dict[str, Any]]:
    """Neueste Chat-Infos aus getUpdates-Ergebnis."""
    best = None
    best_uid = -1
    for upd in updates or []:
        if not isinstance(upd, dict):
            continue
        try:
            uid = int(upd.get("update_id") or -1)
        except (TypeError, ValueError):
            uid = -1
        msg = upd.get("message") or upd.get("channel_post")
        if not msg:
            mcm = upd.get("my_chat_member")
            if isinstance(mcm, dict) and mcm.get("chat"):
                msg = {"chat": mcm["chat"]}
        chat = (msg or {}).get("chat") if isinstance(msg, dict) else None
        if not isinstance(chat, dict) or chat.get("id") is None:
            continue
        if uid >= best_uid:
            best_uid = uid
            best = chat
    return best


def discover_chat_id(token: str) -> tuple[str, str]:
    """
    Chat-ID aus Bot-Updates ermitteln.
    Alte Updates sind oft schon „verbraucht“ (pending=0) – deshalb bei leerer Queue
    ~25 s long-pollen, damit der Nutzer jetzt /start schicken kann.
    """
    allow = ["message", "channel_post", "my_chat_member"]
    # Webhook würde getUpdates blockieren
    _api(token, "deleteWebhook", {"drop_pending_updates": False}, timeout=10)

    r = _api(
        token,
        "getUpdates",
        {"timeout": 0, "limit": 50, "allowed_updates": allow},
        timeout=15,
    )
    if not r.get("ok"):
        return "", str(r.get("description") or "Telegram-API-Fehler")

    seen: list[Any] = list(r.get("result") or [])
    best = _chat_from_updates(seen)
    if not best:
        # Warten auf frische Nachricht (währenddessen /start in Telegram tippen)
        r2 = _api(
            token,
            "getUpdates",
            {"timeout": 25, "limit": 50, "allowed_updates": allow},
            timeout=35,
        )
        if not r2.get("ok"):
            return "", str(r2.get("description") or "Telegram-API-Fehler")
        seen.extend(r2.get("result") or [])
        best = _chat_from_updates(r2.get("result"))

    if not best:
        return (
            "",
            "Keine Nachricht – „Chat-ID ermitteln“ klicken und in den nächsten ~25 s "
            "dem Bot in Telegram „/start“ schreiben (Seite wartet auf die Nachricht).",
        )
    # Update bestätigen, damit die Queue nicht endlos anwächst
    try:
        last_id = None
        for upd in seen:
            if isinstance(upd, dict) and upd.get("update_id") is not None:
                last_id = upd["update_id"]
        if last_id is not None:
            _api(
                token,
                "getUpdates",
                {"offset": int(last_id) + 1, "timeout": 0, "limit": 1},
                timeout=10,
            )
    except Exception:  # noqa: BLE001
        pass
    name = best.get("first_name") or best.get("title") or best.get("username") or ""
    return str(best.get("id")), str(name)


# ---------------------------------------------------------------- Prüfungen

def _station_label(raw: dict[str, Any]) -> str:
    call = str((raw or {}).get("station_callsign") or "").strip().upper()
    host = socket.gethostname()
    return f"{call} ({host})" if call else host


def _parse_utc(s: str) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _fmt_bytes(n: float) -> str:
    n = float(n or 0)
    if n >= 1024**3:
        return f"{n / 1024**3:.1f} GB"
    if n >= 1024**2:
        return f"{n / 1024**2:.0f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} kB"
    return f"{int(n)} B"


def _fmt_dur(seconds: float) -> str:
    s = max(0, int(seconds or 0))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def _fmt_fill(free: Any, total: Any) -> str:
    try:
        f = float(free)
        t = float(total)
    except (TypeError, ValueError):
        return "—"
    if t <= 0:
        return "—"
    used_pct = max(0.0, min(100.0, (1.0 - f / t) * 100.0))
    return f"{used_pct:.0f}% belegt ({f:.1f}/{t:.1f} GB frei)"


def _relay_names(cfg) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in getattr(cfg, "relays", None) or []:
        rid = str(getattr(r, "id", "") or "").strip()
        if not rid:
            continue
        name = str(getattr(r, "name", "") or "").strip()
        out[rid] = name or rid
    raw = getattr(cfg, "raw", None) or {}
    for entry in raw.get("relays") or []:
        if not isinstance(entry, dict):
            continue
        rid = str(entry.get("id") or "").strip()
        if rid and rid not in out:
            out[rid] = str(entry.get("name") or rid).strip() or rid
    return out


def _local_day_bounds(day: date) -> tuple[str, str]:
    """Lokaler Kalendertag → UTC-ISO-Grenzen [start, end)."""
    local_tz = datetime.now().astimezone().tzinfo or timezone.utc
    start_local = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=local_tz)
    end_local = start_local + timedelta(days=1)
    start = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = end_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start, end


def build_daily_summary(cfg, *, for_day: Optional[date] = None) -> str:
    """
    Tagesbericht für den abgeschlossenen lokalen Kalendertag (Standard: gestern).
    """
    now_local = datetime.now().astimezone()
    day = for_day or (now_local.date() - timedelta(days=1))
    start_utc, end_utc = _local_day_bounds(day)
    label = _station_label(cfg.raw)
    names = _relay_names(cfg)
    lines: list[str] = [
        f"📋 Tagesbericht {day.isoformat()}",
        f"{label}",
        "",
    ]

    # --- Aufnahmen je Relais ---
    rows: list[tuple[str, int, float, int]] = []
    total_n = total_dur = total_size = 0
    try:
        import db

        cur = db.get_conn().execute(
            """SELECT relay,
                      COUNT(*) AS n,
                      COALESCE(SUM(duration_s), 0) AS dur,
                      COALESCE(SUM(size), 0) AS sz
               FROM recordings
               WHERE start_utc >= ? AND start_utc < ?
               GROUP BY relay
               ORDER BY n DESC, relay ASC""",
            (start_utc, end_utc),
        )
        for r in cur.fetchall():
            rid = str(r["relay"] or "?")
            n = int(r["n"] or 0)
            dur = float(r["dur"] or 0)
            sz = int(r["sz"] or 0)
            rows.append((rid, n, dur, sz))
            total_n += n
            total_dur += dur
            total_size += sz
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Aufnahmen: Fehler ({exc})")
        rows = []

    lines.append(f"🎙 Aufnahmen: {total_n} · {_fmt_dur(total_dur)} · {_fmt_bytes(total_size)}")
    if rows:
        for rid, n, dur, sz in rows:
            nm = names.get(rid, rid)
            if nm != rid:
                lines.append(f"• {nm} ({rid}): {n} · {_fmt_dur(dur)}")
            else:
                lines.append(f"• {rid}: {n} · {_fmt_dur(dur)}")
    else:
        lines.append("• keine Aufnahmen an diesem Tag")

    # --- Speicherziele ---
    lines.append("")
    lines.append("💾 Speicher")
    try:
        from dashboard_info import storage_snapshot
        import db as _db

        snap = storage_snapshot(cfg) or {}
        sd = snap.get("sd") or {}
        sd_extra = ""
        if sd.get("state") and str(sd.get("state")) not in ("normal", "ok", ""):
            sd_extra = f" [{sd.get('state')}]"
        lines.append(f"• SD: {_fmt_fill(sd.get('free_gb'), sd.get('total_gb'))}{sd_extra}")
        ram = snap.get("ram") or {}
        if ram.get("present"):
            ram_extra = ""
            if ram.get("state") and str(ram.get("state")) not in ("normal", "ok", ""):
                ram_extra = f" [{ram.get('state')}]"
            lines.append(
                f"• Ramdisk: {_fmt_fill(ram.get('free_gb'), ram.get('total_gb'))}{ram_extra}"
            )
        for key, title in (("usb", "USB"), ("nas", "NAS"), ("ftp", "FTP")):
            info = snap.get(key) or {}
            if not info.get("enabled"):
                continue
            try:
                pending = int(_db.pending_count(key))
            except Exception:  # noqa: BLE001
                pending = 0
            if key == "ftp":
                lines.append(f"• FTP: aktiv, Warteschlange {pending}")
            else:
                usable = "ok" if info.get("usable") else "nicht erreichbar"
                fill = _fmt_fill(info.get("free_gb"), info.get("total_gb"))
                lines.append(f"• {title}: {usable}, {fill}, Warteschlange {pending}")
        if not any((snap.get(k) or {}).get("enabled") for k in ("usb", "nas", "ftp")):
            lines.append("• keine externen Speicherziele aktiv")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"• Speicher-Info fehlgeschlagen ({exc})")

    # --- Datenbank / Transkripte ---
    lines.append("")
    lines.append("🗄 Datenbank / Transkripte")
    try:
        from dashboard_info import db_health
        import db as _db

        h = db_health("de")
        size_kb = int(h.get("size_kb") or 0)
        size_s = f"{size_kb / 1024:.1f} MB" if size_kb >= 1024 else f"{size_kb} kB"
        lines.append(f"• DB: {size_s}, {int(h.get('recordings') or 0)} Aufnahmen gesamt")
        if not h.get("ok"):
            lines.append(f"• DB-Hinweis: {str(h.get('detail') or '')[:120]}")
        counts = _db.transcript_counts()
        lines.append(
            "• Transkripte: "
            f"pending {int(counts.get('pending') or 0)}, "
            f"running {int(counts.get('running') or 0)}, "
            f"done {int(counts.get('done') or 0)}, "
            f"skip {int(counts.get('skipped') or 0)}"
        )
        # Fertiggestellte Transkripte am Berichtstag
        done_day = _db.get_conn().execute(
            """SELECT COUNT(*) FROM transcripts
               WHERE status='done' AND updated_utc >= ? AND updated_utc < ?""",
            (start_utc, end_utc),
        ).fetchone()
        lines.append(f"• Transkripte fertig am Tag: {int((done_day or [0])[0] or 0)}")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"• DB/Transkript-Info fehlgeschlagen ({exc})")

    # --- System ---
    lines.append("")
    lines.append("🖥 System")
    try:
        from dashboard_info import system_info
        from services_ctl import all_statuses

        sysi = system_info()
        load = sysi.get("load") or [None, None, None]
        lp = sysi.get("load_pct") or [None, None, None]
        temp = sysi.get("temp_c")
        mem = sysi.get("mem_used_pct")
        lines.append(
            f"• CPU-Last: {load[0]}/{load[1]}/{load[2]}"
            + (f" ({lp[0]:.0f}% 1m)" if lp[0] is not None else "")
        )
        lines.append(
            f"• Temperatur: {temp:.0f} °C" if temp is not None else "• Temperatur: —"
        )
        if sysi.get("fan_present"):
            rpm = sysi.get("fan_rpm")
            lines.append(
                f"• Lüfter: {int(rpm)} U/min"
                if rpm is not None
                else "• Lüfter: Sensor ok, Drehzahl —"
            )
        else:
            lines.append("• Lüfter: kein Sensor")
        if mem is not None:
            lines.append(
                f"• RAM: {mem:.0f}% belegt"
                + (
                    f" ({sysi.get('mem_avail_mb')} MB frei / {sysi.get('mem_total_mb')} MB)"
                    if sysi.get("mem_avail_mb") is not None
                    else ""
                )
            )
        lines.append(f"• Uptime: {sysi.get('uptime_human') or '—'}")
        if sysi.get("software_version"):
            lines.append(f"• Version: {sysi.get('software_version')}")
        bad = []
        for st in all_statuses():
            if st.get("active") != "active":
                if st.get("key") == "display" and not st.get("enabled_bool", True):
                    continue
                bad.append(str(st.get("label") or st.get("key")))
        if bad:
            lines.append("• Dienste nicht aktiv: " + ", ".join(bad))
        else:
            lines.append("• Dienste: alle aktiv")
        # Auto-Neustarts (systemd NRestarts, kumuliert seit Unit-Start – Info)
        restarts = []
        for st in all_statuses():
            try:
                n = int(st.get("restarts") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                restarts.append(f"{st.get('key')}×{n}")
        if restarts:
            lines.append("• Auto-Neustarts (seit Unit-Start): " + ", ".join(restarts))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"• System-Info fehlgeschlagen ({exc})")

    text = "\n".join(lines).strip()
    return text[:3900]


def evaluate(cfg, ncfg: dict[str, Any]) -> dict[str, tuple[bool, str]]:
    """Schlüssel → (ok, Text). Nur aktivierte Ereignisse."""
    ev = ncfg["events"]
    res: dict[str, tuple[bool, str]] = {}

    svc_status: dict[str, dict[str, Any]] = {}
    if ev.get("rx") or ev.get("services"):
        try:
            from services_ctl import all_statuses

            svc_status = {s["key"]: s for s in all_statuses()}
        except Exception:  # noqa: BLE001
            svc_status = {}

    if ev.get("rx"):
        active = (svc_status.get("multi-rx") or {}).get("active") == "active"
        if not svc_status:
            pass
        elif not active:
            res["rx_service"] = (False, "Empfang (multi-rx) läuft nicht.")
        else:
            res["rx_service"] = (True, "Empfang läuft wieder.")
            # Dienst aktiv, aber keine Audiodaten mehr (SDR hängt/abgezogen)
            try:
                with urllib.request.urlopen("http://127.0.0.1:8090/status", timeout=3) as r:  # noqa: S310
                    hub = json.loads(r.read().decode("utf-8", errors="replace"))
                now = time.time()
                chans = (hub.get("channels") or {}).values()
                fresh = [c for c in chans if now - float(c.get("ts") or 0) < 90]
                if chans and not fresh:
                    res["rx_audio"] = (False, "Empfang liefert keine Daten mehr (SDR getrennt oder blockiert?).")
                else:
                    res["rx_audio"] = (True, "Empfang liefert wieder Daten.")
            except Exception:  # noqa: BLE001
                pass

    if ev.get("services"):
        for key, label in (
            ("upload", "Upload-Dienst"),
            ("web", "Config-Web"),
            ("display", "Display & Audio"),
            ("transcript", "Transkript"),
        ):
            st = svc_status.get(key)
            if st is None:
                continue
            # Display darf absichtlich aus sein (disabled)
            if key == "display" and not st.get("enabled_bool", True) and st.get("active") != "active":
                continue
            ok = st.get("active") == "active"
            res[f"svc_{key}"] = (ok, f"{label} läuft nicht." if not ok else f"{label} läuft wieder.")

    storage_cfg: dict[str, Any] = {}
    try:
        from storage_targets import get_storage

        storage_cfg = get_storage(cfg.raw)
    except Exception:  # noqa: BLE001
        pass

    if ev.get("storage"):
        try:
            import db

            now = time.time()
            for target in ("usb", "nas", "ftp"):
                if not (storage_cfg.get(target) or {}).get("enabled"):
                    continue
                row = db.get_conn().execute(
                    """SELECT MIN(r.start_utc), COUNT(*) FROM deliveries d JOIN recordings r ON r.stem=d.stem
                       WHERE d.target=? AND d.status IN ('pending','error','') AND r.local_present=1""",
                    (target,),
                ).fetchone()
                oldest = _parse_utc(row[0]) if row and row[0] else None
                n = int(row[1] or 0) if row else 0
                age_min = (now - oldest) / 60.0 if oldest else 0.0
                bad = bool(n and age_min >= ncfg["pending_min"])
                name = {"usb": "USB", "nas": "NAS", "ftp": "FTP/Webspace"}[target]
                res[f"target_{target}"] = (
                    not bad,
                    f"{name}: {n} Aufnahmen warten seit {age_min:.0f} min – Ziel nicht erreichbar?"
                    if bad
                    else f"{name} ist wieder erreichbar.",
                )
        except Exception:  # noqa: BLE001
            pass

    if ev.get("db"):
        try:
            from dashboard_info import db_health

            h = db_health("de")
            res["db"] = (bool(h.get("ok")), f"Datenbank: {h.get('detail', '')}" if not h.get("ok") else "Datenbank ist wieder in Ordnung.")
        except Exception:  # noqa: BLE001
            pass

    if ev.get("disk"):
        try:
            from dashboard_info import storage_snapshot

            sd = (storage_snapshot(cfg) or {}).get("sd") or {}
            state = str(sd.get("state") or "normal")
            ok = state in ("normal", "ok", "")
            res["disk"] = (
                ok,
                f"SD-Speicherplatz knapp: {sd.get('free_gb')} GB frei ({sd.get('message') or state})."
                if not ok
                else "SD-Speicherplatz ist wieder ausreichend.",
            )
        except Exception:  # noqa: BLE001
            pass

    if ev.get("fill"):
        try:
            from dashboard_info import storage_snapshot

            snap = storage_snapshot(cfg) or {}
            warn_pct = int(ncfg.get("archive_warn_pct") or 90)
            err_pct = int(ncfg.get("archive_error_pct") or 98)

            def _fill_msg(
                key: str, title: str, free: Any, total: Any
            ) -> None:
                if free is None or total is None or float(total) <= 0:
                    return
                used = max(
                    0.0, min(100.0, (1.0 - float(free) / float(total)) * 100.0)
                )
                if used >= err_pct:
                    res[key] = (
                        False,
                        f"{title}-Füllstand {used:.0f}% – Fehlergrenze {err_pct}% erreicht "
                        f"({float(free):.2f} von {float(total):.2f} GB frei).",
                        "error",
                    )
                elif used >= warn_pct:
                    res[key] = (
                        False,
                        f"{title}-Füllstand {used:.0f}% – Warnung ab {warn_pct}% "
                        f"({float(free):.2f} von {float(total):.2f} GB frei).",
                        "warn",
                    )
                else:
                    res[key] = (
                        True,
                        f"{title}-Füllstand wieder ok ({used:.0f}%).",
                        "ok",
                    )

            for target, title in (("usb", "USB"), ("nas", "NAS")):
                info = snap.get(target) or {}
                if not info.get("enabled"):
                    continue
                _fill_msg(
                    f"fill_{target}",
                    title,
                    info.get("free_gb"),
                    info.get("total_gb"),
                )
            # Aufnahme-Ramdisk (tmpfs) – gleiche %-Grenzen wie USB/NAS
            ram = snap.get("ram") or {}
            if ram.get("present"):
                _fill_msg(
                    "fill_ram",
                    "Ramdisk",
                    ram.get("free_gb"),
                    ram.get("total_gb"),
                )
        except Exception:  # noqa: BLE001
            pass

    if ev.get("temp"):
        try:
            milli = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip())
            temp = milli / 1000.0
            limit = float(ncfg["temp_c"])
            bad = temp >= limit
            res["temp"] = (
                not bad,
                f"CPU-Temperatur {temp:.0f} °C (Grenze {limit:.0f} °C)." if bad else f"CPU-Temperatur wieder normal ({temp:.0f} °C).",
            )
        except (OSError, ValueError):
            pass

    if ev.get("fan"):
        try:
            from fan_sensor import read_fan

            fan = read_fan()
            if fan.get("present"):
                try:
                    rpm = int(fan.get("rpm") or 0)
                except (TypeError, ValueError):
                    rpm = 0
                min_rpm = int(ncfg.get("fan_min_rpm") or 200)
                expect_t = float(ncfg.get("fan_expect_temp_c") or 55)
                temp_now: Optional[float] = None
                try:
                    milli = int(
                        Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip()
                    )
                    temp_now = milli / 1000.0
                except (OSError, ValueError):
                    temp_now = None
                # Ohne Temp-Messung: nur bei RPM=0 warnen; sonst erst wenn warm genug
                hot = temp_now is None or temp_now >= expect_t
                bad = hot and rpm < min_rpm
                if bad:
                    tbit = (
                        f", CPU {temp_now:.0f} °C"
                        if temp_now is not None
                        else ""
                    )
                    msg = (
                        f"Lüfter steht oder zu langsam ({rpm} U/min, "
                        f"Minimum {min_rpm}{tbit})."
                    )
                else:
                    msg = f"Lüfter wieder ok ({rpm} U/min)."
                res["fan"] = (not bad, msg)
            # kein Sensor → still (kein Alarm ohne Lüfter)
        except Exception:  # noqa: BLE001
            pass

    if ev.get("audio"):
        try:
            from touchdisplay.display_config import get_local_audio_cfg

            la_cfg = get_local_audio_cfg(cfg.raw)
            if not la_cfg.get("enabled"):
                pass
            else:
                with urllib.request.urlopen("http://127.0.0.1:8091/status", timeout=3) as r:  # noqa: S310
                    panel = json.loads(r.read().decode("utf-8", errors="replace"))
                la = panel.get("local_audio") if isinstance(panel, dict) else {}
                if not isinstance(la, dict):
                    la = {}
                missing = bool(la.get("device_missing"))
                resolved = la.get("device_resolved") is not None
                rt = la.get("runtime") if isinstance(la.get("runtime"), dict) else {}
                ok = (not missing) and (resolved or bool(rt.get("device_ok")))
                detail = str(rt.get("error") or "").strip()
                if not ok:
                    msg = detail or "Lokal-Audio: kein USB-Audio-Gerät (fehlt oder falsch konfiguriert)."
                else:
                    msg = "Lokal-Audio / USB-Audio wieder bereit."
                res["local_audio"] = (ok, msg)
        except Exception:  # noqa: BLE001
            # Panel unerreichbar – Display-Dienst deckt das über services ab
            pass
    return res


# ---------------------------------------------------------------- Wächter

class Monitor:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self.state: dict[str, dict[str, float]] = {}
        self._load()

    def _load(self) -> None:
        try:
            self.state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}

    def _save(self) -> None:
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            STATE_PATH.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError:
            pass

    def run(self) -> None:
        self._stop.wait(45.0)  # nach Dienststart erst abwarten
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                get_logger("NOTIFY").warning("Wächter-Fehler: %s", exc)
            self._stop.wait(CHECK_EVERY_S)

    def _check_auto_restarts(self, *, label: str, ncfg: dict[str, Any]) -> bool:
        """NRestarts gestiegen → Sofortmeldung (Watchdog/Crash), mit Dedup gegen Stall-Alarm."""
        if not (ncfg.get("events") or {}).get("restarts", True):
            return False
        changed = False
        try:
            from services_ctl import SERVICE_LABELS, all_statuses

            statuses = all_statuses()
        except Exception:  # noqa: BLE001
            return False
        for st in statuses:
            key = str(st.get("key") or "")
            if not key:
                continue
            try:
                n = int(st.get("restarts") or 0)
            except (TypeError, ValueError):
                n = 0
            sk = f"nrestart_{key}"
            prev = self.state.setdefault(sk, {})
            if "count" not in prev:
                prev_n = -1
            else:
                try:
                    prev_n = int(prev.get("count"))
                except (TypeError, ValueError):
                    prev_n = -1
            if prev_n < 0:
                # Baseline beim ersten Lauf – kein Alarm für Historie
                prev["count"] = n
                changed = True
                continue
            if n <= prev_n:
                if prev.get("count") != n:
                    prev["count"] = n
                    changed = True
                continue
            prev["count"] = n
            changed = True
            if _recent_restart_alert(key):
                continue
            svc = SERVICE_NOTIFY_LABELS.get(key) or SERVICE_LABELS.get(key) or key
            result = str(st.get("result") or "") or "?"
            delta = n - prev_n
            reason = (
                f"systemd hat den Dienst automatisch neu gestartet "
                f"(×{delta}, NRestarts={n}, Result={result})."
            )
            _mark_restart_alert(key)
            good, msg = send(f"♻️ {label}\n{svc}: {reason}")
            _log(f"NRestarts-Alarm {key}: {'ok' if good else msg}")
        return changed

    def _maybe_send_daily(self, *, cfg, ncfg: dict[str, Any], label: str) -> bool:
        """Einmal pro lokalem Kalendertag nach daily_hour den Bericht für gestern senden."""
        if not (ncfg.get("events") or {}).get("daily", True):
            return False
        now_local = datetime.now().astimezone()
        hour = int(ncfg.get("daily_hour") or 0)
        # Noch vor der gewünschten Stunde → warten
        if now_local.hour < hour:
            return False
        # Nachholfenster nicht endlos (bis DAILY_SEND_UNTIL_HOUR)
        if now_local.hour > DAILY_SEND_UNTIL_HOUR:
            return False
        yday = (now_local.date() - timedelta(days=1)).isoformat()
        st = self.state.setdefault("daily", {})
        if st.get("sent_for") == yday:
            return False
        try:
            text = build_daily_summary(cfg, for_day=now_local.date() - timedelta(days=1))
            good, msg = send(text)
            _log(f"Tagesbericht {yday}: {'ok' if good else msg}")
            if good:
                st["sent_for"] = yday
                st["sent_at"] = time.time()
                return True
        except Exception as exc:  # noqa: BLE001
            get_logger("NOTIFY").warning("Tagesbericht fehlgeschlagen: %s", exc)
        return False

    def tick(self) -> None:
        from config_loader import load_config

        cfg = load_config()
        ncfg = get_notify_cfg(cfg.raw)
        if not ncfg["telegram_enabled"] or not configured():
            return
        label = _station_label(cfg.raw)
        now = time.time()
        changed = False
        try:
            if self._check_auto_restarts(label=label, ncfg=ncfg):
                changed = True
        except Exception as exc:  # noqa: BLE001
            get_logger("NOTIFY").warning("NRestarts-Check: %s", exc)
        try:
            if self._maybe_send_daily(cfg=cfg, ncfg=ncfg, label=label):
                changed = True
        except Exception as exc:  # noqa: BLE001
            get_logger("NOTIFY").warning("Tagesbericht-Check: %s", exc)
        res = evaluate(cfg, ncfg)
        for key, item in res.items():
            if len(item) >= 3:
                ok, text, level = item[0], item[1], item[2]
            else:
                ok, text = item[0], item[1]
                level = "ok" if ok else "error"
            st = self.state.setdefault(key, {})
            if ok:
                if st.get("notified") and ncfg["recovery"]:
                    dur = (now - st.get("since", now)) / 60.0
                    good, msg = send(f"✅ {label}\n{text}\n(Störung dauerte {dur:.0f} min)")
                    _log(f"Entwarnung {key}: {'ok' if good else msg}")
                if st:
                    self.state[key] = {}
                    changed = True
                continue
            if not st.get("since"):
                st["since"] = now
                changed = True
            # Eskalation Warnung → Fehler: sofort erneut melden
            if st.get("notified") and st.get("level") != level and level == "error":
                st["notified"] = 0
                changed = True
            down_min = (now - st["since"]) / 60.0
            if down_min < ncfg["delay_min"] and not st.get("notified"):
                continue
            remind = ncfg["reminder_h"] * 3600
            icon = "🟡" if level == "warn" else "🔴"
            if not st.get("notified"):
                good, msg = send(f"{icon} {label}\n{text}")
                _log(f"Meldung {key}: {'gesendet' if good else msg}")
                st["notified"] = now
                st["last"] = now
                st["level"] = level
                changed = True
            elif remind and now - st.get("last", now) >= remind:
                good, msg = send(f"{icon} {label}\nWeiterhin gestört ({down_min / 60:.1f} h): {text}")
                _log(f"Erinnerung {key}: {'gesendet' if good else msg}")
                st["last"] = now
                st["level"] = level
                changed = True
            elif st.get("level") != level:
                st["level"] = level
                changed = True
        if changed:
            self._save()


_MON: Optional[Monitor] = None


def start_monitor() -> None:
    global _MON
    if _MON is not None:
        return
    _MON = Monitor()
    threading.Thread(target=_MON.run, name="notify-monitor", daemon=True).start()
