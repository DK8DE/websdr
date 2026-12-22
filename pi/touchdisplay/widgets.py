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


def _t(locale: str, key: str, **kwargs: Any) -> str:
    """Übersetzung für LCD-Texte (Config-Standardsprache)."""
    try:
        from i18n_lib import t as i18n_t

        return i18n_t(key, locale, **kwargs)
    except Exception:
        return key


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


def draw_header(
    img,
    theme: Theme,
    *,
    title: str,
    sdr_ok: bool,
    clock_local: str,
    clock_utc: str,
    hits: list[HitRect],
    locale: str = "de",
) -> None:
    draw = ImageDraw.Draw(img)
    w = img.width
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    draw.rectangle([0, 0, w, HEADER_H], fill=theme.rgb("header"))
    draw.line([0, HEADER_H - 1, w, HEADER_H - 1], fill=theme.rgb("line"))
    hb = HEADER_H - 1  # nutzbare Höhe über der Trennlinie
    draw_antenna_icon(draw, 3, 7, theme.rgb("accent"))
    # Rechts: Uhren nebeneinander (font_md), dann SDR-Badge ganz rechts
    font_c = theme.font_md
    pad_r = 4
    gap = 8
    bw = 78
    line_l = f"{_t(locale, 'lcd.clock_local')} {clock_local}"
    line_u = f"UTC {clock_utc}"
    tw_l = _text_w(draw, line_l, font_c)
    tw_u = _text_w(draw, line_u, font_c)
    clock_gap = 10
    clocks_w = tw_l + clock_gap + tw_u
    bx = w - pad_r - bw
    clock_x0 = bx - gap - clocks_w
    title_text = fit_text(draw, title or "WebSDR", theme.font_lg, max(80, clock_x0 - 40))
    draw_text_vcenter(draw, 35, 0, hb, title_text, theme.font_lg, text)
    draw_text_vcenter(draw, clock_x0, 0, hb, line_l, font_c, text)
    draw_text_vcenter(draw, clock_x0 + tw_l + clock_gap, 0, hb, line_u, font_c, muted)
    badge = _t(locale, "lcd.sdr_ok" if sdr_ok else "lcd.sdr_none")
    box = (bx, 5, bx + bw, hb - 5)
    draw.rounded_rectangle(
        list(box), radius=9,
        fill=theme.rgb("status_ok") if sdr_ok else theme.rgb("status_error"),
    )
    draw_text_centered(draw, box, badge, theme.font_badge, theme.rgb("status_text"))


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
        if str(r.get("kind") or "") == "fmnet" or r.get("tg"):
            tg = r.get("tg")
            if tg is None and isinstance(freq, (int, float)) and float(freq) < 1e6:
                tg = int(freq)
            mhz = f"TG {tg}" if tg else "FM"
        else:
            try:
                mhz = f"{float(freq) / 1e6:.3f} MHz"
            except Exception:
                mhz = ""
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
        # Status-Punkt links: grün = auf Mithören, sonst dunkel/aus
        if monitored:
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
    locale: str = "de",
    file_playback: bool = False,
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
        _t(locale, "lcd.stop" if playing else "lcd.play"),
        theme.font_sm, theme.rgb("button_text"),
    )

    name_box = (74, ty0, 206, ty1)
    draw.rounded_rectangle(
        list(name_box), radius=8,
        fill=theme.rgb("selected") if playing else theme.rgb("card"),
        outline=theme.rgb("accent") if playing else theme.rgb("line"), width=1,
    )
    status_color = theme.rgb("accent") if (playing or file_playback) else theme.rgb("muted")
    if file_playback:
        status_key = "lcd.player_rec"
    elif playing:
        status_key = "lcd.live_audio"
    else:
        status_key = "lcd.ready"
    draw_text_centered(
        draw, (name_box[0] + 4, ty0 + 2, name_box[2] - 4, ty0 + 16),
        _t(locale, status_key),
        theme.font_xs, status_color,
    )
    footer_name = fit_text(
        draw, active_name or _t(locale, "lcd.no_relay"),
        theme.font_sm, name_box[2] - name_box[0] - 10,
    )
    draw_text_centered(
        draw, (name_box[0] + 4, ty0 + 17, name_box[2] - 4, ty1 - 2),
        footer_name, theme.font_sm, theme.rgb("text"),
    )

    btn(212, _t(locale, "lcd.vol_down"), "vol_down", 52)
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

    btn(332, _t(locale, "lcd.vol_up"), "vol_up", 52)
    mute_box = btn(390, "", "mute", 84, danger=muted)
    mute_color = (255, 255, 255) if muted else theme.rgb("button_text")
    draw_speaker_icon(draw, (mute_box[0] + 5, ty0 + 8, mute_box[0] + 30, ty1 - 8), mute_color, muted)
    draw_text_centered(
        draw, (mute_box[0] + 29, ty0, mute_box[2] - 3, ty1),
        _t(locale, "lcd.unmute" if muted else "lcd.mute"),
        theme.font_button, mute_color,
    )


def _bar_fill(draw, box, pct: float, fill, track) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=4, fill=track)
    pct = max(0.0, min(1.0, float(pct)))
    fw = int((x1 - x0) * pct)
    if fw > 2:
        draw.rounded_rectangle([x0, y0, x0 + fw, y1], radius=4, fill=fill)


def _mix_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _fill_color_for_pct(theme: Theme, pct: float, ok: bool) -> tuple[int, int, int]:
    if not ok:
        return theme.rgb("status_error")
    # niedrig = brand/grün, hoch = marker/rot
    if pct < 0.55:
        return theme.rgb("brand") if "brand" in theme.hex else theme.rgb("accent")
    if pct < 0.80:
        return _mix_rgb(theme.rgb("accent"), theme.rgb("marker"), (pct - 0.55) / 0.25)
    return theme.rgb("marker")


def _fmt_db_size(size_kb: Any) -> str:
    try:
        kb = int(size_kb or 0)
    except (TypeError, ValueError):
        return "—"
    if kb >= 1024 * 1024:
        return f"{kb / (1024 * 1024):.1f} GB"
    if kb >= 1024:
        return f"{kb / 1024:.1f} MB"
    return f"{kb} kB"


def _fmt_gb(v: Any) -> str:
    try:
        return f"{float(v):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return "—"


def _text_right(draw, x1: int, y: int, text: str, font, fill) -> None:
    _text(draw, (x1 - _text_w(draw, text, font), y), text, font, fill)


