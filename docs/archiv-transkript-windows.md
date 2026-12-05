# Archiv-Transkription (Windows → SMB → Pi)

Sidecars (`*.transcript.json`) lokal mit whisper.cpp erzeugen und **direkt**
neben die MP3s aufs SMB-Share schreiben. Später auf dem Raspberry Pi in die
Datenbank und auf USB übernehmen – **ohne** erneutes Whisper.

## Voraussetzungen (dieser PC)

Unter `d:\Aufzeichnen\tools\`:

| Pfad | Inhalt |
|------|--------|
| `tools/bin/ffmpeg.exe` | Audio → WAV |
| `tools/bin/whisper-cli.exe` (+ DLLs) | whisper.cpp |
| `tools/models/ggml-{tiny,base,small}.bin` | whisper.cpp-Modelle |

## PC-GUI (PySide6, empfohlen)

Offene Jobs vom Pi (älteste zuerst) abarbeiten und per API in die DB schreiben.

```powershell
cd d:\Aufzeichnen
python -m pip install -r tools\transcript_gui\requirements.txt
python -m tools.transcript_gui.main
```

Einstellungen (minimal, unter `%APPDATA%\Aufzeichnen\transcript_gui.json`):

- **IP**, **Pi-Benutzer**, **Passwort** → Button *Verbinden & Speicher ermitteln*
- Speicher: **NAS bevorzugt**, sonst USB/HDD (per SSH aus `config.json` + Mount-Check); Audio per **SFTP**
- Warteschlange/Claim/Complete über SSH-CLI (`transcript_remote_cli.py`) – kein Web-Passwort nötig
- Engine/Modell in der Hauptleiste: faster-whisper (Default) oder whisper.cpp; Modell **small**/base/tiny

Hinweis CUDA: ggf. passendes CTranslate2/CUDA-Wheel installieren; ohne GPU läuft faster-whisper auf CPU (int8).

## Lauf auf dem Share (CLI ohne GUI)

```powershell
$env:PYTHONPATH = "d:\Aufzeichnen\pi"
$env:PATH = "d:\Aufzeichnen\tools\bin;" + $env:PATH
python d:\Aufzeichnen\pi\transcribe_archive.py `
  --root "\\backup\Projekte\RL-Aufzeichnungen\rec"
```

Nützliche Optionen:

- `--relay db0ft` – nur ein Relais
- `--limit 50` – Testlauf
- `--dry-run` – nur zählen
- `--force` – vorhandene Sidecars überschreiben
- `--model tiny|base|small|medium`
- Log: `tools/logs/transcribe_archive.log`

Unterbrechung ist unkritisch: vorhandene Sidecars werden übersprungen (Resume).

## Später: Pi / USB / Suche

1. **Sidecars spiegeln** von  
   `\\backup\Projekte\RL-Aufzeichnungen\rec\{relay}\{day}\*.transcript.json`  
   nach Pi `~/…/recordings/{relay}/{day}/` **und** auf den USB-Spiegel
   (gleiche Relative-Pfade unter `rec/…`).

   Beispiel (von Windows, Ziel .82):

   ```powershell
   # nur transcript.json – robocopy /XF nicht nötig, Filter über /IF
   robocopy "\\backup\Projekte\RL-Aufzeichnungen\rec" "\\RASPI\aufzeichnen\recordings" `
     *.transcript.json /S /XO
   ```

   Oder auf dem Pi vom gemounteten Share / per `rsync`/`scp`.

2. **DB-Import ohne Whisper:** Transkript-Dienst an, dann Backfill:

   ```bash
   python3 ~/aufzeichnen/bin/transcript_worker.py --backfill --once
   # bzw. Dienst websdr-transcript / aufzeichnen-transcript laufen lassen
   ```

   Der Worker erkennt vorhandene Sidecars und ruft `save_transcript_result`
   auf (Index + optional FTP-Nachlieferung).

3. **Online-Suche:** `transcript.publish: true` → Search-SQLite wird dirty und
   per Upload nach `data/transcripts-search.sqlite` geschoben.

4. **USB:** Sidecars liegen neben den MP3s; der Upload-/FS-Pfad liefert sie
   mit, sobald die Dateien lokal/auf USB sind (`storage_fs` / `deliver_ftp_one`).

## Abgrenzung

- CLI `transcribe_archive.py` schreibt nur Sidecars aufs Share (keine DB).
- Die **PC-GUI** schreibt über die Pi-API (`/api/transcript/remote/*`) in die DB.
- Player-Laufschrift: Sidecar + Index / Search-SQLite.
