#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fingerfreundliche Touch-Widgets für 480x320."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

try:
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore

from .theme import Theme

HEADER_H = 36
FOOTER_H = 60
LIST_TOP = HEADER_H
# LIST_H = height - header - footer


@dataclass
class HitRect:
    name: str
    x: int
    y: int
    w: int
    h: int
    payload: Any = None

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


def _text(draw, xy, text, font, fill):
    try:
        draw.text(xy, text, font=font, fill=fill)
    except Exception:
        draw.text(xy, text, fill=fill)


def _cap_box(draw, font):
    """(top, höhe) der Großbuchstaben 'H' relativ zum Zeichen-Ursprung – für optisch mittigen Text."""
    try:
        bb = draw.textbbox((0, 0), "H", font=font)
        return bb[1], bb[3] - bb[1]
    except Exception:
        return 0, 12


def _text_w(draw, text, font) -> int:
    try:
        return int(draw.textlength(text, font=font))
    except Exception:
        return len(text) * 8


def fit_text(draw, text: str, font, max_width: int) -> str:
    """Text pixelgenau mit … kürzen, damit er niemals aus seiner Box läuft."""
    value = str(text or "")
    if _text_w(draw, value, font) <= max_width:
        return value
    suffix = "…"
    while value and _text_w(draw, value + suffix, font) > max_width:
        value = value[:-1]
    return value + suffix if value else suffix


