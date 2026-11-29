#!/bin/bash
HOME_DIR="$HOME/aufzeichnen"
echo "=== local branding.json ==="
cat "$HOME_DIR/site/branding.json"
echo
echo "=== regenerate branding ==="
cd "$HOME_DIR/bin" && ../venv/bin/python - <<'PY'
from pathlib import Path
from config_loader import load_config
from player_sources import get_player_cfg
from player_branding import branding_from_player, write_branding_json
cfg = load_config(Path.home() / "aufzeichnen" / "config.json")
pl = get_player_cfg(cfg.raw)
print("player access_password_enabled", pl.get("access_password_enabled"))
print("hash set", bool(pl.get("access_password_hash")))
data = branding_from_player(pl, cfg.raw)
print("branding would write access_password_enabled", data.get("access_password_enabled"))
print("keys", sorted(data.keys()))
path = write_branding_json(pl, cfg.raw)
print("wrote", path)
print(path.read_text())
# also ensure player-auth.php and data htaccess
from player_access import write_player_auth_php, ensure_media_htaccess
print("auth php", write_player_auth_php(pl))
try:
    print("htaccess", ensure_media_htaccess(True))
except Exception as e:
    print("htaccess err", e)
PY
echo "=== queue site resync ==="
cd "$HOME_DIR/bin" && ../venv/bin/python - <<'PY'
from ftp_upload import queue_site_resync
print(queue_site_resync(full=True, reason="branding access_password_enabled"))
PY
