#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JSON-Index für die (spätere) statische Webseite.

Struktur unter index/:
  relays.json
  {relay_id}/days.json
  {relay_id}/{YYYY-MM-DD}.json          – Tagesübersicht (Stunden-Keys)
  {relay_id}/{YYYY-MM-DD}/{HH}.json     – Aufnahmen einer Stunde

Die Webseite lädt gezielt Stunden-Dateien (aktuell / vorher / nachher).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from config_loader import AppConfig, expand_path, load_config


META_NAME_RE = re.compile(r"^(.+)\.json$")


def remote_recording_dir(relay_id: str, day: str) -> str:
    """Ablage der Aufnahmen auf dem Webserver, relativ zum Web-Root."""
    return f"rec/{relay_id}/{day}"


def public_channel_ids(cfg: AppConfig) -> set[str]:
    """Kanäle, die online (FTP) sichtbar sein sollen: nur aktivierte Ausgabe/Eingabe."""
    ids: set[str] = set()
    for r in cfg.relays:
        if not r.enabled:
            continue
        ids.add(r.id)
        if r.input_enabled:
            ids.add(f"{r.id}-in")
    return ids


def recording_day(meta: dict) -> Optional[str]:
    start = _parse_start(meta)
    return start.strftime("%Y-%m-%d") if start else None


def _parse_start(meta: dict) -> Optional[datetime]:
    raw = meta.get("start_utc") or meta.get("start") or ""
    if not raw:
        return None
    try:
        # 2026-11-23T20:49:09.170181Z
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw).astimezone(timezone.utc)
    except ValueError:
        return None


def _recording_entry(meta: dict, meta_path: Path) -> dict[str, Any]:
    stem = meta_path.stem
    wf = meta.get("waveform_file") or f"{stem}.waveform.json"
    mp3 = meta.get("filename") or f"{stem}.mp3"
    return {
        "id": stem,
        "relay_id": meta.get("relay_id", ""),
        "relay_name": meta.get("relay_name", ""),
        "frequency_hz": meta.get("frequency_hz"),
        "start_utc": meta.get("start_utc"),
        "end_utc": meta.get("end_utc"),
        "duration_s": meta.get("duration_s"),
        "mp3": mp3,
        "waveform": wf,
        "meta": meta_path.name,
    }


def iter_recording_metas(recordings_dir: Path):
    """Alle Sidecar-JSONs (keine waveform.json)."""
    for path in sorted(recordings_dir.glob("*.json")):
        if path.name.endswith(".waveform.json"):
            continue
        if ".waveform." in path.name:
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if "start_utc" not in meta and "filename" not in meta:
            continue
        yield path, meta


