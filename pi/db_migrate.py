#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Migration und Neuaufbau des SQLite-Katalogs.

  migrate_if_needed(cfg)  – einmalig: flache Aufnahmen + upload_state.json importieren
  move_flat_batch(...)    – Altbestand in Unterordner relay/tag einsortieren (Hintergrund)
  rescan_recent(...)      – Sicherheitsnetz: heute/gestern auf unregistrierte Aufnahmen prüfen
  rebuild_from_files(...) – Datenbank komplett aus den Dateien neu aufbauen
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import db
from runtime_home import HOME

LOG = None


def _log(msg: str) -> None:
    try:
        from app_log import get_logger

        global LOG
        if LOG is None:
            LOG = get_logger("DB")
        LOG.info("%s", msg)
    except Exception:  # noqa: BLE001
        print(msg)


def _read_meta(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict) or not meta.get("start_utc"):
        return None
    return meta


def iter_meta_files(rec_root: Path) -> Iterator[tuple[str, str]]:
    """(rel_dir, dateiname) aller Sidecar-JSONs: flach und in relay/tag-Ordnern."""
    root = str(rec_root)
    try:
        top = list(os.scandir(root))
    except OSError:
        return
    for e in top:
        if e.is_file() and e.name.endswith(".json") and ".waveform." not in e.name:
            yield "", e.name
    for rel in top:
        if not rel.is_dir() or rel.name in ("bad",) or rel.name.startswith("."):
            continue
        try:
            days = list(os.scandir(rel.path))
        except OSError:
            continue
        for d in days:
            if not d.is_dir():
                continue
            try:
                files = list(os.scandir(d.path))
            except OSError:
                continue
            for f in files:
                if f.is_file() and f.name.endswith(".json") and ".waveform." not in f.name:
                    yield f"{rel.name}/{d.name}", f.name


def import_files(
    rec_root: Path,
    *,
    enabled: Optional[list[str]] = None,
    skip_known: bool = True,
    progress: Optional[Callable[[int], None]] = None,
    new_deliveries: bool = True,
) -> int:
    """Aufnahmen aus dem Dateisystem in den Katalog eintragen."""
    conn = db.get_conn()
    known: set[str] = set()
    if skip_known:
        known = {r[0] for r in conn.execute("SELECT stem FROM recordings")}
    en = enabled if enabled is not None else db._enabled_now()
    n = 0
    batch = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        for rel_dir, name in iter_meta_files(rec_root):
            stem = name[:-5]
            if stem in known:
                continue
            d = rec_root / rel_dir if rel_dir else rec_root
            meta = _read_meta(str(d / name))
            if meta is None:
                continue
            mp3 = meta.get("filename") or f"{stem}.mp3"
            try:
                size = (d / mp3).stat().st_size
                present = True
            except OSError:
                size, present = 0, False
            db.register_recording(
                meta,
                meta_name=name,
                rel_dir=rel_dir,
                size=size,
                local_present=present,
                enabled=en,
                conn=conn,
                new_deliveries=new_deliveries,
            )
            n += 1
            batch += 1
            if batch >= 500:
                conn.execute("COMMIT")
                if progress:
                    progress(n)
                time.sleep(0.02)  # SD/CPU schonen
                conn.execute("BEGIN IMMEDIATE")
                batch = 0
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    if progress:
        progress(n)
    return n


def import_state_json(path: Path) -> dict[str, int]:
    """Altes upload_state.json in kv/sigs/deliveries übernehmen."""
    from storage_targets import TARGETS, migrate_recording_entry

    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(st, dict):
        return {}
    counts = {"kv": 0, "sigs": 0, "deliveries": 0}
    en = db._enabled_now()
    for scope in ("index", "site", "index_sig", "site_sig"):
        m = st.get(scope)
        if isinstance(m, dict) and m:
            db.SigMap(scope).replace_all({str(k): str(v) for k, v in m.items()})
            counts["sigs"] += len(m)
    for k, v in st.items():
        if k in ("recordings", "index", "site", "index_sig", "site_sig"):
            continue
        db.kv_set(k, v)
        counts["kv"] += 1
    recs = st.get("recordings")
    if isinstance(recs, dict):
        conn = db.get_conn()
        known = {r[0] for r in conn.execute("SELECT stem FROM recordings")}
        rows: list[tuple] = []
        for stem, entry in recs.items():
            if stem not in known:
                continue
            e = migrate_recording_entry(entry)
            for t in TARGETS:
                cur = (e.get("targets") or {}).get(t) or {}
                status = str(cur.get("status") or "pending")
                if t in en and status == "disabled":
                    status = "pending"
                elif t not in en and status in ("pending", "error", ""):
                    status = "disabled"
                rows.append(
                    (
                        stem, t, status, int(cur.get("attempts") or 0),
                        str(cur.get("last_error") or "")[:500],
                        str(cur.get("updated_utc") or ""),
                        "",
                    )
                )
        with db.tx() as c:
            c.executemany(
                """INSERT OR REPLACE INTO deliveries
                   (stem,target,status,attempts,last_error,updated_utc,verified_utc)
                   VALUES(?,?,?,?,?,?,?)""",
                rows,
            )
        counts["deliveries"] = len(rows)
    return counts


