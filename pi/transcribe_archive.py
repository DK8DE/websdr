#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Archiv-Transkription (Windows/LAN): MP3-Baum → *.transcript.json neben den Dateien.

Beispiel:
  set PYTHONPATH=d:\\Aufzeichnen\\pi
  python pi/transcribe_archive.py --root \\\\backup\\Projekte\\RL-Aufzeichnungen\\rec

Tools: d:\\Aufzeichnen\\tools\\bin (ffmpeg, whisper-cli) und tools\\models\\ggml-base.bin
Später auf dem Pi (ohne erneutes Whisper):
  python transcript_worker.py --import-sidecars
(übernimmt USB/NAS rec/**/*.transcript.json in die DB + Search-Index).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterator, Optional

# Repo-Root / tools neben pi/
_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
_TOOLS = _REPO / "tools"
_BIN = _TOOLS / "bin"
_MODELS = _TOOLS / "models"
_LOG_DIR = _TOOLS / "logs"

DEFAULT_ROOT = r"\\backup\Projekte\RL-Aufzeichnungen\rec"

log = logging.getLogger("transcribe_archive")


def _ensure_tools_on_path() -> None:
    """ffmpeg/whisper-cli (+ DLLs) aus tools/bin finden."""
    bin_s = str(_BIN)
    path = os.environ.get("PATH") or ""
    if bin_s not in path.split(os.pathsep):
        os.environ["PATH"] = bin_s + os.pathsep + path
    # Windows: DLL-Suche oft über CWD / exe-dir – whisper-cli liegt in tools/bin
    try:
        if hasattr(os, "add_dll_directory") and _BIN.is_dir():
            os.add_dll_directory(str(_BIN))
    except OSError:
        pass


def _default_threads() -> int:
    n = os.cpu_count() or 4
    return max(1, min(8, n - 1))


def build_cfg(
    *,
    language: str,
    threads: int,
    model: str,
    min_duration_s: float,
) -> dict[str, Any]:
    model = (model or "base").strip().lower()
    if model not in ("tiny", "base", "small", "medium"):
        model = "base"
    model_path = _MODELS / f"ggml-{model}.bin"
    binary = _BIN / "whisper-cli.exe"
    if not binary.is_file():
        binary = _BIN / "whisper-cli"
    return {
        "enabled": True,
        "language": language,
        "threads": threads,
        "min_duration_s": float(min_duration_s),
        "binary": str(binary),
        "model_path": str(model_path),
        "model": model,
    }


