#!/bin/bash
# WebSDR – Idiotensichere Neuinstallation (Raspberry Pi OS / Debian)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION" 2>/dev/null || echo "0.0.0")"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Bitte mit sudo starten:  sudo ./install/install.sh"
  exit 1
fi

if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  REAL_USER="$SUDO_USER"
else
  REAL_USER="$(logname 2>/dev/null || echo pi)"
fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
WEBSDR_HOME="${REAL_HOME}/websdr"

echo "=========================================="
echo " WebSDR ${VERSION} – Installation"
echo " Benutzer: ${REAL_USER}"
echo " Ziel:     ${WEBSDR_HOME}"
echo "=========================================="

if ! command -v apt-get >/dev/null; then
  echo "Fehler: apt-get nicht gefunden. Nur Debian/Raspberry Pi OS."
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
echo "[1/8] Pakete …"
apt-get update -y
apt-get install -y \
  ffmpeg \
  python3 python3-venv python3-pip \
  libopenblas0 \
  rtl-sdr librtlsdr0 \
  hackrf soapysdr-module-hackrf python3-soapysdr soapysdr-tools \
  soapysdr-module-airspy airspy \
  soapysdr-module-lms7 limesuite-udev \
  soapysdr-module-bladerf \
  lame cifs-utils exfatprogs \
  sqlite3 \
  network-manager hostapd dnsmasq iw rfkill \
  usbutils curl ca-certificates \
  cmake git build-essential pkg-config
# Airspy HF+ / bladeRF-Tools: nur wenn im Distro-Repo (Trixie+ / optional)
apt-get install -y soapysdr-module-airspyhf 2>/dev/null || true
apt-get install -y bladerf 2>/dev/null || true

echo "[1b/8] Touchdisplay/USB-Audio: Pakete, SPI/I2C, Gruppen, udev …"
# fehlertolerant (reine Debian-PCs ohne Pi-Repos); aktiviert auf dem Pi SPI/I2C in config.txt
bash "$ROOT/packaging/setup-display-hw.sh" "$REAL_USER" || true

echo "[2/8] RTL-SDR Kernel-Treiber deaktivieren …"
install -m 644 "$ROOT/packaging/blacklist-rtl-dvb.conf" /etc/modprobe.d/blacklist-rtl-dvb.conf
install -m 644 "$ROOT/packaging/99-websdr-rtl-sdr.rules" /etc/udev/rules.d/99-websdr-rtl-sdr.rules
[[ -f "$ROOT/packaging/53-hackrf.rules" ]] && \
  install -m 644 "$ROOT/packaging/53-hackrf.rules" /etc/udev/rules.d/53-hackrf.rules
udevadm control --reload-rules || true
udevadm trigger || true
for m in dvb_usb_rtl28xxu dvb_usb_v2 rtl2832_sdr rtl2832 rtl2830 r820t dvb_core; do
  modprobe -r "$m" 2>/dev/null || true
done

echo "[3/8] Gruppen & Mounts …"
usermod -aG plugdev,video "$REAL_USER" || true
# (audio/spi/i2c/gpio-Gruppen: siehe packaging/setup-display-hw.sh)
mkdir -p /mnt/websdr-usb /mnt/websdr-nas
chown "${REAL_USER}:${REAL_USER}" /mnt/websdr-usb /mnt/websdr-nas || true
# Swap aus; Ramdisk nur bei ≥3 GiB RAM, sonst SD-Aufnahmen (vor Config/Diensten)
if [[ -x "$ROOT/pi/storage_ram_swap.sh" ]]; then
  bash "$ROOT/pi/storage_ram_swap.sh" "$REAL_USER" "${WEBSDR_HOME}/recordings" \
    || echo "WARNUNG: storage_ram_swap.sh fehlgeschlagen" >&2
elif [[ -f "$ROOT/pi/storage_ram_swap.sh" ]]; then
  bash "$ROOT/pi/storage_ram_swap.sh" "$REAL_USER" "${WEBSDR_HOME}/recordings" \
    || echo "WARNUNG: storage_ram_swap.sh fehlgeschlagen" >&2
fi

echo "[4/8] journald begrenzen …"
mkdir -p /etc/systemd/journald.conf.d
install -m 644 "$ROOT/packaging/journald-websdr.conf" /etc/systemd/journald.conf.d/websdr.conf
systemctl restart systemd-journald || true

