#!/bin/bash
# Wird nur per sudoers von websdr_update.py aufgerufen.
# Erwartet Staging unter /var/tmp/websdr-update-staging (von websdr_update vorbereitet).
set -euo pipefail

STAGING="/var/tmp/websdr-update-staging"
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  USER_NAME="$SUDO_USER"
else
  USER_NAME="$(logname 2>/dev/null || echo pi)"
fi
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"

# Ziel-Home: Marker aus Staging, sonst websdr vor aufzeichnen
if [[ -f "$STAGING/target_home" ]]; then
  APP_HOME="$(tr -d '[:space:]' < "$STAGING/target_home")"
elif [[ -d "$HOME_DIR/websdr" ]]; then
  APP_HOME="$HOME_DIR/websdr"
elif [[ -d "$HOME_DIR/aufzeichnen" ]]; then
  APP_HOME="$HOME_DIR/aufzeichnen"
else
  APP_HOME="$HOME_DIR/websdr"
fi

if [[ -f "$STAGING/service_prefix" ]]; then
  PREFIX="$(tr -d '[:space:]' < "$STAGING/service_prefix")"
elif [[ "$(basename "$APP_HOME")" == "aufzeichnen" ]]; then
  PREFIX="aufzeichnen"
else
  PREFIX="websdr"
fi

if [[ ! -d "$STAGING/bin" || ! -d "$STAGING/site" ]]; then
  echo "Staging unvollständig: $STAGING"
  exit 1
fi

if [[ ! -d "$APP_HOME" ]]; then
  echo "Ziel-Home fehlt: $APP_HOME"
  exit 1
fi

# Vor dem Update: Katalog-Snapshot (falls schon eine SQLite-Datenbank existiert) bzw.
# Kopie des alten upload_state.json – die Migration auf SQLite ist damit jederzeit umkehrbar.
if [[ -f "$APP_HOME/db/websdr.db" && -f "$STAGING/bin/db_tools.py" && -x "$APP_HOME/venv/bin/python" ]]; then
  sudo -u "$USER_NAME" "$APP_HOME/venv/bin/python" "$STAGING/bin/db_tools.py" backup --tag preupdate \
    >/dev/null 2>&1 || echo "WARNUNG: DB-Snapshot vor dem Update fehlgeschlagen" >&2
fi
if [[ -f "$APP_HOME/upload_state.json" && ! -f "$APP_HOME/upload_state.json.pre-sqlite" ]]; then
  cp -a "$APP_HOME/upload_state.json" "$APP_HOME/upload_state.json.pre-sqlite" || true
fi
mkdir -p "$APP_HOME/db" "$APP_HOME/db_backups"

systemctl stop "${PREFIX}-multi-rx.service" "${PREFIX}-upload.service" || true
systemctl stop "${PREFIX}-display.service" 2>/dev/null || true
# Web kurz laufen lassen bis Replace fertig – dann restart

# Swap aus; Ramdisk nur bei ≥3 GiB, sonst SD (nach Stop → Umount möglich)
_RAM_SWAP=""
if [[ -x "$STAGING/bin/storage_ram_swap.sh" ]]; then
  _RAM_SWAP="$STAGING/bin/storage_ram_swap.sh"
elif [[ -f "$STAGING/bin/storage_ram_swap.sh" ]]; then
  _RAM_SWAP="$STAGING/bin/storage_ram_swap.sh"
elif [[ -f "$APP_HOME/bin/storage_ram_swap.sh" ]]; then
  _RAM_SWAP="$APP_HOME/bin/storage_ram_swap.sh"
fi
if [[ -n "$_RAM_SWAP" ]]; then
  bash "$_RAM_SWAP" "$USER_NAME" "$APP_HOME/recordings" \
    || echo "WARNUNG: storage_ram_swap.sh fehlgeschlagen" >&2
fi

rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$STAGING/bin/" "$APP_HOME/bin/"
rsync -a --delete "$STAGING/site/" "$APP_HOME/site/"
if [[ -f "$STAGING/VERSION" ]]; then
  install -m 644 "$STAGING/VERSION" "$APP_HOME/VERSION"
