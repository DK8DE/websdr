# Dokumentation

| Datei | Inhalt |
|---|---|
| [manual-de.md](manual-de.md) | Bedienungsanleitung (Deutsch) |
| [manual-en.md](manual-en.md) | User manual (English) |
| [build-pdf.sh](build-pdf.sh) | PDF aus den Markdown-Dateien erzeugen |
| [ideen-failover-zwilling.md](ideen-failover-zwilling.md) | Idee (später): zweiter Pi als echter Zwilling mit Config-Abgleich |
| [ideen-transkript.md](ideen-transkript.md) | Idee (später): Transkript der Funkdurchgänge |
| [ideen-audio-hf-messplatz.md](ideen-audio-hf-messplatz.md) | Idee (später): HF-/SDR-Messplatz und KI-Sprachqualität |

Beim **GitHub-Release** (Tag `v*`) werden daraus PDFs gebaut und dem Release angehängt:

- `websdr-handbuch-<Version>-de.pdf`
- `websdr-manual-<Version>-en.pdf`

Lokal (Docker mit Pandoc/LaTeX):

```bash
./docs/build-pdf.sh
# oder mit Versionsangabe:
./docs/build-pdf.sh 1.2.8
```

Technische Entwicklerdoku liegt weiterhin in `DOKU.md` / `README.md` im Projektstamm.
