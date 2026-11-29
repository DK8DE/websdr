#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NAS ↔ USB Archiv-Sync (rec/, data/, backup/).

Nur nachziehen, nichts löschen. Frische/offene Dateien überspringen.
Fortschritt in archive_sync_state.json (Web und Upload-Dienst).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import db
from player_sources import fs_roots
from runtime_home import HOME
from storage_targets import get_storage

SYNC_STATE_PATH = HOME / "archive_sync_state.json"
FRESH_SECONDS = 30  # sehr frische Schreibvorgänge überspringen
STALE_RUNNING_S = 90  # running ohne Update → als abgebrochen werten
DIRS = ("rec", "data", "backup")
_PROGRESS_EVERY = 25

_lock = threading.Lock()
_thread: Optional[threading.Thread] = None


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_state() -> dict[str, Any]:
    try:
        return json.loads(SYNC_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(st: dict[str, Any]) -> None:
    SYNC_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SYNC_STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(SYNC_STATE_PATH)


def _write_progress(prog: dict[str, Any], *, keep_pending: bool = True) -> None:
    st = _load_state()
    prog = dict(prog)
    prog["updated_utc"] = _utc()
    if not keep_pending:
        st.pop("pending", None)
    elif "pending" not in st and prog.get("pending"):
        st["pending"] = {
            "source": prog.get("pending_source") or prog.get("source"),
            "dest": prog.get("pending_dest") or prog.get("dest"),
            "queued_utc": prog.get("started_utc") or _utc(),
        }
    st["progress"] = prog
    if not prog.get("running") and prog.get("finished_utc"):
        # Abschlussmeldung: synchron?
        try:
            synced, _counts, diff = archives_in_sync()
            if synced:
                prog["message"] = "NAS und USB sind synchron"
                prog["in_sync"] = True
            else:
                prog["message"] = (
                    f"Sync beendet ({prog.get('copied') or 0} kopiert) – "
                    f"noch {diff} Dateien unterschiedlich"
                )
                prog["in_sync"] = False
            st["progress"] = prog
        except Exception:
            pass
        st["last"] = dict(prog)
    _save_state(st)


def _parse_utc(s: str) -> Optional[float]:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def clear_stale_running() -> bool:
    """Hängendes running (z. B. nach Web-Neustart) zurücksetzen."""
    st = _load_state()
    prog = st.get("progress") if isinstance(st.get("progress"), dict) else {}
    if not prog.get("running"):
        return False
    ts = _parse_utc(str(prog.get("updated_utc") or prog.get("started_utc") or ""))
    if ts is None:
        return False
    if time.time() - ts < STALE_RUNNING_S:
        return False
    # Thread in diesem Prozess?
    if _thread is not None and _thread.is_alive():
        return False
    prog["running"] = False
    prog["pending"] = bool(st.get("pending"))
    prog["message"] = "Sync unterbrochen – bitte erneut starten"
    prog["finished_utc"] = _utc()
    prog["updated_utc"] = _utc()
    st["progress"] = prog
    st["last"] = dict(prog)
    _save_state(st)
    return True


ARCHIVE_ID_NAME = ".websdr-archive-id"
_scan_lock = threading.Lock()
_scan_threads: dict[str, threading.Thread] = {}


def _read_archive_id(root: Path) -> str:
    try:
        return (root / ARCHIVE_ID_NAME).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def scan_archive(name: str, root: Path, progress: Any = None) -> int:
    """
    Datenträger einmal einlesen (rec/<relay>/<tag>/*.mp3, nur scandir) → archive_files.
    Danach pflegt der Upload-Dienst den Katalog inkrementell.
    """
    import os
    import uuid

    ident = _read_archive_id(root) or uuid.uuid4().hex
    rows: list[tuple[str, str, str, int]] = []
    rec = root / "rec"
    if rec.is_dir():
        with os.scandir(rec) as rit:
            for rel_e in rit:
                if not rel_e.is_dir():
                    continue
                try:
                    with os.scandir(rel_e.path) as dit:
                        for day_e in dit:
                            if not day_e.is_dir():
                                continue
                            try:
                                with os.scandir(day_e.path) as fit:
                                    for f in fit:
                                        if f.name.endswith(".mp3") and f.is_file():
                                            try:
                                                sz = f.stat().st_size
                                            except OSError:
                                                sz = 0
                                            rows.append((rel_e.name, day_e.name, f.name, sz))
                            except OSError:
                                continue
                        if progress:
                            progress(name, len(rows))
                except OSError:
                    continue
    db.archive_replace(name, rows)
    try:
        (root / ARCHIVE_ID_NAME).write_text(ident + "\n", encoding="utf-8")
    except OSError:
        ident = ""
    db.kv_set(f"archive_ident:{name}", ident)
    return len(rows)


def scan_archive_roots(raw: Optional[dict[str, Any]] = None, progress: Any = None) -> int:
    total = 0
    for name, root in roots_map(raw).items():
        total += scan_archive(name, root, progress)
    return total


def ensure_archive_scanned(raw: Optional[dict[str, Any]] = None) -> list[str]:
    """
    Fehlende/ausgetauschte Datenträger im Hintergrund einlesen (eigener Thread,
    blockiert den Upload-Takt nicht). Rückgabe: gestartete Scans.
    """
    started: list[str] = []
    for name, root in roots_map(raw).items():
        ident = _read_archive_id(root)
        known = db.kv_get(f"archive_ident:{name}", None)
        ok = db.archive_scanned(name) and (known == ident if (ident or known) else True)
        if ok:
            continue
        with _scan_lock:
            th = _scan_threads.get(name)
            if th is not None and th.is_alive():
                continue

            def _run(n: str = name, r: Path = root) -> None:
                try:
                    scan_archive(n, r)
                except Exception:  # noqa: BLE001
                    pass

            th = threading.Thread(target=_run, name=f"archive-scan-{name}", daemon=True)
            _scan_threads[name] = th
            th.start()
            started.append(name)
    return started


def archive_mp3_counts(raw: Optional[dict[str, Any]] = None) -> dict[str, int]:
    return {name: db.archive_count(name) for name in roots_map(raw)}


def archives_in_sync(raw: Optional[dict[str, Any]] = None) -> tuple[bool, dict[str, int], int]:
    """True wenn USB und NAS dieselben MP3-Pfade haben (SQL-Vergleich, kein Datei-Walk)."""
    roots = roots_map(raw)
    if "usb" not in roots or "nas" not in roots:
        return False, archive_mp3_counts(raw), 0
    counts = archive_mp3_counts(raw)
    if not (db.archive_scanned("usb") and db.archive_scanned("nas")):
        return False, counts, -1
    diff = db.archive_missing("usb", "nas") + db.archive_missing("nas", "usb")
    return diff == 0, counts, diff


def get_sync_progress(*, with_archive: bool = True) -> dict[str, Any]:
    """Für die UI: Datei-Stand (funktioniert über Prozessgrenzen).

    with_archive=False: ohne USB/NAS-Vergleich (teurer Walk über beide Archive).
    """
    clear_stale_running()
    st = _load_state()
    prog = st.get("progress") if isinstance(st.get("progress"), dict) else {}
    pend = st.get("pending") if isinstance(st.get("pending"), dict) else None
    last = st.get("last") if isinstance(st.get("last"), dict) else {}
    if prog.get("running"):
        out = dict(prog)
    elif pend:
        out = {
            "running": False,
            "pending": True,
            "pending_source": pend.get("source") or "",
            "pending_dest": pend.get("dest") or "",
            "source": pend.get("source") or "",
            "dest": pend.get("dest") or "",
            "message": f"Sync {pend.get('source')}→{pend.get('dest')} wartet…",
            "copied": int(prog.get("copied") or 0),
            "skipped": int(prog.get("skipped") or 0),
            "errors": int(prog.get("errors") or 0),
            "total_seen": int(prog.get("total_seen") or 0),
            "updated_utc": prog.get("updated_utc") or "",
        }
    elif last:
        out = dict(last)
    else:
        out = {
            "running": False,
            "pending": False,
            "message": "",
            "copied": 0,
            "skipped": 0,
            "errors": 0,
            "total_seen": 0,
        }
    out.setdefault("pending", bool(pend) or bool(out.get("running")))
    # Während Sync keine volle Archiv-Zählung (NAS/USB-Walk ist teuer)
    if out.get("running") or pend or not with_archive:
        out["archives_synced"] = False
        out["archive_counts"] = {}
        out["archive_diff"] = -1
        out["in_sync"] = False
        return out
    try:
        synced, counts, diff = archives_in_sync()
        out["archives_synced"] = synced
        out["archive_counts"] = counts
        out["archive_diff"] = diff
        if synced:
            out["message"] = "NAS und USB sind synchron"
            out["in_sync"] = True
        else:
            out["in_sync"] = False
    except Exception:
        out["archives_synced"] = False
        out["archive_counts"] = {}
        out["archive_diff"] = -1
        out["in_sync"] = False
    return out


def load_raw() -> dict[str, Any]:
    from config_loader import load_config

    return load_config().raw


def roots_map(raw: Optional[dict[str, Any]] = None) -> dict[str, Path]:
    return {n: r for n, r in fs_roots(raw or load_raw())}


def should_ask_initial_sync(new_target: str, raw: Optional[dict[str, Any]] = None) -> Optional[str]:
    raw = raw or load_raw()
    st = get_storage(raw)
    new_target = (new_target or "").strip().lower()
    if new_target not in ("usb", "nas"):
        return None
    other = "nas" if new_target == "usb" else "usb"
    if not bool((st.get(new_target) or {}).get("enabled")):
        return None
    if not bool((st.get(other) or {}).get("enabled")):
        return None
    roots = roots_map(raw)
    if new_target not in roots or other not in roots:
        return None
    return f"{other}->{new_target}"


def _is_fresh(path: Path, *, now: float) -> bool:
    try:
        return (now - path.stat().st_mtime) < FRESH_SECONDS
    except OSError:
        return True


def _pair_incomplete(path: Path) -> bool:
    name = path.name
    if name.endswith(".mp3"):
        return not path.with_suffix(".json").is_file()
    if name.endswith(".json") and not name.endswith(".waveform.json"):
        if "rec" in path.parts:
            return not path.with_suffix(".mp3").is_file()
    return False


def _should_copy(src: Path, dest: Path, *, now: float) -> bool:
    if _is_fresh(src, now=now):
        return False
    if _pair_incomplete(src):
        return False
    if dest.is_file():
        try:
            ss, ds = src.stat(), dest.stat()
            if ss.st_size == ds.st_size and int(ss.st_mtime) <= int(ds.st_mtime) + 1:
                return False
        except OSError:
            pass
    return True


def sync_archives(
    source: str,
    dest: str,
    raw: Optional[dict[str, Any]] = None,
    *,
    max_files: int = 200_000,
) -> dict[str, Any]:
    """rec/ data/ backup/ von source nach dest kopieren. Schreibt Fortschritt fortlaufend."""
    raw = raw or load_raw()
    roots = roots_map(raw)
    source = source.strip().lower()
    dest = dest.strip().lower()
    prog: dict[str, Any] = {
        "running": False,
        "pending": False,
        "source": source,
        "dest": dest,
        "pending_source": source,
        "pending_dest": dest,
        "copied": 0,
        "skipped": 0,
        "errors": 0,
        "total_seen": 0,
        "message": "",
        "started_utc": "",
        "finished_utc": "",
    }
    if source not in roots or dest not in roots:
        prog["message"] = "Ziele nicht gemountet"
        prog["finished_utc"] = _utc()
        _write_progress(prog, keep_pending=False)
        return prog

    src_root = roots[source]
    dst_root = roots[dest]
    prog.update(
        {
            "running": True,
            "pending": True,
            "started_utc": _utc(),
            "message": f"Sync {source}→{dest} läuft…",
        }
    )
    _write_progress(prog, keep_pending=True)
    now = time.time()
    try:
        with _lock:
            for dirname in DIRS:
                src_dir = src_root / dirname
                if not src_dir.is_dir():
                    continue
                for path in src_dir.rglob("*"):
                    if prog["total_seen"] >= max_files:
                        prog["message"] = "Dateilimit erreicht – Sync teilweise"
                        break
                    if not path.is_file() or path.name.endswith(".tmp"):
                        continue
                    prog["total_seen"] += 1
                    rel = path.relative_to(src_root)
                    dest_path = dst_root / rel
                    if not _should_copy(path, dest_path, now=now):
                        prog["skipped"] += 1
                    else:
                        try:
                            dest_path.parent.mkdir(parents=True, exist_ok=True)
                            tmp = dest_path.with_name(dest_path.name + ".tmp")
                            shutil.copy2(path, tmp)
                            tmp.replace(dest_path)
                            prog["copied"] += 1
                            if dirname == "rec" and dest_path.name.endswith(".mp3"):
                                parts = dest_path.relative_to(dst_root).parts  # rec/relay/day/name
                                if len(parts) == 4:
                                    try:
                                        db.archive_add(dest, parts[1], parts[2], parts[3], dest_path.stat().st_size)
                                    except Exception:  # noqa: BLE001
                                        pass
                        except OSError:
                            prog["errors"] += 1
                    if prog["total_seen"] % _PROGRESS_EVERY == 0:
                        prog["message"] = (
                            f"Sync {source}→{dest}: {prog['copied']} kopiert, "
                            f"{prog['skipped']} übersprungen "
                            f"({prog['total_seen']} geprüft)…"
                        )
                        _write_progress(prog, keep_pending=True)
            prog["message"] = (
                f"Sync fertig: {prog['copied']} kopiert, "
                f"{prog['skipped']} übersprungen, {prog['errors']} Fehler"
            )
            prog["pending"] = False
            prog["running"] = False
            prog["finished_utc"] = _utc()
            _write_progress(prog, keep_pending=False)
    except Exception as exc:  # noqa: BLE001
        prog["running"] = False
        prog["pending"] = False
        prog["errors"] = int(prog.get("errors") or 0) + 1
        prog["message"] = f"Sync abgebrochen: {exc}"
        prog["finished_utc"] = _utc()
        _write_progress(prog, keep_pending=False)
    return prog


def queue_archive_sync(source: str, dest: str, *, start_now: bool = True) -> tuple[bool, str]:
    """Vormerken und optional sofort im Hintergrund starten."""
    source = (source or "").strip().lower()
    dest = (dest or "").strip().lower()
    if source not in ("usb", "nas") or dest not in ("usb", "nas") or source == dest:
        return False, "Ungültige Sync-Richtung"
    roots = roots_map(load_raw())
    if source not in roots or dest not in roots:
        return False, "Beide Ziele müssen angehakt und gemountet sein"
    cur = get_sync_progress()
    if cur.get("running"):
        return False, "Es läuft bereits ein Sync – bitte warten"
    st = _load_state()
    st["pending"] = {"source": source, "dest": dest, "queued_utc": _utc()}
    st["progress"] = {
        "running": False,
        "pending": True,
        "source": source,
        "dest": dest,
        "pending_source": source,
        "pending_dest": dest,
        "message": f"Sync {source}→{dest} gestartet…",
        "copied": 0,
        "skipped": 0,
        "errors": 0,
        "total_seen": 0,
        "started_utc": _utc(),
        "finished_utc": "",
    }
    _save_state(st)
    if start_now:
        start_pending_sync_background()
        return True, f"Sync {source}→{dest} gestartet – Fortschritt unten"
    return True, f"Sync {source}→{dest} vorgemerkt"


def start_pending_sync_background() -> bool:
    """Pending-Sync als eigenständigen Prozess starten (überlebt Web-Neustarts nicht mittendrin, aber den Request)."""
    global _thread
    clear_stale_running()
    st = _load_state()
    pend = st.get("pending") if isinstance(st.get("pending"), dict) else None
    if not pend:
        return False
    prog = st.get("progress") if isinstance(st.get("progress"), dict) else {}
    if prog.get("running"):
        ts = _parse_utc(str(prog.get("updated_utc") or ""))
        if ts and time.time() - ts < STALE_RUNNING_S:
            return True
    bin_dir = str(Path(__file__).resolve().parent)
    code = (
        "import sys; sys.path.insert(0, %r); "
        "from storage_sync import process_pending_sync; process_pending_sync()"
    ) % bin_dir
    try:
        subprocess.Popen(
            [sys.executable, "-c", code],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(HOME),
        )
        return True
    except OSError:
        # Fallback: Thread im aktuellen Prozess
        if _thread is not None and _thread.is_alive():
            return True
        src, dst = str(pend.get("source")), str(pend.get("dest"))

        def _run() -> None:
            sync_archives(src, dst)

        _thread = threading.Thread(target=_run, name="archive-sync", daemon=True)
        _thread.start()
        return True


def process_pending_sync(raw: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """Vom Upload-Dienst: Pending ausführen (blockierend), wenn keiner läuft."""
    clear_stale_running()
    st = _load_state()
    prog = st.get("progress") if isinstance(st.get("progress"), dict) else {}
    if prog.get("running"):
        # anderer Thread/Prozess arbeitet
        if _thread is not None and _thread.is_alive():
            return prog
        # stale running ohne Thread → unten neu starten wenn pending
        clear_stale_running()
        st = _load_state()
        prog = st.get("progress") if isinstance(st.get("progress"), dict) else {}
        if prog.get("running"):
            return prog
    pend = st.get("pending") if isinstance(st.get("pending"), dict) else None
    if not pend:
        return None
    return sync_archives(str(pend.get("source")), str(pend.get("dest")), raw)