fi
if [[ -f "$STAGING/requirements.txt" ]]; then
  install -m 644 "$STAGING/requirements.txt" "$APP_HOME/requirements.txt"
  if [[ -x "$APP_HOME/venv/bin/pip" ]]; then
    if ! sudo -u "$USER_NAME" "$APP_HOME/venv/bin/pip" install -r "$APP_HOME/requirements.txt"; then
      echo "WARNUNG: pip install -r requirements.txt fehlgeschlagen" >&2
    fi
    # Pflicht-Module für Empfang (scipy u. a.) – sonst startet multi_rx mit ImportError
    if ! sudo -u "$USER_NAME" "$APP_HOME/venv/bin/python" -c \
      "import flask, numpy, scipy, waitress"; then
      echo "WARNUNG: Pflicht-Module unvollständig – versuche scipy nachzuziehen" >&2
      sudo -u "$USER_NAME" "$APP_HOME/venv/bin/pip" install 'scipy>=1.7' 'numpy>=1.21' || true
    fi
  fi
fi

# SQLite-CLI (nur zur manuellen Diagnose) + Mindestversion der Python-Bibliothek prüfen
if command -v apt-get >/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y sqlite3 2>/dev/null || true
fi
if [[ -x "$APP_HOME/venv/bin/python" ]]; then
  if ! "$APP_HOME/venv/bin/python" -c \
    "import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 27) else 1)"; then
    echo "WARNUNG: SQLite < 3.27 – Katalog-Datenbank/Backup eingeschränkt" >&2
  fi
fi

# OS-Packaging nachziehen (idempotent)
if [[ -d "$STAGING/packaging" ]]; then
  [[ -f "$STAGING/packaging/blacklist-rtl-dvb.conf" ]] && \
    install -m 644 "$STAGING/packaging/blacklist-rtl-dvb.conf" /etc/modprobe.d/blacklist-rtl-dvb.conf
  [[ -f "$STAGING/packaging/99-websdr-rtl-sdr.rules" ]] && \
    install -m 644 "$STAGING/packaging/99-websdr-rtl-sdr.rules" /etc/udev/rules.d/99-websdr-rtl-sdr.rules
  [[ -f "$STAGING/packaging/53-hackrf.rules" ]] && \
    install -m 644 "$STAGING/packaging/53-hackrf.rules" /etc/udev/rules.d/53-hackrf.rules
  if [[ -f "$STAGING/packaging/journald-websdr.conf" ]]; then
    mkdir -p /etc/systemd/journald.conf.d
    install -m 644 "$STAGING/packaging/journald-websdr.conf" /etc/systemd/journald.conf.d/websdr.conf
  fi
  udevadm control --reload-rules 2>/dev/null || true
  udevadm trigger 2>/dev/null || true
fi

# apt-Laufzeit für NumPy/HackRF (idempotent, offline-tolerant)
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get install -y libopenblas0 \
    hackrf soapysdr-module-hackrf python3-soapysdr soapysdr-tools \
    soapysdr-module-airspy airspy \
    soapysdr-module-lms7 limesuite-udev \
    soapysdr-module-bladerf \
    rtl-sdr librtlsdr0 \
    2>/dev/null || true
  apt-get install -y soapysdr-module-airspyhf 2>/dev/null || true
  apt-get install -y bladerf 2>/dev/null || true
fi

# Touchdisplay/USB-Audio: Pakete, SPI/I2C (config.txt), Gruppen, udev – idempotent
if [[ -f "$STAGING/packaging/setup-display-hw.sh" ]]; then
  bash "$STAGING/packaging/setup-display-hw.sh" "$USER_NAME" || true
fi

