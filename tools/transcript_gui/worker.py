#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Qt-Adapter um BatchRunner (GUI-Hintergrund-Worker)."""

from __future__ import annotations

import traceback
from typing import Any, Optional

from PySide6.QtCore import QObject, QThread, Signal

from .batch_runner import BatchCallbacks, BatchRunner


class TranscriptWorker(QObject):
    log = Signal(str)
    job_started = Signal(str)
    job_finished = Signal(str, bool, str)
    queue_updated = Signal(list)
    storage_updated = Signal(dict)
    status_summary = Signal(str)
    idle = Signal()
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._runner = BatchRunner(
            BatchCallbacks(
                on_log=lambda m: self.log.emit(m),
                on_queue=lambda j: self.queue_updated.emit(j),
                on_job_started=lambda s: self.job_started.emit(s),
                on_job_finished=lambda s, o, m: self.job_finished.emit(s, o, m),
                on_storage=lambda i: self.storage_updated.emit(i),
                on_status_summary=lambda s: self.status_summary.emit(s),
                on_error=lambda e: self.error.emit(e),
                should_stop=lambda: False,
            )
        )

    def configure(self, settings: dict[str, Any]) -> None:
        self._runner.configure(settings)

    def request_stop(self) -> None:
        self._runner.request_stop()

    def is_busy(self) -> bool:
        return self._runner.is_busy()

    def refresh_queue(self) -> None:
        try:
            self._runner.refresh_queue()
        finally:
            self.idle.emit()

    def discover_only(self) -> None:
        try:
            self._runner.discover_only()
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
        finally:
            self.idle.emit()

    def run_batch(self) -> None:
        try:
            self._runner.run_batch()
        finally:
            self.idle.emit()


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