def _state_json_path() -> Path:
    return HOME / "upload_state.json"


def migrate_if_needed(cfg: Any = None, *, force: bool = False) -> bool:
    """
    Einmal-Migration (prozessübergreifend per Dateisperre).
    Rückgabe True, wenn jetzt migriert wurde.
    """
    if not force and db.kv_get("legacy_import_done"):
        return False
    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    lock_fh = open(db.DB_DIR / ".migrate.lock", "a+")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        if not force and db.kv_get("legacy_import_done"):
            return False
        if cfg is None:
            from config_loader import load_config

            cfg = load_config()
        rec_root = Path(cfg.recordings_dir)
        _log("Migration: Aufnahmen aus dem Dateisystem einlesen …")
        t0 = time.time()
        db.kv_set("migration_state", {"phase": "files", "n": 0, "started": db.utc_now()})

        def prog(n: int) -> None:
            db.kv_set("migration_state", {"phase": "files", "n": n, "started": db.utc_now()})

        n = import_files(rec_root, progress=prog)
        _log(f"Migration: {n} Aufnahmen eingetragen ({time.time() - t0:.1f}s)")
        sp = _state_json_path()
        if sp.is_file():
            db.kv_set("migration_state", {"phase": "state", "n": n, "started": db.utc_now()})
            counts = import_state_json(sp)
            _log(f"Migration: upload_state.json übernommen {counts}")
            try:
                backup = sp.with_name("upload_state.json.migrated")
                if backup.exists():
                    backup.unlink()
                sp.replace(backup)
            except OSError as exc:
                _log(f"Migration: upload_state.json nicht umbenannt: {exc}")
        db.kv_set("legacy_import_done", db.utc_now())
        db.kv_del("migration_state")
        return True
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def migration_status() -> dict[str, Any]:
    return {
        "done": bool(db.kv_get("legacy_import_done")),
        "state": db.kv_get("migration_state"),
        "recordings": db.recordings_count(),
        "flat_left": flat_remaining(),
    }


# ------------------------------------------------------------------ Layout

def flat_remaining() -> int:
    row = db.get_conn().execute("SELECT COUNT(*) FROM recordings WHERE rel_dir=''").fetchone()
    return int(row[0])


def move_flat_batch(rec_root: Path, limit: int = 200, max_seconds: float = 0.0) -> int:
    """
    Flache Altdateien nach <relay>/<tag>/ verschieben (nur ohne offene Zustellung,
    damit kein Upload gerade die Quelle liest). Atomar je Datei (os.replace).
    """
    conn = db.get_conn()
    rows = conn.execute(
        """SELECT r.* FROM recordings r WHERE r.rel_dir='' AND NOT EXISTS (
             SELECT 1 FROM deliveries d WHERE d.stem=r.stem AND d.status IN ('pending','error',''))
           LIMIT ?""",
        (int(limit),),
    ).fetchall()
    moved = 0
    t_end = time.time() + max_seconds if max_seconds > 0 else 0.0
    for row in rows:
        if t_end and time.time() > t_end:
            break
        rel = db.rel_dir_for(row["relay"], row["day"])
        dest = rec_root / rel
        try:
            dest.mkdir(parents=True, exist_ok=True)
            for name in (row["mp3"], row["waveform"], row["meta"]):
                if not name:
                    continue
                src = rec_root / name
                if src.is_file():
                    os.replace(src, dest / name)
            conn.execute("UPDATE recordings SET rel_dir=? WHERE stem=?", (rel, row["stem"]))
            moved += 1
        except OSError as exc:
            _log(f"Layout: {row['stem']}: {exc}")
    return moved