# systemd-Units + sudoers nachziehen (Watchdog/Type=notify inkl. Web/Upload/Empfang)
if [[ -d "$STAGING/packaging" ]]; then
  subst_unit() {
    # Wichtig: zuerst Home-Pfad ersetzen (noch mit __WEBSDR_USER__), danach User.
    # Sonst wird …/websdr nach der User-Ersetzung nicht mehr auf APP_HOME (aufzeichnen) gemappt.
    sed -e "s|/home/__WEBSDR_USER__/websdr|${APP_HOME}|g" \
        -e "s|/home/__WEBSDR_USER__/aufzeichnen|${APP_HOME}|g" \
        -e "s|__WEBSDR_USER__|${USER_NAME}|g" \
        "$1"
  }
  if [[ -f "$STAGING/packaging/websdr-display-autodetect.sh" ]]; then
    install -m 755 "$STAGING/packaging/websdr-display-autodetect.sh" \
      "$APP_HOME/bin/websdr-display-autodetect.sh"
  fi
  for _u_src in \
      websdr-multi-rx.service \
      websdr-fmnet-rx.service \
      websdr-upload.service \
      websdr-web.service \
      websdr-display.service \
      websdr-display-autodetect.service \
      websdr-transcript.service \
      websdr-transcript-backfill.service \
      websdr-transcript-backfill.timer \
      websdr-fallback-ap.service \
      websdr-fallback-ap.timer \
      websdr-net-rollback.service \
      websdr-net-rollback.timer
  do
    if [[ -f "$STAGING/packaging/systemd/${_u_src}" ]]; then
      _u_dst="${_u_src/websdr-/${PREFIX}-}"
      subst_unit "$STAGING/packaging/systemd/${_u_src}" \
        | sed -e "s/websdr-transcript/${PREFIX}-transcript/g" \
              -e "s/WEBSDR_SERVICE_PREFIX=websdr/WEBSDR_SERVICE_PREFIX=${PREFIX}/g" \
        > "/etc/systemd/system/${_u_dst}"
    fi
  done
  if [[ -f "$STAGING/packaging/sudoers-websdr.in" ]]; then
    subst_unit "$STAGING/packaging/sudoers-websdr.in" > /etc/sudoers.d/websdr
    chmod 440 /etc/sudoers.d/websdr
    visudo -cf /etc/sudoers.d/websdr >/dev/null 2>&1 || true
  fi
fi

# HackRF/Soapy: venv muss System-Site sehen
if [[ -f "$APP_HOME/venv/pyvenv.cfg" ]]; then
  if grep -q '^include-system-site-packages' "$APP_HOME/venv/pyvenv.cfg"; then
    sed -i 's/^include-system-site-packages.*/include-system-site-packages = true/' \
      "$APP_HOME/venv/pyvenv.cfg"
  else
    printf '\ninclude-system-site-packages = true\n' >> "$APP_HOME/venv/pyvenv.cfg"
  fi
  chown "${USER_NAME}:${USER_NAME}" "$APP_HOME/venv/pyvenv.cfg"
fi

chown -R "${USER_NAME}:${USER_NAME}" "$APP_HOME"
chmod +x "$APP_HOME/bin/"*.sh 2>/dev/null || true

systemctl daemon-reload
# Upload sofort; Empfang nur wenn Relais konfiguriert (Frischinstall: multi-rx bewusst aus)
# Web verzögert, damit die Apply-HTTP-Antwort noch ankommt.
systemctl restart "${PREFIX}-upload.service" || true
if [[ -f "$APP_HOME/config.json" ]] && python3 -c "
import json,sys
c=json.load(open(sys.argv[1]))
rels=c.get('relays') or []
sys.exit(0 if any(isinstance(e,dict) and e.get('id') for e in rels) else 1)
" "$APP_HOME/config.json" 2>/dev/null; then
  systemctl enable "${PREFIX}-multi-rx.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-multi-rx.service" || true
else
  systemctl disable --now "${PREFIX}-multi-rx.service" 2>/dev/null || true
