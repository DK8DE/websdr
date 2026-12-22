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
import os
import re
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from config_loader import AppConfig, expand_path, load_config

try:
    import fcntl
except ImportError:  # Windows-Entwicklung
    fcntl = None  # type: ignore[assignment]


META_NAME_RE = re.compile(r"^(.+)\.json$")
_INDEX_LOCK = threading.Lock()


@contextmanager
def _index_file_lock(index_dir: Path) -> Iterator[None]:
    """Prozessübergreifende Sperre (Empfang + Upload)."""
    index_dir.mkdir(parents=True, exist_ok=True)
    lock_path = index_dir / ".index.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def remote_recording_dir(relay_id: str, day: str) -> str:
    """Ablage der Aufnahmen auf dem Webserver, relativ zum Web-Root."""
    return f"rec/{relay_id}/{day}"


def public_channel_ids(cfg: AppConfig) -> set[str]:
    """Kanäle, die online (FTP) sichtbar sein sollen: HF + FM-Funknetz (Aufnahme/Live)."""
    ids: set[str] = set()
    for r in cfg.relays:
        if not r.enabled:
            continue
        ids.add(r.id)
        if r.input_enabled:
            ids.add(f"{r.id}-in")
    try:
        from fmnet_config import parse_channels

        for ch in parse_channels(cfg.raw or {}):
            if ch.record or ch.live:
                ids.add(ch.id)
    except Exception:
        pass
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
    tr_name = f"{stem}.transcript.json"
    tr_path = meta_path.with_name(tr_name)
    transcript_short = ""
    if tr_path.is_file():
        try:
            raw_tr = json.loads(tr_path.read_text(encoding="utf-8"))
            transcript_short = str((raw_tr or {}).get("text") or "").strip()[:160]
        except (OSError, json.JSONDecodeError, TypeError):
            transcript_short = ""
    entry = {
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
    if transcript_short or tr_path.is_file():
        entry["transcript"] = tr_name
        entry["transcript_short"] = transcript_short
    return entry


# path -> (mtime_ns, size, meta | None); Upload ruft den Scan mehrmals pro Runde auf
_META_CACHE: dict[str, tuple[int, int, Optional[dict]]] = {}


def iter_recording_metas(recordings_dir: Path, skip_stems: Optional[set[str]] = None):
    """Alle Sidecar-JSONs (keine waveform.json); skip_stems werden nicht gelesen."""
    try:
        names = sorted(
            e.name
            for e in os.scandir(recordings_dir)
            if (
                e.name.endswith(".json")
                and ".waveform." not in e.name
                and ".transcript." not in e.name
            )
        )
    except OSError:
        return
    prefix = os.path.join(str(recordings_dir), "")
    seen: set[str] = set()
    for name in names:
        stem = name[:-5]
        if skip_stems and stem in skip_stems:
            continue
        full = prefix + name
        seen.add(full)
        try:
            st = os.stat(full)
        except OSError:
            continue
        hit = _META_CACHE.get(full)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            meta = hit[2]
        else:
            try:
                with open(full, encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or ("start_utc" not in meta and "filename" not in meta):
                meta = None
            _META_CACHE[full] = (st.st_mtime_ns, st.st_size, meta)
        if meta is None:
            continue
        yield Path(full), dict(meta)
    if not skip_stems and len(_META_CACHE) > len(seen) + 500:
        for k in [k for k in _META_CACHE if k.startswith(prefix) and k not in seen]:
            _META_CACHE.pop(k, None)


def _catalog_metas(recordings_dir: Path):
    """
    Aufnahmen für den Index: aus der SQLite-Datenbank (kein Verzeichnis-Scan).
    Vor Abschluss der Migration (legacy_import_done) noch der Datei-Scan.
    """
    try:
        import db

        if db.kv_get("legacy_import_done"):
            for row in db.get_conn().execute(
                "SELECT relay,relay_name,frequency_hz,start_utc,end_utc,duration_s,"
                "mp3,waveform,meta,rel_dir,day FROM recordings ORDER BY start_utc"
            ):
                # Vollpfad nötig: sonst findet _recording_entry keine *.transcript.json
                day_dir = db.locate_dir(recordings_dir, row)
                yield day_dir / row["meta"], {
                    "relay_id": row["relay"],
                    "relay_name": row["relay_name"] or "",
                    "frequency_hz": row["frequency_hz"],
                    "start_utc": row["start_utc"],
                    "end_utc": row["end_utc"],
                    "duration_s": row["duration_s"],
                    "filename": row["mp3"],
                    "waveform_file": row["waveform"] or "",
                }
            return
    except Exception:  # noqa: BLE001
        pass
    yield from iter_recording_metas(recordings_dir)


def build_index(cfg: Optional[AppConfig] = None, index_dir: Optional[Path] = None) -> Path:
    """Gesamten Index aus recordings/ neu aufbauen."""
    if cfg is None:
        cfg = load_config()
    if index_dir is None:
        index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    with _index_file_lock(index_dir):
        with _INDEX_LOCK:
            return _build_index_unlocked(cfg=cfg, index_dir=index_dir)


def _relays_from_config(cfg: AppConfig) -> list[dict[str, Any]]:
    """Config-Kanäle (Ausgabe + Eingabe) für relays.json."""
    relays_cfg: list[dict[str, Any]] = []
    try:
        from fmnet_config import relays_for_index

        relays_cfg.extend(relays_for_index(cfg.raw or {}))
    except Exception:
        pass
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
                "enabled": bool(r.enabled and r.input_enabled),
                "kind": "input",
                "parent_id": r.id,
            }
        )
    return relays_cfg


