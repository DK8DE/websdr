#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FT6336U I2C-Touchtreiber (Tap, Long-Press, Scroll, Rotation, Wakeup)."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .gpio_pins import LgpioPins

log = logging.getLogger("websdr.ft6336u")

REG_TD_STATUS = 0x02


@dataclass
class TouchEvent:
    kind: str  # tap | long_press | scroll | down | up | move
    x: int = 0
    y: int = 0
    dx: int = 0
    dy: int = 0


class FT6336U:
    def __init__(
        self,
        *,
        i2c_bus: int = 1,
        i2c_addr: int = 0x38,
        int_pin: int = 17,
        rst_pin: int = 27,
        width: int = 480,
        height: int = 320,
        rotation: int = 90,
        long_press_ms: int = 600,
    ) -> None:
        self.bus_id = int(i2c_bus)
        self.addr = int(i2c_addr)
        self.int_pin = int(int_pin)
        self.rst_pin = int(rst_pin)
        self.width = int(width)
        self.height = int(height)
        self.rotation = int(rotation) % 360
        self.long_press_ms = int(long_press_ms)
        self._bus = None
        self._gpio: Optional[LgpioPins] = None
        self._ok = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._callback: Optional[Callable[[TouchEvent], None]] = None
        self._ignore_until_up = False
        self._pressed = False
        self._press_t0 = 0.0
        self._last_x = 0
        self._last_y = 0
        self._start_x = 0
        self._start_y = 0
        self._long_sent = False

    @property
    def ok(self) -> bool:
        return self._ok

    def open(self) -> bool:
        try:
            from smbus2 import SMBus
        except Exception as e:
            log.warning("FT6336U Abhängigkeiten fehlen: %s", e)
            return False
        try:
            gpio = LgpioPins()
            # RST als Output; INT optional (Polling fallback)
            if not gpio.open_for_pins([self.rst_pin]):
                return False
            if not gpio.claim_input(self.int_pin, pull_up=True):
                log.warning("CTP_INT GPIO %s nicht verfügbar – Touch per Polling", self.int_pin)
            self._gpio = gpio
            self._bus = SMBus(self.bus_id)
            self._reset()
            # Standard 0x38, manche Module 0x48 – plus gewünschte Config-Adresse
            candidates: list[int] = []
            for a in (self.addr, 0x38, 0x48):
                a = int(a) & 0x7F
                if a not in candidates:
                    candidates.append(a)
            found = None
            last_err: Exception | None = None
            for a in candidates:
                try:
                    self._bus.read_byte_data(a, REG_TD_STATUS)
                    found = a
                    break
                except Exception as e:
                    last_err = e
            if found is None:
                # Bus leer? Hinweis auf Verdrahtung/Pull-ups
                seen = self._scan_bus()
                log.error(
                    "FT6336U nicht gefunden (probiert %s). "
                    "I2C-Scan bus %s: %s. "
                    "SDA=GPIO2, SCL=GPIO3 (Bus 1); Pull-ups 2k2–4k7 nach 3,3 V nötig "
                    "(Pi hat sie auf GPIO2/3 bereits onboard). Letzter Fehler: %s",
                    [hex(a) for a in candidates],
                    self.bus_id,
                    [hex(x) for x in seen] if seen else "keine Geräte",
                    last_err,
                )
                self.close()
                return False
            self.addr = found
            self._ok = True
            log.info("FT6336U bereit (bus=%d addr=0x%02X)", self.bus_id, self.addr)
            return True
        except Exception as e:
            log.exception("FT6336U open fehlgeschlagen: %s", e)
            self.close()
            return False

    def _scan_bus(self) -> list[int]:
        found: list[int] = []
        if self._bus is None:
            return found
        for a in range(0x08, 0x78):
            try:
                self._bus.read_byte(a)
                found.append(a)
            except Exception:
                try:
                    self._bus.write_quick(a)
                    found.append(a)
                except Exception:
                    pass
        return found

    def close(self) -> None:
        self.stop()
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:
                pass
            self._bus = None
        if self._gpio is not None:
            try:
                self._gpio.close()
            except Exception:
                pass
            self._gpio = None
        self._ok = False

    def _reset(self) -> None:
        if self._gpio is None:
            return
        # Aktiv-low Reset, danach genug Zeit bis der Chip I2C antwortet
        self._gpio.on(self.rst_pin)
        time.sleep(0.01)
        self._gpio.off(self.rst_pin)
        time.sleep(0.02)
        self._gpio.on(self.rst_pin)
        time.sleep(0.25)

    def set_callback(self, cb: Optional[Callable[[TouchEvent], None]]) -> None:
        self._callback = cb

    def ignore_until_release(self) -> None:
        self._ignore_until_up = True

    def int_active(self) -> bool:
        """True wenn CTP_INT LOW ist (Berührung). Kein I2C-Zugriff."""
        if self._gpio is None:
            return False
        try:
            return self._gpio.read(self.int_pin) == 0
        except Exception:
            return False

    def map_coords(self, raw_x: int, raw_y: int) -> tuple[int, int]:
        nx, ny = int(raw_x), int(raw_y)
        r = self.rotation % 360
        if r == 0:
            x, y = nx, ny
            max_x, max_y = 320, 480
        elif r == 90:
            x, y = ny, (320 - 1 - nx)
            max_x, max_y = 480, 320
        elif r == 180:
            x, y = (320 - 1 - nx), (480 - 1 - ny)
            max_x, max_y = 320, 480
        else:
            x, y = (480 - 1 - ny), nx
            max_x, max_y = 480, 320
        if max_x > 1:
            x = int(x * (self.width - 1) / (max_x - 1))
        if max_y > 1:
            y = int(y * (self.height - 1) / (max_y - 1))
        return max(0, min(self.width - 1, x)), max(0, min(self.height - 1, y))

    def read_point(self) -> Optional[tuple[int, int]]:
        if not self._ok or self._bus is None:
            return None
        try:
            data = self._bus.read_i2c_block_data(self.addr, REG_TD_STATUS, 6)
            n = data[0] & 0x0F
            if n < 1:
                return None
            x = ((data[1] & 0x0F) << 8) | data[2]
            y = ((data[3] & 0x0F) << 8) | data[4]
            return self.map_coords(x, y)
        except Exception:
            return None

    def _emit(self, ev: TouchEvent) -> None:
        cb = self._callback
        if cb is None:
            return
        try:
            cb(ev)
        except Exception as e:
            log.debug("touch callback: %s", e)

    def start(self) -> None:
        if not self._ok or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ft6336u", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None

    def wait_for_touch(self, timeout: float = 0.25) -> bool:
        if not self._ok:
            time.sleep(min(0.25, timeout))
            return False
        t0 = time.time()
        while time.time() - t0 < timeout and not self._stop.is_set():
            if self._gpio is not None:
                try:
                    if self._gpio.read(self.int_pin) == 0:
                        return True
                except Exception:
                    pass
            pt = self.read_point()
            if pt is not None:
                return True
            time.sleep(0.02)
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            pt = self.read_point()
            now = time.time()
            if pt is None:
                # Ignore-Flag immer beim Loslassen löschen (auch wenn kein Press registriert war)
                if self._ignore_until_up:
                    self._ignore_until_up = False
                    self._pressed = False
                    self._long_sent = False
                elif self._pressed:
                    dx = self._last_x - self._start_x
                    dy = self._last_y - self._start_y
                    held = (now - self._press_t0) * 1000.0
                    if abs(dx) < 12 and abs(dy) < 12:
                        if held >= self.long_press_ms and not self._long_sent:
                            self._emit(TouchEvent("long_press", self._last_x, self._last_y))
                        elif held < self.long_press_ms:
                            self._emit(TouchEvent("tap", self._last_x, self._last_y))
                    self._emit(TouchEvent("up", self._last_x, self._last_y, dx, dy))
                    self._pressed = False
                    self._long_sent = False
                time.sleep(0.012)
                continue

            x, y = pt
            if self._ignore_until_up:
                time.sleep(0.012)
                continue

            if not self._pressed:
                self._pressed = True
                self._press_t0 = now
                self._start_x = self._last_x = x
                self._start_y = self._last_y = y
                self._long_sent = False
                self._emit(TouchEvent("down", x, y))
            else:
                dx = x - self._last_x
                dy = y - self._last_y
                self._last_x, self._last_y = x, y
                if abs(dx) > 2 or abs(dy) > 2:
                    self._emit(TouchEvent("move", x, y, dx, dy))
                    if abs(y - self._start_y) > 18 and abs(y - self._start_y) > abs(x - self._start_x):
                        self._emit(TouchEvent("scroll", x, y, x - self._start_x, y - self._start_y))
                held = (now - self._press_t0) * 1000.0
                if held >= self.long_press_ms and not self._long_sent and abs(x - self._start_x) < 12 and abs(y - self._start_y) < 12:
                    self._long_sent = True
                    self._emit(TouchEvent("long_press", x, y))
            time.sleep(0.012)
