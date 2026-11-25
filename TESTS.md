# Abnahme-Checkliste – WebSDR

Nach Neuinstallation oder größerem Update durchgehen.

## Installation

| Check | Erwartung |
|---|---|
| `sudo ./install/install.sh` | endet ohne Fehler, URL :8088 ausgegeben |
| Login Admin/Admin | Passwortwechsel erzwungen |
| `systemctl is-active websdr-web websdr-upload websdr-multi-rx` | active (multi-rx ggf. nach SDR-Steck) |
| `rtl_test -t` | Gerät erkannt (nach Blacklist/Replug) |
| Gruppen | User in `plugdev` und `video` |
| `/etc/modprobe.d/blacklist-rtl-dvb.conf` | vorhanden |
| journald Drop-in | `/etc/systemd/journald.conf.d/websdr.conf` |

## Betrieb

| Check | Erwartung |
|---|---|
| Relais anlegen / aktivieren | Empfang, MP3 unter `recordings/` |
| Live-Mithören | bleibt bei SQL zu hörbar |
| Status-Dashboard | Last, Temp, Netzteil, Verbindungen |
| Rufzeichen unter Konto | Titel Player „WebSDR · CALL“ |
| USB/NAS/FTP | unabhängig testbar in Speicher |
| Explorer | gleiches Fenster, ohne Security-Footer |

## Update

| Check | Erwartung |
|---|---|
| `WEBSDR_GITHUB_REPO` gesetzt | `/etc/websdr.env` |
| Status-Banner bei neuer Release | Ja → Apply, Config bleibt |
| `--check` / `--apply` CLI | wie UI |

## Player

| Check | Erwartung |
|---|---|
| Lokal `/player/` | nach Login |
| Öffentlich (FTP) | site + data + rec erreichbar |
