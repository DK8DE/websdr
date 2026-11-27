#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Thread-sicherer TTL-Cache für teure Statusabfragen (Subprozesse, Platten-Scans).

Gleichzeitige Aufrufe desselben Schlüssels warten auf eine Berechnung statt
sie parallel zu wiederholen – wichtig bei mehreren offenen Browser-Tabs.

Mit stale > 0 wird ein abgelaufener Wert noch bis ttl+stale sofort geliefert
und im Hintergrund erneuert (stale-while-revalidate) – die Web-UI wartet dann
nicht auf systemctl/timedatectl/Platten-Scans.
"""

from __future__ import annotations

import functools
import threading
import time
from typing import Any, Callable, Hashable, TypeVar

T = TypeVar("T")


class TtlCache:
    def __init__(self, seconds: float, stale: float = 0.0, max_entries: int = 64) -> None:
        self.seconds = float(seconds)
        self.stale = float(stale)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._store: dict[Hashable, tuple[float, Any]] = {}
        self._refreshing: set[Hashable] = set()
        # Pro Schlüssel eigener Compute-Lock: heavy-Refresh blockiert light nicht.
        self._key_locks: dict[Hashable, threading.Lock] = {}

    def _key_lock(self, key: Hashable) -> threading.Lock:
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def _put(self, key: Hashable, val: Any) -> None:
        with self._lock:
            if key not in self._store and len(self._store) >= self.max_entries:
                self._store.clear()
                self._key_locks.clear()
            self._store[key] = (time.monotonic(), val)

    def _refresh_bg(self, key: Hashable, compute: Callable[[], Any]) -> None:
        with self._lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)
        lock = self._key_lock(key)

        def run() -> None:
            try:
                with lock:
                    self._put(key, compute())
            except Exception:
                pass
            finally:
                with self._lock:
                    self._refreshing.discard(key)

        threading.Thread(target=run, name="ttl-cache-refresh", daemon=True).start()

    def get(self, key: Hashable, compute: Callable[[], T], seconds: float | None = None) -> T:
        ttl = self.seconds if seconds is None else float(seconds)
        with self._lock:
            hit = self._store.get(key)
        if hit is not None:
            age = time.monotonic() - hit[0]
            if age < ttl:
                return hit[1]
            if age < ttl + self.stale:
                self._refresh_bg(key, compute)
                return hit[1]
        lock = self._key_lock(key)
        with lock:
            with self._lock:
                hit = self._store.get(key)
            if hit is not None and time.monotonic() - hit[0] < ttl:
                return hit[1]
            # Abgelaufen, aber noch im Stale-Fenster → lieber sofort liefern
            if hit is not None and time.monotonic() - hit[0] < ttl + self.stale:
                self._refresh_bg(key, compute)
                return hit[1]
            val = compute()
            self._put(key, val)
            return val

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._key_locks.clear()


def ttl_cache(seconds: float, stale: float = 0.0) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator für Funktionen mit hashbaren Argumenten."""

    def deco(fn: Callable[..., T]) -> Callable[..., T]:
        cache = TtlCache(seconds, stale)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            key = (args, tuple(sorted(kwargs.items())))
            return cache.get(key, lambda: fn(*args, **kwargs))

        wrapper.cache_clear = cache.clear  # type: ignore[attr-defined]
        return wrapper

    return deco
