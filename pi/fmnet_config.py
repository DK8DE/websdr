#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FM-Funknetz-Konfiguration (WebSDR) – Konten, Kanäle, Defaults, FMNetWeb-Import.
"""

from __future__ import annotations

import json
import urllib.request
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

FMNETWEB_CONFIG = Path("/etc/fmnetweb/config.json")
DEFAULT_SERVERS = ("1.reflector-network.eu", "2.reflector-network.eu")
DEFAULT_PORT = 5308


@dataclass(frozen=True)
class FmnetAccount:
    id: str
    callsign: str
    auth_key: str
    servers: tuple[str, ...] = DEFAULT_SERVERS
    port: int = DEFAULT_PORT


@dataclass(frozen=True)
class FmnetChannel:
    id: str
    name: str
    tg: int
    account: str
    record: bool
    live: bool
    transcript: bool = True


@dataclass(frozen=True)
class FmnetWorkerPlan:
    """Ein SvxLink-Prozess: ein Konto, ein Aufnahmekanal."""

    account: FmnetAccount
    channel: FmnetChannel
    port_from_svx: int
    port_to_svx: int


def merge_fmnet_defaults(raw: dict[str, Any]) -> bool:
    """Fehlende fmnet-/fmnet_channels-Keys ergänzen (Install/Update)."""
    if not isinstance(raw, dict):
        return False
    changed = False
    fm = raw.get("fmnet")
    if not isinstance(fm, dict):
        raw["fmnet"] = {
            "default_account": "main",
            "accounts": [
                {
                    "id": "main",
                    "callsign": "",
                    "auth_key": "",
                    "servers": list(DEFAULT_SERVERS),
                    "port": DEFAULT_PORT,
                }
            ],
        }
        return True
    if "default_account" not in fm:
        fm["default_account"] = "main"
        changed = True
    accs = fm.get("accounts")
    if not isinstance(accs, list):
        fm["accounts"] = [
            {
                "id": "main",
                "callsign": "",
                "auth_key": "",
                "servers": list(DEFAULT_SERVERS),
                "port": DEFAULT_PORT,
            }
        ]
        changed = True
    else:
        for acc in accs:
            if not isinstance(acc, dict):
                continue
            if "servers" not in acc or not acc.get("servers"):
                acc["servers"] = list(DEFAULT_SERVERS)
                changed = True
            if "port" not in acc:
                acc["port"] = DEFAULT_PORT
                changed = True
    if "fmnet_channels" not in raw or not isinstance(raw.get("fmnet_channels"), list):
        raw["fmnet_channels"] = []
        changed = True
    for ch in raw.get("fmnet_channels") or []:
        if isinstance(ch, dict) and "transcript" not in ch:
            ch["transcript"] = True
            changed = True
    return changed


def strip_fmnet_secrets(raw: dict[str, Any]) -> None:
    """auth_key in Safe-Exports entfernen (in-place)."""
    fm = raw.get("fmnet")
    if not isinstance(fm, dict):
        return
    for acc in fm.get("accounts") or []:
        if isinstance(acc, dict) and acc.get("auth_key"):
            acc["auth_key"] = ""


def _parse_account(entry: dict[str, Any]) -> Optional[FmnetAccount]:
    aid = str(entry.get("id") or "").strip() or "main"
    callsign = str(entry.get("callsign") or "").strip()
    auth_key = str(entry.get("auth_key") or "")
    servers_raw = entry.get("servers") or list(DEFAULT_SERVERS)
    servers: list[str] = []
    if isinstance(servers_raw, str):
        servers = [h.strip() for h in servers_raw.split(",") if h.strip()]
    elif isinstance(servers_raw, list):
        servers = [str(h).strip() for h in servers_raw if str(h).strip()]
    if not servers:
        servers = list(DEFAULT_SERVERS)
    try:
        port = int(entry.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return FmnetAccount(
        id=aid,
        callsign=callsign,
        auth_key=auth_key,
        servers=tuple(servers),
        port=port,
    )


def accounts_by_id(raw: dict[str, Any]) -> dict[str, FmnetAccount]:
    fm = raw.get("fmnet") or {}
    out: dict[str, FmnetAccount] = {}
    for entry in fm.get("accounts") or []:
        if not isinstance(entry, dict):
            continue
        acc = _parse_account(entry)
        if acc:
            out[acc.id] = acc
    return out


def parse_channels(raw: dict[str, Any]) -> list[FmnetChannel]:
    default_acc = str((raw.get("fmnet") or {}).get("default_account") or "main")
    channels: list[FmnetChannel] = []
    for entry in raw.get("fmnet_channels") or []:
        if not isinstance(entry, dict):
            continue
        try:
            tg = int(entry.get("tg") or 0)
        except (TypeError, ValueError):
            continue
        if tg <= 0:
            continue
        cid = str(entry.get("id") or "").strip() or f"tg-{tg}"
        name = str(entry.get("name") or f"TG {tg}").strip() or f"TG {tg}"
        account = str(entry.get("account") or default_acc).strip() or default_acc
        tr = entry.get("transcript")
        transcript = True if tr is None else bool(tr)
        channels.append(
            FmnetChannel(
                id=cid,
                name=name,
                tg=tg,
                account=account,
                record=bool(entry.get("record")),
                live=bool(entry.get("live")),
                transcript=transcript,
            )
        )
    return channels


def any_recording_channel(raw: dict[str, Any]) -> bool:
    return any(ch.record for ch in parse_channels(raw))


def any_service_channel(raw: dict[str, Any]) -> bool:
    """fmnet-rx aktivieren wenn Aufnahme oder Live."""
    return any(ch.record or ch.live for ch in parse_channels(raw))


def any_live_channel(raw: dict[str, Any]) -> bool:
    return any(ch.live for ch in parse_channels(raw))


@dataclass(frozen=True)
class FmnetLiveRelay:
    """Adapter für live_publish (wie RelayChannel)."""

    id: str
    name: str
    frequency_hz: float
    enabled: bool = True
    kind: str = "fmnet"
    parent_id: str = ""

    @staticmethod
    def from_channel(ch: FmnetChannel) -> "FmnetLiveRelay":
        return FmnetLiveRelay(
            id=ch.id,
            name=ch.name,
            frequency_hz=float(ch.tg),
        )


def plan_workers(raw: dict[str, Any], *, port_base: int = 47600) -> list[FmnetWorkerPlan]:
    """
    Ein Worker pro Konto mit genau einem Aufnahmekanal.
    Mehrere record-Kanäle pro Konto: erster gewinnt (Log im Aufrufer).
    """
    acc_map = accounts_by_id(raw)
    by_account: dict[str, list[FmnetChannel]] = {}
    for ch in parse_channels(raw):
        if not (ch.record or ch.live):
            continue
        by_account.setdefault(ch.account, []).append(ch)
    plans: list[FmnetWorkerPlan] = []
    idx = 0
    for account_id, chans in sorted(by_account.items()):
        acc = acc_map.get(account_id)
        if acc is None or not acc.callsign or not acc.auth_key:
            continue
        ch = chans[0]
        pf = port_base + idx * 2
        plans.append(
            FmnetWorkerPlan(
                account=acc,
                channel=ch,
                port_from_svx=pf + 1,
                port_to_svx=pf + 2,
            )
        )
        idx += 1
    return plans


def fmnet_live_relays(raw: dict[str, Any]) -> list[FmnetLiveRelay]:
    """Kanäle mit Live-Flag (Reihenfolge fmnet_channels)."""
    return [FmnetLiveRelay.from_channel(ch) for ch in parse_channels(raw) if ch.live]


def fmnet_player_relays(
    raw: dict[str, Any],
    allowed: Optional[set[str]] = None,
) -> list[FmnetLiveRelay]:
    """FM-Kanäle für öffentliches Live (Player-Auswahl), optional gefiltert."""
    out: list[FmnetLiveRelay] = []
    for ch in parse_channels(raw):
        if not ch.live:
            continue
        if allowed is not None and ch.id not in allowed:
            continue
        out.append(FmnetLiveRelay.from_channel(ch))
    return out


def fmnet_embed_relays(raw: dict[str, Any]) -> list[FmnetLiveRelay]:
    """Alle FM-Kanäle für Player/Embed-Auswahl (Archiv + Live)."""
    return [FmnetLiveRelay.from_channel(ch) for ch in parse_channels(raw)]


def relays_for_index(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Kanäle für relays.json (Archiv-Player)."""
    out: list[dict[str, Any]] = []
    for ch in parse_channels(raw):
        out.append(
            {
                "id": ch.id,
                "name": ch.name,
                "frequency_hz": 0,
                "enabled": bool(ch.record or ch.live),
                "kind": "fmnet",
                "tg": ch.tg,
                "account": ch.account,
            }
        )
    return out


