# WebSDR

Relais-Aufzeichnung mit RTL-SDR, HackRF und weiteren SoapySDR-Geräten: Multi-Kanal-NFM, parallel mehrere Empfänger, MP3, JSON-Index, USB/NAS/FTP, lokale Config-UI und öffentlicher Player.

Optional: **Transcript** (Windows/Linux GUI und Linux-CLI) – Spracherkennung der Aufnahmen auf dem PC (GPU/CPU) statt auf dem Pi; Queue und Ergebnisse laufen über den Pi, Audio von NAS/USB. Fertigpakete liegen bei den [GitHub-Releases](https://github.com/DK8DE/websdr/releases) als `Transcript-…` / `Transcript-cli-…`. Funktionen: siehe Bedienungsanleitung (Kapitel 21).

Läuft **im Prinzip auf jedem Linux-PC mit Debian/Ubuntu** (apt), nicht nur auf dem Raspberry Pi. **Empfohlen: Raspberry Pi 5 mit 4 GB RAM** (Ramdisk, SD-Schonung); Mindestvoraussetzung ab Modell **3B**.

---

## Voraussetzungen (Raspberry Pi)

| | |
|---|---|
| Hardware | **Empfohlen: Raspberry Pi 5 mit 4 GB RAM** – dann richtet die Installation eine Ramdisk ein und schont die microSD. Mindest: Pi **3B oder neuer** (mit weniger als 3 GiB RAM laufen Aufnahmen auf der SD). microSD (mind. 8 GB, besser 16 GB+), Netzteil, SDR-Stick (z. B. RTL-SDR) |
| Betriebssystem | **Raspberry Pi OS (Legacy) Lite** (64-bit oder 32-bit), ohne Desktop |
| Netzwerk | LAN und/oder WLAN, damit der Pi erreichbar ist |
| PC zum Einrichten | Windows/macOS/Linux zum Schreiben der SD-Karte |

Auf einem normalen Debian-/Ubuntu-PC entfallen die Schritte mit Image und Rufus – dort reicht ein aktuelles System mit `apt`, dann ab Abschnitt [Software installieren](#4-software-installieren).

---

## 1. Betriebssystem herunterladen

1. Öffne die offizielle Download-Seite:  
   [https://www.raspberrypi.com/software/operating-systems/](https://www.raspberrypi.com/software/operating-systems/)
2. Wähle **Raspberry Pi OS (Legacy) Lite** (ohne Desktop – schlank und stabil für Dauerbetrieb).
3. Lade das Image herunter (`.img.xz` / `.zip`).

---

## 2. Image auf die microSD schreiben

1. Lade **Rufus** (Windows): [https://rufus.ie/de/](https://rufus.ie/de/)  
   (Alternativen: Raspberry Pi Imager, balenaEtcher.)
2. Stecke die microSD in den PC.
3. Starte Rufus:
   - **Gerät:** deine microSD wählen
   - **Boot-Auswahl / Image:** die heruntergeladene Raspberry-Pi-OS-Datei auswählen
4. Start → Image schreiben (alle Daten auf der Karte gehen verloren).
5. Karte auswerfen und in den Raspberry Pi stecken.

---

## 3. Raspberry Pi einrichten (Netzwerk & Zugang)

1. Pi einschalten (Netzteil + ggf. Ethernet).
2. Beim **ersten Start** ggf. Benutzer anlegen (wie vom Image vorgegeben).
3. Mit Monitor/Tastatur **oder** per SSH auf den Pi gehen.
4. Netzwerk einrichten mit:

```bash
sudo raspi-config
```

Unter **System Options** bzw. **Network Options**:

- **LAN (Ethernet):** oft reicht Stecken des Kabels; ggf. Hostname setzen.
- **WLAN:** SSID und Passwort eintragen.

IP-Adresse merken bzw. anzeigen:

```bash
hostname -I
```

Beispiel: `192.168.0.41` – diese Adresse brauchst du später im Browser.

Optional: feste IP im Router (DHCP-Reservierung) oder in `raspi-config` / NetworkManager setzen, damit die Adresse stabil bleibt.

---

## 4. Software installieren

Auf dem Pi (SSH oder Terminal) Bootstrap laden und starten – Version, Download, Entpacken und Installer laufen automatisch:

```bash
wget -O install-websdr.sh https://github.com/DK8DE/websdr/releases/latest/download/install-websdr.sh && chmod +x install-websdr.sh && sudo ./install-websdr.sh
```

Noch nicht im letzten Release? Dann von `main`:

```bash
wget -O install-websdr.sh https://raw.githubusercontent.com/DK8DE/websdr/main/install/install-websdr.sh && chmod +x install-websdr.sh && sudo ./install-websdr.sh
```

Feste Version (optional, Nummer von der [Releases-Seite](https://github.com/DK8DE/websdr/releases)):

```bash
sudo ./install-websdr.sh 1.2.10
```

Der Installer richtet u. a. ein:

- apt-Pakete (Python, RTL-SDR, HackRF/SoapySDR, …)
- udev-Regeln und RTL-Kernel-Blacklist
- Benutzergruppen, Mount-Punkte, journald-Limit
- Swap dauerhaft aus; bei **≥ 3 GiB RAM** 1 GB-Ramdisk `/mnt/websdr-ram` als Aufnahme-Zwischenspeicher (SD-Schonung; undelivered Aufnahmen sind bei Reboot weg – USB/NAS/FTP sind die Ablage). Bei **weniger als 3 GiB RAM** keine Ramdisk – Aufnahmen laufen unter `~/websdr/recordings` auf der SD-Karte
- Python-venv unter `~/websdr/`
- systemd-Dienste und sudoers
- bei Bedarf `ftp.json` / `nas.json` aus den Beispielen

Am Ende erscheint die URL der Config-UI, z. B. `http://192.168.0.41:8088/`.

---

## 5. Webseite aufrufen und einrichten

1. Im Browser öffnen: **`http://<IP-des-Pi>:8088/`**  
   (HTTP, nicht HTTPS.)
2. Login zunächst: **Admin** / **Admin** – **Passwort sofort ändern** (Konto).
3. Nacheinander konfigurieren:

| Tab | Was tun |
|-----|---------|
| **SDR** | Angeschlossene Empfänger wählen, Frequenz/Modulation/Gain setzen, speichern |
| **Speicher** | USB-Stick und/oder NAS/FTP für Aufnahmen und Index einrichten |
| **Relais** | Relais/Kanäle anlegen (Name, Frequenz, …), die aufgezeichnet werden sollen |
| **Konto** | Rufzeichen, Passwort, ggf. Sprache |

Danach Dienste laufen lassen; Status und Player über die UI prüfen.

---

## Update

Nach dem Login prüft die Config-UI einmal pro Session das neueste GitHub-Release.  
Hinweise erscheinen auf der **Status**-Seite und im Tab **Update** (Changelog, erneut prüfen, einspielen).  
Mit Bestätigung wird das Release-`tar.gz` geladen und eingespielt (Config, Passwörter und Aufnahmen bleiben erhalten). Bestehende Installationen unter `~/aufzeichnen` werden ebenfalls unterstützt.

Optional Konsole:

```bash
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --check
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --apply
```

Update-Repo: `WEBSDR_GITHUB_REPO` in `/etc/websdr.env` (Default `DK8DE/websdr`).  
Release erzeugen: Tag `vX.Y.Z` pushen → GitHub Actions baut parallel das Pi-`tar.gz`,
die Windows-**Transcript**-GUI und Linux-GUI (`Transcript-….tar.gz`) sowie die Linux-CLI (`Transcript-cli-….tar.gz`).

---

## Bedienungsanleitung

- Deutsch: [`docs/manual-de.md`](docs/manual-de.md)
- English: [`docs/manual-en.md`](docs/manual-en.md)
- Beim Release auch als PDF (`websdr-handbuch-…-de.pdf` / `websdr-manual-…-en.pdf`)
- PDF lokal: `./docs/build-pdf.sh` (Docker + Pandoc)

---

## Entwickler

- Code: `pi/` → Laufzeit `~/websdr/bin/`
- Player: `site/`
- Beispiel-Config: `config.example.json`
- OS-Dateien: `packaging/`
- Pflichtliste: `install/FILES.md`
- Handbücher: `docs/`

```powershell
# GitHub-Release (Windows): VERSION bump + Tag + Push → Actions baut
.\install\release.ps1              # Patch 1.1.2 → 1.1.3
.\install\release.ps1 -Bump minor
.\install\release.ps1 -Version 1.2.0
.\install\release.ps1 -TagOnly     # nur Tag für aktuelle VERSION
.\install\release.ps1 -DryRun
```

```bash
# Release lokal packen (ohne GitHub)
./install/pack-release.sh
```

---

## Transcript CLI (Linux, ohne GUI)

Dieselbe Config wie die GUI: `~/.config/Transcript/transcript_gui.json`. Fehlt die Config, melden `run`/`status`, dass zuerst `setup` nötig ist.

Aus dem Repo:

```bash
pip install -r tools/transcript_gui/requirements-cli.txt
python -m tools.transcript_gui.cli setup   # Textual-TUI (Pis, User/PW, Engine)
python -m tools.transcript_gui.cli run     # Live-Log; Ctrl+C = Stop
python -m tools.transcript_gui.cli status
```

Release-Pakete (GitHub Actions / `tools/transcript_gui/build_linux_cli.sh`):

| Datei | Ziel |
|---|---|
| `Transcript-cli-…-linux-x64.tar.gz` | Intel/AMD-PC (`x86_64`) |
| `Transcript-cli-…-linux-arm64.tar.gz` | Pi mit **64-bit**-OS (`getconf LONG_BIT` = 64) |
| `Transcript-cli-…-linux-armv7.tar.gz` | Pi mit **32-bit**/armhf – auch wenn `uname -m` = `aarch64`; portabel: venv + optional `./build-whisper.sh` |

Start (ohne `sudo`): `./Transcript-cli.sh setup|run|status`

---

## Lizenz

Copyright © DK8DE und Mitwirkende.

Dieses Projekt steht unter der **Apache License 2.0**:  
[https://www.apache.org/licenses/LICENSE-2.0](https://www.apache.org/licenses/LICENSE-2.0)

Vollständiger Lizenztext: Datei [`LICENSE`](LICENSE).
