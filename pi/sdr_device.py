#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Einheitliche SDR-Schnittstelle.

RTL-SDR (pyrtlsdr) und alle übrigen Typen über SoapySDR
(HackRF, Airspy, LimeSDR, bladeRF, …).
Frequenzen in der Config = Amateurfunkfrequenz (Empfang).
Hardware-LO: f_hardware = f_empfang + hardware_offset_hz
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

# Soapy-Treiber, die wir nicht als USB-Empfänger listen
_SOAPY_SKIP = frozenset({"rtlsdr", "rtl", "audio", "remote", "null"})

# Anzeigenamen für Labels
_DRIVER_LABELS = {
    "hackrf": "HackRF",
    "airspy": "Airspy",
    "airspyhf": "Airspy HF+",
    "lime": "LimeSDR",
    "bladerf": "bladeRF",
}

# Soapy setGain-Stufen (LNA/VGA/AMP) sinnvoll
STAGE_GAIN_DRIVERS = frozenset({"hackrf", "airspy", "airspyhf"})

# Seriennummern, die bei RTL oft identisch sind → kein zuverlässiger Hotplug-Match
GENERIC_SDR_SERIALS = frozenset({"", "?", "00000000", "00000001"})


@dataclass
class SdrDeviceInfo:
    """Erkanntes Gerät (für die Web-UI)."""

    index: int
    serial: str
    label: str
    driver: str = "rtl-sdr"
    vendor_product: str = ""
    missing: bool = False  # konfiguriert, aber derzeit nicht angeschlossen
    usb_path: str = ""  # z. B. "1-1.2" (physischer Port, stabiler als SN)


@dataclass
class SdrOpenConfig:
    """Öffnungsparameter aus config.json → sdr / receivers[]."""

    device_index: Optional[int] = None
    serial: str = ""
    sample_rate_hz: float = 1_024_000.0
    center_freq_hz: float = 145_662_500.0  # Amateurfunk-Mitte
    hardware_offset_hz: float = 0.0
    gain_db: float = 32.8
    ppm: int = 0
    # Soapy-Stufen (HackRF / Airspy)
    lna_gain: int = 24
    vga_gain: int = 20
    amp_enable: bool = False
    driver: str = "rtl-sdr"


def hardware_freq_hz(receive_hz: float, hardware_offset_hz: float) -> float:
    """Zentrale Umrechnung: Empfangsfrequenz → SDR-Hardwarefrequenz."""
    return float(receive_hz) + float(hardware_offset_hz or 0.0)


def soft_ppm_channel_offset_hz(
    frequency_hz: float,
    receive_center_hz: float,
    ppm: int = 0,
) -> float:
    """
    Kanal-ZF mit Soft-PPM bei festem LO (FC0013: LO nicht verstimmen).

    Äquivalent zum Soft-LO center*(1+ppm/1e6):
      ppm>0 (Peak zu hoch / LO effektiv zu niedrig) → Offset anheben,
      damit der Channelizer den Träger trifft, ohne den Tuner zu bewegen.
    """
    base = float(frequency_hz) - float(receive_center_hz)
    p = int(ppm or 0)
    if not p:
        return base
    corr = float(receive_center_hz) * float(p) * 1e-6
    # Harte Grenze: Korrektur größer als Kanalraster → eher Kalibrierfehler
    if abs(corr) > 12_500.0:
        corr = 12_500.0 if corr > 0 else -12_500.0
    return base + corr


def uses_stage_gains(driver: str) -> bool:
    return normalize_driver(driver) in STAGE_GAIN_DRIVERS


def serial_usable(serial: str) -> bool:
    """True, wenn die SN als eindeutiger Hotplug-Match taugt."""
    return str(serial or "").strip() not in GENERIC_SDR_SERIALS


_SERIAL_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def normalize_rtl_serial(serial: str) -> str:
    """SN für EEPROM/Config: trimmen, Länge/Zeichen prüfen."""
    s = str(serial or "").strip()
    if not s or not _SERIAL_RE.match(s):
        raise ValueError(
            "Seriennummer ungültig (1–32 Zeichen: Buchstaben, Ziffern, . _ -)"
        )
    if not serial_usable(s):
        raise ValueError(
            f"Seriennummer „{s}“ ist ein Werks-Standard und nicht eindeutig"
        )
    return s