def build_index(cfg: Optional[AppConfig] = None, index_dir: Optional[Path] = None) -> Path:
    """Gesamten Index aus recordings/ neu aufbauen."""
    if cfg is None:
        cfg = load_config()
    recordings_dir = cfg.recordings_dir
    if index_dir is None:
        index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    index_dir.mkdir(parents=True, exist_ok=True)

    # Lokaler Index: alle Config-Kanäle + Historie (auch deaktiviert).
    # Online/FTP bekommt später nur öffentliche (aktivierte) Kanäle.
    relays_cfg = []
    for r in cfg.relays:
        relays_cfg.append(
            {
                "id": r.id,
                "name": r.name,
                "frequency_hz": r.frequency_hz,
                "enabled": r.enabled,
                "kind": "output",
            }
        )
        c = r.input_channel()
        relays_cfg.append(
            {
                "id": c.id,
                "name": c.name,
                "frequency_hz": c.frequency_hz,
                # Eingabe nur „aktiv“, wenn Relais und Eingabe eingeschaltet
                "enabled": bool(r.enabled and r.input_enabled),
                "kind": "input",
                "parent_id": r.id,
            }
        )
    known_ids = {r["id"] for r in relays_cfg}

    # Gruppierung: relay -> date -> hour -> [entries]
    tree: dict[str, dict[str, dict[int, list]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )

    for path, meta in iter_recording_metas(recordings_dir):
        start = _parse_start(meta)
        if start is None:
            continue
        relay_id = str(meta.get("relay_id") or "unknown")
        # Alte Aufnahmen mit id kalmit → db0xk mappen falls nötig
        if relay_id == "kalmit":
            relay_id = "db0xk"
            meta = dict(meta)
            meta["relay_id"] = "db0xk"
        if relay_id not in known_ids:
            relays_cfg.append(
                {
                    "id": relay_id,
                    "name": meta.get("relay_name", relay_id),
                    "frequency_hz": meta.get("frequency_hz"),
                    "enabled": False,
                }
            )
            known_ids.add(relay_id)

        day = start.strftime("%Y-%m-%d")
        hour = start.hour
        entry = _recording_entry(meta, path)
        entry["relay_id"] = relay_id
        # Pfade relativ zum Web-Root (websdr/), siehe ftp_upload.remote_recording_dir
        rec_dir = remote_recording_dir(relay_id, day)
        entry["mp3_url"] = f"{rec_dir}/{entry['mp3']}"
        entry["waveform_url"] = f"{rec_dir}/{entry['waveform']}" if entry["waveform"] else ""
        tree[relay_id][day][hour].append(entry)

    # relays.json
    relays_path = index_dir / "relays.json"
    relays_path.write_text(
        json.dumps(
            {
                "version": 1,
                "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "relays": relays_cfg,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # station.json – Rufzeichen + Branding (FTP → data/station.json)
    callsign = str((cfg.raw or {}).get("station_callsign") or "").strip().upper()
    from player_sources import get_player_cfg

    pl = get_player_cfg(cfg.raw or {})
    default_lang = str(pl.get("default_lang") or "de").strip().lower()
    if default_lang not in ("de", "en"):
        default_lang = "de"
    heading = str(pl.get("title") or "WebSDR").strip() or "WebSDR"
    doc_title = f"{heading} · {callsign}" if callsign and callsign not in heading.upper() else heading
    (index_dir / "station.json").write_text(
        json.dumps(
            {
                "callsign": callsign,
                "title": doc_title,
                "heading": heading,
                "copyright": str(pl.get("copyright") or ""),
                "hide_header": bool(pl.get("hide_header")),
                "hide_footer": bool(pl.get("hide_footer")),
                "marks_enabled": bool(pl.get("marks_enabled", True)),
                "calendar_open": bool(pl.get("calendar_open")),
                "start_zoom_min": int(pl.get("start_zoom_min") or 60),
                "default_theme": str(pl.get("default_theme") or "system"),
                "logo_v": int(pl.get("logo_v") or 0),
                "default_lang": default_lang,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # Einzelplayer-Embeds (site/{ID}.html) mit Relais-Liste abgleichen
    try:
        from player_embeds import sync_embed_pages

        sync_embed_pages(cfg.raw or {}, cfg, player=pl)
    except Exception:
        pass

    # Tage ohne Aufnahmen mehr (Aufbewahrung abgelaufen) aus dem Index entfernen.
    # Ausnahme: Tage im FTP-Fenster (remote_days) – die können nur auf USB/NAS
    # liegen und werden danach per enrich_index_from_archive_window nachgezogen.
    try:
        remote_days = int((cfg.raw.get("retention") or {}).get("remote_days", 60))
    except (TypeError, ValueError):
        remote_days = 60
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, remote_days))).strftime(
        "%Y-%m-%d"
    )
    for relay_dir in [p for p in index_dir.iterdir() if p.is_dir()]:
        keep = tree.get(relay_dir.name, {})
        for p in list(relay_dir.iterdir()):
            day = p.name[:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or day in keep:
                continue
            if day >= cutoff:
                continue  # Fenster-Tage behalten (Archiv-Index)
            if p.is_dir():
                for f in p.iterdir():
                    f.unlink()
                p.rmdir()
            else:
                p.unlink()

    # Pro Relais schreiben
    for relay_id, days in tree.items():
        relay_dir = index_dir / relay_id
        relay_dir.mkdir(parents=True, exist_ok=True)
        day_list = sorted(days.keys())
        (relay_dir / "days.json").write_text(
            json.dumps(
                {
                    "relay_id": relay_id,
                    "days": day_list,
                    # belegte UTC-Stunden je Tag: der Player findet damit die
                    # nächste/vorherige Aufnahme über Lücken und Tage hinweg
                    "hours": {d: [f"{h:02d}" for h in sorted(days[d])] for d in day_list},
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        for day, hours in days.items():
            day_dir = relay_dir / day
            day_dir.mkdir(parents=True, exist_ok=True)
            hour_map = {}
            for hour, entries in sorted(hours.items()):
                entries_sorted = sorted(entries, key=lambda e: e.get("start_utc") or "")
                hour_map[f"{hour:02d}"] = {
                    "count": len(entries_sorted),
                    "total_duration_s": round(
                        sum(float(e.get("duration_s") or 0) for e in entries_sorted), 3
                    ),
                }
                hour_path = day_dir / f"{hour:02d}.json"
                # atomar: temp → rename
                tmp = hour_path.with_suffix(".json.tmp")
                payload = {
                    "relay_id": relay_id,
                    "date": day,
                    "hour": hour,
                    "recordings": entries_sorted,
                }
                tmp.write_text(
                    json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                tmp.replace(hour_path)

            day_path = relay_dir / f"{day}.json"
            tmp = day_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "relay_id": relay_id,
                        "date": day,
                        "hours": hour_map,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            tmp.replace(day_path)

    return index_dir


def update_index_after_recording(meta_path: Path, cfg: Optional[AppConfig] = None) -> None:
    """
    Nach einer neuen Aufnahme: Index neu aufbauen.

    Für den Start einfach und robust (wenige Dateien). Später kann das
    inkrementell pro Stunde optimiert werden.

    Die Relais-Liste kommt immer aus der gespeicherten config.json, nicht aus
    der Kopie des laufenden Empfängers – sonst würden neu angelegte Relais bis
    zum Neustart wieder aus relays.json verschwinden.
    """
    try:
        fresh = load_config(cfg.path) if cfg is not None else load_config()
    except Exception:  # noqa: BLE001 – Config gerade halb geschrieben o.ä.
        fresh = cfg
    build_index(cfg=fresh)


if __name__ == "__main__":
    import sys

    cfg_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    cfg = load_config(cfg_path) if cfg_path else load_config()
    out = build_index(cfg)
    print(f"Index geschrieben: {out}")
