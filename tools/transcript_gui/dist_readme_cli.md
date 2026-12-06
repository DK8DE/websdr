# Aufzeichnen – PC-Transkript CLI (Linux)

Konsolenversion ohne GUI: Setup-TUI, Abarbeiten, Status.

Enthalten: **ffmpeg**, **faster-whisper**, **Paramiko**, **Textual**.

## Befehle

```bash
./Aufzeichnen-Transcript-cli.sh setup    # Einstellungen (Pis, Engine)
./Aufzeichnen-Transcript-cli.sh run      # Warteschlange abarbeiten
./Aufzeichnen-Transcript-cli.sh status   # Offene Jobs
```

Ohne Config meldet `run`/`status`, dass zuerst `setup` nötig ist.

Config-Datei (gemeinsam mit der GUI): `~/.config/Aufzeichnen/transcript_gui.json`

Stop während `run`: **Ctrl+C**

## Modelle

Beim ersten Transkript lädt faster-whisper das Modell nach `hf_cache/` (Internet einmalig).
