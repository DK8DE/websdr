#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Speicher-Zustellung: FTP/FTPS, optional USB und NAS.

Ablauf je Durchgang:
  1. Ausstehende Aufnahmen je aktivem Ziel zustellen (unabhängig)
  2. Bei aktivem FTP: Index + Seite spiegeln, FTP-Retention
  3. Lokale SD-Zwischenablage erst löschen, wenn alle Pflichtziele fertig sind

Stand: ~/websdr/upload_state.json (pro Ziel status/attempts).
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import ftplib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app_log import configure_logging, get_logger, maybe_cleanup  # noqa: E402
from config_loader import AppConfig, expand_path, load_config  # noqa: E402
from ftp_creds import connect_ftp, load_cred  # noqa: E402
import db  # noqa: E402
import db_migrate  # noqa: E402
from sd_notify import ProgressWatch  # noqa: E402
from sd_notify import WatchdogPinger  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from json_index import (  # noqa: E402
    build_index,
    iter_recording_metas,
    public_channel_ids,
    recording_day,
    remote_recording_dir,
)
from storage_fs import deliver_recording  # noqa: E402
from storage_nas import ensure_mounted, load_nas_cred  # noqa: E402
from storage_targets import (  # noqa: E402
    all_required_done,
    enabled_targets,
    ensure_entry_targets,
    get_storage,
    local_priors_ready_for_ftp,
    mark_target,
    migrate_recording_entry,
    needs_delivery,
)

def _runtime_home() -> Path:
    """websdr (neu) oder aufzeichnen (bestehende Installation)."""
    for name in ("websdr", "aufzeichnen"):
        p = Path.home() / name
        if p.is_dir():
            return p
    return Path.home() / "websdr"


HOME = _runtime_home()
STATE_PATH = HOME / "upload_state.json"
LOCK_PATH = HOME / "upload.lock"
SITE_DIR = HOME / "site"

_ulog = get_logger("UPLOAD")


def log(msg: str) -> None:
    _ulog.info("%s", msg)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_sig(path: Path) -> str:
    """Billiger Änderungs-Fingerprint (mtime+size) – kein Dateiinhalt lesen."""
    st = path.stat()
    return f"{st.st_mtime_ns}:{st.st_size}"


def _tree_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and not p.name.endswith(".tmp")]


def warm_sigs(
    root: Path,
    known_sha: dict,
    known_sig: dict,
    filter_fn=None,
) -> int:
    """Nach Upgrade: mtime-Sigs für bekannte SHA-Einträge nachziehen (kein Re-Upload)."""
    if not known_sha or known_sig:
        return 0
    n = 0
    for p in _tree_files(root):
        rel = p.relative_to(root).as_posix()
        if filter_fn is not None and not filter_fn(rel):
            continue
        if rel in known_sha:
            try:
                known_sig[rel] = file_sig(p)
                n += 1
            except OSError:
                pass
    return n


def tree_dirty(root: Path, known_sha: dict, known_sig: dict, filter_fn=None) -> bool:
    """True wenn Dateien fehlen/neu oder Größe sich geändert hat.

    Reine mtime-Änderungen bei gleicher Größe aktualisieren nur den Sig-Cache
    (z.B. Rewrite mit gleichem Inhalt) und zählen nicht als Dirty.
    """
    files = _tree_files(root)
    seen: set[str] = set()
    for p in files:
        rel = p.relative_to(root).as_posix()
        if filter_fn is not None and not filter_fn(rel):
            continue
        seen.add(rel)
        if rel not in known_sha:
            return True
        sig = file_sig(p)
        old = known_sig.get(rel)
        if old == sig:
            continue
        try:
            old_size = int((old or "").split(":")[-1])
            new_size = int(sig.split(":")[-1])
        except ValueError:
            return True
        if old_size == new_size:
            known_sig[rel] = sig
            continue
        return True
    for rel in known_sha:
        if rel not in seen:
            return True
    return False


# ---------------------------------------------------------------- Zustand


_STATE_RO_CACHE: dict[str, Any] = {"sig": None, "data": None}
_STATE_RO_LOCK = threading.Lock()


_SIG_SCOPES = ("index", "site", "index_sig", "site_sig")
_STATE_INTERNAL = ("recordings",) + _SIG_SCOPES


class _RecView:
    """Kompatible Sicht auf deliveries (alte st["recordings"]-Zugriffe, ohne Voll-Scan)."""

    def get(self, stem: str, default: Any = None) -> Any:
        rows = db.get_conn().execute(
            "SELECT target,status,attempts,last_error,updated_utc FROM deliveries WHERE stem=?",
            (stem,),
        ).fetchall()
        rec = db.get_recording(stem)
        if rec is None and not rows:
            return default
        targets = {
            r["target"]: {
                "status": r["status"],
                "attempts": r["attempts"],
                "last_error": r["last_error"],
                "updated_utc": r["updated_utc"],
            }
            for r in rows
        }
        return {
            "day": rec["day"] if rec else "",
            "relay": rec["relay"] if rec else "",
            "targets": targets,
        }

    def __getitem__(self, stem: str) -> Any:
        v = self.get(stem)
        if v is None:
            raise KeyError(stem)
        return v

    def __contains__(self, stem: object) -> bool:
        return self.get(str(stem)) is not None

    def __setitem__(self, stem: str, entry: dict) -> None:
        e = migrate_recording_entry(entry)
        conn = db.get_conn()
        for t, v in (e.get("targets") or {}).items():
            conn.execute(
                """INSERT OR REPLACE INTO deliveries
                   (stem,target,status,attempts,last_error,updated_utc,verified_utc)
                   VALUES(?,?,?,?,?,?,COALESCE((SELECT verified_utc FROM deliveries WHERE stem=? AND target=?),''))""",
                (stem, t, v.get("status") or "pending", int(v.get("attempts") or 0),
                 str(v.get("last_error") or ""), str(v.get("updated_utc") or ""), stem, t),
            )

    def __delitem__(self, stem: str) -> None:
        db.get_conn().execute("DELETE FROM deliveries WHERE stem=?", (stem,))

    def pop(self, stem: str, default: Any = None) -> Any:
        v = self.get(stem, default)
        if v is not default:
            del self[stem]
        return v

    def __len__(self) -> int:
        return db.recordings_count()

    def items(self):  # nur für seltene Wartungspfade (O(N))
        for row in db.get_conn().execute("SELECT stem FROM recordings"):
            v = self.get(row[0])
            if v is not None:
                yield row[0], v

    def keys(self):
        return (r[0] for r in db.get_conn().execute("SELECT stem FROM recordings"))

    __iter__ = keys


class _State(dict):
    """Zustands-dict: kleine Werte in kv, Signaturen/Aufnahmen DB-gestützt."""

    _snap: dict

    def __setitem__(self, key: str, value: Any) -> None:
        if key in _SIG_SCOPES:
            cur = dict.get(self, key)
            if isinstance(cur, db.SigMap):
                if value is not cur:
                    cur.replace_all(dict(value) if value else {})
                    if key == "index":
                        db.request_full_index_sync(("ftp",))
                return
        dict.__setitem__(self, key, value)


def _normalize_state(st: dict) -> dict:
    st.setdefault("last_remote_cleanup", "")
    st.setdefault("ftp_purge", [])  # Kanal-IDs: nur online löschen (nicht USB/NAS)
    st.setdefault("ftp_purge_days", [])  # [{channel, before}]: Tage vor Datum nur online löschen
    st.setdefault("site_resync", False)  # Player-Seite erzwingen (Installer/Updater)
    st.setdefault("restore_meta_last_ts", 0.0)
    return st


def load_state() -> dict:
    """Zustand laden: kv-Werte + DB-gestützte Signatur-Maps (kein Datei-Voll-Lesen)."""
    st = _State()
    for k, v in db.kv_all().items():
        dict.__setitem__(st, k, v)
    for sc in _SIG_SCOPES:
        dict.__setitem__(st, sc, db.SigMap(sc))
    dict.__setitem__(st, "recordings", _RecView())
    _normalize_state(st)
    st._snap = {k: copy.deepcopy(v) for k, v in st.items() if k not in _STATE_INTERNAL}
    return st


def load_state_ro() -> dict:
    """Nur-Lesen-Variante (Dashboard) – ist jetzt ebenfalls billig."""
    return load_state()


def save_state(st: dict) -> None:
    """Nur geänderte kv-Werte schreiben (Signaturen/Zustellung sind sofort in der DB)."""
    snap = getattr(st, "_snap", None)
    if snap is None:
        snap = {}
        try:
            st._snap = snap  # type: ignore[attr-defined]
        except AttributeError:
            pass
    for k, v in list(st.items()):
        if k in _STATE_INTERNAL:
            continue
        if k not in snap or snap[k] != v:
            db.kv_set(k, v)
            snap[k] = copy.deepcopy(v)
    for k in [k for k in snap if k not in st]:
        db.kv_del(k)
        snap.pop(k, None)


def write_site_manifest(site_dir: Path = SITE_DIR) -> Optional[Path]:
    """Lokales Manifest der Player-Seite (Grundlage für späteren Installer/Updater)."""
    if not site_dir.is_dir():
        return None
    files: dict[str, str] = {}
    for p in sorted(site_dir.rglob("*")):
        if not p.is_file() or p.name.endswith(".tmp"):
            continue
        rel = p.relative_to(site_dir).as_posix()
        files[rel] = sha256(p)
    payload = {
        "version": 1,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_count": len(files),
        "files": files,
    }
    out = HOME / "site_manifest.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out)
    return out


_KICK_LOCK = threading.Lock()
_KICK_LAST = 0.0


def kick_ftp_upload(*, reason: str = "") -> bool:
    """
    Einen FTP-Durchlauf sofort im Hintergrund anstoßen.
    Nutzt dieselbe Lock-Datei wie der Upload-Dienst (kein Parallel-Chaos).
    """
    global _KICK_LAST
    with _KICK_LOCK:
        now = time.time()
        # Doppelklicks / Mehrfach-Saves nicht mit Dutzenden --once fluten
        if now - _KICK_LAST < 2.0:
            return False
        _KICK_LAST = now
    try:
        import subprocess

        script = Path(__file__).resolve()
        py = sys.executable
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        subprocess.Popen(
            [py, "-u", str(script), "--once"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(script.parent.parent),
            start_new_session=True,
            env=env,
        )
        log(f"FTP-Kick gestartet{(': ' + reason) if reason else ''}")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"FTP-Kick fehlgeschlagen: {exc}")
        return False


def queue_site_resync(*, full: bool = False, reason: str = "", immediate: bool = False) -> None:
    """
    Player-Seite (~/websdr/site) zum Hochladen vormerken.
    full=True: alle Hashes verwerfen → kompletter Neuabgleich (Erstaktivierung).
    immediate=True: zusätzlich sofort einen FTP-Durchlauf anstoßen.
    """
    st = load_state()
    st["site_resync"] = True
    if full:
        st["site"] = {}
    if reason:
        st["site_resync_reason"] = reason
    save_state(st)
    try:
        write_site_manifest()
    except Exception as exc:  # noqa: BLE001
        log(f"Site-Manifest: {exc}")
    log(f"Seiten-Sync vorgemerkt{(': ' + reason) if reason else ''}{' (vollständig)' if full else ''}")
    if immediate:
        kick_ftp_upload(reason=reason or "site-resync")