echo "[5/8] Dateien nach ${WEBSDR_HOME} …"
# db/ = SQLite-Katalog (Aufnahmen, Zustellstatus), db_backups/ = tägliche Snapshots
mkdir -p "$WEBSDR_HOME"/{bin,site,recordings,logs,index,run,config_backups,db,db_backups}
# Code
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$ROOT/pi/" "$WEBSDR_HOME/bin/"
rsync -a --delete "$ROOT/site/" "$WEBSDR_HOME/site/"
install -m 644 "$ROOT/VERSION" "$WEBSDR_HOME/VERSION"
install -m 644 "$ROOT/requirements.txt" "$WEBSDR_HOME/requirements.txt"
# Config / Creds nur wenn fehlend (Secrets nicht überschreiben)
if [[ ! -f "$WEBSDR_HOME/config.json" && -f "$ROOT/config.example.json" ]]; then
  install -m 644 "$ROOT/config.example.json" "$WEBSDR_HOME/config.json"
fi
# network.fallback_ap Defaults nur ergänzen (bestehende Werte nicht überschreiben)
if [[ -f "$WEBSDR_HOME/config.json" ]]; then
  python3 - "$WEBSDR_HOME/config.json" <<'PY' || true
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
try:
    raw = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
if not isinstance(raw, dict):
    raise SystemExit(0)
net = raw.setdefault("network", {})
if not isinstance(net, dict):
    raw["network"] = {}
    net = raw["network"]
ap = net.setdefault("fallback_ap", {})
if not isinstance(ap, dict):
    net["fallback_ap"] = {}
    ap = net["fallback_ap"]
changed = False
if "enabled" not in ap:
    ap["enabled"] = True
    changed = True
if not str(ap.get("ssid") or "").strip():
    ap["ssid"] = "WebSDR"
    changed = True
if not str(ap.get("password") or "").strip():
    ap["password"] = "hamradio"
    changed = True
if changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: network.fallback_ap Defaults ergänzt (WebSDR / hamradio).")
# transcript-Block nur ergänzen (enabled nicht erzwingen)
tr = raw.setdefault("transcript", {})
if not isinstance(tr, dict):
    raw["transcript"] = {}
    tr = raw["transcript"]
tr_defs = {
    "enabled": False,
    "mode": "local",
    "engine": "whisper_cpp",
    "model": "base",
    "language": "de",
    "min_duration_s": 2.5,
    "threads": 2,
    "dynamic": False,
    "threads_max": 3,
    "dynamic_pending": 8,
    "nice": 15,
    "binary": str(p.parent / "bin" / "whisper-cli.sh"),
    "model_path": str(p.parent / "models" / "ggml-base.bin"),
    "publish": False,
}
tr_changed = False
for k, v in tr_defs.items():
    if k not in tr:
        tr[k] = v
        tr_changed = True
vad = tr.setdefault("vad", {})
if not isinstance(vad, dict):
    tr["vad"] = {
        "enabled": True,
        "prefilter": True,
        "threshold": 0.32,
        "min_speech_ms": 100,
        "min_silence_ms": 400,
        "speech_pad_ms": 400,
        "no_speech_thold": 0.55,
        "suppress_nst": False,
        "model_path": str(p.parent / "models" / "ggml-silero-v6.2.0.bin"),
    }
    tr_changed = True
else:
    for k, v in (
        ("enabled", True),
        ("prefilter", True),
        ("threshold", 0.32),
        ("min_speech_ms", 100),
        ("min_silence_ms", 400),
        ("speech_pad_ms", 400),
        ("no_speech_thold", 0.55),
        ("suppress_nst", False),
        ("sweep_batch", 20),
        ("sorter", True),
        ("sorter_max_duration_s", 90.0),
        ("model_path", str(p.parent / "models" / "ggml-silero-v6.2.0.bin")),
    ):
        if k not in vad:
            vad[k] = v
            tr_changed = True
    # Alte Defaults waren für NFM/Dialekt zu streng
    try:
        _thr = float(vad.get("threshold"))
        if abs(_thr - 0.55) < 1e-9 or abs(_thr - 0.42) < 1e-9:
            vad["threshold"] = 0.32
            tr_changed = True
    except (TypeError, ValueError):
        pass
    try:
        if abs(float(vad.get("min_speech_ms")) - 150.0) < 1e-9:
            vad["min_speech_ms"] = 100.0
            tr_changed = True
    except (TypeError, ValueError):
        pass
    try:
        if abs(float(vad.get("no_speech_thold")) - 0.45) < 1e-9:
            vad["no_speech_thold"] = 0.55
            tr_changed = True
    except (TypeError, ValueError):
        pass
    try:
        _smax = float(vad.get("sorter_max_duration_s") or 0)
    except (TypeError, ValueError):
        _smax = 0.0
    if _smax >= 240.0:
        vad["sorter_max_duration_s"] = 90.0
        tr_changed = True