fi
if [[ -f "$APP_HOME/config.json" ]] && python3 -c "
import json,sys
sys.path.insert(0, sys.argv[2] + '/bin')
from fmnet_config import any_recording_channel
raw=json.load(open(sys.argv[1]))
sys.exit(0 if any_recording_channel(raw) else 1)
" "$APP_HOME/config.json" "$APP_HOME" 2>/dev/null; then
  systemctl enable "${PREFIX}-fmnet-rx.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-fmnet-rx.service" || true
else
  systemctl disable --now "${PREFIX}-fmnet-rx.service" 2>/dev/null || true
fi
# Display nur wenn aktiviert
if [[ -f "$APP_HOME/config.json" ]] && python3 -c "
import json,sys
c=json.load(open(sys.argv[1]))
sys.exit(0 if ((c.get('local_audio') or {}).get('enabled') or (c.get('touchdisplay') or {}).get('enabled')) else 1)
" "$APP_HOME/config.json" 2>/dev/null; then
  systemctl enable "${PREFIX}-display.service" 2>/dev/null || true
  systemctl reset-failed "${PREFIX}-display.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-display.service" || true
else
  systemctl disable --now "${PREFIX}-display.service" 2>/dev/null || true
  systemctl reset-failed "${PREFIX}-display.service" 2>/dev/null || true
fi
# transcript-Config-Defaults ergänzen (ohne enabled zu erzwingen)
if [[ -f "$APP_HOME/config.json" ]]; then
  python3 - "$APP_HOME/config.json" <<'PY' || true
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
try:
    raw = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
if not isinstance(raw, dict):
    raise SystemExit(0)
tr = raw.setdefault("transcript", {})
if not isinstance(tr, dict):
    raw["transcript"] = {}
    tr = raw["transcript"]
changed = False
defs = {
    "mode": "local",
    "engine": "whisper_cpp", "model": "base", "language": "de",
    "min_duration_s": 2.5, "threads": 2, "nice": 15,
    "dynamic": False, "threads_max": 3, "dynamic_pending": 8,
    "binary": str(p.parent / "bin" / "whisper-cli.sh"),
    "model_path": str(p.parent / "models" / "ggml-base.bin"),
    "publish": False,
}
for k, v in defs.items():
    if k not in tr:
        tr[k] = v
        changed = True
if "enabled" not in tr:
    tr["enabled"] = False
    changed = True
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
    changed = True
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
            changed = True
    # Alte Defaults waren für NFM/Dialekt zu streng
    try:
        _thr = float(vad.get("threshold"))
        if abs(_thr - 0.55) < 1e-9 or abs(_thr - 0.42) < 1e-9:
            vad["threshold"] = 0.32
            changed = True
    except (TypeError, ValueError):
        pass
    try:
        if abs(float(vad.get("min_speech_ms")) - 150.0) < 1e-9:
            vad["min_speech_ms"] = 100.0
            changed = True
    except (TypeError, ValueError):
        pass
    try:
        if abs(float(vad.get("no_speech_thold")) - 0.45) < 1e-9:
            vad["no_speech_thold"] = 0.55
            changed = True
    except (TypeError, ValueError):
        pass
    # Alt-Default 300 schloss 5-Min-Splits ein → VAD unnötig, runter auf 90
    try:
        _smax = float(vad.get("sorter_max_duration_s") or 0)
    except (TypeError, ValueError):
        _smax = 0.0
    if _smax >= 240.0:
        vad["sorter_max_duration_s"] = 90.0
        changed = True
bf = tr.setdefault("backfill", {})
if not isinstance(bf, dict):
    tr["backfill"] = {"enabled": True, "batch_size": 30, "order": "newest"}
    changed = True
else:
    for k, v in (("enabled", True), ("batch_size", 30), ("order", "newest")):
        if k not in bf:
            bf[k] = v
            changed = True
if "live" not in tr or not isinstance(tr.get("live"), dict):
    tr["live"] = {"enabled": False, "engine": "vosk", "model_path": ""}
    changed = True
# Telegram/Notify: neue Event-Keys + Tagesbericht ohne telegram_enabled zu erzwingen
n = raw.setdefault("notify", {})
if not isinstance(n, dict):
    raw["notify"] = {}
    n = raw["notify"]
    changed = True
