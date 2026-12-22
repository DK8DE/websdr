#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Steuerung der WebSDR-systemd-Dienste (nur Whitelist).

Aktionen: start / stop / restart / enable / disable.
Status ohne sudo; Änderungen mit sudo -n (siehe sudoers-websdr).
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME, SERVICE_PREFIX  # noqa: E402
from ttl_cache import TtlCache  # noqa: E402

RUN_DIR = HOME / "run"
RESTART_NEEDED_PATH = RUN_DIR / "restart_needed.json"

# Kurzname → Unit (websdr-* oder aufzeichnen-*)
SERVICES: dict[str, str] = {
    "multi-rx": f"{SERVICE_PREFIX}-multi-rx",
    "upload": f"{SERVICE_PREFIX}-upload",
    "web": f"{SERVICE_PREFIX}-web",
    "display": f"{SERVICE_PREFIX}-display",
    "transcript": f"{SERVICE_PREFIX}-transcript",
    "fmnet-rx": f"{SERVICE_PREFIX}-fmnet-rx",
}

ACTIONS = frozenset({"start", "stop", "restart", "enable", "disable"})

# Labels für die UI
SERVICE_LABELS = {
    "multi-rx": "Empfang (multi_rx)",
    "upload": "Upload",
    "web": "Config-Web",
    "display": "Display & Audio",
    "transcript": "Transkript (whisper)",
    "fmnet-rx": "FM-Funknetz (Aufnahme)",
}