def queue_restore_meta_resync(*, force_cleanup: bool = False) -> None:
    """archive_days.json / restores.json beim nächsten FTP-Lauf neu veröffentlichen."""
    st = load_state()
    st["restore_meta_resync"] = True
    if force_cleanup:
        # Cleanup heute erneut (z. B. nach Änderung remote_days)
        st.pop("last_remote_cleanup", None)
    save_state(st)
    log("Restore-Meta (Archiv-Tage) zum Veröffentlichen vorgemerkt")


def queue_ftp_purge(channel_ids: list[str]) -> list[str]:
    """Kanäle zur Online-Löschung vormerken (USB/NAS bleiben unberührt)."""
    clean = []
    for raw in channel_ids:
        cid = re.sub(r"[^a-z0-9_-]", "", str(raw or "").strip().lower())
        if cid and cid not in clean:
            clean.append(cid)
    if not clean:
        return []
    st = load_state()
    pending = list(st.get("ftp_purge") or [])
    for cid in clean:
        if cid not in pending:
            pending.append(cid)
    st["ftp_purge"] = pending
    save_state(st)
    log(f"FTP-Purge vorgemerkt: {', '.join(clean)}")
    return clean


def queue_ftp_purge_before(channel_id: str, before_day: str) -> bool:
    """Einzelne Kanal-Tage auf FTP löschen, die älter als before_day sind (vorher in Queue)."""
    cid = re.sub(r"[^a-z0-9_-]", "", str(channel_id or "").strip().lower())
    before = str(before_day or "").strip()
    if not cid or len(before) != 10 or before[4] != "-" or before[7] != "-":
        return False
    st = load_state()
    pending = [x for x in (st.get("ftp_purge_days") or []) if isinstance(x, dict)]
    pending.append({"channel": cid, "before": before})
    st["ftp_purge_days"] = pending
    save_state(st)
    log(f"FTP-Purge-Tage vorgemerkt: {cid} vor {before}")
    return True


# ---------------------------------------------------------------- FTP


class Remote:
    """Dünne Hülle um ftplib mit Ordner-Cache und atomarem Hochladen."""

    def __init__(self, cred: dict):
        self.cred = cred
        self.root = cred["remote_dir"].rstrip("/")
        self.ftp: Optional[ftplib.FTP] = None
        self._dirs: set[str] = set()
        # MLSD-Cache pro Ordner (Session) – vermeidet 500+-Datei-Listings je Upload
        self._mlsd: dict[str, dict[str, int]] = {}

    def __enter__(self) -> "Remote":
        # connect_ftp: FTPS ohne stillen Fallback auf Klartext; verify_tls aus Creds
        c = dict(self.cred)
        c.setdefault("timeout", 60)
        self.ftp = connect_ftp(c)
        return self

    def __exit__(self, *exc) -> None:
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:
                self.ftp.close()
            self.ftp = None
        self._mlsd.clear()

    def path(self, rel: str) -> str:
        return f"{self.root}/{rel}".rstrip("/")

    def ensure_dir(self, rel_dir: str) -> None:
        cur = self.root
        for part in [p for p in rel_dir.split("/") if p]:
            cur = f"{cur}/{part}"
            if cur in self._dirs:
                continue
            try:
                self.ftp.mkd(cur)
            except ftplib.error_perm:
                pass  # existiert bereits
            self._dirs.add(cur)

    def size(self, rel: str) -> Optional[int]:
        try:
            return self.ftp.size(self.path(rel))
        except ftplib.error_perm:
            return None

    def file_size(self, rel: str) -> Optional[int]:
        """Existenz/Größe robust ermitteln (SIZE zuerst; MLSD nur einmal pro Ordner)."""
        sz = self.size(rel)
        if sz is not None:
            return int(sz)
        if "/" not in rel:
            parent, name = "", rel
        else:
            parent, name = rel.rsplit("/", 1)
        parent_abs = self.path(parent)
        listing = self._mlsd.get(parent_abs)
        if listing is None:
            found: dict[str, int] = {}
            try:
                for n, facts in self.ftp.mlsd(parent_abs, facts=["type", "size"]):
                    if facts.get("type") == "file":
                        try:
                            found[n] = int(facts.get("size") or 0)
                        except (TypeError, ValueError):
                            found[n] = 0
            except ftplib.error_perm:
                return None
            self._mlsd[parent_abs] = found
            listing = found
        return listing.get(name)

    def put(self, local: Path, rel: str, atomic: bool = False) -> None:
        """Hochladen und Größe prüfen; atomic: erst .tmp, dann umbenennen."""
        rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if rel_dir:
            self.ensure_dir(rel_dir)
        target = self.path(rel)
        dest = target + ".tmp" if atomic else target
        with local.open("rb") as fh:
            self.ftp.storbinary(f"STOR {dest}", fh)
        expected = local.stat().st_size
        got = self.ftp.size(dest)
        if got != expected:
            raise IOError(f"Größe stimmt nicht: {rel} ({got} statt {expected} Bytes)")
        if atomic:
            try:
                self.ftp.rename(dest, target)
            except ftplib.error_perm:
                # manche Server überschreiben beim Umbenennen nicht
                try:
                    self.ftp.delete(target)
                except ftplib.error_perm:
                    pass
                self.ftp.rename(dest, target)
        # Cache invalidieren – neue Datei wäre sonst unsichtbar
        parent_abs = target.rsplit("/", 1)[0] if "/" in target else self.root
        self._mlsd.pop(parent_abs, None)

    def delete(self, rel: str) -> None:
        try:
            self.ftp.delete(self.path(rel))
        except ftplib.error_perm:
            pass

    def list_dirs(self, rel_dir: str) -> list[str]:
        try:
            return [
                name
                for name, facts in self.ftp.mlsd(self.path(rel_dir), facts=["type"])
                if facts.get("type") == "dir"
            ]
        except ftplib.error_perm:
            return []

    def remove_tree(self, rel_dir: str) -> None:
        p = self.path(rel_dir)
        try:
            entries = list(self.ftp.mlsd(p, facts=["type"]))
        except ftplib.error_perm:
            return
        for name, facts in entries:
            if name in (".", ".."):
                continue
            if facts.get("type") == "dir":
                self.remove_tree(f"{rel_dir}/{name}")
            else:
                self.ftp.delete(f"{p}/{name}")
        try:
            self.ftp.rmd(p)
        except ftplib.error_perm:
            pass
        self._dirs = {d for d in self._dirs if not d.startswith(p)}


# ---------------------------------------------------------------- Schritte


def pending_for_target(
    cfg: AppConfig,
    st: dict,
    target: str,
    enabled: list[str],
    ordered: Any = None,
) -> list[tuple[Path, dict]]:
    """Aufnahmen, die für ein Ziel noch zugestellt werden müssen (aus der DB)."""
    rows = db.pending_rows(target, enabled=enabled, limit=5000, honor_backoff=False)
    out = []
    for row in rows:
        _stem, meta_path, meta = db.row_item(cfg.recordings_dir, row)
        out.append((meta_path, meta))
    return out


def _any_open_from_state(st: dict, enabled: list[str]) -> bool:
    """Schneller Rückstau-Check aus der DB (indizierte Abfrage, kein Scan)."""
    return db.any_open(enabled)


def pending_recordings(cfg: AppConfig, st: dict) -> list[tuple[Path, dict]]:
    """Abwärtskompatibel: noch offene FTP-Zustellungen."""
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    if "ftp" not in enabled:
        return []
    return pending_for_target(cfg, st, "ftp", enabled)


def _relay_day(meta: dict) -> tuple[str, str]:
    relay = str(meta.get("relay_id") or "unknown")
    if relay == "kalmit":
        relay = "db0xk"
    day = recording_day(meta) or ""
    return relay, day


def deliver_ftp_one(rem: Remote, cfg: AppConfig, meta_path: Path, meta: dict) -> None:
    relay, day = _relay_day(meta)
    if not day:
        raise IOError("Kein start_utc")
    rdir = remote_recording_dir(relay, day)
    base = Path(meta.get("_dir") or cfg.recordings_dir)
    mp3 = base / (meta.get("filename") or f"{meta_path.stem}.mp3")
    files = [mp3]
    wf = meta.get("waveform_file")
    if wf and (base / wf).is_file():
        files.append(base / wf)
    tr = base / f"{meta_path.stem}.transcript.json"
    if tr.is_file():
        files.append(tr)
    for f in files:
        rem.put(f, f"{rdir}/{f.name}", atomic=True)
    rem.put(meta_path, f"{rdir}/{meta_path.name}", atomic=True)
    # put() prüft die Größe bereits vor dem Rename – kein zweites MLSD