if "telegram_enabled" not in n:
    n["telegram_enabled"] = False
    changed = True
ev = n.setdefault("events", {})
if not isinstance(ev, dict):
    n["events"] = {}
    ev = n["events"]
    changed = True
for k in ("rx", "services", "restarts", "daily", "storage", "db", "disk", "fill", "temp", "audio", "backup"):
    if k not in ev:
        ev[k] = True
        changed = True
if "fan" not in ev:
    ev["fan"] = False
    changed = True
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
        changed = True
# FM-Trägergate Defaults (Quieting + ZF)
dfl = raw.setdefault("defaults", {})
if not isinstance(dfl, dict):
    raw["defaults"] = {}
    dfl = raw["defaults"]
    changed = True
sqd = dfl.setdefault("squelch", {})
if not isinstance(sqd, dict):
    dfl["squelch"] = {}
    sqd = dfl["squelch"]
    changed = True
for k, v in (("use_carrier", True), ("carrier_ratio", 2.5), ("carrier_close_ratio", 1.6)):
    if k not in sqd:
        sqd[k] = v
        changed = True
# Backup-Zeitplan Defaults
b = raw.setdefault("backup", {})
if not isinstance(b, dict):
    raw["backup"] = {}
    b = raw["backup"]
    changed = True
if "schedule_enabled" not in b:
    b["schedule_enabled"] = True
    changed = True
if "interval_days" not in b:
    b["interval_days"] = 1
    changed = True
if "times" not in b or not isinstance(b.get("times"), list) or not b.get("times"):
    b["times"] = ["03:00"]
    changed = True
# Anzeige-Zeitzone aus Config-Seite (Webplayer) – fehlenden Key ergänzen
tblock = raw.setdefault("time", {})
if not isinstance(tblock, dict):
    raw["time"] = {}
    tblock = raw["time"]
    changed = True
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
    changed = True
# Aufnahmen: Ramdisk nur bei ≥3 GiB, sonst SD (Legacy + Zwang weg von Ramdisk)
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
player = raw.setdefault("player", {})
if not isinstance(player, dict):
    raw["player"] = {}
    player = raw["player"]
    changed = True
if "users" not in player or not isinstance(player.get("users"), list):
    player["users"] = []
    changed = True
audio = raw.setdefault("audio", {})
if not isinstance(audio, dict):
    raw["audio"] = {}
    audio = raw["audio"]
    changed = True
for _ak, _av in (("nfm_audio_scale", 6500), ("ssb_audio_scale", 20000), ("split_minutes", 5), ("discard_noise_only", True)):
    if _ak not in audio:
        audio[_ak] = _av
        changed = True
live = raw.setdefault("live", {})
if not isinstance(live, dict):
    raw["live"] = {}
    live = raw["live"]
    changed = True
if "audio_scale" not in live:
    live["audio_scale"] = float(audio.get("nfm_audio_scale") or 6500)
    changed = True
paths = raw.setdefault("paths", {})
if not isinstance(paths, dict):
    raw["paths"] = {}
    paths = raw["paths"]
    changed = True
rec = str(paths.get("recordings") or "").strip()
legacy = (
    not rec
    or rec in ("~/websdr/recordings", "~/aufzeichnen/recordings")
    or bool(re.match(r"^/home/[^/]+/(websdr|aufzeichnen)/recordings/?$", rec))
)
if want_ram and legacy and rec != ram_rec:
    paths["recordings"] = ram_rec
    changed = True
elif not want_ram and (legacy or rec == ram_rec or rec.rstrip("/") == ram_rec):
    if paths.get("recordings") != sd_rec:
        paths["recordings"] = sd_rec
        changed = True
sys.path.insert(0, str(p.parent / "bin"))
from fmnet_config import merge_fmnet_defaults
if merge_fmnet_defaults(raw):
    changed = True
if changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
fi

