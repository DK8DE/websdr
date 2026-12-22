#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Manuelles Aufräumen eines Kanals (Backup-Seite).

Löscht Aufnahmen eines Kanals – ganz oder älter als ein Datum – auf
Ramdisk, USB, NAS, in der Datenbank und auf dem FTP.
Die Relais-Konfiguration bleibt unverändert.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import db
from config_loader import AppConfig, expand_path, load_config
from i18n_lib import t as i18n_t
from player_sources import disk_targets_enabled, fs_roots
from runtime_home import HOME
from storage_targets import get_storage

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
FRESH_S = 90  # gerade geschriebene Dateien der laufenden Aufnahme stehen lassen
STATE_PATH = HOME / "recording_cleanup_state.json"

_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_state_lock = threading.Lock()


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_state() -> dict[str, Any]:
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_state(st: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def get_cleanup_progress() -> dict[str, Any]:
    with _state_lock:
        st = _load_state()
    running = bool(st.get("running"))
    # Prozess-Neustart: laufender Job ist weg
    if running and (_thread is None or not _thread.is_alive()):
        st["running"] = False
        st["ok"] = False
        if not st.get("message"):
            st["message"] = "cleanup interrupted"
        st["finished_utc"] = st.get("finished_utc") or _utc()
        with _state_lock:
            _save_state(st)
        running = False
    return {
        "ok": bool(st.get("ok", True)),
        "running": running,
        "message": str(st.get("message") or ""),
        "channel": str(st.get("channel") or ""),
        "before": str(st.get("before") or ""),
        "files": int(st.get("files") or 0),
        "db_rows": int(st.get("db_rows") or 0),
        "ftp": str(st.get("ftp") or ""),
        "updated_utc": str(st.get("updated_utc") or ""),
    }


def _set_progress(**kwargs: Any) -> None:
    with _state_lock:
        st = _load_state()
        st.update(kwargs)
        st["updated_utc"] = _utc()
        _save_state(st)


def _norm_channel(raw: str) -> str:
    cid = re.sub(r"[^a-z0-9_-]", "", str(raw or "").strip().lower())
    if not CHANNEL_RE.match(cid):
        return ""
    return cid


def _valid_day(raw: str) -> str:
    day = str(raw or "").strip()
    if not DAY_RE.match(day):
        return ""
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return ""
    return day


def _ids_with_data() -> set[str]:
    ids: set[str] = set()
    try:
        conn = db.get_conn()
        for row in conn.execute("SELECT DISTINCT relay FROM recordings"):
            cid = _norm_channel(row[0])
            if cid:
                ids.add(cid)
        for row in conn.execute("SELECT DISTINCT relay FROM archive_files"):
            cid = _norm_channel(row[0])
            if cid:
                ids.add(cid)
    except Exception:
        pass
    return ids


def list_cleanup_channels(cfg: AppConfig) -> list[dict[str, Any]]:
    """Config-Kanäle plus Reste, die nur noch in der Datenbank stehen."""
    data_ids = _ids_with_data()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for relay in cfg.relays:
        rid = _norm_channel(relay.id)
        if not rid:
            continue
        out.append(
            {
                "id": rid,
                "name": relay.name or rid,
                "kind": "output",
                "enabled": bool(relay.enabled),
            }
        )
        seen.add(rid)
        in_id = f"{rid}-in"
        if relay.input_enabled or in_id in data_ids:
            out.append(
                {
                    "id": in_id,
                    "name": f"{relay.name or rid} Eingabe",
                    "kind": "input",
                    "enabled": bool(relay.enabled and relay.input_enabled),
                }
            )
            seen.add(in_id)
    leftovers = sorted(data_ids - seen)
    for cid in leftovers:
        out.append(
            {
                "id": cid,
                "name": cid,
                "kind": "input" if cid.endswith("-in") else "output",
                "enabled": False,
            }
        )
    try:
        from fmnet_config import parse_channels

        for ch in parse_channels(cfg.raw or {}):
            if ch.id in seen:
                continue
            out.append(
                {
                    "id": ch.id,
                    "name": ch.name,
                    "kind": "fmnet",
                    "enabled": bool(ch.record or ch.live),
                }
            )
            seen.add(ch.id)
    except Exception:
        pass
    return out


def allowed_channel_ids(cfg: AppConfig) -> set[str]:
    return {c["id"] for c in list_cleanup_channels(cfg)}


def _relay_aliases(channel: str) -> list[str]:
    ids = [channel]
    norm = db.normalize_relay(channel)
    if norm not in ids:
        ids.append(norm)
    if channel == "db0xk" and "kalmit" not in ids:
        ids.append("kalmit")
    return ids


def preview_cleanup(channel: str, before: str = "") -> dict[str, Any]:
    """Anzahl betroffener Aufnahmen und Tage (ohne die noch offene Aufnahme)."""
    cid = _norm_channel(channel)
    cutoff = _valid_day(before) if before else ""
    if before and not cutoff:
        return {"ok": False, "recordings": 0, "days": 0}
    if not cid:
        return {"ok": False, "recordings": 0, "days": 0}
    aliases = _relay_aliases(cid)
    marks = ",".join("?" for _ in aliases)
    args: list[Any] = list(aliases)
    sql = (
        f"SELECT COUNT(*), COUNT(DISTINCT day) FROM recordings "
        f"WHERE relay IN ({marks}) AND COALESCE(end_utc,'') != ''"
    )
    if cutoff:
        sql += " AND day < ?"
        args.append(cutoff)
    row = db.get_conn().execute(sql, args).fetchone()
    n = int(row[0] or 0)
    days = int(row[1] or 0)
    # Archiv-Tage ohne Katalogzeile mitzählen
    arch_args: list[Any] = list(aliases)
    arch_sql = f"SELECT DISTINCT day FROM archive_files WHERE relay IN ({marks})"
    if cutoff:
        arch_sql += " AND day < ?"
        arch_args.append(cutoff)
    arch_days = {str(r[0]) for r in db.get_conn().execute(arch_sql, arch_args)}
    rec_days = {
        str(r[0])
        for r in db.get_conn().execute(
            f"SELECT DISTINCT day FROM recordings WHERE relay IN ({marks})"
            + (" AND day < ?" if cutoff else ""),
            args if cutoff else aliases,
        )
    }
    all_days = {d for d in (arch_days | rec_days) if DAY_RE.match(d)}
    return {
        "ok": True,
        "channel": cid,
        "before": cutoff,
        "recordings": n,
        "days": max(days, len(all_days)),
    }


def storage_block_reason(cfg: AppConfig, locale: str = "de") -> str:
    """Leer, wenn alle angehakten USB/NAS-Ziele erreichbar sind."""
    enabled = disk_targets_enabled(cfg.raw)
    if not enabled:
        return ""
    ready = {name for name, _root in fs_roots(cfg.raw)}
    missing = [name.upper() for name in enabled if name not in ready]
    if not missing:
        return ""
    return i18n_t("storage.cleanup_storage_missing", locale, targets=", ".join(missing))


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _open_stems(aliases: list[str]) -> set[str]:
    marks = ",".join("?" for _ in aliases)
    rows = db.get_conn().execute(
        f"SELECT stem FROM recordings WHERE relay IN ({marks}) AND COALESCE(end_utc,'') = ''",
        aliases,
    )
    return {str(r[0]) for r in rows if r[0]}


def _day_wanted(day: str, before: str) -> bool:
    if not DAY_RE.match(day):
        return False
    if before and day >= before:
        return False
    return True


def _collect_days(cfg: AppConfig, channel: str, before: str, aliases: list[str]) -> list[str]:
    days: set[str] = set()
    marks = ",".join("?" for _ in aliases)
    for row in db.get_conn().execute(
        f"SELECT DISTINCT day FROM recordings WHERE relay IN ({marks})", aliases
    ):
        if _day_wanted(str(row[0] or ""), before):
            days.add(str(row[0]))
    for row in db.get_conn().execute(
        f"SELECT DISTINCT day FROM archive_files WHERE relay IN ({marks})", aliases
    ):
        if _day_wanted(str(row[0] or ""), before):
            days.add(str(row[0]))

    roots: list[tuple[Path, str]] = [(Path(cfg.recordings_dir), channel)]
    for _name, root in fs_roots(cfg.raw):
        roots.append((root / "rec", channel))
    for base, cid in roots:
        folder = base / cid
        if not folder.is_dir() or not _under(folder, base):
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and _day_wanted(child.name, before):
                days.add(child.name)
    return sorted(days)


def _file_belongs_to_open(name: str, open_stems: set[str]) -> bool:
    for stem in open_stems:
        if name == stem or name.startswith(stem + "."):
            return True
    return False


def _purge_day_dir(
    day_dir: Path,
    root: Path,
    open_stems: set[str],
) -> tuple[int, int]:
    """Dateien eines Tages löschen. Rückgabe: (gelöscht, übersprungen)."""
    if not day_dir.is_dir() or not _under(day_dir, root):
        return 0, 0
    removed = 0
    skipped = 0
    now = time.time()
    try:
        entries = list(day_dir.iterdir())
    except OSError:
        return 0, 0
    for path in entries:
        if not path.is_file():
            continue
        if _file_belongs_to_open(path.name, open_stems):
            skipped += 1
            continue
        try:
            if now - path.stat().st_mtime < FRESH_S:
                skipped += 1
                continue
        except OSError:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            skipped += 1
    try:
        if day_dir.is_dir() and not any(day_dir.iterdir()):
            day_dir.rmdir()
            parent = day_dir.parent
            if parent != root and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
    except OSError:
        pass
    return removed, skipped


def _purge_index_day(data_root: Path, channel: str, day: str) -> int:
    """Indexdateien eines Tages unter data/ bzw. dem lokalen Index entfernen."""
    removed = 0
    relay_dir = data_root / channel
    if not relay_dir.is_dir() or not _under(relay_dir, data_root):
        return 0
    targets = [relay_dir / f"{day}.json", relay_dir / day]
    for path in targets:
        if not _under(path, data_root):
            continue
        try:
            if path.is_file():
                path.unlink()
                removed += 1
            elif path.is_dir():
                shutil.rmtree(path)
                removed += 1
        except OSError:
            pass
    return removed


def _purge_channel_tree(folder: Path, root: Path, open_stems: set[str]) -> tuple[int, int]:
    if not folder.is_dir() or not _under(folder, root):
        return 0, 0
    removed = 0
    skipped = 0
    try:
        days = [p for p in folder.iterdir() if p.is_dir()]
    except OSError:
        return 0, 0
    for day_dir in days:
        n, s = _purge_day_dir(day_dir, root, open_stems)
        removed += n
        skipped += s
    # lose Dateien direkt im Kanalordner
    try:
        leftovers = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        leftovers = []
    now = time.time()
    for path in leftovers:
        if _file_belongs_to_open(path.name, open_stems):
            skipped += 1
            continue
        try:
            if now - path.stat().st_mtime < FRESH_S:
                skipped += 1
                continue
            path.unlink()
            removed += 1
        except OSError:
            skipped += 1
    try:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        pass
    return removed, skipped


def _stems_to_delete(aliases: list[str], before: str, open_stems: set[str]) -> list[str]:
    marks = ",".join("?" for _ in aliases)
    args: list[Any] = list(aliases)
    sql = f"SELECT stem FROM recordings WHERE relay IN ({marks}) AND COALESCE(end_utc,'') != ''"
    if before:
        sql += " AND day < ?"
        args.append(before)
    stems = []
    for row in db.get_conn().execute(sql, args):
        stem = str(row[0] or "")
        if stem and stem not in open_stems:
            stems.append(stem)
    return stems


def _delete_db(aliases: list[str], before: str, stems: list[str]) -> int:
    n = 0
    for stem in stems:
        db.delete_recording(stem)
        n += 1
    marks = ",".join("?" for _ in aliases)
    if before:
        open_days = [
            str(r[0])
            for r in db.get_conn().execute(
                f"SELECT DISTINCT day FROM recordings WHERE relay IN ({marks}) AND COALESCE(end_utc,'') = ''",
                aliases,
            )
        ]
        if open_days:
            day_marks = ",".join("?" for _ in open_days)
            db.get_conn().execute(
                f"DELETE FROM archive_files WHERE relay IN ({marks}) AND day < ? AND day NOT IN ({day_marks})",
                [*aliases, before, *open_days],
            )
        else:
            db.get_conn().execute(
                f"DELETE FROM archive_files WHERE relay IN ({marks}) AND day < ?",
                [*aliases, before],
            )
    else:
        left = [
            str(r[0])
            for r in db.get_conn().execute(
                f"SELECT stem FROM recordings WHERE relay IN ({marks})",
                aliases,
            )
        ]
        if not left:
            db.get_conn().execute(
                f"DELETE FROM archive_files WHERE relay IN ({marks})",
                aliases,
            )
        else:
            # Katalogzeilen gelöschter Aufnahmen entfernen, offene Aufnahme behalten.
            rows = db.get_conn().execute(
                f"SELECT root, relay, day, name FROM archive_files WHERE relay IN ({marks})",
                aliases,
            ).fetchall()
            keep_prefixes = tuple(stem + "." for stem in left) + tuple(left)
            for row in rows:
                name = str(row["name"] or "")
                stem = name[:-4] if name.endswith(".mp3") else name
                if stem in left or name.startswith(keep_prefixes):
                    continue
                db.get_conn().execute(
                    "DELETE FROM archive_files WHERE root=? AND relay=? AND day=? AND name=?",
                    (row["root"], row["relay"], row["day"], row["name"]),
                )
    return n


def _ftp_enabled(cfg: AppConfig) -> bool:
    return bool((get_storage(cfg.raw).get("ftp") or {}).get("enabled"))


def _purge_ftp(channel: str, before: str, days: list[str]) -> str:
    """'ok', 'queued' oder 'off'."""
    from ftp_creds import load_cred
    from ftp_upload import (
        Remote,
        _drop_index_day,
        load_state,
        queue_ftp_purge,
        queue_ftp_purge_before,
        save_state,
    )

    cred = load_cred()
    if not str(cred.get("host") or "").strip():
        if before:
            queue_ftp_purge_before(channel, before)
        else:
            queue_ftp_purge([channel])
        return "queued"
    try:
        rem = Remote(cred)
        rem.__enter__()
    except Exception:
        if before:
            queue_ftp_purge_before(channel, before)
        else:
            queue_ftp_purge([channel])
        return "queued"
    try:
        st = load_state()
        if not before:
            rem.remove_tree(f"rec/{channel}")
            rem.remove_tree(f"data/{channel}")
            known = st.setdefault("index", {})
            for key in [k for k in list(known) if k == channel or str(k).startswith(f"{channel}/")]:
                del known[key]
        else:
            remote_days = set(days)
            for day in rem.list_dirs(f"rec/{channel}"):
                if _day_wanted(day, before):
                    remote_days.add(day)
            for name in rem.list_dirs(f"data/{channel}"):
                day = name[:10]
                if _day_wanted(day, before):
                    remote_days.add(day)
            for day in sorted(remote_days):
                rem.remove_tree(f"rec/{channel}/{day}")
                _drop_index_day(st, rem, channel, day)
        save_state(st)
        return "ok"
    except Exception:
        if before:
            queue_ftp_purge_before(channel, before)
        else:
            queue_ftp_purge([channel])
        return "queued"
    finally:
        try:
            rem.__exit__(None, None, None)
        except Exception:
            pass


def _rebuild_local_index(cfg: AppConfig, channel: str, before: str, days: list[str]) -> None:
    from json_index import build_index, rewrite_days_json

    index_dir = expand_path(cfg.paths.get("index", "~/websdr/index"))
    try:
        build_index(cfg, index_dir)
    except Exception:
        pass
    # Fenster-Tage bleiben beim Index-Build stehen, auch wenn sie leer sind.
    if not before:
        relay_dir = index_dir / channel
        if relay_dir.is_dir() and _under(relay_dir, index_dir):
            # Offene Aufnahme: nur Tage ohne verbliebene Datei im Index lassen.
            left_days = {
                str(r[0])
                for r in db.get_conn().execute(
                    "SELECT DISTINCT day FROM recordings WHERE relay=?",
                    (channel,),
                )
            }
            if not left_days:
                shutil.rmtree(relay_dir, ignore_errors=True)
            else:
                for day in days:
                    if day not in left_days:
                        _purge_index_day(index_dir, channel, day)
    else:
        left_days = {
            str(r[0])
            for r in db.get_conn().execute(
                "SELECT DISTINCT day FROM recordings WHERE relay=?",
                (channel,),
            )
        }
        for day in days:
            if day not in left_days:
                _purge_index_day(index_dir, channel, day)
    try:
        remote_days = int((cfg.raw.get("retention") or {}).get("remote_days", 60))
    except (TypeError, ValueError):
        remote_days = 60
    cutoff = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, remote_days))).strftime(
            "%Y-%m-%d"
        )
        rewrite_days_json(index_dir, cutoff)
    except Exception:
        pass
    db.kv_set("index_rebuild_needed", True)
    db.request_full_index_sync()


