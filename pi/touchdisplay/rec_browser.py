#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aufnahme-Browser fürs Touchdisplay: Seiten-Gruppen, Index, sichtbare Segmente."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("websdr.rec_browser")

# Wie site/player.js: feste RMS-Skala für Waveform-Höhe
RMS_FULL = 0.55
RMS_GAMMA = 0.7
SMALL_SEG_PX = 4

SPAN_MIN_MS = 60_000  # 1 min
SPAN_MAX_MS = 24 * 3600 * 1000  # 24 h
ZOOM_STEPS_MS = [
    60_000,
    2 * 60_000,
    5 * 60_000,
    10 * 60_000,
    15 * 60_000,
    30 * 60_000,
    60 * 60_000,
    2 * 3600_000,
    3 * 3600_000,
    6 * 3600_000,
    12 * 3600_000,
    24 * 3600_000,
]
ROWS_PER_PAGE = 4


def clamp_span(span_ms: float) -> int:
    return int(max(SPAN_MIN_MS, min(SPAN_MAX_MS, span_ms)))


def zoom_span(span_ms: int, *, factor: float) -> int:
    return clamp_span(float(span_ms) / max(0.05, float(factor)))


def nearest_zoom_step(span_ms: int, *, direction: int) -> int:
    """direction +1 = rauszoomen (größer), -1 = rein."""
    s = clamp_span(span_ms)
    if direction >= 0:
        for step in ZOOM_STEPS_MS:
            if step > s:
                return step
        return SPAN_MAX_MS
    for step in reversed(ZOOM_STEPS_MS):
        if step < s:
            return step
    return SPAN_MIN_MS


