#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Timer-Hook: unbestätigte Netz-Änderung nach 120 s zurückrollen."""

from __future__ import annotations

import sys
from pathlib import Path

BIN = Path.home() / "websdr" / "bin"
sys.path.insert(0, str(BIN))

from network_nm import rollback_if_unconfirmed  # noqa: E402


def main() -> int:
    ok, msg = rollback_if_unconfirmed()
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
