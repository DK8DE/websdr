#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Farbpaletten und Schriften für die Touch-GUI (Webplayer-Design)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from .st7796 import hex_to_565

log = logging.getLogger("websdr.touchdisplay.theme")

try:
    from player_branding import DEFAULT_COLORS, effective_colors
except Exception:  # pragma: no cover
    DEFAULT_COLORS = {
        "dark": {
            "bg": "#0f151c",
            "card": "#18222d",
            "text": "#dde4ea",
            "muted": "#8a99a8",
            "line": "#273544",
            "brand": "#00963f",
            "accent": "#3fb6ff",
            "wave": "#6f8aa3",
            "marker": "#ff5a5a",
            "seg": "#1f3346",
        },
        "light": {
            "bg": "#e8eef2",
            "card": "#ffffff",
            "text": "#1a2332",
            "muted": "#5a6a7a",
            "line": "#c5d0da",
            "brand": "#00963f",
            "accent": "#0d7ab8",
            "wave": "#6f8aa3",
            "marker": "#d63a3a",
            "seg": "#dce8f0",
        },
    }

    def effective_colors(player: dict[str, Any]) -> dict[str, dict[str, str]]:
        return {m: dict(DEFAULT_COLORS[m]) for m in ("dark", "light")}


_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    str(Path(__file__).resolve().parents[2] / "fonts" / "DejaVuSans.ttf"),
]

EXTRA_THEMES: dict[str, dict[str, str]] = {
    "neon-magenta": {
        "bg": "#07111c", "card": "#0d1b2b", "text": "#f4f6fb", "muted": "#a9b5c8",
        "line": "#2a4057", "brand": "#ed009b", "accent": "#ff00ad", "wave": "#ef5abb",
        "marker": "#ff335f", "seg": "#172c43",
    },
    "neon-cyan": {
        "bg": "#080d24", "card": "#171b38", "text": "#f4f5ff", "muted": "#b6bdd5",
        "line": "#30365c", "brand": "#00dce8", "accent": "#00eaf2", "wave": "#1db7d0",
        "marker": "#f52055", "seg": "#22284d",
    },
    "aqua-light": {
        "bg": "#e9f4f2", "card": "#fffdf8", "text": "#09263b", "muted": "#4e6876",
        "line": "#b9d3d1", "brand": "#0abdb2", "accent": "#00cdbf", "wave": "#25a89d",
        "marker": "#f22848", "seg": "#d8f0ed",
    },
    "lime-light": {
        "bg": "#e8f2f9", "card": "#fbfdff", "text": "#0d2238", "muted": "#49657b",
        "line": "#b8cddd", "brand": "#9bea10", "accent": "#96e600", "wave": "#568329",
        "marker": "#e72935", "seg": "#d9e8f3",
    },
    "amber-dark": {
        "bg": "#04171a", "card": "#102328", "text": "#f4f6f4", "muted": "#abc1c3",
        "line": "#285158", "brand": "#05a850", "accent": "#ff9700", "wave": "#ffab22",
        "marker": "#f0443f", "seg": "#12373d",
    },
    "orange-light": {
        "bg": "#eeeae4", "card": "#fffdf9", "text": "#082c35", "muted": "#5c7074",
        "line": "#c8c1b9", "brand": "#25a641", "accent": "#ff6630", "wave": "#08717a",
        "marker": "#ff5735", "seg": "#e6e1db",
    },
    "ocean-dark": {
        "bg": "#061827", "card": "#102b3d", "text": "#e5f4ff", "muted": "#9ab5c8",
        "line": "#28526a", "brand": "#16c45a", "accent": "#38bdf8", "wave": "#62cee9",
        "marker": "#ff414d", "seg": "#16394d", "header": "#071c2b", "footer": "#071c2b",
        "selected": "#123f58", "button": "#16394d", "button_border": "#347a9b",
        "button_text": "#e5f4ff", "accent_text": "#061827", "track": "#102b3d", "scroll": "#4389aa",
    },
    "ocean-light": {
        "bg": "#e1f2fc", "card": "#f5faff", "text": "#10243d", "muted": "#46637d",
        "line": "#b0d3ea", "brand": "#008b39", "accent": "#0074d9", "wave": "#3197d5",
        "marker": "#d62839", "seg": "#d5eaf8", "header": "#d9effc", "footer": "#d9effc",
        "selected": "#bde4fa", "button": "#d6ecfa", "button_border": "#8dbfdf",
        "button_text": "#10243d", "accent_text": "#ffffff", "track": "#d0e5f3", "scroll": "#75a9cd",
    },
    "emerald-dark": {
        "bg": "#061e16", "card": "#102f23", "text": "#e5f7ec", "muted": "#9cbdaa",
        "line": "#29563f", "brand": "#18c957", "accent": "#39d86d", "wave": "#8bea90",
        "marker": "#ff414d", "seg": "#163c2b", "header": "#09251a", "footer": "#09251a",
        "selected": "#184d30", "button": "#163c2b", "button_border": "#378658",
        "button_text": "#e5f7ec", "accent_text": "#062514", "track": "#102f23", "scroll": "#459b68",
    },
    "emerald-light": {
        "bg": "#e8f8e9", "card": "#f8fdf9", "text": "#102d20", "muted": "#476b57",
        "line": "#baddc3", "brand": "#008b39", "accent": "#087d38", "wave": "#3aaa60",
        "marker": "#d62839", "seg": "#d5efdb", "header": "#dff5e2", "footer": "#dff5e2",
        "selected": "#c0eec8", "button": "#d5efdb", "button_border": "#8bcb9a",
        "button_text": "#102d20", "accent_text": "#ffffff", "track": "#d4eada", "scroll": "#78b88b",
    },
    "purple-dark": {
        "bg": "#170e29", "card": "#26183c", "text": "#f1e8ff", "muted": "#b9aacd",
        "line": "#503b6b", "brand": "#18c957", "accent": "#b36aff", "wave": "#c790ff",
        "marker": "#ff414d", "seg": "#34204e", "header": "#1d1130", "footer": "#1d1130",
        "selected": "#46266c", "button": "#34204e", "button_border": "#8650ba",
        "button_text": "#f1e8ff", "accent_text": "#170e29", "track": "#26183c", "scroll": "#855ab5",
    },
    "purple-light": {
        "bg": "#efebfc", "card": "#fcfaff", "text": "#25153d", "muted": "#695981",
        "line": "#d1c3ed", "brand": "#008b39", "accent": "#7928d8", "wave": "#9860de",
        "marker": "#d62839", "seg": "#e5dcf8", "header": "#e9e1fb", "footer": "#e9e1fb",
        "selected": "#ddd0f7", "button": "#e5dcf8", "button_border": "#bba1e8",
        "button_text": "#25153d", "accent_text": "#ffffff", "track": "#e4daf5", "scroll": "#aa90d8",
    },
}

