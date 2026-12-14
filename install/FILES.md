# Pflichtinhalte für Install / Release

Diese Dateien müssen im Git und im Release-`tar.gz` liegen:

| Pfad | Zweck |
|------|--------|
| `VERSION` | Semver (eine Zeile) |
| `requirements.txt` | pip |
| `config.example.json` | Erst-Config |
| `ftp.example.json` | FTP-Vorlage |
| `nas.example.json` | NAS-Vorlage |
| `pi/` | Laufzeitcode → `~/websdr/bin/` |
| `pi/websdr_update.py` | Update-Check/Apply |
| `pi/websdr_update_apply.sh` | sudo Apply (inkl. DB-Snapshot vor dem Update) |
| `pi/db.py` | SQLite-Katalog (Aufnahmen, Zustellstatus, Index-Merkliste, Archiv-Katalog) |
| `pi/callsign_search.py` | Rufzeichen-Rekonstruktion/Query-Expansion für Transkript-Suche |
| `pi/db_migrate.py` | Einmal-Migration, Layout-Umstellung (`relay/tag`), Neuaufbau aus Dateien |
| `pi/db_backup.py` | DB-Snapshots (lokal + USB/NAS), Restore, Auto-Heilung |
| `pi/backup_schedule.py` | Zeitplan für DB+Config-Sicherung (Uhrzeiten/Tage, Telegram) |
| `pi/db_tools.py` | CLI: `status`, `check`, `backup`, `list`, `restore`, `rebuild`, `migrate` |
| `pi/web_config/` | Config-UI |
| `site/` | Player |
| `install/install.sh` | Neuinstallation |
| `install/install-whisper.sh` | whisper.cpp: Binary (armhf-Build / arm64+amd64-Prebuild), Wrapper, ggml-Modelle `base`+`small`+`tiny` |
| `install/install-websdr.sh` | Bootstrap (wget → Release laden → `install.sh`); Release-Artefakt gleicher Name |
| `packaging/websdr-display-autodetect.sh` | Einmalige Display-Erkennung nach Install-Neustart |
| `packaging/systemd/websdr-display-autodetect.service` | Oneshot-Unit dafür |
| `pi/touchdisplay/probe_display.py` | I2C-Probe FT6336U |
| `packaging/` | systemd (inkl. `websdr-display.service`), sudoers, udev, modprobe, journald |
| `packaging/setup-display-hw.sh` | Display-Hardware: apt-Pakete, SPI/I2C in `config.txt`, i2c-dev, Gruppen, udev (von Installer + Update) |
| `pi/local_panel.py` | Optional: Touchdisplay + USB-Live-Audio |
| `pi/touchdisplay/` | ST7796 / FT6336U / GUI |
| `pi/local_audio/` | ALSA Live-Wiedergabe |
| `pi/live_publish.py` | Öffentlicher Live-Push (Pi → Webspace, nur ausgehend; Encoder `lame`) |
| `pi/notify_telegram.py` | Telegram: Störungen, Auto-Neustarts, Tagesbericht (Mitternacht) |
| `pi/fan_sensor.py` | Lüfter-Drehzahl (hwmon/`cooling_fan`, Pi-5-Active-Cooler) |
| `pi/storage_ram_swap.sh` | Swap aus; bei ≥3 GiB RAM 1G-tmpfs `/mnt/websdr-ram`, sonst SD-Aufnahmen (Install + Update) |
| `pi/sd_notify.py` | systemd READY/WATCHDOG für Dauer-Dienste |
| `packaging/systemd/websdr-*.service` | Units mit `Type=notify` + `WatchdogSec` (Install + Update) |
| `site/live-ingest.php`, `site/live-stream.php`, `site/live/.htaccess` | Webspace-Seite des Live-Push (Annahme, Dauerstream, Schutz) |
| `site/live.js`, `site/spectrum.js`, `site/live.css` | Player: Live, Mix, Spektrum |
| `docs/ideen-failover-zwilling.md`, `docs/ideen-transkript.md` | Ideen-Notizen (nicht implementiert) |
| `.github/workflows/release.yml` | Release-CI |
| `docs/manual-de.md` | Bedienungsanleitung DE (Markdown) |
| `docs/manual-en.md` | User manual EN (Markdown) |
| `docs/build-pdf.sh` | PDF-Erzeugung beim Release |

Beim Release zusätzlich als Artefakt: `websdr-handbuch-<V>-de.pdf`, `websdr-manual-<V>-en.pdf`.

**Nicht** im Release (gitignore / Exclude): `EINRICHTUNG.md`, `pi/config.json`, `pi/sdr_config.env`, `auth.json`, `ftp.json`, `nas.json`, `telegram.json`, `recordings/`, `logs/`, `venv/`, `.git`.

Laufzeit-Sidecars (Admin, Backup/Export): `config.json`, `ftp.json`, `nas.json`, `telegram.json`, `auth.json`, `local_audio_state.json`. Logos separat unter `backup/branding/`.
