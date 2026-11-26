#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Quellen für den lokalen Player (AP5).

Priorität Medien & Index-Duplikate: USB → NAS → lokal (SD) → öffentliches HTTPS.
Player-Schalter unabhängig von storage.*.enabled – lesende Mounts werden genutzt,
sobald der Mount-Punkt ein echtes Fremd-Dateisystem ist.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

from json_index import _recording_entry, remote_recording_dir
from storage_fs import is_mount_usable, target_root
from storage_targets import get_storage

DEFAULT_PLAYER: dict[str, Any] = {
    "enabled": False,
    "public_https_base": "",
    "https_timeout_s": 12,
    "default_lang": "de",
    "title": "WebSDR",
    "copyright": "",
    "hide_header": False,
    "hide_footer": False,
    "marks_enabled": True,
    "calendar_open": False,
    "start_zoom_min": 60,
    "default_theme": "system",
    "publish_site": True,
    "publish_embeds": True,
    "embed_ancestors": "*",
    "bg_transparent": False,
    "colors": {"dark": {}, "light": {}},
    "logo_v": 0,
}

HOUR_RE = re.compile(r"^\d{2}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def get_player_cfg(raw: dict[str, Any]) -> dict[str, Any]:
    from player_branding import (
        default_copyright,
        normalize_ancestors,
        normalize_colors,
        normalize_theme,
        normalize_zoom_min,
    )

    src = raw.get("player") if isinstance(raw.get("player"), dict) else {}
    out = dict(DEFAULT_PLAYER)
    if "enabled" in src:
        out["enabled"] = bool(src["enabled"])
    base = str(src.get("public_https_base") or out["public_https_base"]).strip().rstrip("/")
    out["public_https_base"] = base
    try:
        out["https_timeout_s"] = max(3.0, float(src.get("https_timeout_s", out["https_timeout_s"])))
    except (TypeError, ValueError):
        pass
    lang = str(src.get("default_lang") or out["default_lang"] or "de").strip().lower()
    out["default_lang"] = "en" if lang.startswith("en") else "de"
    title = re.sub(r"[\x00-\x1f]", "", str(src.get("title") or out["title"] or "WebSDR").strip()) or "WebSDR"
    out["title"] = title[:64]
    copyright_ = re.sub(r"[\x00-\x1f]", "", str(src.get("copyright") or "").strip())
    out["copyright"] = (copyright_ or default_copyright(raw))[:120]
    out["hide_header"] = bool(src.get("hide_header"))
    out["hide_footer"] = bool(src.get("hide_footer"))
    # marks_enabled: fehlendes Key = an (Default); explizit False respektieren
    if "marks_enabled" in src:
        out["marks_enabled"] = bool(src["marks_enabled"])
    out["calendar_open"] = bool(src.get("calendar_open"))
    out["start_zoom_min"] = normalize_zoom_min(src.get("start_zoom_min", out["start_zoom_min"]))
    out["default_theme"] = normalize_theme(src.get("default_theme", out["default_theme"]))
    if "publish_site" in src:
        out["publish_site"] = bool(src["publish_site"])
    if "publish_embeds" in src:
        out["publish_embeds"] = bool(src["publish_embeds"])
    out["embed_ancestors"] = normalize_ancestors(src.get("embed_ancestors", out["embed_ancestors"]))
    out["bg_transparent"] = bool(src.get("bg_transparent"))
    out["colors"] = normalize_colors(src.get("colors"))
    try:
        out["logo_v"] = max(0, int(src.get("logo_v") or 0))
    except (TypeError, ValueError):
        out["logo_v"] = 0
    return out


def _read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _fetch_https_json(base: str, rel: str, timeout: float) -> Optional[Any]:
    if not base:
        return None
    url = f"{base.rstrip('/')}/{rel.lstrip('/')}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def fs_roots(raw: dict[str, Any]) -> list[tuple[str, Path]]:
    """Lesbare Zielwurzeln in Prioritätsreihenfolge (usb, nas) – unabhängig vom enabled-Flag."""
    storage = get_storage(raw)
    out: list[tuple[str, Path]] = []
    for key in ("usb", "nas"):
        cfg = storage.get(key) or {}
        mp = Path(str(cfg.get("mount_point") or ""))
        if not mp.as_posix() or mp.as_posix() == ".":
            continue
        uuid = str(cfg.get("uuid") or "") if key == "usb" else ""
        ok, _ = is_mount_usable(mp, expect_uuid=uuid)
        if not ok:
            continue
        out.append((key, target_root(mp, str(cfg.get("subdir") or ""))))
    return out


def local_index_dir(cfg) -> Path:
    from config_loader import expand_path

    return expand_path(cfg.paths.get("index", "~/websdr/index"))


def local_recordings_dir(cfg) -> Path:
    return Path(cfg.recordings_dir)


def _normalize_entry(entry: dict[str, Any], relay_id: str, day: str) -> dict[str, Any]:
    e = deepcopy(entry)
    rid = str(e.get("relay_id") or relay_id)
    if rid == "kalmit":
        rid = "db0xk"
    e["relay_id"] = rid
    rid = e["relay_id"]
    mp3 = e.get("mp3") or e.get("filename") or ""
    wf = e.get("waveform") or e.get("waveform_file") or ""
    if not e.get("id") and mp3.endswith(".mp3"):
        e["id"] = mp3[:-4]
    rec_dir = remote_recording_dir(rid, day)
    # Immer relative Player-Pfade → Flask löst Quelle auf
    if mp3:
        e["mp3"] = Path(mp3).name
        e["mp3_url"] = f"{rec_dir}/{e['mp3']}"
    if wf:
        e["waveform"] = Path(wf).name
        e["waveform_url"] = f"{rec_dir}/{e['waveform']}"
    return e


def _merge_recordings(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
    *,
    relay_id: str,
    day: str,
    prefer_secondary: bool,
) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def put(raw: dict[str, Any], *, overwrite: bool) -> None:
        e = _normalize_entry(raw, relay_id, day)
        rid = str(e.get("id") or "")
        if not rid:
            return
        if rid not in by_id:
            by_id[rid] = e
            order.append(rid)
        elif overwrite:
            by_id[rid] = e

    if prefer_secondary:
        for e in primary:
            put(e, overwrite=False)
        for e in secondary:
            put(e, overwrite=True)
    else:
        for e in secondary:
            put(e, overwrite=False)
        for e in primary:
            put(e, overwrite=True)

    merged = [by_id[i] for i in order]
    merged.sort(key=lambda x: x.get("start_utc") or "")
    return merged


def _scan_rec_hour(root: Path, relay_id: str, day: str, hour: str) -> list[dict[str, Any]]:
    """Meta-JSONs unter rec/<relay>/<day>/ für eine UTC-Stunde einsammeln."""
    rdir = root / "rec" / relay_id / day
    if not rdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(rdir.glob("*.json")):
        if path.name.endswith(".waveform.json") or ".waveform." in path.name:
            continue
        meta = _read_json(path)
        if not isinstance(meta, dict):
            continue
        start = str(meta.get("start_utc") or "")
        # 2026-11-25T14:… → Stunde 14
        if len(start) < 13 or start[11:13] != hour:
            continue
        entry = _recording_entry(meta, path)
        out.append(entry)
    return out


def _load_hour_from_data(data_root: Path, relay_id: str, day: str, hour: str) -> Optional[dict[str, Any]]:
    path = data_root / relay_id / day / f"{hour}.json"
    data = _read_json(path)
    return data if isinstance(data, dict) else None


def _load_days_from_data(data_root: Path, relay_id: str) -> Optional[dict[str, Any]]:
    path = data_root / relay_id / "days.json"
    data = _read_json(path)
    return data if isinstance(data, dict) else None


def _scan_days_from_rec(root: Path, relay_id: str) -> Optional[dict[str, Any]]:
    base = root / "rec" / relay_id
    if not base.is_dir():
        return None
    days: list[str] = []
    hours: dict[str, list[str]] = {}
    for day_dir in sorted(p for p in base.iterdir() if p.is_dir() and DAY_RE.match(p.name)):
        day = day_dir.name
        hs: set[str] = set()
        for path in day_dir.glob("*.json"):
            if path.name.endswith(".waveform.json") or ".waveform." in path.name:
                continue
            meta = _read_json(path)
            if not isinstance(meta, dict):
                continue
            start = str(meta.get("start_utc") or "")
            if len(start) >= 13:
                hs.add(start[11:13])
        if hs:
            days.append(day)
            hours[day] = sorted(hs)
    if not days:
        return None
    return {"relay_id": relay_id, "days": days, "hours": hours}


def merge_days(raw: dict[str, Any], cfg, relay_id: str) -> dict[str, Any]:
    """days.json mergen: USB → NAS → lokal → HTTPS."""
    player = get_player_cfg(raw)
    index_dir = local_index_dir(cfg)
    buckets: list[Optional[dict[str, Any]]] = []

    for _name, root in fs_roots(raw):
        d = _load_days_from_data(root / "data", relay_id)
        if d is None:
            d = _scan_days_from_rec(root, relay_id)
        buckets.append(d)

    buckets.append(_load_days_from_data(index_dir, relay_id))
    buckets.append(
        _fetch_https_json(
            player["public_https_base"],
            f"data/{relay_id}/days.json",
            player["https_timeout_s"],
        )
    )

    day_set: set[str] = set()
    hours: dict[str, set[str]] = {}
    for src in buckets:
        if not isinstance(src, dict):
            continue
        for d in src.get("days") or []:
            d = str(d)
            if DAY_RE.match(d):
                day_set.add(d)
        src_h = src.get("hours") or {}
        if isinstance(src_h, dict):
            for d, hs in src_h.items():
                d = str(d)
                if not DAY_RE.match(d):
                    continue
                hours.setdefault(d, set())
                for h in hs or []:
                    h = f"{int(h):02d}" if str(h).isdigit() else str(h)
                    if HOUR_RE.match(h):
                        hours[d].add(h)

    day_list = sorted(day_set)
    return {
        "relay_id": relay_id,
        "days": day_list,
        "hours": {d: sorted(hours.get(d, set())) for d in day_list},
    }


def merge_hour(raw: dict[str, Any], cfg, relay_id: str, day: str, hour: str) -> dict[str, Any]:
    """Stunden-JSON mergen; Duplikate per id, Priorität USB→NAS→lokal→HTTPS."""
    player = get_player_cfg(raw)
    index_dir = local_index_dir(cfg)
    hour = f"{int(hour):02d}" if str(hour).isdigit() else str(hour)

    # Reihenfolge: niedrigste Priorität zuerst, höhere überschreiben
    layers: list[list[dict[str, Any]]] = []

    https = _fetch_https_json(
        player["public_https_base"],
        f"data/{relay_id}/{day}/{hour}.json",
        player["https_timeout_s"],
    )
    if isinstance(https, dict):
        layers.append(list(https.get("recordings") or []))

    local = _load_hour_from_data(index_dir, relay_id, day, hour)
    if isinstance(local, dict):
        layers.append(list(local.get("recordings") or []))

    # fs_roots = [usb, nas] → reversed: nas zuerst, usb überschreibt
    for _name, root in reversed(fs_roots(raw)):
        data = _load_hour_from_data(root / "data", relay_id, day, hour)
        recs = list(data.get("recordings") or []) if isinstance(data, dict) else []
        scanned = _scan_rec_hour(root, relay_id, day, hour)
        merged_src = _merge_recordings(
            recs, scanned, relay_id=relay_id, day=day, prefer_secondary=False
        )
        layers.append(merged_src)

    recordings: list[dict[str, Any]] = []
    for layer in layers:
        recordings = _merge_recordings(
            recordings, layer, relay_id=relay_id, day=day, prefer_secondary=True
        )

    return {
        "relay_id": relay_id,
        "day": day,
        "hour": hour,
        "count": len(recordings),
        "total_duration_s": round(sum(float(e.get("duration_s") or 0) for e in recordings), 3),
        "recordings": recordings,
    }


def _config_relay_meta(cfg) -> dict[str, dict[str, Any]]:
    """Config-Metadaten für lokalen Player (inkl. deaktivierter Eingabe/Ausgabe)."""
    meta: dict[str, dict[str, Any]] = {}
    for r in getattr(cfg, "relays", None) or []:
        meta[r.id] = {
            "id": r.id,
            "name": r.name,
            "frequency_hz": r.frequency_hz,
            "enabled": bool(r.enabled),
            "kind": "output",
        }
        c = r.input_channel()
        meta[c.id] = {
            "id": c.id,
            "name": c.name,
            "frequency_hz": c.frequency_hz,
            "enabled": bool(r.enabled and r.input_enabled),
            "kind": "input",
            "parent_id": r.id,
        }
    return meta


def merge_relays(raw: dict[str, Any], cfg) -> dict[str, Any]:
    """Lokaler Player: Index + USB/NAS zusammenführen; Config setzt enabled/kind."""
    index_dir = local_index_dir(cfg)
    data = _read_json(index_dir / "relays.json")
    if not isinstance(data, dict):
        data = {"version": 1, "relays": []}

    cfg_meta = _config_relay_meta(cfg)

    by_id: dict[str, dict[str, Any]] = {}
    for r in data.get("relays") or []:
        if isinstance(r, dict) and r.get("id"):
            by_id[str(r["id"])] = dict(r)

    for _name, root in fs_roots(raw):
        remote = _read_json(root / "data" / "relays.json")
        if isinstance(remote, dict):
            for r in remote.get("relays") or []:
                if isinstance(r, dict) and r.get("id") and str(r["id"]) not in by_id:
                    by_id[str(r["id"])] = dict(r)

    # Config-Kanäle immer eintragen (auch ohne Index-Treffer)
    for rid, meta in cfg_meta.items():
        entry = dict(by_id.get(rid) or {})
        entry.update(meta)
        by_id[rid] = entry

    # Orphans / Historie von USB/NAS behalten, Config-Felder nicht überschreiben
    relays = list(by_id.values())
    relays.sort(key=lambda r: (0 if r.get("kind") == "output" else 1, str(r.get("name") or r.get("id"))))
    return {
        "version": 1,
        "updated_utc": data.get("updated_utc") or "",
        "relays": relays,
        "source": "local-player",
    }


def resolve_media(
    raw: dict[str, Any],
    cfg,
    relay_id: str,
    day: str,
    filename: str,
) -> tuple[Optional[Path], Optional[str]]:
    """
    Datei finden: (lokaler Pfad, None) oder (None, https_url).
    Priorität: USB → NAS → lokale recordings → HTTPS.
    """
    filename = Path(filename).name
    if not filename or ".." in filename:
        return None, None

    for _name, root in fs_roots(raw):
        p = root / "rec" / relay_id / day / filename
        if p.is_file():
            return p, None

    local = local_recordings_dir(cfg) / filename
    if local.is_file():
        return local, None

    # Meta auf SD kann waveform/mp3 flat halten, auch wenn Tag-Pfad erwartet wird
    player = get_player_cfg(raw)
    base = player["public_https_base"]
    if base:
        return None, f"{base}/rec/{relay_id}/{day}/{filename}"
    return None, None


def sync_index_to_fs(index_dir: Path, root: Path) -> int:
    """Lokalen Index nach <root>/data/ spiegeln (für Offline-USB/NAS)."""
    from storage_fs import _atomic_copy  # type: ignore

    if not index_dir.is_dir():
        return 0
    n = 0
    dest_root = root / "data"
    for src in index_dir.rglob("*"):
        if not src.is_file() or src.name.endswith(".tmp"):
            continue
        rel = src.relative_to(index_dir)
        dest = dest_root / rel
        try:
            if dest.is_file() and dest.stat().st_size == src.stat().st_size:
                # grober Skip; mtime optional
                if int(dest.stat().st_mtime) >= int(src.stat().st_mtime):
                    continue
            _atomic_copy(src, dest)
            n += 1
        except OSError:
            continue
    return n
