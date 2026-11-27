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


DEFAULT_INPUT_SHIFT_HZ = -600_000
# RTL-SDR: gültig sind 225001–300000 und 900001–3200000 S/s
AUTO_SAMPLE_RATES = (256_000, 1_024_000, 2_048_000)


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
        )


@dataclass
class AppConfig:
    raw: dict
    path: Path
    sdr: dict
    audio: dict
    paths: dict
    defaults: dict
    relays: list[RelayChannel] = field(default_factory=list)

    @property
    def enabled_relays(self) -> list[RelayChannel]:
        return [r for r in self.relays if r.enabled]

    @property
    def channels(self) -> list[RelayChannel]:
        """Alle Empfangskanäle: Ausgaben + ggf. Eingaben der aktiven Relais."""
        out: list[RelayChannel] = []
        for r in self.enabled_relays:
            out.append(r)
            if r.input_enabled:
                out.append(r.input_channel())
        return out

    def _span_hz(self) -> float:
        freqs = [c.frequency_hz for c in self.channels]
        return (max(freqs) - min(freqs)) if freqs else 0.0

    @property
    def sample_rate_hz(self) -> float:
        """Fest aus Config oder 'auto': kleinste Rate, die alle Kanäle abdeckt."""
        val = self.sdr.get("sample_rate_hz", "auto")
        if str(val).lower() != "auto":
            return float(val)
        # Kanal ±6,25 kHz muss in ±0,4·fs um die Mitte passen
        need = self._span_hz() / 2.0 + 6_250.0
        for rate in AUTO_SAMPLE_RATES:
            if need <= 0.4 * rate:
                return float(rate)
        return float(AUTO_SAMPLE_RATES[-1])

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
        return expand_path(self.paths.get("recordings", "~/websdr/recordings"))

    def center_freq_hz(self) -> float:
        """Mittenfrequenz: manuell oder Mitte zwischen niedrigstem und höchstem Kanal."""
        mode = str(self.sdr.get("center_freq_mode", "auto")).lower()
        manual = self.sdr.get("center_freq_hz")
        channels = self.channels
        if mode == "manual" and manual:
            return float(manual)
        if not channels:
            raise ValueError("Keine aktivierten Relais in der Config")
        freqs = [c.frequency_hz for c in channels]
        return float((min(freqs) + max(freqs)) / 2.0)

    def validate_bandwidth(self) -> list[str]:
        """Prüft, ob alle Kanäle in der nutzbaren SDR-Bandbreite liegen."""
        warnings: list[str] = []
        center = self.center_freq_hz()
        # nutzbar grob ±0.4 * sample_rate (Filter-/Aliasing-Reserve)
        half = 0.4 * self.sample_rate_hz
        for r in self.channels:
            off = abs(r.frequency_hz - center)
            if off > half:
                warnings.append(
                    f"{r.id}: Offset {off/1e3:.1f} kHz liegt außerhalb "
                    f"der Bandbreite (±{half/1e3:.0f} kHz bei "
                    f"{self.sample_rate_hz/1e3:.0f} kS/s)"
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
            )
        )

    return AppConfig(
        raw=raw,
        path=path,
        sdr=raw.get("sdr", {}),
        audio=raw.get("audio", {}),
        paths=raw.get("paths", {}),
        defaults=defaults,
        relays=relays,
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
    tmp.write_text(
        json.dumps(cfg.raw, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path
