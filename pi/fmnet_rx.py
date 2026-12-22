#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FM-Funknetz-Empfang/Aufzeichnung für WebSDR (eigener SvxLink-Worker pro Konto).
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional, Union

import numpy as np

from app_log import get_logger
from config_loader import expand_path, load_config
from fmnet_config import (
    any_service_channel,
    parse_channels,
    plan_workers,
)
from fmnet_svxlink import FmnetSvxSession
from live_hub import LiveHub
from live_hub_client import LiveIngestClient, hub_reachable
from mp3_recorder import Mp3Recorder, wait_for_pending
from runtime_home import HOME
from sd_notify import ready as sd_ready
from sd_notify import stopping as sd_stopping
from sd_notify import watchdog as sd_watchdog
from sd_notify import watchdog_interval_s


log = get_logger("FMNET-RX")

LiveSink = Union[LiveHub, LiveIngestClient]


def _pcm_rms(pcm: bytes) -> float:
    if len(pcm) < 4:
        return 0.0
    s = np.frombuffer(pcm, dtype=np.int16)
    if s.size == 0:
        return 0.0
    x = s.astype(np.float32)
    return float(np.sqrt(np.mean(x * x)))


class _ChannelSession:
    def __init__(
        self,
        *,
        channel,
        outdir: Path,
        audio: dict,
        live_sink: Optional[LiveSink],
    ) -> None:
        self.channel = channel
        self.live_sink = live_sink
        self._talker_active = False
        self.rec: Optional[Mp3Recorder] = None
        if channel.record:
            self.rec = Mp3Recorder(
                relay_id=channel.id,
                relay_name=channel.name,
                frequency_hz=float(channel.tg),
                outdir=outdir,
                sample_rate=int(audio.get("sample_rate_hz") or 16_000),
                bitrate_kbps=int(audio.get("mp3_bitrate_kbps") or 32),
                discard_noise_only=False,
                split_minutes=float(audio.get("split_minutes") or 5),
            )
        self._talker_call = ""

    def on_talker_start(self, tg: int, callsign: str) -> None:
        if tg != self.channel.tg:
            return
        self._talker_active = True
        self._talker_call = callsign
        if self.rec is None:
            return
        self.rec.meta_extra = {
            "source": "fmnet",
            "tg": self.channel.tg,
            "talker_call": callsign,
        }
        self.rec.start()

    def on_talker_stop(self, tg: int, _callsign: str) -> None:
        if tg != self.channel.tg:
            return
        self._talker_active = False
        if self.rec is not None and self.rec.active:
            if self.rec.meta_extra is None:
                self.rec.meta_extra = {
                    "source": "fmnet",
                    "tg": self.channel.tg,
                    "talker_call": self._talker_call,
                }
            elif self._talker_call:
                self.rec.meta_extra["talker_call"] = self._talker_call
            self.rec.finish()
        self._talker_call = ""

    def _live_publish(self, pcm: bytes) -> None:
        if not self.live_sink or not self.channel.live:
            return
        sink = self.live_sink
        if isinstance(sink, LiveHub):
            if not sink.has_listeners(self.channel.id) and not self._talker_active:
                return
        else:
            if not self._talker_active and not sink.has_listeners(self.channel.id):
                return
        lvl = _pcm_rms(pcm) if self._talker_active else 0.0
        kwargs: dict[str, Any] = dict(
            open_=self._talker_active,
            recording=bool(self.rec and self.rec.active),
            level=lvl,
            threshold=0.0,
            idle_level=0.0,
            name=self.channel.name,
            frequency_hz=float(self.channel.tg),
        )
        if isinstance(sink, LiveHub):
            sink.publish_pcm16(self.channel.id, pcm if self._talker_active else bytes(len(pcm)), **kwargs)
        else:
            sink.publish_pcm16(
                self.channel.id,
                pcm if self._talker_active else b"",
                open_=kwargs["open_"],
                recording=kwargs["recording"],
                name=kwargs["name"],
                frequency_hz=kwargs["frequency_hz"],
                level=kwargs["level"],
            )

    def on_pcm(self, pcm: bytes) -> None:
        if not pcm:
            return
        if self.rec is not None and self.rec.active:
            samples = np.frombuffer(pcm, dtype=np.int16)
            if samples.size:
                self.rec.write(samples)
        self._live_publish(pcm)


def _open_live_sink(raw: dict) -> tuple[Optional[LiveHub], Optional[LiveIngestClient]]:
    live_cfg = raw.get("live") or {}
    audio = raw.get("audio") or {}
    port = int(live_cfg.get("port") or 8090)
    host = str(live_cfg.get("host") or "127.0.0.1")
    scale = float(
        live_cfg.get("audio_scale")
        or audio.get("nfm_audio_scale")
        or 6500.0
    )
    if not any_service_channel(raw) or not any(ch.live for ch in parse_channels(raw)):
        return None, None
    if hub_reachable(host, port):
        log.info("LiveHub %s:%s (Ingest) für FM-Live", host, port)
        return None, LiveIngestClient(host, port)
    status_path = HOME / "live_status.json"
    hub = LiveHub(16_000, host=host, port=port, audio_scale=scale, status_path=status_path)
    hub.start()
    log.info("LiveHub %s:%s gestartet (nur FM)", host, port)
    return hub, None


