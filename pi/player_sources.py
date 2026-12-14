#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Quellen für den lokalen Player (AP5).

Speicherziele nach Config-Haken (storage.usb/nas.enabled), nicht nach Mount-Zufall.
Priorität unter den angehakten: USB → sonst NAS.
Online (HTTPS) nur, wenn weder USB noch NAS angehakt sind.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

from json_index import _recording_entry, remote_recording_dir
from storage_fs import is_mount_usable, target_root
from storage_targets import get_storage

# Kurzer Cache: lokaler Player pollt oft – USB/NAS-Scans sonst CPU-Killer
_MERGE_LOCK = threading.Lock()
_MERGE_CACHE: dict[str, tuple[float, Any]] = {}
_MERGE_TTL_S = 8.0


def _cache_get(key: str) -> Optional[Any]:
    with _MERGE_LOCK:
        hit = _MERGE_CACHE.get(key)
        if not hit:
            return None
        ts, val = hit
        if time.monotonic() - ts > _MERGE_TTL_S:
            _MERGE_CACHE.pop(key, None)
            return None
        return val


def _cache_set(key: str, val: Any) -> Any:
    with _MERGE_LOCK:
        _MERGE_CACHE[key] = (time.monotonic(), val)
        if len(_MERGE_CACHE) > 256:
            # grob älteste Hälfte verwerfen
            items = sorted(_MERGE_CACHE.items(), key=lambda kv: kv[1][0])
            for k, _ in items[: len(items) // 2]:
                _MERGE_CACHE.pop(k, None)
    return val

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
    "download_enabled": True,
    "show_transcripts": True,
    "calendar_open": False,
    "start_zoom_min": 60,
    "default_theme": "system",
    "publish_site": True,
    "publish_embeds": True,
    "embed_ancestors": "*",
    "embed_allow_all": True,
    "embed_allow_all_download": True,
    "embed_sites": [],
    "bg_transparent": False,
    "colors": {"dark": {}, "light": {}},
    "logo_v": 0,
    "day_restore_enabled": False,
    "day_restore_token": "",
    "access_password_enabled": False,
    "access_password_hash": "",  # Legacy; Migration → users[]
    "access_auth_rev": "",  # global; wechselt bei Strukturänderungen
    "access_login_max_attempts": 5,
    "access_login_window_s": 900,
    "users": [],  # Online-Player-Benutzerverwaltung
    # Öffentliches Live (Pi pusht MP3-Segmente per HTTPS an live-ingest.php; kein Port am Pi)
    "live_public_enabled": False,
    "live_public_relays": [],
    "live_embed_relays": None,  # None = alle öffentlichen Live-Kanäle; sonst explizite IDs inkl. -in
    "live_spectrum_enabled": False,  # HF-Wasserfall/Spektrum-Push (Anzeige entfernt; Audio-Analyse im Browser)
    "live_av_delay_s": 4,  # Trägeranzeige + Wasserfall hinter Live-Audio (Sekunden)
    "live_secret": "",
    "live_bitrate_kbps": 32,
    "live_segment_s": 1.0,
    "live_max_streams": 8,
}

