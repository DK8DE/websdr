#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GPIO-Hilfen über lgpio – Pi 5: Header-Pins = Chip „pinctrl-rp1“ (gpiochip15)."""

from __future__ import annotations

import logging
import os
from typing import Optional

log = logging.getLogger("websdr.gpio_pins")


def _chip_ids_raw() -> list[int]:
    out: list[int] = []
    try:
        for name in os.listdir("/dev"):
            if name.startswith("gpiochip"):
                out.append(int(name.replace("gpiochip", "")))
    except OSError:
        out = [15, 13, 0, 4, 11, 12, 14]
    return sorted(set(out))


def _chip_meta(lgpio, handle: int) -> tuple[int, str, str]:
    """(nlines, name, label) aus gpio_get_chip_info."""
    try:
        info = lgpio.gpio_get_chip_info(handle)
        # Pi5/lgpio: [flags_or_0, nlines, name, label]
        if isinstance(info, (tuple, list)) and len(info) >= 4:
            return int(info[1] or 0), str(info[2] or ""), str(info[3] or "")
        if isinstance(info, (tuple, list)) and len(info) >= 2:
            return int(info[0] or 0), str(info[1] or ""), ""
    except Exception:
        pass
    return 0, "", ""


def list_chip_ids() -> list[int]:
    """pinctrl-rp1 (BCM-Header) zuerst, brcmstb-Hilfschips zuletzt."""
    try:
        import lgpio
    except Exception:
        return _chip_ids_raw()

    header: list[int] = []
    other: list[int] = []
    for chip in _chip_ids_raw():
        try:
            h = lgpio.gpiochip_open(chip)
        except Exception:
            continue
        try:
            _n, name, label = _chip_meta(lgpio, h)
            blob = f"{name} {label}".lower()
            if "pinctrl-rp1" in blob or "rp1" in blob:
                header.append(chip)
            elif "brcmstb" in blob:
                other.append(chip)  # nachrangig
            else:
                other.insert(0, chip)
        finally:
            try:
                lgpio.gpiochip_close(h)
            except Exception:
                pass
    return header + other if (header or other) else _chip_ids_raw()


def _is_header_chip(lgpio, handle: int) -> bool:
    _n, name, label = _chip_meta(lgpio, handle)
    blob = f"{name} {label}".lower()
    if "pinctrl-rp1" in blob or (name.startswith("gpiochip") and "rp1" in blob):
        return True
    # Fallback: großer Chip ohne brcmstb
    if _n >= 40 and "brcmstb" not in blob:
        return True
    return False


class LgpioPins:
    """BCM-GPIO (GPIO2/3/17/18/24/25/27 …) über pinctrl-rp1."""

    def __init__(self) -> None:
        self._lgpio = None
        self._handle: Optional[int] = None
        self._chip: Optional[int] = None
        self._claimed: set[int] = set()

    @property
    def ok(self) -> bool:
        return self._handle is not None

    def open_for_pins(self, pins: list[int]) -> bool:
        try:
            import lgpio
        except Exception as e:
            log.warning("lgpio fehlt: %s", e)
            return False
        self._lgpio = lgpio
        last = None
        # Zwei Durchläufe: 1) nur Header-Chip, 2) Fallback alle
        candidates = list_chip_ids()
        for require_header in (True, False):
            for chip in candidates:
                try:
                    h = lgpio.gpiochip_open(chip)
                except Exception as e:
                    last = e
                    continue
                try:
                    if require_header and not _is_header_chip(lgpio, h):
                        lgpio.gpiochip_close(h)
                        continue
                    # brcmstb nie für BCM-Header verwenden
                    _n, name, label = _chip_meta(lgpio, h)
                    if "brcmstb" in f"{name} {label}".lower():
                        lgpio.gpiochip_close(h)
                        continue

                    ok = True
                    claimed: list[int] = []
                    for p in pins:
                        try:
                            lgpio.gpio_claim_output(h, int(p))
                            claimed.append(int(p))
                        except Exception as e:
                            ok = False
                            last = e
                            break
                    if not ok:
                        for p in claimed:
                            try:
                                lgpio.gpio_free(h, p)
                            except Exception:
                                pass
                        lgpio.gpiochip_close(h)
                        continue

                    self._handle = h
                    self._chip = chip
                    self._claimed = set(claimed)
                    log.info(
                        "lgpio chip=%s label=%r pins=%s",
                        chip,
                        label or name,
                        sorted(self._claimed),
                    )
                    return True
                except Exception as e:
                    last = e
                    try:
                        lgpio.gpiochip_close(h)
                    except Exception:
                        pass
        log.warning("Kein gpiochip für Pins %s (%s)", pins, last)
        return False

    def write(self, pin: int, level: int) -> None:
        if self._lgpio is None or self._handle is None:
            return
        try:
            self._lgpio.gpio_write(self._handle, int(pin), 1 if level else 0)
        except Exception as e:
            log.debug("gpio_write %s: %s", pin, e)

    def on(self, pin: int) -> None:
        self.write(pin, 1)

    def off(self, pin: int) -> None:
        self.write(pin, 0)

    def claim_input(self, pin: int, *, pull_up: bool = True) -> bool:
        if self._lgpio is None or self._handle is None:
            return False
        try:
            pull = getattr(self._lgpio, "SET_PULL_UP", 32) if pull_up else getattr(self._lgpio, "SET_PULL_DOWN", 64)
            self._lgpio.gpio_claim_input(self._handle, int(pin), pull)
            self._claimed.add(int(pin))
            return True
        except Exception as e:
            log.debug("claim_input %s: %s", pin, e)
            try:
                self._lgpio.gpio_claim_input(self._handle, int(pin))
                self._claimed.add(int(pin))
                return True
            except Exception as e2:
                log.warning("claim_input %s fehlgeschlagen: %s", pin, e2)
                return False

    def read(self, pin: int) -> int:
        if self._lgpio is None or self._handle is None:
            return 1
        try:
            return int(self._lgpio.gpio_read(self._handle, int(pin)))
        except Exception:
            return 1

    def close(self) -> None:
        if self._lgpio is None or self._handle is None:
            return
        for p in list(self._claimed):
            try:
                self._lgpio.gpio_free(self._handle, p)
            except Exception:
                pass
        try:
            self._lgpio.gpiochip_close(self._handle)
        except Exception:
            pass
        self._handle = None
        self._claimed.clear()
