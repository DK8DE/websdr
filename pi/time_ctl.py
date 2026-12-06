#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zeitzone und NTP (systemd-timesyncd) für die Web-UI."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from ttl_cache import ttl_cache

SCRIPT = Path(__file__).resolve().parent / "time_cfg.sh"
DROP_IN = Path("/etc/systemd/timesyncd.conf.d/websdr.conf")
TIMESYNCD = Path("/etc/systemd/timesyncd.conf")

COMMON_ZONES = [
    "Europe/Berlin",
    "Europe/Vienna",
    "Europe/Zurich",
    "Europe/Paris",
    "Europe/Amsterdam",
    "Europe/London",
    "UTC",
]

DEFAULT_NTP_HINT = "ptbtime1.ptb.de ptbtime2.ptb.de de.pool.ntp.org"


def _run(cmd: list[str], *, sudo: bool = False, timeout: float = 20) -> tuple[int, str, str]:
    full = (["sudo", "-n"] + cmd) if sudo else cmd
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "Befehl nicht gefunden"
    except subprocess.TimeoutExpired:
        return 124, "", "Timeout"


def _timedatectl_show() -> dict[str, str]:
    code, out, _err = _run(
        [
            "timedatectl",
            "show",
            "-p",
            "Timezone",
            "-p",
            "NTP",
            "-p",
            "NTPSynchronized",
            "-p",
            "TimeUSec",
        ]
    )
    data: dict[str, str] = {}
    if code != 0:
        return data
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def _parse_ntp_from_conf(text: str) -> str:
    """Letzte NTP=-Zeile aus timesyncd-Conf (ohne Kommentar)."""
    last = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";"):
            continue
        if s.upper().startswith("NTP="):
            last = s.split("=", 1)[1].strip()
    return last


def read_ntp_servers() -> tuple[str, str]:
    """
    (configured, source)
    configured = aktive NTP-Server-Zeile, source = drop-in|main|fallback|empty
    """
    if DROP_IN.is_file():
        try:
            val = _parse_ntp_from_conf(DROP_IN.read_text(encoding="utf-8", errors="replace"))
            if val:
                return val, "drop-in"
        except OSError:
            pass
    if TIMESYNCD.is_file():
        try:
            text = TIMESYNCD.read_text(encoding="utf-8", errors="replace")
            val = _parse_ntp_from_conf(text)
            if val:
                return val, "main"
            # FallbackNTP
            last_fb = ""
            for line in text.splitlines():
                s = line.strip()
                if s.upper().startswith("FALLBACKNTP="):
                    last_fb = s.split("=", 1)[1].strip()
            if last_fb:
                return last_fb, "fallback"
        except OSError:
            pass
    # timesyncd show
    code, out, _ = _run(["timedatectl", "show-timesync"])
    if code == 0:
        for line in out.splitlines():
            if line.startswith("ServerName="):
                return line.split("=", 1)[1].strip(), "runtime"
    return "", "empty"


_AVAILABLE_ZONES: Optional[frozenset[str]] = None


def _available_zones() -> frozenset[str]:
    """timedatectl list-timezones ändert sich zur Laufzeit nicht – einmal lesen."""
    global _AVAILABLE_ZONES
    if _AVAILABLE_ZONES is None:
        code, out, _ = _run(["timedatectl", "list-timezones"])
        _AVAILABLE_ZONES = frozenset(out.splitlines()) if code == 0 else frozenset()
    return _AVAILABLE_ZONES


@ttl_cache(30.0, stale=600.0)
def ntp_brief() -> dict[str, Any]:
    """Nur NTP-An/Sync/Server – für Dashboard-Polling (ohne date/list-timezones)."""
    show = _timedatectl_show()
    servers, _src = read_ntp_servers()
    return {
        "timezone": display_timezone() or show.get("Timezone") or "",
        "ntp_enabled": show.get("NTP", "").lower() in ("yes", "true", "1"),
        "ntp_synchronized": show.get("NTPSynchronized", "").lower() in ("yes", "true", "1"),
        "ntp_servers": servers,
    }


def system_timezone() -> str:
    """OS-Zeitzone (timedatectl / localtime); /etc/timezone nur Fallback."""
    show_tz = (_timedatectl_show().get("Timezone") or "").strip()
    if show_tz:
        return show_tz
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    try:
        tz = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if tz:
            return tz
    except OSError:
        pass
    return ""


def config_timezone(raw: Optional[dict[str, Any]] = None) -> str:
    """In der Config-Seite gewählte Anzeige-Zeitzone (`time.timezone`)."""
    try:
        data = raw
        if data is None:
            from config_loader import load_config

            data = load_config().raw or {}
        block = data.get("time") if isinstance(data, dict) else None
        if isinstance(block, dict):
            z = str(block.get("timezone") or "").strip()
            if z and re.fullmatch(r"[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)*", z):
                return z
    except Exception:
        pass
    return ""