HOUR_RE = re.compile(r"^\d{2}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def get_player_cfg(raw: dict[str, Any]) -> dict[str, Any]:
    from player_branding import (
        default_copyright,
        embed_ancestors_from_sites,
        migrate_ancestors_to_embed_sites,
        normalize_ancestors,
        normalize_colors,
        normalize_embed_sites,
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
    # marks_enabled / show_transcripts / download: fehlendes Key = an; explizit False respektieren
    if "marks_enabled" in src:
        out["marks_enabled"] = bool(src["marks_enabled"])
    if "download_enabled" in src:
        out["download_enabled"] = bool(src["download_enabled"])
    if "show_transcripts" in src:
        out["show_transcripts"] = bool(src["show_transcripts"])
    out["calendar_open"] = bool(src.get("calendar_open"))
    out["start_zoom_min"] = normalize_zoom_min(src.get("start_zoom_min", out["start_zoom_min"]))
    out["default_theme"] = normalize_theme(src.get("default_theme", out["default_theme"]))
    if "publish_site" in src:
        out["publish_site"] = bool(src["publish_site"])
    if "publish_embeds" in src:
        out["publish_embeds"] = bool(src["publish_embeds"])
    # Embed-Domains: neu embed_sites; Migration aus embed_ancestors
    if "embed_allow_all" in src:
        out["embed_allow_all"] = bool(src["embed_allow_all"])
    elif "embed_ancestors" in src:
        anc0 = normalize_ancestors(src.get("embed_ancestors"))
        out["embed_allow_all"] = anc0 == "*"
    if "embed_allow_all_download" in src:
        out["embed_allow_all_download"] = bool(src["embed_allow_all_download"])
    if "embed_sites" in src:
        out["embed_sites"] = normalize_embed_sites(src.get("embed_sites"))
    elif "embed_ancestors" in src and not out["embed_allow_all"]:
        out["embed_sites"] = migrate_ancestors_to_embed_sites(src.get("embed_ancestors"))
    else:
        out["embed_sites"] = normalize_embed_sites(src.get("embed_sites") or [])
    out["embed_ancestors"] = embed_ancestors_from_sites(
        allow_all=bool(out["embed_allow_all"]),
        sites=list(out["embed_sites"] or []),
    )
    out["bg_transparent"] = bool(src.get("bg_transparent"))
    out["colors"] = normalize_colors(src.get("colors"))
    try:
        out["logo_v"] = max(0, int(src.get("logo_v") or 0))
    except (TypeError, ValueError):
        out["logo_v"] = 0
    out["day_restore_enabled"] = bool(src.get("day_restore_enabled"))
    out["day_restore_token"] = str(src.get("day_restore_token") or "")
    out["access_password_hash"] = str(src.get("access_password_hash") or "")
    from player_access import (
        access_password_set,
        migrate_legacy_password_user,
        normalize_users,
    )

    out["users"] = normalize_users(src.get("users"))
    # Legacy-Hash → admin-User (Relais beim Speichern der UI ggf. nachziehen)
    tmp = {
        "users": out["users"],
        "access_password_hash": out["access_password_hash"],
        "access_auth_rev": str(src.get("access_auth_rev") or ""),
    }
    if migrate_legacy_password_user(tmp):
        out["users"] = tmp["users"]
    out["access_password_set"] = access_password_set(out)
    out["access_password_enabled"] = bool(src.get("access_password_enabled")) and out[
        "access_password_set"
    ]
    out["access_auth_rev"] = re.sub(r"[^A-Fa-f0-9]", "", str(src.get("access_auth_rev") or ""))[:64]
    try:
        out["access_login_max_attempts"] = max(1, min(50, int(src.get("access_login_max_attempts", 5))))
    except (TypeError, ValueError):
        out["access_login_max_attempts"] = 5
    try:
        out["access_login_window_s"] = max(60, min(86400, int(src.get("access_login_window_s", 900))))
    except (TypeError, ValueError):
        out["access_login_window_s"] = 900
    # Öffentliches Live
    out["live_public_enabled"] = bool(src.get("live_public_enabled"))
    rel_in = src.get("live_public_relays")
    if isinstance(rel_in, str):
        rel_in = [x for x in re.split(r"[,\s]+", rel_in) if x]
    out["live_public_relays"] = [
        str(x) for x in (rel_in or []) if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(x))
    ]
    # Embed-Kanäle (Ausgabe/Eingabe getrennt); fehlendes Key = alle öffentlichen Live-Kanäle
    if "live_embed_relays" not in src:
        out["live_embed_relays"] = None
    else:
        emb = src.get("live_embed_relays")
        if isinstance(emb, str):
            emb = [x for x in re.split(r"[,\s]+", emb) if x]
        out["live_embed_relays"] = [
            str(x) for x in (emb or []) if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(x))
        ]
    out["live_secret"] = re.sub(r"[^A-Fa-f0-9]", "", str(src.get("live_secret") or ""))[:128]
    # Fehlendes Key = an (bisheriges Verhalten)
    if "live_spectrum_enabled" in src:
        out["live_spectrum_enabled"] = bool(src.get("live_spectrum_enabled"))
    else:
        out["live_spectrum_enabled"] = True
    try:
        out["live_av_delay_s"] = min(30, max(0, int(src.get("live_av_delay_s", out["live_av_delay_s"]))))
    except (TypeError, ValueError):
        out["live_av_delay_s"] = int(DEFAULT_PLAYER["live_av_delay_s"])
    try:
        out["live_bitrate_kbps"] = min(64, max(16, int(src.get("live_bitrate_kbps", 32))))
    except (TypeError, ValueError):
        out["live_bitrate_kbps"] = 32
    try:
        out["live_segment_s"] = min(3.0, max(0.5, float(src.get("live_segment_s", 1.0))))
    except (TypeError, ValueError):
        out["live_segment_s"] = 1.0
    try:
        # Genug für Ausgaben + Eingaben (öffentliche Live-Kanäle)
        out["live_max_streams"] = min(12, max(1, int(src.get("live_max_streams", 8))))
    except (TypeError, ValueError):
        out["live_max_streams"] = 8
    try:
        from player_branding import logo_files_present

        out.update(logo_files_present())
    except Exception:
        out["logo_dark"] = False
        out["logo_light"] = False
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


