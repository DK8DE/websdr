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
import time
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

# Fallback-Access-Point (Hotspot ohne Uplink)
# Pi 5 / brcmfmac: NetworkManager-SoftAP oft ohne sichtbaren Beacon (P2P-Konflikt).
# Deshalb hostapd + dnsmasq; NM-Profil nur noch Fallback/Altlast.
FALLBACK_AP_CONN = "websdr-fallback-ap"
FALLBACK_AP_SSID = "WebSDR"
FALLBACK_AP_PASSWORD = "hamradio"
FALLBACK_AP_ADDRESS = "192.168.4.1/24"
FALLBACK_AP_IP = FALLBACK_AP_ADDRESS.split("/")[0]
FALLBACK_AP_GRACE_S = 20
# Nach AP-Start mindestens so lange anlassen (Config am Handy), auch wenn LAN dazukommt
FALLBACK_AP_HOLD_S = 300
# Ohne gesetztes WLAN-Land (country 00) sendet der Pi oft keinen sichtbaren Beacon
FALLBACK_AP_COUNTRY = "DE"
FALLBACK_AP_CHANNEL = 6
FALLBACK_AP_DIR = RUN_DIR / "fallback-ap"
FALLBACK_HOSTAPD_CONF = FALLBACK_AP_DIR / "hostapd.conf"
FALLBACK_DNSMASQ_CONF = FALLBACK_AP_DIR / "dnsmasq.conf"
FALLBACK_HOSTAPD_PID = FALLBACK_AP_DIR / "hostapd.pid"
FALLBACK_DNSMASQ_PID = FALLBACK_AP_DIR / "dnsmasq.pid"
FALLBACK_HOSTAPD_LOG = FALLBACK_AP_DIR / "hostapd.log"
FALLBACK_AP_STARTED_AT = FALLBACK_AP_DIR / "started_at"

# LAN-DHCP-Rettungs-IP (zusätzlich zu DHCP): direkter Ethernet-Zugang ohne Router-DHCP
FALLBACK_LAN_IP = "192.168.4.2"
FALLBACK_LAN_ADDRESS = f"{FALLBACK_LAN_IP}/24"
FALLBACK_LAN_CONN = "websdr-lan-fallback"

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


def _split_nmcli_terse(line: str) -> list[str]:
    """nmcli -t: Felder mit ':' getrennt, ':' in Werten als '\\:'."""
    parts: list[str] = []
    buf: list[str] = []
    esc = False
    for ch in line:
        if esc:
            buf.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _device_ipv4_all(device: str) -> list[tuple[str, str]]:
    """Alle Laufzeit-IPv4 (ip, prefix) eines Geräts."""
    code, out, _ = _run(["ip", "-4", "-o", "addr", "show", "dev", device])
    found: list[tuple[str, str]] = []
    if code != 0:
        return found
    for line in out.splitlines():
        # 2: eth0    inet 192.168.1.10/24 …
        parts = line.split()
        for i, tok in enumerate(parts):
            if tok == "inet" and i + 1 < len(parts) and "/" in parts[i + 1]:
                ip, pref = parts[i + 1].split("/", 1)
                if IPV4_RE.match(ip):
                    found.append((ip, pref))
                break
    return found


def _device_ipv4(device: str) -> tuple[str, str]:
    """Erste Laufzeit-IPv4 (bevorzugt nicht die Fallback-LAN-IP)."""
    addrs = _device_ipv4_all(device)
    for ip, pref in addrs:
        if ip != FALLBACK_LAN_IP:
            return ip, pref
    if addrs:
        return addrs[0]
    return "", ""


def list_devices() -> list[dict[str, Any]]:
    code, out, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
    rows: list[dict[str, Any]] = []
    if code != 0:
        return rows
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 4:
            continue
        dev, typ, state, conn = parts[0], parts[1], parts[2], parts[3]
        if typ in ("loopback", "bridge") or dev == "lo":
            continue
        if typ not in ("ethernet", "wifi") and "wireless" not in typ:
            continue
        conn = conn if conn not in ("", "--") else ""
        ipv4, prefix = _device_ipv4(dev)
        is_dhcp = True
        ip_mode = "—"
        if conn:
            snap = connection_snapshot(conn)
            method = (snap.get("ipv4.method") or "auto").lower()
            is_dhcp = method in ("auto", "dhcp")
            ip_mode = "dhcp" if is_dhcp else "static"
        rows.append(
            {
                "device": dev,
                "type": typ,
                "state": state,
                "connection": conn,
                "is_wifi": typ == "wifi" or "wireless" in typ,
                "ipv4": ipv4,
                "prefix": prefix,
                "is_dhcp": is_dhcp,
                "ip_mode": ip_mode,
            }
        )
    return rows


def wifi_devices() -> list[dict[str, str]]:
    return [d for d in list_devices() if d.get("is_wifi")]


def wifi_status() -> dict[str, Any]:
    """Hardware-/Radio-Status und aktives WLAN-Gerät."""
    code, out, _ = _run(["nmcli", "-t", "-f", "WIFI-HW,WIFI", "radio"])
    hw, radio = "unknown", "unknown"
    if code == 0 and out:
        # eine Zeile: WIFI-HW:WIFI  oder zwei Werte
        parts = _split_nmcli_terse(out.splitlines()[0])
        if len(parts) >= 2:
            hw, radio = parts[0].strip().lower(), parts[1].strip().lower()
        elif len(parts) == 1:
            radio = parts[0].strip().lower()
    # Fallback nmcli radio wifi
    if radio in ("", "unknown"):
        _c, o2, _ = _run(["nmcli", "radio", "wifi"])
        if _c == 0:
            radio = (o2 or "").strip().lower() or radio
    devs = wifi_devices()
    active = next((d for d in devs if "connected" in (d.get("state") or "")), None)
    return {
        "hw": hw,  # enabled | missing | …
        "radio": radio,  # enabled | disabled
        "available": hw not in ("missing", "unavailable") and bool(devs),
        "devices": devs,
        "device": (active or (devs[0] if devs else {})).get("device") or "",
        "connection": (active or {}).get("connection") or "",
        "state": (active or (devs[0] if devs else {})).get("state") or "",
    }


def wifi_radio_on() -> tuple[bool, str]:
    code, _out, err = _run(["nmcli", "radio", "wifi", "on"], sudo=True)
    if code != 0:
        return False, err or "WLAN-Radio konnte nicht eingeschaltet werden"
    return True, "WLAN-Radio eingeschaltet"