def draw_text_centered(draw, box, text, font, fill) -> None:
    """Text mittig in der Box (Höhe nach Großbuchstaben-Mitte -> bei allen Labels gleich)."""
    x0, y0, x1, y1 = box
    tw = _text_w(draw, text, font)
    top, ch = _cap_box(draw, font)
    _text(draw, (x0 + (x1 - x0 - tw) // 2, y0 + (y1 - y0 - ch) // 2 - top), text, font, fill)


def draw_text_vcenter(draw, x, y0, y1, text, font, fill) -> None:
    top, ch = _cap_box(draw, font)
    _text(draw, (x, y0 + (y1 - y0 - ch) // 2 - top), text, font, fill)


def draw_play_icon(draw, box, fill) -> None:
    """Gefülltes Dreieck (Play) exakt mittig in der Box."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    hgt = (y1 - y0) * 0.5
    wid = hgt * 0.9
    # optischer Schwerpunkt: Dreieck leicht nach rechts, damit es mittig wirkt
    left = cx - wid / 2.0 + wid * 0.08
    draw.polygon([(left, cy - hgt / 2.0), (left, cy + hgt / 2.0), (left + wid, cy)], fill=fill)


def draw_stop_icon(draw, box, fill) -> None:
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    size = max(3, min(x1 - x0, y1 - y0) // 5)
    draw.rounded_rectangle([cx - size, cy - size, cx + size, cy + size], radius=1, fill=fill)


def draw_antenna_icon(draw, x: int, y: int, color) -> None:
    cx, cy = x + 13, y + 9
    draw.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=color)
    draw.line([cx, cy + 2, cx, cy + 14], fill=color, width=2)
    draw.line([cx, cy + 6, cx - 4, cy + 14], fill=color, width=2)
    draw.line([cx, cy + 6, cx + 4, cy + 14], fill=color, width=2)
    for radius in (7, 11):
        draw.arc([cx - radius, cy - radius, cx + radius, cy + radius], 140, 220, fill=color, width=2)
        draw.arc([cx - radius, cy - radius, cx + radius, cy + radius], -40, 40, fill=color, width=2)


def draw_speaker_icon(draw, box, color, muted: bool = False) -> None:
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    draw.polygon(
        [(cx - 8, cy - 4), (cx - 4, cy - 4), (cx + 1, cy - 8),
         (cx + 1, cy + 8), (cx - 4, cy + 4), (cx - 8, cy + 4)],
        fill=color,
    )
    if muted:
        draw.line([cx + 4, cy - 5, cx + 11, cy + 5], fill=color, width=2)
        draw.line([cx + 11, cy - 5, cx + 4, cy + 5], fill=color, width=2)
    else:
        draw.arc([cx - 4, cy - 6, cx + 7, cy + 6], -55, 55, fill=color, width=2)


def draw_header(img, theme: Theme, *, title: str, sdr_ok: bool, clock: str, hits: list[HitRect]) -> None:
    draw = ImageDraw.Draw(img)
    w = img.width
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    draw.rectangle([0, 0, w, HEADER_H], fill=theme.rgb("header"))
    draw.line([0, HEADER_H - 1, w, HEADER_H - 1], fill=theme.rgb("line"))
    hb = HEADER_H - 1  # nutzbare Höhe über der Trennlinie
    draw_antenna_icon(draw, 3, 7, theme.rgb("accent"))
    title_text = fit_text(draw, title or "WebSDR", theme.font_lg, w - 190)
    draw_text_vcenter(draw, 35, 0, hb, title_text, theme.font_lg, text)
    badge = "SDR OK" if sdr_ok else "Kein SDR"
    bw = 78
    bx = w - bw - 70
    box = (bx, 5, bx + bw, hb - 5)
    draw.rounded_rectangle(
        list(box), radius=9,
        fill=theme.rgb("status_ok") if sdr_ok else theme.rgb("status_error"),
    )
    draw_text_centered(draw, box, badge, theme.font_badge, theme.rgb("status_text"))
    draw_text_vcenter(draw, w - 62, 0, hb, clock, theme.font_md, muted)


ROW_H = 56


def list_metrics(h: int, n: int) -> tuple[int, int]:
    """(Listenhöhe, max. Scroll in Pixeln)."""
    list_h = h - HEADER_H - FOOTER_H
    return list_h, max(0, n * ROW_H - list_h)


def draw_relay_list(
    img,
    theme: Theme,
    *,
    relays: list[dict],
    scroll: int,
    active_id: str,
    monitored_ids: set[str],
    playing: bool,
    hits: list[HitRect],
) -> int:
    """Relaisliste mit Pixel-Scroll (per Touch ziehen). Gibt den begrenzten Offset in px zurück.

    Muss VOR Header/Footer gezeichnet werden: angeschnittene Zeilen werden von diesen überdeckt.
    """
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    list_h, max_scroll = list_metrics(h, len(relays))
    scroll = max(0, min(max_scroll, int(scroll)))
    ltop, lbot = LIST_TOP, LIST_TOP + list_h

    draw.rectangle([0, ltop, w, lbot], fill=theme.rgb("bg"))

    first = scroll // ROW_H
    y = ltop - (scroll % ROW_H)
    right = w - 8 if max_scroll > 0 else w - 6
    for i in range(first, len(relays)):
        if y >= lbot:
            break
        r = relays[i]
        rid = str(r.get("id") or "")
        name = str(r.get("name") or rid)
        freq = r.get("frequency_hz") or 0
        try:
            mhz = f"{float(freq) / 1e6:.3f} MHz"
        except Exception:
            mhz = ""
        open_ = bool(r.get("open"))
        recording = bool(r.get("recording"))
        active = playing and rid == active_id
        monitored = rid in monitored_ids

        c0, c1 = y + 2, y + ROW_H - 4  # Karte
        cmid = (c0 + c1) // 2
        draw.rounded_rectangle(
            [6, c0, right, c1],
            radius=8,
            fill=theme.rgb("selected") if monitored else theme.rgb("card"),
            outline=theme.rgb("accent") if monitored else theme.rgb("line"),
            width=2 if active else 1,
        )
        if active:
            draw.rounded_rectangle([8, c0 + 7, 11, c1 - 7], radius=2, fill=theme.rgb("accent"))
        # Status-Punkt (vertikal mittig zur Karte)
        if recording:
            col = theme.rgb("marker")
        elif open_:
            col = theme.rgb("brand")
        else:
            col = theme.rgb("muted")
        draw.ellipse([15, cmid - 8, 31, cmid + 8], outline=col, width=1)
        draw.ellipse([18, cmid - 5, 28, cmid + 5], fill=col)
        name_limit = (right - 130 if monitored or recording else right - 10) - 36
        _text(draw, (38, y + 7), fit_text(draw, name, theme.font_name, name_limit), theme.font_name, theme.rgb("text"))
        _text(
            draw, (38, y + 30), mhz, theme.font_frequency,
            theme.rgb("text") if monitored else theme.rgb("muted"),
        )

        # Badges rechts, vertikal mittig, größer. ▶-Slot ist fest, REC steht links davon.
        bh = 28
        b0, b1 = cmid - bh // 2, cmid + bh // 2
        play_box = (right - 10 - 44, b0, right - 10, b1)
        if monitored:
            draw.rounded_rectangle(list(play_box), radius=6, fill=theme.rgb("accent"))
            draw_play_icon(draw, play_box, theme.rgb("accent_text"))
        if recording:
            rec_box = (play_box[0] - 8 - 56, b0, play_box[0] - 8, b1)
            draw.rounded_rectangle(list(rec_box), radius=6, fill=theme.rgb("status_error"))
            draw_text_centered(draw, rec_box, "REC", theme.font_badge, (255, 255, 255))

        # Treffer nur im sichtbaren Listenbereich (nicht unter Header/Footer)
        hy0, hy1 = max(ltop, c0), min(lbot, c1)
        if hy1 - hy0 > 4:
            hits.append(HitRect("relay", 6, hy0, right - 6, hy1 - hy0, rid))
        y += ROW_H

    # Dünner Scroll-Indikator (kein Button – Liste wird per Touch geschoben)
    if max_scroll > 0:
        track_h = list_h - 8
        bar_h = max(24, int(track_h * list_h / (list_h + max_scroll)))
        bar_y = ltop + 4 + int((track_h - bar_h) * scroll / max_scroll)
        draw.rounded_rectangle(
            [w - 5, LIST_TOP + 4, w - 2, LIST_TOP + list_h - 4],
            radius=2, fill=theme.rgb("track"),
        )
        draw.rounded_rectangle([w - 5, bar_y, w - 2, bar_y + bar_h], radius=2, fill=theme.rgb("scroll"))
    return scroll


def draw_footer(
    img,
    theme: Theme,
    *,
    playing: bool,
    active_name: str,
    volume: int,
    muted: bool,
    hits: list[HitRect],
) -> None:
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    y0 = h - FOOTER_H
    draw.rectangle([0, y0, w, h], fill=theme.rgb("footer"))
    draw.line([0, y0, w, y0], fill=theme.rgb("line"))
    ty0, ty1 = y0 + 6, h - 6

    def btn(x, label, name, bw=70, *, danger=False):
        box = (x, ty0, x + bw, ty1)
        draw.rounded_rectangle(
            list(box), radius=8,
            fill=theme.rgb("status_error") if danger else theme.rgb("button"),
            outline=theme.rgb("marker") if danger else theme.rgb("button_border"),
            width=1,
        )
        if label:
            draw_text_centered(
                draw, box, label, theme.font_button,
                (255, 255, 255) if danger else theme.rgb("button_text"),
            )
        hits.append(HitRect(name, x, ty0, bw, ty1 - ty0))
        return box

    # Layout 480 px: Stop | Relais | Vol- | Vol% | Vol+ | Mute
    play_box = btn(6, "", "play_toggle", 62)
    icon_box = (play_box[0] + 4, ty0 + 9, play_box[0] + 24, ty1 - 9)
    if playing:
        draw_stop_icon(draw, icon_box, theme.rgb("button_text"))
    else:
        draw_play_icon(draw, icon_box, theme.rgb("button_text"))
    draw_text_centered(
        draw, (play_box[0] + 20, ty0, play_box[2] - 3, ty1),
        "Stop" if playing else "Play", theme.font_sm, theme.rgb("button_text"),
    )

    name_box = (74, ty0, 206, ty1)
    draw.rounded_rectangle(
        list(name_box), radius=8,
        fill=theme.rgb("selected") if playing else theme.rgb("card"),
        outline=theme.rgb("accent") if playing else theme.rgb("line"), width=1,
    )
    status_color = theme.rgb("accent") if playing else theme.rgb("muted")
    draw_text_centered(
        draw, (name_box[0] + 4, ty0 + 2, name_box[2] - 4, ty0 + 16),
        "LIVE AUDIO" if playing else "BEREIT", theme.font_xs, status_color,
    )
    footer_name = fit_text(draw, active_name or "Kein Relais", theme.font_sm, name_box[2] - name_box[0] - 10)
    draw_text_centered(
        draw, (name_box[0] + 4, ty0 + 17, name_box[2] - 4, ty1 - 2),
        footer_name, theme.font_sm, theme.rgb("text"),
    )

    btn(212, "Vol-", "vol_down", 52)
    vol_box = (270, ty0, 326, ty1)
    draw.rounded_rectangle(
        list(vol_box), radius=8, fill=theme.rgb("card"),
        outline=theme.rgb("line"), width=1,
    )
    volume = max(0, min(100, int(volume)))
    vol_txt = "MUTE" if muted else f"{volume}%"
    draw_text_centered(
        draw, (vol_box[0], ty0 + 2, vol_box[2], ty1 - 8),
        vol_txt, theme.font_button, theme.rgb("marker") if muted else theme.rgb("text"),
    )
    bar = (vol_box[0] + 6, ty1 - 8, vol_box[2] - 6, ty1 - 4)
    draw.rounded_rectangle(list(bar), radius=2, fill=theme.rgb("track"))
    fill_w = round((bar[2] - bar[0]) * volume / 100)
    if not muted and fill_w > 0:
        draw.rounded_rectangle([bar[0], bar[1], bar[0] + fill_w, bar[3]], radius=2, fill=theme.rgb("accent"))

    btn(332, "Vol+", "vol_up", 52)
    mute_box = btn(390, "", "mute", 84, danger=muted)
    mute_color = (255, 255, 255) if muted else theme.rgb("button_text")
    draw_speaker_icon(draw, (mute_box[0] + 5, ty0 + 8, mute_box[0] + 30, ty1 - 8), mute_color, muted)
    draw_text_centered(
        draw, (mute_box[0] + 29, ty0, mute_box[2] - 3, ty1),
        "Ton an" if muted else "Mute", theme.font_button, mute_color,
    )
