#!/bin/bash
set -e
HOME_DIR="$HOME/aufzeichnen"
# calendar_open in config aus
cd "$HOME_DIR/bin" && ../venv/bin/python - <<'PY'
import json
from pathlib import Path
from config_loader import load_config
from player_sources import get_player_cfg
from player_branding import write_branding_json
from player_embeds import sync_embed_pages
from ftp_upload import queue_site_resync

cfg_path = Path.home() / "aufzeichnen" / "config.json"
raw = json.loads(cfg_path.read_text(encoding="utf-8"))
pl = raw.setdefault("player", {})
pl["calendar_open"] = False
cfg_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
cfg = load_config(cfg_path)
player = get_player_cfg(cfg.raw)
print("calendar_open", player.get("calendar_open"))
write_branding_json(player, cfg.raw)
sync_embed_pages(cfg.raw, cfg)
queue_site_resync(full=True, reason="calendar closed + jump live button")
print("branding", (Path.home()/"aufzeichnen/site/branding.json").read_text(encoding="utf-8")[:400])
PY
