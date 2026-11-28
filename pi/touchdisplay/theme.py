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
}

THEME_IDS = ("dark", "light", *EXTRA_THEMES.keys())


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
        self.c565 = {k: hex_to_565(v) for k, v in self.hex.items()}
        self.font_sm = load_font(14)
        self.font_md = load_font(16)
        self.font_lg = load_font(18, bold=True)
        self.font_xl = load_font(22, bold=True)

    def rgb(self, key: str) -> tuple[int, int, int]:
        h = (self.hex.get(key) or "#000000").lstrip("#")
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
