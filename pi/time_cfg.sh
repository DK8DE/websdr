#!/bin/bash
# Zeit/NTP-Hilfsskript für die Web-UI (nur per sudoers freigeben).
set -euo pipefail

cmd="${1:-}"
arg="${2:-}"

case "$cmd" in
  timezone)
    if [[ -z "$arg" ]]; then
      echo "Zeitzone fehlt" >&2
      exit 1
    fi
    if [[ ! -e "/usr/share/zoneinfo/$arg" ]]; then
      echo "Unbekannte Zeitzone: $arg" >&2
      exit 1
    fi
    timedatectl set-timezone "$arg"
    # Manche Images lassen /etc/timezone veraltet – Anzeige/Fallback mitziehen
    printf '%s\n' "$arg" >/etc/timezone
    echo "Zeitzone: $arg"
    ;;
  ntp)
    case "$arg" in
      true|false|1|0|yes|no|on|off) ;;
      *)
        echo "NTP erwartet true/false" >&2
        exit 1
        ;;
    esac
    case "$arg" in
      1|yes|on) arg=true ;;
      0|no|off) arg=false ;;
    esac
    timedatectl set-ntp "$arg"
    echo "NTP: $arg"
    ;;
  servers)
    # Leer = Drop-in entfernen (Fallback der Distribution)
    conf_dir=/etc/systemd/timesyncd.conf.d
    conf="$conf_dir/websdr.conf"
    mkdir -p "$conf_dir"
    if [[ -z "${arg// /}" ]]; then
      rm -f "$conf"
      systemctl restart systemd-timesyncd.service
      echo "NTP-Server: Distribution-Default"
      exit 0
    fi
    cat >"$conf" <<EOF
# von WebSDR Web-UI
[Time]
NTP=$arg
EOF
    systemctl restart systemd-timesyncd.service
    echo "NTP-Server: $arg"
    ;;
  *)
    echo "Usage: $0 timezone <Zone> | ntp true|false | servers \"host1 host2\"" >&2
    exit 2
    ;;
esac
