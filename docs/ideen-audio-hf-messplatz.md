# Idee (später): HF-/SDR-Messplatz und erweiterte Audioqualität

Status: **nur Skizze – noch nicht umgesetzt.**  
Im Browser gibt es bereits eine ein-/ausblendbare **Audio-Signalanalyse** aus dem wiedergegebenen Signal (MP3/Live-Segmente). Alles, was Rohdaten vom SDR oder KI-Modelle braucht, gehört hierher.

## Was der Browser nicht zuverlässig kann

Aus dem demodulierten, oft MP3-kodierten Audio lassen sich keine kalibrierten HF-Größen ableiten:

| Messung | Warum später / am Pi |
|---------|----------------------|
| HF-Signalstärke / RSSI (dBm) | braucht kalibrierten Empfängerpfad |
| FM-Frequenzhub (kHz) | nach Normalisierung/MP3 nicht rekonstruierbar |
| Trägerfrequenzabweichung | IQ/Baseband vor Demodulation |
| HF-Bandbreite / HF-SNR | Spektrum am Tuner, nicht Audio-FFT |
| SINAD mit Testton | kontrolliertes HF-Testsignal |

## Mögliche Stufe am Raspberry Pi

1. Analyse parallel zur Demodulation (vor MP3), Kennwerte in Meta/JSON neben der Aufnahme.
2. Optional Zeitreihen mit der Zeitleiste im Player synchronisieren.
3. Klar kennzeichnen: gemessen / geschätzt / kalibriert.

## KI-basierte Sprachqualität (DNSMOS, NISQA, …)

Interessant für Relais-Vergleiche, aber:

- Modelle sind groß und für Telefonie trainiert – Funkrauschen/Squelch können falsch bewertet werden.
- Laufzeit auf dem Pi oder Extra-Dienst nötig; Datenschutz bei Cloud-APIs.

Erst sinnvoll, wenn ein LAN-Worker und ein Testkorpus mit typischem Relais-Audio existieren.

## Abgrenzung zur aktuellen Browser-Analyse

Peak/RMS/Crest, Scope, Hüllkurve, FFT, Histogramm, Sprachbänder und einfache Stör-Hinweise (Brumm/Pfeifton/Clipping) laufen lokal im Webplayer – ohne Extra-Bandbreite und ohne Pi-Last.
