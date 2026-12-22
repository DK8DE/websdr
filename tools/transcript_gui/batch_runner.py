#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Headless Batch-Runner (GUI + CLI) – Queues mehrerer Pis via SSH."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .engines import cancel_active_subprocesses, ensure_engine_ready, transcribe
from .i18n import t
from .settings import enabled_pis, normalize_pis, pi_settings_probe
from .ssh_bridge import SshBridge, SshBridgeError, connect_and_discover

LogCb = Callable[[str], None]
QueueCb = Callable[[list], None]
JobStartCb = Callable[[str], None]
JobDoneCb = Callable[[str, bool, str], None]
StorageCb = Callable[[dict], None]
SummaryCb = Callable[[str], None]
ErrorCb = Callable[[str], None]
StopCheck = Callable[[], bool]


def _job_sort_key(job: dict[str, Any]) -> str:
    return str(
        job.get("start_utc")
        or job.get("created_utc")
        or job.get("updated_utc")
        or ""
    )


def config_is_ready(settings: dict[str, Any] | None = None) -> bool:
    """Mindestens ein enabled Pi mit Host und User (Passwort oder SSH-Key)."""
    from .settings import load_settings

    data = settings if settings is not None else load_settings()
    pis = enabled_pis(data)
    if not pis:
        return False
    for p in pis:
        if str(p.get("host") or "").strip() and str(p.get("user") or "").strip():
            return True
    return False


@dataclass
class BatchCallbacks:
    on_log: LogCb = field(default=lambda _m: None)
    on_queue: QueueCb = field(default=lambda _j: None)
    # Echte Anzahl offener Jobs (Queue-Liste ist auf 500 begrenzt)
    on_queue_total: Callable[[int], None] = field(default=lambda _n: None)
    on_job_started: JobStartCb = field(default=lambda _s: None)
    on_job_finished: JobDoneCb = field(default=lambda _s, _o, _m: None)
    on_storage: StorageCb = field(default=lambda _i: None)
    on_status_summary: SummaryCb = field(default=lambda _s: None)
    on_error: ErrorCb = field(default=lambda _e: None)
    should_stop: StopCheck = field(default=lambda: False)