def _station_payload(cfg: AppConfig) -> dict[str, Any]:
    callsign = str((cfg.raw or {}).get("station_callsign") or "").strip().upper()
    from player_sources import get_player_cfg

    pl = get_player_cfg(cfg.raw or {})
    default_lang = str(pl.get("default_lang") or "de").strip().lower()
    if default_lang not in ("de", "en"):
        default_lang = "de"
    heading = str(pl.get("title") or "WebSDR").strip() or "WebSDR"
    doc_title = (
        f"{heading} · {callsign}" if callsign and callsign not in heading.upper() else heading
    )
    return {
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
        "logo_dark": bool(pl.get("logo_dark")),
        "logo_light": bool(pl.get("logo_light")),
        "default_lang": default_lang,
    }, pl


def update_relays_manifest(
    cfg: Optional[AppConfig] = None,
    *,
    removed_ids: Optional[list[str]] = None,
) -> Path:
    """
    Inkrementell relays.json (+ station.json) aktualisieren – kein Full-Scan.

    - Config-Kanäle werden übernommen (Reihenfolge, Namen, enabled).
    - Entfernte/nur noch historische IDs bleiben mit enabled=false in der Liste,
      damit der lokale Archivplayer sie weiter anzeigen kann (days.json prüfen).
    - Index-Ordner und Aufnahmen werden nicht angefasst.
    - Online: FTP filtert auf öffentliche Kanäle; queue_ftp_purge räumt remote auf.
    """
    if cfg is None:
        cfg = load_config()
    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    index_dir.mkdir(parents=True, exist_ok=True)
    removed = {
        re.sub(r"[^a-z0-9_-]", "", str(x or "").strip().lower())
        for x in (removed_ids or [])
        if x
    }
    removed.discard("")

    with _index_file_lock(index_dir):
        with _INDEX_LOCK:
            cfg_list = _relays_from_config(cfg)
            cfg_ids = {str(e["id"]) for e in cfg_list}

            old = _load_json_dict(index_dir / "relays.json")
            old_by_id: dict[str, dict[str, Any]] = {}
            for r in old.get("relays") or []:
                if isinstance(r, dict) and r.get("id"):
                    old_by_id[str(r["id"])] = dict(r)

            # Historie: alles, was nicht mehr in der Config steht (oder explizit removed)
            hist: list[dict[str, Any]] = []
            seen_hist: set[str] = set()
            for rid, entry in old_by_id.items():
                if rid in cfg_ids and rid not in removed:
                    continue
                if rid in seen_hist:
                    continue
                kept = dict(entry)
                kept["id"] = rid
                kept["enabled"] = False
                # lokal: ohne configured → Player zeigt nur bei vorhandenen days.json
                kept.pop("configured", None)
                hist.append(kept)
                seen_hist.add(rid)

            # Index-Ordner ohne relays.json-Eintrag, aber mit days.json → Historie
            for p in index_dir.iterdir():
                if not p.is_dir() or p.name.startswith("."):
                    continue
                rid = p.name
                if rid in cfg_ids or rid in seen_hist:
                    continue
                if not (p / "days.json").is_file():
                    continue
                prev = old_by_id.get(rid) or {}
                kept = {
                    "id": rid,
                    "name": str(prev.get("name") or rid),
                    "enabled": False,
                    "kind": prev.get("kind")
                    or ("input" if rid.endswith("-in") else "output"),
                }
                if prev.get("frequency_hz") is not None:
                    kept["frequency_hz"] = prev.get("frequency_hz")
                if prev.get("parent_id"):
                    kept["parent_id"] = prev.get("parent_id")
                hist.append(kept)
                seen_hist.add(rid)

            relays_out = list(cfg_list) + hist
            payload = {
                "version": 1,
                "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "relays": relays_out,
            }
            _write_text_if_changed(
                index_dir / "relays.json",
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                index_dir,
            )

            station, pl = _station_payload(cfg)
            _write_text_if_changed(
                index_dir / "station.json",
                json.dumps(station, indent=2, ensure_ascii=False) + "\n",
                index_dir,
            )
            try:
                from player_embeds import sync_embed_pages

                sync_embed_pages(cfg.raw or {}, cfg, player=pl)
            except Exception:
                pass
            return index_dir