def configured_relay_ids(raw: dict[str, Any]) -> set[str]:
    """Relais-IDs, die in der Config existieren (HF + FM, inkl. *-in)."""
    ids: set[str] = set()
    for ch in parse_channels(raw):
        ids.add(ch.id)
    for r in raw.get("relays") or []:
        if not isinstance(r, dict) or not r.get("enabled", True):
            continue
        rid = str(r.get("id") or "").strip()
        if not rid:
            continue
        ids.add(rid)
        if r.get("input_enabled"):
            ids.add(f"{rid}-in")
    return ids


def prune_local_audio_state_for_config(raw: dict[str, Any]) -> bool:
    """Entfernt unbekannte Relais aus local_audio_state (z. B. gelöschte FM-TGs)."""
    valid = configured_relay_ids(raw)
    if not valid:
        return False
    try:
        from runtime_home import HOME
    except ImportError:
        return False
    path = HOME / "local_audio_state.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    relays = data.get("monitored_relays")
    if not isinstance(relays, list):
        return False
    after = [str(x) for x in relays if str(x).strip() in valid]
    if after == [str(x) for x in relays]:
        return False
    data["monitored_relays"] = after
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    return True


def prune_local_audio_monitored(removed_ids: Iterable[str]) -> bool:
    """Entfernt Relais-IDs aus local_audio_state.json (Touchdisplay-Mithören)."""
    drop = {str(x).strip() for x in removed_ids if str(x).strip()}
    if not drop:
        return False
    try:
        from runtime_home import HOME
    except ImportError:
        return False
    path = HOME / "local_audio_state.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    relays = data.get("monitored_relays")
    if not isinstance(relays, list):
        return False
    after = [str(x) for x in relays if str(x).strip() and str(x) not in drop]
    if after == [str(x) for x in relays]:
        return False
    data["monitored_relays"] = after
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    return True