def iter_jobs(root: Path, relay: str = "") -> Iterator[tuple[Path, Path, str]]:
    """Yield (meta_path, mp3_path, stem) unter root/{relay}/{day}/."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Root fehlt: {root}")

    relay_dirs: list[Path]
    if relay:
        relay_dirs = [root / relay]
    else:
        relay_dirs = sorted(p for p in root.iterdir() if p.is_dir())

    for rdir in relay_dirs:
        if not rdir.is_dir():
            continue
        for day_dir in sorted(p for p in rdir.iterdir() if p.is_dir()):
            try:
                names = os.listdir(day_dir)
            except OSError as exc:
                log.warning("Ordner unlesbar %s: %s", day_dir, exc)
                continue
            for name in sorted(names):
                if not name.endswith(".json"):
                    continue
                if ".waveform." in name or ".transcript." in name:
                    continue
                stem = name[:-5]
                meta = day_dir / name
                mp3 = day_dir / f"{stem}.mp3"
                if not mp3.is_file():
                    continue
                yield meta, mp3, stem


def _meta_duration_s(meta_path: Path) -> float:
    try:
        from transcripts import _loads_json_bytes

        data = _loads_json_bytes(meta_path.read_bytes())
        return float((data or {}).get("duration_s") or 0)
    except (OSError, json.JSONDecodeError, TypeError, ValueError, UnicodeError):
        return 0.0


def process_one(
    meta: Path,
    mp3: Path,
    stem: str,
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    force: bool = False,
) -> str:
    """
    Returns status: done|skip_exists|skip_short|error|dry_run
    """
    from transcripts import load_sidecar, sidecar_path, transcribe_mp3, write_sidecar

    side = sidecar_path(mp3.parent, stem)
    if side.is_file() and not force:
        prev = load_sidecar(side)
        if prev and str(prev.get("text") or "").strip():
            return "skip_exists"
        # leeres Sidecar → neu versuchen

    dur = _meta_duration_s(meta)
    min_d = float(cfg.get("min_duration_s") or 2.5)
    if dur > 0 and dur < min_d:
        return "skip_short"

    if dry_run:
        return "dry_run"

    ok, text, segs, err_or_model = transcribe_mp3(mp3, cfg)
    if not ok:
        log.error("%s: %s", stem, err_or_model)
        return "error"

    write_sidecar(
        side,
        stem=stem,
        text=text or "",
        segments=segs,
        lang=str(cfg.get("language") or "de"),
        model=str(err_or_model or cfg.get("model") or ""),
    )
    return "done"


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Archiv-Transkription → Sidecars auf SMB/Ordner")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="Aufnahme-Wurzel (rec/)")
    ap.add_argument("--relay", default="", help="Nur dieses Relais (Ordnername)")
    ap.add_argument("--limit", type=int, default=0, help="Max. Dateien (0=alle)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="Vorhandene Sidecars überschreiben")
    ap.add_argument("--language", default="de")
    ap.add_argument("--model", default="base", choices=("tiny", "base", "small", "medium"))
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1, help="Parallele Jobs (1 empfohlen)")
    ap.add_argument("--min-duration", type=float, default=2.5)
    ap.add_argument("--log-file", default="", help="Logdatei (Default tools/logs/...)")
    args = ap.parse_args(argv)

    _ensure_tools_on_path()
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = Path(args.log_file) if args.log_file else (_LOG_DIR / "transcribe_archive.log")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )

    threads = int(args.threads) if args.threads > 0 else _default_threads()
    cfg = build_cfg(
        language=args.language,
        threads=threads,
        model=args.model,
        min_duration_s=args.min_duration,
    )

    if not Path(cfg["binary"]).is_file():
        log.error("whisper-cli fehlt: %s", cfg["binary"])
        return 2
    if not Path(cfg["model_path"]).is_file():
        log.error("Modell fehlt: %s", cfg["model_path"])
        return 2
    if not (_BIN / "ffmpeg.exe").is_file() and not (_BIN / "ffmpeg").is_file():
        # shutil.which nach PATH-Patch
        import shutil

        if not shutil.which("ffmpeg"):
            log.error("ffmpeg fehlt in %s", _BIN)
            return 2

    root = Path(args.root)
    log.info(
        "Start root=%s relay=%s model=%s threads=%d workers=%d dry_run=%s",
        root,
        args.relay or "*",
        cfg["model"],
        threads,
        max(1, args.workers),
        args.dry_run,
    )

    jobs = list(iter_jobs(root, args.relay.strip()))
    if args.limit and args.limit > 0:
        jobs = jobs[: args.limit]
    total = len(jobs)
    log.info("Jobs: %d", total)
    if total == 0:
        return 0

    stats = {
        "done": 0,
        "skip_exists": 0,
        "skip_short": 0,
        "error": 0,
        "dry_run": 0,
    }
    t0 = time.time()
    workers = max(1, int(args.workers))

    def _run(item: tuple[Path, Path, str]) -> str:
        meta, mp3, stem = item
        try:
            return process_one(
                meta, mp3, stem, cfg, dry_run=args.dry_run, force=args.force
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("%s: %s", stem, exc)
            return "error"

    done_n = 0
    if workers == 1:
        for item in jobs:
            st = _run(item)
            stats[st] = stats.get(st, 0) + 1
            done_n += 1
            if done_n % 25 == 0 or done_n == total:
                elapsed = time.time() - t0
                rate = done_n / elapsed if elapsed > 0 else 0
                log.info(
                    "Fortschritt %d/%d (%.2f/s) %s",
                    done_n,
                    total,
                    rate,
                    {k: v for k, v in stats.items() if v},
                )
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_run, j): j for j in jobs}
            for fut in as_completed(futs):
                st = fut.result()
                stats[st] = stats.get(st, 0) + 1
                done_n += 1
                if done_n % 25 == 0 or done_n == total:
                    elapsed = time.time() - t0
                    rate = done_n / elapsed if elapsed > 0 else 0
                    log.info(
                        "Fortschritt %d/%d (%.2f/s) %s",
                        done_n,
                        total,
                        rate,
                        {k: v for k, v in stats.items() if v},
                    )

    elapsed = time.time() - t0
    log.info("Fertig in %.1fs — %s", elapsed, stats)
    log.info("Log: %s", log_path)
    return 1 if stats.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
