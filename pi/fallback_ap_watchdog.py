#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Timer-Hook: Fallback-AP je nach Config und Uplink-Kriterien up/down."""

from __future__ import annotations

import json
import sys
from pathlib import Path

BIN = Path(__file__).resolve().parent
sys.path.insert(0, str(BIN))

from runtime_home import HOME  # noqa: E402
from network_nm import sync_fallback_ap_from_config  # noqa: E402


def _load_raw() -> dict:
    path = HOME / "config.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def main() -> int:
    ok, msg = sync_fallback_ap_from_config(_load_raw())
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
