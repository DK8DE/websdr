#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audio-Squelch für NFM (kein RSSI).

Quieting-Prinzip:
  Idle (Rauschen laut)  → zu
  Träger (Rauschen leise) → auf
  Schließen erst wenn das Rauschen wieder nahe am Idle-Pegel liegt,
  und dann erst nach langer Hang-Zeit (Gespräche nicht zerhacken).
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

    # Öffnen wenn level < idle_level * open_ratio
    # Bei schwachem Quieting (nur wenige %) nah an 1.0 wählen
    open_ratio: float = 0.96
    # Schließen-Countdown nur wenn level > idle_level * close_ratio
    close_ratio: float = 0.985
    # Hang-Zeit: durchgehend „wieder Rauschen“, bevor zu
    hang_s: float = 5.0
    # Nachlauf zusätzlich
    tail_s: float = 2.0
    # Vorlaufpuffer
    prebuffer_s: float = 0.5
    # EMA des Pegels
    ema_alpha: float = 0.15
    # Entprellung: so lange muss Quieting stehen, bevor auf
    # (kurzlebige Rauschdips sollen keine Aufnahme starten)
    open_debounce_s: float = 0.35
    # Mindestzeit offen
    min_open_s: float = 0.5
    # Manueller Schwellwert (0 = über idle/open_ratio)
    threshold: float = 0.0


@dataclass
class SquelchStatus:
    state: SquelchState
    level: float
    threshold: float
    open: bool
    hang_remaining_s: float = 0.0
    idle_level: float = 0.0


@dataclass
class AudioSquelch:
    config: SquelchConfig = field(default_factory=SquelchConfig)
    sample_rate: float = 16000.0

    state: SquelchState = SquelchState.CLOSED
    level_ema: float = 0.0
    idle_level: float = 0.0
    _hang_left: float = 0.0
    _open_for: float = 0.0
    _open_pending_s: float = 0.0
    _prebuf: Deque[np.ndarray] = field(default_factory=deque)
    _prebuf_samples: int = 0
    _cal_levels: list = field(default_factory=list)
    calibrating: bool = False

    def __post_init__(self) -> None:
        self._prebuf = deque()
        self._prebuf_samples = 0

    @property
    def max_prebuf_samples(self) -> int:
        return max(1, int(self.config.prebuffer_s * self.sample_rate))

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
        return thr * 1.2 if thr > 0 else 0.0

    def start_calibration(self) -> None:
        self._cal_levels.clear()
        self.calibrating = True

    def finish_calibration(self, margin: float = 0.82) -> float:
        """Idle-Rauschen merken; margin wird als open_ratio genutzt."""
        self.calibrating = False
        if not self._cal_levels:
            return self.open_threshold
        self.idle_level = float(np.median(self._cal_levels))
        self.config.open_ratio = float(margin)
        self.config.threshold = 0.0
        return self.open_threshold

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

    def measure_level(self, audio: np.ndarray) -> float:
        """Hochton-Rauschen (2× Diff) – Sprache soll kaum zählen."""
        rms = self._hp_rms(audio)
        if rms <= 0:
            return self.level_ema
        a = self.config.ema_alpha
        if self.level_ema <= 0:
            self.level_ema = rms
        else:
            self.level_ema = (1 - a) * self.level_ema + a * rms
        return self.level_ema

    def process(self, audio: np.ndarray) -> tuple[np.ndarray, SquelchStatus, Optional[str]]:
        audio = np.asarray(audio, dtype=np.float32)
        duration = float(audio.size) / self.sample_rate if self.sample_rate > 0 else 0.0
        instant = self._hp_rms(audio)
        level = self.measure_level(audio)

        if self.calibrating:
            self._cal_levels.append(level)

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
            )
            return audio[:0], status, None

        quieting = level < open_thr
        # Eindeutig wieder Idle-Rauschen (oberhalb Close-Schwelle)
        noisy_again = level > close_thr
        # Sofort-Pegel: EMA hängt nach – Rauschen darf nicht durchrutschen
        instant_quiet = instant < open_thr
        instant_noisy = instant > close_thr

        if self.state == SquelchState.CLOSED:
            # Idle nur nahe am Rauschboden nachführen – sonst ziehen
            # kurze Quieting-Dips den Idle nach unten → False-OPEN.
            if not self.calibrating and level > 0:
                if self.idle_level <= 0:
                    self.idle_level = level
                elif level >= self.idle_level * self.config.close_ratio:
                    self.idle_level = 0.998 * self.idle_level + 0.002 * level
            if quieting and instant_quiet:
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
            if quieting and not instant_noisy:
                # Träger / Quieting – Hang voll halten
                self._hang_left = self.config.hang_s + self.config.tail_s
            elif noisy_again or instant_noisy:
                # Klar wieder Rauschen → Hang runterzählen
                if self._open_for >= self.config.min_open_s:
                    self._hang_left -= duration
                    if self._hang_left <= 0:
                        self.state = SquelchState.CLOSED
                        self._hang_left = 0.0
                        self._open_pending_s = 0.0
                        event = "close"
            else:
                # Zwischen Open- und Close-Schwelle: früher blieb der Hang
                # ewig stehen (false OPEN). Hang langsam abbauen.
                if self._open_for >= self.config.min_open_s:
                    self._hang_left -= duration * 0.5
                    if self._hang_left <= 0:
                        self.state = SquelchState.CLOSED
                        self._hang_left = 0.0
                        self._open_pending_s = 0.0
                        event = "close"

        opened = self.state == SquelchState.OPEN
        # Hang offen halten, aber nur aktuellen Quieting-Block aufnehmen.
        # EMA allein reicht nicht: Idle-Rauschen würde sonst noch kurz durch.
        pass_audio = opened and quieting and instant_quiet
        gated = audio if pass_audio else audio[:0]
        status = SquelchStatus(
            state=self.state,
            level=level,
            threshold=open_thr,
            open=opened,
            hang_remaining_s=max(0.0, self._hang_left),
            idle_level=self.idle_level,
        )
        return gated, status, event
