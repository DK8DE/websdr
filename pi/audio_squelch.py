#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audio-Squelch:

  quieting (NFM/WFM): Idle-Rauschen laut → zu; Träger quietscht → auf
  power (USB/LSB):    Idle leise → zu; Sprachenergie laut → auf

Bei FM zusätzlich optional ZF-Träger (Kanal-Leistung mean(|IQ|²)): Quieting allein
kann bei Störungen kurz „leise“ wirken – Aufnahme startet erst, wenn auch
messbar mehr Energie im Kanal liegt als im kalibrierten Idle.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Deque, Optional

import numpy as np


class SquelchState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"


@dataclass
class SquelchConfig:
    """Einstellbare Squelch-Parameter (pro Relais/Kanal)."""

    # quieting = NFM/WFM (Träger → leise); power = SSB (Signal → laut)
    sense: str = "quieting"
    # quieting: öffnen wenn level < idle * open_ratio
    # power: öffnen wenn level > idle * open_ratio (open_ratio > 1)
    open_ratio: float = 0.96
    # quieting: schließen wenn level > idle * close_ratio
    # power: schließen wenn level < idle * close_ratio
    close_ratio: float = 0.985
    # Hang-Zeit: durchgehend „wieder Rauschen“, bevor zu
    hang_s: float = 5.0
    # Nachlauf zusätzlich
    tail_s: float = 2.0
    # Vorlaufpuffer
    prebuffer_s: float = 0.5
    # EMA des Pegels
    ema_alpha: float = 0.15
    # Entprellung: so lange muss Bedingung stehen, bevor auf
    open_debounce_s: float = 0.35
    # Mindestzeit offen
    min_open_s: float = 0.5
    # Manueller Schwellwert (0 = über idle/open_ratio)
    threshold: float = 0.0
    # FM: ZF-Trägerpflicht (nur quieting). SSB ignoriert das.
    use_carrier: bool = True
    # Öffnen wenn if_power >= idle_if * carrier_ratio
    carrier_ratio: float = 2.5
    # Hang halten solange if_power >= idle_if * carrier_close_ratio
    carrier_close_ratio: float = 1.6


@dataclass
class SquelchStatus:
    state: SquelchState
    level: float
    threshold: float
    open: bool
    hang_remaining_s: float = 0.0
    idle_level: float = 0.0
    # True nur bei Nutzträger; Hang/Tail: open=True, carrier=False (kein Audio)
    carrier: bool = False
    if_power: float = 0.0
    idle_if_power: float = 0.0