bf = tr.setdefault("backfill", {})
if not isinstance(bf, dict):
    tr["backfill"] = {"enabled": True, "batch_size": 30, "order": "newest"}
    tr_changed = True
else:
    for k, v in (("enabled", True), ("batch_size", 30), ("order", "newest")):
        if k not in bf:
            bf[k] = v
            tr_changed = True
if "live" not in tr or not isinstance(tr.get("live"), dict):
    tr["live"] = {"enabled": False, "engine": "vosk", "model_path": ""}
    tr_changed = True
if tr_changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: transcript Defaults ergänzt.")
# Telegram/Notify Defaults (telegram_enabled nicht erzwingen)
n = raw.setdefault("notify", {})
if not isinstance(n, dict):
    raw["notify"] = {}
    n = raw["notify"]
n_changed = False
if "telegram_enabled" not in n:
    n["telegram_enabled"] = False
    n_changed = True
ev = n.setdefault("events", {})
if not isinstance(ev, dict):
    n["events"] = {}
    ev = n["events"]
    n_changed = True
for k in ("rx", "services", "restarts", "daily", "storage", "db", "disk", "fill", "temp", "audio", "backup"):
    if k not in ev:
        ev[k] = True
        n_changed = True
if "fan" not in ev:
    ev["fan"] = False
    n_changed = True
for k, v in (
    ("delay_min", 3),
    ("reminder_h", 6),
    ("recovery", True),
    ("temp_c", 80),
    ("pending_min", 20),
    ("archive_warn_pct", 90),
    ("archive_error_pct", 98),
    ("daily_hour", 0),
    ("fan_min_rpm", 200),
    ("fan_expect_temp_c", 55),
):
    if k not in n:
        n[k] = v
        n_changed = True
if n_changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: notify Defaults ergänzt.")
# FM-Trägergate Defaults (Quieting + ZF)
dfl = raw.setdefault("defaults", {})
if not isinstance(dfl, dict):
    raw["defaults"] = {}
    dfl = raw["defaults"]
sqd = dfl.setdefault("squelch", {})
if not isinstance(sqd, dict):
    dfl["squelch"] = {}
    sqd = dfl["squelch"]
sq_changed = False
for k, v in (("use_carrier", True), ("carrier_ratio", 2.5), ("carrier_close_ratio", 1.6)):
    if k not in sqd:
        sqd[k] = v
        sq_changed = True
if sq_changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: defaults.squelch Trägergate ergänzt.")
# Backup-Zeitplan Defaults
b = raw.setdefault("backup", {})
if not isinstance(b, dict):
    raw["backup"] = {}
    b = raw["backup"]
b_changed = False
if "schedule_enabled" not in b:
    b["schedule_enabled"] = True
    b_changed = True
if "interval_days" not in b:
    b["interval_days"] = 1
    b_changed = True
if "times" not in b or not isinstance(b.get("times"), list) or not b.get("times"):
    b["times"] = ["03:00"]
    b_changed = True
if b_changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: backup-Zeitplan Defaults ergänzt.")
# Anzeige-Zeitzone (Config-Seite / Webplayer) – fehlenden Key ergänzen
tblock = raw.setdefault("time", {})
if not isinstance(tblock, dict):
    raw["time"] = {}
    tblock = raw["time"]
