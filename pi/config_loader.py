#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Laden und Auswerten der globalen config.json.

Die Anzahl der Relais ist nicht fest – alle enabled-Einträge werden Kanäle.
center_freq_mode=auto berechnet die Mittenfrequenz aus den aktivierten QRG.
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional


@lru_cache(maxsize=256)
def _expand_path_cached(p: str, cwd: str) -> Path:
    return Path(os.path.expanduser(p)).resolve()


def expand_path(p: str) -> Path:
    # resolve() = realpath-Syscalls; wird in Upload-Schleifen tausendfach gerufen
    return _expand_path_cached(str(p), os.getcwd())


def _deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


_MOD_ALIASES = {
    "fm": "nfm",
    "nbfm": "nfm",
    "narrow": "nfm",
    "wide": "wfm",
    "wbfm": "wfm",
    "fm-wide": "wfm",
}
_MOD_OK = frozenset({"nfm", "wfm", "usb", "lsb"})


def _norm_mod(value: Any) -> str:
    m = str(value or "nfm").strip().lower()
    m = _MOD_ALIASES.get(m, m)
    return m if m in _MOD_OK else "nfm"


DEFAULT_INPUT_SHIFT_HZ = -600_000
# RTL-SDR: gültig sind 225001–300000 und 900001–3200000 S/s
AUTO_SAMPLE_RATES = (256_000, 1_024_000, 2_048_000)
# HackRF / Lime / bladeRF / Airspy (breitere Frontends)
# HackRF One: Hardware-Minimum 2 MS/s – 2,048 MS/s ist FFT-freundlich (decim=128 @ 16 kHz)
SOAPY_WIDE_AUTO_SAMPLE_RATES = (2_048_000, 2_500_000, 4_096_000, 8_000_000, 10_000_000)
AIRSPYHF_AUTO_SAMPLE_RATES = (192_000, 256_000, 384_000, 768_000, 912_000)
HACKRF_AUTO_SAMPLE_RATES = SOAPY_WIDE_AUTO_SAMPLE_RATES


@dataclass
class RelayChannel:
    """Ein konfigurierter Empfangskanal (Relais-Ausgabe oder -Eingabe)."""

    id: str
    name: str
    frequency_hz: float
    enabled: bool
    record: bool
    squelch: dict
    filter: dict
    volume: float
    comment: str = ""
    # Eingabe (Shift) zusätzlich als eigenen Kanal mitschneiden
    input_enabled: bool = False
    input_shift_hz: float = DEFAULT_INPUT_SHIFT_HZ
    kind: str = "output"
    parent_id: str = ""
    # Empfänger-ID aus receivers[] (leer = Default/erster)
    receiver: str = ""
    # nfm | wfm | usb | lsb
    modulation: str = "nfm"
    # RF-Kanalbreite (0 = Default je Modulation)
    bandwidth_hz: float = 0.0
    # Batch-Transkript Ausgabe (Default an) / Eingabe (Default aus)
    transcript: bool = True
    transcript_input: bool = False

    def input_channel(self) -> "RelayChannel":
        """Eingabe-Kanal: gleiche Behandlung wie die Ausgabe, nur andere QRG."""
        return RelayChannel(
            id=f"{self.id}-in",
            name=f"{self.name} Eingabe",
            frequency_hz=self.frequency_hz + self.input_shift_hz,
            enabled=self.enabled,
            record=self.record,
            squelch=deepcopy(self.squelch),
            filter=deepcopy(self.filter),
            volume=self.volume,
            kind="input",
            parent_id=self.id,
            receiver=self.receiver,
            modulation=self.modulation,
            bandwidth_hz=self.bandwidth_hz,
            transcript=self.transcript_input,
            transcript_input=False,
        )


def _normalize_receivers(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """
    receivers[] aus Config.

    Explizit leere Liste [] = kein Empfänger (Frischinstallation).
    Fehlt der Schlüssel → Legacy-sdr als ein Empfänger.
    """
    if "receivers" in raw and isinstance(raw.get("receivers"), list):
        out: list[dict[str, Any]] = []
        for i, r in enumerate(raw["receivers"]):
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or f"rx{i + 1}").strip() or f"rx{i + 1}"
            entry = deepcopy(r)
            entry["id"] = rid
            entry.setdefault("enabled", True)
            entry.setdefault("name", "")
            entry.setdefault("driver", "rtl-sdr")
            entry.setdefault("device_index", i)
            entry.setdefault("usb_path", "")
            out.append(entry)
        return out
    sdr = deepcopy(raw.get("sdr") or {})
    sdr.setdefault("id", "main")
    sdr.setdefault("enabled", True)
    sdr.setdefault("driver", "rtl-sdr")
    sdr.setdefault("device_index", 0)
    return [sdr]