class BatchRunner:
    """Gemeinsame Abarbeitungslogik ohne Qt."""

    def __init__(self, callbacks: BatchCallbacks | None = None) -> None:
        self.cb = callbacks or BatchCallbacks()
        self._settings: dict[str, Any] = {}
        self._bridges: dict[str, SshBridge] = {}
        self._stop = False
        self._running = False
        self.queue_total = 0
        self._work_dir = Path(tempfile.gettempdir()) / "aufzeichnen_transcript_gui"

    def configure(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings or {})

    @property
    def settings(self) -> dict[str, Any]:
        return self._settings

    def request_stop(self) -> None:
        self._stop = True
        cancel_active_subprocesses()

    def is_busy(self) -> bool:
        return self._running

    def _stopped(self) -> bool:
        return self._stop or bool(self.cb.should_stop())

    def close_bridges(self) -> None:
        for bridge in list(self._bridges.values()):
            try:
                bridge.close()
            except Exception:  # noqa: BLE001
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
                except Exception:  # noqa: BLE001
                    pass
            probe = pi_settings_probe(pi, self._settings)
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
            self.cb.on_storage(info_out)
            self.cb.on_log(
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

    def collect_queues(self, *, rediscover: bool = False) -> list[dict[str, Any]]:
        pis = enabled_pis(self._settings)
        merged: list[dict[str, Any]] = []
        ok_n = 0
        total_pending = 0
        err_parts: list[str] = []
        for pi in pis:
            try:
                bridge = self._ensure_bridge(pi, rediscover=rediscover)
                data = bridge.queue(limit=500)
                jobs = self._annotate_jobs(pi, list(data.get("jobs") or []))
                merged.extend(jobs)
                # Älterer Pi ohne total_pending → Listenlänge
                total_pending += max(
                    len(jobs), int(data.get("total_pending") or 0)
                )
                ok_n += 1
            except Exception as exc:  # noqa: BLE001
                name = str(pi.get("name") or pi.get("host") or "?")
                err_parts.append(f"{name}: {exc}")
                self.cb.on_log(t("worker.pi_error", name=name, msg=str(exc)))
        merged.sort(key=_job_sort_key)
        self.queue_total = max(len(merged), total_pending)
        self.cb.on_queue_total(self.queue_total)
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
        self.cb.on_status_summary(summary)
        return merged

    def refresh_queue(self) -> list[dict[str, Any]]:
        if not enabled_pis(self._settings):
            self.cb.on_error(t("worker.no_pis"))
            self.queue_total = 0
            self.cb.on_queue_total(0)
            self.cb.on_queue([])
            return []
        try:
            jobs = self.collect_queues(rediscover=False)
            self.cb.on_queue(jobs)
            return jobs
        except Exception as exc:  # noqa: BLE001
            self.cb.on_error(str(exc))
            return []

    def beta_requeue_all(
        self,
        *,
        day_from: str = "",
        day_to: str = "",
        include_empty: bool = False,
    ) -> dict[str, Any]:
        """
        Beta: auf allen aktiven Pis Transkripte im Zeitraum → pending.
        Relais mit ausgeschaltetem Transkript (Ausgabe/Eingabe -in) bleiben unberührt.
        Returns aggregierte Stats.
        """
        pis = enabled_pis(self._settings)
        if not pis:
            raise RuntimeError(t("worker.no_pis"))
        total = 0
        skipped_relay = 0
        details: list[str] = []
        for pi in pis:
            name = str(pi.get("name") or pi.get("host") or "?")
            bridge = self._ensure_bridge(pi, rediscover=False)
            data = bridge.requeue_all(
                force=True,
                day_from=day_from,
                day_to=day_to,
                include_empty=include_empty,
            )
            n = int(data.get("requeued") or 0)
            sk = int(data.get("skipped_relay") or 0)
            total += n
            skipped_relay += sk
            details.append(f"{name}:{n}")
            self.cb.on_log(
                t("worker.beta_requeue_pi", name=name, n=n, skipped=sk)
            )
        return {
            "requeued": total,
            "skipped_relay": skipped_relay,
            "details": details,
        }

    def discover_only(self) -> None:
        pis = enabled_pis(self._settings)
        if not pis:
            self.cb.on_error(t("worker.no_pis"))
            return
        for pi in pis:
            try:
                self._ensure_bridge(pi, rediscover=True)
            except Exception as exc:  # noqa: BLE001
                self.cb.on_log(
                    t(
                        "worker.pi_error",
                        name=str(pi.get("name") or pi.get("host")),
                        msg=str(exc),
                    )
                )

    def _pi_by_id(self, pi_id: str) -> dict[str, Any] | None:
        for pi in enabled_pis(self._settings):
            if str(pi.get("id")) == str(pi_id):
                return pi
        return None

    def run_batch(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop = False
        try:
            self._run_batch_inner()
        finally:
            self._running = False

    def _run_batch_inner(self) -> None:
        s = self._settings
        engine = str(s.get("engine") or "faster_whisper")
        model = str(s.get("model") or "small")
        device = str(s.get("device") or "auto")
        language = str(s.get("language") or "de")
        if not enabled_pis(s):
            self.cb.on_error(t("worker.no_pis"))
            return

        self._work_dir.mkdir(parents=True, exist_ok=True)
        try:
            jobs = self.collect_queues(rediscover=False)
            self.cb.on_queue(jobs)
        except Exception as exc:  # noqa: BLE001
            self.cb.on_error(str(exc))
            return

        ready = ensure_engine_ready(
            engine,
            model,
            device,
            fetch=True,
            progress=lambda m: self.cb.on_log(str(m)),
        )
        if ready:
            self.cb.on_error(ready)
            return
        done_n = err_n = 0
        while not self._stopped():
            try:
                jobs = self.collect_queues(rediscover=False)
            except Exception as exc:  # noqa: BLE001
                self.cb.on_error(str(exc))
                break
            self.cb.on_queue(jobs)
            if not jobs:
                self.cb.on_log(t("worker.queue_empty"))
                break
            if self._stopped():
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
                self.cb.on_error(t("worker.ssh", msg=exc))
                break
            try:
                claimed = bridge.claim(stem)
                job = claimed.get("job") or job
                job["pi_id"] = pi_id
                job["pi_name"] = str(pi.get("name") or pi.get("host") or "")
                job["pi_host"] = str(pi.get("host") or "")
            except SshBridgeError as exc:
                if "not_pending" in str(exc):
                    self.cb.on_log(t("worker.skip_taken", stem=stem))
                    continue
                self.cb.on_error(str(exc))
                break

            if self._stopped():
                try:
                    bridge.fail(stem, "stop", requeue=True)
                except Exception:  # noqa: BLE001
                    pass
                self.cb.on_log(t("worker.stop_requeue", stem=stem))
                break

            self.cb.on_job_started(stem)
            self.cb.on_log(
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
                if self._stopped():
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
                self.cb.on_log(
                    t("worker.done", stem=stem, model=model_id, n=len(segs))
                )
            except InterruptedError:
                msg = "stop"
                self.cb.on_log(t("worker.stop_requeue", stem=stem))
                try:
                    bridge.fail(stem, "stop", requeue=True)
                except Exception as fail_exc:  # noqa: BLE001
                    self.cb.on_log(t("worker.fail_cli", msg=fail_exc))
                break
            except Exception as exc:  # noqa: BLE001
                err_n += 1
                msg = str(exc)
                self.cb.on_log(t("worker.err", stem=stem, msg=msg))
                requeue = "metadata_errors" in msg or "ffmpeg" in msg.lower()
                if self._stopped():
                    requeue = True
                try:
                    bridge.fail(stem, msg[:400], requeue=requeue)
                except Exception as fail_exc:  # noqa: BLE001
                    self.cb.on_log(t("worker.fail_cli", msg=fail_exc))
            finally:
                try:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:  # noqa: BLE001
                    pass
                self.cb.on_job_finished(stem, ok, msg)

        self.cb.on_log(t("worker.batch_end", ok=done_n, err=err_n))