def draw_system_dashboard(
    img,
    theme: Theme,
    *,
    storage: dict,
    ips: list[str],
    services: list[dict],
    host: dict,
    db: dict | None = None,
    ntp: dict | None = None,
    locale: str = "de",
    ap_active: bool = False,
) -> None:
    """System-Status im Kachel-Stil: Speicher, CPU/RAM/Temp, Netz/DB/Zeitserver."""
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    pad = 6
    gap = 6
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    tile_fill = theme.rgb("button")
    tile_line = theme.rgb("button_border")
    track = theme.rgb("track")
    ok_col = theme.rgb("status_ok")
    err_col = theme.rgb("status_error")

    def tile(box: tuple[int, int, int, int]) -> None:
        draw.rounded_rectangle(list(box), radius=10, fill=tile_fill, outline=tile_line, width=1)

    def head(x0: int, y0: int, x1: int, label: str, ok: Optional[bool]) -> int:
        lx = x0 + 10
        if ok is not None:
            draw.ellipse([x0 + 10, y0 + 10, x0 + 20, y0 + 20], fill=ok_col if ok else err_col)
            lx = x0 + 26
        _text(draw, (lx, y0 + 6), fit_text(draw, label, theme.font_name, x1 - lx - 8), theme.font_name, text)
        return lx

    y = HEADER_H + 4
    _text(draw, (pad + 4, y), _t(locale, "lcd.status_hint"), theme.font_sm, muted)
    y += 20

    # --- Zeile 1: Speicherziele (+ FTP) ---
    labels = {"usb": "lcd.usb", "nas": "lcd.nas", "sd": "lcd.sd"}
    st_tiles: list[dict[str, Any]] = []
    for key in ("usb", "nas", "sd"):
        st = storage.get(key) if isinstance(storage, dict) else None
        if not isinstance(st, dict):
            continue
        if key != "sd" and not st.get("enabled"):
            continue
        free, total = st.get("free_gb"), st.get("total_gb")
        usable = bool(st.get("usable", True)) if key != "sd" else True
        pct, detail = 0.0, ""
        if isinstance(free, (int, float)) and isinstance(total, (int, float)) and total > 0:
            pct = max(0.0, min(1.0, 1.0 - float(free) / float(total)))
            detail = _t(locale, "lcd.free_of", free=_fmt_gb(free), total=_fmt_gb(total))
        elif not usable:
            detail = str(st.get("message") or _t(locale, "lcd.offline"))
        st_tiles.append({"label": _t(locale, labels[key]), "pct": pct, "detail": detail, "ok": usable})
    ftp = storage.get("ftp") if isinstance(storage, dict) else None
    if isinstance(ftp, dict) and ftp.get("enabled"):
        st_tiles.append({"label": _t(locale, "lcd.ftp"), "ftp": True, "ok": True})
    st_tiles = st_tiles[:4]
    n = max(1, len(st_tiles))
    row1_h = 74
    tw = (w - pad * 2 - gap * (n - 1)) // n
    for i, t in enumerate(st_tiles):
        x0 = pad + i * (tw + gap)
        x1 = x0 + tw
        box = (x0, y, x1, y + row1_h)
        tile(box)
        ok = bool(t["ok"])
        head(x0, y, x1 - 52, t["label"], ok)
        if t.get("ftp"):
            _text_right(draw, x1 - 10, y + 4, _t(locale, "lcd.ftp_on"), theme.font_lg, theme.rgb("accent"))
            _text(draw, (x0 + 10, y + 30), fit_text(draw, _t(locale, "lcd.ftp_archive"), theme.font_xs, tw - 20), theme.font_xs, muted)
            _bar_fill(draw, (x0 + 10, y + row1_h - 22, x1 - 10, y + row1_h - 12), 1.0, theme.rgb("accent"), track)
            continue
        pct = float(t["pct"])
        _text_right(
            draw, x1 - 10, y + 4, f"{int(round(pct * 100))}%" if ok else "!", theme.font_xl,
            text if ok else err_col,
        )
        _text(
            draw, (x0 + 10, y + 32),
            fit_text(draw, t["detail"] or _t(locale, "lcd.offline"), theme.font_xs, tw - 20),
            theme.font_xs, muted,
        )
        _bar_fill(
            draw, (x0 + 10, y + row1_h - 22, x1 - 10, y + row1_h - 12),
            pct if ok else 0.0, _fill_color_for_pct(theme, pct, ok), track,
        )
    y += row1_h + gap

    # --- Zeile 2: CPU / RAM / Temp ---
    host = host if isinstance(host, dict) else {}
    load_pct = host.get("load_pct") or [None]
    cpu_raw = load_pct[0] if isinstance(load_pct, list) and load_pct else None
    try:
        cpu_f = float(cpu_raw) / 100.0 if cpu_raw is not None else 0.0
    except (TypeError, ValueError):
        cpu_f = 0.0
    ram_raw = host.get("mem_used_pct")
    try:
        ram_f = float(ram_raw or 0) / 100.0
    except (TypeError, ValueError):
        ram_f = 0.0
    try:
        temp_f = None if host.get("temp_c") is None else float(host.get("temp_c"))
    except (TypeError, ValueError):
        temp_f = None
    temp_pct = 0.0 if temp_f is None else max(0.0, min(1.0, (temp_f - 30.0) / 50.0))
    temp_ok = temp_f is None or temp_f < 75
    mem_detail = ""
    try:
        mt = float(host.get("mem_total_mb") or 0)
        if mt > 0:
            mem_detail = _t(locale, "lcd.ram_of", used=f"{mt * ram_f / 1024:.1f}", total=f"{mt / 1024:.1f}")
    except (TypeError, ValueError):
        pass
    load_detail = ""
    la = host.get("load") or host.get("loadavg")
    if isinstance(la, (list, tuple)) and la:
        try:
            load_detail = _t(locale, "lcd.load", v=" / ".join(f"{float(x):.2f}" for x in la[:3]))
        except (TypeError, ValueError):
            load_detail = ""
    temp_detail = _t(locale, "lcd.temp_ok") if temp_ok else _t(locale, "lcd.temp_hot")
    if host.get("fan_present") and host.get("fan_rpm") is not None:
        try:
            temp_detail = _t(locale, "lcd.fan_rpm", rpm=int(host.get("fan_rpm")))
        except (TypeError, ValueError):
            pass
    host_tiles = (
        (_t(locale, "lcd.cpu"), cpu_f, f"{int(round(cpu_f * 100))}%" if cpu_raw is not None else "—", True, load_detail),
        (_t(locale, "lcd.ram"), ram_f, f"{int(round(ram_f * 100))}%" if ram_raw is not None else "—", True, mem_detail),
        (_t(locale, "lcd.temp"), temp_pct, f"{temp_f:.0f}°C" if temp_f is not None else "—", temp_ok, temp_detail),
    )
    row2_h = 74
    hw = (w - pad * 2 - gap * 2) // 3
    for i, (label, pct, value, ok, detail) in enumerate(host_tiles):
        x0 = pad + i * (hw + gap)
        x1 = x0 + hw
        tile((x0, y, x1, y + row2_h))
        head(x0, y, x1 - 60, label, None)
        _text_right(draw, x1 - 10, y + 4, value, theme.font_xl, text if ok else err_col)
        if detail:
            _text(draw, (x0 + 10, y + 32), fit_text(draw, detail, theme.font_xs, hw - 20), theme.font_xs, muted)
        _bar_fill(
            draw, (x0 + 10, y + row2_h - 22, x1 - 10, y + row2_h - 12),
            pct, _fill_color_for_pct(theme, pct, ok), track,
        )
    y += row2_h + gap

    # --- Zeile 3: Netz / Datenbank / Zeitserver ---
    db = db if isinstance(db, dict) else {}
    ntp = ntp if isinstance(ntp, dict) else {}
    db_ok = bool(db.get("ok", True)) if db else True
    db_value = _fmt_db_size(db.get("size_kb")) if db else "—"
    rec_n = 0
    try:
        rec_n = int(db.get("recordings") or 0)
    except (TypeError, ValueError):
        rec_n = 0
    db_detail = _t(locale, "lcd.db_recs", n=f"{rec_n:,}".replace(",", ".")) if rec_n else ""
    if db and not db_ok:
        db_value = _t(locale, "common.error")
        db_detail = str(db.get("detail") or "")

    ntp_on = bool(ntp.get("ntp_enabled")) if ntp else False
    ntp_sync = bool(ntp.get("ntp_synchronized")) if ntp else False
    if not ntp:
        host_ntp = host.get("ntp_sync")
        if host_ntp is not None:
            ntp_on, ntp_sync = True, bool(host_ntp)
    servers = str(ntp.get("ntp_servers") or "").strip()
    first_srv = servers.split()[0] if servers else ""
    if not ntp_on:
        ntp_value, ntp_ok, ntp_detail = _t(locale, "lcd.ntp_off_value"), False, _t(locale, "conn.ntp_off")
    elif ntp_sync:
        ntp_value, ntp_ok, ntp_detail = _t(locale, "lcd.ntp_sync_value"), True, first_srv
    else:
        ntp_value, ntp_ok, ntp_detail = _t(locale, "lcd.ntp_pending_value"), False, first_srv or _t(locale, "lcd.ntp_waiting")

    net_ok = bool(ips)
    net_value = ips[0] if ips else _t(locale, "lcd.no_ip")
    if ap_active:
        net_detail = _t(locale, "lcd.accesspoint")
    elif len(ips) > 1:
        net_detail = ips[1]
    else:
        try:
            import socket

            net_detail = socket.gethostname()
        except Exception:
            net_detail = ""
    bottom = (
        (_t(locale, "lcd.net"), net_ok, net_value, net_detail),
        (_t(locale, "lcd.db"), db_ok, db_value, db_detail),
        (_t(locale, "lcd.ntp"), ntp_ok, ntp_value, ntp_detail),
    )
    row3_h = h - pad - y
    for i, (label, ok, value, detail) in enumerate(bottom):
        x0 = pad + i * (hw + gap)
        x1 = x0 + hw
        tile((x0, y, x1, y + row3_h))
        head(x0, y, x1, label, ok)
        font = theme.font_lg
        for f in (theme.font_lg, theme.font_name, theme.font_md, theme.font_sm):
            font = f
            if _text_w(draw, value, f) <= hw - 20:
                break
        _text(draw, (x0 + 10, y + 30), fit_text(draw, value, font, hw - 20), font, text if ok else err_col)
        if detail:
            _text(draw, (x0 + 10, y + row3_h - 18), fit_text(draw, detail, theme.font_xs, hw - 20), theme.font_xs, muted)