@dataclass
class AudioSquelch:
    config: SquelchConfig = field(default_factory=SquelchConfig)
    sample_rate: float = 16000.0

    state: SquelchState = SquelchState.CLOSED
    level_ema: float = 0.0
    idle_level: float = 0.0
    idle_if_power: float = 0.0
    if_power_ema: float = 0.0
    _hang_left: float = 0.0
    _open_for: float = 0.0
    _open_pending_s: float = 0.0
    _prebuf: Deque[np.ndarray] = field(default_factory=deque)
    _prebuf_samples: int = 0
    _cal_levels: list = field(default_factory=list)
    _cal_if_levels: list = field(default_factory=list)
    calibrating: bool = False
    def __post_init__(self) -> None:
        self._prebuf = deque()
        self._prebuf_samples = 0

    @property
    def max_prebuf_samples(self) -> int:
        return max(1, int(self.config.prebuffer_s * self.sample_rate))

    @property
    def is_power_sense(self) -> bool:
        return str(self.config.sense or "quieting").lower() == "power"

    @property
    def open_threshold(self) -> float:
        if self.config.threshold > 0:
            return self.config.threshold
        if self.idle_level > 0:
            return self.idle_level * self.config.open_ratio
        return 0.0

    @property
    def close_threshold(self) -> float:
        if self.idle_level > 0:
            return self.idle_level * self.config.close_ratio
        thr = self.open_threshold
        if self.is_power_sense:
            return thr * 0.7 if thr > 0 else 0.0
        return thr * 1.2 if thr > 0 else 0.0

    def start_calibration(self) -> None:
        self._cal_levels.clear()
        self._cal_if_levels.clear()
        self.calibrating = True

    def finish_calibration(self, margin: float = 0.82) -> float:
        """Idle-Pegel merken; margin wird als open_ratio genutzt."""
        self.calibrating = False
        if not self._cal_levels:
            return self.open_threshold
        self.idle_level = float(np.median(self._cal_levels))
        if self._cal_if_levels:
            self.idle_if_power = float(np.median(self._cal_if_levels))
        self.config.open_ratio = float(margin)
        self.config.threshold = 0.0
        if self.is_power_sense:
            # Schließen unter Öffnen-Schwelle (bei open=3 → close≈2)
            self.config.close_ratio = max(1.05, float(margin) * (2.0 / 3.0))
        return self.open_threshold

    @property
    def carrier_gate_enabled(self) -> bool:
        return (not self.is_power_sense) and bool(self.config.use_carrier)

    def _rf_ok(self, if_power: float, *, hold: bool = False) -> bool:
        """ZF-Träger über Idle? Ohne Kalibrierung/Messwert nicht blockieren."""
        if not self.carrier_gate_enabled:
            return True
        if if_power < 0 or self.idle_if_power <= 0:
            return True
        ratio = (
            self.config.carrier_close_ratio if hold else self.config.carrier_ratio
        )
        ratio = max(1.05, float(ratio or 1.05))
        return float(if_power) >= self.idle_if_power * ratio

    def measure_level(self, audio: np.ndarray) -> float:
        """Pegel: Quieting = Hochton-Rauschen; Power = RMS (SSB schon schmalbandig)."""
        if self.is_power_sense:
            if audio.size < 8:
                return self.level_ema
            x = audio.astype(np.float32, copy=False)
            rms = float(np.sqrt(np.mean(x * x)))
        else:
            rms = self._hp_rms(audio)
        if rms <= 0:
            return self.level_ema
        a = self.config.ema_alpha
        if self.level_ema <= 0:
            self.level_ema = rms
        else:
            self.level_ema = (1 - a) * self.level_ema + a * rms
        return self.level_ema

    def _push_prebuf(self, audio: np.ndarray) -> None:
        if audio.size == 0:
            return
        self._prebuf.append(audio.copy())
        self._prebuf_samples += int(audio.size)
        while self._prebuf_samples > self.max_prebuf_samples and self._prebuf:
            old = self._prebuf.popleft()
            self._prebuf_samples -= int(old.size)

    def take_prebuffer(self) -> np.ndarray:
        if not self._prebuf:
            return np.zeros(0, dtype=np.float32)
        out = np.concatenate(list(self._prebuf))
        self._prebuf.clear()
        self._prebuf_samples = 0
        return out

    @staticmethod
    def _hp_rms(audio: np.ndarray) -> float:
        """Sofortiger Hochton-RMS (ohne EMA) – Sprache kaum, Idle-Rauschen stark."""
        if audio.size < 16:
            return 0.0
        x = audio.astype(np.float32, copy=False)
        hp = np.diff(x, n=2)
        if hp.size < 4:
            hp = np.diff(x)
        return float(np.sqrt(np.mean(hp * hp)))

    def process(
        self,
        audio: np.ndarray,
        if_power: Optional[float] = None,
    ) -> tuple[np.ndarray, SquelchStatus, Optional[str]]:
        audio = np.asarray(audio, dtype=np.float32)
        duration = float(audio.size) / self.sample_rate if self.sample_rate > 0 else 0.0
        if self.is_power_sense:
            if audio.size:
                x = audio.astype(np.float32, copy=False)
                instant = float(np.sqrt(np.mean(x * x)))
            else:
                instant = 0.0
            if instant > 0:
                a = self.config.ema_alpha
                if self.level_ema <= 0:
                    self.level_ema = instant
                else:
                    self.level_ema = (1 - a) * self.level_ema + a * instant
            level = self.level_ema
        else:
            instant = self._hp_rms(audio)
            level = self.measure_level(audio)

        # ZF-Leistung (FM-Träger): EMA + Idle-Kalibrierung
        if_pwr = -1.0
        if if_power is not None and float(if_power) >= 0:
            if_pwr = float(if_power)
            a = self.config.ema_alpha
            if self.if_power_ema <= 0:
                self.if_power_ema = if_pwr
            else:
                self.if_power_ema = (1 - a) * self.if_power_ema + a * if_pwr
            if_pwr = self.if_power_ema

        if self.calibrating:
            self._cal_levels.append(level)
            if if_pwr >= 0:
                self._cal_if_levels.append(if_pwr)

        self._push_prebuf(audio)

        event: Optional[str] = None
        open_thr = self.open_threshold
        close_thr = self.close_threshold

        # Noch nicht kalibriert → zu (kein False-OPEN / keine Aufnahme)
        if open_thr <= 0:
            status = SquelchStatus(
                state=SquelchState.CLOSED,
                level=level,
                threshold=open_thr,
                open=False,
                idle_level=self.idle_level,
                if_power=max(0.0, if_pwr),
                idle_if_power=self.idle_if_power,
            )
            return audio[:0], status, None

        rf_open = self._rf_ok(if_pwr, hold=False)
        rf_hold = self._rf_ok(if_pwr, hold=True)

        if self.is_power_sense:
            # SSB: Signal = laut → auf; Idle = leise → zu (kein ZF-Gate)
            active = level > open_thr
            inactive = level < close_thr
            instant_active = instant > open_thr
            open_ready = active and instant_active
        else:
            # NFM/WFM: Quieting + optional ZF-Träger
            quiet_ema = level < open_thr
            quiet_inst = instant < open_thr
            inactive = (level > close_thr) or (self.carrier_gate_enabled and not rf_hold)
            active = quiet_ema and rf_hold
            instant_active = quiet_inst and rf_hold
            open_ready = quiet_ema and quiet_inst and rf_open

        if self.state == SquelchState.CLOSED:
            # Idle nachführen
            if not self.calibrating and level > 0:
                if self.idle_level <= 0:
                    self.idle_level = level
                elif self.is_power_sense:
                    if level <= self.idle_level * 1.15:
                        self.idle_level = 0.995 * self.idle_level + 0.005 * level
                elif level >= self.idle_level * self.config.close_ratio:
                    # Rauschboden nach oben (echte Idle-Messungen)
                    self.idle_level = 0.998 * self.idle_level + 0.002 * level
                elif level >= self.idle_level * 0.88:
                    # Langsam nach unten – verhindert Dauer-OPEN nach Spike-Idle
                    self.idle_level = 0.997 * self.idle_level + 0.003 * level
                # ZF-Idle nur ohne Träger nachführen (sonst driftet Schwelle hoch)
                if (
                    if_pwr >= 0
                    and self.idle_if_power > 0
                    and not rf_hold
                    and if_pwr <= self.idle_if_power * 1.25
                ):
                    self.idle_if_power = 0.998 * self.idle_if_power + 0.002 * if_pwr
            if open_ready:
                self._open_pending_s += duration
                if self._open_pending_s >= self.config.open_debounce_s:
                    self.state = SquelchState.OPEN
                    self._hang_left = self.config.hang_s + self.config.tail_s
                    self._open_for = 0.0
                    self._open_pending_s = 0.0
                    event = "open"
            else:
                self._open_pending_s = 0.0
        else:
            self._open_for += duration
            # Hang nur über EMA: Instant-Spikes bei schwachem Signal nicht den Hang fressen
            if active:
                self._hang_left = self.config.hang_s + self.config.tail_s
            elif inactive:
                if self._open_for >= self.config.min_open_s:
                    self._hang_left -= duration
                    if self._hang_left <= 0:
                        self.state = SquelchState.CLOSED
                        self._hang_left = 0.0
                        self._open_pending_s = 0.0
                        event = "close"
            else:
                # Hysterese-Zone zwischen open/close: langsam abzählen
                if self._open_for >= self.config.min_open_s:
                    self._hang_left -= duration * 0.5
                    if self._hang_left <= 0:
                        self.state = SquelchState.CLOSED
                        self._hang_left = 0.0
                        self._open_pending_s = 0.0
                        event = "close"

        opened = self.state == SquelchState.OPEN
        # carrier = klares Nutzsignal. Hang/Tail hält st.open (Datei bleibt offen,
        # QSO kann weitergehen), gated liefert dort aber kein Idle-Rauschen.
        carrier = bool(opened and active and instant_active)
        gated = audio if carrier else audio[:0]
        status = SquelchStatus(
            state=self.state,
            level=level,
            threshold=open_thr,
            open=opened,
            hang_remaining_s=max(0.0, self._hang_left),
            idle_level=self.idle_level,
            carrier=carrier,
            if_power=max(0.0, if_pwr),
            idle_if_power=self.idle_if_power,
        )
        return gated, status, event
