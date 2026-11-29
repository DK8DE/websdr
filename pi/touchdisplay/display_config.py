#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Defaults und Normalisierung für touchdisplay / local_audio in config.json."""

from __future__ import annotations

from typing import Any

from .theme import THEME_IDS

DEFAULT_LOCAL_AUDIO: dict[str, Any] = {
    "enabled": False,
    "device": "",
    "volume": 50,
    "autostart_playback": False,
    "default_relay": "",
    "latency_ms": 100,
}

DEFAULT_TOUCHDISPLAY: dict[str, Any] = {
    "enabled": False,
    "controller": "st7796",
    "touch_controller": "ft6336u",
    "width": 480,
    "height": 320,
    "spi_speed_hz": 40_000_000,
    "rotation": 90,
    "brightness": 80,
    "led_active_low": False,
    "invert": True,
    "auto_off_enabled": True,
    "auto_off_seconds": 300,
    "wake_on_touch": True,
    "theme": "dark",
    "callsign": "",
    "start_view": "relays",
    "dc_pin": 25,
    "rst_pin": 24,
    "led_pin": 18,
    "touch_int_pin": 17,
    "touch_rst_pin": 27,
    "i2c_bus": 1,
    "i2c_addr": 0x38,
    "spi_bus": 0,
    "spi_cs": 0,
}

_SPI_SPEEDS = (10_000_000, 20_000_000, 32_000_000, 40_000_000)
_ROTATIONS = (0, 90, 180, 270)
_LATENCY = (80, 100, 140, 220)


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def get_local_audio_cfg(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = (raw or {}).get("local_audio") if isinstance((raw or {}).get("local_audio"), dict) else {}
    out = dict(DEFAULT_LOCAL_AUDIO)
    out["enabled"] = bool(src.get("enabled", False))
    out["device"] = str(src.get("device") or "").strip()
    out["volume"] = _clamp_int(src.get("volume", 50), 0, 100, 50)
    out["autostart_playback"] = bool(src.get("autostart_playback", False))
    out["default_relay"] = str(src.get("default_relay") or "").strip()
    lat = _clamp_int(src.get("latency_ms", 100), 40, 400, 100)
    # nächste bekannte Stufe
    out["latency_ms"] = min(_LATENCY, key=lambda x: abs(x - lat))
    return out


def get_touchdisplay_cfg(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = (raw or {}).get("touchdisplay") if isinstance((raw or {}).get("touchdisplay"), dict) else {}
    out = dict(DEFAULT_TOUCHDISPLAY)
    out["enabled"] = bool(src.get("enabled", False))
    out["controller"] = str(src.get("controller") or "st7796").strip().lower() or "st7796"
    out["touch_controller"] = str(src.get("touch_controller") or "ft6336u").strip().lower() or "ft6336u"
    out["width"] = _clamp_int(src.get("width", 480), 160, 800, 480)
    out["height"] = _clamp_int(src.get("height", 320), 120, 600, 320)
    speed = _clamp_int(src.get("spi_speed_hz", 40_000_000), 1_000_000, 48_000_000, 40_000_000)
    out["spi_speed_hz"] = min(_SPI_SPEEDS, key=lambda x: abs(x - speed))
    rot = _clamp_int(src.get("rotation", 90), 0, 270, 90)
    out["rotation"] = min(_ROTATIONS, key=lambda x: abs(x - rot))
    out["brightness"] = _clamp_int(src.get("brightness", 80), 0, 100, 80)
    # Default False: Pin HIGH = Licht an. True = aktiv-low (Pin LOW = an).
    out["led_active_low"] = False if "led_active_low" not in src else bool(src.get("led_active_low"))
    out["invert"] = True if "invert" not in src else bool(src.get("invert"))
    out["auto_off_enabled"] = bool(src.get("auto_off_enabled", True))
    out["auto_off_seconds"] = _clamp_int(src.get("auto_off_seconds", 300), 30, 3600, 300)
    out["wake_on_touch"] = bool(src.get("wake_on_touch", True))
    theme = str(src.get("theme") or "dark").strip().lower()
    out["theme"] = theme if theme in THEME_IDS else "dark"
    out["callsign"] = str(src.get("callsign") or "").strip()[:20]
    out["start_view"] = "relays"
    for key in (
        "dc_pin",
        "rst_pin",
        "led_pin",
        "touch_int_pin",
        "touch_rst_pin",
        "i2c_bus",
        "i2c_addr",
        "spi_bus",
        "spi_cs",
    ):
        out[key] = _clamp_int(src.get(key, DEFAULT_TOUCHDISPLAY[key]), 0, 255, int(DEFAULT_TOUCHDISPLAY[key]))
    return out


def panel_wanted(raw: dict[str, Any] | None) -> bool:
    """True wenn Display-Dienst laufen soll (Audio und/oder Touch aktiv)."""
    return bool(get_local_audio_cfg(raw)["enabled"] or get_touchdisplay_cfg(raw)["enabled"])