@dataclass
class AppConfig:
    raw: dict
    path: Path
    sdr: dict
    audio: dict
    paths: dict
    defaults: dict
    relays: list[RelayChannel] = field(default_factory=list)
    receivers: list[dict] = field(default_factory=list)

    @property
    def enabled_relays(self) -> list[RelayChannel]:
        return [r for r in self.relays if r.enabled]

    @property
    def enabled_receivers(self) -> list[dict]:
        return [r for r in self.receivers if r.get("enabled", True)]

    @property
    def default_receiver_id(self) -> str:
        ers = self.enabled_receivers
        if ers:
            return str(ers[0].get("id") or "main")
        if self.receivers:
            return str(self.receivers[0].get("id") or "main")
        return "main"

    def receiver_by_id(self, rid: str) -> Optional[dict]:
        rid = (rid or "").strip()
        for r in self.receivers:
            if str(r.get("id")) == rid:
                return r
        return None

    def resolve_receiver_id(self, channel: RelayChannel) -> str:
        rid = (channel.receiver or "").strip()
        if rid and self.receiver_by_id(rid):
            return rid
        return self.default_receiver_id

    def channels_for_receiver(self, receiver_id: str) -> list[RelayChannel]:
        return [c for c in self.channels if self.resolve_receiver_id(c) == receiver_id]

    @property
    def channels(self) -> list[RelayChannel]:
        """Alle Empfangskanäle: Ausgaben + ggf. Eingaben der aktiven Relais."""
        out: list[RelayChannel] = []
        for r in self.enabled_relays:
            out.append(r)
            if r.input_enabled:
                out.append(r.input_channel())
        return out

    def _span_hz(self, channels: Optional[list[RelayChannel]] = None) -> float:
        chs = channels if channels is not None else self.channels
        freqs = [c.frequency_hz for c in chs]
        return (max(freqs) - min(freqs)) if freqs else 0.0

    def sample_rate_for(self, rx: dict, channels: Optional[list[RelayChannel]] = None) -> float:
        """Sample-Rate für einen Empfänger (auto abhängig vom Treiber)."""
        val = rx.get("sample_rate_hz", "auto")
        if str(val).lower() != "auto":
            return float(val)
        from sdr_device import normalize_driver

        driver = normalize_driver(str(rx.get("driver") or "rtl-sdr"))
        if driver == "rtl-sdr":
            rates = AUTO_SAMPLE_RATES
        elif driver == "airspyhf":
            rates = AIRSPYHF_AUTO_SAMPLE_RATES
        else:
            rates = SOAPY_WIDE_AUTO_SAMPLE_RATES
        need = self._span_hz(channels) / 2.0 + 6_250.0
        for rate in rates:
            if need <= 0.4 * rate:
                return float(rate)
        return float(rates[-1])

    @property
    def sample_rate_hz(self) -> float:
        """Legacy: Rate des Default-Empfängers."""
        rid = self.default_receiver_id
        rx = self.receiver_by_id(rid) or self.sdr
        return self.sample_rate_for(rx, self.channels_for_receiver(rid))

    @property
    def audio_rate_hz(self) -> float:
        return float(self.audio["sample_rate_hz"])

    @property
    def ppm(self) -> int:
        return int(self.sdr.get("ppm", 0))

    @property
    def gain_db(self) -> float:
        return float(self.sdr.get("gain_db", 40.2))

    @property
    def recordings_dir(self) -> Path:
        return expand_path(self.paths.get("recordings", "/mnt/websdr-ram"))

    def center_freq_for(self, rx: dict, channels: Optional[list[RelayChannel]] = None) -> float:
        mode = str(rx.get("center_freq_mode", "auto")).lower()
        manual = rx.get("center_freq_hz")
        chs = channels if channels is not None else self.channels
        if mode == "manual" and manual:
            return float(manual)
        if not chs:
            raise ValueError("Keine Kanäle für Mittenfrequenz")
        freqs = [c.frequency_hz for c in chs]
        return float((min(freqs) + max(freqs)) / 2.0)

    def center_freq_hz(self) -> float:
        """Legacy: Mitte des Default-Empfängers."""
        rid = self.default_receiver_id
        rx = self.receiver_by_id(rid) or self.sdr
        return self.center_freq_for(rx, self.channels_for_receiver(rid))

    def validate_bandwidth(self) -> list[str]:
        """Prüft je Empfänger, ob seine Kanäle in der Bandbreite liegen."""
        warnings: list[str] = []
        for rx in self.enabled_receivers:
            rid = str(rx.get("id") or "")
            chs = self.channels_for_receiver(rid)
            if not chs:
                continue
            try:
                center = self.center_freq_for(rx, chs)
                rate = self.sample_rate_for(rx, chs)
            except ValueError as exc:
                warnings.append(f"{rid}: {exc}")
                continue
            half = 0.4 * rate
            for r in chs:
                off = abs(r.frequency_hz - center)
                if off > half:
                    warnings.append(
                        f"{r.id}@{rid}: Offset {off/1e3:.1f} kHz außerhalb "
                        f"±{half/1e3:.0f} kHz bei {rate/1e3:.0f} kS/s"
                    )
        return warnings


