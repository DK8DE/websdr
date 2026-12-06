#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hintergrund-Worker: Queues mehrerer Pis abarbeiten (älteste zuerst) via SSH."""

from __future__ import annotations

import shutil
import tempfile
import traceback
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, QThread, Signal

from .engines import ensure_engine_ready, transcribe
from .i18n import t
from .settings import enabled_pis, normalize_pis, pi_settings_probe
from .ssh_bridge import SshBridge, SshBridgeError, connect_and_discover


def _job_sort_key(job: dict[str, Any]) -> str:
    return str(
        job.get("start_utc")
        or job.get("created_utc")
        or job.get("updated_utc")
        or ""
    )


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
        self._settings: dict[str, Any] = {}
        self._bridges: dict[str, SshBridge] = {}
        self._stop = False
        self._running = False
        self._work_dir = Path(tempfile.gettempdir()) / "aufzeichnen_transcript_gui"

    def configure(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings or {})

    def request_stop(self) -> None:
        self._stop = True

    def is_busy(self) -> bool:
        return self._running

    def _close_all_bridges(self) -> None:
        for bridge in list(self._bridges.values()):
            try:
                bridge.close()
            except Exception:
                pass
        self._bridges.clear()

    def _ensure_bridge(self, pi: dict[str, Any], *, rediscover: bool = False) -> SshBridge:
        pid = str(pi.get("id") or "")
        bridge = self._bridges.get(pid)
        need_new = bridge is None or rediscover
        if need_new:
            if bridge is not None:
                try:
                    bridge.close()
                except Exception:
                    pass
            probe = pi_settings_probe(pi)
            bridge, info = connect_and_discover(probe)
            self._bridges[pid] = bridge
            pi["ssh_recordings_root"] = str(info.get("rec_root") or "")
            pi["storage_target"] = str(info.get("target") or "")
            label = f"{info.get('target')}: {info.get('rec_root')}"
            pi["storage_label"] = label
            info_out = dict(info)
            info_out["pi_id"] = pid
            info_out["pi_name"] = str(pi.get("name") or pi.get("host") or "")
            info_out["pi_host"] = str(pi.get("host") or "")
            self.storage_updated.emit(info_out)
            self.log.emit(
                t(
                    "worker.storage_pi",
                    name=info_out["pi_name"],
                    label=label,
                )
            )
        assert bridge is not None
        if not bridge.rec_root and str(pi.get("ssh_recordings_root") or ""):
            bridge.rec_root = str(pi.get("ssh_recordings_root") or "")
        return bridge

    def _annotate_jobs(self, pi: dict[str, Any], jobs: list) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for raw in jobs:
            if not isinstance(raw, dict):
                continue
            job = dict(raw)
            job["pi_id"] = str(pi.get("id") or "")
            job["pi_name"] = str(pi.get("name") or pi.get("host") or "")
            job["pi_host"] = str(pi.get("host") or "")
            out.append(job)
        return out

    def _collect_queues(self, *, rediscover: bool = False) -> list[dict[str, Any]]:
        pis = enabled_pis(self._settings)
        merged: list[dict[str, Any]] = []
        ok_n = 0
        err_parts: list[str] = []
        for pi in pis:
            try:
                bridge = self._ensure_bridge(pi, rediscover=rediscover)
                data = bridge.queue(limit=500)
                jobs = self._annotate_jobs(pi, list(data.get("jobs") or []))
                merged.extend(jobs)
                ok_n += 1
            except Exception as exc:  # noqa: BLE001
                name = str(pi.get("name") or pi.get("host") or "?")
                err_parts.append(f"{name}: {exc}")
                self.log.emit(t("worker.pi_error", name=name, msg=str(exc)))
        merged.sort(key=_job_sort_key)
        # persist updated per-pi storage fields back into settings snapshot
        all_pis = normalize_pis(self._settings)
        by_id = {p["id"]: p for p in pis}
        for p in all_pis:
            if p["id"] in by_id:
                src = by_id[p["id"]]
                for k in ("ssh_recordings_root", "storage_target", "storage_label"):
                    if src.get(k):
                        p[k] = src[k]
        self._settings["pis"] = all_pis
        summary = t("worker.queue_summary", jobs=len(merged), ok=ok_n, total=len(pis))
        if err_parts:
            summary += " · " + "; ".join(err_parts[:3])
        self.status_summary.emit(summary)
        return merged

    def refresh_queue(self) -> None:
        try:
            if not enabled_pis(self._settings):
                self.error.emit(t("worker.no_pis"))
                self.queue_updated.emit([])
                return
            jobs = self._collect_queues(rediscover=False)
            self.queue_updated.emit(jobs)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
        finally:
            self.idle.emit()

    def discover_only(self) -> None:
        try:
            pis = enabled_pis(self._settings)
            if not pis:
                self.error.emit(t("worker.no_pis"))
                return
            for pi in pis:
                try:
                    self._ensure_bridge(pi, rediscover=True)
                except Exception as exc:  # noqa: BLE001
                    self.log.emit(
                        t(
                            "worker.pi_error",
                            name=str(pi.get("name") or pi.get("host")),
                            msg=str(exc),
                        )
                    )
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

    def _pi_by_id(self, pi_id: str) -> dict[str, Any] | None:
        for pi in enabled_pis(self._settings):
            if str(pi.get("id")) == str(pi_id):
                return pi
        return None

    def _run_batch_inner(self) -> None:
        s = self._settings
        engine = str(s.get("engine") or "faster_whisper")
        model = str(s.get("model") or "small")
        device = str(s.get("device") or "auto")
        language = str(s.get("language") or "de")
        ready = ensure_engine_ready(
            engine, model, device, fetch=True, progress=lambda m: self.log.emit(str(m))
        )
        if ready:
            self.error.emit(ready)
            return
        if not enabled_pis(s):
            self.error.emit(t("worker.no_pis"))
            return

        self._work_dir.mkdir(parents=True, exist_ok=True)
        done_n = err_n = 0
        while not self._stop:
            try:
                jobs = self._collect_queues(rediscover=False)
            except Exception as exc:  # noqa: BLE001
                self.error.emit(str(exc))
                break
            self.queue_updated.emit(jobs)
            if not jobs:
                self.log.emit(t("worker.queue_empty"))
                break
            if self._stop:
                break
            job = jobs[0]
            stem = str(job.get("stem") or "")
            pi_id = str(job.get("pi_id") or "")
            pi = self._pi_by_id(pi_id)
            if not stem or pi is None:
                break
            try:
                bridge = self._ensure_bridge(pi, rediscover=False)
            except Exception as exc:  # noqa: BLE001
                self.error.emit(t("worker.ssh", msg=exc))
                break
            try:
                claimed = bridge.claim(stem)
                job = claimed.get("job") or job
                job["pi_id"] = pi_id
                job["pi_name"] = str(pi.get("name") or pi.get("host") or "")
                job["pi_host"] = str(pi.get("host") or "")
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
                    "worker.start_pi",
                    stem=stem,
                    engine=engine,
                    model=model,
                    target=bridge.storage_target or "?",
                    pi=str(pi.get("name") or pi.get("host") or ""),
                )
            )
            tmp_dir = self._work_dir / f"{pi_id}_{stem}"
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
                    language=language,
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
                    lang=language,
                    model=model_id,
                )
                ok = True
                msg = model_id
                done_n += 1
                self.log.emit(
                    t("worker.done", stem=stem, model=model_id, n=len(segs))
                )
            except InterruptedError:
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
