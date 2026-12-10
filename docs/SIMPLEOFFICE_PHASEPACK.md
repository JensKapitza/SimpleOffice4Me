# SimpleOffice PhasePack v1

**Dokumente → Dokument öffnen → Downloadformat → SimpleOffice PhasePack**. Das reguläre Original bleibt eine eigene Option. **Kompression vergleichen** misst die gerade geöffnete Datei. Maximal 4 MiB pro Original in v1. Der Export benutzt dieselbe Lese-, VFS- und Transferfreigabe wie der vorhandene Dokument-Download. Die Ausgabe ist keine ZIP-Datei, kein Link, kein Ton und keine Verschlüsselung.

Auf dem Zielgerät die vorher einmal heruntergeladene `simpleoffice-phasepack-offline.html` in einem aktuellen Browser öffnen. Diese eine HTML-Datei nutzt ausschließlich eingebetteten Code. Das Archiv auswählen: Es wird automatisch geprüft und im Arbeitsspeicher entpackt. Erst **Original speichern** schreibt die Datei. Kein Upload, kein Login auf dem Zielgerät, keine automatische Ausführung, kein stilles Überschreiben. Eine Betriebssystem-Dateizuordnung und das getrennte Versandmenü mit Original/Spezialformat/authentifiziertem Link sind nicht Teil dieses PR.

## Format und Auswahl

`SPP1`, ein Byte Modus, ein reserviertes Nullbyte, UTF-8-Namenslänge (u16), Originalgröße (u32), Original-CRC32 (u32), dann Dateiname und Nutzdaten. Integer sind Big Endian. CRC32 erkennt typische Beschädigungen, bestätigt aber keinen Absender. Modi: 0 Original, 1 Phase, 2 zlib(Original), 3 zlib(Phase). Kleinste **komplette** Repräsentation gewinnt; bereits komprimierte oder zufällige Daten können wegen Kopfzeile und Dateiname leicht größer werden.

Phase: je 64 KiB ein eigener Block, ein Modusbyte und u32 Nutzdatenlänge. Die Betragswerte selbst werden nicht als künstliche Frequenzen mit mehrstelliger Präzision kodiert. Wiederkehrende Symbolpositionen liefern Kandidatenperioden (Korrelation), maximal 512; je Phase steht der voraussichtliche Bytewert in der Tabelle. Abweichungen sind nullbasierte ULEB128-Positionsdeltas zum letzten Abweichungsindex plus Originalbyte. Ungeeignete Blöcke bleiben roh. Das ist zunächst ein diskretes Phasenmodell, keine Fourier-Transformation. Der Decoder prüft Länge, erlaubte Blöcke und CRC; er begrenzt auch dekomprimierte Daten.

## Referenzmessung

`python -m tools.benchmark_simpleoffice_file` misst pro Profil drei Packläufe, einschließlich Kopfzeilen und Dateiname, und meldet den Median. Synthetische Daten, kein Produktionsmaterial. Archive enthalten jeweils eine Datei. TAR ist **kein** Kompressor. Originalgröße steht pro Datensatz in Klammern; negative Ersparnis heißt zusätzlicher Platz. Packzeit ist nicht Übertragungszeit oder Entpackzeit. CI misst zusätzlich einen 1-MiB-Fall und verifiziert unabhängige Python-zu-JavaScript-Rundläufe; Laufzeitwerte sind kein starres CI-Limit.

Profile: ZIP Store, Deflate 1/9, Bzip2 9, ZIP-LZMA (Python-Standard); TAR.GZ 1/9; TAR.XZ schnell (Preset 0) und klein (9 extreme, Wörterbuch 4 MiB passend zum Dateilimit); 7-Zip, falls installiert, LZMA2 mit `-mx=1 -md=1m -mmt=1` bzw. `-mx=9 -md=4m -mfb=273 -mmt=1`. 7-Zip-Zeit umfasst temporäres Schreiben und Prozessstart, andere Profile laufen im Speicher. In diesem Messlauf war 7-Zip nicht verfügbar; daher **keine erfundenen Zeiten oder Größen**.

**Einordnung:** Bei 1 MiB mit Störungen ist PhasePack deutlich kleiner als ZIP Deflate 9 (1.783 statt 22.931 Byte), aber ZIP-LZMA ist 130 Byte kleiner und schneller; TAR.XZ auf Stufe 0 war hier fast gleich klein wie ZIP-LZMA und noch schneller. Bei 4 MiB bleiben ZIP-LZMA und TAR.XZ kleiner. Bei Zufallsdaten und der kleinen Konfiguration wächst selbst PhasePack; dann ist die Originaldatei die vernünftige Wahl. Der 1-MiB-Rundlauftest mit exakt wiederholtem Motiv zeigt, dass das Modell bei einer anderen Datenstruktur sinnvoll sein kann. Eine universelle Verbesserung ist damit nicht belegt.

