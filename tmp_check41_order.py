#!/usr/bin/env python3
import json
from pathlib import Path
import sys
sys.path[:0] = [str(Path.home() / "websdr/bin"), str(Path.home() / "websdr")]
from config_loader import load_config
cfg = load_config()
print("raw", [r.get("id") for r in (cfg.raw.get("relays") or [])])
print("channels", [c.id for c in cfg.channels])