if not str(tblock.get("timezone") or "").strip():
    sys_tz = ""
    try:
        import subprocess
        r = subprocess.run(
            ["timedatectl", "show", "-p", "Timezone", "--value"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if r.returncode == 0:
            sys_tz = (r.stdout or "").strip()
    except Exception:
        sys_tz = ""
    tblock["timezone"] = sys_tz or "Europe/Berlin"
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Config: time.timezone → {tblock['timezone']}")
# Online-Player Benutzerverwaltung
pl = raw.setdefault("player", {})
if not isinstance(pl, dict):
    raw["player"] = {}
    pl = raw["player"]
if "users" not in pl or not isinstance(pl.get("users"), list):
    pl["users"] = []
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: player.users [] ergänzt.")
# Aufnahmen: Ramdisk nur bei ≥3 GiB RAM, sonst SD (Legacy + Zwang weg von Ramdisk bei wenig RAM)
import re
mem_kb = 0
try:
    for line in open("/proc/meminfo", encoding="utf-8"):
        if line.startswith("MemTotal:"):
            mem_kb = int(line.split()[1])
            break
except OSError:
    mem_kb = 0
want_ram = mem_kb >= (3 * 1024 * 1024)
sd_rec = str(p.parent / "recordings")
ram_rec = "/mnt/websdr-ram"
audio = raw.setdefault("audio", {})
if not isinstance(audio, dict):
    raw["audio"] = {}
    audio = raw["audio"]
audio_changed = False
for _ak, _av in (("nfm_audio_scale", 6500), ("ssb_audio_scale", 20000), ("split_minutes", 5), ("discard_noise_only", True)):
    if _ak not in audio:
        audio[_ak] = _av
        audio_changed = True
live = raw.setdefault("live", {})
if not isinstance(live, dict):
    raw["live"] = {}
    live = raw["live"]
    audio_changed = True
if "audio_scale" not in live:
    live["audio_scale"] = float(audio.get("nfm_audio_scale") or 6500)
    audio_changed = True
paths = raw.setdefault("paths", {})
if not isinstance(paths, dict):
    raw["paths"] = {}
    paths = raw["paths"]
rec = str(paths.get("recordings") or "").strip()
legacy = (
    not rec
    or rec in ("~/websdr/recordings", "~/aufzeichnen/recordings")
    or bool(re.match(r"^/home/[^/]+/(websdr|aufzeichnen)/recordings/?$", rec))
)
target = ram_rec if want_ram else sd_rec
changed_rec = False
if want_ram and legacy:
    paths["recordings"] = ram_rec
    changed_rec = True
elif not want_ram and (legacy or rec == ram_rec or rec.rstrip("/") == ram_rec):
    paths["recordings"] = sd_rec
    changed_rec = True
sys.path.insert(0, str(p.parent / "bin"))
from fmnet_config import merge_fmnet_defaults

fm_changed = merge_fmnet_defaults(raw)
if changed_rec or audio_changed or fm_changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if changed_rec:
        print(f"Config: paths.recordings → {paths['recordings']} (RAM={mem_kb // 1024} MiB)")
    if audio_changed:
        print("Config: audio.nfm_audio_scale / ssb_audio_scale Defaults ergänzt")
PY
fi
if [[ ! -f "$WEBSDR_HOME/ftp.json" && -f "$ROOT/ftp.example.json" ]]; then
  install -m 600 "$ROOT/ftp.example.json" "$WEBSDR_HOME/ftp.json"
fi
if [[ ! -f "$WEBSDR_HOME/nas.json" && -f "$ROOT/nas.example.json" ]]; then
  install -m 600 "$ROOT/nas.example.json" "$WEBSDR_HOME/nas.json"
fi
chown -R "${REAL_USER}:${REAL_USER}" "$WEBSDR_HOME"
chmod 600 "$WEBSDR_HOME/ftp.json" "$WEBSDR_HOME/nas.json" 2>/dev/null || true

echo "[6/8] Python-venv …"
# --system-site-packages: apt-Paket python3-soapysdr (HackRF/Soapy) muss sichtbar sein
if [[ ! -x "$WEBSDR_HOME/venv/bin/python" ]]; then
  sudo -u "$REAL_USER" python3 -m venv --system-site-packages "$WEBSDR_HOME/venv"
fi
# Bestehende venvs ohne System-Site nachziehen (sonst bleibt HackRF unsichtbar)
if [[ -f "$WEBSDR_HOME/venv/pyvenv.cfg" ]]; then
  if grep -q '^include-system-site-packages' "$WEBSDR_HOME/venv/pyvenv.cfg"; then
    sed -i 's/^include-system-site-packages.*/include-system-site-packages = true/' \
      "$WEBSDR_HOME/venv/pyvenv.cfg"
  else
    printf '\ninclude-system-site-packages = true\n' >> "$WEBSDR_HOME/venv/pyvenv.cfg"
  fi
  chown "${REAL_USER}:${REAL_USER}" "$WEBSDR_HOME/venv/pyvenv.cfg"
fi
sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/pip" install --upgrade pip
# Empfang braucht u. a. numpy+scipy (Filter/FFT); ohne scipy startet multi_rx nicht
if ! sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/pip" install -r "$WEBSDR_HOME/requirements.txt"; then
  echo "Fehler: pip install -r requirements.txt fehlgeschlagen."
  exit 1
fi
if ! sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/python" -c \
  "import flask, numpy, scipy, waitress; from rtlsdr import RtlSdr"; then
  echo "Fehler: Pflicht-Module fehlen im venv (flask/numpy/scipy/waitress/pyrtlsdr)."
  exit 1
fi
echo "Python-Abhängigkeiten OK (flask, numpy, scipy, waitress, pyrtlsdr)."
# SQLite-Katalog: WAL + VACUUM INTO brauchen SQLite >= 3.27 (Debian Buster+ erfüllt das)
if ! sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/python" -c \
  "import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 27) else 1)"; then
  echo "Fehler: SQLite >= 3.27 erforderlich (Python-sqlite3 zu alt)."
  exit 1