def wifi_scan(device: str = "") -> tuple[bool, str, list[dict[str, Any]]]:
    """
    Netze suchen. Liefert (ok, msg, rows) mit ssid/signal/bars/security/in_use.
    """
    st = wifi_status()
    if st["hw"] in ("missing", "unavailable"):
        return False, "Kein WLAN-Adapter erkannt (WIFI-HW fehlt).", []
    if st["radio"] == "disabled":
        ok_r, msg_r = wifi_radio_on()
        if not ok_r:
            return False, msg_r, []
        st = wifi_status()
    if not st["devices"]:
        return False, "Kein WLAN-Gerät (wlan0/…) vorhanden – Treiber/Stick prüfen.", []

    ifname = (device or st.get("device") or "").strip()
    rescan = ["nmcli", "device", "wifi", "rescan"]
    if ifname:
        rescan += ["ifname", ifname]
    # Rescan oft root; Fehler nicht fatal (Cache reicht manchmal)
    _run(rescan, sudo=True, timeout=30)

    cmd = [
        "nmcli",
        "-t",
        "-f",
        "IN-USE,SSID,SIGNAL,BARS,SECURITY",
        "device",
        "wifi",
        "list",
    ]
    if ifname:
        cmd += ["ifname", ifname]
    code, out, err = _run(cmd, timeout=45)
    if code != 0:
        return False, err or "WLAN-Scan fehlgeschlagen", []

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 5:
            continue
        in_use, ssid, signal_s, bars, security = (
            parts[0].strip(),
            parts[1].strip(),
            parts[2].strip(),
            parts[3].strip(),
            parts[4].strip(),
        )
        if not ssid or ssid == "--":
            continue
        # Gleiche SSID: stärkstes Signal behalten
        try:
            signal = max(0, min(100, int(signal_s)))
        except ValueError:
            signal = 0
        key = ssid.casefold()
        row = {
            "ssid": ssid,
            "signal": signal,
            "bars": bars or "",
            "security": security if security not in ("", "--") else "offen",
            "in_use": in_use == "*",
            "quality": (
                "excellent"
                if signal >= 80
                else "good"
                if signal >= 55
                else "fair"
                if signal >= 30
                else "weak"
            ),
        }
        prev = next((r for r in rows if r["ssid"].casefold() == key), None)
        if prev is None:
            rows.append(row)
            seen.add(key)
        elif signal > int(prev["signal"]):
            rows[rows.index(prev)] = row
    rows.sort(key=lambda r: (-int(r["in_use"]), -int(r["signal"]), r["ssid"].lower()))
    return True, f"{len(rows)} Netz(e)", rows


def wifi_connect(
    ssid: str,
    password: str = "",
    *,
    device: str = "",
    hidden: bool = False,
) -> tuple[bool, str]:
    """Mit SSID verbinden (legt NM-Verbindung an / aktualisiert)."""
    ssid = (ssid or "").strip()
    if not ssid:
        return False, "SSID fehlt."
    if len(ssid) > 32:
        return False, "SSID zu lang (max. 32 Zeichen)."
    st = wifi_status()
    if st["hw"] in ("missing", "unavailable"):
        return False, "Kein WLAN-Adapter erkannt."
    if st["radio"] == "disabled":
        ok, msg = wifi_radio_on()
        if not ok:
            return False, msg
    ifname = (device or st.get("device") or "").strip()
    if not ifname:
        # nochmal Geräte lesen
        devs = wifi_devices()
        ifname = devs[0]["device"] if devs else ""
    if not ifname:
        return False, "Kein WLAN-Gerät zum Verbinden."

    cmd = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        cmd += ["password", password]
    if ifname:
        cmd += ["ifname", ifname]
    if hidden:
        cmd += ["hidden", "yes"]
    code, out, err = _run(cmd, sudo=True, timeout=90)
    if code != 0:
        return False, err or out or "WLAN-Verbindung fehlgeschlagen"

    # Autoconnect: nach Reboot / Funkloch automatisch wieder verbinden
    conn_name = ""
    st2 = wifi_status()
    conn_name = (st2.get("connection") or "").strip() or ssid
    _run(
        [
            "nmcli",
            "connection",
            "modify",
            conn_name,
            "connection.autoconnect",
            "yes",
            "connection.interface-name",
            ifname,
        ],
        sudo=True,
    )
    ensure_wifi_autoconnect()
    # Client-WLAN hat Vorrang vor Fallback-AP
    fallback_ap_down()
    return True, out or f"Verbunden mit „{ssid}“ (Autoconnect an)."


def wifi_disconnect(device: str = "") -> tuple[bool, str]:
    """WLAN-Gerät trennen (Zugangsdaten bleiben gespeichert)."""
    st = wifi_status()
    ifname = (device or st.get("device") or "").strip()
    if not ifname:
        # Fallback: erstes WLAN-Gerät
        devs = wifi_devices()
        ifname = (devs[0].get("device") if devs else "") or ""
    if not ifname:
        return False, "Kein WLAN-Gerät."
    code, out, err = _run(["nmcli", "device", "disconnect", ifname], sudo=True, timeout=45)
    if code != 0:
        return False, err or out or "Trennen fehlgeschlagen"
    return True, f"{ifname} getrennt."


def _wifi_active_ids() -> tuple[str, str, str]:
    """(name, uuid, device) der aktiven WLAN-Verbindung, sonst leer."""
    code, out, _ = _run(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE", "connection", "show", "--active"]
    )
    if code != 0:
        st = wifi_status()
        return (st.get("connection") or "", "", st.get("device") or "")
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        name, uuid, typ = parts[0], parts[1], parts[2]
        device = parts[3] if len(parts) > 3 else ""
        if typ not in ("802-11-wireless", "wifi", "wireless"):
            continue
        return name, uuid, device if device not in ("", "--") else ""
    st = wifi_status()
    return (st.get("connection") or "", "", st.get("device") or "")


def _wifi_conn_ssid(uuid_or_name: str) -> str:
    code, out, _ = _run(
        ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", uuid_or_name]
    )
    return (out or "").strip() if code == 0 else ""


def wifi_forget(name_or_uuid: str) -> tuple[bool, str]:
    """Gespeicherte WLAN-Verbindung löschen; bei aktiver Verbindung zuerst trennen."""
    key = (name_or_uuid or "").strip()
    if not key:
        return False, "Keine Verbindung angegeben."

    rows = wifi_saved_connections()
    match = next((r for r in rows if r["uuid"] == key or r["name"] == key), None)
    uuid = (match or {}).get("uuid") or key
    name = (match or {}).get("name") or key
    ssid = _wifi_conn_ssid(uuid) or name

    active_name, active_uuid, active_dev = _wifi_active_ids()
    in_use = bool(
        (active_uuid and active_uuid == uuid)
        or (active_name and active_name == name)
        or (match and match.get("active"))
        or (match and match.get("device"))
    )
    if in_use:
        wifi_disconnect(active_dev or (match or {}).get("device") or "")

    # Primär per UUID löschen
    code, out, err = _run(["nmcli", "connection", "delete", uuid], sudo=True, timeout=45)
    if code != 0:
        # Fallback: Name
        code2, out2, err2 = _run(
            ["nmcli", "connection", "delete", name], sudo=True, timeout=45
        )
        if code2 != 0:
            return False, err or err2 or out or out2 or "Vergessen fehlgeschlagen"

    # Doppelte Profile mit gleichem Namen/SSID mitlöschen
    for r in wifi_saved_connections():
        same = r["uuid"] == uuid or r["name"] == name
        if not same and ssid:
            same = (_wifi_conn_ssid(r["uuid"]) or "") == ssid
        if same:
            _run(["nmcli", "connection", "delete", r["uuid"]], sudo=True, timeout=45)

    # Verifizieren
    left = [
        r
        for r in wifi_saved_connections()
        if r["uuid"] == uuid or r["name"] == name or (_wifi_conn_ssid(r["uuid"]) or "") == ssid
    ]
    if left:
        return False, f"„{ssid}“ konnte nicht vollständig entfernt werden."
    return True, f"„{ssid}“ vergessen" + (" und getrennt." if in_use else ".")