def disk_targets_enabled(raw: dict[str, Any]) -> list[str]:
    """Anhgehakte Platten-Ziele in Priorität: usb, nas."""
    storage = get_storage(raw)
    return [k for k in ("usb", "nas") if bool((storage.get(k) or {}).get("enabled"))]


def fs_roots(raw: dict[str, Any]) -> list[tuple[str, Path]]:
    """Lesbare Wurzeln nur für angehakte Ziele (usb vor nas), die gemountet sind."""
    storage = get_storage(raw)
    out: list[tuple[str, Path]] = []
    for key in disk_targets_enabled(raw):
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


def preferred_fs_root(raw: dict[str, Any]) -> Optional[tuple[str, Path]]:
    """
    Eine Platte: erstes angehaktes Ziel das gemountet ist (USB vor NAS).
    Ist USB angehakt aber nicht gemountet und NAS angehakt → NAS.
    """
    roots = fs_roots(raw)
    return roots[0] if roots else None


def allow_https_fallback(raw: dict[str, Any]) -> bool:
    """Online nur wenn weder USB noch NAS als Speicherziel angehakt sind."""
    return not disk_targets_enabled(raw)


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
    """days.json: angehaktes USB sonst NAS; HTTPS nur ohne beide Haken."""
    ck = f"days:{relay_id}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    index_dir = local_index_dir(cfg)
    buckets: list[Optional[dict[str, Any]]] = []
    player = get_player_cfg(raw)

    # Schnellweg: lokaler Index reicht für die Config-UI meist – kein NAS-Walk
    local = _load_days_from_data(index_dir, relay_id)
    if isinstance(local, dict) and (local.get("days") or []):
        buckets.append(local)
    else:
        pref = preferred_fs_root(raw)
        if pref is not None:
            _name, root = pref
            d = _load_days_from_data(root / "data", relay_id)
            if d is None:
                d = _scan_days_from_rec(root, relay_id)
            buckets.append(d)
        buckets.append(local)

    if allow_https_fallback(raw):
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
    out = {
        "relay_id": relay_id,
        "days": day_list,
        "hours": {d: sorted(hours.get(d, set())) for d in day_list},
    }
    return _cache_set(ck, out)


