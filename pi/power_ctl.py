#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Raspberry Pi herunterfahren / neu starten (sudoers-Whitelist)."""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Tuple


def _run_cmds(cmds: tuple[list[str], ...], *, fail_hint: str) -> Tuple[int, str]:
    last = fail_hint
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        except FileNotFoundError:
            continue
        except subprocess.TimeoutExpired:
            return 124, f"Timeout: {fail_hint}"
        if r.returncode == 0:
            return 0, "ok"
        err = (r.stderr or r.stdout or "").strip()
        last = err or f"Exit {r.returncode}"
        if "password is required" in last.lower():
            return r.returncode, f"Keine sudo-Berechtigung ({fail_hint}) – sudoers prüfen"
    return 1, last


def _run_shutdown() -> Tuple[int, str]:
    code, msg = _run_cmds(
        (
            ["sudo", "-n", "/bin/systemctl", "poweroff"],
            ["sudo", "-n", "/sbin/shutdown", "-h", "now"],
            ["sudo", "-n", "/usr/sbin/shutdown", "-h", "now"],
        ),
        fail_hint="poweroff fehlgeschlagen",
    )
    if code == 0:
        return 0, "Herunterfahren gestartet"
    return code, msg


def _run_reboot() -> Tuple[int, str]:
    code, msg = _run_cmds(
        (
            ["sudo", "-n", "/bin/systemctl", "reboot"],
            ["sudo", "-n", "/sbin/shutdown", "-r", "now"],
            ["sudo", "-n", "/usr/sbin/shutdown", "-r", "now"],
            ["sudo", "-n", "/sbin/reboot"],
            ["sudo", "-n", "/usr/sbin/reboot"],
        ),
        fail_hint="reboot fehlgeschlagen",
    )
    if code == 0:
        return 0, "Neustart gestartet"
    return code, msg


def schedule_poweroff(*, delay_s: float = 1.0) -> Tuple[bool, str]:
    """Antwort an den Browser zuerst, dann poweroff (verzögert)."""

    def _later() -> None:
        time.sleep(max(0.2, delay_s))
        _run_shutdown()

    threading.Thread(target=_later, name="poweroff", daemon=True).start()
    return True, "Raspberry Pi fährt in Kürze herunter …"


def schedule_reboot(*, delay_s: float = 1.0) -> Tuple[bool, str]:
    """Antwort an den Browser zuerst, dann reboot (verzögert)."""

    def _later() -> None:
        time.sleep(max(0.2, delay_s))
        _run_reboot()

    threading.Thread(target=_later, name="reboot", daemon=True).start()
    return True, "Raspberry Pi startet in Kürze neu …"