def _wifi_conn_mode(uuid_or_name: str) -> str:
    code, out, _ = _run(
        ["nmcli", "-g", "802-11-wireless.mode", "connection", "show", uuid_or_name]
    )
    return (out or "").strip().lower() if code == 0 else ""


def wifi_saved_connections() -> list[dict[str, Any]]:
    """Gespeicherte WLAN-Client-Profile (für Vergessen-Liste; ohne Fallback-AP)."""
    code, out, _ = _run(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE,AUTOCONNECT,DEVICE", "connection", "show"]
    )
    rows: list[dict[str, Any]] = []
    if code != 0:
        return rows
    active_name, active_uuid, _active_dev = _wifi_active_ids()
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 4:
            continue
        name, uuid, typ, autoconnect = parts[0], parts[1], parts[2], parts[3]
        device = parts[4] if len(parts) > 4 else ""
        if typ not in ("802-11-wireless", "wifi", "wireless"):
            continue
        if name == FALLBACK_AP_CONN or _wifi_conn_mode(uuid) == "ap":
            continue
        device = device if device not in ("", "--") else ""
        active = bool(device) or name == active_name or (
            bool(active_uuid) and uuid == active_uuid
        )
        rows.append(
            {
                "name": name,
                "uuid": uuid,
                "autoconnect": autoconnect.lower() in ("yes", "true", "1"),
                "device": device,
                "active": active,
            }
        )
    rows.sort(key=lambda r: (not r["active"], r["name"].lower()))
    return rows


def ensure_wifi_autoconnect() -> tuple[bool, str]:
    """
    Alle gespeicherten WLAN-Profile auf Autoconnect=yes setzen
    und Radio einschalten – damit bekannte Netze von allein kommen.
    """
    if not nm_available():
        return False, "NetworkManager nicht aktiv."
    st = wifi_status()
    if st["hw"] in ("missing", "unavailable"):
        return False, "Kein WLAN-Adapter."
    if st["radio"] == "disabled":
        wifi_radio_on()
    n = 0
    for row in wifi_saved_connections():
        if row.get("autoconnect"):
            continue
        code, _o, err = _run(
            ["nmcli", "connection", "modify", row["uuid"], "connection.autoconnect", "yes"],
            sudo=True,
        )
        if code == 0:
            n += 1
        elif err:
            return False, err
    return True, f"Autoconnect geprüft ({n} aktualisiert)." if n else "Autoconnect bereits aktiv."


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


def _device_has_carrier(device: str) -> bool:
    path = Path(f"/sys/class/net/{device}/carrier")
    try:
        return path.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def ensure_device_connection(device: str) -> tuple[bool, str, str]:
    """
    NM-Profil für Gerät sicherstellen.
    Rückgabe: (ok, uuid_or_name, meldung).
    """
    device = (device or "").strip()
    if not device:
        return False, "", "Gerät fehlt."
    detail = device_detail(device)
    uuid = (detail.get("uuid") or detail.get("connection") or "").strip()
    if uuid:
        return True, uuid, detail.get("connection") or uuid

    devices = {d["device"]: d for d in list_devices()}
    info = devices.get(device) or {}
    if info.get("is_wifi"):
        return False, "", "Keine WLAN-Verbindung – zuerst mit einem Netz verbinden."

    conn_name = f"websdr-{device}"
    code, out, err = _run(
        [
            "nmcli",
            "connection",
            "add",
            "type",
            "ethernet",
            "ifname",
            device,
            "con-name",
            conn_name,
            "connection.autoconnect",
            "yes",
        ],
        sudo=True,
        timeout=45,
    )
    if code != 0:
        return False, "", err or out or f"Ethernet-Profil für {device} konnte nicht angelegt werden."
    # DHCP; Rettungs-IP 192.168.4.2 setzt der Watchdog nur bei Bedarf
    _nm_mod(
        conn_name,
        "ipv4.method",
        "auto",
    )
    detail2 = device_detail(device)
    uuid2 = (detail2.get("uuid") or detail2.get("connection") or conn_name).strip()
    return True, uuid2, conn_name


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
    device = (device or "").strip()
    ok_c, uuid, conn = ensure_device_connection(device)
    if not ok_c or not uuid:
        return False, conn or f"Keine NetworkManager-Verbindung für {device}."
    detail = device_detail(device)
    if not detail.get("connection"):
        detail["connection"] = conn
        detail["uuid"] = uuid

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
        # DHCP; Rettungs-IP 192.168.4.2 nur bei Bedarf (Watchdog), nicht dauerhaft neben echter IP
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
        # Feste LAN-IP → Fallback-AP aus (auch ohne Link)
        if not (detail.get("type") == "wifi" or "wireless" in (detail.get("type") or "")):
            fallback_ap_down()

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
        if method == "manual" and not _device_has_carrier(device):
            return (
                True,
                f"Feste IP gespeichert (ohne Link – gilt ab Kabel). "
                f"Bitte in {ROLLBACK_SECONDS}s bestätigen, sonst Rollback.",
            )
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


HOSTNAME_SCRIPT = Path(__file__).resolve().parent / "hostname_cfg.sh"
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")


def get_hostname() -> str:
    """Aktueller Static-Hostname (Netzwerkname)."""
    code, out, _ = _run(["hostnamectl", "--static"])
    if code == 0 and out:
        return out.strip()
    code, out, _ = _run(["hostname"])
    return (out or "").strip() or "localhost"


def set_hostname(name: str) -> tuple[bool, str]:
    """Hostname setzen (hostnamectl + /etc/hosts via hostname_cfg.sh)."""
    name = (name or "").strip()
    if not name:
        return False, "Hostname fehlt."
    if len(name) > 63 or not HOSTNAME_RE.match(name):
        return False, (
            "Ungültiger Hostname (1–63 Zeichen, nur Buchstaben/Ziffern/Bindestrich, "
            "nicht am Anfang/Ende)."
        )
    if not HOSTNAME_SCRIPT.is_file():
        return False, f"Skript fehlt: {HOSTNAME_SCRIPT}"
    code, out, err = _run(
        ["bash", str(HOSTNAME_SCRIPT), name],
        sudo=True,
        timeout=30,
    )
    if code != 0:
        return False, (err or out or "hostnamectl fehlgeschlagen").strip()
    return True, out or f"Hostname: {name.lower()}"


def _uptime_s() -> float:
    try:
        return float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return 9999.0


