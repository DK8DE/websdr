#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
systemd-Benachrichtigungen (READY / WATCHDOG / STOPPING) ohne Extra-Paket.

Wirkt nur, wenn NOTIFY_SOCKET gesetzt ist (Type=notify).
"""

from __future__ import annotations

import os
import socket
from typing import Optional


def notify(message: str) -> bool:
    """Nachricht an systemd senden, z. B. 'READY=1' oder 'WATCHDOG=1'."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr or not message:
        return False
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        if addr.startswith("@"):
            # abstrakter Socket
            sock.connect("\0" + addr[1:])
        else:
            sock.connect(addr)
        sock.sendall(message.encode("utf-8"))
        sock.close()
        return True
    except OSError:
        return False


def ready() -> bool:
    return notify("READY=1")


def watchdog() -> bool:
    return notify("WATCHDOG=1")


def stopping() -> bool:
    return notify("STOPPING=1")


def watchdog_interval_s() -> Optional[float]:
    """Halbes WatchdogSec aus der Umgebung (WATCHDOG_USEC), sonst None."""
    raw = os.environ.get("WATCHDOG_USEC")
    if not raw:
        return None
    try:
        usec = int(raw)
    except ValueError:
        return None
    if usec <= 0:
        return None
    # etwas häufiger als das Limit pingen
    return max(1.0, (usec / 1_000_000.0) / 2.0)
