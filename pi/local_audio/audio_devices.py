#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ALSA-Ausgabegeräte erkennen und stabile Kennungen bilden."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import Optional


@dataclass
class AlsaDevice:
    card_id: str          # z.B. "Device" oder "Headphones"
    card_num: int
    device: int
    name: str
    stable_id: str        # plughw:CARD=Device,DEV=0

    def as_dict(self) -> dict:
        return {
            "card_id": self.card_id,
            "card_num": self.card_num,
            "device": self.device,
            "name": self.name,
            "stable_id": self.stable_id,
            "plughw": self.stable_id,
        }


_CARD_RE = re.compile(r"^ *(\d+) \[([^\]]+)\]: (.+) - (.+)$")
_APLAY_DEV_RE = re.compile(r"^card (\d+): ([^\[]+)\[([^\]]*)\], device (\d+): ([^\[]*)\[([^\]]*)\]")


def _read_cards_proc() -> dict[int, tuple[str, str]]:
    """card_num -> (alsa_id, long_name)."""
    out: dict[int, tuple[str, str]] = {}
    path = "/proc/asound/cards"
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = _CARD_RE.match(line.rstrip("\n"))
                if not m:
                    continue
                num = int(m.group(1))
                alsa_id = m.group(2).strip()
                long_name = m.group(4).strip() or m.group(3).strip()
                out[num] = (alsa_id, long_name)
    except OSError:
        pass
    return out


def list_output_devices() -> list[AlsaDevice]:
    """Alle verfügbaren Playback-Geräte auflisten."""
    cards = _read_cards_proc()
    devices: list[AlsaDevice] = []
    seen: set[str] = set()

    # Primär: aplay -l
    try:
        proc = subprocess.run(
            ["aplay", "-l"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        text = proc.stdout or ""
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        text = ""

    for line in text.splitlines():
        m = _APLAY_DEV_RE.match(line.strip())
        if not m:
            continue
        card_num = int(m.group(1))
        card_id = m.group(2).strip()
        card_name = m.group(3).strip() or cards.get(card_num, ("", ""))[1]
        dev = int(m.group(4))
        dev_name = (m.group(6) or m.group(5) or "").strip()
        if not card_id and card_num in cards:
            card_id = cards[card_num][0]
        stable = f"plughw:CARD={card_id},DEV={dev}"
        if stable in seen:
            continue
        seen.add(stable)
        label = card_name or card_id
        if dev_name and dev_name not in label:
            label = f"{label} – {dev_name}"
        devices.append(
            AlsaDevice(
                card_id=card_id,
                card_num=card_num,
                device=dev,
                name=label,
                stable_id=stable,
            )
        )

    # Fallback über /proc/asound/cards wenn aplay leer
    if not devices:
        for num, (alsa_id, long_name) in cards.items():
            stable = f"plughw:CARD={alsa_id},DEV=0"
            devices.append(
                AlsaDevice(
                    card_id=alsa_id,
                    card_num=num,
                    device=0,
                    name=long_name or alsa_id,
                    stable_id=stable,
                )
            )
    return devices


def resolve_device(preferred: str) -> Optional[AlsaDevice]:
    """Gespeicherte Kennung auflösen; akzeptiert auch hw:N,M."""
    preferred = (preferred or "").strip()
    devices = list_output_devices()
    if not preferred:
        return devices[0] if devices else None

    # Exakter Match
    for d in devices:
        if d.stable_id == preferred or d.stable_id.replace("plughw:", "hw:") == preferred:
            return d
        if preferred in (f"hw:{d.card_num},{d.device}", f"plughw:{d.card_num},{d.device}"):
            return d

    # CARD=… extrahieren
    m = re.search(r"CARD=([^,]+)", preferred, re.I)
    dev_m = re.search(r"DEV=(\d+)", preferred, re.I)
    if m:
        card = m.group(1).strip()
        dev_n = int(dev_m.group(1)) if dev_m else 0
        for d in devices:
            if d.card_id == card and d.device == dev_n:
                return d
        for d in devices:
            if d.card_id == card:
                return d
    return None


def device_present(preferred: str) -> bool:
    return resolve_device(preferred) is not None
