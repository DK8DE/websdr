# Aufzeichnen – PC-Transkript CLI (Linux)

Konsolenversion ohne GUI: Setup-TUI, Abarbeiten, Status.

Es gibt zwei Release-Pakete:

| Paket | Architektur | Typische Geräte |
|---|---|---|
| `…-linux-x64` | Intel/AMD (x86_64) | Desktop/Server-PC |
| `…-linux-arm64` | ARM64 (aarch64) | Raspberry Pi 4/5 (64-bit OS), ARM-Server |

Falsches Paket → `Exec format error` bzw. Hinweis vom Startskript.

Enthalten: **ffmpeg**, **faster-whisper**, **Paramiko**, **Textual**.

## Befehle

```bash
./Aufzeichnen-Transcript-cli.sh setup    # Einstellungen (Pis, Engine)
./Aufzeichnen-Transcript-cli.sh run      # Warteschlange abarbeiten
./Aufzeichnen-Transcript-cli.sh status   # Offene Jobs
```

Ohne `sudo` starten. Ohne Config meldet `run`/`status`, dass zuerst `setup` nötig ist.

Config-Datei (gemeinsam mit der GUI): `~/.config/Aufzeichnen/transcript_gui.json`

Stop während `run`: **Ctrl+C**

## Modelle

Beim ersten Transkript lädt faster-whisper das Modell nach `hf_cache/` (Internet einmalig). Auf dem Pi eher langsam – Remote-Modus + PC-x64 bleibt die bevorzugte Variante für viele Relais.