Python 3.12.16, x86_64, Linux; Median aus 3 Packläufen.
| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |
|---|---|---:|---:|---:|
| Mini-Konfiguration (63) | SimpleOffice PhasePack | 91 | -28 | 0.12 |
| Mini-Konfiguration (63) | TAR.GZ · 9 | 161 | -98 | 0.19 |
| Mini-Konfiguration (63) | ZIP Deflate · 1 | 184 | -121 | 0.04 |
| Mini-Konfiguration (63) | ZIP Deflate · 9 | 184 | -121 | 0.02 |
| Mini-Konfiguration (63) | ZIP Store | 185 | -122 | 0.07 |
| Mini-Konfiguration (63) | ZIP LZMA | 202 | -139 | 20.67 |
| Mini-Konfiguration (63) | TAR.GZ · 1 | 204 | -141 | 0.17 |
| Mini-Konfiguration (63) | TAR.XZ · 9e/4MiB | 216 | -153 | 1.24 |
| Mini-Konfiguration (63) | TAR.XZ · 0 | 220 | -157 | 0.22 |
| Mini-Konfiguration (63) | ZIP Bzip2 · 9 | 223 | -160 | 0.05 |
| Mini-Konfiguration (63) | TAR | 10240 | -10177 | 0.13 |
| Mini-Konfiguration (63) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| Mini-Konfiguration (63) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP LZMA | 1653 | 1046923 | 43.01 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.XZ · 0 | 1656 | 1046920 | 4.88 |
| 1 MiB periodisch + Abweichungen (1048576) | SimpleOffice PhasePack | 1783 | 1046793 | 85.11 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.XZ · 9e/4MiB | 1948 | 1046628 | 134.64 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Bzip2 · 9 | 9593 | 1038983 | 149.64 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Deflate · 9 | 22931 | 1025645 | 15.69 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.GZ · 9 | 22944 | 1025632 | 15.19 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Deflate · 1 | 30770 | 1017806 | 1.23 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.GZ · 1 | 30801 | 1017775 | 1.40 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Store | 1048698 | -122 | 0.49 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR | 1054720 | -6144 | 0.32 |
| 1 MiB periodisch + Abweichungen (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB periodisch + Abweichungen (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Pseudozufall (1048576) | SimpleOffice PhasePack | 1048604 | -28 | 68.09 |
| 1 MiB Pseudozufall (1048576) | ZIP Store | 1048698 | -122 | 0.48 |
| 1 MiB Pseudozufall (1048576) | ZIP Deflate · 1 | 1049018 | -442 | 20.34 |
| 1 MiB Pseudozufall (1048576) | ZIP Deflate · 9 | 1049018 | -442 | 21.26 |
| 1 MiB Pseudozufall (1048576) | TAR.GZ · 9 | 1049085 | -509 | 22.80 |
| 1 MiB Pseudozufall (1048576) | TAR.GZ · 1 | 1049124 | -548 | 21.35 |
| 1 MiB Pseudozufall (1048576) | TAR.XZ · 9e/4MiB | 1049476 | -900 | 241.74 |
| 1 MiB Pseudozufall (1048576) | TAR.XZ · 0 | 1049620 | -1044 | 122.86 |
| 1 MiB Pseudozufall (1048576) | ZIP Bzip2 · 9 | 1053540 | -4964 | 89.59 |
| 1 MiB Pseudozufall (1048576) | TAR | 1054720 | -6144 | 0.35 |
| 1 MiB Pseudozufall (1048576) | ZIP LZMA | 1063039 | -14463 | 254.96 |
| 1 MiB Pseudozufall (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Pseudozufall (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP LZMA | 2097 | 4192207 | 130.40 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.XZ · 0 | 2120 | 4192184 | 18.11 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.XZ · 9e/4MiB | 2432 | 4191872 | 431.79 |
| 4 MiB periodisch + Abweichungen (4194304) | SimpleOffice PhasePack | 2691 | 4191613 | 331.83 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Bzip2 · 9 | 26226 | 4168078 | 607.86 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.GZ · 9 | 89345 | 4104959 | 61.03 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Deflate · 9 | 89347 | 4104957 | 58.87 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Deflate · 1 | 118837 | 4075467 | 4.28 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.GZ · 1 | 118853 | 4075451 | 5.33 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Store | 4194426 | -122 | 1.85 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR | 4198400 | -4096 | 1.13 |
| 4 MiB periodisch + Abweichungen (4194304) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 4 MiB periodisch + Abweichungen (4194304) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 4 MiB Pseudozufall (4194304) | SimpleOffice PhasePack | 4194332 | -28 | 261.74 |
| 4 MiB Pseudozufall (4194304) | ZIP Store | 4194426 | -122 | 1.67 |
| 4 MiB Pseudozufall (4194304) | TAR.XZ · 9e/4MiB | 4195288 | -984 | 1372.52 |
| 4 MiB Pseudozufall (4194304) | TAR.XZ · 0 | 4195540 | -1236 | 535.03 |
| 4 MiB Pseudozufall (4194304) | ZIP Deflate · 1 | 4195706 | -1402 | 84.94 |
| 4 MiB Pseudozufall (4194304) | ZIP Deflate · 9 | 4195706 | -1402 | 95.07 |
| 4 MiB Pseudozufall (4194304) | TAR.GZ · 9 | 4195758 | -1454 | 93.64 |
| 4 MiB Pseudozufall (4194304) | TAR.GZ · 1 | 4195764 | -1460 | 90.29 |
| 4 MiB Pseudozufall (4194304) | TAR | 4198400 | -4096 | 1.78 |
| 4 MiB Pseudozufall (4194304) | ZIP Bzip2 · 9 | 4212716 | -18412 | 360.42 |
| 4 MiB Pseudozufall (4194304) | ZIP LZMA | 4251496 | -57192 | 1286.81 |
| 4 MiB Pseudozufall (4194304) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 4 MiB Pseudozufall (4194304) | 7z LZMA2 · klein | nicht gemessen | – | – |