def request_panel_reload(raw: Optional[dict[str, Any]] = None) -> None:
    """local_panel (Touchdisplay/Audio) Config und Runtime neu laden."""
    if isinstance(raw, dict):
        prune_local_audio_state_for_config(raw)
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8091/reload",
            data=b"{}",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5):  # noqa: S310
            pass
    except Exception:
        pass


def cleanup_after_channel_removed(raw: dict[str, Any], channel_id: str) -> bool:
    """Player-Listen, Runtime-Mithören nach Löschen eines FM-Kanals."""
    rid = str(channel_id or "").strip()
    if not rid:
        return False
    changed = False
    try:
        from live_publish import remove_player_live_relay

        if remove_player_live_relay(raw, rid):
            changed = True
    except Exception:
        pass
    if prune_local_audio_monitored([rid]):
        changed = True
    if prune_local_audio_state_for_config(raw):
        changed = True
    return changed


def import_from_fmnetweb(
    raw: dict[str, Any],
    *,
    account_id: str = "main",
    overwrite_callsign: bool = True,
    overwrite_key: bool = True,
) -> tuple[bool, str]:
    """
    Rufzeichen/Key/Server aus /etc/fmnetweb/config.json in fmnet.accounts übernehmen.
    """
    merge_fmnet_defaults(raw)
    path = FMNETWEB_CONFIG
    ext_raw: Optional[str] = None
    if path.is_file():
        try:
            ext_raw = path.read_text(encoding="utf-8")
        except OSError:
            ext_raw = None
    if ext_raw is None:
        try:
            import subprocess

            r = subprocess.run(
                ["sudo", "-n", "cat", str(path)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                ext_raw = r.stdout
        except (OSError, subprocess.SubprocessError):
            ext_raw = None
    if not ext_raw:
        return False, f"{path} nicht lesbar (Rechte?)."
    try:
        ext = json.loads(ext_raw)
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"FMNetWeb-Config lesen fehlgeschlagen: {exc}"
    if not isinstance(ext, dict):
        return False, "FMNetWeb-Config ungültig."
    callsign = str(ext.get("callsign") or "").strip()
    auth_key = str(ext.get("auth_key") or "").strip()
    if not callsign:
        return False, "FMNetWeb: kein Rufzeichen."
    fm = raw.setdefault("fmnet", {})
    accs = fm.setdefault("accounts", [])
    if not isinstance(accs, list):
        accs = []
        fm["accounts"] = accs
    target = None
    for acc in accs:
        if isinstance(acc, dict) and str(acc.get("id") or "").strip() == account_id:
            target = acc
            break
    if target is None:
        target = {
            "id": account_id,
            "callsign": "",
            "auth_key": "",
            "servers": list(DEFAULT_SERVERS),
            "port": DEFAULT_PORT,
        }
        accs.append(target)
    if overwrite_callsign or not str(target.get("callsign") or "").strip():
        target["callsign"] = callsign
    if overwrite_key or not str(target.get("auth_key") or "").strip():
        target["auth_key"] = auth_key
    servers = ext.get("servers")
    if servers:
        target["servers"] = deepcopy(servers)
    if ext.get("port") is not None:
        try:
            target["port"] = int(ext["port"])
        except (TypeError, ValueError):
            pass
    fm["default_account"] = account_id
    return True, f"Konto „{account_id}“ aus FMNetWeb übernommen ({callsign})."