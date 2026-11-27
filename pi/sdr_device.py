#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Einheitliche SDR-Schnittstelle.

RTL-SDR (pyrtlsdr) und HackRF (SoapySDR).
Frequenzen in der Config = Amateurfunkfrequenz (Empfang).
Hardware-LO: f_hardware = f_empfang + hardware_offset_hz
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np


@dataclass
class SdrDeviceInfo:
    """Erkanntes Gerät (für die Web-UI)."""

    index: int
    serial: str
    label: str
    driver: str = "rtl-sdr"
    vendor_product: str = ""


@dataclass
class SdrOpenConfig:
    """Öffnungsparameter aus config.json → sdr / receivers[]."""

    device_index: Optional[int] = None
    serial: str = ""
    sample_rate_hz: float = 1_024_000.0
    center_freq_hz: float = 145_662_500.0  # Amateurfunk-Mitte
    hardware_offset_hz: float = 0.0
    gain_db: float = 40.2
    ppm: int = 0
    # HackRF (Soapy)
    lna_gain: int = 24
    vga_gain: int = 20
    amp_enable: bool = False
    driver: str = "rtl-sdr"


def hardware_freq_hz(receive_hz: float, hardware_offset_hz: float) -> float:
    """Zentrale Umrechnung: Empfangsfrequenz → SDR-Hardwarefrequenz."""
    return float(receive_hz) + float(hardware_offset_hz or 0.0)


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

    out: list[SdrDeviceInfo] = []
    for i, ser in enumerate(serials):
        ser_s = str(ser or "").strip() or f"index-{i}"
        out.append(
            SdrDeviceInfo(
                index=i,
                serial=ser_s,
                label=f"RTL-SDR #{i} · SN {ser_s}",
                driver="rtl-sdr",
                vendor_product="RTL2832U",
            )
        )
    return out


def list_hackrf_devices() -> list[SdrDeviceInfo]:
    """Angeschlossene HackRF über SoapySDR auflisten."""
    try:
        import SoapySDR
    except ImportError:
        return []
    out: list[SdrDeviceInfo] = []
    try:
        results = SoapySDR.Device.enumerate({"driver": "hackrf"})
    except Exception:
        return []
    for i, raw in enumerate(results):
        args = dict(raw)
        serial = str(args.get("serial") or "").strip()
        label = str(args.get("label") or f"HackRF One #{i}")
        out.append(
            SdrDeviceInfo(
                index=i,
                serial=serial or f"hackrf-{i}",
                label=label,
                driver="hackrf",
                vendor_product=str(args.get("device") or "HackRF One"),
            )
        )
    return out


def list_sdr_devices() -> list[SdrDeviceInfo]:
    """Alle unterstützten Empfänger (RTL + HackRF)."""
    return list_rtl_devices() + list_hackrf_devices()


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
        kwargs: dict[str, Any] = {}
        serial = (cfg.serial or "").strip()
        if serial:
            kwargs["serial_number"] = serial
            self._label = f"RTL-SDR SN {serial}"
        elif cfg.device_index is not None:
            kwargs["device_index"] = int(cfg.device_index)
            self._label = f"RTL-SDR #{int(cfg.device_index)}"
        else:
            kwargs["device_index"] = 0
            self._label = "RTL-SDR #0"

        self._sdr = RtlSdr(**kwargs)
        self._sdr.sample_rate = float(cfg.sample_rate_hz)
        hw = hardware_freq_hz(cfg.center_freq_hz, cfg.hardware_offset_hz)
        self._sdr.center_freq = hw
        self._sdr.gain = float(cfg.gain_db)
        try:
            self._sdr.freq_correction = int(cfg.ppm)
        except Exception:
            pass

        try:
            serials = list(RtlSdr.get_device_serial_addresses() or [])
            idx = int(kwargs.get("device_index", 0))
            if 0 <= idx < len(serials) and not serial:
                self._label = f"RTL-SDR #{idx} · SN {serials[idx]}"
        except Exception:
            pass

    def close(self) -> None:
        if self._sdr is not None:
            try:
                self._sdr.close()
            except Exception:
                pass
            self._sdr = None

    def start_samples_async(
        self, on_iq: Callable[[np.ndarray], None], num_samples: int
    ) -> None:
        from iq_channel import bytes_to_iq

        if self._sdr is None:
            raise RuntimeError("SDR nicht geöffnet")
        num_bytes = max(512, int(num_samples) * 2)

        def on_bytes(values, _ctx) -> None:
            on_iq(bytes_to_iq(bytes(values)))

        self._sdr.read_bytes_async(on_bytes, num_bytes=num_bytes)

    def cancel_async(self) -> None:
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


