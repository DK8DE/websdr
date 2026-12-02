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
| `tools/models/ggml-base.bin` | Modell *base* |

## Lauf auf dem Share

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

- Vom PC wird **keine** `websdr.db` beschrieben.
- Player-Laufschrift bleibt JSON-Index + Sidecar-Fetch.