fi
echo "SQLite OK ($("$WEBSDR_HOME/venv/bin/python" -c 'import sqlite3; print(sqlite3.sqlite_version)'))."

# Web-Secret + GitHub-Repo für Update-Check
ENV_FILE="/etc/websdr.env"
GITHUB_REPO="${WEBSDR_GITHUB_REPO:-DK8DE/websdr}"
if [[ ! -f "$ENV_FILE" ]]; then
  SECRET="$(openssl rand -hex 24 2>/dev/null || head -c 48 /dev/urandom | xxd -p)"
  umask 077
  cat > "$ENV_FILE" <<EOF
WEBSDR_WEB_SECRET=${SECRET}
WEBSDR_CONFIG=${WEBSDR_HOME}/config.json
WEBSDR_GITHUB_REPO=${GITHUB_REPO}
EOF
  chmod 600 "$ENV_FILE"
else
  if ! grep -q '^WEBSDR_GITHUB_REPO=.\+' "$ENV_FILE" 2>/dev/null; then
    if grep -q '^WEBSDR_GITHUB_REPO=' "$ENV_FILE" 2>/dev/null; then
      sed -i "s|^WEBSDR_GITHUB_REPO=.*|WEBSDR_GITHUB_REPO=${GITHUB_REPO}|" "$ENV_FILE"
    else
      printf '\nWEBSDR_GITHUB_REPO=%s\n' "$GITHUB_REPO" >> "$ENV_FILE"
    fi
  fi
fi

echo "[7/8] systemd + sudoers …"
subst() {
  # Zuerst Home-Pfad (noch mit __WEBSDR_USER__), dann User – sonst bleibt …/websdr hängen.
  sed -e "s|/home/__WEBSDR_USER__/websdr|${WEBSDR_HOME}|g" \
      -e "s|/home/__WEBSDR_USER__/aufzeichnen|${WEBSDR_HOME}|g" \
      -e "s|__WEBSDR_USER__|${REAL_USER}|g" \
      "$1"
}

PREFIX="websdr"
for unit in websdr-multi-rx.service websdr-fmnet-rx.service websdr-upload.service websdr-web.service \
            websdr-display.service websdr-display-autodetect.service \
            websdr-net-rollback.service websdr-net-rollback.timer \
            websdr-fallback-ap.service websdr-fallback-ap.timer \
            websdr-transcript.service \
            websdr-transcript-backfill.service websdr-transcript-backfill.timer; do
  src="$ROOT/packaging/systemd/$unit"
  [[ -f "$src" ]] || src="$ROOT/pi/$unit"
  [[ -f "$src" ]] || continue
  dst="/etc/systemd/system/${unit}"
  # Legacy-Install unter aufzeichnen: Unit-Namen + Verweise auf PREFIX umbiegen
  if [[ "$(basename "$WEBSDR_HOME")" == "aufzeichnen" ]]; then
    PREFIX="aufzeichnen"
    dst="/etc/systemd/system/${unit/websdr-/aufzeichnen-}"
  fi
  subst "$src" | sed \
    -e "s/websdr-transcript/${PREFIX}-transcript/g" \
    -e "s/WEBSDR_SERVICE_PREFIX=websdr/WEBSDR_SERVICE_PREFIX=${PREFIX}/g" \
    > "$dst"