def parse_utc_ms(s: str) -> Optional[int]:
    s = (s or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return None


def now_utc_ms() -> int:
    return int(time.time() * 1000)


def relay_has_recordings(raw: dict, cfg, relay_id: str) -> bool:
    try:
        from player_sources import merge_days

        days = merge_days(raw, cfg, relay_id)
        return bool(days.get("days"))
    except Exception as e:
        log.debug("has_recordings %s: %s", relay_id, e)
        return False


def build_player_slots(raw: dict, cfg, live_relays: list[dict]) -> list[dict[str, Any]]:
    """Flache Slot-Liste: Ausgabe, optional Eingabe darunter – nur mit Aufnahmen."""
    # Config-Reihenfolge bevorzugen
    cfg_relays = getattr(cfg, "relays", None) or []
    order: list[str] = []
    meta: dict[str, dict[str, Any]] = {}
    try:
        from fmnet_config import parse_channels

        for ch in parse_channels(raw):
            if not ch.record:
                continue
            meta[ch.id] = {
                "id": ch.id,
                "name": ch.name,
                "kind": "fmnet",
                "frequency_hz": 0,
                "tg": ch.tg,
            }
            order.append(ch.id)
    except Exception:
        pass
    for r in cfg_relays:
        if not getattr(r, "enabled", True):
            continue
        order.append(r.id)
        meta[r.id] = {
            "id": r.id,
            "name": r.name,
            "kind": "output",
            "frequency_hz": getattr(r, "frequency_hz", 0) or 0,
        }
        if getattr(r, "input_enabled", False):
            c = r.input_channel()
            meta[c.id] = {
                "id": c.id,
                "name": c.name,
                "kind": "input",
                "parent_id": r.id,
                "frequency_hz": getattr(c, "frequency_hz", 0) or 0,
            }

    # Live-Namen ergänzen
    for lr in live_relays or []:
        rid = str(lr.get("id") or "")
        if rid in meta and lr.get("name"):
            meta[rid]["name"] = str(lr.get("name"))

    slots: list[dict[str, Any]] = []
    for rid in order:
        out = meta.get(rid)
        if not out:
            continue
        out_ok = relay_has_recordings(raw, cfg, rid)
        in_id = f"{rid}-in"
        inn = meta.get(in_id)
        in_ok = bool(inn) and relay_has_recordings(raw, cfg, in_id)
        if not out_ok and not in_ok:
            continue
        if out_ok:
            slots.append(dict(out))
        if in_ok and inn:
            slots.append(dict(inn))
    return slots


def pack_player_pages(slots: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Seiten à max. 4 Zeilen; Ausgabe+Eingabe bleiben zusammen."""
    pages: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    i = 0
    while i < len(slots):
        s = slots[i]
        need = 1
        if (
            i + 1 < len(slots)
            and slots[i + 1].get("parent_id") == s.get("id")
            and slots[i + 1].get("kind") == "input"
        ):
            need = 2
        if cur and len(cur) + need > ROWS_PER_PAGE:
            pages.append(cur)
            cur = []
        if need == 2:
            cur.append(slots[i])
            cur.append(slots[i + 1])
            i += 2
        else:
            cur.append(slots[i])
            i += 1
    if cur:
        pages.append(cur)
    return pages


def _hours_covering(t0_ms: int, t1_ms: int) -> list[tuple[str, str]]:
    """UTC (day, hour) Paare die [t0,t1] schneiden."""
    out: list[tuple[str, str]] = []
    # stündlich rastern
    t = (t0_ms // 3600_000) * 3600_000
    while t <= t1_ms + 3600_000:
        dt = datetime.fromtimestamp(t / 1000.0, tz=timezone.utc)
        out.append((dt.strftime("%Y-%m-%d"), dt.strftime("%H")))
        t += 3600_000
    # unique preserve order
    seen = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def waveform_filename(entry: dict[str, Any], mp3_name: str) -> str:
    wf = Path(str(entry.get("waveform") or entry.get("waveform_file") or "")).name
    if wf:
        return wf
    if mp3_name.endswith(".mp3"):
        return mp3_name[:-4] + ".waveform.json"
    return ""


def load_waveform_rms(path: str | Path) -> Optional[list[float]]:
    """rms[] aus .waveform.json lesen (wie Webplayer)."""
    p = Path(path)
    if not path or not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        log.debug("waveform lesen %s: %s", p, e)
        return None
    if not isinstance(data, dict):
        return None
    rms = data.get("rms")
    mins = data.get("min")
    maxs = data.get("max")
    if isinstance(rms, list) and rms:
        out: list[float] = []
        for v in rms:
            try:
                out.append(float(v))
            except (TypeError, ValueError):
                out.append(0.0)
        return out
    # ältere Dateien ohne rms: aus Min/Max schätzen
    if isinstance(mins, list) and isinstance(maxs, list) and len(mins) == len(maxs) and mins:
        out = []
        for lo, hi in zip(mins, maxs):
            try:
                out.append(max(0.0, (float(hi) - float(lo)) * 0.2))
            except (TypeError, ValueError):
                out.append(0.0)
        return out
    return None


def wave_height(rms: float) -> float:
    """Effektivwert → relative Balkenhöhe 0…1 (wie site/player.js)."""
    try:
        v = float(rms)
    except (TypeError, ValueError):
        v = 0.0
    return max(0.08, min(1.0, v / RMS_FULL) ** RMS_GAMMA)


def load_segments_for_relay(
    raw: dict,
    cfg,
    relay_id: str,
    t_ms: int,
    span_ms: int,
) -> list[dict[str, Any]]:
    """Sichtbare Aufnahme-Segmente im Fenster um t_ms (halbe span links/rechts)."""
    from player_sources import merge_hour, resolve_media

    half = span_ms // 2
    t0 = t_ms - half - 60_000
    t1 = t_ms + half + 60_000
    segs: list[dict[str, Any]] = []
    for day, hour in _hours_covering(t0, t1):
        try:
            data = merge_hour(raw, cfg, relay_id, day, hour)
        except Exception:
            continue
        for e in data.get("recordings") or []:
            start = parse_utc_ms(str(e.get("start_utc") or ""))
            if start is None:
                continue
            try:
                dur_s = float(e.get("duration_s") or 0)
            except (TypeError, ValueError):
                dur_s = 0.0
            end = start + int(max(0.0, dur_s) * 1000)
            if end < t0 or start > t1:
                continue
            fn = Path(str(e.get("mp3") or e.get("filename") or "")).name
            loc, _https = resolve_media(raw, cfg, relay_id, day, fn) if fn else (None, None)
            wf_name = waveform_filename(e if isinstance(e, dict) else {}, fn)
            wf_loc = None
            if wf_name:
                try:
                    wf_loc, _ = resolve_media(raw, cfg, relay_id, day, wf_name)
                except Exception:
                    wf_loc = None
            segs.append(
                {
                    "id": str(e.get("id") or fn),
                    "relay_id": relay_id,
                    "day": day,
                    "mp3": fn,
                    "path": str(loc) if loc else "",
                    "waveform": wf_name,
                    "waveform_path": str(wf_loc) if wf_loc else "",
                    "start_ms": start,
                    "end_ms": end,
                    "duration_s": dur_s,
                }
            )
    segs.sort(key=lambda x: x["start_ms"])
    return segs


def segment_at(segs: list[dict[str, Any]], t_ms: int) -> Optional[dict[str, Any]]:
    for s in segs:
        if s["start_ms"] <= t_ms < s["end_ms"]:
            return s
    return None


def nearest_segment(segs: list[dict[str, Any]], t_ms: int) -> Optional[dict[str, Any]]:
    """Segment unter Marker, sonst nächstes danach, sonst letztes davor."""
    hit = segment_at(segs, t_ms)
    if hit is not None:
        return hit
    if not segs:
        return None
    after = [s for s in segs if int(s.get("start_ms") or 0) >= t_ms]
    if after:
        return after[0]
    before = [s for s in segs if int(s.get("end_ms") or 0) <= t_ms]
    if before:
        return before[-1]
    return segs[0]


def pack_all_player_rows(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Eine flache Liste für die scrollbare Player-Seite."""
    return list(slots or [])


class PlayerPageState:
    """Gemeinsames Zeitfenster einer Player-Seite."""

    def __init__(self) -> None:
        self.t_ms = now_utc_ms()
        self.span_ms = 60 * 60_000  # 60 min Default – mehr Archiv sichtbar
        self.active_relay = ""
        self._seg_cache: dict[str, tuple[int, int, list[dict]]] = {}
        self._wf_cache: dict[str, Optional[list[float]]] = {}

    def set_span(self, span_ms: int, *, anchor_ms: Optional[int] = None) -> None:
        old = self.span_ms
        self.span_ms = clamp_span(span_ms)
        # Zoom um Anker (Marker)
        _ = old
        _ = anchor_ms

    def pinch_zoom(self, scale: float) -> None:
        # scale > 1 → Finger auseinander → reinzoomen (span kleiner)
        self.span_ms = zoom_span(self.span_ms, factor=scale)

    def scrub_dx(self, dx_px: float, width_px: float) -> None:
        if width_px <= 1:
            return
        ms_per_px = self.span_ms / width_px
        self.t_ms = int(self.t_ms - dx_px * ms_per_px)

    def window(self) -> tuple[int, int]:
        half = self.span_ms // 2
        return self.t_ms - half, self.t_ms + half

    def waveform_rms(self, waveform_path: str) -> Optional[list[float]]:
        path = str(waveform_path or "")
        if not path:
            return None
        if path in self._wf_cache:
            return self._wf_cache[path]
        rms = load_waveform_rms(path)
        self._wf_cache[path] = rms
        return rms

    def segments(
        self,
        raw: dict,
        cfg,
        relay_id: str,
        *,
        load_waveforms: bool = True,
        waveform_budget: int = 8,
    ) -> list[dict[str, Any]]:
        """Segmente im Zeitfenster. Waveforms optional / budgetiert (NAS ist langsam)."""
        key = relay_id
        cached = self._seg_cache.get(key)
        # Cache invalidieren wenn Fenster weit gewandert
        if cached is not None:
            ct, cspan, segs = cached
            if abs(ct - self.t_ms) < self.span_ms // 4 and cspan == self.span_ms:
                if load_waveforms:
                    self.attach_waveforms(segs, budget=waveform_budget)
                return segs
        segs = load_segments_for_relay(raw, cfg, relay_id, self.t_ms, self.span_ms)
        self._seg_cache[key] = (self.t_ms, self.span_ms, segs)
        if load_waveforms:
            self.attach_waveforms(segs, budget=waveform_budget)
        return segs

    def attach_waveforms(self, segs: list[dict[str, Any]], *, budget: int = 8) -> int:
        """Fehlende RMS nachladen. budget = max. neue Dateilesungen (Cache zählt nicht)."""
        loaded = 0
        for s in segs:
            if not isinstance(s, dict):
                continue
            if s.get("rms") is not None:
                continue
            path = str(s.get("waveform_path") or "")
            if not path:
                continue
            if path in self._wf_cache:
                s["rms"] = self._wf_cache[path]
                continue
            if loaded >= max(0, int(budget)):
                break
            s["rms"] = self.waveform_rms(path)
            loaded += 1
        return loaded

    def waveforms_pending(self, segs: list[dict[str, Any]]) -> bool:
        """True, wenn noch Segmente ohne RMS aber mit Waveform-Pfad existieren."""
        for s in segs:
            if not isinstance(s, dict):
                continue
            if s.get("rms") is not None:
                continue
            if str(s.get("waveform_path") or ""):
                return True
        return False

    def clear_cache(self) -> None:
        self._seg_cache.clear()
        # Waveform-Caches behalten – Dateien ändern sich selten
