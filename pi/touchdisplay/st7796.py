#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ST7796 SPI-Displaytreiber (480x320 RGB565, Dirty-Rects, Backlight)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from .gpio_pins import LgpioPins

log = logging.getLogger("websdr.st7796")

# SPI-Schreibvorgänge können am Kernel hängen – Timeout + Recover statt Dauerfreeze
_SPI_CMD_TIMEOUT_S = 1.2
_SPI_FRAME_TIMEOUT_S = 3.0
_SPI_INIT_TIMEOUT_S = 8.0
_SPI_CHUNK = 2048

_SWRESET = 0x01
_SLPOUT = 0x11
_DISPON = 0x29
_DISPOFF = 0x28
_CASET = 0x2A
_RASET = 0x2B
_RAMWR = 0x2C
_MADCTL = 0x36
_COLMOD = 0x3A
_INVON = 0x21
_INVOFF = 0x20
_SLPIN = 0x10
_WRDISBV = 0x51  # Write Display Brightness (0…255)
_WRCTRLD = 0x53  # Write CTRL Display (BCTRL/DD/BL)


def _rgb888_to_565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


class ST7796:
    """Hardware-SPI-Treiber für ST7796 (Write-only, CS über spidev)."""

    def __init__(
        self,
        *,
        width: int = 480,
        height: int = 320,
        spi_bus: int = 0,
        spi_cs: int = 0,
        spi_speed_hz: int = 40_000_000,
        dc_pin: int = 25,
        rst_pin: int = 24,
        led_pin: int = 18,
        rotation: int = 90,
        led_active_low: bool = False,
        invert: bool = True,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.rotation = int(rotation) % 360
        self._speed = int(spi_speed_hz)
        self._spi_bus = int(spi_bus)
        self._spi_cs = int(spi_cs)
        self._dc_pin = int(dc_pin)
        self._rst_pin = int(rst_pin)
        self._led_pin = int(led_pin)
        # Viele Module: LED-Pin nach GND schalten = an (Pull-up auf dem Panel)
        self._led_active_low = bool(led_active_low)
        self._invert = bool(invert)
        self._spi = None
        self._gpio: Optional[LgpioPins] = None
        self._brightness = 80
        self._asleep = False
        self._ok = False
        self._lock = threading.RLock()
        self._last_ok_mono = time.monotonic()
        self._recovering = False
        self._spi_gen = 0
        self._fail_streak = 0
        self._worker_busy = threading.Event()

    @property
    def ok(self) -> bool:
        return self._ok

    @property
    def fail_streak(self) -> int:
        return int(self._fail_streak)

    def seconds_since_ok(self) -> float:
        return max(0.0, time.monotonic() - self._last_ok_mono)

    def mark_ok(self) -> None:
        self._last_ok_mono = time.monotonic()
        self._fail_streak = 0

    def _note_fail(self) -> None:
        self._fail_streak += 1
        self._ok = False

    def open(self) -> bool:
        try:
            import spidev
        except Exception as e:
            log.warning("ST7796 Abhängigkeiten fehlen: %s", e)
            return False

        try:
            with self._lock:
                gpio = LgpioPins()
                if not gpio.open_for_pins([self._dc_pin, self._rst_pin, self._led_pin]):
                    return False
                self._gpio = gpio
                gpio.on(self._rst_pin)
                gpio.off(self._dc_pin)
                # Backlight erst nach Init an
                self._led_write(False)

                if not self._open_spi(spidev):
                    return False
                self._hard_reset()
                self._run_spi(self._init_panel, timeout=_SPI_INIT_TIMEOUT_S)
                self._ok = True
                self.mark_ok()
                # Backlight bleibt absichtlich aus. Der Aufrufer schreibt zuerst
                # Bootscreen bzw. GUI in den GRAM und schaltet es danach ein.
                log.info(
                    "ST7796 bereit (%dx%d rot=%d spi=%dHz led_active_low=%s)",
                    self.width,
                    self.height,
                    self.rotation,
                    self._speed,
                    self._led_active_low,
                )
                return True
        except Exception as e:
            log.exception("ST7796 open fehlgeschlagen: %s", e)
            self.close()
            return False

    def _open_spi(self, spidev_mod=None) -> bool:
        if spidev_mod is None:
            import spidev as spidev_mod
        self._close_spi()
        spi = spidev_mod.SpiDev()
        spi.open(self._spi_bus, self._spi_cs)
        spi.max_speed_hz = self._speed
        spi.mode = 0
        spi.bits_per_word = 8
        spi.lsbfirst = False
        self._spi = spi
        return True

    def _close_spi(self) -> None:
        self._spi_gen += 1
        if self._spi is not None:
            try:
                self._spi.close()
            except Exception:
                pass
            self._spi = None

    def close(self) -> None:
        # Lock nicht ewig blockieren (Display-Thread kann im SPI hängen)
        got = self._lock.acquire(timeout=2.0)
        try:
            try:
                if self._ok and got:
                    try:
                        self.sleep()
                    except Exception:
                        pass
                self.set_brightness(0)
            except Exception:
                pass
            self._close_spi()
            if self._gpio is not None:
                try:
                    self._gpio.close()
                except Exception:
                    pass
                self._gpio = None
            self._ok = False
        finally:
            if got:
                self._lock.release()

    def _run_spi(self, fn: Callable[[], None], *, timeout: float) -> None:
        """SPI-Arbeit mit Timeout; bei Hang FD schließen, damit write() abbricht."""
        if self._worker_busy.is_set():
            # Vorheriger Worker noch nicht tot – kurz warten
            self._worker_busy.wait(0.8)
        err: list[BaseException] = []
        done = threading.Event()
        gen = self._spi_gen
        self._worker_busy.set()

        def _worker() -> None:
            try:
                if gen != self._spi_gen:
                    raise RuntimeError("SPI-Generation veraltet")
                fn()
            except BaseException as e:  # noqa: BLE001
                err.append(e)
            finally:
                done.set()
                self._worker_busy.clear()

        t = threading.Thread(target=_worker, name="st7796-spi", daemon=True)
        t.start()
        if done.wait(timeout):
            if err:
                raise err[0]
            return
        log.warning("SPI-Timeout nach %.1fs – Bus zwangsweise schließen", timeout)
        try:
            self._close_spi()
        except Exception:
            pass
        self._ok = False
        # kurz warten, bis write() den geschlossenen FD merkt
        done.wait(1.0)
        raise TimeoutError(f"SPI-Timeout nach {timeout:.1f}s")

    def recover(self) -> bool:
        """Panel + SPI neu initialisieren (nach Hang / schwarzem Bild)."""
        if self._recovering:
            return False
        self._recovering = True
        try:
            # Alten Worker nicht ewig blockieren
            self._worker_busy.wait(1.0)
            got = self._lock.acquire(timeout=3.0)
            if not got:
                log.warning("ST7796 Recover – Lock belegt, Abbruch")
                self._note_fail()
                return False
            try:
                log.warning("ST7796 Recover – Hard-Reset + Neuinit (spi=%dHz)", self._speed)
                self._led_write(False)
                self._close_spi()
                self._ok = False
                try:
                    import spidev
                    if self._gpio is None:
                        gpio = LgpioPins()
                        if not gpio.open_for_pins([self._dc_pin, self._rst_pin, self._led_pin]):
                            self._note_fail()
                            return False
                        self._gpio = gpio
                    if not self._open_spi(spidev):
                        self._note_fail()
                        return False
                    self._hard_reset()
                    self._run_spi(self._init_panel, timeout=_SPI_INIT_TIMEOUT_S)
                    self._ok = True
                    self.mark_ok()
                    if not self._asleep:
                        self._led_brightness(self._brightness)
                    log.info("ST7796 Recover ok (spi=%dHz)", self._speed)
                    return True
                except Exception as e:
                    log.warning("ST7796 Recover fehlgeschlagen: %s", e)
                    self._note_fail()
                    return False
            finally:
                self._lock.release()
        finally:
            self._recovering = False

    def keepalive(self) -> bool:
        """DISPON + Backlight + MADCTL – Panel gegen Soft-Freeze absichern."""
        if self._asleep:
            return True
        if not self._ok:
            return self.recover()
        try:
            with self._lock:
                def _do() -> None:
                    self._cmd_unlocked(_SLPOUT)
                    self._cmd_unlocked(_DISPON)
                    self._cmd_unlocked(_MADCTL, [self._madctl_for_rotation()])

                self._run_spi(_do, timeout=_SPI_CMD_TIMEOUT_S)
            self._led_brightness(self._brightness)
            self.mark_ok()
            return True
        except Exception as e:
            log.warning("keepalive: %s – Recover", e)
            return self.recover()

    def _led_write(self, on: bool) -> None:
        """LED-Pin nur an/aus – Soft-PWM flackert an diesen Modulen unter SPI-Last."""
        if self._gpio is None:
            return
        # active_low: an = Pin LOW; active_high: an = Pin HIGH
        level_on = 0 if self._led_active_low else 1
        level_off = 1 if self._led_active_low else 0
        self._gpio.write(self._led_pin, level_on if on else level_off)

    def _panel_brightness(self, percent: int) -> None:
        """Digitale Helligkeit über ST7796 (0x51), falls das Panel sie auswertet."""
        if not self._ok or self._asleep or self._spi is None:
            return
        pct = max(0, min(100, int(percent)))
        val = int(round(pct * 255 / 100.0))
        try:
            def _do() -> None:
                # BCTRL=1, DD=1, BL=1 → Helligkeitsregister aktiv
                self._cmd_unlocked(_WRCTRLD, [0x2C])
                self._cmd_unlocked(_WRDISBV, [val & 0xFF])

            with self._lock:
                self._run_spi(_do, timeout=_SPI_CMD_TIMEOUT_S)
        except Exception as e:
            log.debug("panel brightness: %s", e)

    def _led_brightness(self, percent: int) -> None:
        """Backlight: GPIO an/aus (kein PWM). Zusätzlich ST7796-Register setzen."""
        pct = max(0, min(100, int(percent)))
        if pct <= 0:
            self._led_write(False)
            return
        self._led_write(True)
        self._panel_brightness(pct)

    def _cmd_unlocked(self, cmd: int, data: bytes | bytearray | list[int] | None = None) -> None:
        assert self._spi is not None and self._gpio is not None
        self._gpio.off(self._dc_pin)
        self._spi.writebytes([cmd & 0xFF])
        if data:
            self._gpio.on(self._dc_pin)
            buf = bytes(data) if not isinstance(data, (bytes, bytearray)) else bytes(data)
            write2 = getattr(self._spi, "writebytes2", None)
            chunk = _SPI_CHUNK
            if write2 is not None:
                for i in range(0, len(buf), chunk):
                    write2(buf[i : i + chunk])
            else:
                for i in range(0, len(buf), chunk):
                    self._spi.writebytes(list(buf[i : i + chunk]))

    def _hard_reset(self) -> None:
        assert self._gpio is not None
        self._gpio.on(self._rst_pin)
        time.sleep(0.02)
        self._gpio.off(self._rst_pin)
        time.sleep(0.05)
        self._gpio.on(self._rst_pin)
        time.sleep(0.15)

    def _madctl_for_rotation(self) -> int:
        # MX=0x40 MY=0x80 MV=0x20 BGR=0x08 – Querformat 480x320 typisch 0x28
        r = self.rotation % 360
        if r == 0:
            return 0x08
        if r == 90:
            return 0x28
        if r == 180:
            return 0xC8
        if r == 270:
            return 0xE8
        return 0x28

    def _init_panel(self) -> None:
        """Init an TFT_eSPI / Waveshare ST7796S angelehnt. Läuft im SPI-Worker-Thread."""
        c = self._cmd_unlocked
        c(_SWRESET)
        time.sleep(0.12)
        c(_SLPOUT)
        time.sleep(0.12)

        # Command-Set 2 freischalten
        c(0xF0, [0xC3])
        c(0xF0, [0x96])

        c(_MADCTL, [self._madctl_for_rotation()])
        c(_COLMOD, [0x55])  # RGB565

        c(0xB4, [0x01])  # 1-dot inversion
        c(0xB6, [0x80, 0x02, 0x3B])  # Display Function Control
        c(0xE8, [0x40, 0x8A, 0x00, 0x00, 0x29, 0x19, 0xA5, 0x33])
        c(0xC1, [0x06])
        c(0xC2, [0xA7])
        c(0xC5, [0x18])
        time.sleep(0.12)

        c(
            0xE0,
            [0xF0, 0x09, 0x0B, 0x06, 0x04, 0x15, 0x2F, 0x54, 0x42, 0x3C, 0x17, 0x14, 0x18, 0x1B],
        )
        c(
            0xE1,
            [0xE0, 0x09, 0x0B, 0x06, 0x04, 0x03, 0x2B, 0x43, 0x42, 0x3B, 0x16, 0x14, 0x17, 0x1B],
        )
        time.sleep(0.12)

        c(0xF0, [0x3C])
        c(0xF0, [0x69])
        time.sleep(0.12)

        if self._invert:
            c(_INVON)
        else:
            c(_INVOFF)

        self._set_window(0, 0, self.width - 1, self.height - 1)
        c(_DISPON)
        time.sleep(0.05)
        self._asleep = False

    def _set_window(self, x0: int, y0: int, x1: int, y1: int) -> None:
        self._cmd_unlocked(_CASET, [(x0 >> 8) & 0xFF, x0 & 0xFF, (x1 >> 8) & 0xFF, x1 & 0xFF])
        self._cmd_unlocked(_RASET, [(y0 >> 8) & 0xFF, y0 & 0xFF, (y1 >> 8) & 0xFF, y1 & 0xFF])

    def set_brightness(self, percent: int) -> None:
        self._brightness = max(0, min(100, int(percent)))
        if self._asleep:
            return
        self._led_brightness(self._brightness)

    def sleep(self) -> None:
        if not self._ok or self._asleep:
            return
        try:
            with self._lock:
                def _do() -> None:
                    self._cmd_unlocked(_DISPOFF)
                    self._cmd_unlocked(_SLPIN)

                self._run_spi(_do, timeout=_SPI_CMD_TIMEOUT_S)
                self._asleep = True
        except Exception as e:
            log.debug("sleep: %s", e)
            self._asleep = True
        # Backlight aus, konfigurierte Helligkeit (self._brightness) bleibt für wake() erhalten
        self._led_write(False)

    def wake(self) -> None:
        if self._asleep or not self._ok:
            # Auch nach SPI-Tod versuchen wir Recover
            if not self._ok and not self.recover():
                return
        if self._asleep:
            try:
                with self._lock:
                    def _do() -> None:
                        self._cmd_unlocked(_SLPOUT)
                        time.sleep(0.12)
                        self._cmd_unlocked(_DISPON)

                    self._run_spi(_do, timeout=_SPI_CMD_TIMEOUT_S + 0.3)
                    self._asleep = False
                    self.mark_ok()
            except Exception as e:
                log.warning("wake: %s – Neuinitialisierung", e)
                if not self.recover():
                    return
                self._asleep = False
        # Nach dem Aufwachen Backlight auf konfigurierte Helligkeit
        self._led_brightness(self._brightness)
        self.mark_ok()

    def fill(self, color565: int) -> None:
        w, h = self.width, self.height
        pixel = bytes([(color565 >> 8) & 0xFF, color565 & 0xFF])
        row = pixel * w
        self.update_rect(0, 0, w, h, row * h)

    def update_rect(self, x: int, y: int, w: int, h: int, rgb565_bytes: bytes | bytearray) -> bool:
        if self._asleep or w <= 0 or h <= 0:
            return False
        if not self._ok:
            return False
        x = max(0, min(self.width - 1, int(x)))
        y = max(0, min(self.height - 1, int(y)))
        w = min(w, self.width - x)
        h = min(h, self.height - y)
        expected = w * h * 2
        data = bytes(rgb565_bytes)
        if len(data) < expected:
            data = data + b"\x00" * (expected - len(data))
        elif len(data) > expected:
            data = data[:expected]

        def _do() -> None:
            self._set_window(x, y, x + w - 1, y + h - 1)
            assert self._spi is not None and self._gpio is not None
            self._gpio.off(self._dc_pin)
            self._spi.writebytes([_RAMWR])
            self._gpio.on(self._dc_pin)
            write = getattr(self._spi, "writebytes2", None)
            chunk = _SPI_CHUNK
            if write is not None:
                for i in range(0, len(data), chunk):
                    write(data[i : i + chunk])
            else:
                for i in range(0, len(data), chunk):
                    self._spi.writebytes(list(data[i : i + chunk]))

        try:
            with self._lock:
                self._run_spi(_do, timeout=_SPI_FRAME_TIMEOUT_S)
            self.mark_ok()
            return True
        except Exception as e:
            log.warning("update_rect fehlgeschlagen: %s", e)
            self._note_fail()
            # Einmal Recover versuchen – Aufrufer kann Frame wiederholen
            if self.recover():
                try:
                    with self._lock:
                        self._run_spi(_do, timeout=_SPI_FRAME_TIMEOUT_S)
                    self.mark_ok()
                    return True
                except Exception as e2:
                    log.warning("update_rect nach Recover: %s", e2)
                    self._note_fail()
            return False

    def color_bars(self) -> None:
        colors = [
            _rgb888_to_565(255, 0, 0),
            _rgb888_to_565(0, 255, 0),
            _rgb888_to_565(0, 0, 255),
            _rgb888_to_565(255, 255, 0),
            _rgb888_to_565(0, 255, 255),
            _rgb888_to_565(255, 0, 255),
            _rgb888_to_565(255, 255, 255),
            _rgb888_to_565(0, 0, 0),
        ]
        bw = max(1, self.width // len(colors))
        for i, c in enumerate(colors):
            pixel = bytes([(c >> 8) & 0xFF, c & 0xFF])
            block = pixel * (bw * self.height)
            self.update_rect(i * bw, 0, bw, self.height, block)


def rgb_to_565(r: int, g: int, b: int) -> int:
    return _rgb888_to_565(r, g, b)


def hex_to_565(hex_color: str) -> int:
    s = (hex_color or "").strip().lstrip("#")
    if len(s) >= 6:
        return _rgb888_to_565(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return 0