def _utc_age_seconds(iso: str) -> Optional[float]:
    """Alter eines ISO-UTC-Zeitstempels in Sekunden; None wenn unparsebar."""
    raw = (iso or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except ValueError:
        return None


FTP_REVERIFY_S = 3 * 86400  # einmal verifizierte Dateien frühestens nach 3 Tagen erneut prüfen


def reconcile_ftp_missing(cfg: AppConfig, st: dict, rem: Remote, *, limit: int = 200) -> int:
    """
    completed, aber MP3 fehlt remote → wieder pending.

    Rotierend und begrenzt: nur Zeilen ohne frische Verifikation (verified_utc),
    höchstens `limit` je Lauf. Bereits geprüfte Dateien werden nicht erneut
    angefasst. Listing-Fehler zählen nicht als „fehlt“ (kein Massen-Requeue).
    """
    rows = db.reverify_rows(older_than_s=FTP_REVERIFY_S, limit=limit)
    if not rows:
        return 0
    listing_cache: dict[str, Optional[dict[str, int]]] = {}

    def list_day(rdir: str) -> Optional[dict[str, int]]:
        if rdir in listing_cache:
            return listing_cache[rdir]
        found: dict[str, int] = {}
        try:
            for name, facts in rem.ftp.mlsd(rem.path(rdir), facts=["type", "size"]):
                if facts.get("type") == "file":
                    try:
                        found[name] = int(facts.get("size") or 0)
                    except (TypeError, ValueError):
                        found[name] = 0
        except ftplib.error_perm:
            # Tagesordner existiert (noch) nicht remote → alles darin fehlt
            listing_cache[rdir] = {}
            return {}
        except (ftplib.error_temp, OSError, EOFError, TimeoutError) as exc:
            log(f"FTP-Abgleich: Listing {rdir} fehlgeschlagen ({exc}) – übersprungen")
            listing_cache[rdir] = None
            return None
        listing_cache[rdir] = found
        return found

    n = 0
    ok_stems: list[str] = []
    for row in rows:
        relay, day = row["relay"], row["day"]
        rdir = remote_recording_dir(relay, day)
        files = list_day(rdir)
        if files is None:
            continue
        sz = files.get(row["mp3"])
        if sz is not None and sz > 0:
            ok_stems.append(row["stem"])
            continue
        db.mark(row["stem"], "ftp", "pending", error="remote missing – requeue")
        n += 1
    db.touch_verified(ok_stems)
    if n:
        log(f"FTP-Abgleich: {n} fehlende Dateien erneut in die Warteschlange")
    return n


FS_DELIVERIES_PER_RUN = 200
FS_CATCHUP_BATCHES = 6  # max. ~1200 Dateien pro run_once
FS_INDEX_SYNC_MIN_S = 300  # Index→USB/NAS bei Rückstau höchstens alle 5 Min
FS_INDEX_SYNC_IDLE_S = 90  # auch ohne Rückstau nicht jeden 20s-Zyklus spiegeln
FTP_DELIVERIES_PER_RUN = 50  # verhindert Endlosschleife ohne Index-Sync
FTP_RECONCILE_MIN_S = 600  # remote-missing-Abgleich höchstens alle 10 Min
FTP_RECONCILE_GRACE_S = 900  # frisch completed nicht sofort wieder anzweifeln
STATE_SAVE_EVERY = 25


def deliver_ftp_pending(
    cfg: AppConfig,
    st: dict,
    rem: Optional[Remote],
    enabled: list[str],
    ordered: Any = None,
) -> int:
    """Offene FTP-Zustellungen, neueste zuerst (indizierte DB-Abfrage, pro Lauf begrenzt)."""
    if "ftp" not in enabled:
        return 0
    rows = db.pending_rows("ftp", enabled=enabled, limit=FTP_DELIVERIES_PER_RUN)
    n_ok = 0
    for row in rows:
        stem, meta_path, meta = db.row_item(cfg.recordings_dir, row)
        relay, day = _relay_day(meta)
        mp3 = Path(meta["_dir"]) / meta["filename"]
        if not mp3.is_file() or not meta_path.is_file():
            # Remote-Purge: Quelle muss auf NAS/USB liegen – sonst später erneut versuchen
            if int(row["local_present"] or 0) == 1:
                db.set_local_missing(stem)
            db.mark(stem, "ftp", "error", error="Quelle fehlt (Ramdisk/NAS/USB)", bump=True)
            log(f"FTP: {stem} Quelle fehlt (Ramdisk/NAS/USB) – später erneut")
            continue
        if rem is None:
            db.mark(stem, "ftp", "error", error="FTP-Verbindung fehlt", bump=True)
            log(f"FTP-Fehler {stem}: Verbindung fehlt")
            continue
        try:
            deliver_ftp_one(rem, cfg, meta_path, meta)
            db.mark(stem, "ftp", "completed", verified=True)
            n_ok += 1
            src = "lokal" if int(row["local_present"] or 0) == 1 else "Archiv"
            log(f"FTP: {stem} -> {remote_recording_dir(relay, day)}/ ({src})")
        except Exception as exc:  # noqa: BLE001
            db.mark(stem, "ftp", "error", error=str(exc), bump=True)
            log(f"FTP-Fehler {stem}: {exc}")
            # Bei Verbindungsproblemen Rest verschieben (Reconnect im nächsten Lauf)
            err = str(exc).lower()
            if any(x in err for x in ("timed out", "timeout", "connection", "reset", "eof")):
                break
    return n_ok


def _fs_open_count(st: dict, enabled: list[str]) -> int:
    """Offene USB/NAS-Zustellungen (DB, indiziert)."""
    return db.open_count([t for t in ("usb", "nas") if t in enabled])


def _deliver_fs_target(
    cfg: AppConfig, storage: dict, enabled: list[str], target: str, budget: int
) -> int:
    """Offene Zustellungen für USB oder NAS (neueste zuerst), begrenzt durch budget."""
    rows = db.pending_rows(target, enabled=enabled, limit=budget)
    if not rows:
        return 0
    cfg_t = storage.get(target) or {}
    n_ok = 0
    ready: Optional[bool] = None
    nas_cred = None
    for row in rows:
        stem, meta_path, meta = db.row_item(cfg.recordings_dir, row)
        base = Path(meta["_dir"])
        if not (base / meta["filename"]).is_file():
            db.set_local_missing(stem)
            continue
        try:
            if target == "usb":
                from storage_usb import ensure_mounted as usb_ensure_mounted

                if ready is not True:
                    ok_m, msg_m = usb_ensure_mounted(cfg_t)
                    ready = bool(ok_m)
                    if not ok_m:
                        raise IOError(msg_m)
                mount = cfg_t.get("mount_point") or "/mnt/websdr-usb"
                subdir = str(cfg_t.get("subdir") or "websdr")
                uuid = str(cfg_t.get("uuid") or "")
            else:
                if nas_cred is None:
                    nas_cred = load_nas_cred()
                if ready is not True:
                    ok_n, msg_n = ensure_mounted(cfg_t, nas_cred)
                    ready = bool(ok_n)
                    if not ok_n:
                        raise IOError(msg_n)
                mount = cfg_t.get("mount_point") or "/mnt/websdr-nas"
                subdir = str((nas_cred.get("subdir") or cfg_t.get("subdir") or "websdr"))
                uuid = ""
            deliver_recording(
                recordings_dir=base,
                meta=meta,
                meta_path=meta_path,
                mount_point=mount,
                subdir=subdir,
                expect_uuid=uuid,
                skip_mount_check=True,
            )
            db.mark(stem, target, "completed", verified=True)
            try:
                db.archive_add(target, row["relay"], row["day"], row["mp3"], row["size"])
            except Exception:  # noqa: BLE001
                pass
            n_ok += 1
            log(f"{target.upper()}: {stem} zugestellt")
            # Ramdisk sofort freigeben, sobald Pflichtziele fertig (Whisper-Hold beachten)
            try:
                _hold, _purge_asap = _transcript_storage_policy(cfg.raw)
                from sd_guard import _is_tmpfs

                if _is_tmpfs(Path(cfg.recordings_dir)):
                    req = db.required_targets(
                        enabled, bool(storage.get("ignore_nas_if_ftp_ok"))
                    )
                    # FTP ist kein Ramdisk-Halt – nur USB/NAS zählen fürs Freigeben
                    fs_req = [t for t in req if t in ("usb", "nas")]
                    check = fs_req or req
                    if db.stem_required_targets_done(stem, check) and not (
                        _hold and _transcript_holds_stem(stem)
                    ):
                        n_rm = _purge_local_recording_files(Path(cfg.recordings_dir), row)
                        db.set_local_missing(stem)
                        if n_rm:
                            log(f"Ramdisk freigegeben: {stem}")
            except Exception as purge_exc:  # noqa: BLE001
                log(f"Ramdisk-Freigabe {stem}: {purge_exc}")
        except Exception as exc:  # noqa: BLE001
            db.mark(stem, target, "error", error=str(exc), bump=True)
            log(f"{target.upper()}-Fehler {stem}: {exc}")
            ready = False
            break  # Datenträger/Mount defekt: Rest im nächsten Durchgang
    return n_ok


def deliver_fs_pending(
    cfg: AppConfig,
    st: dict,
    enabled: list[str],
    ordered: Any = None,
) -> int:
    """USB zuerst, dann NAS – je Ziel mit Budget, neueste zuerst."""
    storage = get_storage(cfg.raw)
    n_ok = 0
    for target in ("usb", "nas"):
        if target in enabled:
            n_ok += _deliver_fs_target(cfg, storage, enabled, target, FS_DELIVERIES_PER_RUN)
    return n_ok


def deliver_to_targets(cfg: AppConfig, st: dict, rem: Optional[Remote]) -> int:
    """
    Alle aktivierten Ziele bedienen: USB → NAS → FTP.
    Lokales Speichern hat Vorrang; FTP erst danach (pro Datei).
    """
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    if not enabled:
        log("WARNUNG: kein Speicherziel aktiv – nichts zuzustellen")
        return 0
    n_ok = deliver_fs_pending(cfg, st, enabled)
    n_ok += deliver_ftp_pending(cfg, st, rem, enabled)
    return n_ok


def upload_recordings(rem: Remote, cfg: AppConfig, st: dict) -> int:
    """Abwärtskompatibel: Multi-Ziel-Zustellung (FTP-Remote wird mitgenutzt)."""
    return deliver_to_targets(cfg, st, rem)


def reupload_waveforms(rem: Remote, cfg: AppConfig, st: dict) -> int:
    """Waveforms bereits hochgeladener Aufnahmen erneut übertragen (nach Neuberechnung)."""
    n = 0
    rows = db.get_conn().execute(
        """SELECT r.* FROM recordings r JOIN deliveries d ON d.stem=r.stem AND d.target='ftp'
           WHERE d.status='completed' AND r.local_present=1 AND r.waveform!=''"""
    ).fetchall()
    for row in rows:
        _stem, _mp, meta = db.row_item(cfg.recordings_dir, row)
        wf = meta.get("waveform_file")
        base = Path(meta["_dir"])
        if not wf or not (base / wf).is_file():
            continue
        rem.put(base / wf, f"{remote_recording_dir(row['relay'], row['day'])}/{wf}", atomic=True)
        n += 1
    log(f"Waveforms neu hochgeladen: {n}")
    return n


def _index_order(rel: str) -> tuple[int, str]:
    # Stunden → Tage → days.json → relays.json (Übersichten zuletzt)
    if rel == "relays.json":
        return (3, rel)
    if rel.endswith("/days.json"):
        return (2, rel)
    if rel.count("/") >= 2:
        return (0, rel)
    return (1, rel)


def site_rel_allowed(rel: str, player: dict) -> bool:
    """Welche site/-Dateien je nach publish_site / publish_embeds hochgeladen werden."""
    name = Path(rel).name
    pub_site = bool(player.get("publish_site", True))
    pub_emb = bool(player.get("publish_embeds", True))
    if not pub_site and not pub_emb:
        return False
    if name in ("index.html", "marks.html", "search.html"):
        return pub_site
    try:
        from player_embeds import is_embed_html_name

        if is_embed_html_name(name):
            return pub_emb
    except Exception:
        pass
    # Shared Assets (js/css/logos/…) solange mindestens ein Publish-Ziel aktiv
    return True


def sync_tree(
    rem: Remote,
    local_root: Path,
    remote_prefix: str,
    known: dict,
    atomic: bool,
    ordered: bool = False,
    filter_fn=None,
    known_sig: Optional[dict] = None,
) -> int:
    """Lokalen Ordner spiegeln: geänderte Dateien hoch, entfernte löschen."""
    if not local_root.is_dir():
        return 0
    local = {
        p.relative_to(local_root).as_posix(): p
        for p in local_root.rglob("*")
        if p.is_file() and not p.name.endswith(".tmp")
    }
    if filter_fn is not None:
        local = {k: v for k, v in local.items() if filter_fn(k)}
    keys = sorted(local, key=_index_order) if ordered else sorted(local)
    n = 0
    for rel in keys:
        path = local[rel]
        sig = file_sig(path)
        # Unverändert seit letztem Sync → SHA überspringen
        if known_sig is not None and known_sig.get(rel) == sig and rel in known:
            continue
        h = sha256(path)
        if known.get(rel) == h:
            if known_sig is not None:
                known_sig[rel] = sig
            continue
        rem.put(path, f"{remote_prefix}/{rel}" if remote_prefix else rel, atomic=atomic)
        known[rel] = h
        if known_sig is not None:
            known_sig[rel] = sig
        n += 1
    for rel in [r for r in known if r not in local]:
        rem.delete(f"{remote_prefix}/{rel}" if remote_prefix else rel)
        del known[rel]
        if known_sig is not None:
            known_sig.pop(rel, None)
        n += 1
    return n


def purge_ftp_channels(rem: Remote, st: dict, channel_ids: list[str]) -> int:
    """rec/<id>/ und data/<id>/ nur auf dem FTP-Server entfernen."""
    n = 0
    for cid in channel_ids:
        rem.remove_tree(f"rec/{cid}")
        rem.remove_tree(f"data/{cid}")
        drop = [k for k in list(st.get("index") or {}) if k == f"{cid}" or k.startswith(f"{cid}/")]
        for k in drop:
            del st["index"][k]
            n += 1
        log(f"FTP gelöscht (Kanal offline): {cid}")
        n += 1
    return n


def _index_rel_day(rel: str) -> Optional[str]:
    """relay/YYYY-MM-DD.json oder relay/YYYY-MM-DD/HH.json → Tag, sonst None."""
    parts = rel.split("/")
    if len(parts) < 2:
        return None
    day = parts[1][:-5] if parts[1].endswith(".json") and len(parts) == 2 else parts[1]
    if len(day) == 10 and day[4] == "-" and day[7] == "-":
        try:
            datetime.strptime(day, "%Y-%m-%d")
            return day
        except ValueError:
            return None
    return None


def purge_ftp_before(rem: Remote, st: dict, channel_id: str, before_day: str) -> int:
    """FTP-Tage eines Kanals löschen, die älter als before_day sind."""
    cid = re.sub(r"[^a-z0-9_-]", "", str(channel_id or "").strip().lower())
    before = str(before_day or "").strip()
    if not cid or _index_rel_day(f"{cid}/{before}.json") is None:
        return 0
    days: set[str] = set()
    for day in rem.list_dirs(f"rec/{cid}"):
        if _index_rel_day(f"{cid}/{day}.json") and day < before:
            days.add(day)
    for name in rem.list_dirs(f"data/{cid}"):
        day = name[:10]
        if _index_rel_day(f"{cid}/{day}.json") and day < before:
            days.add(day)
    n = 0
    for day in sorted(days):
        rem.remove_tree(f"rec/{cid}/{day}")
        _drop_index_day(st, rem, cid, day)
        log(f"FTP gelöscht (Aufräumen): rec/{cid}/{day}")
        n += 1
    return n


def sync_public_index(rem: Remote, index_dir: Path, st: dict, cfg: AppConfig) -> int:
    """
    Öffentlichen Index spiegeln: nur aktivierte Kanäle + gefiltertes relays.json.
    Deaktivierte Kanäle lokal (USB/NAS/SD) bleiben; online werden sie entfernt.
    Tage außerhalb remote_days werden nicht hochgeladen (bleiben nur im Archiv).

    Normalbetrieb: nur die geänderten Dateien (index_dirty-Tabelle) – kein Baum-Scan.
    Voll-Abgleich (rglob): bei Anforderung, bei leerem Stand und einmal täglich.
    """
    if not index_dir.is_dir():
        return 0
    public = public_channel_ids(cfg)
    known = st.setdefault("index", {})
    known_sig = st.setdefault("index_sig", {})
    n = 0
    remote_days = int((cfg.raw.get("retention") or {}).get("remote_days", 60))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, remote_days))).strftime("%Y-%m-%d")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    protected = _protected_restore_days()

    # Nur explizit vorgemerkte Kanäle online löschen (kein Auto-Scan von rec/,
    # der auf manchen FTP-Servern zu aggressive Löschungen auslösen kann).
    queued = sorted({str(x) for x in (st.get("ftp_purge") or []) if x})
    if queued:
        n += purge_ftp_channels(rem, st, queued)
        st["ftp_purge"] = []
        save_state(st)

    full = bool(db.full_index_requested("ftp")) or st.get("index_full_verified_day") != today
    dirty_rels = db.take_index_dirty("ftp", limit=20000)
    if not full and not dirty_rels:
        return n
    failed: set[str] = set()

    if full:
        local_files = {
            p.relative_to(index_dir).as_posix(): p
            for p in index_dir.rglob("*")
            if p.is_file() and not p.name.endswith(".tmp")
        }
    else:
        local_files = {}
        for rel in dirty_rels:
            if rel.endswith(".tmp"):
                continue
            p = index_dir / rel
            if p.is_file():
                local_files[rel] = p
    # Meta für Kalender-Restore / Transkript-Suche nicht über Kanal-Filter werfen
    meta_names = {"archive_days.json", "restores.json", "transcripts-search.sqlite"}
    queued_days = [x for x in (st.get("ftp_purge_days") or []) if isinstance(x, dict)]
    if queued_days:
        for item in queued_days:
            n += purge_ftp_before(
                rem,
                st,
                str(item.get("channel") or ""),
                str(item.get("before") or ""),
            )
        st["ftp_purge_days"] = []
        save_state(st)

    # relays.json gefiltert (nur public)
    relays_src = local_files.get("relays.json")
    if relays_src and relays_src.is_file():
        try:
            payload = json.loads(relays_src.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {"version": 1, "relays": []}
        relays = [
            r for r in (payload.get("relays") or [])
            if isinstance(r, dict) and r.get("id") in public and r.get("enabled", True)
        ]
        payload["relays"] = relays
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".json") as tmp:
            tmp.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            tmp_path = Path(tmp.name)
        try:
            h = sha256(tmp_path)
            if known.get("relays.json") != h:
                rem.put(tmp_path, "data/relays.json", atomic=True)
                known["relays.json"] = h
                n += 1
        finally:
            tmp_path.unlink(missing_ok=True)

    def _keep_rel(rel: str) -> bool:
        if rel in meta_names or rel in ("relays.json", "station.json"):
            return True
        top = rel.split("/", 1)[0]
        if top not in public:
            return False
        day = _index_rel_day(rel)
        if day is None:
            return True
        if day >= cutoff:
            return True
        relay = top
        return (relay, day) in protected

    keys = sorted(
        (rel for rel in local_files if rel != "relays.json" and _keep_rel(rel)),
        key=_index_order,
    )
    key_set = set(keys)
    public_set = key_set | ({"relays.json"} if "relays.json" in known or relays_src else set())
    for rel in keys:
        path = local_files[rel]
        if not path.is_file():
            continue
        try:
            sig = file_sig(path)
            if known_sig.get(rel) == sig and rel in known:
                continue
            h = sha256(path)
        except OSError:
            failed.add(rel)
            continue
        if known.get(rel) == h:
            known_sig[rel] = sig
            continue
        try:
            rem.put(path, f"data/{rel}", atomic=True)
        except Exception:  # noqa: BLE001
            failed.add(rel)
            continue
        known[rel] = h
        known_sig[rel] = sig
        n += 1
    if full:
        stale = [r for r in list(known) if r not in public_set]
    else:
        # geänderte Dateien, die lokal fehlen oder nicht mehr öffentlich sind → online löschen
        stale = [
            r for r in dirty_rels
            if r in known and r not in key_set and r != "relays.json"
        ]
    for rel in stale:
        try:
            rem.delete(f"data/{rel}")
        except Exception:  # noqa: BLE001
            failed.add(rel)
            continue
        try:
            del known[rel]
        except KeyError:
            pass
        known_sig.pop(rel, None)
        n += 1

    db.clear_index_dirty("ftp", [r for r in dirty_rels if r not in failed])
    if full and not failed:
        db.clear_full_index_request("ftp")
        st["index_full_verified_day"] = today
        save_state(st)

    # Deny-.htaccess für data/ und rec/ nachziehen (nur wenn tatsächlich gesynct wurde)
    if n or full:
        try:
            from player_access import access_protection_active
            from player_sources import get_player_cfg

            pl = get_player_cfg(cfg.raw or {})
            if access_protection_active(pl):
                for rel in ("data/.htaccess", "rec/.htaccess"):
                    local = SITE_DIR / rel
                    if local.is_file():
                        rem.put(local, rel, atomic=True)
        except Exception as exc:  # noqa: BLE001
            log(f"Deny-.htaccess: {exc}")
    return n


