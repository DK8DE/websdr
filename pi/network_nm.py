#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Netzwerk über NetworkManager (nmcli) für die Config-Web-UI.

Rollback: Backup → Apply → 120 s Bestätigung; Timer-Unit stellt sonst wieder her.
"""

from __future__ import annotations

import ipaddress
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME  # noqa: E402
RUN_DIR = HOME / "run"
BACKUP_PATH = RUN_DIR / "net_backup.json"
PENDING_PATH = RUN_DIR / "net_pending.json"
CONFIRM_PATH = RUN_DIR / "net_confirm.ok"

ROLLBACK_SECONDS = 120
from runtime_home import SERVICE_PREFIX  # noqa: E402

TIMER_UNIT = f"{SERVICE_PREFIX}-net-rollback.timer"

IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|[01]?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d?\d)$"
)


def _run(cmd: list[str], *, sudo: bool = False, timeout: float = 45) -> tuple[int, str, str]:
    full = (["sudo", "-n"] + cmd) if sudo else cmd
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "nmcli/systemctl nicht gefunden"
    except subprocess.TimeoutExpired:
        return 124, "", "Timeout"


def nm_available() -> bool:
    code, out, _ = _run(["systemctl", "is-active", "NetworkManager"])
    return code == 0 and out == "active"


def list_devices() -> list[dict[str, str]]:
    code, out, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
    rows = []
    if code != 0:
        return rows
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        dev, typ, state, conn = parts[0], parts[1], parts[2], ":".join(parts[3:])
        if typ in ("loopback", "bridge") and dev == "lo":
            continue
        if typ not in ("ethernet", "wifi", "wlan"):
            # eth/wifi only
            if typ != "ethernet" and "wireless" not in typ:
                continue
        rows.append(
            {
                "device": dev,
                "type": typ,
                "state": state,
                "connection": conn if conn not in ("", "--") else "",
            }
        )
    return rows


def _conn_get(name_or_uuid: str, fields: list[str]) -> dict[str, str]:
    code, out, _ = _run(["nmcli", "-g", ",".join(fields), "connection", "show", name_or_uuid])
    result: dict[str, str] = {}
    if code != 0:
        return result
    vals = out.split(":") if ":" in out and len(fields) > 1 else out.split("\n")
    # -g with multiple fields uses ':' separator on one line typically
    if len(fields) > 1 and "\n" not in out:
        parts = out.split(":")
        for i, f in enumerate(fields):
            result[f] = parts[i] if i < len(parts) else ""
    else:
        lines = out.splitlines()
        for i, f in enumerate(fields):
            result[f] = lines[i] if i < len(lines) else ""
    return result


def connection_snapshot(conn: str) -> dict[str, Any]:
    fields = [
        "connection.id",
        "connection.uuid",
        "connection.type",
        "connection.interface-name",
        "ipv4.method",
        "ipv4.addresses",
        "ipv4.gateway",
        "ipv4.dns",
    ]
    code, out, err = _run(["nmcli", "-f", ",".join(fields), "connection", "show", conn])
    snap: dict[str, Any] = {"connection": conn, "raw_error": err if code else ""}
    if code != 0:
        return snap
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            snap[k.strip()] = v.strip()
    # Adressen oft "192.168.1.10/24" oder leer "--"
    for key in ("ipv4.addresses", "ipv4.gateway", "ipv4.dns", "connection.interface-name"):
        if snap.get(key) in ("--", None):
            snap[key] = ""
    return snap


def device_detail(device: str) -> dict[str, Any]:
    """Aktuelle Laufzeit-Infos + Connection-Snapshot."""
    devices = {d["device"]: d for d in list_devices()}
    base = devices.get(device) or {"device": device, "type": "", "state": "unknown", "connection": ""}
    # IP via ip -br
    code, out, _ = _run(["ip", "-br", "addr", "show", "dev", device])
    ipv4 = ""
    prefix = ""
    if code == 0:
        # eth0 UP 192.168.1.10/24 …
        for tok in out.split():
            if "/" in tok and IPV4_RE.match(tok.split("/")[0]):
                ipv4, prefix = tok.split("/", 1)
                break
    conn = base.get("connection") or ""
    snap = connection_snapshot(conn) if conn else {}
    method = snap.get("ipv4.method") or "auto"
    addrs = snap.get("ipv4.addresses") or ""
    conf_ip, conf_prefix = "", ""
    if addrs:
        # kann "IP/PREFIX" oder "IP/PREFIX, …" sein
        first = addrs.split(",")[0].strip()
        if "/" in first:
            conf_ip, conf_prefix = first.split("/", 1)
        else:
            conf_ip = first
    dns_raw = snap.get("ipv4.dns") or ""
    dns_list = [d for d in re.split(r"[,|\s]+", dns_raw) if d and d != "--"]
    return {
        "device": device,
        "type": base.get("type", ""),
        "state": base.get("state", ""),
        "connection": conn,
        "uuid": snap.get("connection.uuid") or "",
        "method": method,  # auto | manual | …
        "is_dhcp": method in ("auto", "dhcp"),
        "runtime_ip": ipv4,
        "runtime_prefix": prefix,
        "address": conf_ip or ipv4,
        "prefix": conf_prefix or prefix or "24",
        "gateway": snap.get("ipv4.gateway") or "",
        "dns": " ".join(dns_list),
        "dns_list": dns_list,
    }


def validate_static(
    address: str, prefix: str, gateway: str = "", dns: str = ""
) -> tuple[bool, str]:
    address = (address or "").strip()
    gateway = (gateway or "").strip()
    if not IPV4_RE.match(address):
        return False, "Ungültige IPv4-Adresse."
    try:
        p = int(prefix)
        if not 1 <= p <= 32:
            return False, "Präfix muss 1–32 sein."
    except ValueError:
        return False, "Präfix ungültig."
    try:
        net = ipaddress.IPv4Network(f"{address}/{p}", strict=False)
        ip = ipaddress.IPv4Address(address)
        if ip == net.network_address or ip == net.broadcast_address:
            return False, "Adresse darf nicht Netz- oder Broadcast-Adresse sein."
    except ValueError as exc:
        return False, f"Adresse/Präfix: {exc}"
    if gateway:
        if not IPV4_RE.match(gateway):
            return False, "Ungültiges Gateway."
        try:
            gw = ipaddress.IPv4Address(gateway)
            if gw not in net:
                return False, "Gateway liegt nicht im gleichen Subnetz."
        except ValueError:
            return False, "Gateway ungültig."
    for d in re.split(r"[,|\s]+", dns or ""):
        if not d:
            continue
        if not IPV4_RE.match(d):
            return False, f"Ungültiger DNS: {d}"
    return True, "ok"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_backup(detail: dict[str, Any]) -> Path:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "saved_utc": _utc(),
        "device": detail.get("device"),
        "connection": detail.get("connection"),
        "uuid": detail.get("uuid"),
        "ipv4.method": "auto" if detail.get("is_dhcp") else "manual",
        "ipv4.addresses": (
            f"{detail['address']}/{detail['prefix']}"
            if detail.get("address") and not detail.get("is_dhcp")
            else (detail.get("address") and f"{detail['address']}/{detail.get('prefix') or 24}") or ""
        ),
        "ipv4.gateway": detail.get("gateway") or "",
        "ipv4.dns": detail.get("dns") or "",
        "snapshot": connection_snapshot(detail["connection"]) if detail.get("connection") else {},
    }
    # Immer frischen Snapshot bevorzugen
    snap = data.get("snapshot") or {}
    if snap.get("ipv4.method"):
        data["ipv4.method"] = snap["ipv4.method"]
        data["ipv4.addresses"] = snap.get("ipv4.addresses") or ""
        data["ipv4.gateway"] = snap.get("ipv4.gateway") or ""
        data["ipv4.dns"] = snap.get("ipv4.dns") or ""
        data["uuid"] = snap.get("connection.uuid") or data["uuid"]
        data["connection"] = snap.get("connection.id") or data["connection"]
    BACKUP_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return BACKUP_PATH


def _nm_mod(uuid_or_name: str, *args: str) -> tuple[bool, str]:
    code, _out, err = _run(["nmcli", "connection", "modify", uuid_or_name, *args], sudo=True)
    if code != 0:
        return False, err or "nmcli modify fehlgeschlagen"
    return True, "ok"


def _nm_up(uuid_or_name: str) -> tuple[bool, str]:
    code, _out, err = _run(["nmcli", "connection", "up", uuid_or_name], sudo=True, timeout=60)
    if code != 0:
        return False, err or "nmcli connection up fehlgeschlagen"
    return True, "ok"


def apply_settings(
    *,
    device: str,
    method: str,
    address: str = "",
    prefix: str = "24",
    gateway: str = "",
    dns: str = "",
) -> tuple[bool, str]:
    """Backup, Apply, Pending + Rollback-Timer starten."""
    if not nm_available():
        return False, "NetworkManager ist nicht aktiv."
    detail = device_detail(device)
    conn = detail.get("connection") or ""
    uuid = detail.get("uuid") or conn
    if not uuid:
        return False, f"Keine NetworkManager-Verbindung für {device}."

    method = (method or "").strip().lower()
    if method in ("dhcp", "auto"):
        method = "auto"
    elif method in ("static", "manual"):
        method = "manual"
    else:
        return False, "Methode muss DHCP oder statisch sein."

    if method == "manual":
        ok, msg = validate_static(address, prefix, gateway, dns)
        if not ok:
            return False, msg

    save_backup(detail)

    if method == "auto":
        ok, msg = _nm_mod(
            uuid,
            "ipv4.method",
            "auto",
            "ipv4.addresses",
            "",
            "ipv4.gateway",
            "",
            "ipv4.dns",
            "",
            "ipv4.ignore-auto-dns",
            "no",
        )
        if not ok:
            return False, msg
    else:
        addr = f"{address.strip()}/{int(prefix)}"
        dns_vals = " ".join(d for d in re.split(r"[,|\s]+", dns or "") if d)
        args = [
            "ipv4.method",
            "manual",
            "ipv4.addresses",
            addr,
            "ipv4.gateway",
            gateway.strip(),
        ]
        if dns_vals:
            args += ["ipv4.dns", dns_vals, "ipv4.ignore-auto-dns", "yes"]
        else:
            args += ["ipv4.dns", "", "ipv4.ignore-auto-dns", "no"]
        ok, msg = _nm_mod(uuid, *args)
        if not ok:
            return False, msg

    # Pending vor up – falls up die Session killt
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    try:
        CONFIRM_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    PENDING_PATH.write_text(
        json.dumps(
            {
                "started_utc": _utc(),
                "deadline_s": ROLLBACK_SECONDS,
                "device": device,
                "uuid": uuid,
                "connection": conn,
                "new_method": method,
                "backup": str(BACKUP_PATH),
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # Timer scharf schalten (120 s)
    _run(["systemctl", "stop", TIMER_UNIT], sudo=True)
    code, _o, err = _run(["systemctl", "start", TIMER_UNIT], sudo=True)
    if code != 0:
        return False, f"Einstellungen gesetzt, aber Rollback-Timer startete nicht: {err}"

    ok, msg = _nm_up(uuid)
    if not ok:
        # Soft-Fail: Config ist geändert, up kann verzögert sein
        return False, f"Einstellungen geschrieben, Aktivierung: {msg}. Bitte in {ROLLBACK_SECONDS}s bestätigen oder Rollback abwarten."

    return (
        True,
        f"Netzwerk angewendet. Innerhalb von {ROLLBACK_SECONDS} Sekunden bestätigen, "
        f"sonst automatischer Rollback.",
    )


def confirm_network() -> tuple[bool, str]:
    if not PENDING_PATH.is_file():
        return False, "Keine ausstehende Netz-Änderung."
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    CONFIRM_PATH.write_text(_utc() + "\n", encoding="utf-8")
    _run(["systemctl", "stop", TIMER_UNIT], sudo=True)
    try:
        PENDING_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    return True, "Netzwerk-Änderung bestätigt – kein Rollback."


def pending_info() -> Optional[dict[str, Any]]:
    try:
        data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if CONFIRM_PATH.is_file():
        return None
    return data


def restore_from_backup(backup_path: Optional[Path] = None) -> tuple[bool, str]:
    path = Path(backup_path) if backup_path else BACKUP_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"Backup unlesbar: {exc}"
    uuid = data.get("uuid") or data.get("connection")
    if not uuid:
        return False, "Backup ohne Verbindungs-UUID."
    method = data.get("ipv4.method") or "auto"
    if method in ("auto", "dhcp"):
        ok, msg = _nm_mod(
            uuid,
            "ipv4.method",
            "auto",
            "ipv4.addresses",
            "",
            "ipv4.gateway",
            "",
            "ipv4.dns",
            "",
            "ipv4.ignore-auto-dns",
            "no",
        )
    else:
        addrs = data.get("ipv4.addresses") or ""
        gw = data.get("ipv4.gateway") or ""
        dns = data.get("ipv4.dns") or ""
        ok, msg = _nm_mod(
            uuid,
            "ipv4.method",
            "manual",
            "ipv4.addresses",
            addrs,
            "ipv4.gateway",
            gw,
            "ipv4.dns",
            dns,
            "ipv4.ignore-auto-dns",
            "yes" if dns else "no",
        )
    if not ok:
        return False, msg
    ok, msg = _nm_up(uuid)
    return (True, "Netzwerk aus Backup wiederhergestellt.") if ok else (False, msg)


def rollback_if_unconfirmed() -> tuple[bool, str]:
    """Vom Timer/Skript aufgerufen."""
    if CONFIRM_PATH.is_file():
        try:
            PENDING_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        return True, "Bereits bestätigt – nichts zu tun."
    if not PENDING_PATH.is_file():
        return True, "Kein Pending – nichts zu tun."
    ok, msg = restore_from_backup()
    try:
        PENDING_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    return ok, msg
