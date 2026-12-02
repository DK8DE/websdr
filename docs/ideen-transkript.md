# Idee (später): Transkript der Funkdurchgänge

Status: **v1 + Suche** umgesetzt (Batch-Worker, DB, Sidecar, Backfill, Player-Laufschrift, Archivsuche local/online). Archiv-Batch auf Windows→SMB: siehe [archiv-transkript-windows.md](archiv-transkript-windows.md). Live-STT folgt später.
Ziel: Aufnahmen automatisch in Text umwandeln, damit man im Archiv nach Wörtern/Rufzeichen suchen kann („Wann hat DL1XYZ gesprochen?“).

## Betrieb (kurz)

- Config `transcript.enabled: true`, Modell unter `~/websdr/models/ggml-base.bin`.
- Binary: `whisper-cli` (oder `~/websdr/bin/whisper-cli.sh` mit `LD_LIBRARY_PATH=~/websdr/lib`).
- Dienste: `websdr-transcript.service`, Timer `websdr-transcript-backfill.timer`.
- Sidecar: `<stem>.transcript.json` neben der MP3; Katalog-Tabellen `transcripts` / `transcript_segments` (+ FTS5).
- Auf armhf: whisper.cpp mit `-latomic` linken; Modell einmalig von Hugging Face laden.


## Nutzen

- Suche im Archiv (Volltext, Rufzeichen, QTH, Frequenz).
- Kurzzusammenfassung je Durchgang in der Zeitleiste (Tooltip).
- Statistik: aktivste Rufzeichen, Gesprächsdauer, Tageszeiten.

## Varianten

| Variante | Wo läuft es | Qualität | Aufwand / Bemerkung |
|----------|-------------|----------|---------------------|
| **Lokal auf dem Pi** (`whisper.cpp` / `faster-whisper`, Modell *tiny/base*) | Pi 4/5 | brauchbar für klare Sprache, FM-Funk mit Rauschen mäßig | langsam (Pi 4: ca. Echtzeit bis mehrfach Echtzeit); nur nachts/zeitversetzt |
| **Auf einem stärkeren Rechner im LAN** (Pi sendet MP3, Server transkribiert) | PC/NAS/Mini-PC | gut (*small/medium*) | zusätzlicher Dienst, Daten bleiben im Heimnetz |
| **Cloud-API** | extern | sehr gut | Datenschutz, Kosten, Funk-Inhalte verlassen das Haus – eher nicht gewünscht |

Empfehlung: **Warteschlange + lokaler/LAN-Worker**, Pi bleibt entlastet; Aktivierung pro Kanal.

## Technische Skizze

1. Nach der Aufnahme: Eintrag `transcript_status='pending'` in der DB (neue Tabelle `transcripts`: `stem`, `status`, `text`,
   `lang`, `model`, `created_utc`).
2. Worker (eigener systemd-Dienst, niedrige Priorität, `nice`/`ionice`): holt `pending`, wandelt MP3 → 16 kHz WAV, ruft
   Whisper auf, schreibt Text + Zeitmarken (Segmente) zurück.
3. Ausgabe als JSON neben der Aufnahme (`<stem>.transcript.json`) und im Stunden-Index (`transcript` = Kurztext, max. 160 Zeichen).
4. Player: Suchfeld im Archiv, Treffer markieren auf der Zeitleiste; Text im Tooltip beim Überfahren.
5. Rufzeichen-Erkennung: Regex für Amateurfunk-Rufzeichen + Buchstabieralphabet (Alpha/Bravo …, „Delta Lima eins …“).

## Stolpersteine

- Funkaudio: schmalbandig (8–16 kHz), Rauschen, Übersteuerung → vorher Rauschfilter, ggf. Whisper-Prompt mit typischem
  Wortschatz (Rufzeichen, „Relais“, „Kanal“).
- Sehr kurze Durchgänge (Kerchunk) nicht transkribieren (Mindestdauer, Mindest-Sprachanteil).
- Datenschutz: Transkripte nur lokal oder im geschützten Player (Online-Kennwort), nie im offenen Player ohne Zustimmung.
- Speicher: Transkripte sind klein (wenige KB/Tag); trotzdem in Aufbewahrungsregeln einbeziehen.

## Erste Schritte (wenn es losgeht)

1. Prototyp: `faster-whisper tiny` auf 20 vorhandenen Aufnahmen testen, Genauigkeit/Laufzeit messen.
2. Entscheiden: lokal (Pi) oder LAN-Worker.
3. DB-Tabelle + Worker-Skript + ein Schalter in den Kanaleinstellungen („Transkript erstellen“).
