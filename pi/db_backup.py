#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sicherung und Wiederherstellung des SQLite-Katalogs.

Die Datenbank ist ein Katalog: Die Wahrheit liegt in den Dateien (MP3 + JSON).
Trotzdem wird sie regelmäßig gesichert, damit ein Defekt (SD-Karte, Stromausfall)
nicht zu einem langen Neuaufbau führt:

  * Snapshot: VACUUM INTO (konsistent, blockiert Schreiber nicht), Integritätsprüfung, gzip
  * Ablage: lokal (~/db_backups) und auf allen angehakten USB/NAS-Datenträgern (backup/db/)
  * Rotation: lokal 7, je Datenträger 14 Snapshots
  * Wiederherstellung: aus Snapshot (Integritätsprüfung, Sicherheitskopie des Ist-Stands),
    danach Abgleich mit den Dateien; ohne Snapshot: Neuaufbau aus den Dateien
  * Auto-Heilung beim Start des Upload-Dienstes (fehlende/defekte Datenbank)
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import db
from runtime_home import HOME

SNAP_DIR = HOME / "db_backups"
KEEP_LOCAL = 7
KEEP_DISK = 14
INTERVAL_S = 24 * 3600
DISK_SUBDIR = Path("backup") / "db"
SAFETY_TAGS = ("prerestore", "prerebuild")  # Sicherheitskopien: nie automatisch als "neuester Stand" gewählt
# Leere Frischinstall-DBs (postmigrate) sind gzip nur wenige KB – nicht als „latest“ wählen/spiegeln
MIN_USABLE_SNAP_BYTES = 32_000
NAME_RE = re.compile(r"^websdr-db-(\d{8}T\d{6}Z)(?:-([a-z0-9_]+))?\.sqlite\.gz$")


def _log(msg: str) -> None:
    try:
        from app_log import get_logger

        get_logger("DBBACKUP").info("%s", msg)
    except Exception:  # noqa: BLE001
        print(msg)


# ------------------------------------------------------------------ Snapshots anlegen

def _snap_name(tag: str = "") -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tag = re.sub(r"[^a-z0-9_]", "", tag.lower())
    return f"websdr-db-{ts}{'-' + tag if tag else ''}.sqlite.gz"


def _check_file(path: Path, *, full: bool = True) -> tuple[bool, str]:
    """Integrität einer (unkomprimierten) SQLite-Datei + Mindest-Schema prüfen."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            row = conn.execute("PRAGMA integrity_check" if full else "PRAGMA quick_check").fetchone()
            msg = str(row[0]) if row else "?"
            if msg != "ok":
                return False, msg
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = {"kv", "recordings", "deliveries"} - tables
            if missing:
                return False, "Tabellen fehlen: " + ", ".join(sorted(missing))
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, str(exc)
    return True, "ok"


def _gzip_file(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".tmp")
    with open(src, "rb") as fi, gzip.open(tmp, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo, 1024 * 1024)
    os.replace(tmp, dst)


def _config_path() -> Path:
    try:
        from config_loader import load_config

        return Path(load_config().path)
    except Exception:  # noqa: BLE001
        return HOME / "config.json"


def record_current_config(source: str = "snapshot") -> bool:
    """Aktuelle config.json in den Verlauf legen (fängt auch Änderungen außerhalb von save_config ab)."""
    try:
        return db.config_history_add(_config_path().read_text(encoding="utf-8"), source)
    except Exception:  # noqa: BLE001
        return False


def restore_config(entry_id: Optional[int] = None) -> tuple[bool, str]:
    """config.json aus dem Verlauf der Datenbank wiederherstellen (ohne id: neuester Stand)."""
    import json

    e = db.config_history_get(entry_id)
    if not e:
        return False, "Kein Config-Stand im Verlauf"
    try:
        data = json.loads(e["content"])
        if not isinstance(data, dict):
            raise ValueError("kein JSON-Objekt")
    except ValueError as exc:
        return False, f"Config-Stand unlesbar: {exc}"
    path = _config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            bak = path.parent / "config_backups"
            bak.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            shutil.copy2(path, bak / f"config-{stamp}-prerestore.json")
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(e["content"], encoding="utf-8")
        os.replace(tmp, path)
        db.config_history_add(e["content"], "restore")
    except OSError as exc:
        return False, f"Config schreiben fehlgeschlagen: {exc}"
    return True, f"Config vom {e['ts']} wiederhergestellt"


def create_snapshot(tag: str = "") -> Path:
    """Konsistenten Snapshot lokal ablegen (geprüft + komprimiert). Wirft bei Fehler."""
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    record_current_config("snapshot")
    raw_tmp = SNAP_DIR / f".snap-{os.getpid()}.sqlite"
    raw_tmp.unlink(missing_ok=True)
    try:
        conn = db.get_conn()
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        conn.execute("VACUUM INTO ?", (str(raw_tmp),))
        ok, msg = _check_file(raw_tmp)
        if not ok:
            raise RuntimeError(f"Snapshot fehlerhaft: {msg}")
        dst = SNAP_DIR / _snap_name(tag)
        _gzip_file(raw_tmp, dst)
        return dst
    finally:
        raw_tmp.unlink(missing_ok=True)


# ------------------------------------------------------------------ Auflisten / Rotieren

def _disk_dirs(raw: Optional[dict[str, Any]]) -> list[tuple[str, Path]]:
    """Angehängte USB/NAS – für Listing auch disabled aber gemountet (Recovery)."""
    if raw is None:
        from config_loader import load_config

        raw = load_config().raw
    try:
        from storage_backup import discover_disk_roots

        roots = discover_disk_roots(raw)
    except Exception:  # noqa: BLE001
        from player_sources import fs_roots

        roots = fs_roots(raw)
    return [(n, r / DISK_SUBDIR) for n, r in roots]


def _usable_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ohne Safety-Tags und ohne winzige (leere) Snapshots."""
    out: list[dict[str, Any]] = []
    for e in entries:
        if e.get("tag") in SAFETY_TAGS:
            continue
        if int(e.get("size") or 0) < MIN_USABLE_SNAP_BYTES:
            continue
        out.append(e)
    return out