CLEANUP_LOCAL_MIN_S = 600  # Aufbewahrung höchstens alle 10 Min prüfen (indizierte Abfrage)


def _day_limit(days: int) -> str:
    """Exklusive Obergrenze: Tage < Rückgabe sind älter als `days` Tage."""
    return (datetime.now(timezone.utc) - timedelta(days=days) + timedelta(days=1)).strftime("%Y-%m-%d")


def _rmdir_quiet(path: Path, root: Path) -> None:
    """Leeren Tagesordner (und leeren Relais-Ordner) entfernen."""
    for d in (path, path.parent):
        try:
            if d != root and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            return


def _purge_local_recording_files(root: Path, row) -> int:
    """Lokale MP3/Waveform/Sidecar/Meta löschen (nur unter recordings_root, nie NAS/USB)."""
    rel = str(row["rel_dir"] or "")
    d = root / rel if rel else root / db.rel_dir_for(str(row["relay"] or ""), str(row["day"] or ""))
    # Nur unter dem echten recordings_root löschen – nie NAS/USB-Archiv anfassen
    try:
        d_res = d.resolve()
        root_res = root.resolve()
        if root_res not in d_res.parents and d_res != root_res:
            return 0
    except OSError:
        return 0
    removed = 0
    extra = [f"{row['stem']}.transcript.json", str(row["meta"] or "")]
    for name in (row["mp3"], row["waveform"], *extra):
        if name and (d / name).is_file():
            try:
                (d / name).unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _transcript_storage_policy(raw: dict | None) -> tuple[bool, bool]:
    """(hold_open_local, purge_ram_asap) für Cleanup/Deliver.

    hold_open_local: lokalen Whisper-Jobs die Datei lassen (pending/running).
    purge_ram_asap: auf tmpfs nach Zustellung zeitnah freigeben (1‑GB-Ramdisk).
    """
    try:
        from transcripts import transcript_cfg, transcript_hold_ramdisk

        tcfg = transcript_cfg(raw or {})
        enabled = bool(tcfg.get("enabled"))
        hold = transcript_hold_ramdisk(tcfg)
        # Ramdisk immer ASAP – hold_open schützt pending/running separat
        purge_asap = True
        return hold, purge_asap
    except Exception:
        return False, True


def _transcript_holds_stem(stem: str) -> bool:
    """True wenn lokaler Whisper die Ramdisk-Datei noch braucht."""
    try:
        row = db.get_conn().execute(
            "SELECT status FROM transcripts WHERE stem=? LIMIT 1",
            (str(stem or "").strip(),),
        ).fetchone()
        if not row:
            return False
        return str(row["status"] or "") in ("pending", "running")
    except Exception:
        return False


