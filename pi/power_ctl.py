#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Raspberry Pi herunterfahren (sudoers-Whitelist)."""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Tuple


def _run_shutdown() -> Tuple[int, str]:
    last = "poweroff fehlgeschlagen"
    for cmd in (
        ["sudo", "-n", "/bin/systemctl", "poweroff"],
        ["sudo", "-n", "/sbin/shutdown", "-h", "now"],
        ["sudo", "-n", "/usr/sbin/shutdown", "-h", "now"],
    ):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        except FileNotFoundError:
            continue
        except subprocess.TimeoutExpired:
            return 124, "Timeout beim Herunterfahren"
        if r.returncode == 0:
            return 0, "Herunterfahren gestartet"
        err = (r.stderr or r.stdout or "").strip()
        last = err or f"Exit {r.returncode}"
        if "password is required" in last.lower():
            return r.returncode, "Keine sudo-Berechtigung für poweroff (sudoers prüfen)"
    return 1, last


def schedule_poweroff(*, delay_s: float = 1.0) -> Tuple[bool, str]:
    """Antwort an den Browser zuerst, dann poweroff (verzögert)."""

    def _later() -> None:
        time.sleep(max(0.2, delay_s))
        _run_shutdown()

    threading.Thread(target=_later, name="poweroff", daemon=True).start()
    return True, "Raspberry Pi fährt in Kürze herunter …"
