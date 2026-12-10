#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Online-Player-Anmeldungen: Inbox vom FTP holen → SQLite."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

INBOX_REMOTE = "inbox"
MAX_LOGIN_FILES = 100
MAX_LOGIN_BYTES = 16_000


def _parse_login_event(data: Any, *, remote_name: str = "") -> Optional[dict[str, Any]]:
    if not isinstance(data, dict):
        return None
    username = str(data.get("username") or "").strip()[:64]
    ip = str(data.get("ip") or "").strip()[:64]
    if not username and not ip:
        return None
    return {
        "ts": str(data.get("ts") or "")[:32],
        "ok": bool(data.get("ok")),
        "username": username or "?",
        "ip": ip or "?",
        "ua": str(data.get("ua") or "")[:300],
        "reason": str(data.get("reason") or "")[:64],
        "source": "online",
        "remote_name": remote_name[:128],
    }


def fetch_login_events(rem) -> list[dict[str, Any]]:
    """login-*.json aus inbox/ lesen, parsen, Remote löschen."""
    events: list[dict[str, Any]] = []
    try:
        names = []
        for name, facts in rem.ftp.mlsd(rem.path(INBOX_REMOTE), facts=["type"]):
            if facts.get("type") != "file":
                continue
            base = Path(name).name
            if base.startswith("login-") and base.endswith(".json"):
                names.append(base)
    except Exception:
        try:
            names = []
            for n in rem.ftp.nlst(rem.path(INBOX_REMOTE)):
                base = Path(n).name
                if base.startswith("login-") and base.endswith(".json"):
                    names.append(base)
        except Exception:
            return []
    names = sorted(names)[:MAX_LOGIN_FILES]
    for name in names:
        rel = f"{INBOX_REMOTE}/{name}"
        try:
            bio = __import__("io").BytesIO()
            rem.ftp.retrbinary(f"RETR {rem.path(rel)}", bio.write)
            raw = bio.getvalue()
            if len(raw) > MAX_LOGIN_BYTES:
                rem.delete(rel)
                continue
            data = json.loads(raw.decode("utf-8"))
            ev = _parse_login_event(data, remote_name=name)
            rem.delete(rel)
            if ev:
                events.append(ev)
        except Exception:
            try:
                rem.delete(rel)
            except Exception:
                pass
    return events


def import_login_events(rem, *, log=None) -> int:
    """Abrufen + in DB speichern. Rückgabe: neu eingefügte Zeilen."""
    from db import login_events_insert_many

    events = fetch_login_events(rem)
    if not events:
        return 0
    n = login_events_insert_many(events)
    if n and callable(log):
        log(f"Login-Events: {n} Anmeldung(en) übernommen")
    return n
