#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
systemd-Benachrichtigungen (READY / WATCHDOG / STOPPING) ohne Extra-Paket.

Wirkt nur, wenn NOTIFY_SOCKET gesetzt ist (Type=notify).
"""

from __future__ import annotations

import os
import socket
import threading
import time
from typing import Callable, Optional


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
    except OSError:
        return False
    return True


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


class WatchdogPinger:
    """
    Hintergrund-Thread: pinged systemd, solange healthy() True liefert.

    Fehlt WATCHDOG_USEC (kein Type=notify/WatchdogSec), startet nichts.
    Liefert healthy() False, wird nicht gepingt → systemd startet neu.
    """

    def __init__(
        self,
        *,
        healthy: Optional[Callable[[], bool]] = None,
        name: str = "sd-watchdog",
    ) -> None:
        self._healthy = healthy
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._name = name

    def start(self) -> bool:
        interval = watchdog_interval_s()
        if not interval:
            return False

        def _run() -> None:
            while not self._stop.wait(interval):
                try:
                    ok = True if self._healthy is None else bool(self._healthy())
                except Exception:
                    ok = False
                if ok:
                    watchdog()

        self._thread = threading.Thread(target=_run, name=self._name, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()


class ProgressWatch:
    """Einfacher Fortschritts-Zeitstempel für Stall-Erkennung."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._t = time.monotonic()

    def mark(self) -> None:
        with self._lock:
            self._t = time.monotonic()

    def idle_s(self) -> float:
        with self._lock:
            return time.monotonic() - self._t