REC_ROW_H = 34


def recordings_metrics(h: int, n: int) -> tuple[int, int, int]:
    """(Listen-Top, Listenhöhe, max. Scroll)."""
    top = HEADER_H + 6
    list_h = h - top - 6
    return top, list_h, max(0, n * REC_ROW_H - list_h)


def draw_recordings_page(
    img,
    theme: Theme,
    *,
    rec_counts: list[tuple[str, int]],
    scroll: int,
    locale: str = "de",
) -> int:
    """Aufnahmezähler mit Balken; vertikal scrollbar. Gibt begrenzten Scroll zurück."""
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    pad = 6
    card = theme.rgb("card")
    line = theme.rgb("line")
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    track = theme.rgb("track")
    items = list(rec_counts or [])
    top, list_h, max_scroll = recordings_metrics(h, len(items))
    scroll = max(0, min(max_scroll, int(scroll)))

    draw.rounded_rectangle([pad, top - 2, w - pad, top + list_h + 2], radius=10, fill=card, outline=line, width=1)
    _text(draw, (pad + 10, top), _t(locale, "lcd.recs_per_relay"), theme.font_lg, muted)

    body_top = top + 26
    body_h = list_h - 26
    if not items:
        _text(draw, (pad + 10, body_top + 8), _t(locale, "lcd.no_data"), theme.font_lg, muted)
        return 0

    max_c = max((int(c) for _n, c in items), default=1) or 1
    name_w = 150
    bar_x0 = pad + 10 + name_w
    bar_x1 = w - pad - 72
    first = scroll // REC_ROW_H
    y = body_top - (scroll % REC_ROW_H)
    bot = body_top + body_h
    for i in range(first, len(items)):
        if y >= bot:
            break
        name, count = items[i]
        if y + 6 >= body_top:
            _text(
                draw, (pad + 10, y + 5),
                fit_text(draw, str(name), theme.font_lg, name_w - 4),
                theme.font_lg, text,
            )
            pct = max(0.0, min(1.0, float(count) / float(max_c)))
            by0, by1 = y + 9, y + 24
            if by1 <= bot and by0 >= body_top:
                _bar_fill(draw, (bar_x0, by0, bar_x1, by1), pct, theme.rgb("accent"), track)
                _text(draw, (bar_x1 + 8, y + 5), str(int(count)), theme.font_lg, muted)
        y += REC_ROW_H

    # Scrollbalken immer zeichnen wenn Inhalt länger als Sichtbereich
    if max_scroll > 0:
        track_h = body_h - 4
        bar_h = max(20, int(track_h * body_h / (body_h + max_scroll)))
        bar_y = body_top + 2 + int((track_h - bar_h) * scroll / max_scroll)
        draw.rounded_rectangle(
            [w - pad - 6, body_top + 2, w - pad - 2, bot - 2],
            radius=2, fill=track,
        )
        draw.rounded_rectangle(
            [w - pad - 6, bar_y, w - pad - 2, bar_y + bar_h],
            radius=2, fill=theme.rgb("scroll"),
        )
    return scroll


CONTROL_SERVICES = ("multi-rx", "upload", "transcript", "web", "display")


