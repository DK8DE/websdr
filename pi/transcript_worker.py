#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Transkriptions-Worker: pending Jobs abarbeiten + optional Backfill.

  python transcript_worker.py              # Dauerbetrieb
  python transcript_worker.py --once       # ein Job
  python transcript_worker.py --backfill   # Altbestand einreihen, dann ggf. weiter
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

BIN = Path(__file__).resolve().parent
sys.path.insert(0, str(BIN))

import db  # noqa: E402
from config_loader import load_config  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from sd_notify import watchdog as sd_watchdog  # noqa: E402
from sd_notify import watchdog_interval_s  # noqa: E402
from transcripts import (  # noqa: E402
    desired_transcript_slots,
    load_sidecar,
    relay_wants_transcript,
    rx_recording_busy,
    sidecar_path,
    transcript_cfg,
    transcribe_mp3,
    vad_precheck_mp3,
    write_sidecar,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("websdr.transcript_worker")


def _recordings_root(raw: dict) -> Path:
    paths = raw.get("paths") or {}
    p = Path(str(paths.get("recordings") or (HOME / "recordings"))).expanduser()
    return p


def _sidecar_has_leaks(existing: dict) -> bool:
    try:
        from ham_polish import has_prompt_leaks

        segs = existing.get("segments")
        return has_prompt_leaks(str(existing.get("text") or ""), segs if isinstance(segs, list) else [])
    except Exception:  # noqa: BLE001
        return False


def _sidecar_candidates(stem: str, row, rec_root: Path, raw: dict | None) -> list[Path]:
    """Lokales Aufnahmen-Verzeichnis zuerst, danach USB/NAS rec/<relay>/<day>/."""
    d = db.locate_dir(rec_root, row)
    out = [sidecar_path(d, stem)]
    if raw is None:
        return out
    try:
        from player_sources import fs_roots

        relay = str(row["relay"] or "")
        day = str(row["day"] or "")
        for _name, root in fs_roots(raw):
            out.append(root / "rec" / relay / day / f"{stem}.transcript.json")
    except Exception:  # noqa: BLE001
        pass
    # Reihenfolge behalten, Duplikate streichen
    seen: set[str] = set()
    uniq: list[Path] = []
    for p in out:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    return uniq


def _find_sidecar_file(
    day_dir: Path, stem: str, row, rec_root: Path, raw: dict | None
) -> Path | None:
    for path in _sidecar_candidates(stem, row, rec_root, raw):
        if path.is_file():
            return path
    local = sidecar_path(day_dir, stem)
    return local if local.is_file() else None


def _mirror_sidecar_local(day_dir: Path, stem: str, side: Path) -> Path:
    """Sidecar im Aufnahme-Verzeichnis halten (FTP-Upload liest dort)."""
    local = sidecar_path(day_dir, stem)
    if side == local or local.is_file():
        return local
    try:
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(side.read_bytes())
    except OSError as exc:
        log.warning("%s: Sidecar lokal spiegeln: %s", stem, exc)
    return local


def _upload_ftp_sidecar(
    day_dir: Path, stem: str, row, rec_root: Path, raw: dict | None
) -> bool:
    side = _find_sidecar_file(day_dir, stem, row, rec_root, raw)
    if side is None:
        return False
    _mirror_sidecar_local(day_dir, stem, side)
    local = sidecar_path(day_dir, stem)
    upload_src = local if local.is_file() else side
    try:
        deliv = db.get_conn().execute(
            "SELECT target, status FROM deliveries WHERE stem=? AND status='completed'",
            (stem,),
        ).fetchall()
    except Exception:
        return False
    if "ftp" not in {str(r["target"]) for r in deliv}:
        return False
    try:
        from ftp_creds import load_cred
        from ftp_upload import Remote, remote_recording_dir

        with Remote(load_cred()) as rem:
            rdir = remote_recording_dir(row["relay"], row["day"])
            rem.put(upload_src, f"{rdir}/{upload_src.name}", atomic=True)
        log.info("%s: FTP-Sidecar nachgeliefert (%s)", stem, upload_src)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("%s: FTP-Sidecar nachliefern: %s", stem, exc)
        return False


def vad_sweep_once(
    cfg: dict,
    rec_root: Path,
    raw: dict | None = None,
    *,
    max_duration_s: float | None = None,
) -> str:
    """
    Ein pending-Job nur mit schnellem VAD-Prefilter prüfen.
    skip → fertig leer; speech → pending+vad:ok; error → error.
    Rückgabe: skip|speech|error|empty
    """
    stem = db.claim_next_transcript(
        for_vad_sweep=True, max_duration_s=max_duration_s
    )
    if not stem:
        return "empty"
    row = db.get_recording(stem)
    if row is None:
        db.mark_transcript_error(stem, "Aufnahme nicht im Katalog")
        return "error"
    if raw is not None and not relay_wants_transcript(raw, str(row["relay"] or "")):
        db.enqueue_transcript(stem, skip_reason="Relais: Transkript aus")
        log.info("%s: VAD-Sweep übersprungen (Relais aus)", stem)
        return "skip"
    d = db.locate_dir(rec_root, row)
    mp3 = d / row["mp3"]
    # Sidecar schon fertig? → übernehmen
    for side in _sidecar_candidates(stem, row, rec_root, raw):
        existing = load_sidecar(side)
        if existing and (existing.get("text") or existing.get("segments")):
            if _sidecar_has_leaks(existing):
                log.info("%s: Sidecar mit Prompt-Echo – neu berechnen", stem)
                continue
            segs = existing.get("segments") or []
            text = str(existing.get("text") or "")
            db.save_transcript_result(
                stem,
                text=text,
                segments=segs,
                lang=str(existing.get("lang") or cfg.get("language") or ""),
                model=str(existing.get("model") or ""),
            )
            _refresh_index_and_deliver(d, stem, row, rec_root, raw)
            log.info("%s: VAD-Sweep Sidecar übernommen", stem)
            return "speech"
    log.info("%s: VAD-Sorter prüft …", stem)
    status, detail = "error", "VAD abgebrochen"
    try:
        from transcripts import clear_transcript_progress, set_transcript_progress

        try:
            dur0 = float(row["duration_s"] or 0)
        except Exception:
            dur0 = 0.0
        set_transcript_progress(
            stem, 8, phase="silero", worker="vad", duration_s=dur0
        )
        status, detail = vad_precheck_mp3(mp3, cfg)
    finally:
        try:
            from transcripts import clear_transcript_progress

            clear_transcript_progress(stem)
        except Exception:
            pass
    if status == "skip":
        # Nicht dauerhaft „übersprungen“ – als fertig ohne Text, Queue bleibt leer
        db.save_transcript_result(
            stem,
            text="",
            segments=[],
            lang=str(cfg.get("language") or "de"),
            model=f"empty:{detail[:40]}",
        )
        log.info("%s: VAD-Sorter Müll/kein Sprache (%s)", stem, detail)
        return "skip"
    if status == "error":
        # Datei fehlt o.ä. – nicht ewig blockieren
        db.mark_transcript_error(stem, f"VAD: {detail}")
        log.warning("%s: VAD-Sorter %s", stem, detail)
        return "error"
    db.release_transcript_vad_ok(stem)
    log.info("%s: VAD-Sorter → Whisper (%s)", stem, detail)
    return "speech"


def run_vad_queue_sweep(
    cfg: dict, rec_root: Path, raw: dict | None = None, *, limit: int | None = None
) -> dict[str, int]:
    """Pending-Warteschlange schnell von Nicht-Sprache befreien (ohne Whisper-Slots)."""
    vd = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
    if not bool(vd.get("enabled", True)) or not bool(vd.get("prefilter", True)):
        return {"skip": 0, "speech": 0, "error": 0, "empty": 0}
    batch = int(limit if limit is not None else (vd.get("sweep_batch") or 20))
    if batch <= 0:
        return {"skip": 0, "speech": 0, "error": 0, "empty": 0}
    stats = {"skip": 0, "speech": 0, "error": 0, "empty": 0}
    t0 = time.time()
    for _ in range(batch):
        # Budget: Sweep darf den Worker nicht minutenlang blockieren
        if time.time() - t0 > 45.0:
            break
        st = vad_sweep_once(cfg, rec_root, raw)
        stats[st] = stats.get(st, 0) + 1
        if st == "empty":
            break
    done_n = stats["skip"] + stats["speech"] + stats["error"]
    if done_n:
        log.info(
            "VAD-Sweep: skip=%d speech=%d error=%d (%.1fs)",
            stats["skip"],
            stats["speech"],
            stats["error"],
            time.time() - t0,
        )
    return stats


def process_stem(stem: str, cfg: dict, rec_root: Path, raw: dict | None = None) -> bool:
    # Status absichern (Race mit Backfill-Timer / parallelem Enqueue)
    try:
        db.get_conn().execute(
            "UPDATE transcripts SET status='running', updated_utc=?, error='' WHERE stem=?",
            (db.utc_now(), stem),
        )
    except Exception:  # noqa: BLE001
        pass
    row = db.get_recording(stem)
    if row is None:
        db.mark_transcript_error(stem, "Aufnahme nicht im Katalog")
        return False
    if raw is not None and not relay_wants_transcript(raw, str(row["relay"] or "")):
        db.enqueue_transcript(stem, skip_reason="Relais: Transkript aus")
        log.info("%s: übersprungen (Relais aus)", stem)
        return False
    d = db.locate_dir(rec_root, row)
    mp3 = d / row["mp3"]
    out_sidecar = sidecar_path(d, stem)
    # Sidecar schon da (lokal oder NAS/USB) → übernehmen ohne Neu-Lauf
    for side in _sidecar_candidates(stem, row, rec_root, raw):
        existing = load_sidecar(side)
        if not existing or not (existing.get("text") or existing.get("segments")):
            continue
        if _sidecar_has_leaks(existing):
            log.info("%s: Sidecar mit Prompt-Echo – neu berechnen", stem)
            continue
        segs = existing.get("segments") or []
        text = str(existing.get("text") or "")
        try:
            from ham_polish import polish_transcript_result

            text, segs = polish_transcript_result(text, segs if isinstance(segs, list) else [])
        except Exception:  # noqa: BLE001
            pass
        db.save_transcript_result(
            stem,
            text=text,
            segments=segs,
            lang=str(existing.get("lang") or cfg.get("language") or ""),
            model=str(existing.get("model") or ""),
        )
        _refresh_index_and_deliver(d, stem, row, rec_root, raw)
        log.info("%s: Sidecar übernommen (%d Segmente) von %s", stem, len(segs), side)
        return True

    try:
        dur_s = float(row["duration_s"] or 0)
    except (TypeError, ValueError, KeyError):
        dur_s = 0.0
    job_cfg = dict(cfg)
    job_cfg["_duration_s"] = dur_s
    job_cfg["_progress_stem"] = stem
    try:
        from transcripts import clear_transcript_progress, set_transcript_progress

        set_transcript_progress(
            stem, 0, phase="start", worker="whisper", duration_s=dur_s
        )
        ok, text, segs, err_or_model = transcribe_mp3(mp3, job_cfg)
    finally:
        try:
            from transcripts import clear_transcript_progress

            clear_transcript_progress(stem)
        except Exception:  # noqa: BLE001
            pass
    info = str(err_or_model or "")
    if info.startswith("SKIP:"):
        reason = info[5:].strip() or "kein Sprache"
        db.save_transcript_result(
            stem,
            text="",
            segments=[],
            lang=str(cfg.get("language") or "de"),
            model=f"empty:{reason[:40]}",
        )
        write_sidecar(
            out_sidecar,
            stem=stem,
            text="",
            segments=[],
            lang=str(cfg.get("language") or "de"),
            model=f"empty:{reason[:40]}",
        )
        _try_purge_ram_after_transcript(stem, row, rec_root, raw)
        log.info("%s: fertig leer (%s)", stem, reason)
        return True
    if not ok:
        if info.startswith("Timeout"):
            st = db.mark_transcript_timeout(stem)
            log.warning("%s: Timeout → %s (Retry bis 3×)", stem, st)
        else:
            db.mark_transcript_error(stem, err_or_model)
            log.warning("%s: %s", stem, err_or_model)
        return False
    write_sidecar(
        out_sidecar,
        stem=stem,
        text=text,
        segments=segs,
        lang=str(cfg.get("language") or "de"),
        model=err_or_model,
    )
    db.save_transcript_result(
        stem,
        text=text,
        segments=segs,
        lang=str(cfg.get("language") or "de"),
        model=err_or_model,
    )
    _refresh_index_and_deliver(d, stem, row, rec_root, raw)
    log.info("%s: done (%d Segmente, %d Zeichen)", stem, len(segs), len(text))
    return True


def _try_purge_ram_after_transcript(stem: str, row, rec_root: Path, raw: dict | None) -> None:
    """Nach fertigem Whisper: Ramdisk freigeben wenn NAS/FTP schon durch sind."""
    try:
        from sd_guard import _is_tmpfs
        from storage_targets import enabled_targets, get_storage
        from ftp_upload import _purge_local_recording_files

        root = Path(rec_root)
        if not _is_tmpfs(root):
            return
        storage = get_storage(raw or {})
        enabled = enabled_targets(storage)
        req = db.required_targets(enabled, bool(storage.get("ignore_nas_if_ftp_ok")))
        fs_req = [t for t in req if t in ("usb", "nas")]
        check = fs_req or req
        if not db.stem_required_targets_done(stem, check):
            return
        n_rm = _purge_local_recording_files(root, row)
        db.set_local_missing(stem)
        if n_rm:
            log.info("%s: Ramdisk freigegeben nach Transkript", stem)
    except Exception as exc:  # noqa: BLE001
        log.debug("Ramdisk-Purge nach Transkript: %s", exc)


def _refresh_index_and_deliver(
    day_dir: Path, stem: str, row, rec_root: Path, raw: dict | None
) -> None:
    """Index um Transkript-Felder aktualisieren; Sidecar nachliefern falls FTP schon fertig."""
    meta_name = row["meta"] if "meta" in row.keys() else f"{stem}.json"
    meta_path = day_dir / meta_name
    if meta_path.is_file():
        try:
            from json_index import update_index_after_recording

            update_index_after_recording(meta_path)
        except Exception as exc:  # noqa: BLE001
            log.debug("Index nach Transkript: %s", exc)
    try:
        from transcript_search_export import mark_search_export_dirty

        mark_search_export_dirty()
    except Exception:
        pass
    _upload_ftp_sidecar(day_dir, stem, row, rec_root, raw)
    _try_purge_ram_after_transcript(stem, row, rec_root, raw)


def finalize_remote_transcript(stem: str) -> dict[str, Any]:
    """
    Nach PC-/Remote-Complete: Sidecar sicherstellen, Index + Such-Export,
    FTP-Sidecar nachziehen (Aufnahme kann schon ohne Transkript online sein).
    """
    stem = str(stem or "").strip()
    out: dict[str, Any] = {
        "ok": False,
        "stem": stem,
        "ftp_sidecar": False,
        "index": False,
    }
    if not stem:
        out["error"] = "stem"
        return out
    row = db.get_recording(stem)
    if row is None:
        out["error"] = "recording_missing"
        return out
    try:
        from config_loader import load_config

        cfg = load_config()
        rec_root = Path(cfg.recordings_dir)
        raw = cfg.raw
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"config: {exc}"[:160]
        return out
    day_dir = db.locate_dir(rec_root, row)
    try:
        meta_name = row["meta"] if "meta" in row.keys() else f"{stem}.json"
        # Sidecar neben der Aufnahme (NAS/USB) aus DB schreiben falls PC nur DB gefüllt hat
        side = _find_sidecar_file(day_dir, stem, row, rec_root, raw)
        if side is None:
            side = _ensure_sidecar_from_db(day_dir, stem)
        if side is not None and side.parent != day_dir:
            _mirror_sidecar_local(day_dir, stem, side)
        meta_path = day_dir / meta_name
        out["index"] = meta_path.is_file()
        if out["index"]:
            try:
                from json_index import update_index_after_recording

                update_index_after_recording(meta_path)
            except Exception as exc:  # noqa: BLE001
                log.debug("Index nach Remote-Transkript: %s", exc)
        try:
            from transcript_search_export import mark_search_export_dirty

            mark_search_export_dirty()
        except Exception:
            pass
        # FTP: Sidecar nachreichen (MP3 kann schon online sein); Index ist dirty → Sync-Lauf
        out["ftp_sidecar"] = bool(_upload_ftp_sidecar(day_dir, stem, row, rec_root, raw))
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:200]
        log.warning("%s: finalize_remote_transcript: %s", stem, exc)
    return out