def rescan_recent(rec_root: Path, days: int = 2) -> int:
    """Heute/gestern in den Relais-Ordnern auf noch nicht eingetragene Aufnahmen prüfen."""
    conn = db.get_conn()
    en = db._enabled_now()
    today = datetime.now(timezone.utc)
    wanted = {(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(max(1, days))}
    n = 0
    try:
        relays = [e for e in os.scandir(rec_root) if e.is_dir() and e.name != "bad" and not e.name.startswith(".")]
    except OSError:
        return 0
    for rel in relays:
        for day in wanted:
            d = Path(rel.path) / day
            if not d.is_dir():
                continue
            try:
                names = [e.name for e in os.scandir(d) if e.name.endswith(".json") and ".waveform." not in e.name]
            except OSError:
                continue
            if not names:
                continue
            q = ",".join("?" for _ in names)
            known = {
                r[0]
                for r in conn.execute(
                    f"SELECT stem FROM recordings WHERE stem IN ({q})", [x[:-5] for x in names]
                )
            }
            for name in names:
                if name[:-5] in known:
                    continue
                meta = _read_meta(str(d / name))
                if meta is None:
                    continue
                mp3 = meta.get("filename") or f"{name[:-5]}.mp3"
                try:
                    size = (d / mp3).stat().st_size
                    present = True
                except OSError:
                    size, present = 0, False
                db.register_recording(
                    meta, meta_name=name, rel_dir=f"{rel.name}/{day}",
                    size=size, local_present=present, enabled=en,
                )
                n += 1
    if n:
        db.kv_set("index_rebuild_needed", True)
    return n


# ------------------------------------------------------------------ Neuaufbau

def rebuild_from_files(
    cfg: Any = None,
    *,
    scan_archives: bool = True,
    progress: Optional[Callable[[str, int], None]] = None,
) -> dict[str, int]:
    """
    Katalog komplett aus den Dateien neu aufbauen (nach Datenverlust/Defekt).

    Zustellstatus: lokale Aufnahmen älter als 24 h gelten für FTP als erledigt
    (der rotierende Abgleich requeued fehlende Dateien), jüngere sind pending.
    USB/NAS: erledigt, wenn die MP3 im Archiv liegt, sonst pending.
    """
    if cfg is None:
        from config_loader import load_config

        cfg = load_config()
    from storage_targets import enabled_targets, get_storage

    en = enabled_targets(get_storage(cfg.raw))
    rec_root = Path(cfg.recordings_dir)
    conn = db.get_conn()
    with db.tx() as c:
        for table in ("deliveries", "recordings", "archive_files", "index_dirty"):
            c.execute(f"DELETE FROM {table}")
    out: dict[str, int] = {}
    out["recordings"] = import_files(
        rec_root, enabled=en, skip_known=False,
        progress=(lambda n: progress("files", n)) if progress else None,
    )
    cutoff = db._utc_ago(86400)
    now = db.utc_now()
    ftp_done = "completed" if "ftp" in en else "disabled"
    conn.execute(
        "UPDATE deliveries SET status=?, updated_utc=? WHERE target='ftp' AND stem IN "
        "(SELECT stem FROM recordings WHERE start_utc<?)",
        (ftp_done, now, cutoff),
    )
    if scan_archives:
        try:
            from storage_sync import scan_archive_roots

            out["archive_files"] = scan_archive_roots(cfg.raw, progress=progress)
        except Exception as exc:  # noqa: BLE001
            _log(f"Neuaufbau: Archiv-Scan: {exc}")
        for t in ("usb", "nas"):
            if t not in en or not db.archive_count(t):
                continue
            conn.execute(
                """UPDATE deliveries SET status='completed', updated_utc=? WHERE target=? AND stem IN (
                     SELECT r.stem FROM recordings r JOIN archive_files a
                       ON a.root=? AND a.relay=r.relay AND a.day=r.day AND a.name=r.mp3)""",
                (now, t, t),
            )
    db.kv_set("legacy_import_done", db.utc_now())
    db.kv_set("index_rebuild_needed", True)
    db.request_full_index_sync()
    return out
