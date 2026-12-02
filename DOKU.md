# Technische Dokumentation – WebSDR

Stand: Software `websdr` (siehe `VERSION`)  
Verwandt: [PROJEKT.md](PROJEKT.md) · [README.md](README.md) · [TESTS.md](TESTS.md)

Diese Datei soll eine **Neuinstallation** und den laufenden Betrieb ohne Rätselraten ermöglichen.

---

## 1. Architektur

```
Raspberry Pi
├── websdr-multi-rx.service
│     SDR (rtl-sdr) → IQ → Kanalisierung → NFM → Squelch → MP3/Waveform/Index
│     + Live-Hub :8090 (nur localhost)
│     + SD-Wache (sd_guard)
├── websdr-upload.service
│     Zustellung: FTP/FTPS und/oder USB und/oder NAS
│     sync site/ + index→data/; Retention; upload_state.json
├── websdr-web.service :8088
│     Flask: Config-UI, Auth, Live-Proxy, lokaler Player /player/, APIs
├── websdr-net-rollback.timer/.service
│     120 s Netz-Bestätigung → sonst NM-Restore
└── Dateien unter ~/websdr/

Extern (optional)
└── https://<deine-domain>/websdr/   (FTPS-Spiegel von site/ + data/ + rec/)
```

**Prinzip:** SD ist Zwischenspeicher; dauerhaft USB/NAS/FTP. Öffentlicher und lokaler Player nutzen dieselbe `site/`-UI.

---

## 2. Installation

Siehe [README.md](README.md). Bootstrap: `install/install-websdr.sh` (wget vom Release); Installer: `sudo ./install/install.sh`  
setzt Pakete, RTL-Blacklist, udev, Gruppen, journald, venv, Units, sudoers.

---

## 3. Update

Nach Login einmal pro Session: GitHub `releases/latest` prüfen.  
Web-UI: Banner auf **Status**, Details/Changelog/Apply im Tab **Update**.  
CLI: `websdr_update.py --check` / `--apply`.  
Repo: `/etc/websdr.env` → `WEBSDR_GITHUB_REPO` (Default `DK8DE/websdr`).  
Artefakt: Release-`tar.gz` (nicht `git pull` auf dem Pi). Bestehende Homes `~/websdr` und `~/aufzeichnen` werden erkannt.

---

## 4. Pfade

| Pfad | Rolle |
|---|---|
| `~/websdr/bin/` | Python-Module |
| `~/websdr/site/` | Player-UI |
| `~/websdr/config.json` | Konfiguration (nicht im Git) |
| `~/websdr/ftp.json` / `nas.json` / `auth.json` | Secrets (600) |
| `~/websdr/venv/` | Python-venv |
| `/mnt/websdr-usb`, `/mnt/websdr-nas` | Mounts |
| `/etc/sudoers.d/websdr` | Whitelist |
| `/etc/websdr.env` | Web-Secret, GitHub-Repo |

---

## 5. Pakete / Libs

`rtl-sdr`, `python3`+venv, Flask/Werkzeug/numpy/pyrtlsdr, `cifs-utils`, `lame`, `exfatprogs`, NetworkManager.

---

## 6. Rufzeichen

Config-Feld `station_callsign` (Web-UI → Konto). Player-Titel: „WebSDR · CALL“ oder nur „WebSDR“. Wird als `index/station.json` / FTP `data/station.json` veröffentlicht.
