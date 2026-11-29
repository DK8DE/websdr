# Idee (später): Zweiter Pi als echter Zwilling / Failover

Status: **nur Konzept – noch nicht umgesetzt.** Ziel: Fällt ein Pi aus (SDR defekt, SD-Karte tot, Strom weg),
übernimmt ein zweiter Pi automatisch – und beide sind **wirklich Zwillinge**: gleiche Konfiguration,
gleiche Kanäle, gleiche Webspace-Ausgabe.

## Zielbild

- **Primär** (aktiv) und **Sekundär** (Standby oder Hot-Standby) laufen mit derselben Software-Version.
- Die **Konfiguration wird laufend abgeglichen**, damit nach einem Umschalten nichts fehlt.
- Der Webspace (Player, Live) merkt vom Wechsel nichts außer einer kurzen Lücke.

## Betriebsarten (wählbar)

| Modus | Verhalten | Vorteil | Nachteil |
|-------|-----------|---------|----------|
| **Warm-Standby** | Sekundär hat Config, empfängt aber nicht; startet, wenn Primär ausfällt | kein doppelter Upload, kein doppelter Funkempfang | Lücke von ca. 1–3 min beim Umschalten |
| **Hot-Standby** | Beide empfangen und nehmen auf; nur der Primär lädt hoch / sendet Live | praktisch keine Lücke, Aufnahmen doppelt vorhanden | zwei SDR-Sticks nötig, mehr Last |

## Konfigurations-Abgleich („echte Zwillinge“)

Abgeglichen wird, was den Betrieb ausmacht – **nicht** was pro Gerät verschieden sein muss.

| Wird synchronisiert | Bleibt pro Pi eigen |
|---------------------|---------------------|
| Kanäle/Relais (`relays`, Squelch, Filter) | Hostname, IP, WLAN |
| Empfänger-Zuordnung (`receivers`) – per Seriennummer-Zuordnung | SDR-Seriennummern (je Pi andere Hardware) |
| Webplayer-Einstellungen, Branding, Logos | Gerätename / Rolle (primär/sekundär) |
| Speicherziele (FTP/NAS/USB-Regeln), Aufbewahrung | Lokale Pfade, USB-UUID, Mountpunkte |
| Telegram-Meldungen (Ereignisse, Zeiten) | Telegram-Token optional gemeinsam oder je Pi |
| Live-Einstellungen, Live-Geheimnis (gemeinsam, damit der Webspace beide akzeptiert) | – |
| Benutzerkonten (Hash) | – |

Technik:
1. Ein **Config-Manifest** mit Version/Zeitstempel (`config_rev`, SHA-256 der „geteilten“ Teile).
2. Abgleich über **HTTPS-Pull** vom jeweils anderen Pi (Port nur im LAN) oder über den **Webspace als Mailbox**
   (Pi lädt signiertes `twin-config.json` hoch, der andere holt es ab → funktioniert auch ohne Direktverbindung).
3. Änderungen werden **signiert** (HMAC mit gemeinsamem Zwillings-Geheimnis) und mit Revision versehen;
   Konflikte lösen: „letzte Änderung gewinnt“ plus Hinweis im Protokoll.
4. Geräte-spezifische Felder liegen in einem eigenen Abschnitt (`device.*`), der nie überschrieben wird.

## Erkennung eines Ausfalls

- **Heartbeat**: Primär meldet alle 10–15 s „lebe, empfange, Daten frisch“ (Pi→Pi im LAN **und** per Webspace-Datei,
  damit auch Netzwerkprobleme unterscheidbar sind).
- Ausfall, wenn **N** Heartbeats fehlen **oder** der Primär meldet „kein SDR/keine Daten“.
- Verhindern von „Split-Brain“ (beide aktiv): Rolle gehört dem Gerät mit gültigem **Lease** (läuft z. B. 60 s ab, wird
  vom Primär erneuert; Sekundär darf erst nach Ablauf übernehmen). Der Webspace speichert den Lease (`twin-lease.json`).

## Umschalten

1. Sekundär sieht Lease abgelaufen → übernimmt Lease, startet `multi-rx`, Upload und Live-Publisher.
2. Telegram-Meldung: „Zwilling übernimmt (Primär ausgefallen seit …)“.
3. Fällt der Primär wieder ein: **Rückgabe nur manuell** (oder zeitgesteuert), damit nichts hin- und herspringt.

## Datenabgleich Aufnahmen

- Aufnahmen sind per Stem eindeutig (`relay_YYYYMMDDTHHMMSSZ`); beide Pis können denselben Stem erzeugen (Hot-Standby).
- Beim Upload gilt: **erste Datei gewinnt**, die zweite wird per Hash/Größe als Duplikat erkannt und verworfen.
- Katalog (SQLite) nicht live spiegeln; stattdessen nach einem Wechsel aus Dateien/Webspace nachziehen (`db_tools rebuild`).

## Offene Fragen

- Zeitgleiche Hardwarezuordnung bei verschiedenen Sticks (RTL/HackRF) – Kanal-Plan muss pro Gerät gültig sein.
- Gemeinsames Webspace-Konto für beide Pis oder getrennte Unterordner?
- Wie viel Last verträgt Hot-Standby auf Pi 4/5?
- Soll der Sekundär auch Live (Mithören) vorhalten?

## Bausteine im Projekt, die schon helfen

- Konfig-Export/Import und Backup (`config_bundle.py`, Backup-Seite) → Grundlage für den Abgleich.
- Live-Publisher mit Push-Architektur (nur ausgehend) → der Sekundär kann dieselbe URL bedienen.
- Telegram-Wächter → Benachrichtigung bei Ausfall/Übernahme.
