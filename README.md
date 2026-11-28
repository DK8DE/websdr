# WebSDR

Relais-Aufzeichnung mit RTL-SDR und optional HackRF auf dem Raspberry Pi: Multi-Kanal-NFM, parallel mehrere Empfänger für verschiedene Bereiche, MP3, JSON-Index, USB/NAS/FTP, lokale Config-UI und öffentlicher Player.

## Schnellstart (Pi / Debian)

```bash
wget https://github.com/DK8DE/websdr/releases/latest/download/websdr-VERSION.tar.gz
tar xzf websdr-VERSION.tar.gz
cd websdr-VERSION
sudo ./install/install.sh
```

Danach im Browser: `http://<IP-des-Pi>:8088/`  
Login zunächst **Admin** / **Admin** – Passwort sofort ändern.  
Rufzeichen und Relais unter **Konto** bzw. **Relais** eintragen.

Der Installer setzt u. a. apt-Pakete, RTL-Blacklist, udev, Gruppen, journald-Limit, venv, systemd-Dienste, sudoers und legt bei Bedarf `ftp.json`/`nas.json` aus den Examples an.  
Update-Repo: `WEBSDR_GITHUB_REPO` in `/etc/websdr.env` (Default `DK8DE/websdr`).

## Update

Nach dem Login prüft die Config-UI einmal pro Session das neueste GitHub-Release.  
Hinweise erscheinen auf der **Status**-Seite und im Tab **Update** (Changelog, erneut prüfen, einspielen).  
Mit Bestätigung wird das Release-`tar.gz` geladen und eingespielt (Config, Passwörter und Aufnahmen bleiben erhalten). Bestehende Installationen unter `~/aufzeichnen` werden ebenfalls unterstützt.

Optional Konsole:

```bash
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --check
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --apply
```

Release erzeugen: Tag `vX.Y.Z` pushen → GitHub Actions baut das Paket.

## Entwickler

- Code: `pi/` → Laufzeit `~/websdr/bin/`
- Player: `site/`
- Beispiel-Config: `config.example.json`
- OS-Dateien: `packaging/`
- Pflichtliste: `install/FILES.md`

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

## Lizenz / Hinweise

Amateurfunk-Projekt. Keine Passwörter, FTP-Zugänge oder private IPs ins Repository.