def _ensure_sidecar_from_db(day_dir: Path, stem: str) -> Path | None:
    """Sidecar-Datei aus DB schreiben, falls fehlend (für FTP-Nachzug)."""
    local = sidecar_path(day_dir, stem)
    if local.is_file():
        return local
    tr = db.get_transcript(stem)
    if tr is None:
        return None
    segs = [
        {
            "start_s": float(r["start_s"] or 0),
            "end_s": float(r["end_s"] or 0),
            "text": str(r["text"] or ""),
        }
        for r in db.list_transcript_segments(stem)
    ]
    try:
        return write_sidecar(
            local,
            stem=stem,
            text=str(tr["text"] or ""),
            segments=segs,
            lang=str(tr["lang"] or ""),
            model=str(tr["model"] or ""),
        )
    except OSError as exc:
        log.warning("%s: Sidecar aus DB schreiben: %s", stem, exc)
        return None


def catchup_ftp_sidecars(
    rec_root: Path,
    raw: dict | None,
    *,
    limit: int = 500,
    write_missing: bool = True,
    update_index: bool = True,
    since_utc: str | None = None,
) -> dict[str, int]:
    """
    Erledigte Transkripte: Sidecar auf FTP nachliefern.
    write_missing: fehlende Dateien aus der DB erzeugen.
    since_utc: nur Transkripte mit updated_utc >= … (periodischer Nachzug).
    Returns: {scanned, written, uploaded, skipped, errors}
    """
    from ftp_creds import load_cred
    from ftp_upload import Remote, remote_recording_dir
    from json_index import update_index_after_recording

    lim = max(1, min(20000, int(limit or 500)))
    params: list[Any] = []
    since_sql = ""
    if since_utc:
        since_sql = " AND t.updated_utc>=?"
        params.append(str(since_utc))
    params.append(lim)
    rows = db.get_conn().execute(
        f"""SELECT t.stem
           FROM transcripts t
           JOIN deliveries d ON d.stem=t.stem AND d.target='ftp' AND d.status='completed'
           WHERE t.status='done'{since_sql}
           ORDER BY t.updated_utc DESC
           LIMIT ?""",
        tuple(params),
    ).fetchall()
    stats = {"scanned": 0, "written": 0, "uploaded": 0, "skipped": 0, "errors": 0}
    try:
        rem_ctx = Remote(load_cred())
    except Exception as exc:  # noqa: BLE001
        log.warning("FTP Catch-up: kein Remote (%s)", exc)
        return {**stats, "errors": len(rows)}

    with rem_ctx as rem:
        for r in rows:
            stem = str(r["stem"])
            stats["scanned"] += 1
            row = db.get_recording(stem)
            if row is None:
                stats["skipped"] += 1
                continue
            d = db.locate_dir(rec_root, row)
            side = _find_sidecar_file(d, stem, row, rec_root, raw)
            if side is None and write_missing:
                side = _ensure_sidecar_from_db(d, stem)
                if side is not None:
                    stats["written"] += 1
            if side is None:
                stats["skipped"] += 1
                continue
            _mirror_sidecar_local(d, stem, side)
            local = sidecar_path(d, stem)
            upload_src = local if local.is_file() else side
            if update_index:
                meta_path = d / (row["meta"] if "meta" in row.keys() else f"{stem}.json")
                if meta_path.is_file():
                    try:
                        update_index_after_recording(meta_path)
                    except Exception:
                        pass
            try:
                rdir = remote_recording_dir(row["relay"], row["day"])
                rem.put(upload_src, f"{rdir}/{upload_src.name}", atomic=True)
                stats["uploaded"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                log.warning("%s: FTP Catch-up: %s", stem, exc)
            if stats["scanned"] % 25 == 0 or stats["scanned"] == len(rows):
                msg = (
                    f"catchup progress scanned={stats['scanned']}/{len(rows)} "
                    f"written={stats['written']} uploaded={stats['uploaded']} "
                    f"skipped={stats['skipped']} errors={stats['errors']}"
                )
                log.info("%s", msg)
                print(msg, flush=True)

    try:
        from transcript_search_export import mark_search_export_dirty, ensure_search_export
        from config_loader import load_config

        mark_search_export_dirty()
        ensure_search_export(load_config())
    except Exception as exc:  # noqa: BLE001
        log.warning("Search-Export nach Catch-up: %s", exc)

    log.info(
        "FTP-Sidecar Catch-up: scanned=%s written=%s uploaded=%s skipped=%s errors=%s",
        stats["scanned"],
        stats["written"],
        stats["uploaded"],
        stats["skipped"],
        stats["errors"],
    )
    return stats


def run_backfill(cfg: dict, raw: dict | None = None) -> dict:
    bf = cfg.get("backfill") or {}
    if not bf.get("enabled", True):
        log.info("Backfill deaktiviert")
        return {"queued": 0, "scanned": 0}
    allow = None
    if raw is not None:
        allow = lambda rid, _raw=raw: relay_wants_transcript(_raw, rid)
    # Remote: Jobs auch für Aufnahmen einreihen, die schon nur noch auf NAS/USB liegen
    include_archive = str(cfg.get("mode") or "local").lower() == "remote"
    stats = db.backfill_transcripts(
        batch_size=int(bf.get("batch_size") or 30),
        min_duration_s=float(cfg.get("min_duration_s") or 2.5),
        order=str(bf.get("order") or "newest"),
        force=False,
        allow_relay=allow,
        include_archive=include_archive,
    )
    log.info(
        "Backfill: scanned=%s queued=%s skipped=%s already=%s",
        stats["scanned"],
        stats["queued"],
        stats["skipped"],
        stats["already_done"],
    )
    return stats


def _patch_index_transcripts(index_dir: Path, imported: dict[str, str]) -> int:
    """
    Hour-JSONs um transcript / transcript_short ergänzen.
    imported: stem → Kurztext (max. 160 Zeichen).
    """
    if not imported or not index_dir.is_dir():
        return 0
    import json

    patched = 0
    for hour_path in index_dir.glob("*/*/*.json"):
        if hour_path.name in ("days.json", "relays.json", "activity.json"):
            continue
        try:
            data = json.loads(hour_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        recs = data.get("recordings")
        if not isinstance(recs, list) or not recs:
            continue
        changed = False
        for entry in recs:
            if not isinstance(entry, dict):
                continue
            stem = str(entry.get("id") or "")
            if stem not in imported:
                continue
            short = imported[stem]
            tr_name = f"{stem}.transcript.json"
            if entry.get("transcript") == tr_name and entry.get("transcript_short") == short:
                continue
            entry["transcript"] = tr_name
            entry["transcript_short"] = short
            relay = str(entry.get("relay_id") or data.get("relay_id") or "")
            day = str(data.get("date") or "")
            if relay and day:
                entry["transcript_url"] = f"rec/{relay}/{day}/{tr_name}"
            changed = True
        if not changed:
            continue
        try:
            hour_path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            patched += 1
        except OSError as exc:
            log.warning("Index-Patch %s: %s", hour_path, exc)
    return patched


def import_sidecars_from_archive(
    raw: dict,
    *,
    force: bool = False,
    limit: int = 0,
    allow_empty: bool = False,
    only_stems: Optional[set[str]] = None,
) -> dict[str, int]:
    """
    USB/NAS: rec/**/*.transcript.json in die DB übernehmen (PC-Archiv-Lauf).
    Aktualisiert danach Index-Snippets und Search-Export.
    allow_empty: auch leere Texte als done (Queue leeren nach lokalem Recompute).
    only_stems: nur diese Stems anfassen (None = alle).
    """
    from player_sources import fs_roots, local_index_dir
    from config_loader import load_config as _load

    roots = fs_roots(raw)
    if not roots:
        log.warning("Kein gemountetes USB/NAS – Sidecar-Import übersprungen")
        return {"scanned": 0, "imported": 0, "skipped": 0, "missing": 0, "errors": 0}

    already_done: set[str] = set()
    if not force:
        already_done = {
            str(r[0])
            for r in db.get_conn().execute(
                "SELECT stem FROM transcripts WHERE status='done'"
            )
        }

    stats = {"scanned": 0, "imported": 0, "skipped": 0, "missing": 0, "errors": 0}
    imported_shorts: dict[str, str] = {}
    limit = max(0, int(limit or 0))

    for _name, root in roots:
        rec = root / "rec"
        if not rec.is_dir():
            continue
        log.info("Sidecar-Import von %s …", rec)
        for side in rec.rglob("*.transcript.json"):
            if limit and stats["imported"] >= limit:
                break
            stats["scanned"] += 1
            stem = side.name[: -len(".transcript.json")]
            if only_stems is not None and stem not in only_stems:
                continue
            if stem in already_done:
                stats["skipped"] += 1
                continue
            if db.get_recording(stem) is None:
                stats["missing"] += 1
                continue
            try:
                existing = load_sidecar(side)
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                log.warning("%s: lesen fehlgeschlagen: %s", side, exc)
                continue
            if not existing:
                stats["skipped"] += 1
                continue
            segs = existing.get("segments") or []
            text = str(existing.get("text") or "")
            if not allow_empty and not (text.strip() or segs):
                stats["skipped"] += 1
                continue
            if _sidecar_has_leaks(existing):
                stats["skipped"] += 1
                continue
            try:
                db.save_transcript_result(
                    stem,
                    text=text,
                    segments=segs,
                    lang=str(existing.get("lang") or ""),
                    model=str(existing.get("model") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                log.warning("%s: DB: %s", stem, exc)
                continue
            imported_shorts[stem] = text.strip()[:160]
            already_done.add(stem)
            stats["imported"] += 1
            if stats["imported"] % 200 == 0:
                log.info("… importiert %d (gescannt %d)", stats["imported"], stats["scanned"])
        if limit and stats["imported"] >= limit:
            break

    log.info(
        "Sidecar-Import: scanned=%s imported=%s skipped=%s missing=%s errors=%s",
        stats["scanned"],
        stats["imported"],
        stats["skipped"],
        stats["missing"],
        stats["errors"],
    )

    if imported_shorts:
        try:
            cfg_obj = _load()
            n_idx = _patch_index_transcripts(local_index_dir(cfg_obj), imported_shorts)
            log.info("Index-Stunden gepatcht: %d", n_idx)
        except Exception as exc:  # noqa: BLE001
            log.warning("Index-Patch: %s", exc)
        try:
            from transcript_search_export import build_search_sqlite, mark_search_export_dirty

            mark_search_export_dirty()
            build_search_sqlite(force=True)
            log.info("Search-Export aktualisiert")
        except Exception as exc:  # noqa: BLE001
            log.warning("Search-Export: %s", exc)
        try:
            # NAS data/ mit lokalem Index angleichen (Snippets offline)
            from player_sources import preferred_fs_root, sync_index_to_fs
            from config_loader import load_config as _load2

            pref = preferred_fs_root(raw)
            if pref is not None:
                n = sync_index_to_fs(local_index_dir(_load2()), pref[1])
                log.info("Index → %s: %d Dateien", pref[0], n)
        except Exception as exc:  # noqa: BLE001
            log.debug("Index-Sync: %s", exc)

    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="WebSDR Transkript-Worker")
    ap.add_argument("--once", action="store_true", help="höchstens einen Job")
    ap.add_argument("--backfill", action="store_true", help="Altbestand einreihen")
    ap.add_argument(
        "--import-sidecars",
        action="store_true",
        help="USB/NAS *.transcript.json in die DB übernehmen (ohne Whisper)",
    )
    ap.add_argument(
        "--import-force",
        action="store_true",
        help="beim Sidecar-Import auch schon 'done' überschreiben",
    )
    ap.add_argument(
        "--import-limit",
        type=int,
        default=0,
        help="max. Importe (0=alle)",
    )
    ap.add_argument(
        "--import-allow-empty",
        action="store_true",
        help="auch leere Sidecars als done speichern (lokaler Recompute)",
    )
    ap.add_argument(
        "--import-stems-file",
        default="",
        help="nur Stems aus Datei (eine Stem/Zeile) importieren",
    )
    ap.add_argument("--loop-sleep", type=float, default=15.0)
    ap.add_argument(
        "--catchup-ftp-sidecars",
        type=int,
        nargs="?",
        const=500,
        metavar="LIMIT",
        help="fehlende *.transcript.json auf FTP nachliefern (Default 500)",
    )
    args = ap.parse_args()

    try:
        raw = load_config(HOME / "config.json").raw
    except Exception as exc:  # noqa: BLE001
        log.error("Config: %s", exc)
        return 1
    cfg = transcript_cfg(raw)
    rec_root = _recordings_root(raw)

    if args.catchup_ftp_sidecars is not None:
        stats = catchup_ftp_sidecars(rec_root, raw, limit=int(args.catchup_ftp_sidecars))
        log.info("FTP-Sidecar-Catchup: %s (Limit %s)", stats, args.catchup_ftp_sidecars)
        return 0 if int(stats.get("errors") or 0) == 0 else 1

    if args.import_sidecars:
        # Import auch bei disabled erlaubt (Archiv vom PC)
        only: Optional[set[str]] = None
        if args.import_stems_file:
            p = Path(args.import_stems_file)
            only = {
                ln.strip()
                for ln in p.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            }
        stats = import_sidecars_from_archive(
            raw,
            force=bool(args.import_force),
            limit=int(args.import_limit or 0),
            allow_empty=bool(args.import_allow_empty),
            only_stems=only,
        )
        log.info("Import fertig: %s", stats)
        return 0 if stats.get("errors", 0) == 0 or stats.get("imported", 0) else 1

    if not cfg.get("enabled"):
        log.info("transcript.enabled=false – Worker beendet")
        sd_ready()
        return 0

    from transcripts import transcript_mode as _tr_mode

    remote_mode = _tr_mode(cfg) == "remote"

    # Remote: kein lokaler Whisper – Backfill-Timer darf trotzdem nur einreihen.
    if remote_mode and not (args.backfill and args.once):
        log.info("transcript.mode=remote – lokaler Whisper-Worker beendet (PC-GUI)")
        sd_ready()
        return 0

    if not remote_mode:
        try:
            target_nice = max(0, min(19, int(cfg.get("nice") or 15)))
            os.setpriority(os.PRIO_PROCESS, 0, target_nice)
        except (OSError, PermissionError, AttributeError, ValueError):
            pass

    # Wichtig: --backfill --once (Timer) darf running-Jobs des Dauer-Workers
    # NICHT auf pending setzen – sonst zeigt das Dashboard 0/1 statt 2 und
    # derselbe Stem kann doppelt geclaimt werden.
    if not (args.backfill and args.once):
        n_stale = db.reset_stale_running_transcripts()
        if n_stale:
            log.info("hängende running-Jobs zurückgesetzt: %d", n_stale)

    if args.backfill:
        stats = run_backfill(cfg, raw)
        # Timer/oneshot (--backfill --once): nur einreihen. Sonst laufen zwei Worker
        # parallel (Dienst + Backfill) und verdoppeln die Whisper-Prozesse.
        if args.once:
            log.info(
                "Backfill nur Warteschlange (%s) – Verarbeitung durch Dauer-Worker",
                stats,
            )
            return 0

    # Pool-Größe = Maximum; tatsächliche Slots steuert desired_transcript_slots()
    base_workers = max(1, min(4, int(cfg.get("threads") or 2)))
    max_workers = (
        max(base_workers, min(4, int(cfg.get("threads_max") or base_workers)))
        if cfg.get("dynamic")
        else base_workers
    )
    if args.once:
        max_workers = 1
    job_cfg = dict(cfg)
    job_cfg["threads"] = 1
    vd_cfg = cfg.get("vad") if isinstance(cfg.get("vad"), dict) else {}
    sorter_on = (
        not args.once
        and bool(vd_cfg.get("enabled", True))
        and bool(vd_cfg.get("sorter", True))
    )
    sorter_max_dur = float(vd_cfg.get("sorter_max_duration_s") or 90)
    log.info(
        "parallele Jobs Basis=%d Max=%d dynamic=%s sorter=%s (whisper -t 1 je Job)",
        base_workers,
        max_workers,
        bool(cfg.get("dynamic")),
        sorter_on,
    )

    sd_ready()
    wd_every = watchdog_interval_s() or 0.0
    next_wd = time.time() + max(5.0, wd_every or 30.0)
    last_progress = time.time()
    last_stale_check = 0.0
    last_slot_log = 0.0
    last_backfill_ts = 0.0
    active_target = base_workers
    sorter_stop = threading.Event()
    sorter_busy = threading.Event()
    # Kein fertiger Job trotz pending → Exit, systemd startet neu
    stall_limit_s = 1200.0

    def _sorter_loop() -> None:
        """4. Kern: kurze Clips schnell per Silero/Gate aussortieren (kein full Whisper)."""
        nonlocal last_progress
        log.info(
            "VAD-Sorter aktiv (≤%.0fs, parallel zu max %d Whisper, nur Prefilter)",
            sorter_max_dur,
            max_workers,
        )
        idle_sleep = 1.5
        while not sorter_stop.is_set():
            try:
                pending_n = db.peek_pending_transcript_count()
                if pending_n <= 0:
                    sorter_busy.clear()
                    sorter_stop.wait(3.0)
                    continue
                sorter_busy.set()
                try:
                    st = vad_sweep_once(
                        job_cfg, rec_root, raw, max_duration_s=sorter_max_dur
                    )
                    if st == "empty":
                        sorter_busy.clear()
                        sorter_stop.wait(idle_sleep)
                        continue
                    last_progress = time.time()
                except Exception as exc:  # noqa: BLE001
                    log.exception("VAD-Sorter: %s", exc)
            except Exception as exc:  # noqa: BLE001
                log.warning("VAD-Sorter Loop: %s", exc)
                sorter_stop.wait(2.0)
            finally:
                sorter_busy.clear()
        log.info("VAD-Sorter beendet")

    def _ping() -> None:
        nonlocal next_wd
        if wd_every and time.time() >= next_wd:
            sd_watchdog()
            next_wd = time.time() + wd_every

    def _kill_orphan_whispers(*, min_age_s: int = 700) -> int:
        """Zu lange laufende whisper-cli-Kinder hart beenden."""
        my_pid = os.getpid()
        killed = 0
        try:
            import subprocess as sp

            out = sp.check_output(
                ["ps", "-eo", "pid=,ppid=,etime=,cmd="],
                text=True,
                timeout=5,
            )
        except Exception:
            return 0
        for line in out.splitlines():
            parts = line.strip().split(None, 3)
            if len(parts) < 4:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
            except ValueError:
                continue
            if ppid != my_pid:
                continue
            cmd = parts[3]
            if "whisper-cli" not in cmd:
                continue
            et = parts[2]
            secs = 0
            try:
                if "-" in et:
                    d, rest = et.split("-", 1)
                    secs = int(d) * 86400
                    et = rest
                bits = [int(x) for x in et.split(":")]
                if len(bits) == 3:
                    secs += bits[0] * 3600 + bits[1] * 60 + bits[2]
                elif len(bits) == 2:
                    secs += bits[0] * 60 + bits[1]
            except ValueError:
                secs = 0
            if secs < min_age_s:
                continue
            try:
                os.kill(pid, signal.SIGKILL)
                killed += 1
                log.warning("hängendes whisper-cli pid=%s etime=%s gekillt", pid, parts[2])
            except OSError:
                pass
        return killed

    def _cleanup_tmp() -> None:
        import shutil

        for p in Path("/tmp").glob("websdr-tr-*"):
            try:
                if not p.is_dir():
                    continue
                age = time.time() - p.stat().st_mtime
                if age > 3600:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass

    did = 0
    inflight: dict = {}
    sorter_thread: threading.Thread | None = None
    if sorter_on:
        sorter_thread = threading.Thread(
            target=_sorter_loop, name="vad-sorter", daemon=True
        )
        sorter_thread.start()
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            while True:
                _ping()
                now = time.time()
                if now - last_stale_check > 60:
                    last_stale_check = now
                    # Muss über Whisper-Timeout liegen (bis 60 Min), sonst Abbruch mitten im Job
                    n_old = db.reset_stale_running_transcripts(max_age_s=3900)
                    if n_old:
                        log.warning("stale running → pending: %d", n_old)
                    # Über Max-Timeout → hart beenden
                    _kill_orphan_whispers(min_age_s=3700)
                    _cleanup_tmp()

                counts = db.transcript_counts()
                pending = int(counts.get("pending") or 0)
                if pending == 0 and not inflight and not sorter_busy.is_set():
                    last_progress = now

                # Kein abgeschlossener Job seit stall_limit trotz Warteschlange
                if (
                    not args.once
                    and pending > 0
                    and (now - last_progress) > stall_limit_s
                ):
                    log.error(
                        "Worker stockt: pending=%d kein Fortschritt seit %.0fs – Neustart",
                        pending,
                        now - last_progress,
                    )
                    try:
                        from notify_telegram import alert_restart

                        alert_restart(
                            "transcript",
                            f"Pending={pending}, kein Fortschritt seit {now - last_progress:.0f}s.",
                        )
                    except Exception:
                        pass
                    sorter_stop.set()
                    _kill_orphan_whispers(min_age_s=0)
                    db.reset_stale_running_transcripts(max_age_s=0)
                    sd_stopping()
                    return 1

                # Immer prüfen – auch ohne dynamic (sonst Whisper mitten im QSO)
                busy = rx_recording_busy()
                target = desired_transcript_slots(
                    cfg, pending=pending + len(inflight), recording_busy=busy
                )
                if args.once:
                    target = 1
                if target != active_target or (now - last_slot_log) > 120:
                    if busy and target > 0:
                        why = "Aufnahme (1 Slot)"
                    elif busy:
                        why = "Aufnahme"
                    else:
                        why = "Warteschlange" if target > base_workers else "Basis"
                    log.info(
                        "Slots Ziel=%d+sorter=%s (inflight=%d pending≈%d dynamic=%s %s)",
                        target,
                        "1" if sorter_on else "0",
                        len(inflight),
                        pending,
                        bool(cfg.get("dynamic")),
                        why,
                    )
                    active_target = target
                    last_slot_log = now
                    try:
                        db.kv_set(
                            "transcript_slots",
                            {
                                "target": target,
                                "max": max_workers,
                                "base": base_workers,
                                "busy": busy,
                                "sorter": bool(sorter_on),
                                "sorter_busy": sorter_busy.is_set(),
                                "ts": db.utc_now(),
                            },
                        )
                    except Exception:
                        pass

                # Whisper-Claims (Sortierer parallel). Nur kurze Clips dem Sorter
                # vorbehalten – sonst verhungert der Whisper-Pool bei 5‑Min-Stau.
                reserve_s = min(90.0, float(sorter_max_dur)) if sorter_on else None
                slots = max(0, target - len(inflight))
                if args.once:
                    slots = max(0, 1 - did - len(inflight))
                for _ in range(slots):
                    stem = db.claim_next_transcript(
                        leave_short_to_sorter=bool(sorter_on and reserve_s),
                        max_duration_s=reserve_s,
                    )
                    # Fallback: nie den Pool leer laufen lassen bei Pending
                    if not stem and pending > 0:
                        stem = db.claim_next_transcript()
                    if not stem:
                        break
                    log.info(
                        "claim %s (pending≈%d slots=%d)",
                        stem,
                        max(0, pending - 1),
                        target,
                    )
                    fut = pool.submit(process_stem, stem, job_cfg, rec_root, raw)
                    inflight[fut] = stem

                if not inflight:
                    if args.once:
                        break
                    # Backfill drosseln – sonst Spam/CPU wenn nichts einzureihen ist
                    if cfg.get("backfill", {}).get("enabled", True):
                        if now - last_backfill_ts >= 60.0:
                            run_backfill(cfg, raw)
                            last_backfill_ts = now
                    # Bei Stau schneller erneut claimen (nicht 5s schlafen)
                    sleep_s = 1.0 if pending > 0 else max(5.0, float(args.loop_sleep))
                    time.sleep(sleep_s)
                    continue

                done, _ = wait(inflight.keys(), timeout=1.0, return_when=FIRST_COMPLETED)
                for fut in done:
                    stem = inflight.pop(fut)
                    try:
                        fut.result()
                        did += 1
                    except Exception as exc:  # noqa: BLE001
                        log.exception("%s", stem)
                        db.mark_transcript_error(stem, str(exc)[:400])
                    last_progress = time.time()
                if args.once and (did >= 1 or not inflight):
                    break
                if not args.once and not inflight:
                    time.sleep(1.0)
    finally:
        sorter_stop.set()
        if sorter_thread is not None:
            sorter_thread.join(timeout=5.0)
        sd_stopping()
    log.info("fertig (%d Jobs), Status=%s", did, db.transcript_counts())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
