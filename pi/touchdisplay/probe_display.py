#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kurzer Hardware-Check: Touch-Controller (FT6336U) antwortet auf I2C?

Exit 0 = Display erkannt, Exit 1 = nicht erkannt.
CLI: python -m touchdisplay.probe_display   (oder direkt diese Datei)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional


def _scan_bus(bus_id: int) -> list[int]:
    try:
        from smbus2 import SMBus
    except Exception:
        return []
    found: list[int] = []
    try:
        with SMBus(bus_id) as bus:
            for addr in range(0x08, 0x78):
                try:
                    bus.read_byte(addr)
                    found.append(addr)
                except Exception:
                    continue
    except Exception:
        return []
    return found


def _pulse_reset(rst_pin: int) -> bool:
    try:
        from touchdisplay.gpio_pins import LgpioPins
    except Exception:
        try:
            from gpio_pins import LgpioPins  # type: ignore
        except Exception:
            return False
    gpio = LgpioPins()
    if not gpio.open_for_pins([rst_pin]):
        return False
    try:
        import time

        # wie FT6336U._reset: HIGH → LOW → HIGH
        gpio.on(rst_pin)
        time.sleep(0.01)
        gpio.off(rst_pin)
        time.sleep(0.02)
        gpio.on(rst_pin)
        time.sleep(0.1)
        return True
    finally:
        gpio.close()


def probe_ft6336u(
    *,
    i2c_bus: int = 1,
    i2c_addrs: tuple[int, ...] = (0x38, 0x48),
    rst_pin: int = 27,
    require_spi: bool = True,
) -> tuple[bool, str]:
    """True wenn FT6336U lesbar und (optional) SPI-Gerät vorhanden."""
    spi = Path("/dev/spidev0.0")
    i2c = Path(f"/dev/i2c-{int(i2c_bus)}")
    if require_spi and not spi.exists():
        return False, f"SPI fehlt ({spi})"
    if not i2c.exists():
        return False, f"I2C fehlt ({i2c})"

    try:
        from smbus2 import SMBus
    except Exception as exc:
        return False, f"smbus2 fehlt: {exc}"

    # Soft-Reset der Touch-Leitung hilft oft nach Boot
    _pulse_reset(int(rst_pin))

    last_err: Optional[Exception] = None
    try:
        with SMBus(int(i2c_bus)) as bus:
            for addr in i2c_addrs:
                a = int(addr) & 0x7F
                try:
                    bus.read_byte_data(a, 0x02)  # TD_STATUS
                    return True, f"FT6336U ok (bus={i2c_bus} addr=0x{a:02X})"
                except Exception as exc:
                    last_err = exc
    except Exception as exc:
        return False, f"I2C-Bus {i2c_bus} nicht nutzbar: {exc}"

    seen = _scan_bus(int(i2c_bus))
    detail = f"probiert {[hex(a) for a in i2c_addrs]}"
    if seen:
        detail += f"; Scan: {[hex(x) for x in seen]}"
    else:
        detail += "; Scan: keine Geräte"
    if last_err:
        detail += f"; letzter Fehler: {last_err}"
    return False, f"FT6336U nicht gefunden ({detail})"


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="WebSDR Display-Hardware prüfen")
    p.add_argument("--bus", type=int, default=1)
    p.add_argument("--addr", type=lambda s: int(s, 0), action="append", default=None)
    p.add_argument("--rst-pin", type=int, default=27)
    p.add_argument("--no-spi", action="store_true")
    args = p.parse_args(argv)
    addrs = tuple(args.addr) if args.addr else (0x38, 0x48)
    ok, msg = probe_ft6336u(
        i2c_bus=args.bus,
        i2c_addrs=addrs,
        rst_pin=args.rst_pin,
        require_spi=not args.no_spi,
    )
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    # Damit „python probe_display.py“ aus bin/touchdisplay funktioniert
    _bin = Path(__file__).resolve().parents[1]
    if str(_bin) not in sys.path:
        sys.path.insert(0, str(_bin))
    raise SystemExit(main())