THEME_IDS = ("dark", "light", *EXTRA_THEMES.keys())

THEME_NAMES = {
    "dark": "Standard Dark", "light": "Standard Light",
    "neon-magenta": "Neon Magenta", "neon-cyan": "Neon Cyan",
    "aqua-light": "Aqua Light", "lime-light": "Lime Light",
    "amber-dark": "Amber Dark", "orange-light": "Orange Light",
    "ocean-dark": "Ocean Blue Dark", "ocean-light": "Ocean Blue Light",
    "emerald-dark": "Emerald Green Dark", "emerald-light": "Emerald Green Light",
    "purple-dark": "Royal Purple Dark", "purple-light": "Royal Purple Light",
}


def mix_color(first: str, second: str, amount: float) -> str:
    amount = max(0.0, min(1.0, amount))
    a, b = first.lstrip("#"), second.lstrip("#")
    values = [
        round(int(a[i : i + 2], 16) * (1.0 - amount) + int(b[i : i + 2], 16) * amount)
        for i in (0, 2, 4)
    ]
    return "#{:02x}{:02x}{:02x}".format(*values)


def load_font(size: int, bold: bool = False):
    try:
        from PIL import ImageFont
    except Exception:
        return None
    paths = list(_FONT_CANDIDATES)
    if bold:
        paths = [p for p in paths if "Bold" in p] + paths
    for p in paths:
        try:
            if Path(p).is_file():
                return ImageFont.truetype(p, size=size)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


class Theme:
    def __init__(self, mode: str = "dark", player_cfg: Optional[dict] = None) -> None:
        requested = str(mode).strip().lower()
        self.mode = requested if requested in THEME_IDS else "dark"
        colors = effective_colors(player_cfg or {})
        if self.mode in EXTRA_THEMES:
            self.hex = dict(EXTRA_THEMES[self.mode])
        else:
            self.hex = dict(colors.get(self.mode) or DEFAULT_COLORS[self.mode])
        defaults = {
            "header": self.hex["card"],
            "footer": self.hex["card"],
            "selected": mix_color(self.hex["card"], self.hex["accent"], 0.20),
            "button": self.hex["seg"],
            "button_border": self.hex["line"],
            "button_text": self.hex["text"],
            "accent_text": "#ffffff",
            "track": self.hex["bg"],
            "scroll": self.hex["muted"],
            "status_ok": "#008c3d",
            "status_error": "#c92536",
            "status_text": "#ffffff",
        }
        for key, value in defaults.items():
            self.hex.setdefault(key, value)
        self.c565 = {k: hex_to_565(v) for k, v in self.hex.items()}
        self.font_xs = load_font(11)
        self.font_sm = load_font(14)
        self.font_md = load_font(16)
        self.font_lg = load_font(18, bold=True)
        self.font_xl = load_font(22, bold=True)
        self.font_name = load_font(16, bold=True)
        self.font_button = load_font(14, bold=True)
        self.font_frequency = load_font(13)
        self.font_badge = load_font(12, bold=True)

    def rgb(self, key: str) -> tuple[int, int, int]:
        h = (self.hex.get(key) or "#000000").lstrip("#")
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
