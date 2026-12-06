# Aufzeichnen – PC-Transkript (Slim)

Kleines Standalone-Paket für schnelle Downloads.

Enthalten: **ffmpeg**, **PySide6**, **faster-whisper**, **Paramiko** (SSH/SFTP).  
Nicht enthalten (bewusst): CUDA-DLLs, whisper.cpp, vorab geladene Whisper-Modelle.

## Start

- **Windows:** `Aufzeichnen-Transcript.exe` (grünes Radio-Icon)
- **Linux:** `./Aufzeichnen-Transcript.sh` (Fenster-Icon: `assets/app.png`; optional `.desktop` im Paket)
- **Linux ohne GUI:** separates CLI-Paket `Aufzeichnen-Transcript-cli` (`setup` / `run` / `status`)

## Einrichtung

1. Einstellungen → Pi-IP, Benutzer, Passwort  
2. „Verbinden & Speicher ermitteln“  
3. Engine **faster-whisper**, Modell wählen  

Oberfläche: System / Deutsch / English.

## Modelle

Beim **ersten** Transkript lädt faster-whisper das gewählte Modell (tiny/base/small) von HuggingFace nach `hf_cache/` (einmalig Internet). Danach offline nutzbar.

Engine **whisper.cpp**: falls `whisper-cli`/ggml-Modell fehlen, werden sie beim Start automatisch von GitHub/HuggingFace nach `bin/` bzw. `models/` neben der EXE geladen.

whisper.cpp ist in diesem Slim-Paket nicht mitgeliefert (lokaler Full-Build möglich).

## GPU

Ohne mitgelieferte CUDA-Runtime: CPU (int8). Mit installiertem NVIDIA-Treiber + CUDA-Libs kann GPU funktionieren, ist aber nicht garantiert.

Full-Build lokal (größer, mit CUDA/whisper.cpp/Modellen):

```text
set TRANSCRIPT_GUI_SLIM=0
powershell -File tools\transcript_gui\build_windows.ps1
```