def _build_index_unlocked(
    cfg: Optional[AppConfig] = None, index_dir: Optional[Path] = None
) -> Path:
    """Full-Rebuild ohne Lock (Aufrufer hält _INDEX_LOCK)."""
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

    for path, meta in _catalog_metas(recordings_dir):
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
        if entry.get("transcript"):
            entry["transcript_url"] = f"{rec_dir}/{entry['transcript']}"
        tree[relay_id][day][hour].append(entry)

    def _write_json_if_changed(path: Path, payload: dict, *, ignore_keys: tuple[str, ...] = ()) -> None:
        """JSON nur schreiben wenn sich der Inhalt (ohne Zeitstempel) ändert."""
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        if path.is_file():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    a = {k: v for k, v in old.items() if k not in ignore_keys}
                    b = {k: v for k, v in payload.items() if k not in ignore_keys}
                    if a == b:
                        return
            except (OSError, json.JSONDecodeError):
                pass
        path.write_text(text, encoding="utf-8")
        _mark_dirty(index_dir, path)

    # relays.json
    _write_json_if_changed(
        index_dir / "relays.json",
        {
            "version": 1,
            "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "relays": relays_cfg,
        },
        ignore_keys=("updated_utc",),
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
    _write_json_if_changed(
        index_dir / "station.json",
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
            "logo_dark": bool(pl.get("logo_dark")),
            "logo_light": bool(pl.get("logo_light")),
            "default_lang": default_lang,
        },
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
                    _mark_dirty(index_dir, f)
                    f.unlink()
                p.rmdir()
            else:
                _mark_dirty(index_dir, p)
                p.unlink()

    # Pro Relais schreiben
    for relay_id, days in tree.items():
        relay_dir = index_dir / relay_id
        relay_dir.mkdir(parents=True, exist_ok=True)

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
                payload = {
                    "relay_id": relay_id,
                    "date": day,
                    "hour": hour,
                    "recordings": entries_sorted,
                }
                _write_text_if_changed(
                    day_dir / f"{hour:02d}.json",
                    json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                    index_dir,
                )

            _write_text_if_changed(
                relay_dir / f"{day}.json",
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
                index_dir,
            )

    # days.json aus allen Tagesdateien (SD + bereits nachgezogene Archiv-Fenster-Tage),
    # damit build_index und enrich_index_from_archive_window denselben Inhalt erzeugen.
    rewrite_days_json(
        index_dir,
        cutoff,
        keep={relay_id: set(days.keys()) for relay_id, days in tree.items()},
    )
    try:
        write_activity_json(index_dir)
    except Exception:  # noqa: BLE001
        pass

    return index_dir


def write_activity_json(index_dir: Path) -> bool:
    """
    activity.json für die Kalender-Heatmap des Players:
    {"relays": {relay: {"YYYY-MM-DD": [Anzahl, Sekunden]}}} aus dem DB-Katalog
    (enthält auch bereits vom Pi gelöschte Archiv-Tage).
    """
    import db

    rows = db.get_conn().execute(
        "SELECT relay, day, COUNT(*), COALESCE(SUM(duration_s), 0) FROM recordings GROUP BY relay, day"
    ).fetchall()
    relays: dict[str, dict[str, list[int]]] = {}
    for relay, day, n, secs in rows:
        relays.setdefault(str(relay), {})[str(day)] = [int(n), int(round(float(secs or 0)))]
    body = {"relays": {k: dict(sorted(v.items())) for k, v in sorted(relays.items())}}
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n"
    return _write_text_if_changed(index_dir / "activity.json", text, index_dir)


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def rewrite_days_json(
    index_dir: Path, cutoff: str, keep: Optional[dict[str, set[str]]] = None
) -> set[str]:
    """
    {relay}/days.json aus vorhandenen Tagesdateien schreiben (nur bei Änderung).

    Tage < cutoff zählen nur, wenn sie in keep[relay] stehen (SD-Aufnahmen).
    Rückgabe: Relais, deren days.json neu geschrieben wurde.
    """
    keep = keep or {}
    changed: set[str] = set()
    if not index_dir.is_dir():
        return changed
    for relay_dir in index_dir.iterdir():
        if not relay_dir.is_dir():
            continue
        relay = relay_dir.name
        keep_days = keep.get(relay) or set()
        day_set: set[str] = set()
        hours: dict[str, list[str]] = {}
        for p in relay_dir.iterdir():
            if p.is_file() and p.name.endswith(".json") and _DAY_RE.match(p.name[:-5]):
                day = p.name[:-5]
                if day < cutoff and day not in keep_days:
                    continue
                day_set.add(day)
                try:
                    payload = json.loads(p.read_text(encoding="utf-8"))
                    hs = payload.get("hours") or {}
                    if isinstance(hs, dict) and hs:
                        hours[day] = sorted(str(h) for h in hs.keys())
                except (OSError, json.JSONDecodeError):
                    pass
            elif p.is_dir() and _DAY_RE.match(p.name) and (p.name >= cutoff or p.name in keep_days):
                day_set.add(p.name)
                hh = sorted(f.stem for f in p.glob("??.json") if f.is_file())
                if hh and not hours.get(p.name):
                    hours[p.name] = hh
        if not day_set:
            continue
        day_list = sorted(day_set)
        out = {
            "relay_id": relay,
            "days": day_list,
            # belegte UTC-Stunden je Tag: der Player findet damit die
            # nächste/vorherige Aufnahme über Lücken und Tage hinweg
            "hours": {d: hours.get(d) or [] for d in day_list},
        }
        if _write_text_if_changed(
            relay_dir / "days.json",
            json.dumps(out, indent=2, ensure_ascii=False) + "\n",
            index_dir,
        ):
            changed.add(relay)
    return changed


def _mark_dirty(index_dir: Optional[Path], path: Path) -> None:
    """Geänderte Index-Datei für FTP/USB/NAS vormerken (kein Baum-Scan mehr nötig)."""
    if index_dir is None:
        return
    try:
        import db

        db.mark_index_dirty(path.relative_to(index_dir).as_posix())
    except Exception:  # noqa: BLE001
        pass


def _write_text_if_changed(path: Path, text: str, index_dir: Optional[Path] = None) -> bool:
    """Atomar schreiben, aber nur bei geändertem Inhalt (mtime bleibt sonst stabil →
    USB/NAS-Spiegel und FTP-Dirty-Check überspringen die Datei)."""
    data = text.encode("utf-8")
    try:
        if path.stat().st_size == len(data) and path.read_bytes() == data:
            return False
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    _mark_dirty(index_dir, path)
    return True


def _load_json_dict(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _upsert_hour_recording(
    index_dir: Path, relay_id: str, day: str, hour: int, entry: dict[str, Any]
) -> None:
    """Eine Aufnahme in Stunden-/Tages-/days.json einfügen oder ersetzen."""
    hour_key = f"{hour:02d}"
    relay_dir = index_dir / relay_id
    day_dir = relay_dir / day
    day_dir.mkdir(parents=True, exist_ok=True)

    hour_path = day_dir / f"{hour_key}.json"
    recordings: list[dict[str, Any]] = []
    if hour_path.is_file():
        prev = _load_json_dict(hour_path).get("recordings") or []
        if isinstance(prev, list):
            recordings = [e for e in prev if isinstance(e, dict) and e.get("id") != entry.get("id")]
    recordings.append(entry)
    recordings.sort(key=lambda e: str(e.get("start_utc") or ""))
    _write_text_if_changed(
        hour_path,
        json.dumps(
            {
                "relay_id": relay_id,
                "date": day,
                "hour": hour,
                "recordings": recordings,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        index_dir,
    )

    day_path = relay_dir / f"{day}.json"
    hour_map: dict[str, Any] = {}
    if day_path.is_file():
        prev_hours = _load_json_dict(day_path).get("hours") or {}
        if isinstance(prev_hours, dict):
            hour_map = dict(prev_hours)
    hour_map[hour_key] = {
        "count": len(recordings),
        "total_duration_s": round(
            sum(float(e.get("duration_s") or 0) for e in recordings), 3
        ),
    }
    _write_text_if_changed(
        day_path,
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
        index_dir,
    )

    days_path = relay_dir / "days.json"
    days_doc = _load_json_dict(days_path) if days_path.is_file() else {}
    day_list = [str(d) for d in (days_doc.get("days") or []) if d]
    if day not in day_list:
        day_list.append(day)
        day_list.sort()
    hours_by_day = dict(days_doc.get("hours") or {}) if isinstance(days_doc.get("hours"), dict) else {}
    hh = [str(h) for h in (hours_by_day.get(day) or [])]
    if hour_key not in hh:
        hh.append(hour_key)
        hh.sort()
    hours_by_day[day] = hh
    # Nur Stunden-Keys für Tage behalten, die in day_list stehen
    hours_by_day = {d: hours_by_day.get(d) or [] for d in day_list}
    _write_text_if_changed(
        days_path,
        json.dumps(
            {
                "relay_id": relay_id,
                "days": day_list,
                "hours": hours_by_day,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        index_dir,
    )


def update_index_after_recording(meta_path: Path, cfg: Optional[AppConfig] = None) -> None:
    """
    Nach einer neuen Aufnahme: Index inkrementell aktualisieren.

    Nur die betroffene Stunde/Tag/days.json – kein Full-Scan von recordings/.
    Fehlt der Index noch oder schlägt das Update fehl → Full-Rebuild.
    """
    try:
        fresh = load_config(cfg.path) if cfg is not None else load_config()
    except Exception:  # noqa: BLE001 – Config gerade halb geschrieben o.ä.
        fresh = cfg
    if fresh is None:
        return

    index_dir = expand_path(fresh.paths.get("index", "~/websdr/index"))
    with _index_file_lock(index_dir):
        with _INDEX_LOCK:
            try:
                if not (index_dir / "relays.json").is_file():
                    _build_index_unlocked(cfg=fresh, index_dir=index_dir)
                    return
                meta = _load_json_dict(meta_path)
                if not meta:
                    raise ValueError(f"Meta unlesbar: {meta_path}")
                start = _parse_start(meta)
                if start is None:
                    raise ValueError(f"Kein start_utc in {meta_path.name}")
                relay_id = str(meta.get("relay_id") or "unknown")
                if relay_id == "kalmit":
                    relay_id = "db0xk"
                    meta = dict(meta)
                    meta["relay_id"] = "db0xk"
                day = start.strftime("%Y-%m-%d")
                hour = int(start.hour)
                entry = _recording_entry(meta, meta_path)
                entry["relay_id"] = relay_id
                rec_dir = remote_recording_dir(relay_id, day)
                entry["mp3_url"] = f"{rec_dir}/{entry['mp3']}"
                entry["waveform_url"] = (
                    f"{rec_dir}/{entry['waveform']}" if entry["waveform"] else ""
                )
                if entry.get("transcript"):
                    entry["transcript_url"] = f"{rec_dir}/{entry['transcript']}"
                _upsert_hour_recording(index_dir, relay_id, day, hour, entry)
            except Exception as exc:  # noqa: BLE001
                # Robustheit: bei kaputtem Teilindex lieber einmal vollständig neu
                try:
                    from app_log import get_logger

                    get_logger("INDEX").warning(
                        "Inkrementeller Index fehlgeschlagen (%s) – Full-Rebuild", exc
                    )
                except Exception:
                    pass
                _build_index_unlocked(cfg=fresh, index_dir=index_dir)


if __name__ == "__main__":
    import sys

    cfg_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    cfg = load_config(cfg_path) if cfg_path else load_config()
    out = build_index(cfg)
    print(f"Index geschrieben: {out}")