def service_label(locale: str, key: str) -> str:
    return _t(locale, f"lcd.svc_{key.replace('-', '_')}")


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def draw_control_page(
    img,
    theme: Theme,
    *,
    services: list[dict],
    transcript: dict,
    upload_open: dict,
    locale: str = "de",
    confirm: str = "",
    flash: str = "",
    hits: list[HitRect],
) -> None:
    """System-Steuerung: Dienste neu starten, Transkript/Upload-Status, Pi Power."""
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    pad = 6
    gap = 6
    card = theme.rgb("card")
    line = theme.rgb("line")
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    btn_fill = theme.rgb("button")
    btn_line = theme.rgb("button_border")
    btn_text = theme.rgb("button_text")
    ok_col = theme.rgb("status_ok")
    err_col = theme.rgb("status_error")

    def _rect_hit(name: str, box: tuple[int, int, int, int], payload: Any = None) -> None:
        hits.append(HitRect(name, box[0], box[1], box[2] - box[0], box[3] - box[1], payload))

    # --- Überschrift / Rückmeldung ---
    y = HEADER_H + 4
    if flash:
        _text(draw, (pad + 4, y), fit_text(draw, flash, theme.font_sm, w - pad * 2 - 8), theme.font_sm, theme.rgb("accent"))
    else:
        _text(draw, (pad + 4, y), _t(locale, "lcd.svc_hint"), theme.font_sm, muted)
    y += 20

    # --- Dienst-Kacheln (3 × 2), Antippen = Neustart ---
    by_key = {str(s.get("key") or ""): s for s in (services or []) if isinstance(s, dict)}
    cols, tile_h = 3, 48
    tile_w = (w - pad * 2 - gap * (cols - 1)) // cols
    tiles: list[tuple[str, Any]] = [("svc_restart", k) for k in CONTROL_SERVICES]
    tiles.append(("svc_restart_all", None))
    for i, (name, key) in enumerate(tiles):
        x0 = pad + (i % cols) * (tile_w + gap)
        y0 = y + (i // cols) * (tile_h + gap)
        box = (x0, y0, x0 + tile_w, y0 + tile_h)
        if name == "svc_restart_all":
            draw.rounded_rectangle(list(box), radius=10, fill=theme.rgb("accent"))
            fg = theme.rgb("accent_text")
            draw_text_centered(draw, (x0, y0 + 4, x0 + tile_w, y0 + 24), _t(locale, "lcd.svc_restart_all"), theme.font_name, fg)
            draw_text_centered(draw, (x0, y0 + 24, x0 + tile_w, y0 + tile_h - 4), _t(locale, "lcd.svc_restart_all2"), theme.font_name, fg)
        else:
            svc = by_key.get(str(key)) or {}
            state = str(svc.get("active") or "")
            active = state == "active"
            draw.rounded_rectangle(list(box), radius=10, fill=btn_fill, outline=btn_line, width=1)
            draw.ellipse([x0 + 10, y0 + 10, x0 + 20, y0 + 20], fill=ok_col if active else err_col)
            _text(
                draw, (x0 + 26, y0 + 6),
                fit_text(draw, service_label(locale, str(key)), theme.font_name, tile_w - 54), theme.font_name, btn_text,
            )
            if active:
                sub = _t(locale, "lcd.svc_running")
                rt = str(svc.get("runtime_human") or "")
                if rt and rt != "—":
                    sub = f"{sub} · {rt}"
            elif state in ("failed",):
                sub = _t(locale, "lcd.svc_failed")
            elif state in ("activating", "reloading"):
                sub = _t(locale, "lcd.svc_starting")
            else:
                sub = _t(locale, "lcd.svc_stopped")
            _text(
                draw, (x0 + 10, y0 + 28),
                fit_text(draw, sub, theme.font_xs, tile_w - 40), theme.font_xs, muted if active else err_col,
            )
            # Neustart-Symbol rechts
            draw_text_centered(draw, (x0 + tile_w - 30, y0, x0 + tile_w - 4, y0 + tile_h), "\u21bb", theme.font_xl, muted)
        _rect_hit(name, box, key)
    y += 2 * tile_h + gap + gap

    # --- Status: Transkript | Upload offen ---
    tr = transcript if isinstance(transcript, dict) else {}
    counts = tr.get("counts") if isinstance(tr.get("counts"), dict) else {}
    open_n = _int(counts.get("pending")) + _int(counts.get("running"))
    done_n = _int(counts.get("done"))
    total_n = sum(_int(counts.get(k)) for k in ("pending", "running", "done", "error", "skipped"))
    remote = bool(tr.get("remote")) or str(tr.get("mode") or "") == "remote"
    tr_on = bool(tr.get("enabled", True)) or remote
    uo = upload_open if isinstance(upload_open, dict) else {}

    power_h = 36
    st_h = h - pad - power_h - gap - y
    draw.rounded_rectangle([pad, y, w - pad, y + st_h], radius=10, fill=card, outline=line, width=1)
    half = (w - pad * 2) // 2
    mid_x = pad + half
    draw.line([mid_x, y + 8, mid_x, y + st_h - 8], fill=line, width=1)

    tr_title = _t(locale, "lcd.transcript")
    if remote:
        tr_title = f"{tr_title} · {_t(locale, 'lcd.remote')}"
    elif not tr_on:
        tr_title = f"{tr_title} · {_t(locale, 'common.off')}"
    sections = (
        (pad, tr_title, (
            (_t(locale, "lcd.tr_open"), open_n, open_n > 0),
            (_t(locale, "lcd.tr_done"), done_n, False),
            (_t(locale, "lcd.tr_total"), total_n, False),
        )),
        (mid_x, _t(locale, "lcd.upload_open_h"), (
            (_t(locale, "lcd.usb"), _int(uo.get("usb")), _int(uo.get("usb")) > 0),
            (_t(locale, "lcd.nas"), _int(uo.get("nas")), _int(uo.get("nas")) > 0),
            (_t(locale, "lcd.ftp"), _int(uo.get("ftp")), _int(uo.get("ftp")) > 0),
        )),
    )
    for sx, title, vals in sections:
        _text(draw, (sx + 10, y + 5), fit_text(draw, title, theme.font_sm, half - 20), theme.font_sm, muted)
        cw = (half - 12) // 3
        for j, (lbl, val, hot) in enumerate(vals):
            cx0 = sx + 6 + j * cw
            draw_text_centered(draw, (cx0, y + 24, cx0 + cw, y + 38), lbl, theme.font_xs, muted)
            num = f"{val:,}".replace(",", ".")
            font = theme.font_xl
            for f in (theme.font_xl, theme.font_lg, theme.font_md, theme.font_sm):
                font = f
                if _text_w(draw, num, f) <= cw - 6:
                    break
            draw_text_centered(
                draw, (cx0, y + 38, cx0 + cw, y + st_h - 4), num, font,
                theme.rgb("accent") if hot else text,
            )

    # --- Power ---
    bw = (w - pad * 2 - gap) // 2
    py0 = h - pad - power_h
    reboot_box = (pad, py0, pad + bw, h - pad)
    off_box = (pad + bw + gap, py0, w - pad, h - pad)
    draw.rounded_rectangle(list(reboot_box), radius=10, fill=btn_fill, outline=btn_line, width=1)
    draw_text_centered(draw, reboot_box, _t(locale, "lcd.reboot"), theme.font_name, btn_text)
    _rect_hit("pi_reboot", reboot_box)
    draw.rounded_rectangle(list(off_box), radius=10, fill=err_col)
    draw_text_centered(draw, off_box, _t(locale, "lcd.poweroff"), theme.font_name, (255, 255, 255))
    _rect_hit("pi_poweroff", off_box)

    # --- Sicherheitsabfrage ---
    if confirm in ("reboot", "poweroff"):
        hits.clear()
        try:
            base = img.convert("RGBA")
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 150))
            img.paste(Image.alpha_composite(base, overlay).convert("RGB"))
        except Exception:
            draw.rectangle([0, 0, w, h], fill=(10, 14, 20))
        draw = ImageDraw.Draw(img)
        cw, ch = w - 40, 150
        cx0 = (w - cw) // 2
        cy0 = (h - ch) // 2 + HEADER_H // 2
        draw.rounded_rectangle(
            [cx0, cy0, cx0 + cw, cy0 + ch], radius=14, fill=card, outline=line, width=2,
        )
        qkey = "lcd.confirm_reboot" if confirm == "reboot" else "lcd.confirm_poweroff"
        draw_text_centered(
            draw, (cx0 + 8, cy0 + 14, cx0 + cw - 8, cy0 + 44),
            _t(locale, qkey), theme.font_xl, text,
        )
        hint_key = "lcd.confirm_hint_reboot" if confirm == "reboot" else "lcd.confirm_hint_poweroff"
        draw_text_centered(
            draw, (cx0 + 8, cy0 + 44, cx0 + cw - 8, cy0 + 66),
            fit_text(draw, _t(locale, hint_key), theme.font_sm, cw - 20), theme.font_sm, muted,
        )
        bw2 = (cw - 32 - gap * 2) // 2
        no_box = (cx0 + 16, cy0 + ch - 66, cx0 + 16 + bw2, cy0 + ch - 14)
        yes_box = (cx0 + cw - 16 - bw2, cy0 + ch - 66, cx0 + cw - 16, cy0 + ch - 14)
        draw.rounded_rectangle(list(no_box), radius=10, fill=btn_fill, outline=btn_line, width=2)
        draw_text_centered(draw, no_box, _t(locale, "lcd.cancel"), theme.font_xl, btn_text)
        draw.rounded_rectangle(list(yes_box), radius=10, fill=err_col)
        yes_key = "lcd.reboot" if confirm == "reboot" else "lcd.poweroff"
        draw_text_centered(draw, yes_box, _t(locale, yes_key), theme.font_xl, (255, 255, 255))
        hits.append(HitRect("confirm_no", no_box[0], no_box[1], no_box[2] - no_box[0], no_box[3] - no_box[1]))
        hits.append(
            HitRect("confirm_yes", yes_box[0], yes_box[1], yes_box[2] - yes_box[0], yes_box[3] - yes_box[1], confirm)
        )


