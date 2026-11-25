# Projektbeschreibung: WebSDR

Arbeitsdokument – wird schrittweise abgearbeitet.  
**Verwandt:** [README.md](README.md) · [DOKU.md](DOKU.md) · [TESTS.md](TESTS.md)

---

## 1. Projektziel

Automatische Aufzeichnung von Amateurfunk-Relais (NFM) auf einem Raspberry Pi mit einem USB-SDR. Mehrere Relais gleichzeitig, MP3 + JSON-Metadaten + Waveform, Upload auf Speicherziele, öffentliche Player-Seite und lokale Konfigurationswebseite.

**Erweiterung, keine Neuentwicklung:** Bestehende, funktionierende Komponenten bleiben. Vor jeder größeren Änderung den vorhandenen Code analysieren.

---

## 2. Hardware und Rahmen

| Komponente | Vorgabe |
|---|---|
| Rechner | Raspberry Pi (3B+ oder neuer empfohlen) |
| SDR | RTL-SDR-kompatibel (z. B. RTL2832U / R820T) |
| Band / Modulation | typisch 2 m, NFM (konfigurierbar) |
| Formate | MP3, JSON, Waveform-JSON |
| Öffentliche Seite | optional per FTPS |
| Konfig-Web | lokal auf dem Pi (Flask, Auth) |

Ressourcen schonen (Pi 3B+). Interne Zeiten **UTC**, Anzeige Ortszeit. Keine Datenbank, keine Tracking-Dienste.

**Branding:** Produktname **WebSDR**. Rufzeichen des Betreibers konfigurierbar (`station_callsign`), kein festes Callsign im Quelltext.

---

## 3. Verbindliche Vorgaben

| Bereich | Vorgabe |
|---|---|
| Relaisanzahl | konfigurierbar |
| Speicherung | JSON / Dateien, keine DB |
| USB / NAS / FTP | jeweils unabhängig aktivierbar |
| Lokaler Player | global unabhängig aktivierbar |
| SD-Karte | geschützter Zwischenspeicher; Stopp/Wiederanlauf |
| Passwortschutz | ohne eigene Benutzerdatenbank |
| Theme | System / Hell / Dunkel; Standard = System |
| Kommentare | Deutsch |

---

## 4. Kernfunktionen

- Multi-Kanal-Empfang (`pi/multi_rx.py`)
- Config-UI, Live-Mithören, Marks/ZIP
- FTPS/USB/NAS-Upload, Site-Sync, Index
- systemd: `websdr-multi-rx`, `websdr-upload`, `websdr-web`
- Installer + Update per GitHub-Release (Bestätigung in der UI)

---

## 5. Open-Source / GitHub

- Repo-Name: **websdr**
- Keine Secrets, privaten IPs oder Betreiber-Zugangsdaten im Repository
- Examples: `config.example.json`, `ftp.example.json`, `nas.example.json`
- Release-Assets per GitHub Actions (`v*`-Tags)