done

subst "$ROOT/packaging/sudoers-websdr.in" > /etc/sudoers.d/websdr
chmod 440 /etc/sudoers.d/websdr
if ! visudo -cf /etc/sudoers.d/websdr; then
  echo "Fehler: sudoers ungültig – abgebrochen."
  rm -f /etc/sudoers.d/websdr
  exit 1
fi

chmod +x "$WEBSDR_HOME/bin/"*.sh 2>/dev/null || true
chmod +x "$WEBSDR_HOME/bin/websdr_update_apply.sh" 2>/dev/null || true

systemctl daemon-reload
systemctl enable "${PREFIX}-upload.service" "${PREFIX}-web.service"
# Empfang (multi-rx) erst mit erstem Relais starten – sonst blockiert die SDR-Liste in der UI
_HAS_RELAY=0
if [[ -f "$WEBSDR_HOME/config.json" ]] && python3 -c "
import json,sys
c=json.load(open(sys.argv[1]))
rels=c.get('relays') or []
sys.exit(0 if any(isinstance(e,dict) and e.get('id') for e in rels) else 1)
" "$WEBSDR_HOME/config.json" 2>/dev/null; then
  _HAS_RELAY=1
fi
if [[ "$_HAS_RELAY" -eq 1 ]]; then
  systemctl enable "${PREFIX}-multi-rx.service" 2>/dev/null || true
else
  systemctl disable --now "${PREFIX}-multi-rx.service" 2>/dev/null || true
  # Legacy-Name falls PREFIX noch websdr, Unit aber schon umbenannt
  systemctl disable --now websdr-multi-rx.service 2>/dev/null || true
fi
# Display-Autodetect-Skript ins bin/
if [[ -f "$ROOT/packaging/websdr-display-autodetect.sh" ]]; then
  install -m 755 "$ROOT/packaging/websdr-display-autodetect.sh" \
    "$WEBSDR_HOME/bin/websdr-display-autodetect.sh"
fi
# Display-Unit: Autostart nur wenn schon in Config aktiv; sonst einmaliger Autodetect nach Boot
_DISPLAY_CFG_ON=0
if [[ -f "$WEBSDR_HOME/config.json" ]] && python3 -c "
import json,sys
c=json.load(open(sys.argv[1]))
sys.exit(0 if ((c.get('local_audio') or {}).get('enabled') or (c.get('touchdisplay') or {}).get('enabled')) else 1)
" "$WEBSDR_HOME/config.json" 2>/dev/null; then
  _DISPLAY_CFG_ON=1
fi
if [[ "$_DISPLAY_CFG_ON" -eq 1 ]]; then
  systemctl enable "${PREFIX}-display.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-display.service" || systemctl start "${PREFIX}-display.service" || true
  systemctl disable --now "${PREFIX}-display-autodetect.service" 2>/dev/null || true
  mkdir -p /var/lib/websdr
  echo "skipped_already_enabled $(date -u +%Y-%m-%dT%H:%M:%SZ)" > /var/lib/websdr/display-autodetect.done
else
  systemctl disable --now "${PREFIX}-display.service" 2>/dev/null || true
  # Einmalig nach (ggf. SPI/I2C-)Neustart prüfen, ob Panel antwortet
  rm -f /var/lib/websdr/display-autodetect.done 2>/dev/null || true
  systemctl enable "${PREFIX}-display-autodetect.service" 2>/dev/null || true
  if [[ ! -f /var/run/websdr-reboot-needed ]]; then
    systemctl start "${PREFIX}-display-autodetect.service" 2>/dev/null || true
  fi
fi
# Fallback-AP: hostapd (Pi 5) – System-Units nicht autostarten, Watchdog steuert
systemctl disable --now hostapd 2>/dev/null || true
systemctl mask hostapd 2>/dev/null || true
systemctl disable --now dnsmasq 2>/dev/null || true
# Fallback-AP: Profil/Land + Watchdog-Timer
echo "Fallback-AP Profil + Timer …"
sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/python" - "$WEBSDR_HOME" <<'PY' || true
import json, sys
from pathlib import Path
home = Path(sys.argv[1])
sys.path.insert(0, str(home / "bin"))
from network_nm import (
    ensure_fallback_ap_profile,
    ensure_lan_dhcp_fallback_address,
    ensure_wifi_country,
    fallback_ap_cfg,
)
raw = {}
cfg_path = home / "config.json"
try:
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
except Exception:
    pass