def fallback_ap_cfg(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Defaults + Config-Block network.fallback_ap."""
    block: dict[str, Any] = {}
    if isinstance(raw, dict):
        net = raw.get("network") or {}
        if isinstance(net, dict):
            block = dict(net.get("fallback_ap") or {})
    enabled = block.get("enabled")
    if enabled is None:
        enabled = True
    ssid = str(block.get("ssid") or FALLBACK_AP_SSID).strip() or FALLBACK_AP_SSID
    password = str(block.get("password") or FALLBACK_AP_PASSWORD)
    if len(password) < 8:
        password = FALLBACK_AP_PASSWORD
    return {
        "enabled": bool(enabled),
        "ssid": ssid[:32],
        "password": password[:63],
    }


def lan_has_carrier() -> bool:
    """True wenn irgendein Ethernet-Kabel Link hat (auch ohne DHCP-IP)."""
    for d in list_devices():
        if d.get("is_wifi"):
            continue
        if (d.get("type") or "") != "ethernet":
            continue
        dev = str(d.get("device") or "")
        if dev and _device_has_carrier(dev):
            return True
    # list_devices kann unmanaged überspringen – sysfs zusätzlich
    try:
        for path in Path("/sys/class/net").iterdir():
            name = path.name
            if name.startswith("eth") or name.startswith("en"):
                if _device_has_carrier(name):
                    return True
    except OSError:
        pass
    return False


def lan_has_runtime_ipv4(*, ignore_fallback: bool = True) -> bool:
    """True wenn Ethernet Link+nutzbare IPv4 hat (optional ohne 192.168.4.2)."""
    for d in list_devices():
        if d.get("is_wifi"):
            continue
        if (d.get("type") or "") != "ethernet":
            continue
        dev = str(d.get("device") or "")
        if not dev or not _device_has_carrier(dev):
            continue
        state = (d.get("state") or "").lower()
        if "unavailable" in state or state in ("disconnected", "unmanaged"):
            continue
        for ip, _pref in _device_ipv4_all(dev):
            if ignore_fallback and ip == FALLBACK_LAN_IP:
                continue
            return True
    return False


def lan_has_static_profile() -> bool:
    """Ethernet-NM-Profil mit fester IPv4 (auch ohne Link/ohne aktive Device-Zuordnung)."""
    code, out, _ = _run(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE", "connection", "show"]
    )
    if code != 0:
        return False
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        name, uuid, typ = parts[0], parts[1], parts[2]
        if typ not in ("802-3-ethernet", "ethernet"):
            continue
        if name == FALLBACK_LAN_CONN:
            continue
        snap = connection_snapshot(uuid or name)
        method = (snap.get("ipv4.method") or "").lower()
        addrs = (snap.get("ipv4.addresses") or "").strip()
        if method == "manual" and addrs and addrs != "--":
            # Nur-Fallback-Adresse zählt nicht als „echte“ feste LAN-Konfiguration
            first = addrs.split(",")[0].strip().split("/")[0]
            if first == FALLBACK_LAN_IP and FALLBACK_LAN_ADDRESS in addrs.replace(" ", ""):
                others = [
                    a.strip()
                    for a in addrs.split(",")
                    if a.strip() and not a.strip().startswith(FALLBACK_LAN_IP)
                ]
                if not others:
                    continue
            return True
    return False


def _parse_nm_addresses(raw: str) -> list[str]:
    out: list[str] = []
    for part in (raw or "").replace(";", ",").split(","):
        a = part.strip()
        if a and a != "--":
            out.append(a)
    return out


def _ethernet_dhcp_connections() -> list[tuple[str, str]]:
    """[(name_or_uuid, ifname)] für Ethernet-Profile mit ipv4.method=auto."""
    code, out, _ = _run(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE", "connection", "show"]
    )
    found: list[tuple[str, str]] = []
    if code != 0:
        return found
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        name, uuid, typ = parts[0], parts[1], parts[2]
        if typ not in ("802-3-ethernet", "ethernet"):
            continue
        if name in (FALLBACK_LAN_CONN, FALLBACK_AP_CONN):
            continue
        key = uuid or name
        snap = connection_snapshot(key)
        method = (snap.get("ipv4.method") or "").lower()
        if method not in ("auto", "dhcp"):
            continue
        ifname = (snap.get("connection.interface-name") or "").strip()
        found.append((key, ifname))
    return found


def _eth_runtime_needs_lan_fallback(device: str) -> bool:
    """True: Link da, aber keine echte IPv4 (nur dann Rettungs-IP sinnvoll)."""
    if not device or not _device_has_carrier(device):
        return False
    for ip, _pref in _device_ipv4_all(device):
        if ip != FALLBACK_LAN_IP:
            return False
    return True


def _strip_fallback_lan_from_addrs(addrs: list[str]) -> list[str]:
    return [a for a in addrs if a.split("/")[0] != FALLBACK_LAN_IP]


def clear_lan_dhcp_fallback_address(*, reactivate: bool = True) -> tuple[bool, str]:
    """Rettungs-IP aus allen DHCP-Ethernet-Profilen entfernen (für AP-/Uplink-Klarheit)."""
    if not nm_available():
        return False, "NetworkManager nicht aktiv."
    conns = _ethernet_dhcp_connections()
    if not conns:
        return True, "kein Ethernet-DHCP-Profil"
    changed = 0
    notes: list[str] = []
    for key, ifname in conns:
        snap = connection_snapshot(key)
        addrs = _parse_nm_addresses(snap.get("ipv4.addresses") or "")
        cleaned = _strip_fallback_lan_from_addrs(addrs)
        if cleaned == addrs:
            continue
        ok, msg = _nm_mod(key, "ipv4.addresses", ",".join(cleaned) if cleaned else "")
        if not ok:
            notes.append(f"{key}: {msg}")
            continue
        changed += 1
        # Ohne Carrier kein connection up (hängt sonst ~45s im DHCP und stört den AP)
        if reactivate and ifname and _device_has_carrier(ifname):
            _run(["nmcli", "connection", "up", key], sudo=True, timeout=45)
        if ifname:
            _run(
                ["ip", "addr", "del", FALLBACK_LAN_ADDRESS, "dev", ifname],
                sudo=True,
                timeout=15,
            )
        notes.append(ifname or key)
    if changed:
        return True, f"LAN-Fallback {FALLBACK_LAN_IP} entfernt ({', '.join(notes)})"
    if notes:
        return False, "; ".join(notes)
    return True, f"LAN-Fallback {FALLBACK_LAN_IP} nicht gesetzt"


def ensure_lan_dhcp_fallback_address() -> tuple[bool, str]:
    """
    Rettungs-IP 192.168.4.2/24 nur wenn Ethernet-Link ohne echte IPv4.
    Sobald DHCP/static eine normale IP liefert: 4.2 wieder entfernen
    (sonst zwei IPs auf dem Display und Subnetz-Konflikt mit dem AP 4.1).
    """
    if not nm_available():
        return False, "NetworkManager nicht aktiv."
    conns = _ethernet_dhcp_connections()
    if not conns:
        for d in list_devices():
            if d.get("is_wifi") or (d.get("type") or "") != "ethernet":
                continue
            ok_c, uuid, _msg = ensure_device_connection(d["device"])
            if ok_c and uuid:
                _nm_mod(uuid, "ipv4.method", "auto")
                conns.append((uuid, d["device"]))
    if not conns:
        return True, "kein Ethernet-DHCP-Profil"

    changed_add = 0
    changed_del = 0
    notes: list[str] = []
    for key, ifname in conns:
        snap = connection_snapshot(key)
        addrs = _parse_nm_addresses(snap.get("ipv4.addresses") or "")
        has_fb = any(a.split("/")[0] == FALLBACK_LAN_IP for a in addrs)
        need = _eth_runtime_needs_lan_fallback(ifname) if ifname else False
        # Ohne Interface-Bindung: anhand aktiver Ethernet-Geräte entscheiden
        if not ifname:
            need = any(
                _eth_runtime_needs_lan_fallback(str(d.get("device") or ""))
                for d in list_devices()
                if not d.get("is_wifi") and (d.get("type") or "") == "ethernet"
            )

        if need and not has_fb:
            new_addrs = [*_strip_fallback_lan_from_addrs(addrs), FALLBACK_LAN_ADDRESS]
            ok, msg = _nm_mod(key, "ipv4.addresses", ",".join(new_addrs))
            if not ok:
                notes.append(f"{key}: {msg}")
                continue
            changed_add += 1
            if ifname and _device_has_carrier(ifname):
                _run(["nmcli", "connection", "up", key], sudo=True, timeout=45)
            notes.append(f"+{ifname or key}")
        elif not need and has_fb:
            cleaned = _strip_fallback_lan_from_addrs(addrs)
            ok, msg = _nm_mod(key, "ipv4.addresses", ",".join(cleaned) if cleaned else "")
            if not ok:
                notes.append(f"{key}: {msg}")
                continue
            changed_del += 1
            if ifname and _device_has_carrier(ifname):
                _run(["nmcli", "connection", "up", key], sudo=True, timeout=45)
            if ifname:
                _run(
                    ["ip", "addr", "del", FALLBACK_LAN_ADDRESS, "dev", ifname],
                    sudo=True,
                    timeout=15,
                )
            notes.append(f"-{ifname or key}")

    if changed_add or changed_del:
        parts = []
        if changed_add:
            parts.append(f"gesetzt×{changed_add}")
        if changed_del:
            parts.append(f"entfernt×{changed_del}")
        return True, f"LAN-Fallback {FALLBACK_LAN_IP} {'/'.join(parts)} ({', '.join(notes)})"
    if notes:
        return False, "; ".join(notes)
    return True, f"LAN-Fallback {FALLBACK_LAN_IP} ok"


def sync_lan_dhcp_fallback() -> tuple[bool, str]:
    """Watchdog/Install: Rettungs-IP nur ohne echte LAN-IP halten."""
    return ensure_lan_dhcp_fallback_address()


def wifi_client_configured() -> bool:
    """Gespeicherte Client-WLAN-Profile und/oder aktive Client-Verbindung."""
    if wifi_saved_connections():
        return True
    return wifi_client_connected()


def wifi_client_connected() -> bool:
    """True nur wenn Client-WLAN wirklich verbunden (nicht nur Profil gespeichert)."""
    st = wifi_status()
    state = (st.get("state") or "").lower()
    conn = (st.get("connection") or "").strip()
    if not conn or conn == FALLBACK_AP_CONN:
        return False
    if _wifi_conn_mode(conn) == "ap":
        return False
    # nmcli: connected / connected (externally) – nicht connecting/disconnected
    if state.startswith("connected") and "disconnect" not in state:
        return True
    return False


def _ap_hold_remaining_s() -> float:
    """Sekunden bis HOLD abläuft (0 = abgelaufen / kein Start vermerkt)."""
    try:
        started = float(FALLBACK_AP_STARTED_AT.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0.0
    left = FALLBACK_AP_HOLD_S - (time.time() - started)
    return max(0.0, left)


def _mark_ap_started() -> None:
    FALLBACK_AP_DIR.mkdir(parents=True, exist_ok=True)
    FALLBACK_AP_STARTED_AT.write_text(f"{time.time():.3f}\n", encoding="utf-8")


def _clear_ap_started() -> None:
    try:
        FALLBACK_AP_STARTED_AT.unlink(missing_ok=True)
    except OSError:
        pass


def should_run_fallback_ap(raw: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """
    Fallback-AP starten wenn kein Uplink:
    - Ethernet-Kabel (Carrier) blockiert den Start schon ohne DHCP
    - WLAN nur wenn Client wirklich verbunden
    """
    cfg = fallback_ap_cfg(raw)
    if not cfg["enabled"]:
        return False, "deaktiviert"
    if not nm_available():
        return False, "NetworkManager inaktiv"
    st = wifi_status()
    if st["hw"] in ("missing", "unavailable") or not st.get("devices"):
        return False, "kein WLAN"
    if _uptime_s() < FALLBACK_AP_GRACE_S:
        return False, "boot-grace"
    if wifi_client_connected():
        return False, "wlan-verbunden"
    # Kabel steckt → kein AP-Start (sonst Start vor DHCP, 20s später wieder aus)
    if lan_has_carrier():
        return False, "lan-link"
    if lan_has_runtime_ipv4():
        return False, "lan-ip"
    if lan_has_static_profile():
        return False, "lan-static"
    return True, "ok"


def should_keep_fallback_ap(raw: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """Laufenden AP weiterlaufen lassen? (Clients oder Hold-Fenster)."""
    want, reason = should_run_fallback_ap(raw)
    if want:
        return True, reason
    stations = fallback_ap_station_count()
    if stations > 0:
        return True, f"clients:{stations}"
    hold = _ap_hold_remaining_s()
    if hold > 0:
        return True, f"hold:{int(hold)}s"
    return False, reason


def _pidfile_alive(path: Path) -> bool:
    try:
        pid = int(path.read_text(encoding="utf-8").strip().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return False
    if pid <= 1:
        return False
    code, _, _ = _run(["kill", "-0", str(pid)], sudo=True, timeout=5)
    return code == 0


def _wifi_ifname() -> str:
    st = wifi_status()
    ifname = (st.get("device") or "").strip()
    if ifname:
        return ifname
    devs = wifi_devices()
    if devs:
        return str(devs[0].get("device") or "wlan0")
    return "wlan0"


def _iw_dev_info(ifname: str) -> str:
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        code, out, _ = _run([iw, "dev", ifname, "info"], timeout=10)
        if code == 0:
            return out
    return ""


def _ap_beacon_ok(info: str, ssid: str) -> bool:
    if not re.search(r"(?i)type\s+AP\b", info):
        return False
    if ssid and not re.search(rf"(?im)^\s*ssid\s+{re.escape(ssid)}\s*$", info):
        return False
    m = re.search(r"(?i)channel\s+(\d+)\s+\((\d+)\s*MHz\)", info)
    if not m:
        return False
    return 2400 <= int(m.group(2)) <= 2500


def _hostapd_available() -> bool:
    for p in ("/usr/sbin/hostapd", "/sbin/hostapd", "hostapd"):
        code, out, _ = _run(["bash", "-c", f"command -v {p}"], timeout=5)
        if code == 0 and (out or p).strip():
            return True
    return Path("/usr/sbin/hostapd").is_file()


def _stop_pidfile(path: Path, name: str) -> None:
    if not path.is_file():
        return
    try:
        pid = int(path.read_text(encoding="utf-8").strip().splitlines()[0])
    except (OSError, ValueError, IndexError):
        pid = 0
    if pid > 1:
        _run(["kill", str(pid)], sudo=True, timeout=5)
        time.sleep(0.3)
        _run(["kill", "-9", str(pid)], sudo=True, timeout=5)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        _run(["rm", "-f", str(path)], sudo=True, timeout=5)
    _ = name


def _disable_wifi_p2p(ifname: str) -> None:
    """P2P-Device beendet sonst oft den sichtbaren AP-Beacon (Pi 5: #channels<=1 mit AP)."""
    for dev in (f"p2p-dev-{ifname}", "p2p-dev-wlan0"):
        _run(["nmcli", "device", "disconnect", dev], sudo=True, timeout=15)
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        _run([iw, "dev", f"p2p-dev-{ifname}", "del"], sudo=True, timeout=10)
        break


def fallback_ap_active() -> bool:
    # Nur laufender hostapd oder aktives NM-Profil – nicht allein iw-Restzustand
    if _pidfile_alive(FALLBACK_HOSTAPD_PID):
        return True
    code, out, _ = _run(
        ["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"]
    )
    if code != 0:
        return False
    for line in out.splitlines():
        parts = _split_nmcli_terse(line)
        if parts and parts[0] == FALLBACK_AP_CONN:
            return True
    return False


def fallback_ap_station_count() -> int:
    """Anzahl assoziierter WLAN-Clients am Fallback-AP (0 wenn aus/unbekannt)."""
    if not fallback_ap_active():
        return 0
    ifname = _wifi_ifname()
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        code, out, _ = _run([iw, "dev", ifname, "station", "dump"], timeout=10)
        if code != 0:
            continue
        return sum(1 for line in out.splitlines() if line.startswith("Station "))
    return 0


def fallback_ap_status(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cfg = fallback_ap_cfg(raw)
    want, reason = should_run_fallback_ap(raw)
    st = wifi_status()
    active = fallback_ap_active()
    stations = fallback_ap_station_count() if active else 0
    return {
        "enabled": cfg["enabled"],
        "ssid": cfg["ssid"],
        "password_set": bool(cfg["password"]),
        "address": FALLBACK_AP_ADDRESS.split("/")[0],
        "cidr": FALLBACK_AP_ADDRESS,
        "dhcp": True,
        "active": active,
        "should_run": want,
        "reason": reason,
        "stations": stations,
        "wifi_available": bool(st.get("available")),
        "wifi_hw": st.get("hw") or "",
        "grace_s": FALLBACK_AP_GRACE_S,
        "url": f"http://{FALLBACK_AP_ADDRESS.split('/')[0]}:8088/",
    }


def _fallback_ap_exists() -> bool:
    code, _out, _ = _run(["nmcli", "-g", "connection.id", "connection", "show", FALLBACK_AP_CONN])
    return code == 0


def _wifi_reg_country() -> str:
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        code, out, _ = _run([iw, "reg", "get"], timeout=10)
        if code != 0:
            continue
        m = re.search(r"(?m)^country\s+([A-Z0-9]+):", out)
        if m:
            return m.group(1).upper()
    return ""


def ensure_wifi_country(country: str = FALLBACK_AP_COUNTRY) -> tuple[bool, str]:
    """
    Regulatory Domain setzen – ohne Land (00) oft kein sichtbarer AP-Beacon am Pi.
    """
    cc = (country or FALLBACK_AP_COUNTRY).strip().upper()[:2] or FALLBACK_AP_COUNTRY
    cur = _wifi_reg_country()
    if cur == cc:
        return True, f"reg {cc}"
    notes: list[str] = []
    code, out, err = _run(
        ["raspi-config", "nonint", "do_wifi_country", cc], sudo=True, timeout=30
    )
    if code == 0:
        notes.append(f"raspi-config {cc}")
    else:
        notes.append(f"raspi-config:{(err or out or 'fail')[:80]}")
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        code2, out2, err2 = _run([iw, "reg", "set", cc], sudo=True, timeout=15)
        if code2 == 0:
            notes.append(f"iw reg {cc}")
            break
        if "No such file" not in (err2 or "") and "not found" not in (err2 or "").lower():
            notes.append(f"{iw}:{(err2 or out2 or 'fail')[:60]}")
    code3, _, err3 = _run(
        ["bash", "-c", f"printf '%s\\n' '# WebSDR fallback-AP' 'REGDOMAIN={cc}' > /etc/default/crda"],
        sudo=True,
        timeout=10,
    )
    if code3 == 0:
        notes.append("crda")
    elif err3:
        notes.append(f"crda:{err3[:60]}")
    ok = any(n.startswith(f"raspi-config {cc}") or n.startswith("iw reg") for n in notes)
    return ok, "; ".join(notes)


def _fallback_ap_desired(
    ssid: str,
    password: str,
    ifname: str,
) -> list[tuple[str, str]]:
    """NM-Schlüssel/Werte für sichtbaren 2,4‑GHz‑Hotspot (WPA2, ohne PMF/SHA256)."""
    desired: list[tuple[str, str]] = [
        ("connection.autoconnect", "no"),
        ("connection.id", FALLBACK_AP_CONN),
        ("802-11-wireless.mode", "ap"),
        ("802-11-wireless.ssid", ssid),
        ("802-11-wireless.band", "bg"),
        ("802-11-wireless.channel", "6"),
        ("802-11-wireless.hidden", "no"),
        ("802-11-wireless.powersave", "2"),  # disable
        ("ipv4.method", "shared"),
        ("ipv4.addresses", FALLBACK_AP_ADDRESS),
        ("ipv6.method", "ignore"),
        ("802-11-wireless-security.key-mgmt", "wpa-psk"),
        # PMF aus → sonst oft key_mgmt „WPA-PSK-SHA256“, viele Handys scheitern dann
        ("802-11-wireless-security.pmf", "1"),
        ("802-11-wireless-security.auth-alg", "open"),
        ("802-11-wireless-security.psk", password),
    ]
    if ifname and ifname != "*":
        desired.insert(0, ("connection.interface-name", ifname))
    return desired


def _fallback_ap_profile_matches(ssid: str, password: str, ifname: str) -> bool:
    """True wenn Profil schon die gewünschten AP-Einstellungen hat (kein Re-Modify)."""
    fields = [
        "connection.interface-name",
        "connection.autoconnect",
        "802-11-wireless.mode",
        "802-11-wireless.ssid",
        "802-11-wireless.band",
        "802-11-wireless.channel",
        "802-11-wireless.hidden",
        "ipv4.method",
        "ipv4.addresses",
        "802-11-wireless-security.key-mgmt",
        "802-11-wireless-security.pmf",
    ]
    code, out, _ = _run(
        ["nmcli", "-t", "-f", ",".join(fields), "connection", "show", FALLBACK_AP_CONN]
    )
    if code != 0:
        return False
    got: dict[str, str] = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        got[k.strip()] = v.strip()
    expect = {
        "connection.autoconnect": "no",
        "802-11-wireless.mode": "ap",
        "802-11-wireless.ssid": ssid,
        "802-11-wireless.band": "bg",
        "802-11-wireless.channel": "6",
        "802-11-wireless.hidden": "no",
        "ipv4.method": "shared",
        "ipv4.addresses": FALLBACK_AP_ADDRESS,
        "802-11-wireless-security.key-mgmt": "wpa-psk",
        "802-11-wireless-security.pmf": "1",
    }
    if ifname and ifname != "*":
        expect["connection.interface-name"] = ifname
    for key, want in expect.items():
        cur = (got.get(key) or "").strip()
        if cur in ("--", ""):
            cur = ""
        if key == "connection.autoconnect":
            cur = cur.lower()
            if cur in ("0", "false"):
                cur = "no"
            elif cur in ("1", "true"):
                cur = "yes"
        if key == "802-11-wireless.hidden":
            cur = cur.lower()
            if cur in ("0", "false"):
                cur = "no"
            elif cur in ("1", "true"):
                cur = "yes"
        if key == "802-11-wireless-security.pmf":
            # "1 (disable)" / "disable" / "1"
            low = cur.lower()
            if "disable" in low or low.startswith("1"):
                cur = "1"
            elif "optional" in low or low.startswith("2"):
                cur = "2"
            elif "required" in low or low.startswith("3"):
                cur = "3"
            elif low.startswith("0") or "default" in low:
                cur = "0"
        if cur != want:
            return False
    _ = password
    return True


def ensure_fallback_ap_profile(
    ssid: str = FALLBACK_AP_SSID,
    password: str = FALLBACK_AP_PASSWORD,
    *,
    force: bool = False,
) -> tuple[bool, str]:
    """NM-Profil anlegen/aktualisieren (autoconnect no, shared DHCP, 2,4 GHz Kanal 6)."""
    if not nm_available():
        return False, "NetworkManager nicht aktiv."
    ssid = (ssid or FALLBACK_AP_SSID).strip()[:32] or FALLBACK_AP_SSID
    password = (password or FALLBACK_AP_PASSWORD).strip()
    if len(password) < 8:
        return False, "AP-Passwort mindestens 8 Zeichen."
    st = wifi_status()
    ifname = (st.get("device") or "").strip()
    if not ifname:
        devs = wifi_devices()
        ifname = (devs[0].get("device") if devs else "") or ""
    if not ifname:
        # Profil ohne Interface-Bindung möglich; up braucht später ein Gerät
        ifname = "*"

    if not _fallback_ap_exists():
        add_cmd = [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "con-name",
            FALLBACK_AP_CONN,
            "autoconnect",
            "no",
            "ssid",
            ssid,
        ]
        if ifname and ifname != "*":
            add_cmd += ["ifname", ifname]
        else:
            add_cmd += ["ifname", "*"]
        code, out, err = _run(add_cmd, sudo=True, timeout=45)
        if code != 0:
            return False, err or out or "AP-Profil anlegen fehlgeschlagen"
        force = True

    if not force and _fallback_ap_profile_matches(ssid, password, ifname):
        return True, f"AP-Profil {FALLBACK_AP_CONN} unverändert ({ssid})."

    # Alte RSN/PMF-Felder entfernen (sonst bleibt WPA-PSK-SHA256 aktiv)
    for prop in (
        "802-11-wireless-security.proto",
        "802-11-wireless-security.pairwise",
        "802-11-wireless-security.group",
    ):
        _run(
            ["nmcli", "connection", "modify", FALLBACK_AP_CONN, "remove", prop],
            sudo=True,
            timeout=20,
        )

    flat: list[str] = []
    for key, val in _fallback_ap_desired(ssid, password, ifname):
        flat.extend([key, val])
    ok, msg = _nm_mod(FALLBACK_AP_CONN, *flat)
    if not ok:
        return False, msg
    return True, f"AP-Profil {FALLBACK_AP_CONN} bereit ({ssid})."


def fallback_ap_down() -> tuple[bool, str]:
    """hostapd/dnsmasq stoppen, NM-SoftAP aus, wlan wieder managed."""
    ifname = _wifi_ifname()
    notes: list[str] = []
    was = fallback_ap_active() or _pidfile_alive(FALLBACK_HOSTAPD_PID)
    _stop_pidfile(FALLBACK_DNSMASQ_PID, "dnsmasq")
    _stop_pidfile(FALLBACK_HOSTAPD_PID, "hostapd")
    _run(["pkill", "-f", f"hostapd.*{FALLBACK_HOSTAPD_CONF.name}"], sudo=True, timeout=5)
    _run(["pkill", "-f", f"dnsmasq.*{FALLBACK_DNSMASQ_CONF.name}"], sudo=True, timeout=5)
    if _fallback_ap_exists():
        _run(["nmcli", "connection", "down", FALLBACK_AP_CONN], sudo=True, timeout=30)
    # Interface aus AP-Mode holen (sonst bleibt iw auf type AP ohne hostapd)
    _run(["ip", "link", "set", ifname, "down"], sudo=True, timeout=10)
    _run(["ip", "addr", "flush", "dev", ifname], sudo=True, timeout=10)
    _run(["ip", "addr", "del", FALLBACK_AP_ADDRESS, "dev", ifname], sudo=True, timeout=5)
    for iw in ("/usr/sbin/iw", "/sbin/iw", "iw"):
        _run([iw, "dev", ifname, "set", "type", "managed"], sudo=True, timeout=10)
        break
    _run(["nmcli", "device", "set", ifname, "managed", "yes"], sudo=True, timeout=20)
    _run(["ip", "link", "set", ifname, "up"], sudo=True, timeout=10)
    _clear_ap_started()
    notes.append(ifname)
    if not was:
        return True, "AP bereits aus."
    return True, f"Fallback-AP aus ({', '.join(notes)})."


def _write_hostapd_conf(ifname: str, ssid: str, password: str) -> None:
    FALLBACK_AP_DIR.mkdir(parents=True, exist_ok=True)
    text = (
        f"interface={ifname}\n"
        f"driver=nl80211\n"
        f"ssid={ssid}\n"
        f"country_code={FALLBACK_AP_COUNTRY}\n"
        f"ieee80211d=1\n"
        f"hw_mode=g\n"
        f"channel={FALLBACK_AP_CHANNEL}\n"
        f"ieee80211n=1\n"
        f"wmm_enabled=1\n"
        f"macaddr_acl=0\n"
        f"auth_algs=1\n"
        f"ignore_broadcast_ssid=0\n"
        f"beacon_int=100\n"
        f"wpa=2\n"
        f"wpa_passphrase={password}\n"
        f"wpa_key_mgmt=WPA-PSK\n"
        f"wpa_pairwise=CCMP\n"
        f"rsn_pairwise=CCMP\n"
    )
    FALLBACK_HOSTAPD_CONF.write_text(text, encoding="utf-8")


def _write_dnsmasq_conf(ifname: str) -> None:
    FALLBACK_AP_DIR.mkdir(parents=True, exist_ok=True)
    text = (
        f"interface={ifname}\n"
        f"bind-interfaces\n"
        f"except-interface=lo\n"
        f"dhcp-range=192.168.4.10,192.168.4.250,255.255.255.0,1h\n"
        f"dhcp-option=3,{FALLBACK_AP_IP}\n"
        f"dhcp-option=6,{FALLBACK_AP_IP}\n"
        f"no-resolv\n"
        f"log-queries\n"
    )
    FALLBACK_DNSMASQ_CONF.write_text(text, encoding="utf-8")


def fallback_ap_up(
    ssid: str = FALLBACK_AP_SSID,
    password: str = FALLBACK_AP_PASSWORD,
) -> tuple[bool, str]:
    """
    Sichtbaren Hotspot starten.
    Primär hostapd (Pi 5: NM-SoftAP oft ohne Beacon wegen P2P/#channels).
    """
    ssid = (ssid or FALLBACK_AP_SSID).strip()[:32] or FALLBACK_AP_SSID
    password = (password or FALLBACK_AP_PASSWORD).strip()
    if len(password) < 8:
        return False, "AP-Passwort mindestens 8 Zeichen."

    _cc_ok, cc_msg = ensure_wifi_country(FALLBACK_AP_COUNTRY)
    clear_lan_dhcp_fallback_address(reactivate=False)
    st = wifi_status()
    if st["radio"] == "disabled":
        wifi_radio_on()
    ifname = _wifi_ifname()

    # Alten SoftAP/hostapd sauber beenden
    fallback_ap_down()

    if not _hostapd_available():
        # Notfall: altes NM-Profil (meist unsichtbar am Pi 5)
        ok, msg = ensure_fallback_ap_profile(ssid, password, force=True)
        if not ok:
            return False, msg
        _run(["nmcli", "connection", "up", FALLBACK_AP_CONN], sudo=True, timeout=60)
        time.sleep(2)
        info = _iw_dev_info(ifname)
        if _ap_beacon_ok(info, ssid):
            return True, f"Fallback-AP (NM) aktiv ({ssid}; {cc_msg})"
        return False, f"hostapd fehlt und NM-Beacon unbrauchbar ({cc_msg}; {info[:120]!r})"

    # NM darf wlan0 nicht anfassen; P2P-Device killen (Kanal-Konflikt mit AP)
    if st.get("connection") and st["connection"] != FALLBACK_AP_CONN:
        _run(["nmcli", "device", "disconnect", ifname], sudo=True, timeout=30)
    _run(["nmcli", "device", "set", ifname, "managed", "no"], sudo=True, timeout=20)
    _disable_wifi_p2p(ifname)
    for rfk in ("/usr/sbin/rfkill", "/sbin/rfkill", "rfkill"):
        _run([rfk, "unblock", "wifi"], sudo=True, timeout=10)
        break
    _run(["ip", "link", "set", ifname, "down"], sudo=True, timeout=10)
    _run(["ip", "addr", "flush", "dev", ifname], sudo=True, timeout=10)
    time.sleep(0.8)
    _run(["ip", "link", "set", ifname, "up"], sudo=True, timeout=10)
    time.sleep(0.5)

    _write_hostapd_conf(ifname, ssid, password)
    _write_dnsmasq_conf(ifname)
    try:
        FALLBACK_HOSTAPD_LOG.write_text("", encoding="utf-8")
    except OSError:
        pass

    hostapd_cmds = (
        [
            "/usr/sbin/hostapd",
            "-B",
            "-P",
            str(FALLBACK_HOSTAPD_PID),
            "-f",
            str(FALLBACK_HOSTAPD_LOG),
            str(FALLBACK_HOSTAPD_CONF),
        ],
        [
            "hostapd",
            "-B",
            "-P",
            str(FALLBACK_HOSTAPD_PID),
            "-f",
            str(FALLBACK_HOSTAPD_LOG),
            str(FALLBACK_HOSTAPD_CONF),
        ],
    )
    last_err = ""
    started = False
    for cmd in hostapd_cmds:
        code, out, err = _run(cmd, sudo=True, timeout=30)
        if code == 0 and _pidfile_alive(FALLBACK_HOSTAPD_PID):
            started = True
            break
        last_err = err or out or f"exit {code}"
        time.sleep(0.5)
    if not started:
        fallback_ap_down()
        return False, f"hostapd start fehlgeschlagen: {last_err}"

    info = ""
    enabled = False
    for _ in range(16):
        time.sleep(0.4)
        info = _iw_dev_info(ifname)
        try:
            log = FALLBACK_HOSTAPD_LOG.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log = ""
        if "AP-ENABLED" in log and _ap_beacon_ok(info, ssid):
            enabled = True
            break
        if "Failed to set beacon" in log or "Could not connect to kernel driver" in log:
            # einmal hart neu versuchen
            _stop_pidfile(FALLBACK_HOSTAPD_PID, "hostapd")
            _run(["ip", "link", "set", ifname, "down"], sudo=True, timeout=10)
            time.sleep(0.5)
            _run(["ip", "link", "set", ifname, "up"], sudo=True, timeout=10)
            time.sleep(0.3)
            try:
                FALLBACK_HOSTAPD_LOG.write_text("", encoding="utf-8")
            except OSError:
                pass
            _run(hostapd_cmds[0], sudo=True, timeout=30)
    if not enabled:
        log_tail = ""
        try:
            log_tail = FALLBACK_HOSTAPD_LOG.read_text(encoding="utf-8", errors="replace")[-400:]
        except OSError:
            pass
        fallback_ap_down()
        return False, f"hostapd ohne Beacon ({cc_msg}; {info[:120]!r}; {log_tail!r})"

    # IP erst nach AP-ENABLED – sonst Display „Accesspoint“ ohne sichtbares WLAN
    _run(["ip", "addr", "replace", FALLBACK_AP_ADDRESS, "dev", ifname], sudo=True, timeout=10)
    _run(
        [
            "/usr/sbin/dnsmasq",
            f"--conf-file={FALLBACK_DNSMASQ_CONF}",
            f"--pid-file={FALLBACK_DNSMASQ_PID}",
            "--dhcp-leasefile=" + str(FALLBACK_AP_DIR / "dnsmasq.leases"),
        ],
        sudo=True,
        timeout=20,
    )
    if not _pidfile_alive(FALLBACK_DNSMASQ_PID):
        _run(
            [
                "dnsmasq",
                f"--conf-file={FALLBACK_DNSMASQ_CONF}",
                f"--pid-file={FALLBACK_DNSMASQ_PID}",
                "--dhcp-leasefile=" + str(FALLBACK_AP_DIR / "dnsmasq.leases"),
            ],
            sudo=True,
            timeout=20,
        )

    _mark_ap_started()
    return True, f"Fallback-AP aktiv ({ssid} · {FALLBACK_AP_IP}; hostapd; {cc_msg})."


def sync_fallback_ap_from_config(raw: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """LAN-DHCP-Rettungs-IP + Fallback-AP je nach Kriterien."""
    cfg = fallback_ap_cfg(raw)
    want, reason = should_run_fallback_ap(raw)
    active = fallback_ap_active()
    if want and active:
        lan_ok, lan_msg = sync_lan_dhcp_fallback()
        return True, f"{lan_msg}; AP läuft ({reason})"
    if want:
        ok_u, msg_u = fallback_ap_up(cfg["ssid"], cfg["password"])
        lan_ok, lan_msg = sync_lan_dhcp_fallback()
        return ok_u and lan_ok, f"{lan_msg}; {msg_u}"
    if active:
        keep, keep_reason = should_keep_fallback_ap(raw)
        if keep:
            lan_ok, lan_msg = sync_lan_dhcp_fallback()
            return True, f"{lan_msg}; AP bleibt ({keep_reason}, war:{reason})"
        ok_d, msg_d = fallback_ap_down()
        lan_ok, lan_msg = sync_lan_dhcp_fallback()
        return ok_d and lan_ok, f"{lan_msg}; {msg_d} ({reason})"
    # Restmüll: 4.1 ohne hostapd → Display täuscht „Accesspoint“ vor
    ifname = _wifi_ifname()
    for ip, _p in _device_ipv4_all(ifname):
        if ip == FALLBACK_AP_IP:
            _run(["ip", "addr", "del", FALLBACK_AP_ADDRESS, "dev", ifname], sudo=True, timeout=10)
            break
    lan_ok, lan_msg = sync_lan_dhcp_fallback()
    return lan_ok, f"{lan_msg}; AP aus ({reason})"
