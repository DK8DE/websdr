#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pro-Kern-CPU-Auslastung aus /proc/stat mit kurzer Historie fürs Dashboard.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Optional

_LOCK = threading.Lock()
_PREV: Optional[list[tuple[int, int]]] = None  # (idle, total) je Kern
_HISTORY: list[dict[str, Any]] = []  # {t, cores: [pct,...], temp: float|None}
_MAX_POINTS = 90  # @2s ≈ 3 min
_INTERVAL_S = 2.0
_STARTED = False


def _read_temp_c() -> Optional[float]:
    """SoC-Temperatur °C (0–100-Skala wie CPU-%)."""
    try:
        milli = int(open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="ascii").read().strip())
        return round(milli / 1000.0, 1)
    except (OSError, ValueError):
        return None


def _read_core_times() -> list[tuple[int, int]]:
    """[(idle, total), ...] für cpu0..cpuN."""
    out: list[tuple[int, int]] = []
    try:
        text = open("/proc/stat", "r", encoding="ascii").read()
    except OSError:
        return out
    for line in text.splitlines():
        if not line.startswith("cpu") or line.startswith("cpu "):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            nums = [int(x) for x in parts[1:8]]
        except ValueError:
            continue
        # user nice system idle iowait irq softirq
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        out.append((idle, total))
    return out


def _tick() -> None:
    global _PREV
    cur = _read_core_times()
    if not cur:
        return
    with _LOCK:
        prev = _PREV
        _PREV = cur
        if not prev or len(prev) != len(cur):
            return
        cores: list[float] = []
        for (pi, pt), (ci, ct) in zip(prev, cur):
            d_total = ct - pt
            d_idle = ci - pi
            if d_total <= 0:
                cores.append(0.0)
            else:
                busy = max(0.0, min(100.0, (1.0 - (d_idle / d_total)) * 100.0))
                cores.append(round(busy, 1))
        _HISTORY.append({"t": time.time(), "cores": cores, "temp": _read_temp_c()})
        if len(_HISTORY) > _MAX_POINTS:
            del _HISTORY[: len(_HISTORY) - _MAX_POINTS]


def _loop() -> None:
    # Baseline + kurze 2. Messung → sofort ein erster %-Punkt
    _tick()
    time.sleep(0.2)
    try:
        _tick()
    except Exception:
        pass
    while True:
        time.sleep(_INTERVAL_S)
        try:
            _tick()
        except Exception:
            pass


def ensure_started() -> None:
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    threading.Thread(target=_loop, name="cpu-monitor", daemon=True).start()


def snapshot() -> dict[str, Any]:
    """Aktuelle Kern-% und Historie fürs Diagramm."""
    ensure_started()
    # Beim allerersten Aufruf kurz auf den Warmup-Punkt warten
    deadline = time.time() + 0.6
    while time.time() < deadline:
        with _LOCK:
            if _HISTORY:
                break
        time.sleep(0.05)
    with _LOCK:
        hist = list(_HISTORY)
    n = 0
    try:
        n = max(1, int(os.cpu_count() or 1))
    except (TypeError, ValueError):
        n = 1
    now = hist[-1]["cores"] if hist else [0.0] * n
    # auf cpu_count pad/trim
    if len(now) < n:
        now = list(now) + [0.0] * (n - len(now))
    elif len(now) > n:
        now = now[:n]
    series = []
    times = []
    temps: list[Optional[float]] = []
    for row in hist:
        times.append(round(float(row["t"]), 1))
        c = list(row.get("cores") or [])
        if len(c) < n:
            c = c + [0.0] * (n - len(c))
        series.append(c[:n])
        tv = row.get("temp")
        try:
            temps.append(float(tv) if tv is not None else None)
        except (TypeError, ValueError):
            temps.append(None)
    return {
        "cpu_cores": now,
        "cpu_history": {"t": times, "cores": series, "temp": temps},
    }
