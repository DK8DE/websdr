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

import numpy as np

from app_log import get_logger
from config_loader import expand_path, load_config
from fmnet_config import any_recording_channel, parse_channels, plan_workers
from fmnet_svxlink import FmnetSvxSession
from mp3_recorder import Mp3Recorder, wait_for_pending
from sd_notify import ready as sd_ready
from sd_notify import stopping as sd_stopping
from sd_notify import watchdog as sd_watchdog
from sd_notify import watchdog_interval_s


log = get_logger("FMNET-RX")


class _ChannelRecorder:
    def __init__(self, *, channel, outdir: Path, audio: dict) -> None:
        self.channel = channel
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
        self._talker_call = callsign
        self.rec.meta_extra = {
            "source": "fmnet",
            "tg": self.channel.tg,
            "talker_call": callsign,
        }
        self.rec.start()

    def on_talker_stop(self, tg: int, _callsign: str) -> None:
        if tg != self.channel.tg:
            return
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

    def on_pcm(self, pcm: bytes) -> None:
        if not self.rec.active or not pcm:
            return
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size:
            self.rec.write(samples)


def _warn_duplicate_channels(raw: dict) -> None:
    seen: dict[str, list[str]] = {}
    for ch in parse_channels(raw):
        if not ch.record:
            continue
        seen.setdefault(ch.account, []).append(f"{ch.id} (TG {ch.tg})")
    for acc, names in seen.items():
        if len(names) > 1:
            log.warning(
                "Konto %s: mehrere Aufnahmekanäle (%s) – nur der erste wird aufgenommen.",
                acc,
                ", ".join(names),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="WebSDR FM-Funknetz-Aufzeichnung")
    parser.add_argument("--config", default="config.json", help="Pfad zur config.json")
    args = parser.parse_args()

    cfg = load_config(args.config)
    raw = cfg.raw or {}
    if not any_recording_channel(raw):
        log.info("Keine fmnet_channels mit record=true – Dienst idle.")
        sd_ready()
        return 0

    _warn_duplicate_channels(raw)
    plans = plan_workers(raw)
    if not plans:
        log.error(
            "Aufnahme gewünscht, aber kein vollständiges Konto "
            "(callsign + auth_key in fmnet.accounts)."
        )
        sd_ready()
        return 1

    outdir = expand_path(str((raw.get("paths") or {}).get("recordings") or "~/websdr/recordings"))
    audio = raw.get("audio") or {}
    state_root = expand_path("~/websdr/state/fmnet")

    stop = threading.Event()
    sessions: list[FmnetSvxSession] = []
    recorders: dict[str, _ChannelRecorder] = {}

    def _handle_sig(*_a: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    for plan in plans:
        ch_key = plan.channel.id
        rec = _ChannelRecorder(channel=plan.channel, outdir=outdir, audio=audio)
        recorders[ch_key] = rec
        work = state_root / plan.account.id

        def _on_event(ev: str, data: dict, *, _rec=rec, _plan=plan) -> None:
            if ev == "talker_start":
                _rec.on_talker_start(int(data["tg"]), str(data.get("callsign") or ""))
            elif ev == "talker_stop":
                _rec.on_talker_stop(int(data["tg"]), str(data.get("callsign") or ""))
            elif ev == "fatal":
                log.error("Konto %s: %s", _plan.account.id, data.get("line") or data)
            elif ev == "server_error":
                log.warning("Konto %s: Server: %s", _plan.account.id, data.get("msg"))
            elif ev == "established":
                log.info("Konto %s: verbunden %s", _plan.account.id, data.get("host"))

        def _on_pcm(pcm: bytes, *, _rec=rec) -> None:
            _rec.on_pcm(pcm)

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
            "Worker %s: %s TG %s (UDP %d)",
            plan.account.id,
            plan.account.callsign,
            plan.channel.tg,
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
    wait_for_pending()
    return 0


if __name__ == "__main__":
    sys.exit(main())