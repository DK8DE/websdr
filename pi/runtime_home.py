#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Laufzeit-Heimatverzeichnis: websdr (neu) oder aufzeichnen (bestehende Pis)."""

from __future__ import annotations

import os
from pathlib import Path


def runtime_home() -> Path:
    for name in ("websdr", "aufzeichnen"):
        p = Path.home() / name
        if p.is_dir():
            return p
    return Path.home() / "websdr"


def env_path(*keys: str, default: str) -> Path:
    for key in keys:
        val = os.environ.get(key)
        if val:
            return Path(val).expanduser()
    return Path(default).expanduser()


def env_str(*keys: str, default: str) -> str:
    for key in keys:
        val = os.environ.get(key)
        if val is not None and val != "":
            return val
    return default


HOME = runtime_home()
# Prefix der systemd-Units auf diesem System
SERVICE_PREFIX = "websdr" if (Path.home() / "websdr").is_dir() else "aufzeichnen"