def run_cleanup(
    cfg: AppConfig,
    channel: str,
    before: str,
    locale: str,
    progress: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    aliases = _relay_aliases(channel)
    open_stems = _open_stems(aliases)
    days = _collect_days(cfg, channel, before, aliases)
    note(i18n_t("storage.cleanup_running_files", locale, channel=channel))

    files = 0
    skipped = 0
    local_root = Path(cfg.recordings_dir)
    n, s = _purge_channel_tree(local_root / channel, local_root, open_stems) if not before else (0, 0)
    if before:
        for day in days:
            dn, ds = _purge_day_dir(local_root / channel / day, local_root, open_stems)
            n += dn
            s += ds
    files += n
    skipped += s

    for name, root in fs_roots(cfg.raw):
        note(i18n_t("storage.cleanup_running_target", locale, target=name.upper()))
        rec_root = root / "rec"
        data_root = root / "data"
        if not before:
            dn, ds = _purge_channel_tree(rec_root / channel, rec_root, open_stems)
            files += dn
            skipped += ds
            data_ch = data_root / channel
            if data_ch.is_dir() and _under(data_ch, data_root):
                left = db.get_conn().execute(
                    "SELECT 1 FROM recordings WHERE relay=? AND COALESCE(end_utc,'') = '' LIMIT 1",
                    (channel,),
                ).fetchone()
                if not left and not open_stems:
                    shutil.rmtree(data_ch, ignore_errors=True)
                    files += 1
                else:
                    for day in days:
                        files += _purge_index_day(data_root, channel, day)
        else:
            for day in days:
                dn, ds = _purge_day_dir(rec_root / channel / day, rec_root, open_stems)
                files += dn
                skipped += ds
                files += _purge_index_day(data_root, channel, day)

    ftp_state = "off"
    if _ftp_enabled(cfg):
        note(i18n_t("storage.cleanup_running_ftp", locale))
        ftp_state = _purge_ftp(channel, before, days)

    note(i18n_t("storage.cleanup_running_db", locale))
    stems = _stems_to_delete(aliases, before, open_stems)
    db_rows = _delete_db(aliases, before, stems)
    _rebuild_local_index(cfg, channel, before, days)

    ftp_txt = {
        "ok": i18n_t("storage.cleanup_ftp_ok", locale),
        "queued": i18n_t("storage.cleanup_ftp_queued", locale),
        "off": i18n_t("storage.cleanup_ftp_off", locale),
    }.get(ftp_state, ftp_state)
    msg = i18n_t(
        "storage.cleanup_done",
        locale,
        channel=channel,
        files=files,
        rows=db_rows,
        ftp=ftp_txt,
    )
    if skipped:
        msg += " " + i18n_t("storage.cleanup_skipped_open", locale, n=skipped)
    return {
        "ok": True,
        "message": msg,
        "files": files,
        "db_rows": db_rows,
        "ftp": ftp_state,
        "skipped": skipped,
    }


def start_cleanup(
    cfg: AppConfig,
    *,
    channel: str,
    before: str = "",
    confirm: str = "",
    locale: str = "de",
) -> tuple[bool, str]:
    cid = _norm_channel(channel)
    if not cid or cid not in allowed_channel_ids(cfg):
        return False, i18n_t("storage.cleanup_bad_channel", locale)
    if str(confirm or "").strip().lower() != cid:
        return False, i18n_t("storage.cleanup_confirm_mismatch", locale)
    cutoff = ""
    if before:
        cutoff = _valid_day(before)
        if not cutoff:
            return False, i18n_t("storage.cleanup_bad_date", locale)
    blocked = storage_block_reason(cfg, locale)
    if blocked:
        return False, blocked
    try:
        from storage_sync import get_sync_progress

        sync = get_sync_progress(with_archive=False)
        if sync.get("running") or sync.get("pending"):
            return False, i18n_t("storage.cleanup_sync_busy", locale)
    except Exception:
        pass

    global _thread
    with _lock:
        cur = get_cleanup_progress()
        if cur.get("running"):
            return False, i18n_t("storage.cleanup_busy", locale)
        _set_progress(
            running=True,
            ok=True,
            channel=cid,
            before=cutoff,
            files=0,
            db_rows=0,
            ftp="",
            message=i18n_t("storage.cleanup_started", locale, channel=cid),
            started_utc=_utc(),
            finished_utc="",
        )

        def _job() -> None:
            try:
                live = load_config()
                result = run_cleanup(
                    live,
                    cid,
                    cutoff,
                    locale,
                    progress=lambda msg: _set_progress(message=msg, running=True),
                )
                _set_progress(
                    running=False,
                    ok=True,
                    message=result.get("message") or "",
                    files=int(result.get("files") or 0),
                    db_rows=int(result.get("db_rows") or 0),
                    ftp=str(result.get("ftp") or ""),
                    finished_utc=_utc(),
                )
            except Exception as exc:  # noqa: BLE001
                _set_progress(
                    running=False,
                    ok=False,
                    message=i18n_t("storage.cleanup_failed", locale, err=str(exc)),
                    finished_utc=_utc(),
                )

        _thread = threading.Thread(target=_job, name="recording-cleanup", daemon=True)
        _thread.start()
    return True, i18n_t("storage.cleanup_started", locale, channel=cid)