# whisper.cpp nachziehen wenn Binary/Modell fehlen (Restore/Frischinstall)
mkdir -p "$APP_HOME/models" "$APP_HOME/bin" "$APP_HOME/lib"
chown "${USER_NAME}:${USER_NAME}" "$APP_HOME/models" "$APP_HOME/bin" "$APP_HOME/lib" || true
WHISPER_INSTALL=""
if [[ -x "$STAGING/install/install-whisper.sh" ]]; then
  WHISPER_INSTALL="$STAGING/install/install-whisper.sh"
elif [[ -x "$STAGING/bin/install_whisper.sh" ]]; then
  WHISPER_INSTALL="$STAGING/bin/install_whisper.sh"
elif [[ -x "$APP_HOME/bin/install_whisper.sh" ]]; then
  WHISPER_INSTALL="$APP_HOME/bin/install_whisper.sh"
fi
if [[ -n "$WHISPER_INSTALL" ]]; then
  # Skript dauerhaft unter bin/ ablegen (für manuelle Nachinstallation)
  install -m 755 "$WHISPER_INSTALL" "$APP_HOME/bin/install_whisper.sh" || true
  chown "${USER_NAME}:${USER_NAME}" "$APP_HOME/bin/install_whisper.sh" || true
  # tiny/base/small immer nachziehen (Modellwechsel ohne fehlende .bin)
  WEBSDR_HOME="$APP_HOME" REAL_USER="$USER_NAME" \
    WHISPER_MODELS="tiny base small" \
    bash "$APP_HOME/bin/install_whisper.sh" "$APP_HOME" "$USER_NAME" \
    || echo "Hinweis: whisper-Installation fehlgeschlagen."
fi
# Transkript: lokal = Worker; remote = nur Queue/Backfill; aus = alles aus
if [[ -f "$APP_HOME/config.json" ]]; then
  _tr_mode=$(python3 -c "
import json,sys
t=json.load(open(sys.argv[1])).get('transcript') or {}
en=bool(t.get('enabled'))
mode=str(t.get('mode') or 'local').lower()
print('local' if en and mode!='remote' else ('remote' if en else 'off'))
" "$APP_HOME/config.json" 2>/dev/null || echo off)
  if [[ "$_tr_mode" == "local" ]]; then
    systemctl enable "${PREFIX}-transcript.service" "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
    systemctl restart "${PREFIX}-transcript.service" || systemctl start "${PREFIX}-transcript.service" || true
    systemctl restart "${PREFIX}-transcript-backfill.timer" || systemctl start "${PREFIX}-transcript-backfill.timer" || true
    NICE=$(python3 -c "import json,sys;c=json.load(open(sys.argv[1]));print(int((c.get('transcript') or {}).get('nice') or 15))" "$APP_HOME/config.json" 2>/dev/null || echo 15)
    THREADS=$(python3 -c "
import json,sys
t=(json.load(open(sys.argv[1])).get('transcript') or {})
base=int(t.get('threads') or 2)
print(max(base, int(t.get('threads_max') or base)) if t.get('dynamic') else base)
" "$APP_HOME/config.json" 2>/dev/null || echo 2)
    if [[ -x "$APP_HOME/bin/transcript_svc_apply.sh" ]]; then
      bash "$APP_HOME/bin/transcript_svc_apply.sh" "$NICE" "$THREADS" || true
    fi
  elif [[ "$_tr_mode" == "remote" ]]; then
    systemctl disable --now "${PREFIX}-transcript.service" 2>/dev/null || true
    systemctl enable "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
    systemctl restart "${PREFIX}-transcript-backfill.timer" || systemctl start "${PREFIX}-transcript-backfill.timer" || true
  else
    systemctl disable --now "${PREFIX}-transcript.service" 2>/dev/null || true
    systemctl disable --now "${PREFIX}-transcript-backfill.timer" 2>/dev/null || true
  fi
fi

nohup bash -c "sleep 8; systemctl restart '${PREFIX}-web.service' || true" >/dev/null 2>&1 &

rm -rf "$STAGING"
echo "Update angewendet (${APP_HOME}, ${PREFIX}). Web-Neustart in ~8s."