def _run(cmd: list[str], *, sudo: bool = False, timeout: float = 60) -> tuple[int, str, str]:
    full = (["sudo", "-n"] + cmd) if sudo else cmd
    try:
        r = subprocess.run(
            full,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "Befehl nicht gefunden"
    except subprocess.TimeoutExpired:
        return 124, "", "Timeout"


def unit_name(key: str) -> Optional[str]:
    return SERVICES.get(key)


def list_keys() -> list[str]:
    return list(SERVICES.keys())


def _show(unit: str, props: list[str]) -> dict[str, str]:
    code, out, _err = _run(["systemctl", "show", unit, "--no-pager", *[f"-p{p}" for p in props]])
    result: dict[str, str] = {}
    if code != 0:
        return result
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            result[k] = v
    return result


def _last_journal_error(unit: str) -> str:
    code, out, _ = _run(
        [
            "journalctl",
            "-u",
            unit,
            "-n",
            "30",
            "--no-pager",
            "-o",
            "cat",
            "--priority",
            "0..3",
        ]
    )
    if code != 0 or not out:
        # Fallback: letzte Zeilen mit Fehler-Stichwort
        code, out, _ = _run(
            ["journalctl", "-u", unit, "-n", "8", "--no-pager", "-o", "short-iso"]
        )
        if code != 0:
            return ""
        for line in reversed(out.splitlines()):
            low = line.lower()
            if "error" in low or "fail" in low or "traceback" in low:
                return line[-200:]
        return ""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[-1][-200:] if lines else ""


_STATUS_PROPS = [
    "Id",
    "ActiveState",
    "SubState",
    "UnitFileState",
    "ActiveEnterTimestamp",
    "ActiveEnterTimestampMonotonic",
    "InactiveEnterTimestamp",
    "Result",
    "NRestarts",
    "MainPID",
    "FragmentPath",
]

_STATUS_CACHE = TtlCache(4.0, stale=120.0)


def _show_many(units: list[str], props: list[str]) -> dict[str, dict[str, str]]:
    """Ein systemctl-Aufruf für mehrere Units (Blöcke durch Leerzeile getrennt)."""
    code, out, _err = _run(["systemctl", "show", *units, "--no-pager", *[f"-p{p}" for p in props]])
    result: dict[str, dict[str, str]] = {}
    if code != 0:
        return result
    blocks = out.split("\n\n")
    for i, block in enumerate(blocks):
        data: dict[str, str] = {}
        for line in block.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                data[k] = v
        # Blöcke kommen in Aufruf-Reihenfolge; Id enthält ggf. ".service"
        unit = units[i] if i < len(units) else data.get("Id") or ""
        if unit:
            result[unit] = data
    return result


def _status_from_props(key: str, unit: str, props: dict[str, str]) -> dict[str, Any]:
    active = props.get("ActiveState", "unknown")
    enabled = props.get("UnitFileState", "unknown")
    entered = props.get("ActiveEnterTimestamp") or ""
    runtime_s = None
    if active == "active" and entered and entered != "n/a":
        try:
            mono_us = int(props.get("ActiveEnterTimestampMonotonic") or "0")
            boot = Path("/proc/uptime").read_text().split()[0]
            uptime_us = int(float(boot) * 1_000_000)
            if mono_us > 0 and uptime_us >= mono_us:
                runtime_s = int((uptime_us - mono_us) / 1_000_000)
        except (OSError, ValueError):
            runtime_s = None

    enabled_bool = enabled in ("enabled", "enabled-runtime", "static")
    # Alte Journal-Fehler nicht anzeigen, wenn der Dienst absichtlich aus ist
    # (z. B. Display/Audio deaktiviert → inactive/disabled, aber alte EXEC-Meldung im Log).
    show_err = False
    if active == "failed":
        show_err = True
    elif active != "active" and enabled_bool:
        show_err = True
    return {
        "key": key,
        "unit": unit,
        "label": SERVICE_LABELS.get(key, key),
        "ok": True,
        "active": active,
        "sub": props.get("SubState", ""),
        "enabled": enabled,
        "enabled_bool": enabled_bool,
        "result": props.get("Result", ""),
        "restarts": int(props.get("NRestarts") or 0),
        "pid": int(props.get("MainPID") or 0),
        "active_since": entered if entered != "n/a" else "",
        "runtime_s": runtime_s,
        "runtime_human": _fmt_runtime(runtime_s),
        "last_error": _last_journal_error(unit) if show_err else "",
    }


def service_status(key: str) -> dict[str, Any]:
    unit = unit_name(key)
    if not unit:
        return {"key": key, "ok": False, "error": "unbekannter Dienst"}
    props = _show_many([unit], _STATUS_PROPS).get(unit) or {}
    return _status_from_props(key, unit, props)


def _fmt_runtime(seconds: Optional[int]) -> str:
    if seconds is None:
        return "—"
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min"
    d, h = divmod(h, 24)
    return f"{d} d {h} h"


def _all_statuses_uncached() -> list[dict[str, Any]]:
    keys = list_keys()
    units = [unit_name(k) or "" for k in keys]
    by_unit = _show_many([u for u in units if u], _STATUS_PROPS)
    return [_status_from_props(k, u, by_unit.get(u) or {}) for k, u in zip(keys, units)]


def all_statuses() -> list[dict[str, Any]]:
    return _STATUS_CACHE.get("all", _all_statuses_uncached)


def _transcript_is_remote() -> bool:
    try:
        from config_loader import load_config
        from transcripts import transcript_cfg, transcript_mode

        return transcript_mode(transcript_cfg(load_config().raw)) == "remote"
    except Exception:
        return False


def _sync_transcript_config_enabled(enabled: bool) -> None:
    """transcript.enabled in config.json an Dienststeuerung anpassen (nur mode=local)."""
    try:
        from config_loader import load_config, save_config
        from transcripts import transcript_mode

        cfg = load_config()
        block = dict(cfg.raw.get("transcript") or {})
        # Remote: Queue bleibt an, auch wenn der lokale systemd-Worker aus ist
        if transcript_mode(block) == "remote":
            return
        if bool(block.get("enabled")) == bool(enabled):
            return
        block["enabled"] = bool(enabled)
        cfg.raw["transcript"] = block
        save_config(cfg)
    except Exception:
        pass


def sync_transcript_systemd_from_config(raw: dict | None = None) -> str:
    """
    transcript.enabled + mode → systemd:
    - local: Whisper-Dienst an (Pi arbeitet ab); PC-GUI darf parallel per SSH mithelfen
    - remote: kein Whisper auf dem Pi, nur Backfill-Timer + Queue für PC-GUI
    - aus: alles aus
    """
    try:
        from config_loader import load_config
        from transcripts import transcript_cfg, transcript_mode, transcript_queue_enabled

        cfg_raw = raw if isinstance(raw, dict) else load_config().raw
        tcfg = transcript_cfg(cfg_raw)
        enabled = transcript_queue_enabled(tcfg)
        mode = transcript_mode(tcfg)
    except Exception:
        enabled = False
        mode = "local"

    if not enabled:
        control("transcript", "stop")
        control("transcript", "disable")
        ensure_transcript_backfill_timer(False)
        return "off"

    if mode == "remote":
        control("transcript", "stop")
        control("transcript", "disable")
        ensure_transcript_backfill_timer(True)
        return "remote"

    ensure_transcript_backfill_timer(False)
    control("transcript", "enable")
    control("transcript", "restart")
    return "local"


def ensure_transcript_backfill_timer(on: bool) -> None:
    """Backfill-Timer unabhängig vom lokalen Whisper-Worker (z. B. mode=remote)."""
    unit = f"{SERVICE_PREFIX}-transcript-backfill.timer"
    if on:
        _run(["systemctl", "enable", unit], sudo=True, timeout=30)
        _run(["systemctl", "start", unit], sudo=True, timeout=30)
    else:
        _run(["systemctl", "stop", unit], sudo=True, timeout=30)
        _run(["systemctl", "disable", unit], sudo=True, timeout=30)


# Alias für bestehende Aufrufer
_ensure_transcript_backfill_timer = ensure_transcript_backfill_timer


def control(key: str, action: str) -> tuple[bool, str]:
    unit = unit_name(key)
    if not unit:
        return False, "Unbekannter Dienst."
    if action not in ACTIONS:
        return False, f"Aktion nicht erlaubt: {action}"
    # Config-Web muss laufen bleiben (kein Stop / Autostart-Umschalten)
    if key == "web" and action in ("stop", "disable", "enable"):
        return False, "Config-Web kann nicht gestoppt oder im Autostart geändert werden."
    # Remote-Modus: lokaler Whisper-Dienst nicht manuell starten
    if key == "transcript" and action in ("start", "restart", "enable") and _transcript_is_remote():
        return False, "Transkript läuft remote (PC-GUI) – lokaler Whisper-Dienst bleibt aus."
    # Start-Limit / alte Fail-Anzeige zurücksetzen
    if action in ("start", "restart", "stop", "disable"):
        _run(["systemctl", "reset-failed", unit], sudo=True, timeout=30)
    code, _out, err = _run(["systemctl", action, unit], sudo=True, timeout=90)
    _STATUS_CACHE.clear()
    if code != 0:
        detail = _last_journal_error(unit)
        base = err or f"systemctl {action} fehlgeschlagen ({code})"
        if detail and detail not in base:
            return False, f"{base} — {detail}"
        return False, base
    if key == "multi-rx" and action in ("start", "restart"):
        clear_restart_needed()
    # Transkript: Config-Schalter mit Autostart/Start mitziehen (nur lokal)
    if key == "transcript" and action in ("enable", "disable", "start", "stop"):
        _sync_transcript_config_enabled(action in ("enable", "start"))
        if action in ("enable", "start") and _transcript_is_remote():
            _ensure_transcript_backfill_timer(True)
        elif action == "disable":
            _ensure_transcript_backfill_timer(False)
    label = SERVICE_LABELS.get(key, unit)
    verbs = {
        "start": "gestartet",
        "stop": "gestoppt",
        "restart": "neu gestartet",
        "enable": "Autostart aktiviert",
        "disable": "Autostart deaktiviert",
    }
    return True, f"{label}: {verbs.get(action, action)}."


def mark_restart_needed(reason: str) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "multi_rx": True,
        "reason": reason,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    RESTART_NEEDED_PATH.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def clear_restart_needed() -> None:
    try:
        RESTART_NEEDED_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def restart_needed() -> Optional[dict[str, Any]]:
    try:
        return json.loads(RESTART_NEEDED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def wait_inactive(unit: str, timeout_s: float = 30) -> bool:
    """Wartet bis Dienst nicht mehr active (nach stop) – für Flush-Fenster."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = _show(unit, ["ActiveState"]).get("ActiveState")
        if st in ("inactive", "failed", "dead"):
            return True
        time.sleep(0.4)
    return False