def default_config_paths() -> list[Path]:
    # Alle Dienste müssen dieselbe Datei lesen: die vom Web-Konfig geschriebene
    # ~/websdr/config.json (oder ~/aufzeichnen/…) geht vor einer Kopie neben den Skripten.
    paths = []
    for key in ("WEBSDR_CONFIG", "AUFZEICHNEN_CONFIG"):
        env = os.environ.get(key)
        if env:
            paths.append(expand_path(env))
    paths += [
        expand_path("~/websdr/config.json"),
        expand_path("~/aufzeichnen/config.json"),
        Path(__file__).resolve().parent / "config.json",
    ]
    return paths


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Config laden; path=None → erste gefundene Standarddatei."""
    if path is None:
        for candidate in default_config_paths():
            if candidate.is_file():
                path = candidate
                break
        if path is None:
            raise FileNotFoundError(
                "Keine config.json gefunden. Erwartet z.B. ~/websdr/config.json"
            )
    path = Path(path)
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    defaults = raw.get("defaults", {})
    relays_raw = raw.get("relays", [])
    relays: list[RelayChannel] = []
    for entry in relays_raw:
        sq = _deep_merge(defaults.get("squelch", {}), entry.get("squelch") or {})
        filt = _deep_merge(defaults.get("filter", {}), entry.get("filter") or {})
        inp = entry.get("input") or {}
        relays.append(
            RelayChannel(
                id=str(entry["id"]),
                name=str(entry.get("name", entry["id"])),
                frequency_hz=float(entry["frequency_hz"]),
                enabled=bool(entry.get("enabled", True)),
                record=bool(entry.get("record", defaults.get("record", True))),
                squelch=sq,
                filter=filt,
                volume=float(entry.get("volume", defaults.get("volume", 8.0))),
                comment=str(entry.get("comment", "")),
                input_enabled=bool(inp.get("enabled", False)),
                input_shift_hz=float(inp.get("shift_hz", DEFAULT_INPUT_SHIFT_HZ)),
                receiver=str(entry.get("receiver") or "").strip(),
                modulation=_norm_mod(entry.get("modulation")),
                bandwidth_hz=float(entry.get("bandwidth_hz") or 0),
                transcript=bool(entry.get("transcript", True)),
                transcript_input=bool(entry.get("transcript_input", False)),
            )
        )

    receivers = _normalize_receivers(raw)
    # Legacy-Feld sdr = erster Empfänger (Dashboard / alte Pfade)
    sdr = deepcopy(receivers[0]) if receivers else dict(raw.get("sdr") or {})

    return AppConfig(
        raw=raw,
        path=path,
        sdr=sdr,
        audio=raw.get("audio", {}),
        paths=raw.get("paths", {}),
        defaults=defaults,
        relays=relays,
        receivers=receivers,
    )


def save_config(cfg: AppConfig, path: Optional[Path] = None) -> Path:
    """Roh-JSON speichern. Vorher rotierendes Backup (nie Relais/Config still verlieren)."""
    from datetime import datetime, timezone
    import shutil

    path = Path(path or cfg.path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.is_file():
        bak_dir = path.parent / "config_backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        try:
            shutil.copy2(path, bak_dir / f"config-{stamp}.json")
            # nur die neuesten 30 behalten
            old = sorted(bak_dir.glob("config-*.json"), key=lambda p: p.name)
            for obsolete in old[:-30]:
                try:
                    obsolete.unlink()
                except OSError:
                    pass
        except OSError:
            pass

        # Schutz: Relais-Liste darf nicht schrumpfen, außer explizit erlaubt
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
            old_ids = {
                str(r.get("id"))
                for r in (prev.get("relays") or [])
                if isinstance(r, dict) and r.get("id")
            }
            new_ids = {
                str(r.get("id"))
                for r in (cfg.raw.get("relays") or [])
                if isinstance(r, dict) and r.get("id")
            }
            missing = old_ids - new_ids
            if missing and not cfg.raw.get("_allow_relay_delete"):
                # fehlende Relais aus Backup wieder anhängen
                keep = list(cfg.raw.get("relays") or [])
                have = {str(r.get("id")) for r in keep}
                for r in prev.get("relays") or []:
                    rid = str((r or {}).get("id") or "")
                    if rid in missing and rid not in have:
                        keep.append(r)
                        have.add(rid)
                cfg.raw["relays"] = keep
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    cfg.raw.pop("_allow_relay_delete", None)
    tmp = path.with_suffix(".json.tmp")
    text = json.dumps(cfg.raw, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    # Verlauf in der Datenbank (Teil jedes Snapshots); Fehler dürfen das Speichern nie stören
    try:
        import db

        db.config_history_add(text, "save")
    except Exception:  # noqa: BLE001
        pass
    return path
