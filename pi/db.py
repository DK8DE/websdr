#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SQLite-Katalog für Aufnahmen, Zustellstatus und Sync-Zustand.

Warum: Bisher wurde der Zustand bei jedem Zyklus aus dem Dateisystem abgeleitet
(Scan über alle Aufnahmen) und als komplettes upload_state.json gespeichert.
Mit 100.000+ Dateien skaliert das nicht. Die Datenbank liefert:

  * recordings   – Katalog (eine Zeile je Aufnahme, Pfad = rel_dir)
  * deliveries   – Zustellstatus je Aufnahme und Ziel (usb/nas/ftp), indiziert
  * kv           – kleine Zustandswerte (Jobs, Zeitstempel)
  * sigs         – Datei-Signaturen (Index/Seite) für den FTP-Abgleich
  * index_dirty  – geänderte Index-Dateien je Ziel (kein Baum-Scan mehr nötig)
  * archive_files– Katalog der MP3s auf USB/NAS (kein rglob mehr nötig)

Die Dateien (MP3 + JSON) bleiben die Wahrheit: die DB ist jederzeit aus den
Dateien neu aufbaubar (db_migrate.rebuild_*).

SQLite im WAL-Modus ist mehrprozessfähig (multi_rx, Upload, Web).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import MutableMapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from runtime_home import HOME

TARGETS = ("usb", "nas", "ftp")
SCHEMA_VERSION = 4
_FTS_TOKENIZE = "unicode61 remove_diacritics 1"
_FTS_CREATE = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS transcripts_fts USING fts5("
    "stem UNINDEXED, start_s UNINDEXED, end_s UNINDEXED, text, "
    f"tokenize='{_FTS_TOKENIZE}')"
)

DB_DIR = Path(os.environ.get("WEBSDR_DB_DIR") or (HOME / "db"))
DB_PATH = DB_DIR / "websdr.db"

OPEN_STATUSES = ("pending", "error", "")
ERROR_RETRY_S = 60  # fehlgeschlagene Zustellungen frühestens nach 60 s erneut

_local = threading.local()
_schema_lock = threading.Lock()
_schema_ready: set[str] = set()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def set_db_path(path: Path) -> None:
    """Nur für Tests/Tools: anderen DB-Pfad verwenden."""
    global DB_PATH, DB_DIR
    close_conn()
    DB_PATH = Path(path)
    DB_DIR = DB_PATH.parent