def cleanup_local(cfg: AppConfig, st: dict, local_days: int, remote_days: int) -> None:
    """MP3/Waveform nach local_days löschen, Meta + Zeile nach remote_days – nur wenn alle
    Pflichtziele fertig sind. DB-gestützt (kein Datei-Scan), höchstens alle 10 Min.

    Ramdisk (tmpfs): immer sofort freigeben sobald Pflichtziele fertig und Whisper
    die Datei nicht mehr braucht (local_days gilt nur für echte Disk).
    """
    now_ts = time.time()
    if now_ts - float(db.kv_get("last_cleanup_local_ts", 0) or 0) < CLEANUP_LOCAL_MIN_S:
        return
    db.kv_set("last_cleanup_local_ts", now_ts)
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    req = db.required_targets(enabled, bool(storage.get("ignore_nas_if_ftp_ok")))
    root = Path(cfg.recordings_dir)
    removed = 0

    hold_open, _purge_asap = _transcript_storage_policy(cfg.raw)
    eff_days = local_days
    try:
        from sd_guard import _is_tmpfs

        if _is_tmpfs(root):
            # 1‑GB-tmpfs: local_days=7 würde die Ramdisk vollaufen lassen
            eff_days = 0
    except Exception:
        pass

    for row in db.local_cleanup_rows(
        _day_limit(eff_days), req, hold_transcript_open=hold_open
    ):
        removed += _purge_local_recording_files(root, row)
        db.set_local_missing(row["stem"])

    n_rows = 0
    for row in db.expired_rows(_day_limit(remote_days), req):
        # Nur lokales recordings-Verzeichnis (Ramdisk/SD), nicht NAS/USB
        rel = str(row["rel_dir"] or "")
        d = root / rel if rel else root / db.rel_dir_for(str(row["relay"] or ""), str(row["day"] or ""))
        extra = [f"{row['stem']}.transcript.json"]
        for name in (row["mp3"], row["waveform"], row["meta"], *extra):
            if name:
                try:
                    (d / name).unlink(missing_ok=True)
                except OSError:
                    pass
        db.delete_recording(row["stem"])
        _rmdir_quiet(d, root)
        removed += 1
        n_rows += 1
    if n_rows:
        db.kv_set("index_rebuild_needed", True)
    if removed:
        log(f"Lokal aufgeräumt: {removed} Dateien")

    # Quarantäne defekter MP3s: nach 14 Tagen oder über 100 MB bereinigen
    bad_dir = cfg.recordings_dir / "bad"
    if bad_dir.is_dir():
        cutoff = time.time() - 14 * 86400
        budget = 100 * 1024 * 1024
        files = sorted(
            (p for p in bad_dir.iterdir() if p.is_file()),
            key=lambda p: p.stat().st_mtime if p.exists() else 0,
        )
        total = 0
        for p in files:
            try:
                st_p = p.stat()
            except OSError:
                continue
            if st_p.st_mtime < cutoff:
                p.unlink(missing_ok=True)
                continue
            total += st_p.st_size
        while total > budget and files:
            p = files.pop(0)
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            p.unlink(missing_ok=True)
            total -= sz

    from sd_guard import get_sd_guard_cfg, thresholds_for_path

    free_gb = shutil.disk_usage(str(cfg.recordings_dir)).free / 1024**3
    sd_cfg = thresholds_for_path(Path(cfg.recordings_dir), get_sd_guard_cfg(cfg.raw))
    if free_gb < sd_cfg["stop_gb"]:
        log(f"WARNUNG: SD kritisch – nur noch {free_gb:.1f} GB frei (Stopp < {sd_cfg['stop_gb']:.1f} GB)")
    elif free_gb < sd_cfg["warn_gb"]:
        log(f"WARNUNG: SD knapp – {free_gb:.1f} GB frei (Warnung < {sd_cfg['warn_gb']:.1f} GB)")


def _protected_restore_days() -> set[tuple[str, str]]:
    """Aktive Tages-Restores (relay, day) die Cleanup nicht löschen darf."""
    try:
        from day_restore import active_restores_payload

        payload = active_restores_payload()
        out: set[tuple[str, str]] = set()
        for e in payload.get("restores") or []:
            if isinstance(e, dict) and e.get("relay") and e.get("day"):
                out.add((str(e["relay"]), str(e["day"])))
        return out
    except Exception:
        return set()


def _drop_index_day(st: dict, rem: Optional[Remote], relay: str, day: str) -> None:
    """Tages-Index auf FTP und in upload_state entfernen (rec/ separat)."""
    known = st.setdefault("index", {})
    for key in list(known):
        if key == f"{relay}/{day}.json" or key.startswith(f"{relay}/{day}/"):
            if rem is not None:
                try:
                    rem.delete(f"data/{key}")
                except Exception:
                    pass
            del known[key]
    if rem is not None:
        try:
            rem.delete(f"data/{relay}/{day}.json")
        except Exception:
            pass
        try:
            rem.remove_tree(f"data/{relay}/{day}")
        except Exception:
            pass