def write_rtl_eeprom_serial(*, device_index: int, serial: str) -> str:
    """
    Schreibt die Seriennummer per rtl_eeprom in den Stick.
    Voraussetzung: Gerät frei (multi-rx gestoppt). Danach Stick ab-/anstecken.
    """
    sn = normalize_rtl_serial(serial)
    idx = int(device_index)
    if idx < 0:
        raise ValueError("Ungültiger Geräteindex")
    exe = shutil.which("rtl_eeprom")
    if not exe:
        raise RuntimeError("rtl_eeprom nicht gefunden (Paket rtl-sdr installieren)")
    # rtl_eeprom fragt interaktiv: „Write new configuration … [y/n]?“
    proc = subprocess.run(
        [exe, "-d", str(idx), "-s", sn],
        input="y\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        raise RuntimeError(
            (out.splitlines()[-1] if out else f"rtl_eeprom exit {proc.returncode}")[:200]
        )
    return sn


def _sysfs_usb_paths_for_vendor(vendor_hex: str) -> list[str]:
    """
    USB-Port-Pfade aus sysfs (z. B. '1-1.2'), sortiert nach Bus/Adresse.
    vendor_hex ohne 0x, kleingeschrieben (RTL: 0bda).
    """
    root = Path("/sys/bus/usb/devices")
    if not root.is_dir():
        return []
    rows: list[tuple[int, int, str]] = []
    want = vendor_hex.lower().strip()
    for node in root.iterdir():
        name = node.name
        # Nur echte Geräte-Knoten (Bus-Port), keine Interface-Einträge (1-1.2:1.0)
        if ":" in name or name.startswith("usb"):
            continue
        try:
            vend = (node / "idVendor").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if vend != want:
            continue
        try:
            bus = int((node / "busnum").read_text(encoding="utf-8").strip())
            addr = int((node / "devnum").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            bus, addr = 0, 0
        rows.append((bus, addr, name))
    rows.sort(key=lambda t: (t[0], t[1]))
    return [p for _, _, p in rows]


def _format_device_label(
    *,
    nice: str,
    index: int,
    serial: str,
    usb_path: str = "",
) -> str:
    parts = [f"{nice} #{index}"]
    if usb_path:
        parts.append(f"USB {usb_path}")
    ser = str(serial or "").strip()
    if ser and ser != "?":
        sn = ser[-8:] if len(ser) > 8 else ser
        parts.append(f"SN {sn}")
    return " · ".join(parts)


def list_rtl_devices() -> list[SdrDeviceInfo]:
    """Angeschlossene RTL-SDR auflisten."""
    try:
        from rtlsdr import RtlSdr
    except ImportError:
        return []

    serials: list[str] = []
    try:
        serials = list(RtlSdr.get_device_serial_addresses() or [])
    except Exception:
        return []

    usb_paths = _sysfs_usb_paths_for_vendor("0bda")
    out: list[SdrDeviceInfo] = []
    for i, ser in enumerate(serials):
        # SN oft nicht eindeutig (viele Sticks = 00000001) – Index (+ USB-Pfad) ist der Schlüssel
        ser_s = str(ser or "").strip() or "?"
        usb = usb_paths[i] if i < len(usb_paths) else ""
        out.append(
            SdrDeviceInfo(
                index=i,
                serial=ser_s,
                label=_format_device_label(nice="RTL-SDR", index=i, serial=ser_s, usb_path=usb),
                driver="rtl-sdr",
                vendor_product="RTL2832U",
                usb_path=usb,
            )
        )
    return out


def list_soapy_devices() -> list[SdrDeviceInfo]:
    """Angeschlossene Soapy-Geräte (ohne RTL – der läuft über pyrtlsdr)."""
    try:
        import SoapySDR
    except ImportError:
        return []
    try:
        results = list(SoapySDR.Device.enumerate({}))
    except Exception:
        return []

    per_driver: dict[str, int] = {}
    out: list[SdrDeviceInfo] = []
    for raw in results:
        args = dict(raw)
        raw_drv = str(args.get("driver") or "").strip().lower()
        if not raw_drv or raw_drv in _SOAPY_SKIP:
            continue
        drv = normalize_driver(raw_drv)
        if drv == "rtl-sdr":
            continue
        idx = per_driver.get(drv, 0)
        per_driver[drv] = idx + 1
        serial = str(args.get("serial") or "").strip()
        ser_s = serial or f"{drv}-{idx}"
        nice = _DRIVER_LABELS.get(drv, drv)
        usb = str(
            args.get("device")
            or args.get("usb")
            or args.get("path")
            or ""
        ).strip()
        # Soapy device= oft Produktname, kein Port – nur kurze Pfad-ähnliche Werte übernehmen
        if usb and (" " in usb or len(usb) > 24 or not any(ch.isdigit() for ch in usb)):
            usb = ""
        label = _format_device_label(nice=nice, index=idx, serial=serial or ser_s, usb_path=usb)
        out.append(
            SdrDeviceInfo(
                index=idx,
                serial=ser_s,
                label=label,
                driver=drv,
                vendor_product=str(args.get("device") or args.get("label") or nice),
                usb_path=usb,
            )
        )
    return out


def list_hackrf_devices() -> list[SdrDeviceInfo]:
    """Kompatibilität: nur HackRF aus der Soapy-Liste."""
    return [d for d in list_soapy_devices() if d.driver == "hackrf"]


def list_sdr_devices() -> list[SdrDeviceInfo]:
    """Alle unterstützten Empfänger (RTL + Soapy)."""
    return list_rtl_devices() + list_soapy_devices()


class SdrSource(ABC):
    """Abstrakte IQ-Quelle (liefert complex64-Blöcke)."""

    @abstractmethod
    def open(self, cfg: SdrOpenConfig) -> None:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    @abstractmethod
    def start_samples_async(
        self, on_iq: Callable[[np.ndarray], None], num_samples: int
    ) -> None:
        """Blockierend IQ lesen und on_iq(complex64) aufrufen bis cancel."""
        ...

    @abstractmethod
    def cancel_async(self) -> None:
        ...

    @property
    @abstractmethod
    def sample_rate_hz(self) -> float:
        ...

    @property
    @abstractmethod
    def center_freq_hz(self) -> float:
        """Tatsächlich eingestellte Hardware-Mittenfrequenz."""
        ...

    @property
    @abstractmethod
    def receive_center_hz(self) -> float:
        """Amateurfunk-Mitte (ohne Hardware-Offset)."""
        ...

    @property
    def driver_name(self) -> str:
        return "unknown"

    @property
    def device_label(self) -> str:
        return ""


class RtlSdrSource(SdrSource):
    """RTL-SDR über pyrtlsdr."""

    def __init__(self) -> None:
        self._sdr = None
        self._cfg: Optional[SdrOpenConfig] = None
        self._receive_center = 0.0
        self._label = ""
        self._stop = threading.Event()

    @property
    def driver_name(self) -> str:
        return "rtl-sdr"

    @property
    def device_label(self) -> str:
        return self._label

    def open(self, cfg: SdrOpenConfig) -> None:
        from rtlsdr import RtlSdr

        self._cfg = cfg
        self._receive_center = float(cfg.center_freq_hz)
        self._stop.clear()
        kwargs: dict[str, Any] = {}
        serial = (cfg.serial or "").strip()
        # Eindeutige SN zuerst (überlebt USB-Port-Wechsel); sonst Index
        if serial_usable(serial):
            kwargs["serial_number"] = serial
            self._label = f"RTL-SDR SN {serial}"
        elif cfg.device_index is not None:
            idx = int(cfg.device_index)
            kwargs["device_index"] = idx
            self._label = f"RTL-SDR #{idx}"
        else:
            kwargs["device_index"] = 0
            self._label = "RTL-SDR #0"

        self._sdr = RtlSdr(**kwargs)
        self._sdr.sample_rate = float(cfg.sample_rate_hz)
        # Nie freq_correction und nie Soft-PPM am LO (FC0013: sonst USB-Drops/Ruckeln).
        # PPM wirkt nur digital in multi_rx (soft_ppm_channel_offset_hz).
        hw = hardware_freq_hz(cfg.center_freq_hz, cfg.hardware_offset_hz)
        self._sdr.center_freq = hw
        self._sdr.gain = float(cfg.gain_db)
        # Mehr/größere USB-Puffer – gegen Transfer-Timeouts am FC0013
        for attr, val in (("num_buffers", 32), ("buffer_size", 256 * 1024)):
            if hasattr(self._sdr, attr):
                try:
                    setattr(self._sdr, attr, val)
                except Exception:
                    pass

        try:
            serials = list(RtlSdr.get_device_serial_addresses() or [])
            idx = int(kwargs.get("device_index", -1))
            if 0 <= idx < len(serials):
                self._label = f"RTL-SDR #{idx} · SN {serials[idx]}"
        except Exception:
            pass

    def close(self) -> None:
        self._stop.set()
        if self._sdr is not None:
            try:
                self._sdr.close()
            except Exception:
                pass
            self._sdr = None

    def start_samples_async(
        self, on_iq: Callable[[np.ndarray], None], num_samples: int
    ) -> None:
        """IQ lesen bis cancel/close (pyrtlsdr read_bytes_async)."""
        from iq_channel import bytes_to_iq

        if self._sdr is None:
            raise RuntimeError("SDR nicht geöffnet")
        num_bytes = max(512, int(num_samples) * 2)
        self._stop.clear()

        def _cb(raw, _ctx=None):
            if self._stop.is_set():
                return
            on_iq(bytes_to_iq(bytes(raw)))

        try:
            self._sdr.read_bytes_async(_cb, num_bytes)
        except Exception:
            if not self._stop.is_set():
                raise

    def cancel_async(self) -> None:
        self._stop.set()
        if self._sdr is None:
            return
        try:
            self._sdr.cancel_read_async()
        except Exception:
            pass

    @property
    def sample_rate_hz(self) -> float:
        if self._sdr is None:
            return 0.0
        return float(self._sdr.sample_rate)

    @property
    def center_freq_hz(self) -> float:
        if self._sdr is None:
            return 0.0
        return float(self._sdr.center_freq)

    @property
    def receive_center_hz(self) -> float:
        return float(self._receive_center)


def _soapy_driver_key(driver: str) -> str:
    """Soapy enumerate/open driver=… Schlüssel."""
    d = normalize_driver(driver)
    # Lime-Suite meldet sich als "lime"
    return d


def _clamp_soapy_rate(driver: str, rate: float) -> float:
    d = normalize_driver(driver)
    if d == "hackrf":
        return max(2e6, min(20e6, rate))
    if d == "airspy":
        return max(2.5e6, min(10e6, rate))
    if d == "airspyhf":
        return max(192e3, min(912e3, rate))
    if d in ("lime", "bladerf"):
        return max(1e6, min(30e6, rate))
    return max(2e5, min(30e6, rate))


def _apply_soapy_gains(dev: Any, cfg: SdrOpenConfig) -> None:
    """Gain-Elemente setzen; fehlende Namen werden still übersprungen."""
    from SoapySDR import SOAPY_SDR_RX

    names: list[str] = []
    try:
        names = [str(n) for n in (dev.listGains(SOAPY_SDR_RX, 0) or [])]
    except Exception:
        names = []
    name_l = {n.lower(): n for n in names}

    def _set_named(candidates: tuple[str, ...], value: float) -> bool:
        for c in candidates:
            real = name_l.get(c.lower())
            if real is None:
                continue
            try:
                dev.setGain(SOAPY_SDR_RX, 0, real, float(value))
                return True
            except Exception:
                continue
        return False

    if uses_stage_gains(cfg.driver) or name_l:
        _set_named(("LNA", "LNA_GAIN", "RF"), float(cfg.lna_gain))
        _set_named(("VGA", "IF", "MIX", "MIXER", "BB"), float(cfg.vga_gain))
        amp_val = 14.0 if cfg.amp_enable else 0.0
        if not _set_named(("AMP", "AMP1", "BIAS", "BIAS_T"), amp_val):
            try:
                if cfg.driver == "hackrf":
                    dev.writeSetting("bias_tx", "true" if cfg.amp_enable else "false")
            except Exception:
                pass

    # Overall / Fallback – nie zusätzlich bei LNA/VGA-Geräten (sonst RTL-Rest gain_db)
    if uses_stage_gains(cfg.driver):
        return
    try:
        if float(cfg.gain_db) > 0:
            if "GAIN" in {n.upper() for n in names} or not names:
                try:
                    dev.setGain(SOAPY_SDR_RX, 0, float(cfg.gain_db))
                except Exception:
                    _set_named(("PGA", "GAIN", "overall", "OVERALL"), float(cfg.gain_db))
    except Exception:
        pass


class SoapySdrSource(SdrSource):
    """Generische SoapySDR-IQ-Quelle (HackRF, Airspy, Lime, bladeRF, …)."""

    def __init__(self) -> None:
        self._dev = None
        self._stream = None
        self._cfg: Optional[SdrOpenConfig] = None
        self._receive_center = 0.0
        self._label = "SoapySDR"
        self._driver = "soapy"
        self._rate = 0.0
        self._hw_center = 0.0
        self._stop = threading.Event()

    @property
    def driver_name(self) -> str:
        return self._driver

    @property
    def device_label(self) -> str:
        return self._label

    def open(self, cfg: SdrOpenConfig) -> None:
        import SoapySDR
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX

        self._cfg = cfg
        self._driver = normalize_driver(cfg.driver)
        self._receive_center = float(cfg.center_freq_hz)
        self._stop.clear()

        soapy_drv = _soapy_driver_key(self._driver)
        args: dict[str, str] = {"driver": soapy_drv}
        serial = (cfg.serial or "").strip()
        placeholder = serial.startswith(f"{self._driver}-") or serial.startswith(f"{soapy_drv}-")

        if cfg.device_index is not None:
            results = list(SoapySDR.Device.enumerate({"driver": soapy_drv}))
            idx = int(cfg.device_index)
            if 0 <= idx < len(results):
                args = dict(results[idx])
            elif serial and not placeholder:
                args["serial"] = serial
        elif serial and not placeholder:
            args["serial"] = serial

        self._dev = SoapySDR.Device(args)
        rate = _clamp_soapy_rate(self._driver, float(cfg.sample_rate_hz))
        self._dev.setSampleRate(SOAPY_SDR_RX, 0, rate)
        self._rate = float(self._dev.getSampleRate(SOAPY_SDR_RX, 0))

        hw = hardware_freq_hz(cfg.center_freq_hz, cfg.hardware_offset_hz)
        self._dev.setFrequency(SOAPY_SDR_RX, 0, hw)
        self._hw_center = float(self._dev.getFrequency(SOAPY_SDR_RX, 0))

        try:
            if int(cfg.ppm):
                self._dev.setFrequencyCorrection(SOAPY_SDR_RX, 0, float(cfg.ppm))
        except Exception:
            pass

        _apply_soapy_gains(self._dev, cfg)

        ser = ""
        try:
            ser = str(self._dev.getHardwareInfo().get("serial") or serial or "")
        except Exception:
            ser = serial
        nice = _DRIVER_LABELS.get(self._driver, self._driver)
        idx_s = f"#{int(cfg.device_index)}" if cfg.device_index is not None else ""
        self._label = f"{nice} {idx_s}".strip() + (f" · SN {ser}" if ser and not placeholder else "")

        self._stream = self._dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
        self._dev.activateStream(self._stream)

    def close(self) -> None:
        self.cancel_async()
        if self._dev is not None and self._stream is not None:
            try:
                self._dev.deactivateStream(self._stream)
            except Exception:
                pass
            try:
                self._dev.closeStream(self._stream)
            except Exception:
                pass
        self._stream = None
        self._dev = None

    def start_samples_async(
        self, on_iq: Callable[[np.ndarray], None], num_samples: int
    ) -> None:
        from SoapySDR import SOAPY_SDR_OVERFLOW, SOAPY_SDR_TIMEOUT

        if self._dev is None or self._stream is None:
            raise RuntimeError(f"{self._driver} nicht geöffnet")
        n = max(1024, int(num_samples))
        buff = np.empty(n, dtype=np.complex64)
        self._stop.clear()
        while not self._stop.is_set():
            sr = self._dev.readStream(self._stream, [buff], n, timeoutUs=1_000_000)
            if sr.ret == SOAPY_SDR_TIMEOUT:
                continue
            if sr.ret == SOAPY_SDR_OVERFLOW:
                continue
            if sr.ret < 0:
                raise RuntimeError(f"{self._driver} readStream Fehler: {sr.ret}")
            if sr.ret > 0:
                on_iq(buff[: sr.ret].copy())

    def cancel_async(self) -> None:
        self._stop.set()

    @property
    def sample_rate_hz(self) -> float:
        return float(self._rate)

    @property
    def center_freq_hz(self) -> float:
        return float(self._hw_center)

    @property
    def receive_center_hz(self) -> float:
        return float(self._receive_center)


# Rückwärtskompatibilität
class HackrfSource(SoapySdrSource):
    """Alias: HackRF über generischen Soapy-Pfad."""


def normalize_driver(driver: str) -> str:
    d = str(driver or "rtl-sdr").lower().strip()
    if d in ("rtl-sdr", "rtlsdr", "rtl", "dx-patrol", "dxpatrol"):
        return "rtl-sdr"
    if d in ("hackrf", "hackrfone", "hackrf-one"):
        return "hackrf"
    if d in ("airspy", "airspy-mini", "airspy_r2", "airspyr2"):
        return "airspy"
    if d in ("airspyhf", "airspy-hf", "airspy_hf", "airspyhf+"):
        return "airspyhf"
    if d in ("lime", "lms7", "limesdr", "lime-mini", "limesdrmini"):
        return "lime"
    if d in ("bladerf", "blade", "blade-rf", "nuand"):
        return "bladerf"
    return d


def open_sdr_from_config(
    sdr_section: dict[str, Any], center_receive_hz: float, sample_rate_hz: float
) -> SdrSource:
    """SDR aus Config-Abschnitt (sdr oder receivers[]) öffnen."""
    driver = normalize_driver(str(sdr_section.get("driver") or "rtl-sdr"))
    serial = str(sdr_section.get("serial") or "").strip()
    idx_raw = sdr_section.get("device_index")
    device_index: Optional[int]
    try:
        device_index = int(idx_raw) if idx_raw is not None and str(idx_raw) != "" else None
    except (TypeError, ValueError):
        device_index = None

    cfg = SdrOpenConfig(
        device_index=device_index,
        serial=serial,
        sample_rate_hz=float(sample_rate_hz),
        center_freq_hz=float(center_receive_hz),
        hardware_offset_hz=float(sdr_section.get("hardware_offset_hz") or 0.0),
        gain_db=float(
            sdr_section.get(
                "gain_db",
                0.0 if driver in STAGE_GAIN_DRIVERS else 32.8,
            )
        ),
        ppm=int(sdr_section.get("ppm") or 0),
        lna_gain=int(sdr_section.get("lna_gain", 24)),
        vga_gain=int(sdr_section.get("vga_gain", 20)),
        amp_enable=bool(sdr_section.get("amp_enable", False)),
        driver=driver,
    )
    if driver in STAGE_GAIN_DRIVERS:
        cfg.gain_db = 0.0
    if driver == "rtl-sdr":
        src: SdrSource = RtlSdrSource()
    else:
        # Alle übrigen Typen über Soapy (HackRF, Airspy, Lime, bladeRF, …)
        src = SoapySdrSource()
    src.open(cfg)
    return src


def validate_center_with_offset(
    receive_center_hz: float,
    hardware_offset_hz: float,
    sample_rate_hz: float,
    channel_freqs_hz: list[float],
    *,
    driver: str = "rtl-sdr",
) -> list[str]:
    """Bandbreiten-Check auf Empfangsfrequenzen; Hinweis auf Hardware-LO."""
    warnings: list[str] = []
    half = 0.4 * float(sample_rate_hz)
    for f in channel_freqs_hz:
        off = abs(float(f) - float(receive_center_hz))
        if off > half:
            warnings.append(
                f"Kanal {f/1e6:.4f} MHz: Offset {off/1e3:.1f} kHz außerhalb "
                f"±{half/1e3:.0f} kHz bei {sample_rate_hz/1e3:.0f} kS/s"
            )
    hw = hardware_freq_hz(receive_center_hz, hardware_offset_hz)
    if abs(hardware_offset_hz) >= 1.0:
        warnings.append(
            f"Hardware-LO {hw/1e6:.4f} MHz "
            f"(Empfang {receive_center_hz/1e6:.4f} MHz + Offset {hardware_offset_hz/1e3:+.1f} kHz)"
        )
    d = normalize_driver(driver)
    ranges = {
        "rtl-sdr": (24e6, 1766e6, "24–1766 MHz"),
        "hackrf": (1e6, 6e9, "1–6000 MHz"),
        "airspy": (24e6, 1.8e9, "24–1800 MHz"),
        "airspyhf": (0.0, 31e6, "0–31 MHz"),
        "lime": (100e3, 3.8e9, "0.1–3800 MHz"),
        "bladerf": (47e6, 6e9, "47–6000 MHz"),
    }
    if d in ranges:
        lo, hi, label = ranges[d]
        if hw < lo or hw > hi:
            warnings.append(
                f"Hardwarefrequenz {hw/1e6:.3f} MHz außerhalb {_DRIVER_LABELS.get(d, d)}-Bereich ({label})"
            )
    return warnings