# ------------------------------------------------------------------ Verbindung

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS recordings(
  stem TEXT PRIMARY KEY,
  relay TEXT NOT NULL,
  day TEXT NOT NULL,
  hour INTEGER NOT NULL DEFAULT 0,
  start_utc TEXT NOT NULL,
  end_utc TEXT,
  duration_s REAL,
  frequency_hz REAL,
  relay_name TEXT,
  mp3 TEXT NOT NULL,
  waveform TEXT NOT NULL DEFAULT '',
  meta TEXT NOT NULL,
  rel_dir TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  local_present INTEGER NOT NULL DEFAULT 1,
  created_utc TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS rec_relay_day ON recordings(relay, day, hour);
CREATE INDEX IF NOT EXISTS rec_day ON recordings(day);
CREATE INDEX IF NOT EXISTS rec_local_day ON recordings(local_present, day);
CREATE INDEX IF NOT EXISTS rec_local_start ON recordings(local_present, start_utc);
CREATE INDEX IF NOT EXISTS rec_reldir ON recordings(rel_dir);

CREATE TABLE IF NOT EXISTS deliveries(
  stem TEXT NOT NULL,
  target TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  updated_utc TEXT NOT NULL DEFAULT '',
  verified_utc TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(stem, target)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS del_target_status ON deliveries(target, status);

CREATE TABLE IF NOT EXISTS sigs(
  scope TEXT NOT NULL,
  rel TEXT NOT NULL,
  val TEXT NOT NULL,
  PRIMARY KEY(scope, rel)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS index_dirty(
  target TEXT NOT NULL,
  rel TEXT NOT NULL,
  PRIMARY KEY(target, rel)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS archive_files(
  root TEXT NOT NULL,
  relay TEXT NOT NULL,
  day TEXT NOT NULL,
  name TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(root, relay, day, name)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS arch_root_day ON archive_files(root, relay, day);

CREATE TABLE IF NOT EXISTS config_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  sha TEXT NOT NULL,
  content TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transcripts(
  stem TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'pending',
  text TEXT NOT NULL DEFAULT '',
  lang TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_utc TEXT NOT NULL DEFAULT '',
  updated_utc TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS tr_status ON transcripts(status, updated_utc);

CREATE TABLE IF NOT EXISTS transcript_segments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  stem TEXT NOT NULL,
  seg_idx INTEGER NOT NULL DEFAULT 0,
  start_s REAL NOT NULL DEFAULT 0,
  end_s REAL NOT NULL DEFAULT 0,
  text TEXT NOT NULL DEFAULT '',
  UNIQUE(stem, seg_idx)
);
CREATE INDEX IF NOT EXISTS trseg_stem ON transcript_segments(stem, start_s);

CREATE TABLE IF NOT EXISTS login_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 0,
  username TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '',
  ua TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'online',
  remote_name TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS login_events_ts ON login_events(ts DESC);
CREATE UNIQUE INDEX IF NOT EXISTS login_events_remote ON login_events(remote_name)
  WHERE remote_name != '';
"""


def _configure(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-8000")  # ~8 MB je Verbindung
    conn.execute("PRAGMA wal_autocheckpoint=2000")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    key = str(DB_PATH)
    if key in _schema_ready:
        return
    with _schema_lock:
        if key in _schema_ready:
            return
        conn.executescript(_SCHEMA)
        # FTS5 für Suche (Segmente); Fehler nicht fatal (sehr alte SQLite)
        try:
            conn.execute(_FTS_CREATE)
        except sqlite3.Error:
            pass
        row = conn.execute("SELECT v FROM kv WHERE k='schema_version'").fetchone()
        cur = int(json.loads(row[0])) if row else 0
        if cur < SCHEMA_VERSION:
            if cur < 3:
                try:
                    rebuild_transcripts_fts(conn)
                except sqlite3.Error:
                    pass
            conn.execute(
                "INSERT OR REPLACE INTO kv(k,v) VALUES('schema_version',?)",
                (json.dumps(SCHEMA_VERSION),),
            )
        _schema_ready.add(key)


def get_conn() -> sqlite3.Connection:
    """Verbindung des aktuellen Threads (pro Prozess/Thread eigene Verbindung)."""
    conn = getattr(_local, "conn", None)
    if (
        conn is not None
        and getattr(_local, "pid", None) == os.getpid()
        and getattr(_local, "path", None) == str(DB_PATH)
    ):
        return conn
    DB_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=60, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _configure(conn)
    _ensure_schema(conn)
    _local.conn = conn
    _local.pid = os.getpid()
    _local.path = str(DB_PATH)
    return conn


def close_conn() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    _local.conn = None


class tx:
    """Transaktion: with db.tx() as c: …  (BEGIN IMMEDIATE, Commit/Rollback)."""

    def __enter__(self) -> sqlite3.Connection:
        self.conn = get_conn()
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.conn.execute("COMMIT")
        else:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass


# ------------------------------------------------------------------ kv

def kv_get(key: str, default: Any = None) -> Any:
    row = get_conn().execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def kv_set(key: str, value: Any) -> None:
    get_conn().execute(
        "INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)",
        (key, json.dumps(value, ensure_ascii=False, separators=(",", ":"))),
    )


def kv_del(key: str) -> None:
    get_conn().execute("DELETE FROM kv WHERE k=?", (key,))


def kv_all() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in get_conn().execute("SELECT k,v FROM kv"):
        try:
            out[row[0]] = json.loads(row[1])
        except ValueError:
            continue
    return out


# ------------------------------------------------------------------ sigs

class SigMap(MutableMapping):
    """dict-Schnittstelle über die Tabelle sigs (Index-/Seiten-Signaturen)."""

    def __init__(self, scope: str) -> None:
        self.scope = scope

    def __getitem__(self, key: str) -> str:
        row = get_conn().execute(
            "SELECT val FROM sigs WHERE scope=? AND rel=?", (self.scope, key)
        ).fetchone()
        if row is None:
            raise KeyError(key)
        return row[0]

    def get(self, key: str, default: Any = None) -> Any:
        row = get_conn().execute(
            "SELECT val FROM sigs WHERE scope=? AND rel=?", (self.scope, key)
        ).fetchone()
        return default if row is None else row[0]

    def __setitem__(self, key: str, value: str) -> None:
        get_conn().execute(
            "INSERT OR REPLACE INTO sigs(scope,rel,val) VALUES(?,?,?)",
            (self.scope, key, str(value)),
        )

    def __delitem__(self, key: str) -> None:
        cur = get_conn().execute("DELETE FROM sigs WHERE scope=? AND rel=?", (self.scope, key))
        if cur.rowcount == 0:
            raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        return (
            get_conn().execute(
                "SELECT 1 FROM sigs WHERE scope=? AND rel=?", (self.scope, key)
            ).fetchone()
            is not None
        )

    def __iter__(self) -> Iterator[str]:
        return iter([r[0] for r in get_conn().execute("SELECT rel FROM sigs WHERE scope=?", (self.scope,))])

    def __len__(self) -> int:
        return int(get_conn().execute("SELECT COUNT(*) FROM sigs WHERE scope=?", (self.scope,)).fetchone()[0])

    def clear(self) -> None:
        get_conn().execute("DELETE FROM sigs WHERE scope=?", (self.scope,))

    def replace_all(self, mapping: dict[str, str]) -> None:
        with tx() as c:
            c.execute("DELETE FROM sigs WHERE scope=?", (self.scope,))
            c.executemany(
                "INSERT OR REPLACE INTO sigs(scope,rel,val) VALUES(?,?,?)",
                [(self.scope, k, str(v)) for k, v in mapping.items()],
            )


# ------------------------------------------------------------------ Aufnahmen

def normalize_relay(relay_id: str) -> str:
    rid = str(relay_id or "unknown")
    return "db0xk" if rid == "kalmit" else rid


def rel_dir_for(relay: str, day: str) -> str:
    return f"{normalize_relay(relay)}/{day}"


def day_of(start_utc: str) -> str:
    return (start_utc or "")[:10]


def _enabled_now() -> list[str]:
    try:
        from config_loader import load_config
        from storage_targets import enabled_targets, get_storage

        return enabled_targets(get_storage(load_config().raw))
    except Exception:  # noqa: BLE001
        return ["ftp"]


def register_recording(
    meta: dict[str, Any],
    *,
    meta_name: str,
    rel_dir: str,
    size: int = 0,
    local_present: bool = True,
    enabled: Optional[list[str]] = None,
    conn: Optional[sqlite3.Connection] = None,
    new_deliveries: bool = True,
) -> Optional[str]:
    """Aufnahme im Katalog anlegen/aktualisieren; fehlende Zustellzeilen anlegen."""
    start = str(meta.get("start_utc") or meta.get("start") or "")
    if not start:
        return None
    stem = meta_name[:-5] if meta_name.endswith(".json") else Path(meta_name).stem
    relay = normalize_relay(str(meta.get("relay_id") or "unknown"))
    day = day_of(start)
    try:
        hour = int(start[11:13])
    except ValueError:
        hour = 0
    mp3 = str(meta.get("filename") or f"{stem}.mp3")
    wf = str(meta.get("waveform_file") or "")
    c = conn or get_conn()
    c.execute(
        """INSERT INTO recordings(stem,relay,day,hour,start_utc,end_utc,duration_s,frequency_hz,
                                  relay_name,mp3,waveform,meta,rel_dir,size,local_present,created_utc)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(stem) DO UPDATE SET
             relay=excluded.relay, day=excluded.day, hour=excluded.hour,
             start_utc=excluded.start_utc, end_utc=excluded.end_utc,
             duration_s=excluded.duration_s, frequency_hz=excluded.frequency_hz,
             relay_name=excluded.relay_name, mp3=excluded.mp3, waveform=excluded.waveform,
             meta=excluded.meta, rel_dir=excluded.rel_dir, size=excluded.size,
             local_present=excluded.local_present""",
        (
            stem, relay, day, hour, start, meta.get("end_utc"), meta.get("duration_s"),
            meta.get("frequency_hz"), meta.get("relay_name") or "", mp3, wf, meta_name,
            rel_dir, int(size or 0), 1 if local_present else 0, utc_now(),
        ),
    )
    if new_deliveries:
        en = enabled if enabled is not None else _enabled_now()
        now = utc_now()
        c.executemany(
            "INSERT OR IGNORE INTO deliveries(stem,target,status,updated_utc) VALUES(?,?,?,?)",
            [(stem, t, "pending" if t in en else "disabled", now) for t in TARGETS],
        )
    return stem


def _recording_search_roots(rec_root: Path) -> list[Path]:
    """Aufnahme-Wurzeln: Ramdisk/SD, Legacy, dann USB/NAS rec/ (für FTP nach Remote-Purge)."""
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        try:
            key = str(p.resolve()) if p.exists() else str(p)
        except OSError:
            key = str(p)
        if key in seen:
            return
        seen.add(key)
        roots.append(p)

    _add(Path(rec_root))
    # Legacy: Aufnahmen lagen unter ~/websdr|aufzeichnen/recordings
    for name in ("websdr", "aufzeichnen"):
        _add(Path.home() / name / "recordings")
    _add(HOME / "recordings")
    # Dauerhafte Speicher (Remote-Transkript: Ramdisk schon leer, FTP liest von hier)
    try:
        from config_loader import load_config
        from player_sources import fs_roots

        for _name, root in fs_roots(load_config().raw):
            _add(Path(root) / "rec")
            _add(Path(root))
    except Exception:
        pass
    return roots


def locate_dir(rec_root: Path, row: sqlite3.Row) -> Path:
    """Verzeichnis der Aufnahme: rel_dir, sonst Alternative (flach ↔ Relais/Tag).

    Sucht Legacy- und USB/NAS-Archive. Bevorzugt Ordner mit MP3 (nach Remote-Purge
    kann Meta noch auf der Ramdisk liegen, Audio nur auf NAS).
    """
    rel = str(row["rel_dir"] or "")
    relay = str(row["relay"] or "")
    day = str(row["day"] or "")
    mp3_name = str(row["mp3"] or "")
    meta_name = str(row["meta"] or "")

    def _has_mp3(d: Path) -> bool:
        try:
            return bool(mp3_name) and (d / mp3_name).is_file()
        except OSError:
            return False

    def _has_meta(d: Path) -> bool:
        try:
            return bool(meta_name) and (d / meta_name).is_file()
        except OSError:
            return False

    candidates: list[Path] = []
    for root in _recording_search_roots(rec_root):
        primary = root / rel if rel else root
        alt = root if rel else root / rel_dir_for(relay, day)
        laid = root / rel_dir_for(relay, day)
        for d in (primary, alt, laid):
            if d not in candidates:
                candidates.append(d)
    for d in candidates:
        if _has_mp3(d):
            return d
    for d in candidates:
        if _has_meta(d):
            return d
    return rec_root / rel if rel else rec_root / rel_dir_for(relay, day)


def row_item(rec_root: Path, row: sqlite3.Row) -> tuple[str, Path, dict[str, Any]]:
    """(stem, meta_path, meta) – kompatibel zu den bisherigen Upload-Funktionen."""
    d = locate_dir(rec_root, row)
    meta = {
        "relay_id": row["relay"],
        "relay_name": row["relay_name"] or "",
        "frequency_hz": row["frequency_hz"],
        "start_utc": row["start_utc"],
        "end_utc": row["end_utc"],
        "duration_s": row["duration_s"],
        "filename": row["mp3"],
        "waveform_file": row["waveform"] or "",
        "_dir": str(d),
    }
    return row["stem"], d / row["meta"], meta


def get_recording(stem: str) -> Optional[sqlite3.Row]:
    return get_conn().execute("SELECT * FROM recordings WHERE stem=?", (stem,)).fetchone()


def set_local_missing(stem: str) -> None:
    get_conn().execute("UPDATE recordings SET local_present=0 WHERE stem=?", (stem,))


def delete_recording(stem: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM deliveries WHERE stem=?", (stem,))
        try:
            c.execute("DELETE FROM transcripts_fts WHERE stem=?", (stem,))
        except sqlite3.Error:
            pass
        c.execute("DELETE FROM transcript_segments WHERE stem=?", (stem,))
        c.execute("DELETE FROM transcripts WHERE stem=?", (stem,))
        c.execute("DELETE FROM recordings WHERE stem=?", (stem,))


# ------------------------------------------------------------------ Transkripte

def enqueue_transcript(
    stem: str,
    *,
    duration_s: float = 0.0,
    min_duration_s: float = 2.5,
    force: bool = False,
    skip_reason: str = "",
) -> str:
    """
    Aufnahme zur Transkription vormerken.
    Rückgabe: pending|skipped|done|unchanged
    """
    stem = str(stem or "").strip()
    if not stem:
        return "skipped"
    now = utc_now()
    if skip_reason and not force:
        # Relais aus / VAD: als done ohne Text – nicht dauerhaft „übersprungen“
        save_transcript_result(
            stem,
            text="",
            segments=[],
            lang="",
            model=f"empty:{(skip_reason or '')[:40]}",
        )
        return "done"
    if not force and float(duration_s or 0) > 0 and float(duration_s) < float(min_duration_s):
        save_transcript_result(
            stem,
            text="",
            segments=[],
            lang="",
            model="empty:zu kurz",
        )
        return "done"
    row = get_conn().execute(
        "SELECT status FROM transcripts WHERE stem=?", (stem,)
    ).fetchone()
    if row and row["status"] == "done" and not force:
        return "done"
    if row and row["status"] == "running" and not force:
        return "unchanged"
    now = utc_now()
    if force:
        get_conn().execute(
            """INSERT INTO transcripts(stem,status,error,created_utc,updated_utc)
               VALUES(?,?,?,?,?)
               ON CONFLICT(stem) DO UPDATE SET
                 status='pending', error='', updated_utc=excluded.updated_utc""",
            (stem, "pending", "", now, now),
        )
        return "pending"
    # running/done/skipped nie per Race überschreiben (multi_rx / Backfill vs. Worker)
    # skipped = bewusst kein Retry (VAD/kein Sprache); error darf erneut pending werden
    get_conn().execute(
        """INSERT INTO transcripts(stem,status,error,created_utc,updated_utc)
           VALUES(?,?,?,?,?)
           ON CONFLICT(stem) DO UPDATE SET
             status=CASE
               WHEN transcripts.status IN ('done','running','skipped') THEN transcripts.status
               ELSE 'pending'
             END,
             error=CASE
               WHEN transcripts.status IN ('done','running','skipped') THEN transcripts.error
               WHEN IFNULL(transcripts.error,'') LIKE 'Timeout%' THEN transcripts.error
               ELSE ''
             END,
             updated_utc=CASE
               WHEN transcripts.status IN ('done','running','skipped') THEN transcripts.updated_utc
               ELSE excluded.updated_utc
             END""",
        (stem, "pending", "", now, now),
    )
    return "pending"


def reset_stale_running_transcripts(max_age_s: float = 0) -> int:
    """
    Hängende 'running'-Jobs → pending.
    max_age_s=0: alle (Worker-Start). Sonst nur älter als max_age_s.
    """
    with tx() as c:
        if float(max_age_s or 0) <= 0:
            c.execute(
                "UPDATE transcripts SET status='pending', error='', updated_utc=? WHERE status='running'",
                (utc_now(),),
            )
        else:
            cutoff = _utc_ago(float(max_age_s))
            c.execute(
                "UPDATE transcripts SET status='pending', error='', updated_utc=? "
                "WHERE status='running' AND updated_utc < ?",
                (utc_now(), cutoff),
            )
        return int(c.execute("SELECT changes()").fetchone()[0])


def claim_next_transcript(
    *,
    for_vad_sweep: bool = False,
    max_duration_s: Optional[float] = None,
    leave_short_to_sorter: bool = False,
) -> Optional[str]:
    """Nächstes pending-Stem atomar auf running setzen (kurze Dateien zuerst)."""
    with tx() as c:
        args: list[Any] = []
        if for_vad_sweep:
            # Sortierer: nur kurze, noch nicht VAD-geprüfte Clips
            # (5-Min-Splits / lange QSOs bleiben außen vor → direkt Whisper)
            dur_sql = ""
            if max_duration_s is not None and float(max_duration_s) > 0:
                dur_sql = " AND COALESCE(r.duration_s, 0) > 0 AND r.duration_s < ?"
                args.append(float(max_duration_s))
            row = c.execute(
                f"""SELECT t.stem
                   FROM transcripts t
                   LEFT JOIN recordings r ON r.stem = t.stem
                   WHERE t.status='pending'
                     AND IFNULL(t.error,'') NOT LIKE 'vad:ok%'
                     {dur_sql}
                   ORDER BY
                     COALESCE(r.duration_s, 1e9) ASC,
                     t.updated_utc ASC
                   LIMIT 1""",
                tuple(args),
            ).fetchone()
        else:
            # Whisper: VAD-ok zuerst; kurze ungeprüfte dem Sorter lassen
            leave_sql = ""
            if leave_short_to_sorter and max_duration_s is not None and float(max_duration_s) > 0:
                leave_sql = (
                    " AND ("
                    "IFNULL(t.error,'') LIKE 'vad:ok%' "
                    "OR COALESCE(r.duration_s, 1e9) >= ? "
                    "OR COALESCE(r.duration_s, 0) <= 0"
                    ")"
                )
                args.append(float(max_duration_s))
            row = c.execute(
                f"""SELECT t.stem
                   FROM transcripts t
                   LEFT JOIN recordings r ON r.stem = t.stem
                   WHERE t.status='pending'
                     {leave_sql}
                   ORDER BY
                     CASE WHEN IFNULL(t.error,'') LIKE 'vad:ok%' THEN 0 ELSE 1 END,
                     CASE WHEN COALESCE(r.duration_s, 1e9) <= 60 THEN 0 ELSE 1 END,
                     COALESCE(r.duration_s, 1e9) ASC,
                     t.updated_utc ASC
                   LIMIT 1""",
                tuple(args),
            ).fetchone()
        if not row:
            return None
        stem = row["stem"]
        # Timeout-Zähler und vad:ok-Markierung erhalten (sonst Retry immer „(1)“)
        c.execute(
            "UPDATE transcripts SET status='running', updated_utc=?, "
            "error=CASE "
            "  WHEN IFNULL(error,'') LIKE 'Timeout%' THEN error "
            "  WHEN IFNULL(error,'') LIKE 'vad:ok%' THEN error "
            "  ELSE '' END "
            "WHERE stem=? AND status='pending'",
            (utc_now(), stem),
        )
        if c.execute("SELECT changes()").fetchone()[0] != 1:
            return None
        return stem


def release_transcript_vad_ok(stem: str) -> None:
    """Nach VAD-Precheck mit Sprache: pending + Markierung, kein erneuter Sweep."""
    stem = str(stem or "").strip()
    if not stem:
        return
    get_conn().execute(
        "UPDATE transcripts SET status='pending', error='vad:ok', updated_utc=? "
        "WHERE stem=? AND status='running'",
        (utc_now(), stem),
    )


def peek_pending_transcript_count() -> int:
    row = get_conn().execute(
        "SELECT COUNT(*) AS n FROM transcripts WHERE status='pending'"
    ).fetchone()
    return int(row["n"] if row else 0)


def list_pending_transcripts_oldest(limit: int = 200) -> list[dict[str, Any]]:
    """Offene Transkript-Jobs, älteste zuerst (für PC-GUI / Remote-API)."""
    lim = max(1, min(2000, int(limit or 200)))
    rows = get_conn().execute(
        """SELECT t.stem, t.status, t.error, t.created_utc, t.updated_utc,
                  r.relay, r.relay_name, r.day, r.duration_s, r.start_utc, r.mp3, r.rel_dir
           FROM transcripts t
           LEFT JOIN recordings r ON r.stem = t.stem
           WHERE t.status='pending'
           ORDER BY
             COALESCE(NULLIF(r.start_utc,''), t.created_utc) ASC,
             t.created_utc ASC
           LIMIT ?""",
        (lim,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "stem": str(row["stem"] or ""),
                "status": str(row["status"] or ""),
                "error": str(row["error"] or ""),
                "created_utc": str(row["created_utc"] or ""),
                "updated_utc": str(row["updated_utc"] or ""),
                "relay": str(row["relay"] or ""),
                "relay_name": str(row["relay_name"] or ""),
                "day": str(row["day"] or ""),
                "duration_s": float(row["duration_s"] or 0),
                "start_utc": str(row["start_utc"] or ""),
                "mp3": str(row["mp3"] or ""),
                "rel_dir": str(row["rel_dir"] or ""),
            }
        )
    return out


def claim_transcript_stem(stem: str) -> bool:
    """Einen konkreten pending-Job atomar auf running setzen."""
    stem = str(stem or "").strip()
    if not stem:
        return False
    with tx() as c:
        c.execute(
            "UPDATE transcripts SET status='running', updated_utc=?, "
            "error=CASE "
            "  WHEN IFNULL(error,'') LIKE 'Timeout%' THEN error "
            "  WHEN IFNULL(error,'') LIKE 'vad:ok%' THEN error "
            "  ELSE '' END "
            "WHERE stem=? AND status='pending'",
            (utc_now(), stem),
        )
        return int(c.execute("SELECT changes()").fetchone()[0]) == 1


def release_transcript_pending(stem: str, *, error: str = "") -> bool:
    """running → pending (z. B. Remote-Fail mit Retry)."""
    stem = str(stem or "").strip()
    if not stem:
        return False
    get_conn().execute(
        "UPDATE transcripts SET status='pending', error=?, updated_utc=? "
        "WHERE stem=? AND status='running'",
        ((error or "")[:500], utc_now(), stem),
    )
    return True


def rebuild_transcripts_fts(conn: Optional[sqlite3.Connection] = None) -> int:
    """
    transcripts_fts neu anlegen (remove_diacritics) und aus done-Transkripten füllen.
    Enthält Rohsegmente + Rufzeichen-/Relais-Appendix.
    """
    from callsign_search import search_appendix

    c = conn or get_conn()
    try:
        c.execute("DROP TABLE IF EXISTS transcripts_fts")
    except sqlite3.Error:
        pass
    c.execute(
        "CREATE VIRTUAL TABLE transcripts_fts USING fts5("
        "stem UNINDEXED, start_s UNINDEXED, end_s UNINDEXED, text, "
        f"tokenize='{_FTS_TOKENIZE}')"
    )
    rows = c.execute(
        """
        SELECT t.stem, t.text, r.relay, r.relay_name
        FROM transcripts t
        LEFT JOIN recordings r ON r.stem = t.stem
        WHERE t.status = 'done' AND IFNULL(t.text, '') != ''
        """
    ).fetchall()
    n = 0
    for r in rows:
        stem = str(r["stem"])
        segs = c.execute(
            "SELECT start_s, end_s, text FROM transcript_segments WHERE stem=? ORDER BY seg_idx",
            (stem,),
        ).fetchall()
        fts_rows: list[tuple] = []
        if segs:
            for seg in segs:
                t = str(seg["text"] or "").strip()
                if t:
                    fts_rows.append((stem, float(seg["start_s"] or 0), float(seg["end_s"] or 0), t))
        full = str(r["text"] or "").strip()
        if not segs and full:
            fts_rows.append((stem, 0.0, 0.0, full))
        app = search_appendix(
            full,
            relay_id=str(r["relay"] or ""),
            relay_name=str(r["relay_name"] or ""),
        )
        if app:
            fts_rows.append((stem, 0.0, 0.0, app))
        if fts_rows:
            c.executemany(
                "INSERT INTO transcripts_fts(stem,start_s,end_s,text) VALUES(?,?,?,?)",
                fts_rows,
            )
            n += 1
    return n


def save_transcript_result(
    stem: str,
    *,
    text: str,
    segments: list[dict[str, Any]],
    lang: str = "",
    model: str = "",
) -> None:
    """Ergebnis speichern + Segmente + FTS aktualisieren."""
    from callsign_search import search_appendix

    now = utc_now()
    rec = get_recording(stem)
    relay_id = str(rec["relay"] or "") if rec else ""
    relay_name = str(rec["relay_name"] or "") if rec else ""
    with tx() as c:
        c.execute(
            """INSERT INTO transcripts(stem,status,text,lang,model,error,created_utc,updated_utc)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(stem) DO UPDATE SET
                 status='done', text=excluded.text, lang=excluded.lang,
                 model=excluded.model, error='', updated_utc=excluded.updated_utc""",
            (stem, "done", text or "", lang or "", model or "", "", now, now),
        )
        c.execute("DELETE FROM transcript_segments WHERE stem=?", (stem,))
        try:
            c.execute("DELETE FROM transcripts_fts WHERE stem=?", (stem,))
        except sqlite3.Error:
            pass
        rows = []
        fts_rows = []
        for i, seg in enumerate(segments or []):
            t = str(seg.get("text") or "").strip()
            if not t:
                continue
            try:
                start_s = float(seg.get("start_s") if seg.get("start_s") is not None else seg.get("start") or 0)
            except (TypeError, ValueError):
                start_s = 0.0
            try:
                end_s = float(seg.get("end_s") if seg.get("end_s") is not None else seg.get("end") or start_s)
            except (TypeError, ValueError):
                end_s = start_s
            rows.append((stem, i, start_s, end_s, t))
            fts_rows.append((stem, start_s, end_s, t))
        full = (text or "").strip()
        app = search_appendix(full, relay_id=relay_id, relay_name=relay_name)
        if app:
            fts_rows.append((stem, 0.0, 0.0, app))
        elif full and not rows:
            fts_rows.append((stem, 0.0, 0.0, full))
        if rows:
            c.executemany(
                "INSERT INTO transcript_segments(stem,seg_idx,start_s,end_s,text) VALUES(?,?,?,?,?)",
                rows,
            )
        if fts_rows:
            try:
                c.executemany(
                    "INSERT INTO transcripts_fts(stem,start_s,end_s,text) VALUES(?,?,?,?)",
                    fts_rows,
                )
            except sqlite3.Error:
                pass


def mark_transcript_error(stem: str, error: str) -> None:
    get_conn().execute(
        "UPDATE transcripts SET status='error', error=?, updated_utc=? WHERE stem=?",
        ((error or "")[:500], utc_now(), stem),
    )


def requeue_transcript_job(stem: str) -> bool:
    """Manuell erneut einreihen (error/skipped/done → pending, Zähler zurück)."""
    stem = str(stem or "").strip()
    if not stem:
        return False
    enqueue_transcript(stem, force=True)
    return True


def count_transcripts_by_status() -> dict[str, int]:
    """status → Anzahl."""
    rows = get_conn().execute(
        "SELECT status, COUNT(*) AS n FROM transcripts GROUP BY status"
    ).fetchall()
    out: dict[str, int] = {}
    for r in rows:
        out[str(r["status"] or "")] = int(r["n"] or 0)
    return out


def requeue_all_transcripts(
    *,
    statuses: tuple[str, ...] = ("done", "error", "skipped", "running"),
    day_from: str = "",
    day_to: str = "",
    relay_allowed: Optional[Any] = None,
    include_empty: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Beta/Bulk: Jobs im Zeitraum (recordings.day, UTC-Tag YYYY-MM-DD) → pending.

    - relay_allowed(relay_id) -> bool: nur Relais mit Transkript-Haken (inkl. -in Eingabe)
    - include_empty=False: leere Ergebnisse (model empty:…, z. B. Relais aus / kein Sprache) bleiben
    - dry_run: nur zählen
    Returns {matched, skipped_relay, skipped_empty, requeued}.
    """
    wanted = tuple(s for s in statuses if s)
    out = {"matched": 0, "skipped_relay": 0, "skipped_empty": 0, "requeued": 0}
    if not wanted:
        return out
    placeholders = ",".join("?" for _ in wanted)
    args: list[Any] = list(wanted)
    day_sql = ""
    if day_from:
        day_sql += " AND r.day >= ?"
        args.append(day_from)
    if day_to:
        day_sql += " AND r.day <= ?"
        args.append(day_to)
    rows = get_conn().execute(
        f"""SELECT t.stem, t.model, r.relay
            FROM transcripts t
            JOIN recordings r ON r.stem = t.stem
            WHERE t.status IN ({placeholders}){day_sql}""",
        tuple(args),
    ).fetchall()
    stems: list[str] = []
    for row in rows:
        model = str(row["model"] or "")
        if not include_empty and model.startswith("empty:"):
            out["skipped_empty"] += 1
            continue
        relay = str(row["relay"] or "")
        if relay_allowed is not None and not relay_allowed(relay):
            out["skipped_relay"] += 1
            continue
        stems.append(str(row["stem"]))
    out["matched"] = len(stems)
    if dry_run or not stems:
        return out
    now = utc_now()
    conn = get_conn()
    n = 0
    for i in range(0, len(stems), 400):
        chunk = stems[i : i + 400]
        ph = ",".join("?" for _ in chunk)
        cur = conn.execute(
            f"""UPDATE transcripts
                SET status='pending', error='', updated_utc=?
                WHERE stem IN ({ph})""",
            (now, *chunk),
        )
        n += int(cur.rowcount or 0)
    out["requeued"] = n
    return out


def discard_transcript_job(stem: str, reason: str = "manuell verworfen") -> bool:
    """Als fertig ohne Text markieren – kein Retry/Backfill."""
    stem = str(stem or "").strip()
    if not stem:
        return False
    save_transcript_result(
        stem,
        text="",
        segments=[],
        lang="",
        model=f"empty:{(reason or 'manuell verworfen')[:40]}",
    )
    return True


def list_transcript_problem_stems(*, limit: int = 50) -> list[str]:
    """Stems mit status error oder skipped (für Bulk-Aktionen)."""
    lim = max(1, min(500, int(limit or 50)))
    rows = get_conn().execute(
        "SELECT stem FROM transcripts WHERE status IN ('error','skipped') "
        "ORDER BY updated_utc DESC LIMIT ?",
        (lim,),
    ).fetchall()
    return [str(r["stem"]) for r in rows if r["stem"]]


def mark_transcript_skipped(stem: str, reason: str) -> None:
    """Als übersprungen markieren (kein Retry/Backfill-Zwang)."""
    get_conn().execute(
        "UPDATE transcripts SET status='skipped', error=?, text='', updated_utc=? WHERE stem=?",
        ((reason or "übersprungen")[:500], utc_now(), stem),
    )


def mark_transcript_timeout(stem: str) -> str:
    """
    Timeout zählen. Versuch 1–2 → sofort wieder pending (Retry, Zähler in error).
    Nach 3 Timeouts → skipped (kein Backfill-Retry).
    Rückgabe: 'pending' | 'skipped'
    """
    stem = str(stem or "").strip()
    if not stem:
        return "pending"
    row = get_conn().execute(
        "SELECT error FROM transcripts WHERE stem=?", (stem,)
    ).fetchone()
    prev = str((row["error"] if row else "") or "")
    n = 1
    if "Timeout" in prev:
        import re

        m = re.search(r"Timeout\s*\((\d+)\)", prev)
        n = int(m.group(1)) + 1 if m else 2
    if n >= 3:
        get_conn().execute(
            "UPDATE transcripts SET status='skipped', error=?, updated_utc=? WHERE stem=?",
            (f"Timeout ({n}×) – dauerhaft übersprungen", utc_now(), stem),
        )
        return "skipped"
    # Sofort erneut einreihen – nicht als „Fehler“ liegen lassen bis zum nächsten Backfill
    get_conn().execute(
        "UPDATE transcripts SET status='pending', error=?, updated_utc=? WHERE stem=?",
        (f"Timeout ({n})", utc_now(), stem),
    )
    return "pending"


def get_transcript(stem: str) -> Optional[sqlite3.Row]:
    return get_conn().execute("SELECT * FROM transcripts WHERE stem=?", (stem,)).fetchone()


def list_transcript_segments(stem: str) -> list[sqlite3.Row]:
    return list(
        get_conn().execute(
            "SELECT seg_idx,start_s,end_s,text FROM transcript_segments "
            "WHERE stem=? ORDER BY seg_idx",
            (stem,),
        )
    )


def transcript_counts() -> dict[str, int]:
    rows = get_conn().execute(
        "SELECT status, COUNT(*) AS n FROM transcripts GROUP BY status"
    ).fetchall()
    out = {"pending": 0, "running": 0, "done": 0, "error": 0, "skipped": 0}
    for r in rows:
        out[str(r["status"])] = int(r["n"])
    return out


def backfill_transcripts(
    *,
    batch_size: int = 30,
    min_duration_s: float = 2.5,
    order: str = "newest",
    force: bool = False,
    allow_relay=None,
    include_archive: bool = False,
) -> dict[str, int]:
    """
    Alte Aufnahmen ohne Transkript einreihen.
    allow_relay: optional callable(relay_id) → bool
    include_archive: auch local_present=0 (NAS/USB) – für Remote-Modus
    Returns: {queued, skipped, already_done, scanned}
    """
    batch_size = max(1, min(500, int(batch_size)))
    order_sql = "DESC" if str(order).lower() != "oldest" else "ASC"
    # Mehr Zeilen lesen, falls Relais-Filter viele überspringt
    fetch_n = batch_size * 3 if allow_relay else batch_size
    local_clause = "1=1" if include_archive else "r.local_present=1"
    sql = (
        "SELECT r.stem, r.duration_s, r.relay FROM recordings r "
        "LEFT JOIN transcripts t ON t.stem=r.stem "
        f"WHERE {local_clause} "
    )
    if not force:
        # Nur echte Fehler erneut versuchen – VAD-/bewusst skipped nicht recyclen
        sql += (
            "AND (t.stem IS NULL OR t.status IN ('error','')) "
            "AND IFNULL(t.error,'') NOT LIKE '%dauerhaft übersprungen%' "
        )
    sql += f"ORDER BY r.start_utc {order_sql} LIMIT ?"
    rows = get_conn().execute(sql, (fetch_n,)).fetchall()
    queued = skipped = already = 0
    scanned = 0
    for r in rows:
        if queued + skipped + already >= batch_size:
            break
        scanned += 1
        relay = str(r["relay"] or "")
        if allow_relay is not None and not allow_relay(relay):
            enqueue_transcript(
                r["stem"],
                duration_s=float(r["duration_s"] or 0),
                min_duration_s=min_duration_s,
                force=False,
                skip_reason="Relais: Transkript aus",
            )
            skipped += 1
            continue
        st = enqueue_transcript(
            r["stem"],
            duration_s=float(r["duration_s"] or 0),
            min_duration_s=min_duration_s,
            force=force,
        )
        if st == "pending":
            queued += 1
        elif st == "done":
            already += 1
        else:
            skipped += 1
    return {
        "queued": queued,
        "skipped": skipped,
        "already_done": already,
        "scanned": scanned,
    }


# ------------------------------------------------------------------ Zustellung

def mark(
    stem: str,
    target: str,
    status: str,
    *,
    error: str = "",
    bump: bool = False,
    verified: bool = False,
) -> None:
    now = utc_now()
    c = get_conn()
    c.execute(
        "INSERT OR IGNORE INTO deliveries(stem,target,status,updated_utc) VALUES(?,?,?,?)",
        (stem, target, "pending", now),
    )
    c.execute(
        """UPDATE deliveries SET status=?, last_error=?, updated_utc=?,
               attempts=attempts+?, verified_utc=CASE WHEN ? THEN ? ELSE verified_utc END
           WHERE stem=? AND target=?""",
        (status, error[:500] if error else "", now, 1 if bump else 0, 1 if verified else 0, now, stem, target),
    )


def sync_enabled_targets(enabled: list[str]) -> bool:
    """
    Aktive Ziele mit der DB abgleichen (nur bei Änderung, ein SQL-Statement je Ziel).
    Aktiviert: disabled → pending (nur lokal vorhandene Aufnahmen).
    Deaktiviert: offene (pending/error) → disabled; completed bleibt erhalten.
    """
    key = ",".join(sorted(enabled))
    if kv_get("enabled_targets") == key:
        return False
    with tx() as c:
        for t in TARGETS:
            if t in enabled:
                c.execute(
                    """UPDATE deliveries SET status='pending', updated_utc=?
                       WHERE target=? AND status='disabled'
                         AND stem IN (SELECT stem FROM recordings WHERE local_present=1)""",
                    (utc_now(), t),
                )
            else:
                c.execute(
                    """UPDATE deliveries SET status='disabled', last_error=''
                       WHERE target=? AND status IN ('pending','error','')""",
                    (t,),
                )
                # Deaktiviertes Ziel: Index-Merkliste verwerfen, bei Aktivierung Voll-Abgleich
                c.execute("DELETE FROM index_dirty WHERE target=?", (t,))
                c.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (f"index_full:{t}", "true"))
        c.execute("INSERT OR REPLACE INTO kv(k,v) VALUES('enabled_targets',?)", (json.dumps(key),))
    return True


def has_flat_rows() -> bool:
    """Gibt es noch Aufnahmen im alten flachen Layout (rel_dir='')?"""
    return (
        get_conn().execute("SELECT 1 FROM recordings WHERE rel_dir='' AND local_present=1 LIMIT 1").fetchone()
        is not None
    )


def _source_ready_sql(target: str) -> str:
    """
    Quelle für Zustellung: lokal ODER (bei FTP) schon auf USB/NAS.
    Remote-Transkript leert die Ramdisk früh – FTP muss vom Archiv lesen können.
    """
    if target == "ftp":
        return (
            "(r.local_present=1 OR EXISTS ("
            "SELECT 1 FROM deliveries x WHERE x.stem=d.stem "
            "AND x.target IN ('usb','nas') AND x.status='completed'"
            "))"
        )
    return "r.local_present=1"


def pending_rows(
    target: str,
    *,
    enabled: list[str],
    limit: int = 50,
    honor_backoff: bool = True,
) -> list[sqlite3.Row]:
    """Offene Zustellungen eines Ziels, neueste zuerst."""
    src = _source_ready_sql(target)
    sql = (
        "SELECT r.* FROM deliveries d JOIN recordings r ON r.stem=d.stem "
        f"WHERE d.target=? AND d.status IN ('pending','error','') AND {src}"
    )
    params: list[Any] = [target]
    if honor_backoff:
        sql += " AND (d.status!='error' OR d.updated_utc<=?)"
        params.append(_utc_ago(ERROR_RETRY_S))
    if target == "ftp" and "usb" in enabled:
        # lokal zuerst: FTP wartet auf USB (NAS blockiert nicht, defektes USB auch nicht)
        sql += (
            " AND NOT EXISTS (SELECT 1 FROM deliveries u WHERE u.stem=d.stem "
            "AND u.target='usb' AND u.status IN ('pending',''))"
        )
    sql += " ORDER BY r.start_utc DESC LIMIT ?"
    params.append(int(limit))
    return get_conn().execute(sql, params).fetchall()


def pending_count(target: str) -> int:
    src = _source_ready_sql(target)
    row = get_conn().execute(
        f"""SELECT COUNT(*) FROM deliveries d JOIN recordings r ON r.stem=d.stem
           WHERE d.target=? AND d.status IN ('pending','error','') AND {src}""",
        (target,),
    ).fetchone()
    return int(row[0])


def any_open(targets: Iterable[str]) -> bool:
    ts = list(targets)
    if not ts:
        return False
    # FTP darf Archiv-Quellen zählen; reine FS-Ziele weiter nur lokal
    if len(ts) == 1 and ts[0] == "ftp":
        src = _source_ready_sql("ftp")
        row = get_conn().execute(
            f"""SELECT 1 FROM deliveries d JOIN recordings r ON r.stem=d.stem
                WHERE d.target='ftp' AND d.status IN ('pending','error','')
                  AND {src} LIMIT 1"""
        ).fetchone()
        return row is not None
    q = ",".join("?" for _ in ts)
    row = get_conn().execute(
        f"""SELECT 1 FROM deliveries d JOIN recordings r ON r.stem=d.stem
            WHERE d.target IN ({q}) AND d.status IN ('pending','error','')
              AND r.local_present=1 LIMIT 1""",
        ts,
    ).fetchone()
    return row is not None


def open_count(targets: Iterable[str]) -> int:
    ts = list(targets)
    if not ts:
        return 0
    if len(ts) == 1 and ts[0] == "ftp":
        src = _source_ready_sql("ftp")
        row = get_conn().execute(
            f"""SELECT COUNT(DISTINCT d.stem) FROM deliveries d JOIN recordings r ON r.stem=d.stem
                WHERE d.target='ftp' AND d.status IN ('pending','error','') AND {src}"""
        ).fetchone()
        return int(row[0])
    q = ",".join("?" for _ in ts)
    row = get_conn().execute(
        f"""SELECT COUNT(DISTINCT d.stem) FROM deliveries d JOIN recordings r ON r.stem=d.stem
            WHERE d.target IN ({q}) AND d.status IN ('pending','error','')
              AND r.local_present=1""",
        ts,
    ).fetchone()
    return int(row[0])


def queue_counts() -> dict[str, dict[str, int]]:
    """
    Status-Zähler je Ziel. Offene Zustellungen ohne lokale Datei zählen nicht:
    der Upload überspringt sie (count_pending), sonst bliebe die Anzeige ewig stehen.
    """
    out: dict[str, dict[str, int]] = {
        t: {"pending": 0, "error": 0, "completed": 0, "disabled": 0} for t in TARGETS
    }
    for row in get_conn().execute(
        """SELECT d.target, d.status, COUNT(*) FROM deliveries d
           LEFT JOIN recordings r ON r.stem=d.stem
           WHERE NOT (d.status IN ('pending','error','') AND COALESCE(r.local_present,0)=0)
           GROUP BY d.target, d.status"""
    ):
        t, st, n = row[0], row[1] or "pending", int(row[2])
        if t not in out:
            continue
        if st not in out[t]:
            st = "pending"
        out[t][st] += n
    return out


def last_errors(limit: int = 5) -> list[tuple[str, str]]:
    rows = get_conn().execute(
        "SELECT target,last_error FROM deliveries WHERE status='error' AND last_error!='' "
        "ORDER BY updated_utc DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def requeue_ftp_window(cutoff_day: str) -> int:
    """FTP für lokal vorhandene Aufnahmen im remote_days-Fenster wieder auf pending."""
    cur = get_conn().execute(
        """UPDATE deliveries SET status='pending', last_error='', verified_utc='', updated_utc=?
           WHERE target='ftp' AND status IN ('completed','disabled','error')
             AND stem IN (SELECT stem FROM recordings WHERE local_present=1 AND day>=?)""",
        (utc_now(), cutoff_day),
    )
    return int(cur.rowcount)


def reverify_rows(*, older_than_s: float, limit: int) -> list[sqlite3.Row]:
    """FTP-completed ohne frische Verifikation (für den rotierenden Remote-Abgleich)."""
    return get_conn().execute(
        """SELECT r.*, d.verified_utc AS verified_utc, d.updated_utc AS del_updated
           FROM deliveries d JOIN recordings r ON r.stem=d.stem
           WHERE d.target='ftp' AND d.status='completed' AND r.local_present=1
             AND (d.verified_utc='' OR d.verified_utc<=?) AND d.updated_utc<=?
           ORDER BY d.verified_utc ASC, r.start_utc ASC LIMIT ?""",
        (_utc_ago(older_than_s), _utc_ago(900), int(limit)),
    ).fetchall()


def touch_verified(stems: list[str]) -> None:
    if not stems:
        return
    now = utc_now()
    with tx() as c:
        c.executemany(
            "UPDATE deliveries SET verified_utc=? WHERE stem=? AND target='ftp'",
            [(now, s) for s in stems],
        )


# ------------------------------------------------------------------ Aufräumen

def required_targets(enabled: list[str], ignore_nas_if_ftp_ok: bool) -> list[str]:
    req = list(enabled)
    if ignore_nas_if_ftp_ok and "ftp" in enabled and "nas" in req:
        req.remove("nas")
    return req


def _done_clause(req: list[str]) -> tuple[str, list[Any]]:
    if not req:
        return "1=1", []
    q = ",".join("?" for _ in req)
    return (
        f"(SELECT COUNT(*) FROM deliveries d WHERE d.stem=r.stem AND d.target IN ({q}) "
        f"AND d.status='completed')=?",
        [*req, len(req)],
    )


def local_cleanup_rows(
    local_cutoff_day: str,
    req: list[str],
    limit: int = 2000,
    *,
    hold_transcript_open: bool = False,
) -> list[sqlite3.Row]:
    """Lokal vorhandene Aufnahmen älter als local_days, alle Pflichtziele fertig.

    hold_transcript_open: bei lokalem Whisper pending/running nicht von der Ramdisk
    nehmen (Remote-Modus: False → wie ohne Transkript).
    """
    clause, params = _done_clause(req)
    hold_sql = ""
    if hold_transcript_open:
        hold_sql = (
            " AND NOT EXISTS ("
            "SELECT 1 FROM transcripts t WHERE t.stem=r.stem "
            "AND t.status IN ('pending','running')"
            ")"
        )
    return get_conn().execute(
        f"SELECT r.* FROM recordings r WHERE r.local_present=1 AND r.day<? AND {clause}"
        f"{hold_sql} LIMIT ?",
        [local_cutoff_day, *params, int(limit)],
    ).fetchall()


def stem_required_targets_done(stem: str, req: list[str]) -> bool:
    """True wenn alle Pflichtziele für stem auf completed stehen."""
    if not req:
        return True
    stem = str(stem or "").strip()
    if not stem:
        return False
    q = ",".join("?" for _ in req)
    row = get_conn().execute(
        f"SELECT COUNT(*) AS n FROM deliveries WHERE stem=? AND target IN ({q}) "
        f"AND status='completed'",
        (stem, *req),
    ).fetchone()
    return int(row["n"] if row else 0) >= len(req)


def expired_rows(remote_cutoff_day: str, req: list[str], limit: int = 2000) -> list[sqlite3.Row]:
    """Aufnahmen älter als remote_days, alle Pflichtziele fertig (Meta + Zeile löschen)."""
    clause, params = _done_clause(req)
    return get_conn().execute(
        f"SELECT r.* FROM recordings r WHERE r.day<? AND {clause} LIMIT ?",
        [remote_cutoff_day, *params, int(limit)],
    ).fetchall()


# ------------------------------------------------------------------ Statistik

def recording_stats(today: str) -> dict[str, Any]:
    """Gesamtzahlen fürs Dashboard: Katalog + Archiv (USB/NAS), nicht nur tmpfs/local_present."""
    c = get_conn()
    # Gesamtkatalog (auch nach Ablage auf USB/NAS, local_present=0)
    total = int(c.execute("SELECT COUNT(*) FROM recordings").fetchone()[0])
    today_n = int(
        c.execute("SELECT COUNT(*) FROM recordings WHERE day=?", (today,)).fetchone()[0]
    )
    # Ältere Bestände können nur in archive_files stehen – dann das Maximum nehmen
    try:
        arch_total = int(c.execute("SELECT COUNT(DISTINCT name) FROM archive_files").fetchone()[0])
        if arch_total > total:
            total = arch_total
        arch_today = int(
            c.execute(
                "SELECT COUNT(DISTINCT name) FROM archive_files WHERE day=?", (today,)
            ).fetchone()[0]
        )
        if arch_today > today_n:
            today_n = arch_today
    except Exception:
        pass
    last = c.execute(
        "SELECT mp3,start_utc FROM recordings ORDER BY start_utc DESC LIMIT 1"
    ).fetchone()
    return {
        "total": total,
        "today": today_n,
        "last_name": last["mp3"] if last else "",
        "last_utc": last["start_utc"] if last else "",
    }


def recordings_count() -> int:
    return int(get_conn().execute("SELECT COUNT(*) FROM recordings").fetchone()[0])


# ------------------------------------------------------------------ Index-Dirty

def mark_index_dirty(rel: str, targets: Iterable[str] = TARGETS) -> None:
    rel = rel.replace("\\", "/").lstrip("/")
    if not rel:
        return
    get_conn().executemany(
        "INSERT OR IGNORE INTO index_dirty(target,rel) VALUES(?,?)",
        [(t, rel) for t in targets],
    )


def take_index_dirty(target: str, limit: int = 5000) -> list[str]:
    rows = get_conn().execute(
        "SELECT rel FROM index_dirty WHERE target=? LIMIT ?", (target, int(limit))
    ).fetchall()
    return [r[0] for r in rows]


def clear_index_dirty(target: str, rels: Iterable[str]) -> None:
    rels = list(rels)
    if not rels:
        return
    with tx() as c:
        c.executemany("DELETE FROM index_dirty WHERE target=? AND rel=?", [(target, r) for r in rels])


def has_index_dirty(target: str) -> bool:
    return (
        get_conn().execute("SELECT 1 FROM index_dirty WHERE target=? LIMIT 1", (target,)).fetchone()
        is not None
    )


def request_full_index_sync(targets: Iterable[str] = TARGETS) -> None:
    for t in targets:
        kv_set(f"index_full:{t}", True)


def full_index_requested(target: str) -> bool:
    return bool(kv_get(f"index_full:{target}", False))


def clear_full_index_request(target: str) -> None:
    kv_del(f"index_full:{target}")


# ------------------------------------------------------------------ Archiv (USB/NAS)

def archive_replace(root: str, rows: list[tuple[str, str, str, int]]) -> None:
    """Komplett-Einlesen eines Datenträgers: rows = (relay, day, name, size)."""
    with tx() as c:
        c.execute("DELETE FROM archive_files WHERE root=?", (root,))
        c.executemany(
            "INSERT OR REPLACE INTO archive_files(root,relay,day,name,size) VALUES(?,?,?,?,?)",
            [(root, *r) for r in rows],
        )
    kv_set(f"archive_scanned:{root}", utc_now())


def archive_add(root: str, relay: str, day: str, name: str, size: int = 0) -> None:
    if not name.endswith(".mp3"):
        return
    get_conn().execute(
        "INSERT OR REPLACE INTO archive_files(root,relay,day,name,size) VALUES(?,?,?,?,?)",
        (root, relay, day, name, int(size)),
    )


def archive_remove_day(root: str, relay: str, day: str) -> None:
    get_conn().execute("DELETE FROM archive_files WHERE root=? AND relay=? AND day=?", (root, relay, day))


def archive_count(root: str) -> int:
    return int(get_conn().execute("SELECT COUNT(*) FROM archive_files WHERE root=?", (root,)).fetchone()[0])


def archive_scanned(root: str) -> bool:
    return bool(kv_get(f"archive_scanned:{root}"))


def archive_missing(src_root: str, dst_root: str, limit: int = 0) -> int:
    """Anzahl MP3s, die in src, aber nicht in dst liegen."""
    row = get_conn().execute(
        """SELECT COUNT(*) FROM archive_files s WHERE s.root=? AND NOT EXISTS (
             SELECT 1 FROM archive_files d WHERE d.root=? AND d.relay=s.relay
               AND d.day=s.day AND d.name=s.name)""",
        (src_root, dst_root),
    ).fetchone()
    return int(row[0])


def archive_days(root: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in get_conn().execute(
        "SELECT DISTINCT relay,day FROM archive_files WHERE root=? ORDER BY relay,day", (root,)
    ):
        out.setdefault(row[0], []).append(row[1])
    return out


def archive_day_files(root: str, relay: str, day: str) -> list[str]:
    return [
        r[0]
        for r in get_conn().execute(
            "SELECT name FROM archive_files WHERE root=? AND relay=? AND day=? ORDER BY name",
            (root, relay, day),
        )
    ]


# ------------------------------------------------------------------ Config-Verlauf

CONFIG_HISTORY_KEEP = 200


def config_history_add(text: str, source: str = "save") -> bool:
    """
    config.json-Stand im Verlauf ablegen (nur bei Änderung). Der Verlauf liegt in der
    Datenbank und damit in jedem Snapshot/Spiegel. config.json enthält keine Passwörter
    (ftp.json/nas.json/auth.json bleiben eigene Dateien).
    """
    import hashlib

    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    c = get_conn()
    last = c.execute("SELECT sha FROM config_history ORDER BY id DESC LIMIT 1").fetchone()
    if last is not None and last[0] == sha:
        return False
    with tx() as t:
        t.execute(
            "INSERT INTO config_history(ts,source,sha,content) VALUES(?,?,?,?)",
            (utc_now(), source, sha, text),
        )
        t.execute(
            "DELETE FROM config_history WHERE id NOT IN "
            "(SELECT id FROM config_history ORDER BY id DESC LIMIT ?)",
            (CONFIG_HISTORY_KEEP,),
        )
    return True


def config_history_list(limit: int = 30) -> list[dict[str, Any]]:
    rows = get_conn().execute(
        "SELECT id,ts,source,sha,LENGTH(content) AS size FROM config_history ORDER BY id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def config_history_get(entry_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    """Eintrag nach id, ohne id den neuesten."""
    c = get_conn()
    if entry_id is None:
        row = c.execute("SELECT * FROM config_history ORDER BY id DESC LIMIT 1").fetchone()
    else:
        row = c.execute("SELECT * FROM config_history WHERE id=?", (int(entry_id),)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------------ Login-Events (Online-Player)

def login_events_insert_many(rows: Iterable[dict[str, Any]]) -> int:
    """Events einfügen; Dedup über remote_name. Rückgabe: neu eingefügt."""
    c = get_conn()
    n = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts = str(row.get("ts") or utc_now())[:32]
        username = str(row.get("username") or "")[:64]
        ip = str(row.get("ip") or "")[:64]
        ua = str(row.get("ua") or "")[:300]
        reason = str(row.get("reason") or "")[:64]
        source = str(row.get("source") or "online")[:32]
        remote_name = str(row.get("remote_name") or "")[:128]
        ok_i = 1 if row.get("ok") else 0
        try:
            cur = c.execute(
                "INSERT OR IGNORE INTO login_events(ts,ok,username,ip,ua,reason,source,remote_name) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (ts, ok_i, username, ip, ua, reason, source, remote_name),
            )
            if cur.rowcount:
                n += 1
        except sqlite3.Error:
            continue
    return n


def login_events_recent(limit: int = 100) -> list[dict[str, Any]]:
    lim = max(1, min(500, int(limit)))
    rows = get_conn().execute(
        "SELECT id,ts,ok,username,ip,ua,reason,source FROM login_events "
        "ORDER BY ts DESC, id DESC LIMIT ?",
        (lim,),
    ).fetchall()
    return [dict(r) for r in rows]


def login_events_all_iter(batch: int = 500) -> Iterator[dict[str, Any]]:
    """Alle Events älteste zuerst (für CSV-Export)."""
    c = get_conn()
    last_id = 0
    while True:
        rows = c.execute(
            "SELECT id,ts,ok,username,ip,ua,reason,source FROM login_events "
            "WHERE id>? ORDER BY id ASC LIMIT ?",
            (last_id, int(batch)),
        ).fetchall()
        if not rows:
            break
        for r in rows:
            d = dict(r)
            last_id = int(d["id"])
            yield d


def login_events_count() -> int:
    row = get_conn().execute("SELECT COUNT(*) AS n FROM login_events").fetchone()
    return int(row["n"]) if row else 0


# ------------------------------------------------------------------ Diagnose

def integrity_ok(quick: bool = True) -> tuple[bool, str]:
    try:
        row = get_conn().execute("PRAGMA quick_check" if quick else "PRAGMA integrity_check").fetchone()
        msg = str(row[0])[:200] if row else "?"
        return msg == "ok", msg
    except sqlite3.Error as exc:
        return False, str(exc)


def db_size_bytes() -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += os.stat(str(DB_PATH) + suffix).st_size
        except OSError:
            pass
    return total