@ttl_cache(60.0, stale=3600.0)
def display_timezone() -> str:
    """Anzeige-Zeitzone: Config-Seite (`time.timezone`) vor System-Zeitzone."""
    return config_timezone() or system_timezone()


def zoneinfo_display():
    """ZoneInfo für Anzeigen (Config-Zeitzone); Dateinamen bleiben UTC."""
    from zoneinfo import ZoneInfo

    name = (display_timezone() or "Europe/Berlin").strip() or "Europe/Berlin"
    try:
        return ZoneInfo(name)
    except Exception:
        try:
            return ZoneInfo("Europe/Berlin")
        except Exception:
            from datetime import timezone as _tz

            return _tz.utc


def format_ms_display(ms: int | float, fmt: str = "%Y-%m-%d  %H:%M") -> str:
    """UTC-Epoch-ms → Anzeige-String in Config-Zeitzone."""
    from datetime import datetime, timezone as _tz

    try:
        return (
            datetime.fromtimestamp(float(ms) / 1000.0, tz=_tz.utc)
            .astimezone(zoneinfo_display())
            .strftime(fmt)
        )
    except Exception:
        return "—"


def list_common_zones() -> list[str]:
    available = _available_zones()
    zones = [z for z in COMMON_ZONES if not available or z in available]
    # aktuelle Zone immer anbieten
    for cur in (config_timezone(), system_timezone()):
        if cur and cur not in zones:
            zones.insert(0, cur)
    return zones


def time_status() -> dict[str, Any]:
    show = _timedatectl_show()
    servers, src = read_ntp_servers()
    ntp_on = show.get("NTP", "").lower() in ("yes", "true", "1")
    ntp_sync = show.get("NTPSynchronized", "").lower() in ("yes", "true", "1")
    from datetime import datetime, timezone as _tz

    cfg_tz = config_timezone()
    sys_tz = (show.get("Timezone") or "").strip() or system_timezone()
    tz_name = cfg_tz or sys_tz or "Europe/Berlin"
    try:
        from zoneinfo import ZoneInfo

        now_local = datetime.now(ZoneInfo(tz_name))
    except Exception:
        now_local = datetime.now().astimezone()
    return {
        "timezone": tz_name,
        "ntp_enabled": ntp_on,
        "ntp_synchronized": ntp_sync,
        "local_time": now_local.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "utc_time": datetime.now(_tz.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "ntp_servers": servers,
        "ntp_servers_source": src,
        "zones": list_common_zones(),
        "ntp_hint": DEFAULT_NTP_HINT,
        "script_ok": SCRIPT.is_file() and os.access(SCRIPT, os.X_OK),
    }


def set_timezone(zone: str) -> tuple[bool, str]:
    zone = (zone or "").strip()
    if not zone:
        return False, "Zeitzone fehlt"
    if not re.fullmatch(r"[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)*", zone):
        return False, "Ungültige Zeitzone"
    code, out, err = _run(["bash", str(SCRIPT), "timezone", zone], sudo=True)
    _clear_caches()
    if code != 0:
        return False, err or out or "Zeitzone setzen fehlgeschlagen (sudoers?)"
    return True, out or f"Zeitzone: {zone}"


def _clear_caches() -> None:
    ntp_brief.cache_clear()  # type: ignore[attr-defined]
    display_timezone.cache_clear()  # type: ignore[attr-defined]


def set_ntp(enabled: bool) -> tuple[bool, str]:
    flag = "true" if enabled else "false"
    code, out, err = _run(["bash", str(SCRIPT), "ntp", flag], sudo=True)
    _clear_caches()
    if code != 0:
        return False, err or out or "NTP umschalten fehlgeschlagen (sudoers?)"
    return True, out or f"NTP: {flag}"


def set_ntp_servers(servers: str) -> tuple[bool, str]:
    servers = " ".join((servers or "").split())
    if servers and not re.fullmatch(r"[A-Za-z0-9._:\-]+(?:\s+[A-Za-z0-9._:\-]+)*", servers):
        return False, "Ungültige Server-Liste (nur Hostnamen/IPs)"
    code, out, err = _run(["bash", str(SCRIPT), "servers", servers], sudo=True)
    _clear_caches()
    if code != 0:
        return False, err or out or "NTP-Server setzen fehlgeschlagen (sudoers?)"
    return True, out or ("NTP-Server aktualisiert" if servers else "NTP-Server zurückgesetzt")
