#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lüfter-Drehzahl (Tachometer) vom Raspberry Pi lesen.

Pi 5 Active Cooler / offizieller Gehäuselüfter erscheinen unter
`/sys/devices/platform/cooling_fan/hwmon/*/fan1_input`.
Ohne Lüfter gibt es keinen Sensor → present=False (kein Fehlalarm).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional


def _fan_input_paths() -> list[Path]:
    paths: list[Path] = []
    cool = Path("/sys/devices/platform/cooling_fan")
    if cool.is_dir():
        paths.extend(sorted(cool.glob("hwmon/hwmon*/fan*_input")))
    if not paths:
        root = Path("/sys/class/hwmon")
        if root.is_dir():
            paths.extend(sorted(root.glob("hwmon*/fan*_input")))
    return paths


def read_fan() -> dict[str, Any]:
    """
    Lüfterstatus.
    present=False → kein Tachometer (kein Lüfter / kein Overlay).
    rpm=int bei erkanntem Sensor (0 = steht, z. B. thermisch aus).
    """
    for path in _fan_input_paths():
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").strip()
            rpm = int(raw)
            if rpm < 0:
                continue
            label = ""
            try:
                label = (path.parent / "name").read_text(encoding="utf-8").strip()
            except OSError:
                label = path.parent.name
            return {
                "present": True,
                "rpm": rpm,
                "source": str(path),
                "label": label or "fan",
            }
        except (OSError, ValueError):
            continue
    return {
        "present": False,
        "rpm": None,
        "source": "",
        "label": "",
    }


def format_rpm(rpm: Optional[int], *, present: bool = False) -> str:
    if not present or rpm is None:
        return "—"
    return f"{int(rpm)} U/min"
