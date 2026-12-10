# WebSDR – Bedienungsanleitung

Für Einsteiger: vom ersten Start bis zur täglichen Nutzung. Jede Seite der Config-Oberfläche, jedes Häkchen und jedes Eingabefeld wird erklärt.

Copyright © DK8DE und Mitwirkende · Apache License 2.0

---

## Inhaltsverzeichnis

1. [Was ist WebSDR?](#1-was-ist-websdr)
2. [Einrichtung (Installation)](#2-einrichtung-installation)
3. [Erste Anmeldung und Oberfläche](#3-erste-anmeldung-und-oberfläche)
4. [Empfohlene Reihenfolge beim ersten Mal](#4-empfohlene-reihenfolge-beim-ersten-mal)
5. [Status](#5-status)
6. [SDR](#6-sdr)
7. [Relais](#7-relais)
8. [Speicher](#8-speicher)
9. [Webplayer](#9-webplayer)
10. [Display](#10-display) (inkl. [Hardware / Kauf-Links](#empfohlenes-display-hardware))
11. [Dienste](#11-dienste)
12. [Netzwerk](#12-netzwerk)
13. [Uhrzeit](#13-uhrzeit)
14. [Sicherung](#14-sicherung)
15. [Update](#15-update)
16. [Protokolle](#16-protokolle)
17. [Konto](#17-konto)
18. [Öffentlicher Player](#18-öffentlicher-player)
19. [Touchdisplay bedienen](#19-touchdisplay-bedienen)
20. [Tipps & Störungen](#20-tipps--störungen)
21. [Transcript](#21-transcript)

---

## 1. Was ist WebSDR?

WebSDR ist eine Software für den Raspberry Pi (oder einen Linux-PC), die Amateurfunk-Relais über SDR-Sticks empfängt.

Sie kann:

- **aufzeichnen** (MP3), wenn jemand spricht (Rauschsperre / Squelch)
- **live mithören** im Browser oder am lokalen USB-Lautsprecher / Touchdisplay
- Aufnahmen auf **USB-Stick**, **NAS** und/oder **FTP-Server** legen
- einen **Player** im Web anbieten
- optional **Transkripte** (Text zur Aufnahme) – lokal auf dem Pi oder remote mit **Transcript** (Kapitel 21)

### Wichtig für Einsteiger: Mithören ohne Speicherziel

Du brauchst **kein** USB, NAS oder FTP, um live mitzuhören.

- Ohne Speicherziel läuft der Empfang im **Nur-Live-Modus**: Web und Display können mithören, es werden aber **keine Aufnahmen** gespeichert.
- Sobald du mindestens ein Speicherziel aktivierst, werden Aufnahmen wieder abgelegt und weitergereicht.

Das steht auch unter **Speicher** als Hinweis, wenn gerade kein Ziel aktiv ist.

### Warum mehrere SDR-Sticks?

Ein einzelner RTL-SDR deckt nur einen begrenzten Frequenzbereich um seine Centerfrequenz ab (abhängig von der Abtastrate).

Beispiele:

| Situation | Lösung |
|---|---|
| 2‑m- und 70‑cm-Relais **gleichzeitig** aufnehmen | Zwei Sticks: einer auf ~145 MHz, einer auf ~430 MHz |
| Viele Kanäle weit auseinander | Mehrere Empfänger, Relais dem passenden Stick zuweisen |
| Zwei gleiche RTL-Sticks | Geht – Zuordnung über Treiber und Geräteindex |

Unter **SDR** legst du Empfänger an, unter **Relais** wählst du pro Kanal den Empfänger.

---

## 2. Einrichtung (Installation)

Dieser Abschnitt entspricht der Installationsanleitung in der `README.md`.

Läuft **im Prinzip auf jedem Linux-PC mit Debian/Ubuntu** (apt), nicht nur auf dem Raspberry Pi. **Empfohlen: Raspberry Pi 5 mit 4 GB RAM** (Ramdisk, SD-Schonung); Mindestvoraussetzung ab Modell **3B**.

### Voraussetzungen (Raspberry Pi)

| | |
|---|---|
| Hardware | **Empfohlen: Raspberry Pi 5 mit 4 GB RAM** – dann richtet die Installation eine Ramdisk ein und schont die microSD. Mindest: Pi **3B oder neuer** (mit weniger als 3 GiB RAM laufen Aufnahmen auf der SD). microSD (mind. 8 GB, besser 16 GB+), Netzteil, SDR-Stick (z. B. RTL-SDR) |
| Betriebssystem | **Raspberry Pi OS (Legacy) Lite** (64-bit oder 32-bit), ohne Desktop |
| Netzwerk | LAN und/oder WLAN, damit der Pi erreichbar ist |
| PC zum Einrichten | Windows/macOS/Linux zum Schreiben der SD-Karte |

Auf einem normalen Debian-/Ubuntu-PC entfallen die Schritte mit Image und Rufus – dort reicht ein aktuelles System mit `apt`, dann ab Abschnitt [Software installieren](#24-software-installieren).

### 2.1 Betriebssystem herunterladen

1. Öffne die offizielle Download-Seite:  
   [https://www.raspberrypi.com/software/operating-systems/](https://www.raspberrypi.com/software/operating-systems/)
2. Wähle **Raspberry Pi OS (Legacy) Lite** (ohne Desktop – schlank und stabil für Dauerbetrieb).
3. Lade das Image herunter (`.img.xz` / `.zip`).

### 2.2 Image auf die microSD schreiben

1. Lade **Rufus** (Windows): [https://rufus.ie/de/](https://rufus.ie/de/)  
   (Alternativen: Raspberry Pi Imager, balenaEtcher.)
2. Stecke die microSD in den PC.
3. Starte Rufus:
   - **Gerät:** deine microSD wählen
   - **Boot-Auswahl / Image:** die heruntergeladene Raspberry-Pi-OS-Datei auswählen
4. Start → Image schreiben (alle Daten auf der Karte gehen verloren).
5. Karte auswerfen und in den Raspberry Pi stecken.

### 2.3 Raspberry Pi einrichten (Netzwerk & Zugang)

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

### 2.4 Software installieren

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
- Swap aus; bei **≥ 3 GiB RAM** Ramdisk `/mnt/websdr-ram` für Aufnahmen, bei **weniger als 3 GiB** Aufnahmen auf der SD unter `~/websdr/recordings` (wird bei Install/Update anhand von `/proc/meminfo` gesetzt)
- Python-venv unter `~/websdr/`
- systemd-Dienste und sudoers
- bei Bedarf `ftp.json` / `nas.json` aus den Beispielen

Am Ende erscheint die URL der Config-UI, z. B. `http://192.168.0.41:8088/`.

### 2.5 Webseite aufrufen und einrichten

1. Im Browser öffnen: **`http://<IP-des-Pi>:8088/`**  
   (HTTP, nicht HTTPS.)
2. Login zunächst: **Admin** / **Admin** – **Passwort sofort ändern** (Konto).
3. Nacheinander konfigurieren (Details in den folgenden Kapiteln):

| Tab | Was tun |
|-----|---------|
| **SDR** | Angeschlossene Empfänger wählen, Gain usw. setzen, speichern |
| **Speicher** | USB und/oder NAS/FTP – oder bewusst ohne Ziel nur Live mithören |
| **Relais** | Relais/Kanäle anlegen |
| **Konto** | Rufzeichen, Passwort, ggf. Sprache |

Danach Dienste laufen lassen; Status und Player über die UI prüfen.

---

## 3. Erste Anmeldung und Oberfläche

### Login

| Element | Wirkung |
|---|---|
| Benutzername / Passwort | Standard nach Installation: **Admin** / **Admin** |
| Anmelden | Öffnet die Config-UI |

### Kopfzeile (eingeloggt)

| Element | Wirkung |
|---|---|
| Logo / Marke | Zurück zur Status-Seite |
| **DE \| EN** | Sprache der Oberfläche |
| Sonnen-/Mond-Symbol | Design: Auto → Hell → Dunkel |
| Power-Taste | Dialog: Abbrechen / Neustart / Ausschalten des Raspberry Pi |
| Menü-Button (Handy) | Öffnet/schließt das Hauptmenü |

### Hauptmenü

Status · SDR · Relais · Speicher · Webplayer · Display · Dienste · Netzwerk · Uhrzeit · Sicherung · Player · Protokolle · Update · Konto

**Player** öffnet den Abspieler in einem neuen Tab.

Gelber Banner „Neustart nötig“: Empfang noch mit alten Werten – Button startet den Empfangsdienst neu.

---

## 4. Empfohlene Reihenfolge beim ersten Mal

1. **Konto** – Passwort ändern, Rufzeichen setzen  
2. **Uhrzeit** – Zeitzone + NTP (für korrekte Dateinamen)  
3. **SDR** – Stick(s) hinzufügen und aktivieren  
4. **Relais** – Kanäle anlegen, Empfänger zuweisen  
5. **Speicher** – Ziel(e) oder bewusst nur Live  
6. **Dienste** – Empfang starten, Autostart prüfen  
7. **Status** – Live-Mithören testen  
8. optional **Webplayer** (HTTPS-URL, Live, Kennwort, Domain-Freigaben, Embeds), Display, Netzwerk, Sicherung  

---

## 5. Status

Die Seite aktualisiert sich von selbst (ohne Reload).

### Betrieb (Kacheln)

| Anzeige | Bedeutung |
|---|---|
| Multi-RX / Empfang | Zustand des Empfangsdienstes (`active` = läuft) |
| Aktive Relais | Anzahl Ein-/Ausgänge |
| Aufnahmen gesamt / heute | Anzahl MP3s |
| SD frei | Freier / gesamter Platz auf der System-SD |
| USB / NAS frei | Nur sichtbar, wenn das Ziel aktiv ist |
| SD-Wache | OK, Warnung oder Speicherstopp |
| Display | **Aktiv**, **Standby** oder aus |
| Center / Abtastrate | Aktuelle Empfangsparameter |

### Live-Mithören

Pro Relais eine Zeile:

| Element | Wirkung |
|---|---|
| Name / Frequenz / ID | Welcher Kanal |
| Badge OPEN/CLOSE | Träger gerade da? (Live ohne Hang) |
| Pegelbalken | Signalstärke relativ zur Schwelle |
| Haken **Rauschsperre** | **An:** nur hörbar bei offenem Träger (sofort stumm, wenn Träger weg). **Aus:** auch Rauschen durchgehend |
| Button **Mithören** / **Stopp** | Stream im Browser starten/stoppen |

Live funktioniert auch **ohne** USB/NAS/FTP.

### Raspberry Pi

| Anzeige | Bedeutung |
|---|---|
| Last 1/5/15 min | CPU-Last (Balken) |
| CPU-Temperatur | °C |
| RAM | Frei / gesamt und Belegung |
| Laufzeit | Seit Boot |
| Netzteil | OK / nicht OK (Unterspannung) |
| Zeitsync | Badge OK oder „nein“ – Link zu Uhrzeit |
| IP / OS / Software | Identifikation |

### Speicher & Warteschlange

Schwellen der SD-Wache, freier Platz USB/NAS, letzte Aufnahme, Tabelle offener Upload-Jobs (USB/NAS/FTP). Reihenfolge der Zustellung: typisch USB → NAS → FTP (je nach aktivierten Zielen).

### Transkripte (wenn Dienst aktiv)

Zähler, laufende Jobs mit Fortschritt, Warteliste, Fehler/Übersprungen; Aktionen erneut / verwerfen / als Müll. Steuerung unter **Dienste**.

### Verbindungen

| Zeile | Bedeutung |
|---|---|
| SDR, USB, NAS, FTP, Zeitserver, Player | Ziel/Funktion: OK / aus / Fehler + Detail |
| Datenbank | SQLite-Katalog: Größe, Anzahl Aufnahmen, Alter der letzten Sicherung. **Fehler**, wenn die Prüfung fehlschlägt, die letzte Sicherung scheiterte oder älter als 3 Tage ist (Kapitel 14) |
| Display | Touchdisplay angebunden? Aktiv/Standby/Fehler |
| Lokal-Audio | USB-Soundkarte bereit? |
| Dienst Empfang / Upload / Web / Display | systemd: läuft? Autostart an/aus? |

---

## 6. SDR

Hier verwaltest du die Empfänger-Hardware.

### Warum mehrere Empfänger?

Siehe [Abschnitt 1](#1-was-ist-websdr): z. B. **2 m und 70 cm gleichzeitig**. Jeder Stick hat eine Centerfrequenz und eine Bandbreite; Relais weit außerhalb fallen raus. Mit zwei Sticks teilst du die Bänder auf.

### Pro Empfänger

| Element | Wirkung |
|---|---|
| Haken **Aktiv** | Empfänger wird benutzt |
| **Gerät** | Auswahl aus erkannten Sticks (Treiber, Index, Seriennummer) |
| **Hardware-Offset** (kHz) | Grober LO-Versatz (z. B. Upconverter), nicht der Quarzfehler |
| **PPM** | Feinkorrektur des Quarzfehlers – **pro Empfänger/Stick** (siehe unten) |
| **Gain** (dB) | Gesamtempfindlichkeit (RTL u. ä.) |
| **LNA / VGA / Amp** | Gain-Stufen bei HackRF u. ä. |
| **Abtastrate** (Hz) | IQ-Rate – bestimmt die nutzbare Bandbreite um die Centerfrequenz |
| **Blocklänge** (ms) | Verarbeitungsblock |
| **Center-Modus** | **Automatisch** aus den Relais dieses Empfängers, oder **Manuell** |
| **Center manuell** (MHz) | Nur bei manuellem Modus |
| **Speichern** | In Config schreiben |
| **PPM automatisch** | Misst Träger an den Relais-QRGs und setzt PPM (RTL-SDR; siehe unten) |
| **Empfänger löschen** | Entfernen (mit Nachfrage) |

### Frequenzkorrektur (PPM)

Jeder Stick hat einen etwas anderen Quarz. Im Wasserfall wirken Relais dann leicht verschoben, NF kann „kratzen“ oder am Kanalrand liegen.

| Vorgehen | Wirkung |
|---|---|
| **PPM** manuell | Ganzzahl eingeben (typisch 0…±100; ältere DX-Patrol oft ~26), speichern, Empfang neu starten |
| **PPM automatisch** | Empfang wird kurz gestoppt; bekannte Relais-QRGs dieses Empfängers werden gemessen; PPM wird geschrieben und der Empfang neu gestartet |

Hinweise:

- Korrektur gilt **pro Empfänger** – bei zwei Sticks getrennt kalibrieren.
- Bei **PPM automatisch** sollte mindestens ein Relais gerade senden (klarer Träger). Ohne Signal bricht die Messung ab.
- Die Korrektur läuft weich über die LO-Frequenz (auch Tuner ohne Hardware-PPM, z. B. FC0013).
- Nach dem Speichern bzw. nach Auto-Kalibrierung den Wasserfall kurz gegenprüfen; bei Bedarf PPM um wenige Einheiten nachziehen.

### Empfänger hinzufügen

| Element | Wirkung |
|---|---|
| Gerät wählen | Nur noch freie / erkannte Geräte |
| Hinzufügen | Neuen Empfänger-Block anlegen |

Wenn der Empfang läuft, kann das Hinzufügen gesperrt sein – Empfang kurz stoppen.

### Audio / Aufnahme-Qualität (unten)

| Element | Wirkung |
|---|---|
| Audio-Abtastrate | Abtastrate der NF (typisch 16000) |
| MP3-Bitrate | Qualität/Größe der Aufnahmen |
| **Datei splitten nach (Minuten)** | Lange Durchgänge ohne Squelch-Zu werden periodisch in neue MP3s geteilt (früher im Player). Standard **5**, **0** = aus |
| Haken **Rausch-only verwerfen** | Clips ohne echtes Signal nicht speichern |
| Speichern / Speichern & Empfang neu starten | Config schreiben; zweiter Button wendet sofort an |

---

## 7. Relais

Liste aller Kanäle; **Neu** öffnet die Bearbeitung.

### Relais bearbeiten – Stammdaten

| Element | Wirkung |
|---|---|
| **ID** | Technische Kennung (nach dem Anlegen fest) |
| **Name** | Anzeigename |
| **Frequenz** (MHz) | Empfangsfrequenz |
| **Empfänger** | Welcher SDR – leer = erster aktiver. Hier ordnest du z. B. 70‑cm-Kanäle dem 70‑cm-Stick zu |
| **Modulation** | NFM (Relais typisch), WFM, USB, LSB |
| **Bandbreite** (kHz) | Kanalfilter; leer = automatisch |
| **Kommentar** | Freitext |
| Haken **Aktiv** | Kanal wird empfangen |
| Haken **Aufzeichnen** | Bei Squelch-Open wird eine MP3 geschrieben (braucht Speicherziel) |
| Haken **Transkript Ausgabe** / **Transkript Eingabe** | Text per whisper.cpp (Laufschrift im Player). Ausgabe standardmäßig an, Eingabe aus (meist dasselbe Gespräch); globaler Dienst unter Dienste |

### Eingabe (optional)

| Element | Wirkung |
|---|---|
| Haken **Eingabe mit aufzeichnen** | Zweiter virtueller Kanal (Shift) |
| **Shift** (kHz) | Versatz der Eingabe gegenüber der Relaisfrequenz |

### Rauschsperre (Aufnahme)

| Element | Wirkung |
|---|---|
| **Schwellwert** | 0 = automatisch über Idle-Pegel; sonst fester Wert |
| **Open-Ratio** | Wie weit das Signal vom Idle entfernt sein muss zum Öffnen |
| **Hang** (s) | Wie lange die Aufnahme nach Signalende noch „offen“ bleibt (Warten auf Fortsetzung) |
| **Tail** (s) | Zusätzlicher Nachlauf am Ende |
| **Prebuffer** (s) | Audio kurz vor dem Öffnen mit in die Datei |

**Hinweis:** Hang/Tail gelten für die **Aufnahme**. Live-Mithören (Status/Display) wird beim Trägerende **sofort** stumm – kein Nachlaufen.

### Filter

| Element | Wirkung |
|---|---|
| Hochpass / Tiefpass (Hz) | NF-Band begrenzen |
| Notch (Hz, kommagetrennt) | Störpfeifen unterdrücken |

### Buttons

| Button | Wirkung |
|---|---|
| Speichern | Config schreiben |
| Speichern & Empfang neu starten | Sofort anwenden |
| Löschen | Relais entfernen |
| Zurück | Zur Liste |

---

## 8. Speicher

### Speicherziele (Haken oben)

| Haken | Wirkung |
|---|---|
| **FTP** | Aufnahmen/Index per FTP/FTPS hochladen |
| **USB** | Auf USB-Datenträger schreiben |
| **NAS** | Auf Netzwerkfreigabe (CIFS) schreiben |
| **NAS ignorieren wenn FTP ok** | NAS-Warteschlange entlasten, wenn FTP funktioniert |
| **Ziele speichern** | Haken übernehmen |

**Kein Haken gesetzt:** Nur-Live-Modus – Mithören ja, Aufnahmen nein. Gelber Hinweis auf der Seite.

### FTP

| Element | Wirkung |
|---|---|
| Host, Port, Benutzer, Passwort | Zugangsdaten |
| Remote-Verzeichnis | Zielordner auf dem Server |
| Haken **FTPS** | Verschlüsselung |
| Haken **TLS prüfen** | Zertifikat strikt prüfen |
| Haken **Passiv** | Passiveiver FTP-Modus (meist nötig hinter NAT) |
| Max. Dateien / Tage remote | Aufräumen auf dem Server |
| Speichern / Testen / Speichern & Testen | Speichern und Verbindung prüfen |

### USB

| Element | Wirkung |
|---|---|
| Statuszeile | Gemountet? Dateisystem? Frei? |
| UUID wählen | Partition des Sticks |
| Mountpunkt / Unterordner | Wohin geschrieben wird |
| Aufräumen ab … GB frei | Alte Dateien löschen, wenn Platz knapp |
| Speichern / Mounten | Einstellungen; Stick einhängen |

### NAS

| Element | Wirkung |
|---|---|
| Server, Freigabe, Unterordner | UNC-Pfad |
| Benutzer, Domäne, Passwort, SMB-Version | Anmeldung |
| Mountpunkt, Min. frei | Lokal und Aufräumen |
| Speichern / Mounten / Test | Wie USB |

### SD-Wache

| Element | Wirkung |
|---|---|
| Warnung / Stopp / Fortsetzen (GB frei) | Bei wenig SD-Platz warnen, Aufnahmen stoppen, später wieder erlauben |
| Speichern | Schwellen übernehmen |

### Nach Ausfall: Ziele wieder füllen

Siehe ausführlich [Sicherung](#14-sicherung) (insbesondere „Backup und Wiederherstellung im Überblick“ und „Wenn Speicherziele nicht erreichbar sind“): Bundle zurückspielen, USB/NAS mounten, Sync USB↔NAS, Index neu, Re-Upload.

---

## 9. Webplayer

Alles unter **Webplayer** steuert den **lokalen** Player (`/player/` am Pi) und den **öffentlichen** Spiegel auf dem Webspace (FTP). Die Seite speichert du mit **Player speichern**; Branding/Embeds erscheinen online nach dem nächsten Site-Sync (Upload-Dienst).

### Grundeinstellungen

| Element | Wirkung |
|---|---|
| **Lokalen Player aktivieren** | Player unter `/player/` am Pi |
| **Gesamte Player-Seite per FTP hochladen** | `index.html`, Suche, Markiert usw. auf den Webspace |
| **Einzelne Player (iframe) per FTP hochladen** | Archiv-Embeds `RELAIS.html` erzeugen und hochladen |
| Standardsprache / Theme | DE/EN und Auto/Dunkel/Hell für neue Besucher ohne Cookie |
| Öffentliche HTTPS-Basis-URL | Absolute Adresse ohne Slash am Ende, z. B. `https://example.org/websdr` – Pflicht für Embeds, Live und Kennwortschutz |
| Titel / Copyright | Kopfzeile und Fuß (Copyright leer → Jahr + Rufzeichen aus Konto) |
| Start-Zoom | Anfangsausschnitt der Zeitleiste (15 min … 24 h) |
| Logo Dunkel / Hell | PNG/JPG hochladen oder löschen |
| **Markierungen öffentlich anbieten** | Seite „Markiert“ und Markieren-Button auf der **vollen** Website |
| **Download auf der Player-Seite erlauben** | MP3-Download nur auf der **vollen** Website (`index`). Embed-Download steuerst du **pro Domain** (unten) |
| **Transkripte im Player anzeigen** | Laufschrift/Text bei Wiedergabe (braucht Transkript-Dienst, Kapitel 11) |
| Kopfzeile / Fußzeile ausblenden | Logo, Titel, Markiert, Sprache, Theme bzw. Copyright weg |
| Kalender beim Start geöffnet | Timeline-Kalender aufgeklappt |
| **Tages-Wiederherstellung im Kalender** | Rote Archiv-Tage nachladen (PHP `restore.php`, HTTPS empfohlen, Limits: 24 h online, max. 7 Tage/IP) |
| Hintergrund transparent | Gut für iframes auf fremden Seiten |
| Farben (Dunkel/Hell) | Markenfarben; Haken setzt auf Standard zurück |
| Speichern | Config + Branding; FTP spiegelt die Site beim nächsten Sync |

### Online-Zugang und Domain-Freigaben (wichtig)

Zwei getrennte Mechanismen – nicht verwechseln:

| Was | Schützt / steuert | Login nötig? |
|---|---|---|
| **Online-Player-Zugang** | Die **volle** Player-Seite: `index`, Suche, Markiert, Live und Archiv auf dem Webspace. Dateien laufen über `media.php`. Pro Benutzer eigene Relais-Rechte | Ja (Benutzername + Kennwort, Token im Browser) |
| **Erlaubte Embed-Domains** | Welche fremden Webseiten **Archiv-iframe**, **Live-iframe** und ggf. **Download im Embed** nutzen dürfen | **Nein** – Embeds fragen kein Kennwort |

**Zugang / Benutzerverwaltung**

| Element | Wirkung |
|---|---|
| Player-Seite mit Anmeldung schützen | Schutz ein (braucht ≥1 aktiven Benutzer mit Kennwort) |
| **Benutzerverwaltung** | Benutzer anlegen: Name, Kennwort, erlaubte Ausgabe-Relais (Eingabe folgt automatisch) |
| Alle Relais | Haken vergibt alle aktuellen Ausgabe-Kanäle |
| Max. Fehlversuche / Sperrzeit | Brute-Force-Schutz pro IP |
| Hinweis Apache | Braucht Apache mit erlaubten `.htaccess` (typisches Shared Hosting) |

Ein vorhandenes Einzel-Kennwort wird beim Speichern zu Benutzer `admin` mit allen Relais migriert. Wird ein Relais gelöscht, verschwindet es auch aus den Benutzer-Listen.

Anmeldeversuche (User, IP, Browser, OK/Fehl) landen auf dem Webspace und werden beim **FTP-Upload** in die Pi-Datenbank geholt – sichtbar unter **Protokolle → Anmeldungen** (letzte 100; CSV-Download aller).

Der **lokale** Player unter `/player/` auf dem Pi bleibt ohne diesen Online-Zugang (Config-UI-Login ist getrennt, Kapitel 17).

**Domain-Freigaben**

| Element | Wirkung |
|---|---|
| **Alle Domains erlauben** | Jede Seite darf freigegebene Embeds einbinden |
| **Download in Embeds erlauben (bei allen Domains)** | Nur sichtbar, wenn „Alle Domains“ an – Download-Button in Embeds |
| Domain-Liste (wenn nicht „alle“) | Pro Eintrag nur **Basis-URL** (`https://example.org` – Pfade wie `/websdr` werden entfernt) |
| Haken **Archiv-Player** | Relais-`iframe` (`DB0XX.html`) von dieser Origin erlaubt |
| Haken **Live** | `live.html`-Embed von dieser Origin erlaubt |
| Haken **Download** | Download-Button in Embeds von dieser Origin |
| Hinzufügen / Entfernen | Domain in die Liste |

**Praxis:** Kennwort für die öffentliche Gesamtseite setzen. Deine Homepage (z. B. `https://example.org`) als Domain mit den gewünschten Haken eintragen. Fremde Seiten ohne Eintrag können die Embeds nicht einrahmen. Markierungen gibt es in Embeds bewusst **nicht**.

Nach Änderungen: speichern und Site-Sync abwarten (oder Upload-Dienst prüfen), damit `branding.json`, CSP und PHP auf dem Webspace aktuell sind.

### Live hören im öffentlichen Player

Besucher können ausgewählte Kanäle **live mithören**, ohne Port-Freigabe am Router: Der Pi sendet **nur ausgehend** (HTTPS) kurze MP3-Häppchen auf den Webspace; der Browser holt sie von dort. Ohne Zuhörer läuft kein Encoder.

Voraussetzungen: **HTTPS-Basis-URL**, FTP/Webspace mit **PHP**, Live eingeschaltet, mindestens ein Live-Kanal, Site-Sync (`live-ingest.php`).

| Element | Wirkung |
|---|---|
| Live im öffentlichen Player anbieten | Live-Karte auf der Website |
| Kanäle (Haken) | Welche Relais öffentlich live gehen dürfen |
| HF-Spektrum anbieten | Wasserfall/Spektrum im Live-Bereich |
| AV-Verzögerung | Träger-/Pegelanzeige zeitlich ans Audio anpassen (0–15 s) |
| MP3-Bitrate | 16–64 kbit/s (32 reicht für Sprache) |
| Segmentlänge | 0,5–2 s; kleiner = weniger Verzug, mehr Last |
| Max. gleichzeitige Live-Kanäle | Encoder-Limit am Pi |
| Neues Geheimnis erzeugen | Signatur Pi ↔ Webspace erneuern (danach Sync) |
| Statuszeile | Ob der Pi frische `live/status.json` liefert |
| MP3-Stream-Link je Kanal | Dauerstream für VLC/Apps – Hoster muss lange PHP-Laufzeiten erlauben |

**Besucher (volle Seite):** Gerade aktiv · Mithören · Mix · Spektrum/Wasserfall. Typische Verzögerung 2–4 s. Ist das **Online-Player-Kennwort** aktiv, bleibt die **gesamte** Vollseite (inkl. Live) hinter dem Login – auch wenn Live für Embeds freigegeben ist. Ohne Kennwortschutz ist Live/Archiv wie konfiguriert offen. Kalender = Heatmap (mehr Aufnahmen → kräftigere Farbe).

### Live einbinden (iframe)

Eigenes Panel nur für Live (ohne Archiv-Timeline), Datei `live.html`.

| Element | Wirkung |
|---|---|
| Kanäle im Live-Panel | Welche **Ausgaben** und **Eingaben** im Embed (und im Live-Panel der Website) erscheinen – getrennt wählbar |
| Embed-Code / Vorschau | Erscheint, wenn Live an, Kanäle gewählt und HTTPS-URL gesetzt |
| Parent-Seite | Die einbettende Domain braucht den Haken **Live** (oder „Alle Domains“) |

Der iframe meldet seine Höhe per `postMessage` an die Elternseite (kein Scrollbalken nötig). Audioanalyse und Touch im Embed brauchen ausreichend Höhe – der Code wächst mit. Consent-Banner erscheint im Embed nicht.

### Archiv-Player einbinden (iframe)

Unter dem Formular: **Einbinden (iframe)** – je aktivem Relais ein Snippet (`RELAIS.html`) plus Vorschau-Link. Voraussetzung: Haken **Einzelne Player (iframe) per FTP hochladen** und Domain mit Haken **Archiv-Player** (oder alle Domains). Eingabe und Ausgabe eines Relais können gemeinsam im Embed erscheinen, wenn die Eingabe aktiv ist.

### Transkripte (optional)

Unter **Dienste** (Kapitel 11) wählbar: lokal auf dem Pi oder **remote** mit **Transcript** (Kapitel 21). Pro Relais unter **Relais → Bearbeiten** getrennte Haken **Transkript Ausgabe** und **Transkript Eingabe** (Eingabe standardmäßig aus). Text als Laufschrift im Player; Online-Suche über FTP-SQLite (Lupe).

---

## 10. Display

Optional: Touchdisplay + USB-Lautsprecher. Ohne Hardware kannst du die Seite ignorieren.

### Empfohlenes Display (Hardware)

WebSDR ist für ein **3,5″ IPS-Touchdisplay** über SPI ausgelegt:

| Bauteil | Chip (zum Vergleichen) |
|---|---|
| LCD-Treiber | **ST7796** (oft auch ST7796S) |
| Touch-Controller | **FT6336U** (kapazitiv, I²C) |
| Auflösung | **320×480** |
| Anschluss | SPI + I²C, typisch 14–16-polige Flachband-/Stiftleiste |

**Kauf-Beispiele** (AliExpress; Angebote können entfallen):

- https://de.aliexpress.com/item/1005013301088338.html
- https://de.aliexpress.com/item/1005012619618051.html
- https://de.aliexpress.com/item/1005008177865509.html

Sind die Links tot: im Shop nach **SPI IPS 3.5" 320x480 Touchscreen** suchen und in der Artikelbeschreibung **ST7796** sowie **FT6336U** prüfen. Andere Controller (z. B. ILI9488 + XPT2046) passen ohne Software-Anpassung nicht.

**Adapterplatine:** Im Programm-Repository liegt bzw. erscheint eine Adapterplatine, die den **40-poligen GPIO-Anschluss** des Raspberry Pi mit dem Display verbindet (SPI/I²C/Backlight/Touch verdrahtet). Damit entfällt freies Verkabeln am Stiftleisten-Modul.

**Audio:** Bei neueren Raspberry Pis **ohne Klinkenausgang** empfiehlt sich für lokales Mithören eine **USB-Soundkarte** (Lautsprecher/Kopfhörer). Ältere Modelle mit 3,5‑mm-Buchse können die oft direkt nutzen.

**Weitere Displays:** Geplant ist die Unterstützung weiterer Display-Typen. Wenn du ein bestimmtes Modul brauchst (SPI, Touch über I²C oder andere Controller), melde dich – passende Treiber können nachgerüstet werden.

### Live-Status

| Anzeige | Bedeutung |
|---|---|
| Dienst | Display-Dienst aktiv? |
| SPI / I2C | Busse/Hardware erkannt? |
| Display | Aktiv / Standby / aus |
| USB-Audio | Soundkarte ok? |
| Fehler | Letzte Meldung |

### Lokale Audioausgabe

| Element | Wirkung |
|---|---|
| Haken **aktivieren** | ALSA-Wiedergabe vom LiveHub |
| Ausgabegerät | Konkrete Soundkarte oder automatisch |
| Lautstärke 0–100 | Startlautstärke (Display kann nachregeln) |
| Standard-Relais | Fallback, wenn nichts gewählt |
| Latenz | Puffer: niedrig = schneller, sicherer = robuster |
| Haken **Wiedergabe beim Start** | Autostart der Beobachtung |
| Testton | Kurzton zum Prüfen der Karte |
| Live: Relais + Start/Stop/Stumm | Sofort steuern |

**Nach Neustart wiederhergestellt:** Alles, was du am Display (oder über die Live-Steuerung) einstellst, bleibt erhalten – die gewählten Mithör-Stationen, Lautstärke und Mute. Nach einem Neustart von Pi, Display-Dienst oder Empfang greifen dieselben Werte wieder.

### Touchdisplay

| Element | Wirkung |
|---|---|
| Haken **aktivieren** | GUI auf dem SPI-Display |
| Controller / Touch | ST7796 / FT6336U |
| Breite / Höhe | Auflösung (typisch 480×320) |
| SPI-Takt | Höher = schnelleres Bild |
| Rotation | 0 / 90 / 180 / 270° |
| Helligkeit 0–100 | LED-Pin nur **an/aus** (PWM flackert an diesen Modulen). 0 = aus, sonst an. Wert geht zusätzlich an den Display-Chip; Zwischenstufen nur, wenn das Panel das unterstützt |
| Design | Farbschema |
| Rufzeichen | Text neben „WebSDR“ in der Kopfzeile |
| Startansicht | Relaisliste |
| Abschaltung nach Sekunden | Idle-Zeit |
| Haken **Automatisch abschalten** | Standby nach Idle – **muss angehakt sein**, sonst bleibt das Display an |
| Haken **Aufwecken durch Berührung** | Touch beendet Standby |
| Haken **LED-Polarität invertieren** | Nur wenn Display trotz Helligkeit dunkel bleibt (Standard ohne Haken: HIGH = an) |
| Haken **Farben invertieren** | Für manche IPS-Panels |
| Speichern | Dienst übernimmt die Werte |

---

## 11. Dienste

Tabelle je Dienst (Empfang, Upload, Web, Display; bei aktivierten Transkripten zusätzlich der Transkript-Worker):

| Element | Wirkung |
|---|---|
| Zustand | active / inactive / … |
| Autostart an/aus | Nach Boot automatisch? |
| Start / Stop / Restart | Sofort steuern |

Empfang stoppt Aufnahmen sauber (SIGTERM). Web-Stopp trennt deine Config-Seite. Der Transkript-Worker läuft mit niedriger Priorität und stört den Empfang nicht.

### Transkript

Karte unter der Dienstetabelle. Zwei Ausführungen:

| Ausführung | Bedeutung |
|---|---|
| **Lokal auf dem Pi (whisper.cpp)** | Whisper-Dienst rechnet auf dem Raspberry Pi (Installer bzw. `install_whisper.sh`) |
| **Remote (Transcript)** | Pi füllt nur die Warteschlange; Spracherkennung auf dem Windows-/Linux-PC mit **Transcript** (Kapitel 21). Ramdisk wird nach NAS/USB freigegeben; FTP läuft weiter, Transkript-Dateien werden nachgezogen |

| Element | Wirkung |
|---|---|
| Transkript aktiv (Warteschlange) | Einreihen neuer Aufnahmen (Relais-Haken) ein/aus |
| Ausführung | Lokal oder Remote (siehe oben) |
| Sprache | Vorgabe für lokale Erkennung / Metadaten |
| Modell / Nice / parallele Jobs / dynamisch / VAD … | Nur bei **Lokal** relevant |
| Mindestdauer (s) | Kürzere Clips überspringen |
| Altbestand nachziehen + Batch/Reihenfolge | Backfill alter Aufnahmen in die Queue |
| Online-Suche veröffentlichen | Such-SQLite per FTP für die Player-Lupe |
| Speichern / Speichern & Dienst neu starten / Jetzt nachziehen | Übernehmen; Neustart nur bei lokalem Worker |

Auf der **Status**-Seite: Warteschlange, bei Lokal laufende Jobs (VAD/Whisper-%), bei Remote der Modus-Hinweis; Fehler und Aktionen (erneut / verwerfen / Müll).

### Störungsmeldungen per Telegram

Unter der Dienste‑Tabelle gibt es die Karte **Störungsmeldungen per Telegram**: Der Pi schreibt dir aufs Handy, wenn etwas ausfällt. Er sendet nur ausgehend an Telegram – am Router wird nichts freigegeben.

**Einrichtung am Handy (einmalig):**

1. In Telegram nach **@BotFather** suchen (blauer Haken), Chat öffnen und `/newbot` senden.
2. Name und Benutzername für den Bot vergeben (Benutzername muss auf `bot` enden). BotFather antwortet mit dem **Token** (z. B. `123456789:AAH…`) – hier einfügen.
3. Den neuen Bot in Telegram suchen, öffnen und auf **Start** tippen (oder `/start` senden). Ohne diesen Schritt darf er dir nicht schreiben.
4. Hier **Chat‑ID ermitteln** drücken – die Nummer wird automatisch eingetragen. (Für eine Gruppe: Bot zur Gruppe hinzufügen, dort etwas schreiben, dann ermitteln.)
5. **Telegram‑Meldungen aktivieren** anhaken, **Speichern**, dann **Testnachricht senden** – sie erscheint sofort auf dem Handy.

| Meldung bei … | Bedeutung |
|---|---|
| Empfang gestört | Empfangsdienst gestoppt oder SDR liefert keine Daten mehr |
| Upload/Config‑Web gestoppt | Dienst läuft nicht |
| Speicherziel nicht erreichbar | USB/NAS/FTP: Aufnahmen stauen sich länger als eingestellt |
| Datenbank | Integritätsproblem oder Sicherung veraltet |
| Speicherplatz knapp | SD‑Wache meldet Warnung/Stopp |
| Temperatur | CPU über der eingestellten Grenze |

Einstellbar sind **Wartezeit** (Standard 3 min – verhindert Fehlalarme beim Neustart), **Erinnerung** (Standard alle 6 h), die **Rückstau‑Zeit** für Speicherziele und die **Temperaturgrenze**. Wenn alles wieder in Ordnung ist, kommt optional eine **Entwarnung**. Der Token liegt in einer eigenen Datei auf dem Pi (`telegram.json`, nur für den Benutzer lesbar) und ist nicht Teil der normalen Konfigurationssicherung.

Zusätzlich steht in der Tabelle die Zeile **Datenbank (SQLite)**. Sie ist kein eigener systemd-Dienst, sondern eine eingebettete Datenbank, die mit dem Upload-Dienst läuft – deshalb gibt es kein Start/Stop. Angezeigt werden Zustand, Größe, Aufnahmen und Alter der letzten Sicherung; Schaltflächen: **Prüfen** (vollständige Integritätsprüfung), **Jetzt sichern** (Snapshot) und **Verwalten** (Seite Sicherung, Kapitel 14).

---

## 12. Netzwerk

| Element | Wirkung |
|---|---|
| Hostname speichern | Gerätename im Netz |
| WLAN suchen / verbinden | SSID + Passwort |
| Gespeicherte Netze | Autoconnect, vergessen |
| Netz-Bestätigung | Nach riskanten Änderungen innerhalb ~120 s bestätigen, sonst Rollback |
| Fallback-Access-Point | Hotspot ohne LAN/WLAN-Uplink; DHCP; Standard SSID `WebSDR`, Passwort `hamradio`; UI unter `http://192.168.4.1:8088/` |
| LAN-DHCP-Rettung | Nur wenn Ethernet-Link **ohne** echte IP: zusätzlich `192.168.4.2` (Direktkabel ohne Router-DHCP, Laptop z. B. `192.168.4.10`). Sobald DHCP eine normale Adresse liefert, entfällt `4.2` wieder. |

Der Fallback-AP startet, wenn er aktiviert ist und kein nutzbares Uplink da ist: weder LAN mit Kabel und normaler IP (nicht nur `192.168.4.2`) bzw. fest konfigurierter LAN-Adresse, noch ein **verbundenes** Client-WLAN. Ein nur gespeichertes WLAN ohne Verbindung blockiert den AP nicht. Nach dem Boot ca. **20 s** Grace, danach Hotspot `WebSDR` per **hostapd** (2,4 GHz Kanal 6, Passwort `hamradio`) unter `http://192.168.4.1:8088/`. Die IP `4.1` erscheint erst bei `AP-ENABLED`. Steckt ein LAN-Kabel (auch ohne DHCP), startet der AP nicht. Läuft er bereits, bleibt er **mindestens ~5 Minuten** bzw. solange Clients verbunden sind. Bei Installation werden WLAN-Land (DE) und hostapd mit eingerichtet.

---

## 13. Uhrzeit

| Element | Wirkung |
|---|---|
| Zeitzone speichern | Lokale Darstellung |
| NTP an/aus + Server | Uhr per Netz synchon halten |
| Anzeige Sync | Auch auf der Status-Seite als Badge |

Ohne NTP können Aufnahme-Zeitstempel falsch sein.

---

## 14. Sicherung

### Zeitplan (automatische Sicherung)

Oben auf der Seite: geplante Bundles/DB-Sicherungen (optional mit Telegram-Hinweis).

| Element | Wirkung |
|---|---|
| Zeitplan aktiv | Automatik ein |
| Intervall (Tage) | Alle N Tage |
| Uhrzeiten | Kommagetrennt, lokale Zeit |
| Speichern / Jetzt ausführen | Plan speichern bzw. sofort einen Lauf starten |
| Anzeige jetzt / nächster / letzter Slot | Orientierung |

### Was steckt in einem Bundle?

- komplette Konfiguration inkl. SDR, Relais, Speicher, Display, Lokal-Audio, Player
- optional FTP-/NAS-Passwörter und Login
- lokalen Audio-Zustand (Mithör-Stationen, Lautstärke, Mute)  
**Nicht** enthalten: NetworkManager-Profile, MP3-Dateien selbst (die liegen auf USB/NAS/FTP).

### Typische Bedienelemente

| Element | Wirkung |
|---|---|
| Export ohne / mit Secrets | JSON herunterladen |
| Haken Secrets auf Disk | Ob USB/NAS-Spiegel Passwörter enthält |
| Jetzt spiegeln | Bundle (+ Branding) auf gemountete Ziele schreiben |
| Von Disk wiederherstellen | Bundle von USB/NAS zurückspielen |
| Haken Relais ersetzen | Import überschreibt Relais-Liste komplett |
| Sync NAS→USB / USB→NAS | Archive zwischen Platten angleichen |
| Index auf Disk neu | Player-Index neu erzeugen |
| Re-Upload | Warteschlange erneut anstoßen |
| Import-Datei hochladen | Bundle von PC einspielen |
| Factory-Reset | Config zurücksetzen (Aufnahmen bleiben), Phrase `RESET` |

### Recovery nach Ausfall (Schritt für Schritt)

**A) Nur Config weg / Pi neu aufgesetzt**

1. WebSDR neu installieren (Kapitel 2).  
2. Unter **Sicherung** Bundle importieren (Download oder von USB/NAS).  
3. Secrets-Haken setzen, wenn Passwörter mit im Bundle waren.  
4. **Dienste** → Empfang/Upload/Display starten.  
5. **Status** prüfen.

**B) USB-Stick war weg, ist wieder da**

1. **Speicher → USB**: richtige UUID, Speichern & mounten.  
2. Status „gemountet“?  
3. Optional **Sicherung → Sync** von NAS→USB, wenn das NAS die neuere Kopie hat.  
4. Upload-Dienst läuft? Offene Jobs auf Status prüfen.

**C) NAS war offline**

1. Netz und NAS-Zugangsdaten prüfen, mounten.  
2. Sync USB→NAS oder Re-Upload, je nachdem wo die Dateien liegen.  
3. Wenn FTP die „Wahrheit“ ist und NAS nur Spiegel: Haken „NAS ignorieren wenn FTP ok“ beachten.

**D) Alles weg außer FTP-Server**

1. Config-Bundle (hoffentlich zuvor exportiert) importieren.  
2. FTP-Ziel aktiv, testen.  
3. Index ggf. neu aufbauen / von Disk-Spiegel.  
4. Player-URL prüfen.

Regel: **Regelmäßig exportieren oder auf USB/NAS spiegeln**, bevor etwas schiefgeht.

### Aufnahme-Datenbank (SQLite)

Ab Version 2 führt der Pi einen **Katalog** aller Aufnahmen und ihres Zustellstatus (USB/NAS/FTP) in einer SQLite-Datenbank (`~/websdr/db/websdr.db`). Damit bleibt die Last auch bei Hunderttausenden Aufnahmen klein: Warteschlangen, Zähler und Index-Änderungen kommen aus indizierten Abfragen, nicht aus Ordner-Scans.

- **Die Dateien bleiben die Wahrheit.** MP3 + JSON liegen weiter auf SD/USB/NAS (SD neu unter `recordings/<Relais>/<Tag>/`; alte flache Dateien werden im Hintergrund einsortiert). Die Datenbank lässt sich daraus jederzeit neu aufbauen.
- **Tägliche Sicherung:** ein geprüfter, komprimierter Snapshot liegt lokal (`~/websdr/db_backups`, letzte 7) und auf **jedem angehakten USB/NAS** unter `backup/db/` (letzte 14). Wird ein Datenträger später angesteckt, bekommt er den neuesten Snapshot nachgeliefert. Vor jedem Update entsteht zusätzlich ein Snapshot (Tag `preupdate`).
- **Auto-Heilung:** Fehlt die Datenbank oder ist sie defekt (z. B. nach Stromausfall), stellt der Upload-Dienst beim Start selbst den letzten brauchbaren Snapshot wieder her und gleicht ihn mit den Dateien ab; ohne Snapshot baut er den Katalog aus den Dateien neu auf. Die defekte Datei bleibt als `websdr.db.corrupt-…` erhalten.
- **Config-Verlauf:** Jede Speicherung der `config.json` wird zusätzlich in der Datenbank festgehalten (die letzten 200 Stände) und liegt damit in jedem Snapshot auf SD, USB und NAS. Passwörter sind nicht enthalten (FTP, NAS und Login sind eigene Dateien). Fehlt nach einer Wiederherstellung die `config.json`, wird sie automatisch aus dem Verlauf angelegt; einen älteren Stand holst du dir unter **Sicherung → Config-Verlauf** oder mit `db_tools.py config-restore [ID]` zurück. Die bisherigen Config-Bundles bleiben unverändert bestehen.

Unter **Sicherung → Aufnahme-Datenbank**: Jetzt sichern, Vollständig prüfen, gesicherten Stand wiederherstellen (der aktuelle Stand wird vorher gesichert, danach mit den Dateien abgeglichen) und Neuaufbau aus Dateien.

Kommandozeile (auf dem Pi, im Ordner `~/websdr/bin`):

| Befehl | Wirkung |
|---|---|
| `../venv/bin/python db_tools.py status` | Größe, Integrität, Zähler, Snapshots |
| `... db_tools.py backup` | Snapshot jetzt anlegen |
| `... db_tools.py list` | Snapshots auflisten |
| `... db_tools.py restore [Name]` | wiederherstellen (ohne Name: neuester) |
| `... db_tools.py rebuild` | Katalog aus den Dateien neu aufbauen |

**E) Datenbank defekt / SD-Karte getauscht:** WebSDR installieren, Config-Bundle importieren, USB/NAS mit `backup/db/` anstecken und unter **Sicherung → Aufnahme-Datenbank** den neuesten Stand wiederherstellen (oder Neuaufbau). Danach prüft der Upload-Dienst den Zustellstatus selbst weiter.

### Backup und Wiederherstellung im Überblick

Dieser Abschnitt fasst zusammen, **was** gesichert wird, **wie** die Wiederherstellung abläuft und **was bei nicht erreichbaren Speicherzielen** passiert.

#### Was wird wie gesichert?

| Was | Wohin | Wann | Aufbewahrung |
|---|---|---|---|
| Aufnahmen (MP3 + JSON + Wellenform) | Zuerst immer auf die **SD** (`recordings/<Relais>/<Tag>/`), dann auf alle angehakten Ziele **USB**, **NAS**, **FTP** | laufend, neueste zuerst | SD: `local_days` (Standard 7 Tage), und nur, wenn alle Pflichtziele die Datei haben; USB/NAS: nach „Aufräumen ab … GB frei“ bzw. Retention-Tagen; FTP: `remote_days` |
| Datenbank (Katalog, Zustellstatus, Config-Verlauf) | **SD** (`~/websdr/db_backups`) und **jeder angehakte USB/NAS** unter `backup/db/` | täglich; zusätzlich vor jedem Update und per Knopf **Jetzt sichern** | lokal 7, je Datenträger 14 Stände |
| Config-Bundle (`config-bundle.json`, Branding) | jeder angehakte USB/NAS unter `backup/` | automatisch nachgezogen, wenn die Kopie älter als eine Stunde ist; sofort bei **Jetzt spiegeln** | immer der neueste Stand |
| Config-Stände | in der Datenbank (und damit in jedem Datenbank-Snapshot); zusätzlich `~/websdr/config_backups` | bei jedem Speichern | Datenbank 200 Stände, `config_backups` 30 Dateien |
| Passwörter (FTP, NAS, Login) | nur im Bundle, nur mit Haken **Secrets auf Disk** bzw. beim manuellen Export | – | – |
| Index / Player-Seite | wird aus den Aufnahmen neu erzeugt; Kopie auf USB/NAS unter `data/` | bei jeder neuen Aufnahme (nur geänderte Dateien) | – |

Wichtig: Eine Datenbank-Sicherung enthält **keine Audiodateien**. Die Aufnahmen selbst schützen nur USB, NAS und FTP – sie sind die eigentliche Sicherung. Mindestens **ein** Ziel außer der SD sollte immer aktiv und erreichbar sein.

#### Sicherung von Hand

1. **Sicherung → Aufnahme-Datenbank → Jetzt sichern** legt sofort einen Snapshot an und spiegelt ihn auf alle erreichbaren Datenträger. Die Zeile „Letzte Sicherung“ zeigt Zeitpunkt, Dateiname und Fehler.
2. **Sicherung → Jetzt spiegeln** schreibt das Config-Bundle auf USB/NAS.
3. **Export** (mit/ohne Secrets) lädt das Bundle auf den PC – zusätzlich empfohlen, falls USB und NAS gleichzeitig ausfallen.
4. Auf der Kommandozeile: `../venv/bin/python db_tools.py backup`.

#### Wiederherstellung – so läuft sie ab

| Situation | Vorgehen | Dauer (Richtwert) |
|---|---|---|
| Datenbank defekt oder fehlt (z. B. Stromausfall) | **Nichts tun.** Der Upload-Dienst erkennt es beim Start, stellt den neuesten brauchbaren Snapshot wieder her und gleicht ihn mit den Dateien ab. Die defekte Datei bleibt als `websdr.db.corrupt-…` liegen. | Sekunden bis wenige Minuten |
| Einen bestimmten älteren Stand zurückholen | **Sicherung → Aufnahme-Datenbank**: Stand wählen → **Gewählten Stand wiederherstellen** | ca. 16 s bei 100.000 Aufnahmen |
| Kein brauchbarer Snapshot | **Datenbank aus Dateien neu aufbauen** (oder `db_tools.py rebuild`) | ca. 1 Minute je 100.000 Aufnahmen |
| `config.json` verloren oder falsch gespeichert | **Sicherung → Config-Verlauf** → Stand wählen → wiederherstellen; dann Dienste neu starten. Alternativ Bundle von USB/NAS (**Von Disk wiederherstellen**) | Sekunden |
| Neue SD-Karte | WebSDR installieren (Kapitel 2) → Bundle importieren → USB/NAS anstecken → neuesten Datenbank-Stand wiederherstellen | Kapitel 2 + wenige Minuten |

Beim Wiederherstellen eines Snapshots passiert in dieser Reihenfolge:

1. Der gewählte Snapshot wird entpackt und **geprüft** (Integrität, Tabellen). Ist er defekt, bricht der Vorgang ab, und der aktuelle Stand bleibt unverändert.
2. Der **aktuelle Stand wird zuerst gesichert** (Snapshot mit dem Zusatz `prerestore`). Solche Sicherheitskopien werden nie automatisch als „neuester Stand“ gewählt.
3. Der Inhalt wird ersetzt – auch bei laufenden Diensten, ein Neustart ist nicht nötig.
4. Der Katalog wird mit den **tatsächlichen Dateien abgeglichen**: Aufnahmen, die nach dem Snapshot entstanden sind, werden nachgetragen; Aufnahmen, die lokal nicht mehr vorhanden sind, werden als „nicht lokal“ markiert; der Archiv-Katalog von USB/NAS wird neu eingelesen und der Index neu erzeugt.
5. Fehlt die `config.json`, wird sie aus dem Config-Verlauf angelegt.
6. Eine Meldung nennt am Ende, wie viele Aufnahmen nachgetragen wurden und wie viele lokal nicht mehr vorhanden sind.

Beim **Neuaufbau aus Dateien** wird der Zustellstatus neu bestimmt: Aufnahmen, die älter als 24 Stunden sind, gelten für FTP als erledigt (der laufende Abgleich holt fehlende Dateien nach); für USB/NAS gilt eine Aufnahme als erledigt, wenn die MP3 im Archiv liegt, sonst bleibt sie offen und wird hochgeladen. Er läuft im Hintergrund; den Fortschritt zeigt die Karte **Aufnahme-Datenbank**.

#### Wenn Speicherziele nicht erreichbar sind

**Grundprinzip:** Aufgenommen wird **immer zuerst auf die SD**. Ein Ausfall von USB, NAS oder FTP stoppt die Aufnahme nicht; die Dateien bleiben in der Warteschlange und werden automatisch nachgeliefert, sobald das Ziel wieder da ist (neueste Aufnahmen zuerst). Fehlgeschlagene Zustellungen werden nach etwa einer Minute erneut versucht, USB und NAS werden bei jedem Durchgang geprüft und bei Bedarf neu eingehängt.

**So erkennst du es**

| Wo | Anzeichen |
|---|---|
| **Status → Verbindungen** | Zeile des Ziels (USB, NAS, FTP) zeigt **Fehler** mit Detail (z. B. „nicht gemountet“, Anmeldung, Timeout) |
| **Status → Speicher & Warteschlange** | Zahl offener Jobs je Ziel steigt; „letzte Fehler“ nennt den Grund |
| **Status → Betrieb** | SD-Wache zeigt Warnung bzw. Stopp |
| **Sicherung → Aufnahme-Datenbank** | In der Liste der gesicherten Stände fehlen für neue Snapshots die Einträge USB/NAS (es gibt nur noch LOCAL); „Letzte Sicherung“ zeigt einen Fehler, falls das Sichern selbst scheitert |
| **Protokolle → Upload** | Zeilen wie „FTP nicht erreichbar … USB/NAS werden trotzdem versucht“ |

**Was in der Zwischenzeit passiert**

- Andere Ziele arbeiten weiter: fällt nur das NAS aus, laufen USB und FTP normal.
- Die SD wird **nicht aufgeräumt**, solange ein Pflichtziel die Datei noch nicht hat – die Aufnahmen werden also nicht gelöscht, bevor sie sicher woanders liegen. Dafür füllt sich die SD.
- Wird der freie Platz knapp, warnt die **SD-Wache** (Standard: unter 2 GB), unter 1 GB **stoppt die Aufnahme**, erst ab 3 GB wird wieder aufgenommen (Schwellen unter **Speicher → SD-Wache**). Aufnahmen in der Stopp-Zeit fehlen.
- Datenbank-Snapshots entstehen weiter auf der SD; ein Datenträger, der später wieder angesteckt wird, bekommt den neuesten Snapshot nachgeliefert. Solange kein USB/NAS erreichbar ist, liegt die Datenbank-Sicherung nur auf der SD.
- **NAS ignorieren wenn FTP ok** (Speicher → Ziele) nimmt das NAS aus den Pflichtzielen, wenn FTP funktioniert – ein langer NAS-Ausfall blockiert dann das Aufräumen der SD nicht.

**Was zu tun ist**

| Ziel | Prüfen und beheben |
|---|---|
| **USB** | Stick/Platte angesteckt und mit Strom versorgt? Kabel? Unter **Speicher → USB** Status lesen, richtige **UUID** gewählt (nach Stick-Wechsel neu wählen), **Mounten**. Dateisystem defekt? Dann am PC prüfen. |
| **NAS** | NAS eingeschaltet, im Netz erreichbar? Server, Freigabe, Benutzer, Passwort, SMB-Version stimmen? Unter **Speicher → NAS** **Test**, dann **Mounten**. |
| **FTP** | Unter **Speicher → FTP** **Speichern & Testen**: Host, Port, Benutzer, Passwort, FTPS/TLS und Passiv-Modus prüfen; auf dem Server freien Speicher und Anmeldesperren prüfen. |
| **Alle** | Netzwerk (Kapitel 12) und Uhrzeit (Kapitel 13) prüfen – falsche Zeit bricht FTPS-Zertifikate und NAS-Anmeldungen. |

**Danach**

1. Kurz warten: Der Upload-Dienst arbeitet den Rückstau selbst ab. Der Zähler offener Jobs unter **Status → Speicher & Warteschlange** muss fallen.
2. Wurde ein Datenträger **getauscht oder neu formatiert**, liest der Pi ihn automatisch einmal neu ein (Archiv-Katalog). Fehlende ältere Dateien füllst du über **Sicherung → Sync NAS→USB / USB→NAS** auf.
3. Lag **FTP lange aus** und ist die SD-Aufbewahrung (`local_days`) inzwischen abgelaufen, fehlen die älteren Tage online: **Sicherung → Re-Upload** stößt sie aus USB/NAS erneut an. Passt der Index nicht, **Index auf Disk neu**.
4. Bleibt die SD voll und die Aufnahme steht (SD-Wache **Stopp**): zuerst ein erreichbares Ziel wiederherstellen, damit sich die SD leert; erst dann die Schwellen anpassen.
5. Aufnahmelücken aus der Ausfallzeit lassen sich nicht rekonstruieren.

---

## 15. Update

| Element | Wirkung |
|---|---|
| Erneut prüfen | GitHub nach neuer Version fragen |
| Changelog | Was ist neu |
| Einspielen | Release-`tar.gz` laden und anwenden (Config/Passwörter/Aufnahmen bleiben) |

**Update auf Version 2 (SQLite):** Beim ersten Start importiert der Upload-Dienst die vorhandenen Aufnahmen und den bisherigen Upload-Stand (`upload_state.json`, bleibt als `upload_state.json.pre-sqlite` erhalten) in die Datenbank. Das dauert grob eine Minute je 20.000 Aufnahmen; solange wartet die Warteschlange. Danach werden alte Aufnahmen im Hintergrund in `relay/tag`-Ordner einsortiert.

Hinweis auch auf der Status-Seite. CLI siehe README.

---

## 16. Protokolle

Journal der Dienste anzeigen/exportieren – bei Fehlern an Empfang, Upload oder Display.

| Bereich | Inhalt |
|---|---|
| SD-Log / Export / Letzte Zeilen | Dienst-Logs wie bisher |
| **Anmeldungen** | Online-Player-Logins (User, IP, Browser, OK/Fehl) – Anzeige max. **100**; **Alle herunterladen** als CSV. Daten liegen in der Pi-Datenbank und werden mitgesichert |

---

## 17. Konto

| Element | Wirkung |
|---|---|
| Rufzeichen + speichern | Player-Titel und Display-Kopf |
| Benutzername / neues Passwort / Wiederholen | Login ändern |
| Konto speichern | Übernehmen |
| Abmelden | Session beenden |
| UI-Sprache speichern | Standard DE/EN für die Config |

---

## 18. Öffentlicher Player

Lokal oft `/player/`, öffentlich die HTTPS-Basis-URL aus den Webplayer-Einstellungen.

| Bereich | Inhalt |
|---|---|
| Zeitleiste / Kalender | Heatmap, Zoom, Tages-Wiederherstellung (wenn aktiv) |
| Live-Karte | Gerade aktiv, Mithören, Mix, Spektrum – Kapitel 9 |
| Markiert / Suche | Nur auf der **vollen** Seite; Markiert und Download je nach Haken; Suche bei veröffentlichtem Transkript-Index |
| Embeds | Archiv- und Live-iframes ohne Login – Domain-Freigaben Kapitel 9 |
| Sprache / Theme | Wie im Webplayer voreingestellt, Besucher können umschalten (Consent für Cookies) |
| Audioanalyse | Button am Player bzw. je Live-Kanal (Messwerte/Scope) |

---

## 19. Touchdisplay bedienen

Geeignete Hardware und Kauf-Links: [Empfohlenes Display](#empfohlenes-display-hardware).

| Aktion | Wirkung |
|---|---|
| Relais antippen | Zur Mithör-Liste hinzu/weg |
| Play / Stop / Lautstärke / Mute | Wiedergabe steuern |
| Liste wischen | Scrollen |
| Jemand spricht (mitgehört) | Liste zentriert die Station; Display wacht aus Standby auf |
| Während Sprache | Display bleibt an |
| Danach Idle | Auto-Off (wenn Haken gesetzt) |

Mithör-Auswahl, Lautstärke und Mute werden gespeichert und nach jedem Neustart automatisch wiederhergestellt – du musst die Stationen nicht erneut antippen.

---

## 20. Tipps & Störungen

| Symptom | Prüfen |
|---|---|
| Kein Empfang | Status → Empfangsdienst; SDR aktiv; Relais aktiv |
| Relais im Wasserfall leicht verschoben / NF kratzt am Rand | SDR → **PPM** manuell oder **PPM automatisch** (bei sendendem Relais); Kapitel 6 |
| Live nur Rauschen | Haken Rauschsperre am Live-Kanal |
| Keine MP3s | Speicherziel an? Relais „Aufzeichnen“? SD-Wache Stopp? Nur-Live-Modus? |
| 2 m und 70 cm gleichzeitig fehlt ein Band | Zweiten SDR anschließen und Relais zuweisen |
| Display bleibt an | Haken „Automatisch abschalten“ |
| Display dunkel | Helligkeit; LED-Polarität; Dienst |
| Nach Stick-Wechsel nichts gespeichert | USB-UUID neu wählen, mounten, Sync |
| USB/NAS/FTP nicht erreichbar, Warteschlange wächst | Kapitel 14 → „Wenn Speicherziele nicht erreichbar sind“; SD-Wache und freien SD-Platz im Blick behalten |
| Datenbank-Meldung „defekt“ / Aufnahmen fehlen im Katalog | Kapitel 14 → „Wiederherstellung – so läuft sie ab“ |
| Kein Netz nach Änderung | 120‑s-Bestätigung / Rollback |
| Live‑Karte zeigt „offline“ | Kapitel 9 → Statuszeile; Upload‑Dienst läuft? HTTPS‑Basis‑URL, PHP und Site‑Sync (`live-ingest.php`) vorhanden? |
| Live ruckelt oder bricht ab | Segmentlänge auf 1,5–2 s erhöhen; Bitrate senken; Upstream des Pi prüfen |
| Embed schwarz / kein Live im iframe | Domain in „Erlaubte Embed-Domains“ mit Haken **Live**? HTTPS-Basis-URL? Site-Sync nach Speichern? |
| Embed: Archiv fehlt, Live geht (oder umgekehrt) | Pro Domain die Haken **Archiv-Player** / **Live** prüfen |
| Embed verlangt Kennwort / Login | Soll nicht – Kennwort gilt nur für die volle Seite. Domain-Freigabe und Site-Sync prüfen |
| Download fehlt im Embed | Globaler Download-Haken reicht nicht: Domain-Haken **Download** (oder „Download bei allen Domains“) |
| Keine Telegram‑Nachricht | Kapitel 11 → Testnachricht; bei dem Bot „Start“ gedrückt? Chat‑ID richtig? |
| Display schwarz, Touch weckt nicht | Display-Dienst neu starten; bei Hang startet der Watchdog von selbst neu (SPI-Recover) |
| Lokaler Ton stockt, Netz-Stream ok | Display-Dienst / USB-Sound; nach Updates kurz Status → Lokal-Audio prüfen |
| Transcript sieht keine Jobs / findet keine MP3 | Auf dem Pi Transkript **Remote** und aktiv? Relais-Haken Transkript? NAS/USB gemountet und erreichbar? SSH-Zugang vom PC zum Pi? |

Technische Vertiefung: `DOKU.md`. Kurzinstallation auch in `README.md`.

---

## 21. Transcript

**Transcript** ist eine eigenständige Anwendung für **Windows** und **Linux**. Sie übernimmt die Spracherkennung der Relais-Aufnahmen auf dem PC (CPU oder GPU), während der Raspberry Pi nur die Warteschlange und die Ablage verwaltet.

Fertigpakete erscheinen bei den [GitHub-Releases](https://github.com/DK8DE/websdr/releases) neben dem Pi-Update:
`Transcript-…-windows-x64`, `Transcript-…-linux-x64`, `Transcript-cli-…-linux-x64` / `…-arm64` / `…-armv7`.

### Linux-CLI (ohne GUI)

Gemeinsame Config mit der GUI: `~/.config/Transcript/transcript_gui.json`. Fehlt die Config bzw. gültige Pi-Zugangsdaten, melden `run`/`status`, dass zuerst `setup` nötig ist.

**Aus dem Repo:**

```bash
pip install -r tools/transcript_gui/requirements-cli.txt
python -m tools.transcript_gui.cli setup   # Textual-TUI: Pis, User/PW, Engine
python -m tools.transcript_gui.cli run     # Live-Log; Ctrl+C = Stop
python -m tools.transcript_gui.cli status
```

| Befehl | Zweck |
|---|---|
| `setup` | Konsolen-Setup (Textual-TUI): Pis, Benutzer/Passwort, Engine/Modell |
| `run` | Warteschlange abarbeiten; Live-Log wie in der GUI; Ctrl+C = Stop |
| `status` | Offene Jobs anzeigen |

**Release-Pakete** (Build: `tools/transcript_gui/build_linux_cli.sh`, CI x64 + ARM64 + ARMv7):

| Datei | Ziel |
|---|---|
| `Transcript-cli-…-linux-x64.tar.gz` | Intel/AMD-PC (`x86_64`) |
| `Transcript-cli-…-linux-arm64.tar.gz` | Pi mit **64-bit**-OS (`getconf LONG_BIT` = 64) |
| `Transcript-cli-…-linux-armv7.tar.gz` | Pi mit **32-bit**-OS / armhf – auch wenn `uname -m` = `aarch64` (Raspbian); portabel (venv + optional `./build-whisper.sh`) |

Passendes Paket entpacken und ohne `sudo`: `./Transcript-cli.sh setup|run|status`. Falsche Architektur → Startskript bricht mit Hinweis ab. Entscheidungshilfe: `getconf LONG_BIT` und `dpkg --print-architecture` (nicht nur `uname -m`).

### Wozu sie da ist

- Der Pi soll **nicht** mit Whisper rechnen (wenig CPU/RAM, Ramdisk bleibt frei).
- Unter **Dienste → Transkript** steht die Ausführung auf **Remote (Transcript)**; Relais können weiterhin „Transkript“ anhaken.
- Neue Aufnahmen landen in der **Datenbank-Warteschlange**, Audio geht wie gewohnt auf **NAS/USB** und **FTP** (auch ohne fertiges Transkript).
- **Transcript** holt offene Jobs ab, erkennt den Text und meldet das Ergebnis zurück; Sidecar und Player-Index werden nachgezogen, fehlende Transkript-Dateien auf dem FTP ergänzt.

### Was die Oberfläche bietet

| Bereich | Funktion |
|---|---|
| **Pi-Liste** | Mehrere Raspberry Pis: Name, IP, Benutzer, Passwort, aktiv/inaktiv; Verbindungstest; gemeinsame Engine für alle |
| **Engine** | **faster-whisper** (Standard, GPU/CPU) oder **whisper.cpp**; Anzeige GPU/CPU im Engine-Text |
| **Modell** | tiny / base / small |
| **Transkriptionssprache** | Deutsch oder English (Whisper-Code), global für alle Pis |
| **Oberfläche** | System / Deutsch / English – unabhängig von der Erkennungssprache |
| **Warteschlange** | Offene Jobs mit Spalte **Pi**, Relais, Tag, Dauer, Start; Aktualisieren manuell oder per Timer |
| **Abarbeiten / Stop** | Jobs nacheinander (ein Transkript nach dem anderen); Stop setzt den aktuellen Job zurück in die Queue |
| **Auto** | Ab einer einstellbaren Anzahl offener Jobs automatisch starten |
| **Protokoll** | Verbindungs-, Download- und Erkennungs-Meldungen |
| **Statuszeile** | Offene Jobs, erreichbare Pis, laufender Stem |

### Ablauf (Remote)

1. Aufnahme endet → Eintrag in der Transkript-Queue (wenn Relais und Transkript aktiv).
2. Pi liefert Audio nach **NAS/USB** und räumt die Ramdisk; **FTP** läuft parallel ohne auf das Transkript zu warten.
3. Transcript pollt die Queue per SSH, lädt die MP3 per SFTP (bevorzugt vom Dauerhaft-Speicher), erkennt den Text.
4. Ergebnis zurück an den Pi: Datenbank, Sidecar neben der Aufnahme, Index/Laufschrift; Sidecar und Suche auf dem FTP werden nachgezogen.

Lokal auf dem Pi (whisper.cpp) bleibt parallel wählbar – dann rechnet der Pi selbst, Transcript wird nicht benötigt.

### Engines und Hardware

| Engine | Hinweis |
|---|---|
| faster-whisper | Modelle beim ersten Lauf nachladen; mit NVIDIA-GPU oft deutlich schneller (CUDA-Libs je nach Paket/Install) |
| whisper.cpp | Alternative auf CPU; benötigte Binaries/Modelle kann die App bei Bedarf nachziehen |

Ohne passende GPU läuft die Erkennung auf der CPU (langsamer, aber funktionsfähig).

### Abgrenzung

- Transcript steuert **kein** Empfang/SDR und ersetzt nicht die Config-UI am Pi.
- Archiv-Batch nur auf einem Share ohne Pi-DB ist ein separates Entwickler-Werkzeug; für den Normalbetrieb reicht die GUI mit Remote-Modus am Pi.