def draw_waterfall_page(
    img,
    theme: Theme,
    *,
    panels: list[dict],
    monitored_ids: set[str],
    hits: list[HitRect],
    locale: str = "de",
) -> None:
    """Bis zu 4 Wasserfall-Spalten inkl. Mithören-Button."""
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    top = HEADER_H + 2
    bot = h - 4
    n = max(1, min(4, len(panels)))
    gap = 4
    col_w = (w - gap * (n + 1)) // n
    btn_h = 28

    for i, p in enumerate(panels[:n]):
        rid = str(p.get("id") or "")
        name = str(p.get("name") or rid)
        freq = p.get("frequency_hz") or 0
        try:
            mhz = f"{float(freq) / 1e6:.3f}"
        except Exception:
            mhz = ""
        monitored = rid in monitored_ids
        x0 = gap + i * (col_w + gap)
        x1 = x0 + col_w
        # Kopf
        draw.rounded_rectangle(
            [x0, top, x1, top + 34], radius=6,
            fill=theme.rgb("selected") if monitored else theme.rgb("card"),
            outline=theme.rgb("accent") if monitored else theme.rgb("line"), width=1,
        )
        _text(
            draw, (x0 + 4, top + 2),
            fit_text(draw, name, theme.font_xs, col_w - 8),
            theme.font_xs, theme.rgb("text"),
        )
        _text(draw, (x0 + 4, top + 16), mhz + " MHz" if mhz else "", theme.font_xs, theme.rgb("muted"))

        # Wasserfall-Fläche
        wf_top = top + 38
        wf_bot = bot - btn_h - 6
        draw.rounded_rectangle(
            [x0, wf_top, x1, wf_bot], radius=4,
            fill=theme.rgb("bg"), outline=theme.rgb("line"), width=1,
        )
        wf_img = p.get("image")
        if wf_img is not None and Image is not None:
            try:
                inner = (x1 - x0 - 2, max(1, wf_bot - wf_top - 2))
                resized = wf_img.resize(inner, Image.NEAREST)
                img.paste(resized, (x0 + 1, wf_top + 1))
            except Exception:
                draw_text_centered(
                    draw, (x0, wf_top, x1, wf_bot), "…", theme.font_sm, theme.rgb("muted"),
                )
        else:
            draw_text_centered(
                draw, (x0, wf_top, x1, wf_bot),
                _t(locale, "lcd.wait_spectrum"), theme.font_xs, theme.rgb("muted"),
            )
        # Tap auf Wasserfall → Analyse
        hits.append(HitRect("wf_anal", x0, wf_top, col_w, max(1, wf_bot - wf_top), rid))

        # Mithören-Button
        by0 = wf_bot + 4
        by1 = by0 + btn_h
        draw.rounded_rectangle(
            [x0, by0, x1, by1], radius=6,
            fill=theme.rgb("accent") if monitored else theme.rgb("button"),
            outline=theme.rgb("accent") if monitored else theme.rgb("button_border"), width=1,
        )
        label = _t(locale, "lcd.listen_on" if monitored else "lcd.listen")
        draw_text_centered(
            draw, (x0, by0, x1, by1), label, theme.font_xs,
            theme.rgb("accent_text") if monitored else theme.rgb("button_text"),
        )
        hits.append(HitRect("wf_monitor", x0, by0, col_w, btn_h, rid))


