#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CLI für PC-Transkript-GUI über SSH (ohne Web-Login).

  python transcript_remote_cli.py storage
  python transcript_remote_cli.py queue [--limit 200]
  python transcript_remote_cli.py claim STEM
  python transcript_remote_cli.py complete STEM --json-file /tmp/result.json
  python transcript_remote_cli.py fail STEM --error "…" [--requeue]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _cfg():
    from config_loader import load_config

    return load_config()


def cmd_storage(_: argparse.Namespace) -> int:
    """NAS bevorzugen, sonst USB – liefert rec/-Root für SFTP."""
    from storage_fs import is_mount_usable, target_root
    from storage_targets import DEFAULT_STORAGE, get_storage

    cfg = _cfg()
    st = get_storage(cfg.raw)
    candidates: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None

    # User-Wunsch: NAS vor USB
    for key in ("nas", "usb"):
        tcfg = dict(st.get(key) or {})
        enabled = bool(tcfg.get("enabled"))
        mp = str(tcfg.get("mount_point") or DEFAULT_STORAGE[key]["mount_point"])
        subdir = str(tcfg.get("subdir") or DEFAULT_STORAGE[key]["subdir"] or "websdr")
        uuid = str(tcfg.get("uuid") or "") if key == "usb" else ""
        ok = False
        msg = "disabled"
        if enabled:
            ok, msg = is_mount_usable(Path(mp), expect_uuid=uuid)
            if not ok and key == "nas":
                try:
                    from storage_nas import ensure_mounted, load_nas_cred

                    ok, msg = ensure_mounted(tcfg, load_nas_cred())
                except Exception as exc:  # noqa: BLE001
                    ok, msg = False, str(exc)
            if not ok and key == "usb" and uuid:
                ok, msg = is_mount_usable(Path(mp))
        root = target_root(mp, subdir)
        rec = root / "rec"
        entry = {
            "target": key,
            "enabled": enabled,
            "usable": bool(ok),
            "message": msg,
            "mount_point": mp,
            "subdir": subdir,
            "root": str(root),
            "rec_root": str(rec),
        }
        candidates.append(entry)
        if chosen is None and enabled and ok:
            chosen = entry

    # Fallback: lokales recordings (tmpfs/SD), falls weder NAS noch USB
    if chosen is None:
        local = Path(cfg.recordings_dir)
        chosen = {
            "target": "local",
            "enabled": True,
            "usable": local.is_dir(),
            "message": "fallback local recordings",
            "mount_point": str(local),
            "subdir": "",
            "root": str(local),
            "rec_root": str(local),
        }

    out = {
        "ok": True,
        "target": chosen.get("target"),
        "rec_root": chosen.get("rec_root"),
        "mount_point": chosen.get("mount_point"),
        "subdir": chosen.get("subdir"),
        "candidates": candidates,
        "home": str(Path.home()),
        "config": str(cfg.path),
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    import db

    jobs = db.list_pending_transcripts_oldest(int(args.limit or 200))
    print(json.dumps({"ok": True, "count": len(jobs), "jobs": jobs}, ensure_ascii=False))
    return 0


def cmd_claim(args: argparse.Namespace) -> int:
    import db

    stem = str(args.stem or "").strip()
    if not stem:
        print(json.dumps({"ok": False, "error": "stem"}))
        return 2
    if not db.claim_transcript_stem(stem):
        print(json.dumps({"ok": False, "error": "not_pending", "stem": stem}))
        return 1
    row = db.get_recording(stem)
    job: dict[str, Any] = {"stem": stem}
    if row is not None:
        job.update(
            {
                "relay": str(row["relay"] or ""),
                "relay_name": str(row["relay_name"] or ""),
                "day": str(row["day"] or ""),
                "duration_s": float(row["duration_s"] or 0),
                "start_utc": str(row["start_utc"] or ""),
                "mp3": str(row["mp3"] or ""),
                "rel_dir": str(row["rel_dir"] or ""),
            }
        )
    print(json.dumps({"ok": True, "job": job}, ensure_ascii=False))
    return 0


def cmd_complete(args: argparse.Namespace) -> int:
    import db
    from transcripts import sidecar_path, write_sidecar

    stem = str(args.stem or "").strip()
    path = Path(args.json_file)
    if not stem or not path.is_file():
        print(json.dumps({"ok": False, "error": "stem_or_file"}))
        return 2
    data = json.loads(path.read_text(encoding="utf-8"))
    text = str(data.get("text") or "")
    lang = str(data.get("lang") or "de")
    model = str(data.get("model") or "")[:80]
    segs_in = data.get("segments") or []
    segments: list[dict[str, Any]] = []
    if isinstance(segs_in, list):
        for seg in segs_in:
            if not isinstance(seg, dict):
                continue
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
            segments.append({"start_s": start_s, "end_s": end_s, "text": t})
    db.save_transcript_result(stem, text=text, segments=segments, lang=lang, model=model)
    sidecar_written = False
    try:
        row = db.get_recording(stem)
        if row is not None:
            cfg = _cfg()
            d = db.locate_dir(cfg.recordings_dir, row)
            mp3_name = Path(str(row["mp3"] or f"{stem}.mp3")).name
            mp3 = d / mp3_name
            side = sidecar_path(d if not mp3.is_file() else mp3, stem)
            write_sidecar(side, stem=stem, text=text, segments=segments, lang=lang, model=model)
            sidecar_written = True
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": True, "stem": stem, "sidecar": False, "sidecar_error": str(exc)[:160]}))
        return 0
    deliver: dict[str, Any] = {}
    try:
        from transcript_worker import finalize_remote_transcript

        deliver = finalize_remote_transcript(stem)
    except Exception as exc:  # noqa: BLE001
        deliver = {"ok": False, "error": str(exc)[:160]}
    print(
        json.dumps(
            {
                "ok": True,
                "stem": stem,
                "sidecar": sidecar_written,
                "deliver": deliver,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_fail(args: argparse.Namespace) -> int:
    import db

    stem = str(args.stem or "").strip()
    err = str(args.error or "remote fail")[:500]
    if not stem:
        print(json.dumps({"ok": False, "error": "stem"}))
        return 2
    if args.requeue:
        # error/skipped/running/done → pending (nicht nur running→pending)
        db.requeue_transcript_job(stem)
    else:
        db.mark_transcript_error(stem, err)
    print(json.dumps({"ok": True, "stem": stem, "requeue": bool(args.requeue)}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Transkript Remote-CLI (SSH)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("storage")
    p_st.set_defaults(func=cmd_storage)

    p_q = sub.add_parser("queue")
    p_q.add_argument("--limit", type=int, default=200)
    p_q.set_defaults(func=cmd_queue)

    p_c = sub.add_parser("claim")
    p_c.add_argument("stem")
    p_c.set_defaults(func=cmd_claim)

    p_done = sub.add_parser("complete")
    p_done.add_argument("stem")
    p_done.add_argument("--json-file", required=True)
    p_done.set_defaults(func=cmd_complete)

    p_fail = sub.add_parser("fail")
    p_fail.add_argument("stem")
    p_fail.add_argument("--error", default="remote fail")
    p_fail.add_argument("--requeue", action="store_true")
    p_fail.set_defaults(func=cmd_fail)

    args = ap.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