def merge_hour(raw: dict[str, Any], cfg, relay_id: str, day: str, hour: str) -> dict[str, Any]:
    """Stunden-JSON: angehaktes USB sonst NAS; HTTPS nur ohne beide Haken."""
    hour = f"{int(hour):02d}" if str(hour).isdigit() else str(hour)
    ck = f"hour:{relay_id}:{day}:{hour}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached

    index_dir = local_index_dir(cfg)
    player = get_player_cfg(raw)

    # Schnellweg: lokaler Index – kein USB/NAS-Walk, kein resolve_media pro Datei
    local = _load_hour_from_data(index_dir, relay_id, day, hour)
    if isinstance(local, dict) and (local.get("recordings") or []):
        out = {
            "relay_id": relay_id,
            "day": day,
            "hour": hour,
            "recordings": list(local.get("recordings") or []),
        }
        return _cache_set(ck, out)

    # Fallback: Platte / HTTPS mergen
    layers: list[list[dict[str, Any]]] = []
    pref = preferred_fs_root(raw)

    if allow_https_fallback(raw):
        https = _fetch_https_json(
            player["public_https_base"],
            f"data/{relay_id}/{day}/{hour}.json",
            player["https_timeout_s"],
        )
        if isinstance(https, dict):
            layers.append(list(https.get("recordings") or []))

    if pref is not None:
        _name, root = pref
        data = _load_hour_from_data(root / "data", relay_id, day, hour)
        if isinstance(data, dict):
            layers.append(list(data.get("recordings") or []))
        else:
            layers.append(_scan_rec_hour(root, relay_id, day, hour))

    recordings: list[dict[str, Any]] = []
    for layer in layers:
        recordings = _merge_recordings(
            recordings, layer, relay_id=relay_id, day=day, prefer_secondary=True
        )

    playable: list[dict[str, Any]] = []
    for e in recordings:
        fn = Path(str(e.get("mp3") or e.get("filename") or "")).name
        if not fn:
            continue
        loc, https_url = resolve_media(raw, cfg, relay_id, day, fn)
        if loc is not None or https_url:
            playable.append(e)

    out = {
        "relay_id": relay_id,
        "day": day,
        "hour": hour,
        "count": len(playable),
        "total_duration_s": round(sum(float(e.get("duration_s") or 0) for e in playable), 3),
        "recordings": playable,
    }
    return _cache_set(ck, out)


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
            "configured": True,
        }
        # Eingabe: lokal immer listen wenn zur Aufnahme konfiguriert (auch ohne Public-Live)
        c = r.input_channel()
        meta[c.id] = {
            "id": c.id,
            "name": c.name,
            "frequency_hz": c.frequency_hz,
            "enabled": bool(r.enabled and r.input_enabled),
            "kind": "input",
            "parent_id": r.id,
            "configured": bool(r.input_enabled),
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

    pref = preferred_fs_root(raw)
    if pref is not None:
        _name, root = pref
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

    # Reihenfolge = Config-Liste (Drag&Drop); Eingabe immer direkt unter ihre Ausgabe
    parent_rank = {
        str(r.id): i for i, r in enumerate(getattr(cfg, "relays", None) or [])
    }
    relays = list(by_id.values())

    def _sort_key(entry: dict[str, Any]) -> tuple:
        rid = str(entry.get("id") or "")
        kind = str(entry.get("kind") or "")
        parent = str(entry.get("parent_id") or "")
        if kind == "input" and parent in parent_rank:
            return (parent_rank[parent], 1, rid)
        if rid in parent_rank:
            return (parent_rank[rid], 0, rid)
        return (10_000, 0 if kind == "output" else 1, str(entry.get("name") or rid))

    relays.sort(key=_sort_key)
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
    Angehaktes USB → sonst NAS → SD; HTTPS nur wenn weder USB noch NAS angehakt.
    """
    filename = Path(filename).name
    if not filename or ".." in filename:
        return None, None

    pref = preferred_fs_root(raw)
    if pref is not None:
        _name, root = pref
        p = root / "rec" / relay_id / day / filename
        if p.is_file():
            return p, None

    rec_root = local_recordings_dir(cfg)
    for local in (rec_root / relay_id / day / filename, rec_root / filename):
        if local.is_file():
            return local, None

    if not allow_https_fallback(raw):
        # USB und/oder NAS angehakt → kein Online, auch wenn Mount fehlt
        return None, None

    player = get_player_cfg(raw)
    base = player["public_https_base"]
    if base:
        return None, f"{base}/rec/{relay_id}/{day}/{filename}"
    return None, None


def sync_index_to_fs(index_dir: Path, root: Path, rels: Optional[list[str]] = None) -> int:
    """
    Lokalen Index nach <root>/data/ spiegeln (für Offline-USB/NAS).
    Mit rels nur diese relativen Pfade (inkrementell), sonst kompletter Baum.
    """
    from storage_fs import _atomic_copy  # type: ignore

    if not index_dir.is_dir():
        return 0
    n = 0
    dest_root = root / "data"
    if rels is None:
        sources = index_dir.rglob("*")
    else:
        sources = (index_dir / r for r in rels)
    for src in sources:
        if not src.is_file() or src.name.endswith(".tmp"):
            continue
        rel = src.relative_to(index_dir)
        dest = dest_root / rel
        try:
            s = src.stat()
            try:
                d = dest.stat()
                # copy2 übernimmt die mtime → gleiche Größe + mtime = gleicher Stand
                # (Toleranz für FAT/exFAT/CIFS-Zeitauflösung)
                if d.st_size == s.st_size and abs(d.st_mtime - s.st_mtime) < 2.0:
                    continue
            except OSError:
                pass
            if _atomic_copy(src, dest, skip_same_size=False):
                n += 1
                # CIFS setzt beim Überschreiben per rename die mtime auf "jetzt"
                try:
                    os.utime(dest, ns=(s.st_atime_ns, s.st_mtime_ns))
                except OSError:
                    pass
        except OSError:
            continue
    return n