def _entries_in(directory: Path, where: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return out
    for name in names:
        m = NAME_RE.match(name)
        if not m:
            continue
        p = directory / name
        try:
            size = p.stat().st_size
        except OSError:
            continue
        ts = m.group(1)
        out.append(
            {
                "name": name,
                "where": where,
                "path": str(p),
                "size": size,
                "ts": ts,
                "iso": f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}T{ts[9:11]}:{ts[11:13]}:{ts[13:15]}Z",
                "tag": m.group(2) or "",
            }
        )
    return out


def list_snapshots(raw: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Alle Snapshots (lokal + USB/NAS), neueste zuerst."""
    items = _entries_in(SNAP_DIR, "local")
    try:
        for name, d in _disk_dirs(raw):
            items.extend(_entries_in(d, name))
    except Exception:  # noqa: BLE001
        pass
    items.sort(key=lambda e: (e["ts"], e["where"] == "local"), reverse=True)
    return items


def _rotate(directory: Path, keep: int) -> int:
    entries = sorted(_entries_in(directory, ""), key=lambda e: e["ts"], reverse=True)
    # Sicherungen mit Tag (preupdate/prerestore) zählen mit, werden aber zuletzt gelöscht
    n = 0
    for e in entries[keep:]:
        try:
            Path(e["path"]).unlink()
            n += 1
        except OSError:
            pass
    return n


def _copy_to(snap: Path, directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / snap.name
        if dest.is_file() and dest.stat().st_size == snap.stat().st_size:
            return True
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copyfile(snap, tmp)
        os.replace(tmp, dest)
        return True
    except OSError as exc:
        _log(f"Kopie nach {directory} fehlgeschlagen: {exc}")
        return False


def mirror_latest(raw: Optional[dict[str, Any]] = None) -> list[str]:
    """Neuesten lokalen Snapshot auf alle angehakten Datenträger legen (falls dort noch nicht vorhanden)."""
    local = sorted(_entries_in(SNAP_DIR, "local"), key=lambda e: e["ts"], reverse=True)
    if not local:
        return []
    snap = Path(local[0]["path"])
    try:
        if snap.stat().st_size < MIN_USABLE_SNAP_BYTES:
            # Leere Frisch-DB nicht auf NAS/USB legen (verdeckt sonst gute Snapshots als „latest“)
            _log(f"DB-Spiegel übersprungen: lokaler Snapshot zu klein ({snap.name})")
            return []
    except OSError:
        return []
    done: list[str] = []
    for name, d in _disk_dirs(raw):
        if (d / snap.name).is_file() and (d / snap.name).stat().st_size == snap.stat().st_size:
            continue
        if _copy_to(snap, d):
            _rotate(d, KEEP_DISK)
            done.append(name)
    return done


def backup_now(raw: Optional[dict[str, Any]] = None, tag: str = "") -> dict[str, Any]:
    """Snapshot erzeugen, rotieren, auf Datenträger spiegeln. Rückgabe: Infodict (auch im kv)."""
    t0 = time.time()
    info: dict[str, Any] = {"ok": False, "ts": db.utc_now(), "tag": tag}
    try:
        snap = create_snapshot(tag)
        _rotate(SNAP_DIR, KEEP_LOCAL)
        info.update(ok=True, name=snap.name, size=snap.stat().st_size)
        info["disks"] = mirror_latest(raw)
        try:
            db.get_conn().execute("PRAGMA optimize")  # Planer-Statistiken auffrischen
        except sqlite3.Error:
            pass
        info["seconds"] = round(time.time() - t0, 1)
        _log(f"DB-Sicherung {snap.name} ({info['size'] // 1024} kB) → lokal"
             + (f", {', '.join(info['disks'])}" if info["disks"] else ""))
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
        _log(f"DB-Sicherung fehlgeschlagen: {exc}")
    try:
        db.kv_set("db_backup_info", info)
        if info["ok"]:
            db.kv_set("db_backup_last_ts", time.time())
    except Exception:  # noqa: BLE001
        pass
    return info


def maybe_backup_interval(raw: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """Fallback ohne Zeitplan: alle INTERVAL_S sichern, neue Datenträger nachziehen."""
    last = float(db.kv_get("db_backup_last_ts", 0) or 0)
    if time.time() - last >= INTERVAL_S:
        return backup_now(raw)
    mirrored = mirror_latest(raw)
    if mirrored:
        _log(f"DB-Sicherung auf {', '.join(mirrored)} nachgezogen")
    return None


def maybe_backup(raw: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """Vom Upload-Dienst: Zeitplan (Uhrzeiten/Tage) oder 24h-Fallback."""
    try:
        from backup_schedule import maybe_run

        return maybe_run(raw)
    except Exception as exc:  # noqa: BLE001
        _log(f"Zeitplan-Sicherung Fehler, Fallback: {exc}")
        return maybe_backup_interval(raw)


# ------------------------------------------------------------------ Wiederherstellen

def _resolve(spec: str, raw: Optional[dict[str, Any]]) -> Optional[Path]:
    """spec: 'latest', Dateiname eines Snapshots oder voller Pfad."""
    spec = (spec or "").strip()
    if spec in ("", "latest"):
        all_e = list_snapshots(raw)
        usable = _usable_entries(all_e)
        if usable:
            return Path(usable[0]["path"])
        for e in all_e:
            if e.get("tag") not in SAFETY_TAGS:
                return Path(e["path"])
        return None
    p = Path(spec)
    if p.is_file():
        return p
    for e in list_snapshots(raw):
        if e["name"] == spec:
            return Path(e["path"])
    return None


def restore_latest_from_root(root: Path, cfg: Any = None) -> tuple[bool, str]:
    """
    Neuesten brauchbaren DB-Snapshot unter <root>/backup/db wiederherstellen.
    Für Config-Restore von USB/NAS: gleiche Platte, nicht die leere Frisch-DB.
    """
    d = Path(root) / DISK_SUBDIR
    entries = sorted(_entries_in(d, "disk"), key=lambda e: e["ts"], reverse=True)
    usable = _usable_entries(entries)
    if not usable:
        if entries:
            return False, (
                f"Nur leere/kleine DB-Snapshots unter {d} "
                f"(min. {MIN_USABLE_SNAP_BYTES // 1000} kB nötig)"
            )
        return False, f"Kein DB-Snapshot unter {d}"
    return restore_snapshot(usable[0]["path"], cfg)


def _gunzip_to(src: Path, dst: Path) -> None:
    with gzip.open(src, "rb") as fi, open(dst, "wb") as fo:
        shutil.copyfileobj(fi, fo, 1024 * 1024)


def verify_local_presence(rec_root: Path) -> int:
    """Zeilen mit local_present=1, deren MP3 nicht mehr existiert, korrigieren."""
    n = 0
    conn = db.get_conn()
    rows = conn.execute("SELECT * FROM recordings WHERE local_present=1").fetchall()
    for row in rows:
        d = db.locate_dir(rec_root, row)
        if not (d / row["mp3"]).is_file():
            db.set_local_missing(row["stem"])
            n += 1
    return n


def _catch_up(cfg: Any) -> dict[str, int]:
    """Nach Wiederherstellung: Katalog mit dem tatsächlichen Dateistand abgleichen."""
    import db_migrate

    rec_root = Path(cfg.recordings_dir)
    out = {"added": 0, "gone": 0}
    out["added"] = db_migrate.import_files(rec_root, skip_known=True)
    out["gone"] = verify_local_presence(rec_root)
    for t in ("usb", "nas"):
        db.kv_del(f"archive_scanned:{t}")
    db.kv_set("index_rebuild_needed", True)
    db.request_full_index_sync()
    return out


def restore_snapshot(spec: str = "latest", cfg: Any = None) -> tuple[bool, str]:
    """
    Katalog aus Snapshot wiederherstellen. Läuft auch bei laufenden Diensten:
    Ist die Live-Datenbank lesbar, wird der Inhalt per SQLite-Backup-API ersetzt,
    sonst die Datei getauscht (defekte Datei wird als .corrupt-* aufbewahrt).
    """
    if cfg is None:
        from config_loader import load_config

        cfg = load_config()
    snap = _resolve(spec, cfg.raw)
    if snap is None:
        return False, "Kein Snapshot gefunden"
    tmp = db.DB_DIR / f".restore-{os.getpid()}.sqlite"
    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        try:
            _gunzip_to(snap, tmp)
        except (OSError, EOFError) as exc:
            return False, f"Snapshot nicht lesbar: {exc}"
        ok, msg = _check_file(tmp)
        if not ok:
            return False, f"Snapshot defekt: {msg}"

        live_ok = False
        if db.DB_PATH.is_file():
            try:
                live_ok = db.integrity_ok(quick=True)[0]
            except Exception:  # noqa: BLE001
                live_ok = False
        if live_ok:
            try:  # Sicherheitskopie des Ist-Stands
                _rotate(SNAP_DIR, KEEP_LOCAL)
                create_snapshot("prerestore")
            except Exception as exc:  # noqa: BLE001
                _log(f"Sicherheitskopie vor Restore fehlgeschlagen: {exc}")
            src = sqlite3.connect(str(tmp))
            try:
                src.backup(db.get_conn())
            finally:
                src.close()
        else:
            if db.DB_PATH.exists():
                _quarantine_live()
            os.replace(tmp, db.DB_PATH)
        db._schema_ready.discard(str(db.DB_PATH))
        db.kv_set("restored_from", {"name": snap.name, "utc": db.utc_now()})
        res = _catch_up(cfg)
        msg = (
            f"Wiederhergestellt aus {snap.name}: {res['added']} neue Aufnahmen eingetragen, "
            f"{res['gone']} nicht mehr lokal vorhanden"
        )
        # config.json fehlt (z. B. neue SD-Karte ohne Bundle): aus dem Verlauf übernehmen
        if not _config_path().is_file():
            ok_c, msg_c = restore_config()
            msg += f"; {msg_c}"
        _log(msg)
        return True, msg
    except Exception as exc:  # noqa: BLE001
        return False, f"Wiederherstellung fehlgeschlagen: {exc}"
    finally:
        tmp.unlink(missing_ok=True)


def rebuild(cfg: Any = None, progress: Any = None) -> tuple[bool, str]:
    """Katalog komplett aus den Dateien neu aufbauen (kein Snapshot nötig)."""
    import db_migrate

    try:
        try:
            if db.DB_PATH.is_file() and db.integrity_ok(quick=True)[0] and db.recordings_count() > 0:
                create_snapshot("prerebuild")
        except Exception:  # noqa: BLE001
            pass
        res = db_migrate.rebuild_from_files(cfg, progress=progress)
        msg = "Neuaufbau aus Dateien: " + ", ".join(f"{k}={v}" for k, v in res.items())
        _log(msg)
        return True, msg
    except Exception as exc:  # noqa: BLE001
        return False, f"Neuaufbau fehlgeschlagen: {exc}"


# ------------------------------------------------------------------ Auto-Heilung beim Start

def auto_heal(cfg: Any) -> str:
    """
    Beim Start des Upload-Dienstes: fehlende oder defekte Datenbank selbst reparieren.
    Rückgabe: leer wenn alles in Ordnung, sonst Meldung.
    """
    exists = db.DB_PATH.is_file()
    healthy = False
    if exists:
        try:
            healthy = db.integrity_ok(quick=True)[0]
        except Exception:  # noqa: BLE001
            healthy = False
    if healthy:
        return ""
    snaps = list_snapshots(cfg.raw)
    if not exists and not snaps:
        return ""  # Erstinstallation: normaler Import in db_migrate
    reason = "Datenbank fehlt" if not exists else "Datenbank defekt"
    for e in snaps:
        if e["tag"] in SAFETY_TAGS:
            continue
        ok, msg = restore_snapshot(e["path"], cfg)
        if ok:
            return f"{reason} – automatisch wiederhergestellt: {msg}"
        _log(f"Auto-Restore {e['name']}: {msg}")
    if exists:
        _quarantine_live()
    ok, msg = rebuild(cfg)
    return f"{reason} – kein brauchbarer Snapshot, {msg}"


def _quarantine_live() -> None:
    """Defekte Datenbankdatei zur Seite legen (nicht löschen)."""
    db.close_conn()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        os.replace(db.DB_PATH, db.DB_PATH.with_name(f"websdr.db.corrupt-{stamp}"))
    except OSError:
        pass
    for suffix in ("-wal", "-shm"):
        Path(str(db.DB_PATH) + suffix).unlink(missing_ok=True)
    db._schema_ready.discard(str(db.DB_PATH))
