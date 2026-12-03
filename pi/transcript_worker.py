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
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from runtime_home import HOME

BIN = Path(__file__).resolve().parent
sys.path.insert(0, str(BIN))

import db  # noqa: E402
from config_loader import load_config  # noqa: E402
from transcripts import (  # noqa: E402
    load_sidecar,
    relay_wants_transcript,
    sidecar_path,
    transcript_cfg,
    transcribe_mp3,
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


def process_stem(stem: str, cfg: dict, rec_root: Path, raw: dict | None = None) -> bool:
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
        log.info("%s: Sidecar übernommen (%d Segmente) von %s", stem, len(segs), side)
        return True

    ok, text, segs, err_or_model = transcribe_mp3(mp3, cfg)
    if not ok:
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


def catchup_ftp_sidecars(
    rec_root: Path, raw: dict | None, *, limit: int = 500
) -> int:
    """Erledigte Transkripte: Sidecar auf FTP nachliefern (Backfill nach Bugfix)."""
    rows = db.get_conn().execute(
        """SELECT t.stem
           FROM transcripts t
           JOIN deliveries d ON d.stem=t.stem AND d.target='ftp' AND d.status='completed'
           WHERE t.status='done'
           ORDER BY t.updated_utc DESC
           LIMIT ?""",
        (int(limit),),
    ).fetchall()
    ok = 0
    for r in rows:
        stem = str(r["stem"])
        row = db.get_recording(stem)
        if row is None:
            continue
        d = db.locate_dir(rec_root, row)
        meta_path = d / row["meta"]
        if meta_path.is_file():
            try:
                from json_index import update_index_after_recording

                update_index_after_recording(meta_path)
            except Exception:
                pass
        if _upload_ftp_sidecar(d, stem, row, rec_root, raw):
            ok += 1
    return ok


def run_backfill(cfg: dict, raw: dict | None = None) -> dict:
    bf = cfg.get("backfill") or {}
    if not bf.get("enabled", True):
        log.info("Backfill deaktiviert")
        return {"queued": 0, "scanned": 0}
    allow = None
    if raw is not None:
        allow = lambda rid, _raw=raw: relay_wants_transcript(_raw, rid)
    stats = db.backfill_transcripts(
        batch_size=int(bf.get("batch_size") or 30),
        min_duration_s=float(cfg.get("min_duration_s") or 2.5),
        order=str(bf.get("order") or "newest"),
        force=False,
        allow_relay=allow,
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
) -> dict[str, int]:
    """
    USB/NAS: rec/**/*.transcript.json in die DB übernehmen (PC-Archiv-Lauf).
    Aktualisiert danach Index-Snippets und Search-Export.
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
            if not existing or not (existing.get("text") or existing.get("segments")):
                stats["skipped"] += 1
                continue
            segs = existing.get("segments") or []
            text = str(existing.get("text") or "")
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
        n = catchup_ftp_sidecars(rec_root, raw, limit=int(args.catchup_ftp_sidecars))
        log.info("FTP-Sidecar-Catchup: %d hochgeladen (Limit %s)", n, args.catchup_ftp_sidecars)
        return 0 if n >= 0 else 1

    if args.import_sidecars:
        # Import auch bei disabled erlaubt (Archiv vom PC)
        stats = import_sidecars_from_archive(
            raw, force=bool(args.import_force), limit=int(args.import_limit or 0)
        )
        log.info("Import fertig: %s", stats)
        return 0 if stats.get("errors", 0) == 0 or stats.get("imported", 0) else 1

    if not cfg.get("enabled"):
        log.info("transcript.enabled=false – Worker beendet")
        return 0

    try:
        target_nice = max(0, min(19, int(cfg.get("nice") or 15)))
        os.setpriority(os.PRIO_PROCESS, 0, target_nice)
    except (OSError, PermissionError, AttributeError, ValueError):
        pass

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

    # threads = parallele Whisper-Jobs; je Job 1 CPU-Thread (Deckel = Nice/CPUQuota)
    n_workers = max(1, min(4, int(cfg.get("threads") or 2)))
    if args.once:
        n_workers = 1
    job_cfg = dict(cfg)
    job_cfg["threads"] = 1
    log.info("parallele Jobs=%d (whisper -t 1 je Job)", n_workers)

    did = 0
    inflight: dict = {}
    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        while True:
            slots = n_workers - len(inflight)
            if args.once:
                slots = max(0, 1 - did - len(inflight))
            for _ in range(slots):
                stem = db.claim_next_transcript()
                if not stem:
                    break
                fut = pool.submit(process_stem, stem, job_cfg, rec_root, raw)
                inflight[fut] = stem

            if not inflight:
                if args.once:
                    break
                if cfg.get("backfill", {}).get("enabled", True):
                    run_backfill(cfg, raw)
                time.sleep(max(5.0, float(args.loop_sleep)))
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
            if args.once and (did >= 1 or not inflight):
                break
            if not args.once and not inflight:
                time.sleep(1.0)
    log.info("fertig (%d Jobs), Status=%s", did, db.transcript_counts())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
