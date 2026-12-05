#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hintergrund-Worker: Queue abarbeiten (älteste zuerst) via SSH."""

from __future__ import annotations

import shutil
import tempfile
import traceback
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, QThread, Signal

from .engines import ensure_engine_ready, transcribe
from .i18n import t
from .ssh_bridge import SshBridge, SshBridgeError, connect_and_discover


class TranscriptWorker(QObject):
    log = Signal(str)
    job_started = Signal(str)
    job_finished = Signal(str, bool, str)
    queue_updated = Signal(list)
    storage_updated = Signal(dict)
    idle = Signal()
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._settings: dict[str, Any] = {}
        self._bridge: Optional[SshBridge] = None
        self._stop = False
        self._running = False
        self._work_dir = Path(tempfile.gettempdir()) / "aufzeichnen_transcript_gui"

    def configure(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings or {})

    def request_stop(self) -> None:
        self._stop = True

    def is_busy(self) -> bool:
        return self._running

    def _ensure_bridge(self, *, rediscover: bool = False) -> SshBridge:
        s = self._settings
        need_new = self._bridge is None or rediscover
        if need_new:
            if self._bridge is not None:
                try:
                    self._bridge.close()
                except Exception:
                    pass
            bridge, info = connect_and_discover(s)
            self._bridge = bridge
            self._settings["ssh_recordings_root"] = str(info.get("rec_root") or "")
            self._settings["storage_target"] = str(info.get("target") or "")
            label = f"{info.get('target')}: {info.get('rec_root')}"
            self._settings["storage_label"] = label
            self.storage_updated.emit(dict(info))
            self.log.emit(t("worker.storage", label=label))
        assert self._bridge is not None
        if not self._bridge.rec_root and str(s.get("ssh_recordings_root") or ""):
            self._bridge.rec_root = str(s.get("ssh_recordings_root") or "")
        return self._bridge

    def refresh_queue(self) -> None:
        try:
            bridge = self._ensure_bridge(rediscover=not bool(self._settings.get("ssh_recordings_root")))
            data = bridge.queue(limit=500)
            jobs = data.get("jobs") or []
            self.queue_updated.emit(list(jobs))
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
        finally:
            self.idle.emit()

    def discover_only(self) -> None:
        try:
            self._ensure_bridge(rediscover=True)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
        finally:
            self.idle.emit()

    def run_batch(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop = False
        try:
            self._run_batch_inner()
        finally:
            self._running = False
            self.idle.emit()

    def _run_batch_inner(self) -> None:
        s = self._settings
        engine = str(s.get("engine") or "faster_whisper")
        model = str(s.get("model") or "small")
        device = str(s.get("device") or "auto")
        ready = ensure_engine_ready(
            engine, model, device, fetch=True, progress=lambda m: self.log.emit(str(m))
        )
        if ready:
            self.error.emit(ready)
            return
        try:
            bridge = self._ensure_bridge(rediscover=not bool(s.get("ssh_recordings_root")))
        except Exception as exc:  # noqa: BLE001
            self.error.emit(t("worker.ssh", msg=exc))
            return

        self._work_dir.mkdir(parents=True, exist_ok=True)
        done_n = err_n = 0
        while not self._stop:
            try:
                data = bridge.queue(limit=50)
            except SshBridgeError as exc:
                self.error.emit(str(exc))
                break
            jobs = list(data.get("jobs") or [])
            self.queue_updated.emit(jobs)
            if not jobs:
                self.log.emit(t("worker.queue_empty"))
                break
            if self._stop:
                break
            job = jobs[0]
            stem = str(job.get("stem") or "")
            if not stem:
                break
            try:
                claimed = bridge.claim(stem)
                job = claimed.get("job") or job
            except SshBridgeError as exc:
                if "not_pending" in str(exc):
                    self.log.emit(t("worker.skip_taken", stem=stem))
                    continue
                self.error.emit(str(exc))
                break

            if self._stop:
                try:
                    bridge.fail(stem, "stop", requeue=True)
                except Exception:  # noqa: BLE001
                    pass
                self.log.emit(t("worker.stop_requeue", stem=stem))
                break

            self.job_started.emit(stem)
            self.log.emit(
                t(
                    "worker.start",
                    stem=stem,
                    engine=engine,
                    model=model,
                    target=bridge.storage_target,
                )
            )
            tmp_dir = self._work_dir / stem
            ok = False
            msg = ""
            try:
                mp3 = bridge.fetch_mp3(job, tmp_dir)
                if self._stop:
                    raise InterruptedError("stop")
                tok, text, segs, model_id = transcribe(
                    mp3,
                    engine=engine,
                    model=model,
                    language=str(s.get("language") or "de"),
                    device=device,
                    threads=int(s.get("threads") or 4),
                )
                if not tok:
                    raise RuntimeError(model_id or "Transkription fehlgeschlagen")
                if str(model_id).startswith("empty:"):
                    text = ""
                    segs = []
                bridge.complete(
                    stem,
                    text=text,
                    segments=segs,
                    lang=str(s.get("language") or "de"),
                    model=model_id,
                )
                ok = True
                msg = model_id
                done_n += 1
                self.log.emit(
                    t("worker.done", stem=stem, model=model_id, n=len(segs))
                )
            except InterruptedError:
                err_n += 0
                msg = "stop"
                self.log.emit(t("worker.stop_requeue", stem=stem))
                try:
                    bridge.fail(stem, "stop", requeue=True)
                except Exception as fail_exc:  # noqa: BLE001
                    self.log.emit(t("worker.fail_cli", msg=fail_exc))
                break
            except Exception as exc:  # noqa: BLE001
                err_n += 1
                msg = str(exc)
                self.log.emit(t("worker.err", stem=stem, msg=msg))
                requeue = "metadata_errors" in msg or "ffmpeg" in msg.lower()
                if self._stop:
                    requeue = True
                try:
                    bridge.fail(stem, msg[:400], requeue=requeue)
                except Exception as fail_exc:  # noqa: BLE001
                    self.log.emit(t("worker.fail_cli", msg=fail_exc))
            finally:
                try:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass
                self.job_finished.emit(stem, ok, msg)

        self.log.emit(t("worker.batch_end", ok=done_n, err=err_n))


class WorkerThread(QThread):
    def __init__(self, worker: TranscriptWorker, mode: str = "batch") -> None:
        super().__init__()
        self.worker = worker
        self.mode = mode

    def run(self) -> None:
        try:
            if self.mode == "refresh":
                self.worker.refresh_queue()
            elif self.mode == "discover":
                self.worker.discover_only()
            else:
                self.worker.run_batch()
        except Exception:  # noqa: BLE001
            self.worker.error.emit(traceback.format_exc())