ok_c, msg_c = ensure_wifi_country()
print(msg_c if ok_c else f"WLAN-Land: {msg_c}")
ap = fallback_ap_cfg(raw if isinstance(raw, dict) else {})
ok, msg = ensure_fallback_ap_profile(ap["ssid"], ap["password"], force=True)
print(msg if ok else f"Fallback-AP Profil: {msg}")
ok_l, msg_l = ensure_lan_dhcp_fallback_address()
print(msg_l if ok_l else f"LAN-Fallback: {msg_l}")
PY
systemctl enable websdr-fallback-ap.timer 2>/dev/null || true
systemctl restart websdr-fallback-ap.timer || systemctl start websdr-fallback-ap.timer || true
# Prefixed Timer-Name auf Legacy-Installs
systemctl enable "${PREFIX}-fallback-ap.timer" 2>/dev/null || true
systemctl restart "${PREFIX}-fallback-ap.timer" 2>/dev/null || true
# whisper.cpp (Binary + Modell) – damit Transkript später per UI aktivierbar ist
mkdir -p "$WEBSDR_HOME/models" "$WEBSDR_HOME/bin" "$WEBSDR_HOME/lib"
chown "${REAL_USER}:${REAL_USER}" "$WEBSDR_HOME/models" "$WEBSDR_HOME/bin" "$WEBSDR_HOME/lib" || true
if [[ -f "$ROOT/install/install-whisper.sh" ]]; then
  echo "whisper.cpp …"
  install -m 755 "$ROOT/install/install-whisper.sh" "$WEBSDR_HOME/bin/install_whisper.sh"
  chown "${REAL_USER}:${REAL_USER}" "$WEBSDR_HOME/bin/install_whisper.sh" || true
  # tiny/base/small immer mitziehen (Modellwechsel ohne fehlende .bin)
  WEBSDR_HOME="$WEBSDR_HOME" REAL_USER="$REAL_USER" \
    WHISPER_MODELS="tiny base small" \
    bash "$WEBSDR_HOME/bin/install_whisper.sh" "$WEBSDR_HOME" "$REAL_USER" \
    || echo "Hinweis: whisper-Installation fehlgeschlagen – Transkript später nachziehbar (bin/install_whisper.sh)."