def draw_analyze_page(
    img,
    theme: Theme,
    *,
    title: str,
    subtitle: str,
    metrics: dict,
    hits: list[HitRect],
    locale: str = "de",
) -> None:
    """EQ-Meter volle Breite oben + 2×2 Peak|RMS / Histo|FFT; Tippen → zurück."""
    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    # Tippen irgendwo schließt die Analyse (Hit nur als Fallback / Doku)
    hits.append(HitRect("anal_back", 0, 0, w, h))
    # Titelzeile unter Header (kein Zurück-Button)
    bar_y0 = HEADER_H + 2
    bar_y1 = bar_y0 + 28
    _text(
        draw, (8, bar_y0 + 2),
        fit_text(draw, title, theme.font_name, w - 16),
        theme.font_name, theme.rgb("text"),
    )
    hint = _t(locale, "lcd.anal_tap_back")
    sub = subtitle.strip()
    line2 = f"{sub} · {hint}" if sub else hint
    _text(
        draw, (8, bar_y0 + 16),
        fit_text(draw, line2, theme.font_xs, w - 16),
        theme.font_xs, theme.rgb("muted"),
    )

    gap = 6
    # --- EQ / Band-Meter über gesamte Breite ---
    eq_top = bar_y1 + 4
    eq_h = 56
    eq_box = (gap, eq_top, w - gap, eq_top + eq_h)
    draw.rounded_rectangle(
        list(eq_box), radius=8,
        fill=theme.rgb("card"), outline=theme.rgb("line"), width=1,
    )
    _text(draw, (eq_box[0] + 6, eq_box[1] + 2), "EQ", theme.font_xs, theme.rgb("muted"))
    bands = list(metrics.get("bands") or [])
    labels = list(metrics.get("band_labels") or [])
    n_bands = max(1, len(bands) if bands else 9)
    if not bands:
        bands = [0.0] * n_bands
    if len(labels) < n_bands:
        labels = (labels + [""] * n_bands)[:n_bands]
    # Balkenbereich unter dem „EQ“-Label
    ix0, iy0 = eq_box[0] + 8, eq_box[1] + 14
    ix1, iy1 = eq_box[2] - 8, eq_box[3] - 12
    slot = max(1.0, (ix1 - ix0) / n_bands)
    bar_w = max(3, int(slot) - 4)
    accent = theme.rgb("accent")
    brand = theme.rgb("brand") if "brand" in theme.hex else accent
    track = theme.rgb("track")
    # bands kommen bereits als 0…1 (adaptiver Rauschboden), Fallback dB→Skala
    for i, v in enumerate(bands):
        try:
            fv = float(v)
        except (TypeError, ValueError):
            fv = 0.0
        if fv < 0.0:
            # Legacy: absolute dB
            pct = max(0.0, min(1.0, (fv - (-75.0)) / 50.0))
        else:
            pct = max(0.0, min(1.0, fv))
        bx0 = int(ix0 + i * slot + (slot - bar_w) / 2)
        bx1 = bx0 + bar_w
        draw.rounded_rectangle([bx0, iy0, bx1, iy1], radius=2, fill=track)
        bh = int((iy1 - iy0) * pct)
        if bh > 1:
            col = brand if pct < 0.7 else accent
            if pct > 0.9:
                col = theme.rgb("marker")
            draw.rounded_rectangle([bx0, iy1 - bh, bx1, iy1], radius=2, fill=col)
        lab = labels[i] if i < len(labels) else ""
        if lab:
            tw = _text_w(draw, lab, theme.font_xs)
            _text(
                draw, (bx0 + (bar_w - tw) // 2, eq_box[3] - 11),
                lab, theme.font_xs, theme.rgb("muted"),
            )

    grid_top = eq_top + eq_h + gap
    tile_w = (w - 3 * gap) // 2
    tile_h = (h - grid_top - 2 * gap) // 2
    tiles = [
        (gap, grid_top, "Peak"),
        (gap * 2 + tile_w, grid_top, "RMS"),
        (gap, grid_top + gap + tile_h, "Histo"),
        (gap * 2 + tile_w, grid_top + gap + tile_h, "FFT"),
    ]
    peak_db = float(metrics.get("peak_db", -120))
    rms_db = float(metrics.get("rms_db", -120))
    histo = metrics.get("histo") or []
    fft = metrics.get("fft") or []
    fft_hold = metrics.get("fft_hold") or []

    def peak_color(dbv: float):
        if dbv > -6:
            return (220, 60, 60)
        if dbv > -12:
            return (220, 180, 40)
        return theme.rgb("brand") if "brand" in theme.hex else theme.rgb("accent")

    for x0, y0, kind in tiles:
        x1, y1 = x0 + tile_w, y0 + tile_h
        draw.rounded_rectangle(
            [x0, y0, x1, y1], radius=8,
            fill=theme.rgb("card"), outline=theme.rgb("line"), width=1,
        )
        _text(draw, (x0 + 6, y0 + 4), kind, theme.font_xs, theme.rgb("muted"))
        inner = (x0 + 8, y0 + 18, x1 - 8, y1 - 6)
        ix0, iy0, ix1, iy1 = inner
        if kind == "Peak":
            pct = max(0.0, min(1.0, (peak_db + 60) / 60))
            _bar_fill(draw, (ix0, iy0 + 6, ix1, iy0 + 20), pct, peak_color(peak_db), theme.rgb("track"))
            draw_text_centered(
                draw, (ix0, iy0 + 24, ix1, iy1),
                f"{peak_db:.1f} dBFS", theme.font_md, theme.rgb("text"),
            )
        elif kind == "RMS":
            pct = max(0.0, min(1.0, (rms_db + 60) / 60))
            col = (60, 160, 220) if rms_db < -20 else theme.rgb("brand") if "brand" in theme.hex else theme.rgb("accent")
            _bar_fill(draw, (ix0, iy0 + 6, ix1, iy0 + 20), pct, col, theme.rgb("track"))
            draw_text_centered(
                draw, (ix0, iy0 + 24, ix1, iy1),
                f"{rms_db:.1f} dBFS", theme.font_md, theme.rgb("text"),
            )
        elif kind == "Histo":
            bins = list(histo) or [0.0]
            bw = max(1, (ix1 - ix0) / max(1, len(bins)))
            hh = iy1 - iy0
            for i, v in enumerate(bins):
                bh = int(max(0.0, min(1.0, float(v))) * (hh - 2))
                edge = i < len(bins) * 0.08 or i > len(bins) * 0.92
                col = (224, 112, 120) if edge else (63, 196, 111)
                bx = int(ix0 + i * bw)
                draw.rectangle([bx, iy1 - bh, bx + max(1, int(bw) - 1), iy1], fill=col)
        elif kind == "FFT":
            bins = list(fft) or [0.0]
            hold = list(fft_hold) if fft_hold else bins
            n = max(1, len(bins))
            span = max(1, ix1 - ix0)
            hh = max(1, iy1 - iy0 - 2)
            for i, v in enumerate(bins):
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    fv = 0.0
                # 0…1 nach Skalierung; negative Legacy-dB abfangen
                pct = max(0.0, min(1.0, fv if fv >= 0.0 else (fv + 60.0) / 60.0))
                bx0 = ix0 + (i * span) // n
                bx1 = ix0 + ((i + 1) * span) // n - 1
                if bx1 < bx0:
                    bx1 = bx0
                bh = int(pct * hh)
                if bh > 0:
                    draw.rectangle([bx0, iy1 - bh, bx1, iy1], fill=(63, 182, 255))
                if i < len(hold):
                    try:
                        hv = float(hold[i])
                    except (TypeError, ValueError):
                        hv = 0.0
                    hp = max(0.0, min(1.0, hv if hv >= 0.0 else (hv + 60.0) / 60.0))
                    ph = int(hp * hh)
                    if ph > 0:
                        y = iy1 - ph
                        draw.rectangle([bx0, y, bx1, min(iy1, y + 1)], fill=(255, 220, 120))

# Player: nur 2 Zeilen sichtbar → große Trefferflächen, Rest per Scroll
PLAYER_VISIBLE_ROWS = 2
PLAYER_ROW_GAP = 4


def player_row_height(screen_h: int) -> int:
    body = max(120, screen_h - HEADER_H - 6)
    return max(120, body // PLAYER_VISIBLE_ROWS)


def player_list_metrics(screen_h: int, n_rows: int) -> tuple[int, int, int]:
    """(body_h, row_h, max_scroll)."""
    body = max(1, screen_h - HEADER_H - 4)
    row_h = player_row_height(screen_h)
    max_scroll = max(0, n_rows * row_h - body)
    return body, row_h, max_scroll


def draw_player_page(
    img,
    theme: Theme,
    *,
    rows: list[dict],
    scroll: int,
    t_ms: int,
    span_ms: int,
    segments_by_relay: dict,
    active_relay: str,
    file_playing: bool,
    file_relay: str,
    hits: list[HitRect],
    locale: str = "de",
    fast: bool = False,
) -> int:
    """Eine scrollbare Player-Liste; 2 große Zeilen sichtbar. Gibt begrenzten Scroll zurück.

    fast=True: nur Segment-Balken (kein RMS-Wellenform) – für Scroll/Scrub/Swipe.
    """
    from datetime import datetime, timezone

    draw = ImageDraw.Draw(img)
    w, h = img.width, img.height
    pad = 6
    top = HEADER_H + 2
    body_h, row_h, max_scroll = player_list_metrics(h, len(rows))
    scroll = max(0, min(max_scroll, int(scroll)))
    bot = top + body_h
    card = theme.rgb("card")
    line = theme.rgb("line")
    text = theme.rgb("text")
    muted = theme.rgb("muted")
    accent = theme.rgb("accent")
    track = theme.rgb("track")
    brand = theme.rgb("brand") if "brand" in theme.hex else accent
    half = max(1, span_ms // 2)
    t0 = t_ms - half
    t1 = t_ms + half

    draw.rectangle([0, top, w, bot], fill=theme.rgb("bg"))

    if not rows:
        draw.rounded_rectangle(
            [pad, top + 4, w - pad, bot - 4], radius=10, fill=card, outline=line, width=1,
        )
        _text(
            draw, (pad + 12, top + 20),
            _t(locale, "lcd.player_empty"), theme.font_lg, muted,
        )
        return 0

    try:
        from time_ctl import format_ms_display

        clock = format_ms_display(t_ms, "%Y-%m-%d  %H:%M")
    except Exception:
        try:
            clock = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc).strftime(
                "%Y-%m-%d  %H:%M"
            )
        except Exception:
            clock = "—"

    first = scroll // row_h
    y = top - (scroll % row_h)
    btn_w = 72
    btn_h = 48  # etwas flacher → mehr Platz für die Waveform
    anal_w = 78
    anal_h = btn_h
    day_btn_w = 36

    for i in range(first, len(rows)):
        if y >= bot:
            break
        row = rows[i]
        y0 = y + 2
        y1 = y + row_h - PLAYER_ROW_GAP
        rid = str(row.get("id") or "")
        name = str(row.get("name") or rid)
        kind = str(row.get("kind") or "output")
        active = rid == active_relay or (file_playing and rid == file_relay)
        playing_here = bool(file_playing and rid == file_relay)

        # Nur sichtbare Hit-Flächen
        vis_y0 = max(y0, top)
        vis_y1 = min(y1, bot)
        if vis_y1 > vis_y0:
            draw.rounded_rectangle(
                [pad, y0, w - pad, y1], radius=10,
                fill=theme.rgb("selected") if active else card,
                outline=accent if active else line, width=1,
            )

        # Große Play- / Stop-Tasten
        bx0 = pad + 8
        by0 = y0 + 8
        by1 = by0 + btn_h
        play_box = (bx0, by0, bx0 + btn_w, by1)
        stop_box = (bx0 + btn_w + 8, by0, bx0 + 2 * btn_w + 8, by1)
        draw.rounded_rectangle(
            list(play_box), radius=8,
            fill=accent if playing_here else theme.rgb("button"),
            outline=theme.rgb("button_border"), width=1,
        )
        draw_play_icon(
            draw,
            (play_box[0] + 8, play_box[1] + 10, play_box[0] + 34, play_box[3] - 10),
            theme.rgb("accent_text") if playing_here else theme.rgb("button_text"),
        )
        draw_text_centered(
            draw, (play_box[0] + 28, play_box[1], play_box[2] - 4, play_box[3]),
            _t(locale, "lcd.play"), theme.font_sm,
            theme.rgb("accent_text") if playing_here else theme.rgb("button_text"),
        )
        draw.rounded_rectangle(
            list(stop_box), radius=8,
            fill=theme.rgb("status_error") if playing_here else theme.rgb("button"),
            outline=theme.rgb("button_border"), width=1,
        )
        draw_stop_icon(
            draw,
            (stop_box[0] + 6, stop_box[1] + 10, stop_box[0] + 32, stop_box[3] - 10),
            (255, 255, 255) if playing_here else theme.rgb("button_text"),
        )
        draw_text_centered(
            draw, (stop_box[0] + 26, stop_box[1], stop_box[2] - 4, stop_box[3]),
            _t(locale, "lcd.stop"), theme.font_sm,
            (255, 255, 255) if playing_here else theme.rgb("button_text"),
        )
        if by1 > top and by0 < bot:
            hits.append(HitRect("player_play", play_box[0], max(by0, top), btn_w, min(by1, bot) - max(by0, top), rid))
            hits.append(HitRect("player_stop", stop_box[0], max(by0, top), btn_w, min(by1, bot) - max(by0, top), rid))

        # Name + Datum/Uhr + Tag ±1 + Analyse (gleiche Höhe wie Play/Stop)
        ax1 = w - pad - 8
        ax0 = ax1 - anal_w
        ay0 = by0
        ay1 = by1
        # Tag-Navigation links neben Analyse (Archiv auf NAS erreichbar machen)
        next_box = (ax0 - day_btn_w - 6, ay0, ax0 - 6, ay1)
        prev_box = (next_box[0] - day_btn_w - 6, ay0, next_box[0] - 6, ay1)
        label = ("↳ " + name) if kind == "input" else name
        name_x = stop_box[2] + 10
        name_max = max(40, prev_box[0] - name_x - 8)
        _text(
            draw, (name_x, y0 + 4),
            fit_text(draw, label, theme.font_sm, name_max),
            theme.font_sm, text,
        )
        # Datum+Zeit unter dem Relaisnamen (Orientierung beim Scrubben/Tagesprung)
        _text(
            draw, (name_x, y0 + 22),
            fit_text(draw, clock, theme.font_lg, name_max),
            theme.font_lg, text,
        )
        for box, label_ch, hit_name in (
            (prev_box, "◀", "player_day_prev"),
            (next_box, "▶", "player_day_next"),
        ):
            draw.rounded_rectangle(
                list(box), radius=8,
                fill=theme.rgb("button"), outline=theme.rgb("button_border"), width=1,
            )
            draw_text_centered(
                draw, box, label_ch, theme.font_lg, theme.rgb("button_text"),
            )
            if box[3] > top and box[1] < bot:
                hits.append(
                    HitRect(
                        hit_name,
                        box[0],
                        max(box[1], top),
                        box[2] - box[0],
                        min(box[3], bot) - max(box[1], top),
                        rid,
                    )
                )
        draw.rounded_rectangle(
            [ax0, ay0, ax1, ay1], radius=8,
            fill=theme.rgb("button"), outline=theme.rgb("button_border"), width=1,
        )
        draw_text_centered(
            draw, (ax0, ay0, ax1, ay1),
            _t(locale, "lcd.analyze"), theme.font_sm, theme.rgb("button_text"),
        )
        if ay1 > top and ay0 < bot:
            hits.append(
                HitRect("player_anal", ax0, max(ay0, top), anal_w, min(ay1, bot) - max(ay0, top), rid)
            )

        # Timeline unter den Tasten
        tx0 = pad + 8
        tx1 = w - pad - 8
        ty0 = by1 + 10
        ty1 = y1 - 10
        if ty1 > ty0 + 8 and ty1 > top and ty0 < bot:
            draw.rounded_rectangle([tx0, ty0, tx1, ty1], radius=6, fill=track)
            clip_y0 = max(ty0, top)
            clip_y1 = min(ty1, bot)
            if clip_y1 > clip_y0:
                hits.append(
                    HitRect(
                        "player_timeline",
                        tx0, clip_y0, tx1 - tx0, clip_y1 - clip_y0,
                        {"relay": rid, "full_y0": ty0, "full_y1": ty1},
                    )
                )
            segs = list(segments_by_relay.get(rid) or [])
            span = max(1, t1 - t0)
            tw = max(1, tx1 - tx0)
            wave_col = theme.rgb("wave") if "wave" in theme.hex else accent
            seg_bg = theme.rgb("seg") if "seg" in theme.hex else track
            mid_y = (ty0 + ty1) // 2
            amp = max(2, (ty1 - ty0) // 2 - 2)
            mx = tx0 + int((t_ms - t0) / span * tw)
            mx = max(tx0, min(tx1 - 1, mx))
            try:
                from .rec_browser import SMALL_SEG_PX, wave_height
            except Exception:
                SMALL_SEG_PX = 4

                def wave_height(rms: float) -> float:
                    return max(0.08, min(1.0, float(rms) / 0.55) ** 0.7)

            for seg in segs:
                s0 = int(seg.get("start_ms") or 0)
                s1 = int(seg.get("end_ms") or 0)
                if s1 <= t0 or s0 >= t1:
                    continue
                x_a = tx0 + int((max(s0, t0) - t0) / span * tw)
                x_b = tx0 + int((min(s1, t1) - t0) / span * tw)
                if x_b <= x_a:
                    x_b = x_a + 1
                playing_seg = playing_here and s0 <= t_ms < s1
                width_px = x_b - x_a
                rms = seg.get("rms")
                # Beim Wischen/Scrubben: nur Balken – Pixel-Wellenform ist zu teuer für den Pi
                if (
                    fast
                    or width_px < SMALL_SEG_PX
                    or not isinstance(rms, list)
                    or not rms
                ):
                    col = brand if playing_seg else accent
                    draw.rectangle([x_a, ty0 + 3, x_b, ty1 - 3], fill=col)
                    continue
                # Segment-Hintergrund + RMS-Waveform (mittig, wie Webplayer)
                draw.rectangle([x_a, ty0 + 2, x_b, ty1 - 2], fill=seg_bg)
                if playing_seg:
                    draw.rectangle(
                        [x_a, ty0 + 1, x_b, ty1 - 1],
                        outline=accent, width=1,
                    )
                n = len(rms)
                # Absolute Segmentbreite in px (auch außerhalb des Fensters)
                full_x0 = tx0 + (s0 - t0) / span * tw
                full_x1 = tx0 + (s1 - t0) / span * tw
                full_w = max(1.0, full_x1 - full_x0)
                # Jeden 2. Pixel reicht auf 480 px Breite und halbiert die Draw-Kosten
                step = 2
                for px in range(x_a, x_b, step):
                    i0 = max(0, int(((px - full_x0) / full_w) * n))
                    i1 = min(n, max(i0 + 1, int(((px + step - full_x0) / full_w) * n)))
                    v = 0.0
                    for i in range(i0, i1):
                        try:
                            rv = float(rms[i])
                        except (TypeError, ValueError, IndexError):
                            rv = 0.0
                        if rv > v:
                            v = rv
                    hh = wave_height(v)
                    half_h = max(1, int(hh * amp))
                    played = playing_seg and px < mx
                    col = accent if played else wave_col
                    draw.line(
                        [(px, mid_y - half_h), (px, mid_y + half_h)],
                        fill=col,
                        width=step,
                    )
            draw.rectangle([mx, ty0, mx + 2, ty1], fill=theme.rgb("marker"))

        y += row_h

    if max_scroll > 0:
        track_h = body_h - 4
        bar_h = max(20, int(track_h * body_h / (body_h + max_scroll)))
        bar_y = top + 2 + int((track_h - bar_h) * scroll / max_scroll)
        draw.rounded_rectangle(
            [w - 7, top + 2, w - 3, bot - 2], radius=2, fill=track,
        )
        draw.rounded_rectangle(
            [w - 7, bar_y, w - 3, bar_y + bar_h], radius=2, fill=theme.rgb("scroll"),
        )
    return scroll