def cleanup_remote(
    rem: Remote,
    st: dict,
    remote_days: int,
    max_files: int = 50_000,
    *,
    force: bool = False,
) -> None:
    """Alte Tage und ggf. Überschuss nach max. Dateianzahl löschen (standard: 1×/Tag)."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not force and st.get("last_remote_cleanup") == today:
        return
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(remote_days)))).strftime(
        "%Y-%m-%d"
    )
    protected = _protected_restore_days()
    for relay in rem.list_dirs("rec"):
        for day in rem.list_dirs(f"rec/{relay}"):
            if day < cutoff and (relay, day) not in protected:
                rem.remove_tree(f"rec/{relay}/{day}")
                _drop_index_day(st, rem, relay, day)
                log(f"Server aufgeräumt (Alter): rec/{relay}/{day}")
    # Verwaiste Index-Tage ohne rec/ (z. B. nach manueller Löschung / älterem Cleanup)
    for relay in rem.list_dirs("data"):
        if relay in ("archive_days.json", "restores.json", "relays.json", "station.json"):
            continue
        for name in rem.list_dirs(f"data/{relay}"):
            # Stundenordner heißen YYYY-MM-DD
            day = name
            if len(day) == 10 and day < cutoff and (relay, day) not in protected:
                _drop_index_day(st, rem, relay, day)
                log(f"Server aufgeräumt (Index): data/{relay}/{day}")
        # day.json-Dateien: list_dirs sieht Ordner; Dateien über known
    known = st.setdefault("index", {})
    for key in list(known):
        parts = key.split("/")
        if len(parts) >= 2 and parts[1].endswith(".json"):
            day = parts[1][:-5]
            relay = parts[0]
            if len(day) == 10 and day < cutoff and (relay, day) not in protected:
                _drop_index_day(st, rem, relay, day)
                log(f"Server aufgeräumt (Index): data/{key}")

    # Max. Dateianzahl: älteste Tagesordner entfernen, bis unter Limit
    if max_files > 0:
        counts: list[tuple[str, str, int, str]] = []
        total = 0
        for relay in rem.list_dirs("rec"):
            for day in rem.list_dirs(f"rec/{relay}"):
                rel = f"rec/{relay}/{day}"
                try:
                    n = sum(
                        1
                        for name, facts in rem.ftp.mlsd(rem.path(rel), facts=["type"])
                        if facts.get("type") == "file" and name.endswith(".mp3")
                    )
                except Exception:
                    n = 0
                counts.append((day, rel, n, relay))
                total += n
        counts.sort(key=lambda t: t[0])  # älteste Tage zuerst
        if total > max_files:
            for day, rel, n, relay in counts:
                if total <= max_files:
                    break
                if (relay, day) in protected:
                    continue
                rem.remove_tree(rel)
                total -= n
                log(f"Server aufgeräumt (Anzahl): {rel} (−{n} MP3)")

    st["last_remote_cleanup"] = today
    st["restore_meta_resync"] = True
    save_state(st)


def queue_ftp_retention_window(cfg: AppConfig, st: dict, *, remote_days: int) -> int:
    """Lokale Aufnahmen im remote_days-Fenster für FTP auf pending setzen (ein SQL-Statement)."""
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    if "ftp" not in enabled:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, remote_days))).strftime("%Y-%m-%d")
    return db.requeue_ftp_window(cutoff)


def enrich_index_from_archive_window(
    cfg: AppConfig,
    index_dir: Path,
    *,
    remote_days: int,
) -> int:
    """
    Index-Tage im FTP-Fenster von USB/NAS in den lokalen Index nachziehen.

    build_index kennt nur die SD – Tage nur auf der Platte (aber noch im
    remote_days-Fenster) würden sonst online fehlen (Kalender nicht blau).
    """
    from player_sources import fs_roots

    roots = fs_roots(cfg.raw)
    if not roots or not index_dir:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(remote_days)))).strftime(
        "%Y-%m-%d"
    )
    day_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    n = 0
    touched: set[str] = set()

    def _copy_file(src: Path, dest: Path) -> bool:
        nonlocal n
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Nur fehlende Tage auffüllen: vorhandene Index-Dateien stammen vom SD-Index
            # und sind maßgeblich (USB/NAS-Kopien können älter sein, CIFS-mtime ist
            # nach dem Überschreiben unzuverlässig).
            if dest.is_file():
                return False
            tmp = dest.with_name(dest.name + ".tmp")
            shutil.copy2(src, tmp)
            tmp.replace(dest)
            n += 1
            return True
        except OSError:
            return False

    for _name, root in roots:
        data = root / "data"
        if not data.is_dir():
            continue
        for relay_dir in data.iterdir():
            if not relay_dir.is_dir():
                continue
            relay = relay_dir.name
            for path in relay_dir.iterdir():
                if path.is_file() and path.name.endswith(".json") and not path.name.endswith(".tmp"):
                    day = path.name[:-5]
                    if not day_re.match(day) or day < cutoff:
                        continue
                    if _copy_file(path, index_dir / relay / path.name):
                        touched.add(relay)
                elif path.is_dir() and day_re.match(path.name) and path.name >= cutoff:
                    for hour in path.glob("*.json"):
                        if hour.name.endswith(".tmp"):
                            continue
                        if _copy_file(hour, index_dir / relay / path.name / hour.name):
                            touched.add(relay)

    # days.json wie build_index: bisherige Tage (inkl. SD-Tage vor cutoff) + Fenster-Tage
    from json_index import rewrite_days_json

    keep: dict[str, set[str]] = {}
    for relay_dir in index_dir.iterdir():
        if not relay_dir.is_dir():
            continue
        try:
            cur = json.loads((relay_dir / "days.json").read_text(encoding="utf-8"))
            keep[relay_dir.name] = {str(d) for d in (cur.get("days") or [])}
        except (OSError, ValueError, AttributeError):
            pass
    touched |= rewrite_days_json(index_dir, cutoff, keep=keep)
    return n


def prune_local_index_outside_window(index_dir: Path, remote_days: int) -> int:
    """Lokale Index-Tage außerhalb remote_days entfernen (nach Verkleinern)."""
    if not index_dir.is_dir():
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(remote_days)))).strftime(
        "%Y-%m-%d"
    )
    day_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    n = 0
    for relay_dir in list(index_dir.iterdir()):
        if not relay_dir.is_dir():
            continue
        for p in list(relay_dir.iterdir()):
            day = p.name[:10]
            if not day_re.match(day) or day >= cutoff:
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            n += 1
        # days.json neu aus Rest schreiben
        day_set: set[str] = set()
        hours: dict[str, list[str]] = {}
        for p in relay_dir.iterdir():
            if p.is_file() and p.name.endswith(".json") and day_re.match(p.name[:-5]):
                day = p.name[:-5]
                if day >= cutoff:
                    day_set.add(day)
                    try:
                        payload = json.loads(p.read_text(encoding="utf-8"))
                        hs = payload.get("hours") or {}
                        if isinstance(hs, dict):
                            hours[day] = sorted(str(h) for h in hs.keys())
                    except (OSError, json.JSONDecodeError):
                        hours.setdefault(day, [])
            elif p.is_dir() and day_re.match(p.name) and p.name >= cutoff:
                day_set.add(p.name)
                hours[p.name] = sorted(f.stem for f in p.glob("??.json") if f.is_file())
        day_list = sorted(day_set)
        dest = relay_dir / "days.json"
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "relay_id": relay_dir.name,
                    "days": day_list,
                    "hours": {d: hours.get(d) or [] for d in day_list},
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        tmp.replace(dest)
    return n


def apply_remote_days_change(cfg: AppConfig, *, remote_days: int) -> dict[str, int]:
    """
    Zuverlässiger Wechsel der FTP-Aufbewahrung:
      - Verkleinern: sofort FTP+Index aufräumen, Archiv-Tage rot
      - Vergrößern: Index aus USB/NAS, Aufnahmen aus Archiv nach FTP, Kalender blau
    """
    from day_restore import clear_restores_in_window, publish_restore_meta
    from player_sources import preferred_fs_root

    st = load_state()
    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(remote_days)))).strftime(
        "%Y-%m-%d"
    )

    # Kein Massen-Requeue der SD (würde Tausende Pending erzeugen).
    # Fehlende Tage kommen aus USB/NAS via archive_window_reupload.
    n_q = 0
    n_prune = prune_local_index_outside_window(index_dir, remote_days)
    try:
        build_index(cfg)
    except Exception as exc:  # noqa: BLE001
        log(f"Index-Build bei Aufbewahrungswechsel: {exc}")
    n_idx = enrich_index_from_archive_window(cfg, index_dir, remote_days=remote_days)
    n_clr = clear_restores_in_window(remote_days, log=log)

    # Gesamten öffentlichen Index neu spiegeln
    st["index"] = {}
    st.pop("last_remote_cleanup", None)
    st["restore_meta_resync"] = True

    # Archiv-Fenster nach FTP (USB bevorzugt, sonst NAS) – Upload-Dienst setzt fort
    pref = preferred_fs_root(cfg.raw)
    if pref is not None:
        st["archive_window_reupload"] = {
            "source": pref[0],
            "remote_days": int(remote_days),
            "min_day": cutoff,
            "cursor": "",
            "queued_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        log(f"Archiv→FTP Fenster ab {cutoff} vorgemerkt ({pref[0]})")
    save_state(st)

    n_clean = 0
    n_ftp = 0
    try:
        rem = Remote(load_cred())
        rem.__enter__()
        try:
            # Sofort Alters-Cleanup (ohne teuren max_files-Scan im Web-Request)
            cleanup_remote(rem, st, remote_days, max_files=0, force=True)
            n_clean = 1
            enrich_index_from_archive_window(cfg, index_dir, remote_days=remote_days)
            # Nur Übersichten + geänderte Tage anstoßen, nicht den ganzen Index neu hashen
            known = st.setdefault("index", {})
            for key in list(known):
                if key.endswith("days.json") or key in (
                    "archive_days.json",
                    "restores.json",
                    "relays.json",
                    "station.json",
                ):
                    del known[key]
            n_ftp = sync_public_index(rem, index_dir, st, cfg)
            publish_restore_meta(rem, cfg.raw, index_dir, remote_days)
            st["restore_meta_resync"] = False
            save_state(st)
            # Archiv→FTP läuft bewusst im Upload-Dienst (nicht im Web-Request)
            if st.get("archive_window_reupload"):
                log("Archiv→FTP Fenster läuft im Upload-Dienst weiter")
        finally:
            rem.__exit__(None, None, None)
    except Exception as exc:  # noqa: BLE001
        log(f"FTP nach Aufbewahrungswechsel: {exc}")
        queue_restore_meta_resync(force_cleanup=True)

    return {
        "queued": n_q,
        "index_files": n_idx,
        "pruned": n_prune,
        "restores_cleared": n_clr,
        "ftp_index": n_ftp,
        "ftp_cleaned": n_clean,
        "archive_files": 0,
        "archive_pending": 1 if load_state().get("archive_window_reupload") else 0,
    }


def queue_archive_days_for_ftp(
    cfg: AppConfig,
    st: dict,
    root: Path,
    *,
    remote_days: int,
) -> int:
    """Fehlende Tage im Fenster aus Archiv-rec/ als Restore-Pending vormerken (day_restore queue)."""
    from day_restore import enqueue_jobs

    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, remote_days))).strftime("%Y-%m-%d")
    jobs = []
    rec = root / "rec"
    if not rec.is_dir():
        return 0
    for relay_dir in rec.iterdir():
        if not relay_dir.is_dir():
            continue
        for day_dir in relay_dir.iterdir():
            if not day_dir.is_dir():
                continue
            day = day_dir.name
            if day < cutoff:
                continue
            if not any(day_dir.glob("*.mp3")):
                continue
            jobs.append({"relay": relay_dir.name, "day": day, "ip_hash": "onboard", "created_at": ""})
    return enqueue_jobs(jobs)


def reupload_ftp_from_archive(
    cfg: AppConfig,
    root: Path,
    rem: Remote,
    *,
    limit: int = 5000,
    min_day: str = "",
    after_key: str = "",
) -> tuple[int, str, bool]:
    """
    Direkt aus <root>/rec/ nach FTP.
    min_day: nur Tage >= min_day (FTP-Fenster).
    after_key: Resume nach 'relay/day' (exklusiv).
    Rückgabe: (Dateien, letzter_key, fertig).
    """
    n = 0
    last_key = after_key or ""
    rec = root / "rec"
    if not rec.is_dir():
        return 0, last_key, True
    day_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    for relay_dir in sorted(rec.iterdir()):
        if not relay_dir.is_dir():
            continue
        for day_dir in sorted(relay_dir.iterdir()):
            if not day_dir.is_dir() or not day_re.match(day_dir.name):
                continue
            if min_day and day_dir.name < min_day:
                continue
            key = f"{relay_dir.name}/{day_dir.name}"
            if after_key and key <= after_key:
                continue
            if n >= limit:
                return n, last_key, False
            remote_dir = f"rec/{relay_dir.name}/{day_dir.name}"
            rem.ensure_dir(remote_dir)
            # Bereits vorhandene Remote-Dateien (Name→Größe) überspringen
            remote_sizes: dict[str, int] = {}
            try:
                for name, facts in rem.ftp.mlsd(rem.path(remote_dir), facts=["type", "size"]):
                    if facts.get("type") == "file":
                        try:
                            remote_sizes[name] = int(facts.get("size") or -1)
                        except ValueError:
                            remote_sizes[name] = -1
            except Exception:
                remote_sizes = {}
            for f in sorted(day_dir.iterdir()):
                if not f.is_file() or f.name.endswith(".tmp"):
                    continue
                if n >= limit:
                    return n, last_key, False
                try:
                    local_sz = f.stat().st_size
                except OSError:
                    continue
                if remote_sizes.get(f.name) == local_sz:
                    continue
                rem.put(f, f"{remote_dir}/{f.name}", atomic=True)
                n += 1
            last_key = key
    return n, last_key, True


def count_archive_recordings(root: Path, name: Optional[str] = None) -> int:
    """MP3-Anzahl auf USB/NAS: aus dem Archiv-Katalog (DB); Dateiscan nur als Notlösung."""
    if name and db.archive_scanned(name):
        return db.archive_count(name)
    rec = root / "rec"
    if not rec.is_dir():
        return 0
    return sum(1 for p in rec.rglob("*.mp3") if p.is_file())


FS_RETENTION_MIN_S = 3600
FS_INDEX_RETRY_S = 60
HOUSEKEEPING_MIN_S = 600


def _fs_retention_if_due(cfg: AppConfig, storage: dict) -> None:
    """USB/NAS-Retention höchstens stündlich (läuft über Archiv-Tage)."""
    now_ts = time.time()
    if now_ts - float(db.kv_get("fs_retention_ts", 0) or 0) < FS_RETENTION_MIN_S:
        return
    db.kv_set("fs_retention_ts", now_ts)
    try:
        from day_restore import cleanup_fs_retention
        from player_sources import fs_roots

        for name, root in fs_roots(cfg.raw):
            days = int((storage.get(name) or {}).get("retention_days") or 0)
            if days > 0:
                cleanup_fs_retention(root, days, log=log, name=name)
    except Exception as exc:  # noqa: BLE001
        log(f"FS-Retention: {exc}")


def _maybe_build_index(cfg: AppConfig, index_dir: Path, *, remote_days: Optional[int] = None) -> bool:
    """
    Voll-Index (aus der DB) nur bei Bedarf: Markierung, fehlendes relays.json oder einmal täglich.
    Neue Aufnahmen schreibt der Recorder inkrementell – ein Voll-Build je Zyklus ist unnötig.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    due = (
        bool(db.kv_get("index_rebuild_needed"))
        or not (index_dir / "relays.json").is_file()
        or db.kv_get("index_full_build_day") != today
    )
    if not due:
        return False
    if remote_days is None:
        remote_days = int((cfg.raw.get("retention") or {}).get("remote_days", 60))
    try:
        build_index(cfg)
        n_enr = enrich_index_from_archive_window(cfg, index_dir, remote_days=remote_days)
        if n_enr:
            log(f"Index aus Archiv-Fenster: {n_enr} Dateien nachgezogen")
            db.request_full_index_sync()
    except Exception as exc:  # noqa: BLE001
        log(f"Index-Build: {exc}")
        return False
    db.kv_del("index_rebuild_needed")
    db.kv_set("index_full_build_day", today)
    return True


def _fs_index_sync(cfg: AppConfig, enabled: list[str], index_dir: Path) -> None:
    """Index nach USB/NAS: nur geänderte Dateien (index_dirty), täglich Voll-Abgleich."""
    if "usb" not in enabled and "nas" not in enabled:
        return
    try:
        from player_sources import fs_roots, sync_index_to_fs
    except Exception as exc:  # noqa: BLE001
        log(f"Index -> USB/NAS: {exc}")
        return
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now_ts = time.time()
    for name, root in fs_roots(cfg.raw):
        if name not in enabled:
            continue
        full = db.full_index_requested(name) or db.kv_get(f"index_fs_full_day:{name}") != today
        dirty = [] if full else db.take_index_dirty(name, limit=20000)
        if not full and not dirty:
            continue
        if now_ts - float(db.kv_get(f"index_fs_retry:{name}", 0) or 0) < FS_INDEX_RETRY_S:
            continue
        try:
            if full:
                before = db.take_index_dirty(name, limit=50000)
                n = sync_index_to_fs(index_dir, root)
                db.clear_index_dirty(name, before)
                db.clear_full_index_request(name)
                db.kv_set(f"index_fs_full_day:{name}", today)
            else:
                n = sync_index_to_fs(index_dir, root, rels=dirty)
                db.clear_index_dirty(name, dirty)
            if n:
                log(f"Index -> {name}: {n} Dateien")
        except Exception as exc:  # noqa: BLE001
            db.kv_set(f"index_fs_retry:{name}", now_ts)
            log(f"Index -> {name} fehlgeschlagen: {exc}")


