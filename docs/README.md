# Dokumentation

| Datei | Inhalt |
|---|---|
| [manual-de.md](manual-de.md) | Bedienungsanleitung (Deutsch) |
| [manual-en.md](manual-en.md) | User manual (English) |
| [build-pdf.sh](build-pdf.sh) | PDF aus den Markdown-Dateien erzeugen |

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