fi
# Transkript: lokal = Worker; remote = nur Queue/Backfill; aus = alles aus
if [[ -f "$WEBSDR_HOME/config.json" ]]; then
  _tr_mode=$(python3 -c "
import json,sys
t=json.load(open(sys.argv[1])).get('transcript') or {}
en=bool(t.get('enabled'))
mode=str(t.get('mode') or 'local').lower()
print('local' if en and mode!='remote' else ('remote' if en else 'off'))
" "$WEBSDR_HOME/config.json" 2>/dev/null || echo off)
  if [[ "$_tr_mode" == "local" ]]; then
    systemctl enable "${PREFIX}-transcript.service" "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
    systemctl restart "${PREFIX}-transcript.service" || systemctl start "${PREFIX}-transcript.service" || true
    systemctl restart "${PREFIX}-transcript-backfill.timer" || systemctl start "${PREFIX}-transcript-backfill.timer" || true
  elif [[ "$_tr_mode" == "remote" ]]; then
    systemctl disable --now "${PREFIX}-transcript.service" 2>/dev/null || true
    systemctl enable "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
    systemctl restart "${PREFIX}-transcript-backfill.timer" || systemctl start "${PREFIX}-transcript-backfill.timer" || true
  else
    systemctl disable --now "${PREFIX}-transcript.service" 2>/dev/null || true
    systemctl disable --now "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
  fi
fi
systemctl restart "${PREFIX}-web.service" || systemctl start "${PREFIX}-web.service"
systemctl restart "${PREFIX}-upload.service" || systemctl start "${PREFIX}-upload.service"
if [[ "$_HAS_RELAY" -eq 1 ]]; then
  systemctl restart "${PREFIX}-multi-rx.service" || systemctl start "${PREFIX}-multi-rx.service" || true
else
  echo "Empfang (multi-rx): wartet auf erstes Relais in der Config-UI."
fi
_HAS_FMNET=0
if [[ -f "$WEBSDR_HOME/config.json" ]] && python3 -c "
import json,sys
sys.path.insert(0, sys.argv[2] + '/bin')
from fmnet_config import any_recording_channel
raw=json.load(open(sys.argv[1]))
sys.exit(0 if any_recording_channel(raw) else 1)
" "$WEBSDR_HOME/config.json" "$WEBSDR_HOME" 2>/dev/null; then
  _HAS_FMNET=1
fi
if [[ "$_HAS_FMNET" -eq 1 ]]; then
  systemctl enable "${PREFIX}-fmnet-rx.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-fmnet-rx.service" || systemctl start "${PREFIX}-fmnet-rx.service" || true
else
  systemctl disable --now "${PREFIX}-fmnet-rx.service" 2>/dev/null || true
fi

echo "[8/8] Kurzcheck …"
# Watchdog/Type=notify der Dauer-Dienste (Update/Install müssen Units mitziehen)
for _wd in multi-rx upload web display transcript; do
  _unit="${PREFIX}-${_wd}.service"
  systemctl cat "$_unit" >/dev/null 2>&1 || continue
  _type="$(systemctl show "$_unit" -p Type --value 2>/dev/null || true)"
  _wdusec="$(systemctl show "$_unit" -p WatchdogUSec --value 2>/dev/null || true)"
  if [[ "$_type" == "notify" && -n "$_wdusec" && "$_wdusec" != "0" && "$_wdusec" != "infinity" ]]; then
    echo "  OK $_unit Type=notify Watchdog=$_wdusec"
  else
    echo "  Hinweis: $_unit Type=${_type:-?} Watchdog=${_wdusec:-?} (erwartet notify + WatchdogSec)"
  fi
done
# Erste „echte“ LAN-IP (Fallback 192.168.4.x überspringen – sonst falsche Config-UI-URL)
IP="$(
  hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' \
    | grep -vE '^192\.168\.4\.' | head -1
)"
IP="${IP:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
IP="${IP:-<IP-des-Pi>}"
# Pflicht-Imports nochmals (Empfang/UI)
sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/python" -c \
  "import flask, numpy, scipy, waitress; print('Python-Module OK (flask/numpy/scipy/waitress)')"
# SDR-Erkennung (HackRF braucht Soapy aus System-Site; RTL nur wenn Stick steckt)
sudo -u "$REAL_USER" "$WEBSDR_HOME/venv/bin/python" - "$WEBSDR_HOME/bin" <<'PY' || true
import sys
sys.path.insert(0, sys.argv[1])
try:
    from sdr_device import list_sdr_devices
    devs = list_sdr_devices()
    if not devs:
        print("SDR: noch keines erkannt (RTL einstecken / HackRF: Soapy prüfen).")
    else:
        for d in devs:
            print(f"SDR OK: {d.driver} · {d.label}")
    try:
        import SoapySDR  # noqa: F401
        print("SoapySDR: import OK")
    except Exception as exc:
        print(f"SoapySDR: FEHLT ({exc}) – venv braucht system-site-packages")
except Exception as exc:
    print(f"SDR-Check Fehler: {exc}")
PY

echo
echo "=========================================="
echo " Installation fertig."
echo " Config-UI:  http://${IP}:8088/   (HTTP, nicht HTTPS)"
echo " Login:      Admin / Admin  (Passwort sofort ändern)"
echo " Rufzeichen, Empfänger & Relais in der Web-UI eintragen (starten leer)."
echo " Empfang startet automatisch mit dem ersten Relais."
echo " Updates:    Tab „Update“ (GitHub ${GITHUB_REPO})."
echo " HackRF/RTL: Gruppen plugdev + udev; bei HackRF Soapy über system-site-packages."
echo " Touchdisplay/USB-Audio: Tab „Display“ in der Web-UI (SPI/I2C wurden vorbereitet)."
if [[ "$_DISPLAY_CFG_ON" -eq 0 ]]; then
  echo " Display: nach Boot einmalige Erkennung (FT6336U) – wenn vorhanden, Autostart."
fi
if [[ -f /var/run/websdr-reboot-needed ]]; then
  echo
  echo " >>> NEUSTART NÖTIG (SPI/I2C neu aktiviert):  sudo reboot"
  echo "     Danach prüft websdr-display-autodetect automatisch das Panel."
fi
echo "=========================================="
