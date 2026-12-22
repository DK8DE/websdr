#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCM an einen laufenden LiveHub senden (z. B. fmnet-rx + multi-rx)."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional


def hub_status(host: str, port: int, *, timeout: float = 1.0) -> Optional[dict]:
    url = f"http://{host}:{int(port)}/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError):
        return None


def hub_reachable(host: str, port: int) -> bool:
    return hub_status(host, port) is not None


class LiveIngestClient:
    """POST /ingest/<relay_id> an den Hub auf dem multi-rx-Port."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8090) -> None:
        self.host = host
        self.port = int(port)

    def has_listeners(self, relay_id: str) -> bool:
        st = hub_status(self.host, self.port, timeout=0.35)
        if not st:
            return False
        ch = (st.get("channels") or {}).get(relay_id) or {}
        return int(ch.get("listeners") or 0) > 0

    def publish_pcm16(
        self,
        relay_id: str,
        pcm: bytes,
        *,
        open_: bool,
        recording: bool,
        name: str = "",
        frequency_hz: float = 0.0,
        level: float = 0.0,
    ) -> None:
        q = urllib.parse.urlencode(
            {
                "open": "1" if open_ else "0",
                "rec": "1" if recording else "0",
                "name": name,
                "freq": str(frequency_hz),
                "level": f"{level:.4f}",
            }
        )
        rid = urllib.parse.quote(str(relay_id), safe="")
        url = f"http://{self.host}:{self.port}/ingest/{rid}?{q}"
        req = urllib.request.Request(url, data=pcm, method="POST")
        req.add_header("Content-Type", "application/octet-stream")
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:  # noqa: S310
                resp.read(64)
        except (OSError, urllib.error.URLError):
            pass