class HackrfSource(SdrSource):
    """HackRF One über SoapySDR (CF32)."""

    def __init__(self) -> None:
        self._dev = None
        self._stream = None
        self._cfg: Optional[SdrOpenConfig] = None
        self._receive_center = 0.0
        self._label = "HackRF"
        self._rate = 0.0
        self._hw_center = 0.0
        self._stop = threading.Event()

    @property
    def driver_name(self) -> str:
        return "hackrf"

    @property
    def device_label(self) -> str:
        return self._label

    def open(self, cfg: SdrOpenConfig) -> None:
        import SoapySDR
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX

        self._cfg = cfg
        self._receive_center = float(cfg.center_freq_hz)
        self._stop.clear()

        args: dict[str, str] = {"driver": "hackrf"}
        serial = (cfg.serial or "").strip()
        if serial and not serial.startswith("hackrf-"):
            args["serial"] = serial
        elif cfg.device_index is not None:
            # Soapy: Geräte per Index aus Enumerate wählen
            results = list(SoapySDR.Device.enumerate({"driver": "hackrf"}))
            idx = int(cfg.device_index)
            if 0 <= idx < len(results):
                args = dict(results[idx])

        self._dev = SoapySDR.Device(args)
        rate = float(cfg.sample_rate_hz)
        # HackRF mag bestimmte Raten; 2–20e6 typisch
        if rate < 2e6:
            rate = 2e6
        if rate > 20e6:
            rate = 20e6
        self._dev.setSampleRate(SOAPY_SDR_RX, 0, rate)
        self._rate = float(self._dev.getSampleRate(SOAPY_SDR_RX, 0))

        hw = hardware_freq_hz(cfg.center_freq_hz, cfg.hardware_offset_hz)
        self._dev.setFrequency(SOAPY_SDR_RX, 0, hw)
        self._hw_center = float(self._dev.getFrequency(SOAPY_SDR_RX, 0))

        # Gains
        try:
            self._dev.setGain(SOAPY_SDR_RX, 0, "LNA", int(cfg.lna_gain))
        except Exception:
            pass
        try:
            self._dev.setGain(SOAPY_SDR_RX, 0, "VGA", int(cfg.vga_gain))
        except Exception:
            pass
        try:
            self._dev.setGain(SOAPY_SDR_RX, 0, "AMP", 14 if cfg.amp_enable else 0)
        except Exception:
            try:
                if hasattr(self._dev, "setGainMode"):
                    pass
                self._dev.writeSetting("bias_tx", "true" if cfg.amp_enable else "false")
            except Exception:
                pass
        # Fallback Gesamtgain
        try:
            if float(cfg.gain_db) > 0:
                self._dev.setGain(SOAPY_SDR_RX, 0, float(cfg.gain_db))
        except Exception:
            pass

        ser = ""
        try:
            ser = str(self._dev.getHardwareInfo().get("serial") or serial or "")
        except Exception:
            ser = serial
        self._label = f"HackRF One" + (f" · SN {ser}" if ser else "")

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
            raise RuntimeError("HackRF nicht geöffnet")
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
                raise RuntimeError(f"HackRF readStream Fehler: {sr.ret}")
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


def normalize_driver(driver: str) -> str:
    d = str(driver or "rtl-sdr").lower().strip()
    if d in ("rtl-sdr", "rtlsdr", "rtl", "dx-patrol", "dxpatrol"):
        return "rtl-sdr"
    if d in ("hackrf", "hackrfone", "hackrf-one"):
        return "hackrf"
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
        gain_db=float(sdr_section.get("gain_db", 40.2)),
        ppm=int(sdr_section.get("ppm") or 0),
        lna_gain=int(sdr_section.get("lna_gain", 24)),
        vga_gain=int(sdr_section.get("vga_gain", 20)),
        amp_enable=bool(sdr_section.get("amp_enable", False)),
        driver=driver,
    )
    if driver == "rtl-sdr":
        src: SdrSource = RtlSdrSource()
    elif driver == "hackrf":
        src = HackrfSource()
    else:
        raise ValueError(f"Unbekannter SDR-Treiber: {driver}")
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
    if d == "rtl-sdr" and (hw < 24e6 or hw > 1766e6):
        warnings.append(
            f"Hardwarefrequenz {hw/1e6:.3f} MHz außerhalb RTL-SDR-Bereich (24–1766 MHz)"
        )
    if d == "hackrf" and (hw < 1e6 or hw > 6e9):
        warnings.append(
            f"Hardwarefrequenz {hw/1e6:.3f} MHz außerhalb HackRF-Bereich (1–6000 MHz)"
        )
    return warnings
