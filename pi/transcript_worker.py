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
    side = sidecar_path(d, stem)
    # Sidecar schon da → übernehmen ohne Neu-Lauf
    existing = load_sidecar(side)
    if existing and (existing.get("text") or existing.get("segments")):
        segs = existing.get("segments") or []
        text = str(existing.get("text") or "")
        db.save_transcript_result(
            stem,
            text=text,
            segments=segs,
            lang=str(existing.get("lang") or cfg.get("language") or ""),
            model=str(existing.get("model") or ""),
        )
        _refresh_index_and_deliver(d, stem, row)
        log.info("%s: Sidecar übernommen (%d Segmente)", stem, len(segs))
        return True

    ok, text, segs, err_or_model = transcribe_mp3(mp3, cfg)
    if not ok:
        db.mark_transcript_error(stem, err_or_model)
        log.warning("%s: %s", stem, err_or_model)
        return False
    write_sidecar(
        side,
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
    _refresh_index_and_deliver(d, stem, row)
    log.info("%s: done (%d Segmente, %d Zeichen)", stem, len(segs), len(text))
    return True


def _refresh_index_and_deliver(day_dir: Path, stem: str, row) -> None:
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
    side = day_dir / f"{stem}.transcript.json"
    if not side.is_file():
        return
    try:
        deliv = db.get_conn().execute(
            "SELECT target, status FROM deliveries WHERE stem=? AND status='completed'",
            (stem,),
        ).fetchall()
    except Exception:
        return
    targets = {str(r["target"]) for r in deliv}
    if "ftp" in targets:
        try:
            from ftp_creds import load_cred
            from ftp_upload import Remote, remote_recording_dir

            with Remote(load_cred()) as rem:
                rdir = remote_recording_dir(row["relay"], row["day"])
                rem.put(side, f"{rdir}/{side.name}", atomic=True)
        except Exception as exc:  # noqa: BLE001
            log.debug("FTP-Sidecar nachliefern: %s", exc)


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


def main() -> int:
    ap = argparse.ArgumentParser(description="WebSDR Transkript-Worker")
    ap.add_argument("--once", action="store_true", help="höchstens einen Job")
    ap.add_argument("--backfill", action="store_true", help="Altbestand einreihen")
    ap.add_argument("--loop-sleep", type=float, default=15.0)
    args = ap.parse_args()

    try:
        raw = load_config(HOME / "config.json").raw
    except Exception as exc:  # noqa: BLE001
        log.error("Config: %s", exc)
        return 1
    cfg = transcript_cfg(raw)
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
        run_backfill(cfg, raw)

    rec_root = _recordings_root(raw)
    did = 0
    while True:
        stem = db.claim_next_transcript()
        if not stem:
            if args.once:
                break
            # Gelegentlich nachfüllen
            if cfg.get("backfill", {}).get("enabled", True):
                run_backfill(cfg, raw)
            time.sleep(max(5.0, float(args.loop_sleep)))
            continue
        try:
            process_stem(stem, cfg, rec_root, raw)
            did += 1
        except Exception as exc:  # noqa: BLE001
            log.exception("%s", stem)
            db.mark_transcript_error(stem, str(exc)[:400])
        if args.once:
            break
        time.sleep(1.0)
    log.info("fertig (%d Jobs), Status=%s", did, db.transcript_counts())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