def _warn_duplicate_channels(raw: dict) -> None:
    for label, pred in (
        ("Aufnahme", lambda ch: ch.record),
        ("Live", lambda ch: ch.live),
    ):
        seen: dict[str, list[str]] = {}
        for ch in parse_channels(raw):
            if not pred(ch):
                continue
            seen.setdefault(ch.account, []).append(f"{ch.id} (TG {ch.tg})")
        for acc, names in seen.items():
            if len(names) > 1:
                log.warning(
                    "Konto %s: mehrere %s-Kanäle (%s) – nur der erste wird bedient.",
                    acc,
                    label,
                    ", ".join(names),
                )


def main() -> int:
    parser = argparse.ArgumentParser(description="WebSDR FM-Funknetz-Aufzeichnung")
    parser.add_argument("--config", default="config.json", help="Pfad zur config.json")
    args = parser.parse_args()

    cfg = load_config(args.config)
    raw = cfg.raw or {}
    if not any_service_channel(raw):
        log.info("Keine fmnet_channels mit record/live – Dienst idle.")
        sd_ready()
        return 0

    _warn_duplicate_channels(raw)
    plans = plan_workers(raw)
    if not plans:
        log.error(
            "FM-Funknetz gewünscht, aber kein vollständiges Konto "
            "(callsign + auth_key in fmnet.accounts)."
        )
        sd_ready()
        return 1

    outdir = expand_path(str((raw.get("paths") or {}).get("recordings") or "~/websdr/recordings"))
    audio = raw.get("audio") or {}
    state_root = expand_path("~/websdr/state/fmnet")

    own_hub, ingest = _open_live_sink(raw)
    live_sink: Optional[LiveSink] = own_hub or ingest
    for plan in plans:
        if not plan.channel.live:
            continue
        if own_hub:
            own_hub.register_channel(
                plan.channel.id,
                plan.channel.name,
                float(plan.channel.tg),
                bandwidth_hz=12_500.0,
                sample_rate_hz=16_000.0,
            )
        elif ingest:
            # Gemeinsamer Hub (multi-rx): Kanal anmelden, sonst WAV/Encoder → 404 unknown channel
            ingest.publish_pcm16(
                plan.channel.id,
                b"",
                open_=False,
                recording=bool(plan.channel.record),
                name=plan.channel.name,
                frequency_hz=float(plan.channel.tg),
            )

    stop = threading.Event()
    sessions: list[FmnetSvxSession] = []

    def _handle_sig(*_a: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    for plan in plans:
        sink = live_sink if plan.channel.live else None
        sess_handler = _ChannelSession(
            channel=plan.channel,
            outdir=outdir,
            audio=audio,
            live_sink=sink,
        )

        def _on_event(ev: str, data: dict, *, _h=sess_handler, _plan=plan) -> None:
            if ev == "talker_start":
                _h.on_talker_start(int(data["tg"]), str(data.get("callsign") or ""))
            elif ev == "talker_stop":
                _h.on_talker_stop(int(data["tg"]), str(data.get("callsign") or ""))
            elif ev == "fatal":
                log.error("Konto %s: %s", _plan.account.id, data.get("line") or data)
            elif ev == "server_error":
                log.warning("Konto %s: Server: %s", _plan.account.id, data.get("msg"))
            elif ev == "established":
                log.info("Konto %s: verbunden %s", _plan.account.id, data.get("host"))

        def _on_pcm(pcm: bytes, *, _h=sess_handler) -> None:
            _h.on_pcm(pcm)

        work = state_root / plan.account.id
        sess = FmnetSvxSession(
            account=plan.account,
            channel=plan.channel,
            work_dir=work,
            port_from_svx=plan.port_from_svx,
            port_to_svx=plan.port_to_svx,
            on_event=_on_event,
            on_pcm=_on_pcm,
            log=log,
        )
        sessions.append(sess)
        sess.start()
        log.info(
            "Worker %s: %s TG %s rec=%s live=%s (UDP %d)",
            plan.account.id,
            plan.account.callsign,
            plan.channel.tg,
            plan.channel.record,
            plan.channel.live,
            plan.port_from_svx,
        )

    sd_ready()
    wd_every = watchdog_interval_s() or 25.0
    next_wd = time.time()
    while not stop.is_set():
        if time.time() >= next_wd:
            sd_watchdog()
            next_wd = time.time() + wd_every
        time.sleep(0.5)

    sd_stopping()
    for s in sessions:
        s.stop()
    if own_hub is not None:
        own_hub.stop()
    wait_for_pending()
    return 0


if __name__ == "__main__":
    sys.exit(main())