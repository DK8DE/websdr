#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram-Meldungen bei Störungen (Empfang, Speicherziele, Datenbank, Speicherplatz, Temperatur).

Der Pi sendet nur ausgehend per HTTPS an api.telegram.org – keine eingehende Verbindung nötig.
Ein Wächter-Thread im Upload-Dienst prüft jede Minute; erst wenn eine Störung länger als
`delay_min` besteht, geht eine Meldung raus (keine Fehlalarme bei Neustarts), dazu eine
Entwarnung und optional eine Erinnerung.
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app_log import get_logger
from runtime_home import HOME

CRED_PATH = HOME / "telegram.json"
STATE_PATH = HOME / "run" / "notify_state.json"
API = "https://api.telegram.org"
CHECK_EVERY_S = 60.0

EVENT_KEYS = ("rx", "services", "storage", "db", "disk", "fill", "temp")
DEFAULT_NOTIFY: dict[str, Any] = {
    "telegram_enabled": False,
    "events": {k: True for k in EVENT_KEYS},
    "delay_min": 3,
    "reminder_h": 6,
    "recovery": True,
    "temp_c": 80,
    "pending_min": 20,
    # NAS/USB-Füllstand (gemeinsame Grenzen, wenn Ziel aktiv)
    "archive_warn_pct": 90,
    "archive_error_pct": 98,
}


def _log(msg: str) -> None:
    get_logger("NOTIFY").info(msg)


def get_notify_cfg(raw: dict[str, Any]) -> dict[str, Any]:
    src = (raw or {}).get("notify") or {}
    out = json.loads(json.dumps(DEFAULT_NOTIFY))
    out["telegram_enabled"] = bool(src.get("telegram_enabled"))
    ev = src.get("events") if isinstance(src.get("events"), dict) else {}
    out["events"] = {k: bool(ev.get(k, True)) for k in EVENT_KEYS}
    for key, lo, hi, cast in (
        ("delay_min", 1, 120, int),
        ("reminder_h", 0, 168, int),
        ("temp_c", 60, 95, int),
        ("pending_min", 5, 720, int),
        ("archive_warn_pct", 50, 99, int),
        ("archive_error_pct", 51, 100, int),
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
        for key, label in (("upload", "Upload-Dienst"), ("web", "Config-Web")):
            st = svc_status.get(key)
            if st is None:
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
                f"Speicherplatz knapp: {sd.get('free_gb')} GB frei ({sd.get('message') or state})."
                if not ok
                else "Speicherplatz ist wieder ausreichend.",
            )
        except Exception:  # noqa: BLE001
            pass

    if ev.get("fill"):
        try:
            from dashboard_info import storage_snapshot

            snap = storage_snapshot(cfg) or {}
            warn_pct = int(ncfg.get("archive_warn_pct") or 90)
            err_pct = int(ncfg.get("archive_error_pct") or 98)
            for target, title in (("usb", "USB"), ("nas", "NAS")):
                info = snap.get(target) or {}
                if not info.get("enabled"):
                    continue
                free = info.get("free_gb")
                total = info.get("total_gb")
                if free is None or total is None or float(total) <= 0:
                    # nicht gemountet / Belegung unbekannt → kein Füllstand-Alarm
                    continue
                used = max(0.0, min(100.0, (1.0 - float(free) / float(total)) * 100.0))
                if used >= err_pct:
                    res[f"fill_{target}"] = (
                        False,
                        f"{title}-Füllstand {used:.0f}% – Fehlergrenze {err_pct}% erreicht "
                        f"({free:.1f} von {total:.1f} GB frei).",
                        "error",
                    )
                elif used >= warn_pct:
                    res[f"fill_{target}"] = (
                        False,
                        f"{title}-Füllstand {used:.0f}% – Warnung ab {warn_pct}% "
                        f"({free:.1f} von {total:.1f} GB frei).",
                        "warn",
                    )
                else:
                    res[f"fill_{target}"] = (
                        True,
                        f"{title}-Füllstand wieder ok ({used:.0f}%).",
                        "ok",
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

    def tick(self) -> None:
        from config_loader import load_config

        cfg = load_config()
        ncfg = get_notify_cfg(cfg.raw)
        if not ncfg["telegram_enabled"] or not configured():
            return
        label = _station_label(cfg.raw)
        now = time.time()
        res = evaluate(cfg, ncfg)
        changed = False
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
