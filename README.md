# WebSDR

Relais-Aufzeichnung mit RTL-SDR auf dem Raspberry Pi: Multi-Kanal-NFM, MP3, JSON-Index, USB/NAS/FTP, lokale Config-UI und öffentlicher Player.

## Schnellstart (Pi / Debian)

```bash
wget https://github.com/<OWNER>/websdr/releases/latest/download/websdr-VERSION.tar.gz
tar xzf websdr-VERSION.tar.gz
cd websdr-VERSION
sudo ./install/install.sh
```

Danach im Browser: `http://<IP-des-Pi>:8088/`  
Login zunächst **Admin** / **Admin** – Passwort sofort ändern.  
Rufzeichen und Relais unter **Konto** bzw. **Relais** eintragen.

Der Installer setzt u. a. apt-Pakete, RTL-Blacklist, udev, Gruppen, journald-Limit, venv, systemd-Dienste und sudoers.

## Update

In der Config-UI (Status) erscheint ein Hinweis, wenn auf GitHub eine neuere Release liegt. Mit **Jetzt aktualisieren** wird sie nach Bestätigung geladen und eingespielt (Config, Passwörter und Aufnahmen bleiben erhalten).

Optional Konsole:

```bash
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --check
~/websdr/venv/bin/python ~/websdr/bin/websdr_update.py --apply
```

Setze `WEBSDR_GITHUB_REPO=owner/websdr` (Installer schreibt das nach `/etc/websdr.env`, wenn die Variable beim Install gesetzt war).

## Entwickler

- Code: `pi/` → Laufzeit `~/websdr/bin/`
- Player: `site/`
- Beispiel-Config: `config.example.json` (keine Secrets committen)
- OS-Dateien: `packaging/`

```bash
# Release lokal packen
./install/pack-release.sh   # falls vorhanden, sonst CI
```

## Lizenz / Hinweise

Amateurfunk-Projekt. Keine Passwörter, FTP-Zugänge oder private IPs ins Repository.
