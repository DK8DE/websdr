#!/bin/bash
# Einmalig: Update-Apply in aufzeichnen-sudoers + VERSION + Env
set -euo pipefail
USER_NAME="${SUDO_USER:-dk8de}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
APP_HOME="$HOME_DIR/aufzeichnen"
APPLY="$APP_HOME/bin/websdr_update_apply.sh"

if [[ ! -f "$APPLY" ]]; then
  echo "Apply fehlt: $APPLY"
  exit 1
fi

TMP="$(mktemp)"
sudo cat /etc/sudoers.d/aufzeichnen > "$TMP"
if ! grep -q 'websdr_update_apply.sh' "$TMP"; then
  # POWER-Alias-Zeile behalten, UPDATE ergänzen und ALL-Zeile erweitern
  python3 - "$TMP" "$APPLY" <<'PY'
import sys
path, apply = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
if "AUFZEICHNEN_UPDATE" not in text:
    block = (
        "\nCmnd_Alias AUFZEICHNEN_UPDATE = \\\n"
        f"  /bin/bash {apply}\n"
    )
    text = text.replace(
        "Cmnd_Alias AUFZEICHNEN_POWER",
        block + "Cmnd_Alias AUFZEICHNEN_POWER",
    )
    text = text.replace(
        "NOPASSWD: AUFZEICHNEN_CTL, AUFZEICHNEN_MOUNT, AUFZEICHNEN_USB, AUFZEICHNEN_NM, AUFZEICHNEN_TIME, AUFZEICHNEN_POWER",
        "NOPASSWD: AUFZEICHNEN_CTL, AUFZEICHNEN_MOUNT, AUFZEICHNEN_USB, AUFZEICHNEN_NM, AUFZEICHNEN_TIME, AUFZEICHNEN_POWER, AUFZEICHNEN_UPDATE",
    )
    open(path, "w", encoding="utf-8").write(text)
print("sudoers patched")
PY
  sudo install -m 440 "$TMP" /etc/sudoers.d/aufzeichnen
  sudo visudo -cf /etc/sudoers.d/aufzeichnen
fi
rm -f "$TMP"

# VERSION für Check: vor Release bewusst 1.0.0 lassen wenn noch nicht gesetzt
if [[ ! -f "$APP_HOME/VERSION" ]]; then
  echo "1.0.0" | sudo -u "$USER_NAME" tee "$APP_HOME/VERSION" >/dev/null
fi

# Env für Web-Dienst
ENVF=/etc/websdr.env
if [[ ! -f "$ENVF" ]]; then
  umask 077
  printf 'WEBSDR_GITHUB_REPO=DK8DE/websdr\n' | sudo tee "$ENVF" >/dev/null
  sudo chmod 600 "$ENVF"
else
  if ! grep -q '^WEBSDR_GITHUB_REPO=.\+' "$ENVF"; then
    echo 'WEBSDR_GITHUB_REPO=DK8DE/websdr' | sudo tee -a "$ENVF" >/dev/null
  fi
fi

# Unit EnvironmentFile nachziehen falls fehlend
UNIT=/etc/systemd/system/aufzeichnen-web.service
if [[ -f "$UNIT" ]] && ! grep -q 'EnvironmentFile=-/etc/websdr.env' "$UNIT"; then
  sudo sed -i '/^\[Service\]/a EnvironmentFile=-/etc/websdr.env' "$UNIT"
  sudo systemctl daemon-reload
fi

chmod +x "$APPLY"
echo "Pi update helpers OK"
