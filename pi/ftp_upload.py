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
import fcntl
import ftplib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app_log import configure_logging, get_logger, maybe_cleanup  # noqa: E402
from config_loader import AppConfig, expand_path, load_config  # noqa: E402
from ftp_creds import connect_ftp, load_cred  # noqa: E402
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


# ---------------------------------------------------------------- Zustand


def load_state() -> dict:
    try:
        st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    st.setdefault("recordings", {})  # stem -> {day, relay, targets{...}}
    st.setdefault("index", {})  # rel -> sha
    st.setdefault("site", {})  # rel -> sha
    st.setdefault("last_remote_cleanup", "")
    st.setdefault("ftp_purge", [])  # Kanal-IDs: nur online löschen (nicht USB/NAS)
    st.setdefault("site_resync", False)  # Player-Seite erzwingen (Installer/Updater)
    # Alte Einträge lazy beim Zugriff migrieren
    return st


def save_state(st: dict) -> None:
    # Eindeutiger Tmp-Name – parallele Läufe dürfen sich nicht die .tmp wegschlagen
    tmp = STATE_PATH.with_name(f"upload_state.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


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


def queue_site_resync(*, full: bool = False, reason: str = "") -> None:
    """
    Player-Seite (~/websdr/site) beim nächsten FTP-Lauf hochladen.
    full=True: alle Hashes verwerfen → kompletter Neuabgleich (Erstaktivierung).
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


# ---------------------------------------------------------------- FTP


class Remote:
    """Dünne Hülle um ftplib mit Ordner-Cache und atomarem Hochladen."""

    def __init__(self, cred: dict):
        self.cred = cred
        self.root = cred["remote_dir"].rstrip("/")
        self.ftp: Optional[ftplib.FTP] = None
        self._dirs: set[str] = set()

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
        """Existenz/Größe robust ermitteln (SIZE ist auf manchen Hostern unzuverlässig)."""
        sz = self.size(rel)
        if sz is not None:
            return int(sz)
        if "/" not in rel:
            parent, name = "", rel
        else:
            parent, name = rel.rsplit("/", 1)
        try:
            for n, facts in self.ftp.mlsd(self.path(parent), facts=["type", "size"]):
                if n == name and facts.get("type") == "file":
                    try:
                        return int(facts.get("size") or 0)
                    except (TypeError, ValueError):
                        return 0
        except ftplib.error_perm:
            pass
        return None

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


def pending_for_target(cfg: AppConfig, st: dict, target: str, enabled: list[str]) -> list[tuple[Path, dict]]:
    """Aufnahmen, die für ein Ziel noch zugestellt werden müssen."""
    out = []
    for meta_path, meta in iter_recording_metas(cfg.recordings_dir):
        mp3 = cfg.recordings_dir / (meta.get("filename") or f"{meta_path.stem}.mp3")
        if not mp3.is_file():
            continue
        entry = st["recordings"].get(meta_path.stem)
        if needs_delivery(entry, target, enabled):
            out.append((meta_path, meta))
    return out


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
    mp3 = cfg.recordings_dir / (meta.get("filename") or f"{meta_path.stem}.mp3")
    files = [mp3]
    wf = meta.get("waveform_file")
    if wf and (cfg.recordings_dir / wf).is_file():
        files.append(cfg.recordings_dir / wf)
    for f in files:
        rem.put(f, f"{rdir}/{f.name}", atomic=True)
    rem.put(meta_path, f"{rdir}/{meta_path.name}", atomic=True)
    # Nach dem Upload nochmals prüfen – sonst „completed“ ohne hörbare Datei
    got = rem.file_size(f"{rdir}/{mp3.name}")
    if got is None or got <= 0:
        raise IOError(f"MP3 nach Upload nicht auf dem Server: {rdir}/{mp3.name}")


def reconcile_ftp_missing(cfg: AppConfig, st: dict, rem: Remote, *, limit: int = 400) -> int:
    """
    completed am State, aber MP3 fehlt remote → wieder pending.
    Verhindert Online-Player mit 404 trotz „fertig“.
    """
    n = 0
    checked = 0
    # Tagesordner-Cache: ein MLSD pro Ordner statt SIZE je Datei
    listing_cache: dict[str, dict[str, int]] = {}

    def list_day(rdir: str) -> dict[str, int]:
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
            found = {}
        listing_cache[rdir] = found
        return found

    for stem, meta_path, meta in _collect_ordered_recordings(cfg):
        if checked >= limit:
            break
        entry = migrate_recording_entry(st["recordings"].get(stem) or {})
        ftp = (entry.get("targets") or {}).get("ftp") or {}
        if ftp.get("status") != "completed":
            continue
        checked += 1
        relay, day = _relay_day(meta)
        if not day:
            continue
        mp3_name = meta.get("filename") or f"{stem}.mp3"
        rdir = remote_recording_dir(relay, day)
        files = list_day(rdir)
        sz = files.get(mp3_name)
        if sz is not None and sz > 0:
            continue
        entry = mark_target(
            entry,
            "ftp",
            status="pending",
            error="remote missing – requeue",
        )
        st["recordings"][stem] = entry
        n += 1
    if n:
        save_state(st)
        log(f"FTP-Abgleich: {n} fehlende Dateien erneut in die Warteschlange")
    return n


# USB/NAS-Rückstau darf öffentliche FTP-Updates nicht blockieren.
# Pro Batch begrenzt; Catch-up macht mehrere Batches hintereinander.
FS_DELIVERIES_PER_RUN = 200
FS_CATCHUP_BATCHES = 6  # max. ~1200 Dateien pro run_once
FS_INDEX_SYNC_MIN_S = 300  # Index→USB/NAS während Rückstau höchstens alle 5 Min
FTP_DELIVERIES_PER_RUN = 50  # verhindert Endlosschleife ohne Index-Sync
STATE_SAVE_EVERY = 25


def _recording_sort_key(stem: str, meta: dict) -> str:
    return str(meta.get("start_utc") or stem)


def _collect_ordered_recordings(cfg: AppConfig) -> list[tuple[str, Path, dict]]:
    items: list[tuple[str, Path, dict]] = []
    for meta_path, meta in iter_recording_metas(cfg.recordings_dir):
        mp3 = cfg.recordings_dir / (meta.get("filename") or f"{meta_path.stem}.mp3")
        if mp3.is_file():
            items.append((meta_path.stem, meta_path, meta))
    items.sort(key=lambda t: _recording_sort_key(t[0], t[2]), reverse=True)
    return items


def deliver_ftp_pending(
    cfg: AppConfig, st: dict, rem: Optional[Remote], enabled: list[str]
) -> int:
    """Offene FTP-Zustellungen, neueste zuerst (pro Lauf begrenzt)."""
    if "ftp" not in enabled:
        return 0
    n_ok = 0
    n_try = 0
    for stem, meta_path, meta in _collect_ordered_recordings(cfg):
        if n_try >= FTP_DELIVERIES_PER_RUN:
            break
        relay, day = _relay_day(meta)
        entry = ensure_entry_targets(
            st["recordings"].get(stem) or {"day": day, "relay": relay},
            enabled,
        )
        entry["day"] = day or entry.get("day") or ""
        entry["relay"] = relay or entry.get("relay") or ""
        if not needs_delivery(entry, "ftp", enabled):
            continue
        n_try += 1
        if rem is None:
            entry = mark_target(
                entry, "ftp", status="error", error="FTP-Verbindung fehlt", bump_attempt=True
            )
            log(f"FTP-Fehler {stem}: Verbindung fehlt")
        else:
            try:
                deliver_ftp_one(rem, cfg, meta_path, meta)
                entry = mark_target(entry, "ftp", status="completed")
                n_ok += 1
                log(f"FTP: {stem} -> {remote_recording_dir(relay, day)}/")
            except Exception as exc:  # noqa: BLE001
                entry = mark_target(
                    entry, "ftp", status="error", error=str(exc), bump_attempt=True
                )
                log(f"FTP-Fehler {stem}: {exc}")
                # Bei Verbindungsproblemen Rest verschieben (Reconnect im nächsten Lauf)
                err = str(exc).lower()
                if any(x in err for x in ("timed out", "timeout", "connection", "reset", "eof")):
                    st["recordings"][stem] = entry
                    save_state(st)
                    break
        st["recordings"][stem] = entry
        save_state(st)
    return n_ok


def _fs_open_count(st: dict, enabled: list[str]) -> int:
    """Grobe Anzahl offener USB/NAS-Zustellungen aus dem State."""
    n = 0
    for entry in (st.get("recordings") or {}).values():
        e = migrate_recording_entry(entry) if entry else None
        if e is None:
            continue
        for t in ("usb", "nas"):
            if needs_delivery(e, t, enabled):
                n += 1
                break
    return n


def deliver_fs_pending(cfg: AppConfig, st: dict, enabled: list[str]) -> int:
    """USB/NAS mit Budget, neueste zuerst."""
    storage = get_storage(cfg.raw)
    fs_targets = [t for t in ("usb", "nas") if t in enabled]
    if not fs_targets:
        return 0

    n_ok = 0
    fs_budget = FS_DELIVERIES_PER_RUN
    usb_ready: Optional[bool] = None
    nas_ready: Optional[bool] = None
    nas_cred = None
    dirty = 0

    for stem, meta_path, meta in _collect_ordered_recordings(cfg):
        if fs_budget <= 0:
            break
        relay, day = _relay_day(meta)
        entry = ensure_entry_targets(
            st["recordings"].get(stem) or {"day": day, "relay": relay},
            enabled,
        )
        entry["day"] = day or entry.get("day") or ""
        entry["relay"] = relay or entry.get("relay") or ""
        changed = False
        delivered_fs = False

        if needs_delivery(entry, "usb", enabled) and usb_ready is not False:
            usb = storage.get("usb") or {}
            try:
                from storage_usb import ensure_mounted as usb_ensure_mounted

                if usb_ready is not True:
                    ok_m, msg_m = usb_ensure_mounted(usb)
                    usb_ready = bool(ok_m)
                    if not ok_m:
                        raise IOError(msg_m)
                deliver_recording(
                    recordings_dir=cfg.recordings_dir,
                    meta=meta,
                    meta_path=meta_path,
                    mount_point=usb.get("mount_point") or "/mnt/websdr-usb",
                    subdir=str(usb.get("subdir") or "websdr"),
                    expect_uuid=str(usb.get("uuid") or ""),
                    skip_mount_check=True,
                )
                entry = mark_target(entry, "usb", status="completed")
                n_ok += 1
                delivered_fs = True
                log(f"USB: {stem} zugestellt")
                changed = True
            except Exception as exc:  # noqa: BLE001
                entry = mark_target(
                    entry, "usb", status="error", error=str(exc), bump_attempt=True
                )
                log(f"USB-Fehler {stem}: {exc}")
                changed = True
                usb_ready = False

        if needs_delivery(entry, "nas", enabled) and nas_ready is not False:
            nas = storage.get("nas") or {}
            try:
                if nas_cred is None:
                    nas_cred = load_nas_cred()
                if nas_ready is not True:
                    ok, msg = ensure_mounted(nas, nas_cred)
                    nas_ready = bool(ok)
                    if not ok:
                        raise IOError(msg)
                deliver_recording(
                    recordings_dir=cfg.recordings_dir,
                    meta=meta,
                    meta_path=meta_path,
                    mount_point=nas.get("mount_point") or "/mnt/websdr-nas",
                    subdir=str(
                        (nas_cred.get("subdir") or nas.get("subdir") or "websdr")
                    ),
                    expect_uuid="",
                    skip_mount_check=True,
                )
                entry = mark_target(entry, "nas", status="completed")
                n_ok += 1
                delivered_fs = True
                log(f"NAS: {stem} zugestellt")
                changed = True
            except Exception as exc:  # noqa: BLE001
                entry = mark_target(
                    entry, "nas", status="error", error=str(exc), bump_attempt=True
                )
                log(f"NAS-Fehler {stem}: {exc}")
                changed = True
                nas_ready = False

        if changed:
            st["recordings"][stem] = entry
            dirty += 1
            if dirty >= STATE_SAVE_EVERY:
                save_state(st)
                dirty = 0
        if delivered_fs:
            fs_budget -= 1

    if dirty:
        save_state(st)
    return n_ok


def deliver_to_targets(cfg: AppConfig, st: dict, rem: Optional[Remote]) -> int:
    """
    Alle aktivierten Ziele bedienen. FTP zuerst (neueste zuerst), danach
    USB/NAS begrenzt – damit der öffentliche Index nicht hinter einem
    lokalen Rückstau stecken bleibt. USB/NAS-Fehler blockieren FTP nicht.
    """
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    if not enabled:
        log("WARNUNG: kein Speicherziel aktiv – nichts zuzustellen")
        return 0
    n_ok = deliver_ftp_pending(cfg, st, rem, enabled)
    n_ok += deliver_fs_pending(cfg, st, enabled)
    return n_ok


def upload_recordings(rem: Remote, cfg: AppConfig, st: dict) -> int:
    """Abwärtskompatibel: Multi-Ziel-Zustellung (FTP-Remote wird mitgenutzt)."""
    return deliver_to_targets(cfg, st, rem)


def reupload_waveforms(rem: Remote, cfg: AppConfig, st: dict) -> int:
    """Waveforms bereits hochgeladener Aufnahmen erneut übertragen (nach Neuberechnung)."""
    n = 0
    for meta_path, meta in iter_recording_metas(cfg.recordings_dir):
        info = st["recordings"].get(meta_path.stem)
        wf = meta.get("waveform_file")
        if not info or not wf or not (cfg.recordings_dir / wf).is_file():
            continue
        rem.put(cfg.recordings_dir / wf,
                f"{remote_recording_dir(info['relay'], info['day'])}/{wf}", atomic=True)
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
    if name in ("index.html", "marks.html"):
        return pub_site
    try:
        from player_embeds import is_embed_html_name

        if is_embed_html_name(name):
            return pub_emb
    except Exception:
        pass
    # Shared Assets (js/css/logos/…) solange mindestens ein Publish-Ziel aktiv
    return True


def sync_tree(rem: Remote, local_root: Path, remote_prefix: str, known: dict,
              atomic: bool, ordered: bool = False, filter_fn=None) -> int:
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
        h = sha256(local[rel])
        if known.get(rel) == h:
            continue
        rem.put(local[rel], f"{remote_prefix}/{rel}" if remote_prefix else rel, atomic=atomic)
        known[rel] = h
        n += 1
    for rel in [r for r in known if r not in local]:
        rem.delete(f"{remote_prefix}/{rel}" if remote_prefix else rel)
        del known[rel]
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


def sync_public_index(rem: Remote, index_dir: Path, st: dict, cfg: AppConfig) -> int:
    """
    Öffentlichen Index spiegeln: nur aktivierte Kanäle + gefiltertes relays.json.
    Deaktivierte Kanäle lokal (USB/NAS/SD) bleiben; online werden sie entfernt.
    """
    if not index_dir.is_dir():
        return 0
    public = public_channel_ids(cfg)
    known = st.setdefault("index", {})
    n = 0

    # Nur explizit vorgemerkte Kanäle online löschen (kein Auto-Scan von rec/,
    # der auf manchen FTP-Servern zu aggressive Löschungen auslösen kann).
    queued = sorted({str(x) for x in (st.get("ftp_purge") or []) if x})
    if queued:
        n += purge_ftp_channels(rem, st, queued)
        st["ftp_purge"] = []
        save_state(st)

    local_files = {
        p.relative_to(index_dir).as_posix(): p
        for p in index_dir.rglob("*")
        if p.is_file() and not p.name.endswith(".tmp")
    }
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

    keys = sorted(
        (rel for rel in local_files if rel != "relays.json" and rel.split("/", 1)[0] in public),
        key=_index_order,
    )
    public_set = set(keys) | ({"relays.json"} if "relays.json" in known or relays_src else set())
    for rel in keys:
        h = sha256(local_files[rel])
        if known.get(rel) == h:
            continue
        rem.put(local_files[rel], f"data/{rel}", atomic=True)
        known[rel] = h
        n += 1
    for rel in [r for r in list(known) if r not in public_set]:
        rem.delete(f"data/{rel}")
        del known[rel]
        n += 1
    return n


def cleanup_local(cfg: AppConfig, st: dict, local_days: int, remote_days: int) -> None:
    """MP3/Waveform nach local_days löschen – nur wenn alle Pflichtziele fertig sind."""
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    now = datetime.now(timezone.utc)
    removed = 0
    for meta_path, meta in list(iter_recording_metas(cfg.recordings_dir)):
        entry = st["recordings"].get(meta_path.stem)
        if not entry:
            continue
        entry = migrate_recording_entry(entry)
        if not all_required_done(entry, enabled, storage):
            continue
        day = recording_day(meta) or entry.get("day")
        if not day:
            continue
        age = now - datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if age > timedelta(days=local_days):
            for name in (meta.get("filename"), meta.get("waveform_file")):
                if name and (cfg.recordings_dir / name).is_file():
                    (cfg.recordings_dir / name).unlink()
                    removed += 1
        if age > timedelta(days=remote_days):
            meta_path.unlink(missing_ok=True)
            del st["recordings"][meta_path.stem]
            removed += 1
    if removed:
        save_state(st)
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

    from sd_guard import get_sd_guard_cfg

    free_gb = shutil.disk_usage(str(cfg.recordings_dir)).free / 1024**3
    sd_cfg = get_sd_guard_cfg(cfg.raw)
    if free_gb < sd_cfg["stop_gb"]:
        log(f"WARNUNG: SD kritisch – nur noch {free_gb:.1f} GB frei (Stopp < {sd_cfg['stop_gb']:.1f} GB)")
    elif free_gb < sd_cfg["warn_gb"]:
        log(f"WARNUNG: SD knapp – {free_gb:.1f} GB frei (Warnung < {sd_cfg['warn_gb']:.1f} GB)")


def cleanup_remote(rem: Remote, st: dict, remote_days: int, max_files: int = 50_000) -> None:
    """Einmal täglich: alte Tage und ggf. Überschuss nach max. Dateianzahl löschen."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if st.get("last_remote_cleanup") == today:
        return
    cutoff = (datetime.now(timezone.utc) - timedelta(days=remote_days)).strftime("%Y-%m-%d")
    for relay in rem.list_dirs("rec"):
        for day in rem.list_dirs(f"rec/{relay}"):
            if day < cutoff:
                rem.remove_tree(f"rec/{relay}/{day}")
                log(f"Server aufgeräumt (Alter): rec/{relay}/{day}")

    # Max. Dateianzahl: älteste Tagesordner entfernen, bis unter Limit
    if max_files > 0:
        counts: list[tuple[str, str, int]] = []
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
                counts.append((day, rel, n))
                total += n
        counts.sort(key=lambda t: t[0])  # älteste Tage zuerst
        if total > max_files:
            for day, rel, n in counts:
                if total <= max_files:
                    break
                rem.remove_tree(rel)
                total -= n
                log(f"Server aufgeräumt (Anzahl): {rel} (−{n} MP3)")

    st["last_remote_cleanup"] = today
    save_state(st)


def run_once(cfg: AppConfig, cred: dict) -> None:
    st = load_state()
    storage = get_storage(cfg.raw)
    enabled = enabled_targets(storage)
    ret = cfg.raw.get("retention", {})
    local_days = int(ret.get("local_days", 7))
    remote_days = int(ret.get("remote_days", 60))
    max_files = int(ret.get("remote_max_files", 50_000))
    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))

    cleanup_local(cfg, st, local_days, remote_days)

    need_any = False
    pending_counts = {}
    for t in enabled:
        n_pend = len(pending_for_target(cfg, st, t, enabled))
        pending_counts[t] = n_pend
        if n_pend:
            need_any = True
    if need_any:
        log(
            "Warteschlange: "
            + ", ".join(f"{t}={pending_counts[t]}" for t in enabled)
        )

    ftp_on = "ftp" in enabled
    site_files = [
        p for p in SITE_DIR.rglob("*") if p.is_file() and not p.name.endswith(".tmp")
    ] if SITE_DIR.is_dir() else []
    site_hash_dirty = bool(site_files) and any(
        st["site"].get(p.relative_to(SITE_DIR).as_posix()) != sha256(p) for p in site_files
    )
    # Erstaktivierung / Update / geänderte Dateien auf dem Pi
    need_site = ftp_on and bool(site_files) and (
        bool(st.get("site_resync")) or site_hash_dirty or not st.get("site")
    )
    index_dirty = ftp_on and (
        any(
            st["index"].get(p.relative_to(index_dir).as_posix()) != sha256(p)
            for p in index_dir.rglob("*") if p.is_file() and not p.name.endswith(".tmp")
        )
        or any(not (index_dir / r).is_file() for r in st["index"])
    )
    need_cleanup = ftp_on and (
        st.get("last_remote_cleanup") != datetime.now(timezone.utc).strftime("%Y-%m-%d")
    )
    need_purge = ftp_on and bool(st.get("ftp_purge"))
    if not (need_any or need_site or index_dirty or need_cleanup or need_purge):
        return

    rem: Optional[Remote] = None
    try:
        if ftp_on and (need_any or need_site or index_dirty or need_cleanup or need_purge):
            try:
                rem = Remote(cred)
                rem.__enter__()
            except Exception as exc:  # noqa: BLE001
                log(f"FTP nicht erreichbar: {exc} – USB/NAS werden trotzdem versucht")
                rem = None

        # 1) Fehlende Remote-MP3s zurück in Queue → 2) FTP-Aufnahmen → 3) Seite → 4) Index
        if rem is not None:
            try:
                reconcile_ftp_missing(cfg, st, rem)
            except Exception as exc:  # noqa: BLE001
                log(f"FTP-Abgleich übersprungen: {exc}")
        deliver_ftp_pending(cfg, st, rem, enabled)
        if rem is not None and pending_for_target(cfg, st, "ftp", enabled):
            deliver_ftp_pending(cfg, st, rem, enabled)

        if rem is not None and need_site:
            reason = st.get("site_resync_reason") or ""
            from player_sources import get_player_cfg

            pl = get_player_cfg(cfg.raw or {})
            if pl.get("publish_site") or pl.get("publish_embeds"):
                n_site = sync_tree(
                    rem,
                    SITE_DIR,
                    "",
                    st["site"],
                    atomic=True,
                    filter_fn=lambda rel: site_rel_allowed(rel, pl),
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
            if pending_for_target(cfg, st, "ftp", enabled):
                log("Neue FTP-Aufnahmen während des Uploads – Index im nächsten Durchgang")
            else:
                build_index(cfg)
                n_idx = sync_public_index(rem, index_dir, st, cfg)
                save_state(st)
                if n_idx:
                    log(f"Index: {n_idx} Dateien aktualisiert")
                cleanup_remote(rem, st, remote_days, max_files=max_files)

        # USB/NAS-Catch-up: mehrere Batches, Index-Spiegel nur selten während Rückstau
        fs_total = 0
        for batch in range(FS_CATCHUP_BATCHES):
            n_fs = deliver_fs_pending(cfg, st, enabled)
            fs_total += n_fs
            if n_fs == 0:
                break
            if batch == 0 or (batch + 1) % 2 == 0:
                log(f"USB/NAS-Batch {batch + 1}: {n_fs} Zustellungen (Summe {fs_total})")

        if "usb" in enabled or "nas" in enabled:
            open_fs = _fs_open_count(st, enabled)
            now_ts = time.time()
            last_idx = float(st.get("last_fs_index_ts") or 0)
            # Bei großem Rückstau Index höchstens alle FS_INDEX_SYNC_MIN_S spiegeln
            due = (now_ts - last_idx) >= FS_INDEX_SYNC_MIN_S
            catchup_done = open_fs == 0
            if catchup_done or due:
                try:
                    build_index(cfg)
                except Exception as exc:  # noqa: BLE001
                    log(f"Index-Build: {exc}")
                from player_sources import fs_roots, sync_index_to_fs

                for name, root in fs_roots(cfg.raw):
                    if name not in enabled:
                        continue
                    try:
                        n = sync_index_to_fs(index_dir, root)
                        if n:
                            log(f"Index -> {name}: {n} Dateien")
                    except Exception as exc:  # noqa: BLE001
                        log(f"Index -> {name} fehlgeschlagen: {exc}")
                st["last_fs_index_ts"] = now_ts
                save_state(st)
            elif open_fs:
                log(f"Index→USB/NAS übersprungen (Rückstau offen={open_fs}, nächster Sync bald)")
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
    while True:
        cfg = load_config()
        cred = load_cred()
        maybe_cleanup(3600.0)
        storage = get_storage(cfg.raw)
        up = cfg.raw.get("upload", {})
        interval = float(up.get("interval_s", 20))
        # Legacy: upload.enabled=false schaltet nur FTP ab, wenn storage.ftp fehlt
        if not enabled_targets(storage):
            if args.once:
                return 0
            time.sleep(interval)
            continue
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
            try:
                run_once(cfg, cred)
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
        # Bei USB/NAS-Rückstau kürzer warten
        sleep_s = interval
        try:
            st_quick = load_state()
            en_quick = enabled_targets(get_storage(cfg.raw))
            if _fs_open_count(st_quick, en_quick) > 0:
                sleep_s = min(interval, 5.0)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(sleep_s)


if __name__ == "__main__":
    sys.exit(main())