def _housekeeping(cfg: AppConfig) -> None:
    """Sicherheitsnetz + Hintergrundmigration: nie schwer, höchstens alle 10 Min / in kleinen Chargen."""
    now_ts = time.time()
    root = Path(cfg.recordings_dir)
    try:
        if db.has_flat_rows():
            n = db_migrate.move_flat_batch(root, limit=1500, max_seconds=6.0)
            if n:
                log(f"Layout: {n} Aufnahmen in relay/tag einsortiert")
    except Exception as exc:  # noqa: BLE001
        log(f"Layout-Migration: {exc}")
    if now_ts - float(db.kv_get("db_backup_check_ts", 0) or 0) >= 300:
        db.kv_set("db_backup_check_ts", now_ts)
        try:
            import db_backup

            db_backup.maybe_backup(cfg.raw)
        except Exception as exc:  # noqa: BLE001
            log(f"DB-Sicherung: {exc}")
    if now_ts - float(db.kv_get("archive_check_ts", 0) or 0) >= 300:
        db.kv_set("archive_check_ts", now_ts)
        try:
            from storage_sync import ensure_archive_scanned

            started = ensure_archive_scanned(cfg.raw)
            if started:
                log(f"Archiv-Katalog: Einlesen gestartet ({', '.join(started)})")
        except Exception as exc:  # noqa: BLE001
            log(f"Archiv-Katalog: {exc}")
    if now_ts - float(db.kv_get("rescan_recent_ts", 0) or 0) >= HOUSEKEEPING_MIN_S:
        db.kv_set("rescan_recent_ts", now_ts)
        try:
            n = db_migrate.rescan_recent(root)
            if n:
                log(f"Katalog: {n} nicht registrierte Aufnahmen nachgetragen")
        except Exception as exc:  # noqa: BLE001
            log(f"Katalog-Rescan: {exc}")


def run_once(cfg: AppConfig, cred: dict) -> None:
    st = load_state()
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    db.sync_enabled_targets(enabled)
    ret = cfg.raw.get("retention", {})
    local_days = int(ret.get("local_days", 7))
    remote_days = int(ret.get("remote_days", 60))
    max_files = int(ret.get("remote_max_files", 50_000))
    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))

    cleanup_local(cfg, st, local_days, remote_days)

    # Config-Bundle auf USB/NAS nachziehen
    try:
        from storage_backup import mirror_if_stale

        mirrored = mirror_if_stale(cfg.raw)
        if mirrored:
            log(f"Config-Backup aktualisiert: {', '.join(mirrored)}")
    except Exception as exc:  # noqa: BLE001
        log(f"Config-Backup: {exc}")

    # Wartende Zustellungen aus der DB (indizierte Zählung – kein Scan)
    ordered = None
    need_any = False
    pending_counts = {}
    for t in enabled:
        n_pend = db.pending_count(t)
        pending_counts[t] = n_pend
        if n_pend:
            need_any = True
    if need_any:
        log(
            "Warteschlange: "
            + ", ".join(f"{t}={pending_counts[t]}" for t in enabled)
        )

    ftp_on = "ftp" in enabled
    from player_sources import get_player_cfg

    pl = get_player_cfg(cfg.raw or {})
    site_filter = lambda rel: site_rel_allowed(rel, pl)
    site_sig = st.setdefault("site_sig", {})
    index_sig = st.setdefault("index_sig", {})
    # Einmalig nach Code-Upgrade: Sig-Cache aus vorhandenem SHA-Stand füllen
    warmed = 0
    warmed += warm_sigs(SITE_DIR, st.get("site") or {}, site_sig, filter_fn=site_filter)
    warmed += warm_sigs(index_dir, st.get("index") or {}, index_sig)
    if warmed:
        save_state(st)

    site_files = [p for p in _tree_files(SITE_DIR) if site_filter(p.relative_to(SITE_DIR).as_posix())]
    # Dirty-Check über mtime+size – kein SHA256 über den ganzen Baum jede Runde
    site_hash_dirty = bool(site_files) and tree_dirty(
        SITE_DIR, st.get("site") or {}, site_sig, filter_fn=site_filter
    )
    # Erstaktivierung / Update / geänderte Dateien auf dem Pi
    need_site = ftp_on and bool(site_files) and (
        bool(st.get("site_resync")) or site_hash_dirty or not st.get("site")
    )
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    need_search_export = False
    if ftp_on:
        try:
            from transcript_search_export import search_export_needed

            need_search_export = bool(search_export_needed(cfg))
        except Exception:
            need_search_export = False
    index_dirty = ftp_on and (
        db.has_index_dirty("ftp")
        or db.full_index_requested("ftp")
        or st.get("index_full_verified_day") != today_utc
        or need_search_export
    )
    need_cleanup = ftp_on and (
        st.get("last_remote_cleanup") != datetime.now(timezone.utc).strftime("%Y-%m-%d")
    )
    need_purge = ftp_on and (bool(st.get("ftp_purge")) or bool(st.get("ftp_purge_days")))
    need_window_reup = ftp_on and isinstance(st.get("archive_window_reupload"), dict)
    need_archive_reup = ftp_on and isinstance(st.get("archive_reupload"), dict)
    need_restore_meta = bool(st.get("restore_meta_resync"))
    need_restore = False
    need_sync = False
    if not (
        need_any
        or need_site
        or index_dirty
        or need_cleanup
        or need_purge
        or need_restore
        or need_restore_meta
        or need_sync
        or need_archive_reup
        or need_window_reup
    ):
        # USB/NAS-Retention höchstens stündlich prüfen
        _fs_retention_if_due(cfg, storage)
        _maybe_build_index(cfg, index_dir)
        _fs_index_sync(cfg, enabled, index_dir)
        _housekeeping(cfg)
        save_state(st)  # Sig-Cache / Warm-Ups persistieren
        return

    rem: Optional[Remote] = None
    try:
        # 1) USB/HDD → 2) NAS zuerst – ohne auf FTP-Connect zu warten
        #    (sonst bleiben NAS und FTP optisch gleich lange „offen“)
        fs_total = 0
        for batch in range(FS_CATCHUP_BATCHES):
            n_fs = deliver_fs_pending(cfg, st, enabled)
            fs_total += n_fs
            if n_fs == 0:
                break
            if batch == 0 or (batch + 1) % 2 == 0:
                log(f"USB/NAS-Batch {batch + 1}: {n_fs} Zustellungen (Summe {fs_total})")

        need_ftp_work = ftp_on and (
            need_any
            or need_site
            or index_dirty
            or need_cleanup
            or need_purge
            or need_restore
            or need_restore_meta
            or need_window_reup
            or need_archive_reup
        )
        if need_ftp_work:
            try:
                rem = Remote(cred)
                rem.__enter__()
            except Exception as exc:  # noqa: BLE001
                log(f"FTP nicht erreichbar: {exc} – USB/NAS sind bereits versucht")
                rem = None

        now_ts = time.time()
        # 3) FTP danach – Reconcile/MLSD darf die Queue nicht blockieren
        n_ftp = deliver_ftp_pending(cfg, st, rem, enabled)
        ftp_still = bool(rem is not None and db.any_open(["ftp"]))
        if ftp_still:
            n_ftp += deliver_ftp_pending(cfg, st, rem, enabled)
            ftp_left = db.pending_count("ftp")
            ftp_still = ftp_left > 0
        else:
            ftp_left = 0

        # Bei FTP-Rückstau: kein Abgleich, kein Index/Seite – nächster Zyklus sofort
        if ftp_still:
            log(f"FTP-Rückstau ({ftp_left} offen) – Index/Seite/Abgleich im nächsten Durchgang")
            save_state(st)
            return

        if n_ftp:
            pending_counts["ftp"] = 0

        # Remote-Missing-Abgleich nur bei leerer FTP-Queue (MLSD ist teuer)
        last_rec = float(st.get("last_ftp_reconcile_ts") or 0)
        if rem is not None and (now_ts - last_rec) >= FTP_RECONCILE_MIN_S:
            try:
                n_rq = reconcile_ftp_missing(cfg, st, rem)
                st["last_ftp_reconcile_ts"] = now_ts
                save_state(st)
                if n_rq:
                    deliver_ftp_pending(cfg, st, rem, enabled)
            except Exception as exc:  # noqa: BLE001
                log(f"FTP-Abgleich übersprungen: {exc}")

        if "usb" in enabled or "nas" in enabled:
            _maybe_build_index(cfg, index_dir)
            _fs_index_sync(cfg, enabled, index_dir)

        if rem is not None and need_site:
            reason = st.get("site_resync_reason") or ""
            from player_sources import get_player_cfg

            pl = get_player_cfg(cfg.raw or {})
            try:
                from player_access import apply_access_protection_to_site

                apply_access_protection_to_site(pl)
            except Exception as exc:  # noqa: BLE001
                log(f"Player-Auth/.htaccess: {exc}")
            if pl.get("publish_site") or pl.get("publish_embeds"):
                n_site = sync_tree(
                    rem,
                    SITE_DIR,
                    "",
                    st["site"],
                    atomic=True,
                    filter_fn=lambda rel: site_rel_allowed(rel, pl),
                    known_sig=st.setdefault("site_sig", {}),
                )
            else:
                n_site = 0
                log("Seiten-Sync übersprungen (publish_site und publish_embeds aus)")
            st["site_resync"] = False
            st.pop("site_resync_reason", None)
            save_state(st)
            try:
                write_site_manifest()
            except Exception as exc:  # noqa: BLE001
                log(f"Site-Manifest: {exc}")
            if n_site or reason:
                log(
                    f"Seite: {n_site} Dateien aktualisiert"
                    + (f" ({reason})" if reason else "")
                )

        if rem is not None:
            if db.any_open(["ftp"]):
                log("Neue FTP-Aufnahmen während des Uploads – Index im nächsten Durchgang")
            else:
                _maybe_build_index(cfg, index_dir, remote_days=remote_days)
                try:
                    from transcript_search_export import (
                        SEARCH_DB_NAME,
                        ensure_search_export,
                        search_export_needed,
                    )

                    if search_export_needed(cfg):
                        ensure_search_export(cfg)
                        db.mark_index_dirty(SEARCH_DB_NAME, ("ftp",))
                except Exception as exc:  # noqa: BLE001
                    log(f"Search-Export: {exc}")
                n_idx = sync_public_index(rem, index_dir, st, cfg)
                save_state(st)
                if n_idx:
                    log(f"Index: {n_idx} Dateien aktualisiert")
                # Remote-Transkript: Sidecars nachreichen (MP3 war schon ohne Text online)
                try:
                    from transcripts import transcript_cfg, transcript_mode

                    tcfg = transcript_cfg(cfg.raw)
                    if (
                        bool(tcfg.get("enabled"))
                        and transcript_mode(tcfg) == "remote"
                        and (now_ts - float(st.get("last_tr_ftp_catchup_ts") or 0)) >= 120
                    ):
                        from transcript_worker import catchup_ftp_sidecars

                        since = (
                            datetime.now(timezone.utc) - timedelta(hours=6)
                        ).strftime("%Y-%m-%dT%H:%M:%SZ")
                        stats = catchup_ftp_sidecars(
                            Path(cfg.recordings_dir),
                            cfg.raw,
                            limit=40,
                            write_missing=True,
                            update_index=True,
                            since_utc=since,
                        )
                        st["last_tr_ftp_catchup_ts"] = now_ts
                        save_state(st)
                        if stats.get("uploaded") or stats.get("written"):
                            log(
                                "Transkript-FTP-Nachzug: "
                                f"uploaded={stats.get('uploaded')} written={stats.get('written')}"
                            )
                except Exception as exc:  # noqa: BLE001
                    log(f"Transkript-FTP-Nachzug: {exc}")
                cleanup_remote(rem, st, remote_days, max_files=max_files)

            # USB/NAS Aufbewahrung (rollierend) – höchstens stündlich
            _fs_retention_if_due(cfg, storage)

        # NAS↔USB Sync: auch bei Live-Betrieb (explizit vom Nutzer), Fortschritt in State-Datei
        live_open = sum(pending_counts.get(t, 0) for t in enabled)
        try:
            from storage_sync import get_sync_progress, process_pending_sync

            cur = get_sync_progress(with_archive=False)
            if cur.get("pending") or cur.get("running"):
                if not cur.get("running"):
                    prog = process_pending_sync(cfg.raw)
                    if prog and prog.get("message"):
                        log(str(prog.get("message")))
                else:
                    log(str(cur.get("message") or "Archiv-Sync läuft…"))
        except Exception as exc:  # noqa: BLE001
            log(f"Archiv-Sync: {exc}")

        # Manueller Archiv-Reupload (Sicherung) – nach Live
        if rem is not None and live_open == 0 and isinstance(st.get("archive_reupload"), dict):
            try:
                from player_sources import fs_roots

                job = st.get("archive_reupload") or {}
                src = str(job.get("source") or "")
                roots = {n: r for n, r in fs_roots(cfg.raw)}
                if src in roots:
                    n, _cur, _done = reupload_ftp_from_archive(
                        cfg, roots[src], rem, limit=800
                    )
                    log(f"Archiv-Reupload ({src}): {n} Dateien")
                st.pop("archive_reupload", None)
                save_state(st)
            except Exception as exc:  # noqa: BLE001
                log(f"Archiv-Reupload: {exc}")

        # FTP-Fenster aus Archiv nachziehen (nach remote_days-Wechsel).
        # Auch bei leichtem Live-Rückstau – sonst hängt der Job ewig.
        if rem is not None and isinstance(st.get("archive_window_reupload"), dict):
            try:
                from player_sources import fs_roots

                job = dict(st.get("archive_window_reupload") or {})
                src = str(job.get("source") or "")
                roots = {n: r for n, r in fs_roots(cfg.raw)}
                min_day = str(job.get("min_day") or "")
                if not min_day:
                    min_day = (
                        datetime.now(timezone.utc)
                        - timedelta(days=max(0, int(job.get("remote_days") or remote_days)))
                    ).strftime("%Y-%m-%d")
                if src in roots:
                    n, cursor, done = reupload_ftp_from_archive(
                        cfg,
                        roots[src],
                        rem,
                        limit=1200,
                        min_day=min_day,
                        after_key=str(job.get("cursor") or ""),
                    )
                    if done:
                        st.pop("archive_window_reupload", None)
                        log(f"Archiv→FTP Fenster fertig ({n} Dateien)")
                        # Index final spiegeln
                        try:
                            build_index(cfg)
                            enrich_index_from_archive_window(
                                cfg, index_dir, remote_days=remote_days
                            )
                            st["index"] = {}
                            n_idx = sync_public_index(rem, index_dir, st, cfg)
                            from day_restore import (
                                clear_restores_in_window,
                                publish_restore_meta,
                            )

                            clear_restores_in_window(remote_days, log=log)
                            publish_restore_meta(rem, cfg.raw, index_dir, remote_days)
                            if n_idx:
                                log(f"Index nach Fenster-Upload: {n_idx} Dateien")
                        except Exception as exc:  # noqa: BLE001
                            log(f"Index nach Fenster-Upload: {exc}")
                    else:
                        job["cursor"] = cursor
                        st["archive_window_reupload"] = job
                        log(f"Archiv→FTP Fenster: {n} Dateien, weiter ab {cursor}")
                    save_state(st)
                else:
                    st.pop("archive_window_reupload", None)
                    save_state(st)
                    log(f"Archiv→FTP abgebrochen: Quelle {src} nicht gemountet")
            except Exception as exc:  # noqa: BLE001
                log(f"Archiv→FTP Fenster: {exc}")

        # Online-Player-Anmeldungen (klein) – auch bei Live-Upload abholen
        if rem is not None:
            try:
                from login_events import import_login_events

                import_login_events(rem, log=log)
            except Exception as exc:  # noqa: BLE001
                log(f"Login-Events: {exc}")

        # Tages-Restore-Meta immer veröffentlichen (auch bei Live-Upload)
        # Restore-Jobs nur wenn kein Live-Rückstau
        try:
            from day_restore import (
                day_restore_enabled,
                expire_restores,
                fetch_inbox_jobs,
                enqueue_jobs,
                process_one_restore,
                publish_restore_meta,
                write_restore_meta_local,
            )

            if day_restore_enabled(cfg.raw):
                if rem is not None and live_open == 0:
                    jobs = fetch_inbox_jobs(rem)
                    if jobs:
                        nq = enqueue_jobs(jobs)
                        if nq:
                            log(f"Restore-Inbox: {nq} Aufträge übernommen")
                    process_one_restore(cfg.raw, rem, log=log)
                    expire_restores(cfg.raw, rem, remote_days, log=log)
                # Meta nur bei Bedarf oder max. 1×/Stunde im Idle – nicht jede Upload-Runde
                now_ts = time.time()
                due_periodic = (now_ts - float(st.get("restore_meta_last_ts") or 0)) >= 3600.0
                do_meta = bool(
                    need_restore_meta
                    or st.get("restore_meta_resync")
                    or (live_open == 0 and due_periodic)
                )
                if do_meta and rem is not None:
                    arch = publish_restore_meta(rem, cfg.raw, index_dir, remote_days)
                    st["restore_meta_resync"] = False
                    st["restore_meta_last_ts"] = now_ts
                    save_state(st)
                    n_arch = sum(len(v) for v in (arch.get("days") or {}).values())
                    log(f"Restore-Meta: {n_arch} Archiv-Tage veröffentlicht (remote_days={remote_days})")
                elif do_meta:
                    write_restore_meta_local(index_dir, cfg.raw, remote_days)
                    st["restore_meta_last_ts"] = now_ts
                    save_state(st)
                    log("Restore-Meta lokal geschrieben (FTP offline)")
        except Exception as exc:  # noqa: BLE001
            log(f"Tages-Restore: {exc}")
    finally:
        if rem is not None:
            rem.__exit__(None, None, None)


