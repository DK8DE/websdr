#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Schlanke Read-only-SQLite für die Online-Transkript-Suche (FTP data/).

Nicht die Haupt-websdr.db – nur Treffer-Metadaten + FTS5.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

import db
from callsign_search import (
    classify_query,
    fts_match_query as build_fts_match,
    search_appendix,
)
from config_loader import AppConfig, expand_path, load_config
from json_index import remote_recording_dir
from transcripts import transcript_cfg

log = logging.getLogger("websdr.transcript_search")

SEARCH_DB_NAME = "transcripts-search.sqlite"
KV_DIRTY = "search_export_dirty"
SNIP_LEN = 160

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits(
  stem TEXT PRIMARY KEY,
  relay TEXT NOT NULL,
  day TEXT NOT NULL,
  start_utc TEXT NOT NULL,
  duration_s REAL NOT NULL DEFAULT 0,
  mp3 TEXT NOT NULL,
  relay_name TEXT NOT NULL DEFAULT '',
  text_snip TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS hits_day ON hits(day);
CREATE INDEX IF NOT EXISTS hits_relay_day ON hits(relay, day);
"""


def search_db_path(cfg: Optional[AppConfig] = None) -> Path:
    if cfg is None:
        cfg = load_config()
    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    return index_dir / SEARCH_DB_NAME


def mark_search_export_dirty() -> None:
    db.kv_set(KV_DIRTY, True)


def search_export_needed(cfg: Optional[AppConfig] = None) -> bool:
    """True wenn Publish an und (dirty oder Datei fehlt)."""
    if cfg is None:
        cfg = load_config()
    tcfg = transcript_cfg(cfg.raw)
    if not tcfg.get("enabled") or not tcfg.get("publish"):
        return False
    path = search_db_path(cfg)
    if not path.is_file():
        return True
    return bool(db.kv_get(KV_DIRTY, False))


def build_search_sqlite(cfg: Optional[AppConfig] = None, *, force: bool = False) -> Path:
    """
    hits + hits_fts aus websdr.db erzeugen (atomar).
    Gibt den Zielpfad zurück.
    """
    if cfg is None:
        cfg = load_config()
    out = search_db_path(cfg)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    if tmp.is_file():
        tmp.unlink(missing_ok=True)

    conn = sqlite3.connect(str(tmp))
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.executescript(_SCHEMA)
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE hits_fts USING fts5("
                "stem UNINDEXED, text, "
                "tokenize='unicode61 remove_diacritics 1')"
            )
        except sqlite3.Error as exc:
            log.warning("FTS5 Search-Export: %s", exc)
            conn.close()
            tmp.unlink(missing_ok=True)
            raise

        hit_rows: list[tuple] = []
        fts_rows: list[tuple] = []
        rows = db.get_conn().execute(
            """
            SELECT t.stem, t.text, r.relay, r.day, r.start_utc, r.duration_s,
                   r.mp3, r.relay_name
            FROM transcripts t
            JOIN recordings r ON r.stem = t.stem
            WHERE t.status = 'done' AND IFNULL(t.text, '') != ''
            ORDER BY r.start_utc DESC
            """
        ).fetchall()
        for r in rows:
            text = str(r["text"] or "").strip()
            if not text:
                continue
            snip = text[:SNIP_LEN]
            relay = str(r["relay"] or "")
            relay_name = str(r["relay_name"] or "")
            hit_rows.append(
                (
                    r["stem"],
                    relay,
                    r["day"],
                    r["start_utc"],
                    float(r["duration_s"] or 0),
                    r["mp3"] or f"{r['stem']}.mp3",
                    relay_name,
                    snip,
                    text,
                )
            )
            app = search_appendix(text, relay_id=relay, relay_name=relay_name)
            fts_rows.append((r["stem"], f"{text} {app}".strip() if app else text))

        conn.executemany(
            "INSERT INTO hits(stem,relay,day,start_utc,duration_s,mp3,relay_name,text_snip,text)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            hit_rows,
        )
        if fts_rows:
            conn.executemany("INSERT INTO hits_fts(stem, text) VALUES(?,?)", fts_rows)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(k,v) VALUES('count',?)",
            (str(len(hit_rows)),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(k,v) VALUES('updated_utc',?)",
            (db.utc_now(),),
        )
        conn.commit()
    finally:
        conn.close()

    tmp.replace(out)
    db.kv_set(KV_DIRTY, False)
    try:
        db.mark_index_dirty(SEARCH_DB_NAME, ("ftp", "usb", "nas"))
    except Exception:
        pass
    log.info("Search-SQLite: %s (%d Treffer)", out, len(hit_rows))
    return out


def ensure_search_export(cfg: Optional[AppConfig] = None) -> Optional[Path]:
    """Bei Bedarf neu bauen; None wenn Publish aus."""
    if cfg is None:
        cfg = load_config()
    tcfg = transcript_cfg(cfg.raw)
    if not tcfg.get("enabled") or not tcfg.get("publish"):
        return None
    if search_export_needed(cfg):
        return build_search_sqlite(cfg)
    path = search_db_path(cfg)
    return path if path.is_file() else None


def fts_match_query(raw: str, *, mode: str = "and") -> str:
    """Benutzertext → sichere FTS5-MATCH-Klausel (Rufzeichen-Expansion)."""
    return build_fts_match(raw, mode=mode)


def _run_local_match(
    match: str,
    *,
    day_from: str,
    day_to: str,
    limit: int,
) -> list[sqlite3.Row]:
    sql = """
        SELECT r.stem, r.relay, r.day, r.start_utc, r.duration_s, r.mp3, r.relay_name,
               t.text AS text
        FROM recordings r
        JOIN transcripts t ON t.stem = r.stem
        WHERE t.status = 'done'
          AND r.stem IN (
            SELECT DISTINCT stem FROM transcripts_fts WHERE transcripts_fts MATCH ?
          )
    """
    params: list[Any] = [match]
    if day_from:
        sql += " AND r.day >= ?"
        params.append(day_from)
    if day_to:
        sql += " AND r.day <= ?"
        params.append(day_to)
    sql += " ORDER BY r.start_utc DESC LIMIT ?"
    params.append(limit)
    return list(db.get_conn().execute(sql, params).fetchall())


def search_local(
    q: str,
    *,
    day_from: str = "",
    day_to: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Suche in websdr.db (lokaler Player)."""
    limit = max(1, min(200, int(limit or 50)))
    day_from = (day_from or "").strip()[:10]
    day_to = (day_to or "").strip()[:10]
    match_and = fts_match_query(q, mode="and")
    if not match_and:
        return []

    match_mode = "strict"
    try:
        rows = _run_local_match(match_and, day_from=day_from, day_to=day_to, limit=limit)
        if not rows:
            match_or = fts_match_query(q, mode="or")
            if match_or and match_or != match_and:
                rows = _run_local_match(
                    match_or, day_from=day_from, day_to=day_to, limit=limit
                )
                if rows:
                    match_mode = "soft"
        if classify_query(q) == "callsign" and rows:
            match_mode = "callsign"
    except sqlite3.Error as exc:
        log.warning("Lokale Suche: %s", exc)
        return []

    out: list[dict[str, Any]] = []
    for r in rows:
        relay = r["relay"]
        day = r["day"]
        mp3 = r["mp3"] or f"{r['stem']}.mp3"
        rec_dir = remote_recording_dir(relay, day)
        text = str(r["text"] or "").strip()
        snip = text[:SNIP_LEN]
        out.append(
            {
                "stem": r["stem"],
                "id": r["stem"],
                "relay_id": relay,
                "relay_name": r["relay_name"] or relay,
                "day": day,
                "start_utc": r["start_utc"],
                "duration_s": float(r["duration_s"] or 0),
                "mp3": mp3,
                "mp3_url": f"{rec_dir}/{mp3}",
                "text_snip": snip,
                "text": text,
                "match_mode": match_mode,
            }
        )
    return out