def main() -> int:
    ap = argparse.ArgumentParser(description="FTP-Upload für WebSDR")
    ap.add_argument("--once", action="store_true", help="nur ein Durchgang")
    ap.add_argument("--reupload-waveforms", action="store_true",
                    help="Waveforms aller hochgeladenen Aufnahmen erneut übertragen und beenden")
    args = ap.parse_args()

    lock_fh = LOCK_PATH.open("w")

    if args.reupload_waveforms:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        with Remote(load_cred()) as rem:
            reupload_waveforms(rem, load_config(), load_state())
        return 0
    configure_logging("UPLOAD", load_config().raw)
    try:
        import db_backup

        heal = db_backup.auto_heal(load_config())
        if heal:
            log(heal)
        if db_migrate.migrate_if_needed(load_config()):
            db_backup.backup_now(load_config().raw, tag="postmigrate")
    except Exception as exc:  # noqa: BLE001
        log(f"Datenbank-Start fehlgeschlagen: {exc}")
        return 1
    try:
        from live_publish import start_publisher

        start_publisher()
    except Exception as exc:  # noqa: BLE001
        log(f"Live-Publisher nicht gestartet: {exc}")
    try:
        from notify_telegram import start_monitor

        start_monitor()
    except Exception as exc:  # noqa: BLE001
        log(f"Benachrichtigungs-Wächter nicht gestartet: {exc}")
    storage0 = get_storage(load_config().raw)
    log(f"Aktive Speicherziele: {', '.join(enabled_targets(storage0)) or '(keine)'}")
    cred0 = load_cred()
    if (storage0.get("ftp") or {}).get("enabled", True):
        log(
            f"FTP: {'FTPS' if cred0.get('secure', True) else 'FTP'}://"
            f"{cred0['host']}{cred0['remote_dir']}"
            f"{'' if cred0.get('verify_tls', True) else ' (TLS ohne Zertifikatsprüfung)'}"
        )

    backoff = 0
    last_activity = 0.0
    progress = ProgressWatch()
    # Offene Queue ohne erfolgreichen Durchlauf → Exit, systemd startet neu
    stall_limit_s = 1800.0

    def _upload_healthy() -> bool:
        # Kein Ziel / leere Queue: idle ok. Sonst Stall → kein Ping → systemd neu.
        try:
            st = get_storage(load_config().raw)
            en = enabled_targets(st)
            if not en or not db.any_open(en):
                return True
        except Exception:  # noqa: BLE001
            return True
        return progress.idle_s() < stall_limit_s

    pinger = WatchdogPinger(healthy=_upload_healthy, name="upload-watchdog")
    sd_ready()
    pinger.start()
    try:
        while True:
            cfg = load_config()
            cred = load_cred()
            maybe_cleanup(3600.0)
            storage = get_storage(cfg.raw)
            up = cfg.raw.get("upload", {})
            interval = float(up.get("interval_s", 20))
            # Legacy: upload.enabled=false schaltet nur FTP ab, wenn storage.ftp fehlt
            if not enabled_targets(storage):
                progress.mark()
                if args.once:
                    return 0
                time.sleep(interval)
                continue
            if time.time() - last_activity > 600:
                last_activity = time.time()
                try:
                    from json_index import write_activity_json
                    from player_sources import local_index_dir

                    write_activity_json(local_index_dir(cfg))
                except Exception as exc:  # noqa: BLE001
                    log(f"activity.json: {exc}")
            try:
                # Stall trotz offener Queue: lieber neu starten als ewig hängen
                if (
                    not args.once
                    and db.any_open(enabled_targets(storage))
                    and progress.idle_s() > stall_limit_s
                ):
                    idle = progress.idle_s()
                    log(
                        f"Upload stockt: offene Queue ohne Fortschritt seit "
                        f"{idle:.0f}s – Neustart"
                    )
                    try:
                        from notify_telegram import alert_restart

                        alert_restart(
                            "upload",
                            f"Offene Queue ohne Fortschritt seit {idle:.0f}s.",
                        )
                    except Exception:
                        pass
                    return 1
                fcntl.flock(lock_fh, fcntl.LOCK_EX)
                try:
                    run_once(cfg, cred)
                    progress.mark()
                finally:
                    fcntl.flock(lock_fh, fcntl.LOCK_UN)
                backoff = 0
            except Exception as exc:  # noqa: BLE001
                backoff = min(backoff * 2 or 30, 600)
                log(f"Fehler: {exc} – nächster Versuch in {backoff} s, Dateien bleiben lokal")
                if args.once:
                    return 1
                time.sleep(backoff)
                continue
            if args.once:
                return 0
            # Bei offener Warteschlange (USB/NAS/FTP) kürzer warten – nur State, kein Disk-Scan
            sleep_s = interval
            try:
                en_quick = enabled_targets(get_storage(cfg.raw))
                if db.any_open(en_quick):
                    sleep_s = min(interval, 5.0)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(sleep_s)
    finally:
        sd_stopping()
        pinger.stop()


if __name__ == "__main__":
    sys.exit(main())
