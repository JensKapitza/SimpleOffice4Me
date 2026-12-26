# SimpleOffice PhasePack v1

**Dokumente → Dokument öffnen → Downloadformat → SimpleOffice PhasePack**. Das reguläre Original bleibt eine eigene Option. **Kompression vergleichen** misst die gerade geöffnete Datei. Maximal 4 MiB pro Original in v1. Der Export benutzt dieselbe Lese-, VFS- und Transferfreigabe wie der vorhandene Dokument-Download. Die Ausgabe ist keine ZIP-Datei, kein Link, kein Ton und keine Verschlüsselung.

Download und Kompressionsvergleich teilen sich pro Serverprozess einen Verarbeitungsplatz. Ist dieser belegt, wird nach der Rechte- und Größenprüfung ohne erneutes Lesen oder Komprimieren HTTP 503 zurückgegeben; anschließend kann der Benutzer erneut versuchen. Mehrere Serverprozesse haben jeweils einen eigenen Platz. Der Offline-Entpacker ist davon unabhängig.

Auf dem Zielgerät den aktuellen, mit dem Archiv aufbewahrten Entpacker `simpleoffice-phasepack-offline-<Kennung>.html` in einem aktuellen Browser öffnen. Diese eine HTML-Datei nutzt ausschließlich eingebetteten Code. Das Archiv auswählen: Es wird automatisch geprüft und im Arbeitsspeicher entpackt. Erst **Original speichern** schreibt die Datei. Kein Upload, kein Login auf dem Zielgerät, keine automatische Ausführung, kein stilles Überschreiben. Eine Betriebssystem-Dateizuordnung und das getrennte Versandmenü mit Original/Spezialformat/authentifiziertem Link sind nicht Teil dieses PR.

Die Kennung im Dateinamen und in der HTML-Datei identifiziert den eingebetteten Entpacker. Sie bleibt bei unverändertem Entpackercode gleich. Meldet der Entpacker „Archivformat nicht erkannt“, kann ein neuerer Entpacker nötig sein; daraus folgt nicht, dass die Datei unbeschädigt ist. Bei beschädigter oder ungültiger Eingabe wird nichts gespeichert. Bereits heruntergeladene ältere Helfer ändern sich nicht automatisch.

## Format und Auswahl

`SPP1`, ein Byte Modus, ein reserviertes Nullbyte, UTF-8-Namenslänge (u16), Originalgröße (u32), Original-CRC32 (u32), dann Dateiname und Nutzdaten. Integer sind Big Endian. CRC32 erkennt typische Beschädigungen, bestätigt aber keinen Absender. Modi: 0 Original, 1 Phase, 2 zlib(Original), 3 zlib(Phase), 4 adaptiv, 5 zlib(adaptiv), 6 Generatorstrom, 7 zlib(Generatorstrom). Kleinste **komplette** Repräsentation gewinnt; bereits komprimierte oder zufällige Daten können wegen Kopfzeile und Dateiname leicht größer werden.

Phase: je 64 KiB ein eigener Block, ein Modusbyte und u32 Nutzdatenlänge. Die Betragswerte selbst werden nicht als künstliche Frequenzen mit mehrstelliger Präzision kodiert. Wiederkehrende Symbolpositionen liefern Kandidatenperioden (Korrelation), maximal 512; je Phase steht der voraussichtliche Bytewert in der Tabelle. Abweichungen sind nullbasierte ULEB128-Positionsdeltas zum letzten Abweichungsindex plus Originalbyte. Ungeeignete Blöcke bleiben roh. Das ist zunächst ein diskretes Phasenmodell, keine Fourier-Transformation. Der Decoder prüft Länge, erlaubte Blöcke und CRC; er begrenzt auch dekomprimierte Daten.

## Referenzmessung

`python -m tools.benchmark_simpleoffice_file` misst pro Profil drei Packläufe, einschließlich Kopfzeilen und Dateiname, und meldet den Median. Synthetische Daten, kein Produktionsmaterial. Archive enthalten jeweils eine Datei. TAR ist **kein** Kompressor. Originalgröße steht pro Datensatz in Klammern; negative Ersparnis heißt zusätzlicher Platz. Packzeit ist nicht Übertragungszeit oder Entpackzeit. CI misst zusätzlich einen 1-MiB-Fall und verifiziert unabhängige Python-zu-JavaScript-Rundläufe; Laufzeitwerte sind kein starres CI-Limit.

Profile: ZIP Store, Deflate 1/9, Bzip2 9, ZIP-LZMA (Python-Standard); TAR.GZ 1/9; TAR.XZ schnell (Preset 0) und klein (9 extreme, Wörterbuch 4 MiB passend zum Dateilimit); 7-Zip, falls installiert, LZMA2 mit `-mx=1 -md=1m -mmt=1` bzw. `-mx=9 -md=4m -mfb=273 -mmt=1`. 7-Zip-Zeit umfasst temporäres Schreiben und Prozessstart, andere Profile laufen im Speicher. In diesem Messlauf war 7-Zip nicht verfügbar; daher **keine erfundenen Zeiten oder Größen**.

**Einordnung:** Bei 1 MiB mit Störungen ist PhasePack deutlich kleiner als ZIP Deflate 9 (1.783 statt 22.931 Byte), aber ZIP-LZMA ist 130 Byte kleiner und schneller; TAR.XZ auf Stufe 0 war hier fast gleich klein wie ZIP-LZMA und noch schneller. Bei 4 MiB bleiben ZIP-LZMA und TAR.XZ kleiner. Bei Zufallsdaten und der kleinen Konfiguration wächst selbst PhasePack; dann ist die Originaldatei die vernünftige Wahl. Der 1-MiB-Rundlauftest mit exakt wiederholtem Motiv zeigt, dass das Modell bei einer anderen Datenstruktur sinnvoll sein kann. Eine universelle Verbesserung ist damit nicht belegt.

Die Vergleichsansicht zeigt jetzt auch den gewählten Modus sowie den Bytevorteil des besten Phasenmodus gegenüber reinem Deflate **im selben Container**. Negative Werte bedeuten, dass das Modell nicht hilft. Der separate CI-Schritt verlangt beide 7-Zip-Profile mit tatsächlicher, bytegleicher Extraktion; die Extraktion wird **nicht** der Packzeit zugerechnet. Ein eigener Chromium-Lauf öffnet den heruntergeladenen Entpacker offline und prüft das gespeicherte Original per SHA-256.

Python 3.12.16, x86_64, Linux; Median aus 3 Packläufen.
| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |
|---|---|---:|---:|---:|
| Mini-Konfiguration (63) | SimpleOffice PhasePack | 91 | -28 | 0.23 |
| Mini-Konfiguration (63) | TAR.GZ · 9 | 161 | -98 | 0.17 |
| Mini-Konfiguration (63) | ZIP Deflate · 1 | 184 | -121 | 0.06 |
| Mini-Konfiguration (63) | ZIP Deflate · 9 | 184 | -121 | 0.02 |
| Mini-Konfiguration (63) | ZIP Store | 185 | -122 | 0.06 |
| Mini-Konfiguration (63) | ZIP LZMA | 202 | -139 | 3.95 |
| Mini-Konfiguration (63) | TAR.GZ · 1 | 204 | -141 | 0.14 |
| Mini-Konfiguration (63) | TAR.XZ · 9e/4MiB | 216 | -153 | 1.05 |
| Mini-Konfiguration (63) | TAR.XZ · 0 | 220 | -157 | 0.18 |
| Mini-Konfiguration (63) | ZIP Bzip2 · 9 | 223 | -160 | 0.05 |
| Mini-Konfiguration (63) | TAR | 10240 | -10177 | 0.11 |
| Mini-Konfiguration (63) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| Mini-Konfiguration (63) | 7z LZMA2 · klein | nicht gemessen | – | – |
| Mini-Konfiguration: PhasePack-Modus | Originalbytes | – | kein Phasenmodell | – |
| 1 MiB Sinus (1048576) | SimpleOffice PhasePack | 1095 | 1047481 | 86.99 |
| 1 MiB Sinus (1048576) | TAR.XZ · 9e/4MiB | 1276 | 1047300 | 38.08 |
| 1 MiB Sinus (1048576) | ZIP LZMA | 1358 | 1047218 | 20.70 |
| 1 MiB Sinus (1048576) | TAR.XZ · 0 | 1772 | 1046804 | 4.86 |
| 1 MiB Sinus (1048576) | ZIP Bzip2 · 9 | 3251 | 1045325 | 152.46 |
| 1 MiB Sinus (1048576) | TAR.GZ · 9 | 5707 | 1042869 | 3.15 |
| 1 MiB Sinus (1048576) | ZIP Deflate · 9 | 5716 | 1042860 | 2.74 |
| 1 MiB Sinus (1048576) | ZIP Deflate · 1 | 14669 | 1033907 | 1.09 |
| 1 MiB Sinus (1048576) | TAR.GZ · 1 | 14701 | 1033875 | 1.27 |
| 1 MiB Sinus (1048576) | ZIP Store | 1048698 | -122 | 0.45 |
| 1 MiB Sinus (1048576) | TAR | 1054720 | -6144 | 0.36 |
| 1 MiB Sinus (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Sinus (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Sinus: PhasePack-Modus | Phase + Deflate | – | Phasenvorteil 5395 B | – |
| 1 MiB Sinus mit Drift (1048576) | ZIP Bzip2 · 9 | 12322 | 1036254 | 194.93 |
| 1 MiB Sinus mit Drift (1048576) | TAR.XZ · 9e/4MiB | 14888 | 1033688 | 338.94 |
| 1 MiB Sinus mit Drift (1048576) | ZIP LZMA | 18483 | 1030093 | 69.02 |
| 1 MiB Sinus mit Drift (1048576) | TAR.XZ · 0 | 21172 | 1027404 | 7.99 |
| 1 MiB Sinus mit Drift (1048576) | TAR.GZ · 9 | 27229 | 1021347 | 8.87 |
| 1 MiB Sinus mit Drift (1048576) | ZIP Deflate · 9 | 27230 | 1021346 | 8.50 |
| 1 MiB Sinus mit Drift (1048576) | SimpleOffice PhasePack | 29869 | 1018707 | 289.73 |
| 1 MiB Sinus mit Drift (1048576) | ZIP Deflate · 1 | 79771 | 968805 | 2.42 |
| 1 MiB Sinus mit Drift (1048576) | TAR.GZ · 1 | 79799 | 968777 | 2.95 |
| 1 MiB Sinus mit Drift (1048576) | ZIP Store | 1048698 | -122 | 0.44 |
| 1 MiB Sinus mit Drift (1048576) | TAR | 1054720 | -6144 | 0.56 |
| 1 MiB Sinus mit Drift (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Sinus mit Drift (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Sinus mit Drift: PhasePack-Modus | Deflate ohne Phase | – | kein Phasenmodell | – |
| 1 MiB Sensor-CSV (1048576) | TAR.XZ · 9e/4MiB | 78972 | 969604 | 380.22 |
| 1 MiB Sensor-CSV (1048576) | ZIP LZMA | 117181 | 931395 | 307.71 |
| 1 MiB Sensor-CSV (1048576) | TAR.XZ · 0 | 175204 | 873372 | 30.54 |
| 1 MiB Sensor-CSV (1048576) | ZIP Bzip2 · 9 | 232892 | 815684 | 60.00 |
| 1 MiB Sensor-CSV (1048576) | SimpleOffice PhasePack | 268865 | 779711 | 1200.02 |
| 1 MiB Sensor-CSV (1048576) | ZIP Deflate · 9 | 335551 | 713025 | 168.00 |
| 1 MiB Sensor-CSV (1048576) | TAR.GZ · 9 | 335582 | 712994 | 179.02 |
| 1 MiB Sensor-CSV (1048576) | ZIP Deflate · 1 | 401344 | 647232 | 8.89 |
| 1 MiB Sensor-CSV (1048576) | TAR.GZ · 1 | 401390 | 647186 | 9.30 |
| 1 MiB Sensor-CSV (1048576) | ZIP Store | 1048698 | -122 | 0.46 |
| 1 MiB Sensor-CSV (1048576) | TAR | 1054720 | -6144 | 0.34 |
| 1 MiB Sensor-CSV (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Sensor-CSV (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Sensor-CSV: PhasePack-Modus | Phase + Deflate | – | Phasenvorteil 66994 B | – |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP LZMA | 1653 | 1046923 | 36.70 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.XZ · 0 | 1656 | 1046920 | 5.48 |
| 1 MiB periodisch + Abweichungen (1048576) | SimpleOffice PhasePack | 1783 | 1046793 | 93.67 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.XZ · 9e/4MiB | 1948 | 1046628 | 159.50 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Bzip2 · 9 | 9593 | 1038983 | 158.82 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Deflate · 9 | 22931 | 1025645 | 15.28 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.GZ · 9 | 22944 | 1025632 | 16.94 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Deflate · 1 | 30770 | 1017806 | 1.17 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR.GZ · 1 | 30801 | 1017775 | 1.58 |
| 1 MiB periodisch + Abweichungen (1048576) | ZIP Store | 1048698 | -122 | 0.50 |
| 1 MiB periodisch + Abweichungen (1048576) | TAR | 1054720 | -6144 | 0.45 |
| 1 MiB periodisch + Abweichungen (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB periodisch + Abweichungen (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB periodisch + Abweichungen: PhasePack-Modus | Phase + Deflate | – | Phasenvorteil 21662 B | – |
| 1 MiB Pseudozufall (1048576) | SimpleOffice PhasePack | 1048604 | -28 | 67.38 |
| 1 MiB Pseudozufall (1048576) | ZIP Store | 1048698 | -122 | 0.50 |
| 1 MiB Pseudozufall (1048576) | ZIP Deflate · 1 | 1049018 | -442 | 21.08 |
| 1 MiB Pseudozufall (1048576) | ZIP Deflate · 9 | 1049018 | -442 | 22.24 |
| 1 MiB Pseudozufall (1048576) | TAR.GZ · 9 | 1049085 | -509 | 22.11 |
| 1 MiB Pseudozufall (1048576) | TAR.GZ · 1 | 1049124 | -548 | 21.51 |
| 1 MiB Pseudozufall (1048576) | TAR.XZ · 9e/4MiB | 1049476 | -900 | 202.17 |
| 1 MiB Pseudozufall (1048576) | TAR.XZ · 0 | 1049620 | -1044 | 119.78 |
| 1 MiB Pseudozufall (1048576) | ZIP Bzip2 · 9 | 1053540 | -4964 | 99.51 |
| 1 MiB Pseudozufall (1048576) | TAR | 1054720 | -6144 | 0.38 |
| 1 MiB Pseudozufall (1048576) | ZIP LZMA | 1063039 | -14463 | 240.28 |
| 1 MiB Pseudozufall (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Pseudozufall (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Pseudozufall: PhasePack-Modus | Originalbytes | – | kein Phasenmodell | – |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP LZMA | 2097 | 4192207 | 134.96 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.XZ · 0 | 2120 | 4192184 | 18.54 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.XZ · 9e/4MiB | 2432 | 4191872 | 420.00 |
| 4 MiB periodisch + Abweichungen (4194304) | SimpleOffice PhasePack | 2691 | 4191613 | 331.69 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Bzip2 · 9 | 26226 | 4168078 | 614.20 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.GZ · 9 | 89345 | 4104959 | 60.10 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Deflate · 9 | 89347 | 4104957 | 58.71 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Deflate · 1 | 118837 | 4075467 | 4.06 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR.GZ · 1 | 118853 | 4075451 | 5.26 |
| 4 MiB periodisch + Abweichungen (4194304) | ZIP Store | 4194426 | -122 | 1.50 |
| 4 MiB periodisch + Abweichungen (4194304) | TAR | 4198400 | -4096 | 1.18 |
| 4 MiB periodisch + Abweichungen (4194304) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 4 MiB periodisch + Abweichungen (4194304) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 4 MiB periodisch + Abweichungen: PhasePack-Modus | Phase + Deflate | – | Phasenvorteil 87728 B | – |
| 4 MiB Pseudozufall (4194304) | SimpleOffice PhasePack | 4194332 | -28 | 259.04 |
| 4 MiB Pseudozufall (4194304) | ZIP Store | 4194426 | -122 | 1.61 |
| 4 MiB Pseudozufall (4194304) | TAR.XZ · 9e/4MiB | 4195288 | -984 | 1524.99 |
| 4 MiB Pseudozufall (4194304) | TAR.XZ · 0 | 4195540 | -1236 | 529.92 |
| 4 MiB Pseudozufall (4194304) | ZIP Deflate · 1 | 4195706 | -1402 | 82.75 |
| 4 MiB Pseudozufall (4194304) | ZIP Deflate · 9 | 4195706 | -1402 | 90.99 |
| 4 MiB Pseudozufall (4194304) | TAR.GZ · 9 | 4195758 | -1454 | 91.84 |
| 4 MiB Pseudozufall (4194304) | TAR.GZ · 1 | 4195764 | -1460 | 89.89 |
| 4 MiB Pseudozufall (4194304) | TAR | 4198400 | -4096 | 1.66 |
| 4 MiB Pseudozufall (4194304) | ZIP Bzip2 · 9 | 4212716 | -18412 | 360.93 |
| 4 MiB Pseudozufall (4194304) | ZIP LZMA | 4251496 | -57192 | 1366.95 |
| 4 MiB Pseudozufall (4194304) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 4 MiB Pseudozufall (4194304) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 4 MiB Pseudozufall: PhasePack-Modus | Originalbytes | – | kein Phasenmodell | – |

## Adaptives Raster: 4 KiB neben 64 KiB

Modus 4 ergänzt den Phase-Strom um adaptive Gruppen, Modus 5 ist derselbe Strom mit Deflate. Die bisherigen Formate 0–3 unverändert lesbar. Ein Typ-2-Rahmen steht für einen 64-KiB-Bereich, dessen Inhalt aus bis zu 16 Teilrahmen à 4 KiB besteht (letzter ggf. kürzer). Teilrahmen dürfen nicht nochmals geschachtelt sein. Der Encoder versucht die Unterteilung nur, wenn der Datenbereich wenigstens 8 KiB groß ist und eine sichere Byte-Untergrenze sie nicht schon ausschließt. Dann erhält jede 4-KiB-Region bei Bedarf eine eigene Phase. Die Unterteilung muss inklusive Daten und Rahmen gegen den 64-KiB-Rahmen gewinnen. Die endgültige Archivwahl vergleicht weiterhin die vollständigen Kandidaten, auch mit Deflate und Original. Das garantiert den kleinsten **versuchten** Kandidaten, nicht ein globales Optimum über alle denkbaren Modelle. Überlagerte Träger für dieselben Positionen bleiben davon getrennt.

Zusatzprüfung auf 1 MiB mit neuer 137-Byte-Periode alle 4 KiB: 35.826 Byte adaptiv statt 41.616 Byte bester bisheriger Kandidat (5.790 Byte weniger, rund 14 %). Mit gleichbleibender Periode blieb 64 KiB gewählt; bei Pseudozufall blieben die Daten unverändert. Byteidentischer unabhängiger Decoder-Rundlauf lokal grün. Einzelmessung des adaptiven Beispiels ca. 1.262 ms, keine Laufzeitgarantie. Die Tabelle oben bleibt Referenz des vorherigen Vergleichslaufs; die durchgehende CI ermittelt sie für jeden neuen Stand neu.


## Generatorphase: reproduzierbares Rauschen plus Welle

Für ein geeignetes Stück kann PhasePack statt frei gespeicherter Bytes einen bekannten mathematischen Generator und dessen 32-Bit-Anfangszustand speichern. Unterstützt sind Xorshift32 (Schritte 13/17/5, Zustand ungleich null) und LCG32 (Multiplikator 1664525, Inkrement 1013904223, modulo 2³²). Startzustand zuerst little-endian ausgeben und erst dann weiterschalten. PhasePack rät nicht alle Seeds durch: Es rechnet die ersten 16 ausgerichteten Wörter zurück; mindestens vier müssen denselben Anfangszustand ergeben. Ein paar Änderungen am Anfang sind deshalb tolerierbar. Der Offline-Entpacker übernimmt keine fremden Generatoren, Skripte oder Formeln, und unbekanntes Pseudozufallsrauschen bleibt unverändert oder wird vom bisherigen besten Verfahren gepackt.

Der Generatorstrom benutzt dieselben 64/4-KiB-Grenzen, Literal- und Phasenrahmen. Rahmen 3 trägt Typ (u8, 1 Xorshift32 / 2 LCG32), Zustand (u32 big-endian) und die üblichen Positionsdeltas mit Ersatzbyte. Rahmen 4 hat denselben Kopf; danach folgt ein normaler periodischer Phasenkörper über **(Original − Generator) mod 256** mit exakten Korrekturen. Der Decoder bildet die Summe modulo 256. So kann dieselbe Position gleichzeitig einen Generatoranteil und eine Welle haben, nicht nur verschiedene Modelle in verschiedenen Blöcken. Ein dichtes oder unbekanntes Mischsignal kann den Startwert verdecken; der Encoder hat keine blinde Trennung beliebiger Wellen und kein frei eingebettetes Programm. Ungeeignete Dateien bleiben im besten bisherigen Modus; der Zusatzgewinn wird gegen den besten vollständigen Kandidaten **ohne** Generator ausgewiesen, nicht nur gegen Deflate.

Die Offline-HTML aus diesem Stand liest weiterhin Modi 0–5, alte HTML-Entpacker lehnen die neuen Modi 6/7 ab. Für neue Archive gegebenenfalls den aktualisierten Entpacker einmal herunterladen. Die Grenze bleibt 4 MiB. Nur zwei fest eingebaute Rechenregeln, begrenzte Rahmen, streng steigende Korrekturpositionen und CRC-Prüfung vor Ausgabe; kein Kontakt zum Netz und keine Dateiausgabe für ungültige Archive. CRC ist weiterhin keine Authentifizierung.

Die CI führt die synthetischen Kontrollen sowie reale PDF- und synthetischem JSON-Korpus v2 mit beiden 7-Zip-Profilen aus. Lokal reproduzierbar:

```sh
fixture_dir="$(mktemp -d)"
fixture="$fixture_dir/phasepack-structured-json-v2.json"
python -m tools.phasepack_benchmark_json "$fixture"
python -m tools.benchmark_simpleoffice_file --generators-only \
  libs/jbig2enc/fcd14492.pdf "$fixture"
```

Der v2-Korpus ist deterministisch: 3.106.538 Byte, SHA-256 `bde41d7ba1ced74dae294c1db88b9a1b66c1392948f80dab74c6b90bc06bcc6b`. Die früheren Messungen für Font-Awesome-Metadaten gehören zum historischen Korpus v1 und sind nicht direkt mit v2 vergleichbar.

Weitere reale Dateien von 1–4 MiB können als Argumente übergeben werden. Der Vergleich liest sie lokal, druckt Namen und SHA-256, veröffentlicht keine Eingabedateien, und misst auch PhasePack ohne Generator-Suche. Für private Daten ist der Vergleich in SimpleOffice vorgesehen.

[Messwerte mit fünf echten Dateien und zwei synthetischen Generatorfällen](SIMPLEOFFICE_PHASEPACK_GENERATORS_BENCHMARK.md).

### Startwert aus deinem eigenen Programm übergeben

Eine durchgehende Welle kann alle vollständigen 32-Bit-Wörter verändern. Dann reicht die automatische Startwertsuche nicht. Für bekannte Quelldaten kann der Erzeuger seinen **nicht geheimen** Startzustand beim Packen direkt übergeben:

```sh
python -m tools.pack_phasepack daten.bin daten.simpleoffice-phasepack \
  --generator xorshift32 --first-word 0x9fe5a025
```

Alternativ in Python: `pack(data, "daten.bin", generator_hint=GeneratorHint(1, 0x9fe5a025))`; `GeneratorHint` wird aus `app.simpleoffice_file_generators` importiert. Für LCG32 ist die ID 2 bzw. `--generator lcg32`. Der Startwert bezeichnet das erste vollständig ausgegebene 32-Bit-Wort an Byteposition null, nicht den Zustand vor einem eventuell separat ausgeführten PRNG-Schritt. Diese Version unterstützt Quellen, die ab Byte null durchgehend diesem Generator folgen; keine frei definierbaren Offsets, keine Formel und keine beliebige Generatordatei. Den Hinweis gibt es in API und Kommandozeile, nicht als neues Feld im Dokumentbereich.

PhasePack versucht den Hinweis neben den normalen Kandidaten und korrigiert jede Abweichung. Ein falscher Startwert verändert deshalb nicht die Originaldaten. Wenn er nichts spart, wird er nicht verwendet. Der Offline-Entpacker benötigt keinen zusätzlichen Startwert; die benötigten Blockzustände stehen ohnehin im bisherigen Archivformat. Generatoren und der übergebene Startwert sind kein Schutz für Geheimnisse. Die CLI überschreibt keine vorhandenen Zielarchive und entfernt eine neu angelegte Teilausgabe bei gemeldeten Schreib- oder Abschlussfehlern. Ein Prozessabbruch oder ein Dateisystemfehler, der auch das Entfernen verhindert, kann weiterhin eine Teildatei hinterlassen.

## PDF: LZW-Bitstruktur je Datei kombinieren

Bei einem PDF mit direkt gespeicherten LZW-Streams probiert der Encoder pro Datei drei verlustfreie Anordnungen der LZW-Codewörter: obere Bits als Bytes, als Halbbytes oder jeweils als eigene Bitebene. Für **jede** Anordnung wird separat gemessen: starkes Deflate allein sowie, wenn ein Modell passt, 64-KiB-Phase, adaptive 4/64-KiB-Phase und Generator mit exaktem Rest vor starkem Deflate. Stärkeres, normales Deflate ohne Vorstufe und sämtliche bisherigen Datei-Optionen bleiben im Rennen. Der Gewinner ist das kleinste **vollständige** getestete Archiv einschließlich aller Kopfdaten, nicht ein theoretisches Optimum. Ein explizit gegebener Startwert ist nur in der ursprünglichen Reihenfolge gültig und wird nach einer Umsortierung nicht übernommen.

Die Analyse ist Bestandteil des Packens; sie ist nicht die Benchmark-Methode und hängt nicht von Dateiendung, Vorwissen zum Dokument oder externen Programmen ab. In **Kompression vergleichen** sieht man Kandidatengrößen und **Vorteil der PDF-Vorstufe** gegenüber dem besten Profil ohne Vorstufe. Ist die Zahl negativ oder null, wird die Vorstufe nicht ausgewählt. PDFs ohne unterstütztes LZW, etwa JBIG2- oder Flate-PDFs, bleiben beim normalen Ablauf. Bereits gepackte Objektdaten werden nicht als Bilder oder Text analysiert; die Vorstufe sortiert nur bereits kodierte LZW-Wörter um.

Neue Archivmodi 8 (Deflate über PDF-Layout) und 9 (Deflate über Phase/Generator über PDF-Layout). Modus 9 speichert zunächst die Layoutgröße als u32 und einen Typ 1/4/6 für den jeweiligen PhasePack-Strom. Layoutkopf `LZWP`: Anordnung u8 (0 Byte, 1 Halbbyte, 2 vier Bitebenen), drei reservierte Nullbytes, fünf u32 (Streamzahl, Literalbytes, Anzahl Codewörter, Länge oberer Ebene(n), Länge Restbytes); dann pro erfasstem Stream drei u32 für Literalstrecke, Codewortanzahl und Restlänge. Darauf folgen verbliebene Originalbytes, niederwertige Codebytes, obere Ebenen sowie Füllbits und zusätzliche Restbytes. Alle Kopfzahlen sind Big Endian. Beim Wiederaufbau bleiben alle Originalbytes einschließlich Metadaten, Streamenden und möglicher Signaturen unverändert. Modi 0–7 sind mit der neuen Offline-HTML weiter lesbar; alte HTML-Entpacker lehnen die neuen Modi ab.

Nur einfache, direkt begrenzte LZW-Streams mit Standard-EarlyChange werden erkannt. Keine LZW-Dekompression zu unbeschränkten Pixeldaten, keine PDF-Umsetzung, kein Netzwerk. Bereits vorhandene Archivgrenze 4 MiB für das Original, höchstens 4.096 Streams und maximal doppelte Originalgröße plus 4.096 Byte für die reversible Zwischenbeschreibung. Der Decoder prüft alle Teilgrößen, Codes, Endmarkierungen und die CRC des gesamten Originals, bevor er eine Datei anbietet. Ein Paket, das mehr Rechenzeit kostet und keine Bytes spart, erhält keinen Vorrang.

### Reale Vergleichsdatei `fcd14492.pdf`

1.178.352 Originalbytes, 189 Seiten, 344 LZW-Streams, kein JBIG2-Stream. Trotz Ablage im JBIG2-Ordner ist diese Datei ein LZW-Beispiel. Dieselbe Datei lässt sich mit `python -m tools.benchmark_simpleoffice_file --generators-only libs/jbig2enc/fcd14492.pdf` nachmessen.

| PhasePack-Kandidat | Archivgröße in Byte |
| --- | ---: |
| Bisheriges Deflate ohne Vorstufe | 1.067.876 |
| Starkes Deflate ohne Vorstufe | 1.065.553 |
| LZW-Bytes + starkes Deflate | 1.092.083 |
| LZW-Bytes + adaptive Phase + starkes Deflate | 1.092.913 |
| LZW-Halbbytes + starkes Deflate | 1.070.799 |
| LZW-Halbbytes + adaptive Phase + starkes Deflate | 1.071.139 |
| LZW-Bitebenen + starkes Deflate | **1.044.946** |
| LZW-Bitebenen + 64-KiB-Phase + starkes Deflate | 1.054.141 |
| LZW-Bitebenen + adaptive Phase + starkes Deflate | 1.056.025 |

Die Zusatzphasen und der fehlende Generator-Kandidat werden beim Packen nicht erzwungen. Der Sieger spart 20.607 B gegenüber dem stärksten untransformierten PhasePack-Profil und 22.930 B gegenüber dem bisherigen PhasePack. Das unveränderte Dokument wurde aus jedem angebotenen Archivmodus und jeder gemessenen Anordnung im Offline-JavaScript wiederhergestellt. Lokal dauerte die vollständige Suche im Median dreier Packläufe rund 5,37 s, vorher rund 0,68 s. Der vorhandene 7-Zip-23.01-CI-Messwert für dieselbe Datei war 1.055.369 B; das ist ein Größenvergleich, kein Laufzeitvergleich zwischen verschiedenen Rechnern.

## Strukturmodelle über mehrere Dateiformate

PhasePack erkennt Formate anhand von Signaturen oder begrenzten Proben im Inhalt. Eine Dateiendung allein reicht nicht. **Kompression vergleichen** zeigt den erkannten Typ, die Größe aller getesteten Kandidaten und den Vorteil des besten Strukturmodells gegenüber dem besten Kandidaten ohne diese zusätzliche Vorstufe. Ist der Vorteil nicht positiv, bleibt es beim üblichen Archiv. Die Suche findet das kleinste vollständige Archiv unter den versuchten Modellen, nicht ein theoretisches Optimum.

| Eingabe | Reversible Modelle |
| --- | --- |
| WAV PCM und IEEE-Float mit unterstützt aufgebautem RIFF; AIFF PCM | Bytepositionen pro Sample und Kanal getrennt; Differenz zur vorherigen Probe pro Spur |
| BMP (unkomprimierte 8-, 24- und 32-Bit-Raster), binäres PGM/PPM | Pixel-/Byte-Spuren, horizontale oder vertikale Nachbardifferenz; ungenutzte Zeilenbytes bleiben erhalten |
| UTF-16/32 mit BOM | Kodierungseinheiten zu Byte-Spuren umordnen; BOM und Restbytes erhalten |
| UTF-8-Text, JSON/JSONL, XML/HTML/SVG, CSV/TSV | Umkehrbare Spuren für Buchstaben, Ziffern, Leerraum, Mehrbyte- und Sonderzeichen; bei gleichförmigen CSV/TSV zusätzlich rohe Spalten trennen, auch bei RFC-artiger Quotierung |
| PDF mit direkt begrenzten LZW-Streams | Die getrennt beschriebenen PDF-LZW-Kandidaten |
| PNG, JPEG, GIF, WebP, TIFF, PSD, ZIP/Office, GZIP, 7z, XZ, Zstandard, FLAC, Ogg, MP4/ISO-BMFF, ELF, PE oder nicht unterstützte Varianten | Signatur erkannt, keine neue Umkodierung; bisherige allgemeine Verfahren bleiben verfügbar |

Text und Tabellen werden **nicht** semantisch neu gespeichert. Escape-Sequenzen, Zeilenenden, Trennzeichen, Metadaten und Originalbytes bleiben unverändert. Erkennung von Textfamilien ist eine Heuristik und keine Dokumentvalidierung. Es wird kein eingebetteter Code gestartet und kein Fremdparser zur Rekonstruktion benutzt.

Modus 10 ist starkes Deflate über eines der Layouts `GRID`, `TEXT` oder `COLS`. Alle Kopffelder sind Big Endian. `GRID` speichert Prädiktortyp, Gruppengröße, reservierte Null, Start, Anzahl Zeilen/Spalten und Zeilenlänge; danach Prefix/Suffix, Byte-Spuren und Zeilenfüllbytes. Prädiktoren sind unverändert, Vorgänger in derselben Zeile oder darüber, jeweils Differenz modulo 256. `TEXT` speichert die Anzahl Steuerbytes und pro Steuerbyte Spur in den oberen drei Bits, Länge minus eins in den übrigen fünf Bits, gefolgt von den Zeichenspuren. `COLS` speichert Separator, Spaltenzahl, abschließenden Zeilenumbruch und Zeilenzahl, danach spaltenweise u16-Feldlängen und die Feldbytes. Ausgabe bleibt auf 4 MiB begrenzt; das Layout darf maximal doppelte Originalgröße plus 24 Bytes belegen. Abgeschnittene oder widersprüchliche Layoutdaten werden vor einem Download abgelehnt. Ältere Offline-Entpacker lehnen Modus 10 ab; die aktualisierte HTML-Datei liest weiterhin alle älteren Modi.

Reproduzieren: `python -m tools.benchmark_simpleoffice_file_structures DATEI [WEITERE_DATEIEN ...]` zeigt Typ, Kandidaten, Zeit und die Abweichung gegenüber abgeschalteter Struktursuche. Bei schon komprimierten Formaten ist ein Nullgewinn ein normales Ergebnis.

[Vollständige Vergleichstabelle mit realen und synthetischen Dateien](SIMPLEOFFICE_PHASEPACK_STRUCTURES_BENCHMARK.md).


### Quoted CSV aus dem Datenlogger

Das bestehende `COLS`-Layout speichert rohe Felder. PhasePack nutzt es auch für regelmäßige CSV/TSV mit Anführungszeichen, verdoppelten Anführungszeichen, Trennzeichen in Feldwerten und eingebetteten Zeilenumbrüchen. CRLF, letzte leere Zelle, Original-Quoting und eventuell fehlender abschließender Zeilenumbruch bleiben unverändert. Ist ein Feld beschädigt, sind Zeilen unterschiedlich breit oder wird eine Grenze überschritten, werden keine Spalten erzwungen. Die begrenzte Formaterkennung darf eine am Probenrand abgeschnittene Zeile ignorieren, sofern drei vollständige gleich breite Zeilen erkannt wurden. Die vollständige Spaltenkodierung bleibt strikt. Keine Änderung am Offline-Entpacker oder am Archivformat.

Reproduzieren: `python -m tools.benchmark_simpleoffice_datalogger_archives` verwendet `csv_content()` mit 10.000 synthetischen Messungen pro Variante. Keine echten Nutzerdaten. Der CI-Lauf verlangt echte 7-Zip-Schnell-/Kleinprofile inklusive bytegleicher Extraktion; lokale Messungen ohne 7-Zip sind als solche markiert.

Lokaler Median aus drei Durchläufen je Profil, Python 3.12.16 auf Linux/x86-64:

| Datenlogger-CSV | Original | PhasePack Spalten / Zeit | Starkes PhasePack-Deflate ohne Struktur | ZIP-LZMA / Zeit |
| --- | ---: | ---: | ---: | ---: |
| Einfach | 1.123.406 B | 60.065 B / 3.017,11 ms | 62.525 B | 45.551 B / 127,46 ms |
| Komma und doppelte Anführungszeichen | 1.193.406 B | 60.436 B / 3.201,41 ms | 62.423 B | 46.184 B / 104,46 ms |
| Zusätzlich eingebettetes CRLF | 1.263.406 B | 60.900 B / 3.365,89 ms | 63.930 B | 46.715 B / 100,49 ms |

Für diese Eingaben gewinnt das Spaltenmodell innerhalb von PhasePack, aber nicht gegen ZIP-LZMA. Die Packzeiten zählen die automatische Suche; 7-Zip war lokal nicht installiert. Der Python-Encoder und unveränderte Offline-JavaScript-Entpacker haben alle drei Archive bytegleich geprüft.

### WAV: reversible sample prediction / PCM1

Zusätzlich zu Byte-Spuren versucht PhasePack für RIFF PCM mit 16 Bit und ein oder zwei Kanälen Vorhersagen aus einem oder zwei vorherigen **ganzen Samples**. Bei Stereo kann die zweite Spur zuerst als Differenz zum linken Kanal dargestellt werden. Maximal drei kleine Ausschnitte bestimmen die zwei zu messenden Kandidaten. Nur der kleinste vollständige Archivkandidat gewinnt. Andere WAV-Typen und AIFF behalten ihre bisherigen Pfade.

Modus 10 unterstützt zusätzlich das Layout `PCM1`: Magic (4 B), Startoffset (u32 LE), Abschnittslänge (u32 LE), Kanäle (u8), Prädiktorordnung (u8: 1 oder 2), Stereo-Differenz (u8: 0 oder 1). Darauf folgen der unveränderte Präfix, der Abschnitt in Kanalreihenfolge (pro Kanal erst alle niedrigen, dann alle hohen Bytes des Zigzag-kodierten modularen 16-Bit-Rests), und der unveränderte Suffix. Decoder prüft die exakte Länge und CRC des Originals. Ältere Offline-Helfer lesen die zusätzlichen `PCM1`-Archive nicht; nutze den aktualisierten Helfer. Alle alten Layouts bleiben lesbar.

EN: Mono/stereo 16-bit RIFF PCM now competes with bounded whole-sample prediction and optional stereo decorrelation. Only the smallest complete archive wins. The WAV envelope is kept byte-exact. Existing archives remain decodable; new PCM1 archives require the updated offline helper.

Lokale Messung (Linux, Python 3.12.16; Packen, Median aus drei Durchläufen). Quellen und Referenzeinstellungen: [WAV-Benchmark in #1545](https://github.com/JensKapitza/SimpleOffice4Me/pull/1545#issuecomment-7602204934).

| Eingabe | PhasePack vorher (B / ms) | Mit PCM1 (B / ms) | FLAC 12 (B / ms) |
| --- | ---: | ---: | ---: |
| Alarm, 1.176.556 B | 539.877 / 2.725,09 | 300.089 / 3.024,44 | **174.042 / 190,83** |
| Kurze Kanalansagen, 561.530 B | 269.479 / 1.222,37 | 235.260 / 1.425,12 | **187.916 / 166,38** |
| Künstliche Welle, 1.048.634 B | 260.866 / 949,48 | **105.705 / 1.670,63** | 164.061 / 261,45* |

Alle drei vollständigen Originale aus PhasePack bytegleich rekonstruiert. FLAC 12 bleibt bei den zwei realen Quellen kleiner. *Bei der künstlichen WAV stellte FFmpeg/FLAC die Samples, aber nicht die komplette WAV-Datei wieder her. Laufzeiten aus den Läufen vor und nach der Änderung, keine CI-Grenzwerte.

### SQLite: reversible page groups / SQL1

PhasePack erkennt vollständige SQLite-Dateien anhand der Kennung und des Seitenrasters (siehe [SQLite-Dateiformat](https://www.sqlite.org/fileformat2.html)). Es startet SQLite nicht und führt keine Abfragen auf der Eingabe aus. Die erste Seite bleibt unverändert; weitere Seiten werden nach ihrem ersten Byte in fünf feste Gruppen sortiert (vier B-Tree-Kennungen und ein Rest). Dies ist nur ein Muster, keine Interpretation von Datenbankinhalten. In jeder Gruppe werden 32, 128 oder 256 Bytes pro Seite als eigene Spur zusammengelegt. Gewählt wird automatisch das kleinste vollständige Archiv, auch wenn es keinen Vorteil durch SQLite-Gruppierung gibt.

Modus 10, Layout `SQL1`: Magic (4 B), Seitengröße (u32 BE), Präfixlänge (u16 BE), unveränderte erste Seite, ein Gruppencode je Folgeseite in Originalreihenfolge (0–4), danach pro Gruppe alle Präfixe und dann alle Seitenreste. Kodierung der Gruppencodes: 1/2/3/4 für erstes Byte 2/5/10/13, sonst 0. Größen, Grenzen und Original-CRC werden offline geprüft. Der aktualisierte Offline-Helfer ist für neue SQL1-Archive erforderlich und liest auch ältere Archive.

Wichtig: Ein Archiv enthält die eingestellte Datei bytegenau, nicht automatisch eine konsistente Sicherung einer laufenden SQLite-Datenbank. Bei einer laufenden Datenbank zuerst einen SQLite-Backup-Snapshot erzeugen, damit noch nicht übertragene WAL-Änderungen nicht fehlen.

EN: SQLite snapshots compete with bounded reversible grouping of their fixed-size pages. No SQLite engine opens the input; the offline decoder restores the original file and metadata, not hidden sidecars. Use a consistent snapshot rather than copying a live database file on its own.

Referenzmessung: `python -m tools.benchmark_simpleoffice_sqlite`, im CI mit `--require-7z`; ZIP Deflate 9, ZIP LZMA und echte 7-Zip-Profile sind unabhängig von der Wahl des App-Formats.

Beispiel aus dem lokalen Vergleich (SQLite erzeugte 15.000 synthetische Messwerte mit Zeit-/Kanalindex, 1.415.168 B, Seiten zu 1.024 B): PhasePack ohne Struktur 389.175 B, starkes ungefiltertes Deflate 370.331 B, SQLite-Seitengruppen 331.745 B, ZIP Deflate 9 369.658 B, ZIP LZMA 192.598 B. ZIP LZMA bleibt bei diesem Beispiel kleiner und packt schneller (Median 468 ms gegenüber 4.837 ms für PhasePack mit Analyse). Der Offline-JavaScript-Test prüft die komplette Ausgabe; anschließend öffnet SQLite die Testkopie im unveränderlichen Modus und bestätigt Integrität und Zeilenzahl.

### NPY: primitive NumPy arrays as byte tracks

PhasePack recognizes canonical numeric [NPY headers](https://numpy.org/doc/stable/reference/generated/numpy.lib.format.html) (versions 1–3, at most 4 KiB) and checks that dimensions and dtype width exactly describe the available bytes. A one-dimensional array is one row; a two-dimensional array follows its physical C or Fortran order. Supported primitive numbers and booleans are compared using the existing GRID byte-spur, neighbor-delta and row-delta candidates; header and numeric bits stay unchanged. There is no NumPy runtime dependency, no evaluation, and no pickle or object loading. Unsupported headers, objects, structured dtypes, other dimensionalities and unsuitable candidates fall back. The normal size limit and smallest-complete-archive rule remain in force. Existing GRID-capable offline helpers decode these archives unchanged.

DE: Numerische NPY-Arrays nutzen vorhandene GRID-Phasen, wenn dadurch das vollständige Archiv kleiner wird. Ungeeignete Dateien behalten ein allgemeines Profil. Die Vergleichsansicht misst pro Datei; ein besseres Ergebnis gegenüber 7-Zip ist nicht garantiert. Lokal für frei erzeugte Beispieldateien: `python -m tools.benchmark_simpleoffice_file_structures DATEI.npy`.
### TIFF: existing GRID model for contiguous strips

Unkomprimierte klassische Einzelbild-TIFFs in Little oder Big Endian können eine zusätzliche Phase erhalten, wenn 8-Bit-Pixel (Graustufen, RGB oder RGBA) in unmittelbar aufeinanderfolgenden, vollständig beschriebenen Streifen liegen. Die Analyse liest nur begrenzte Headerdaten und kopiert Originalbytes; sie rendert oder entkomprimiert TIFF nicht. Mehrseitige, bereits komprimierte, gekachelte, planare, BigTIFF- oder lückenhafte Varianten werden nicht umsortiert. Das normale PhasePack bleibt verfügbar.

Kein neues Archivlayout und kein neuer Decoder: Der bestehende GRID-Modus konkurriert mit den bisherigen Profilen. Für das RGB-Beispiel gewinnt die Nachbar-Differenz: 355.431 statt 411.569 B mit starkem Deflate ohne Vorstufe. ZIP LZMA bleibt bei 316.415 B kleiner. Bei einer TIFF-Graustufenseite gewann keine TIFF-Phase. [Dateien, Einstellungen und Referenzmessung](https://github.com/JensKapitza/SimpleOffice4Me/pull/1545#issuecomment-7606184794). CI: `python -m tools.benchmark_simpleoffice_tiff --require-7z --runs 1`.

EN: TIFF 6.0 single-image, uncompressed contiguous 8-bit strips are optional candidates for the same reversible GRID layout. Unsupported or losing layouts fall back to ordinary PhasePack. No decoder or offline package-format change.

### Näherung plus exakter Rest (QNT1)
Für geeignete Dateien probiert der Encoder ein grobes Modell: von jedem Byte bleiben im Modell nur die oberen Bits. Die übrigen 1, 2, 3 oder 4 Bits werden als kompakter, unabhängiger Korrekturstrom gespeichert. Kleine Stichproben am Anfang, in der Mitte und am Ende wählen, ob eine Kandidatin vollständig berechnet wird. Das ist eine begrenzte Suche, keine Garantie auf ein globales Optimum. Gewählt wird das kleinste vollständige Archiv aus den tatsächlich getesteten Kandidaten, inklusive Header und Korrekturen. Zufallsdaten und kleine Dateien können beim bisherigen Verfahren bleiben.

Der vorhandene Strukturmodus 10 erhält das Layout `QNT1`: Kennung, Breite (ein Byte), ein Modellbyte pro Originalbyte, danach die gepackten Korrekturbits (niedrigste Bits zuerst, letzte ungenutzte Bits null). Ein passender Offline-Entpacker rekonstruiert jedes Originalbyte und prüft wie bisher Länge und CRC. Fehlt der Rest oder ist er beschädigt, wird keine Datei ausgegeben. Kein Ersatz für Übertragungs-Fehlerkorrektur: Die nötigen Korrekturinformationen müssen im Archiv vorhanden sein.

### Packzeit: exakt gleiche Kandidaten mit weniger Python-Arbeit

Der Encoder zählt ungleiche Bytepositionen exakt in einer Ganzzahloperation. Jede Korrektur kostet mindestens zwei Bytes; Kandidaten, die damit schon nicht mehr gewinnen können, werden gar nicht erst als Bytefolge aufgebaut. Es gibt keine Stichprobenabkürzung, keine abweichende Gewinnersuche und kein neues Archivformat. Die CI vergleicht Archive und Kandidatengrößen gegen die bisherige skalare Verarbeitung, inklusive Grenzen der variablen Ganzzahlkodierung.

Lokaler Vergleich: Median aus drei Packläufen je Encoder, gleiche Eingaben, Python 3.12.16; alle Kandidatengrößen und Archiv-SHA-256 vor/nach Änderung identisch. Die Werte sind keine Garantie und kein CI-Zeitlimit.

| Testdatei | PhasePack-Archiv (B) | Vorher (s) | Nachher (s) |
| --- | ---: | ---: | ---: |
| RGB-TIFF aus Projektlogo | 355.431 | 8,947 | 6,165 |
| TIFF-Graustufenseite | 11.539 | 0,515 | 0,431 |
| LZW-Beispiel-PDF | 1.044.949 | 5,271 | 3,297 |
| WAV-Alarmton | 300.089 | 2,971 | 1,500 |
| Mehrzeilige Datenlogger-CSV | 60.900 | 3,243 | 1,705 |
| SQLite-Messdaten | 334.810 | 4,316 | 2,080 |

EN: exact mismatch counting and provable lower bounds skip building losing payloads; the wire format, selected archive and all scored sizes stay unchanged.

### Bis zu vier Kompressionsdurchläufe

Der Dokumentvergleich zeigt die gewählte Dateiphase, den Packer der ersten Stufe und die weiteren Schritte getrennt. Die Übersicht enthält Original- und Endgröße samt Packzeit sowie kleinsten und größten gemessenen komprimierenden Konkurrenten. Unkomprimiertes TAR und ZIP Store bleiben Referenzwerte; Runde 0 heißt gespeicherte Originalbytes.

Unter **Kompression vergleichen → Bis zu vier Kompressionsdurchläufe testen** untersucht PhasePack das beste normale komprimierte Ergebnis weiter. Pro Runde konkurrieren Deflate, reversible Byte-Differenzen und bei geeigneter Stichprobe grobe Bytes mit separat erhaltenen Rundungsresten. Die ungerundete Kette bleibt immer im Vergleich. Gewinnen bei CSV die Feldspuren, prüft PhasePack zusätzlich einen Deflate-Filter für den ersten Durchlauf. Die Übersicht zeigt vollständige Archivgrößen für Runde 2, 3 und 4. Falls nichts kleiner wird, bleibt das normale Ergebnis erhalten. Die gewöhnliche Downloadoption bleibt unverändert. Das ist eine begrenzte Suche, keine Garantie auf ein globales Optimum.

Modus 12: vorhandener innerer Kompressionsmodus (u8), Anzahl zusätzlicher Durchläufe (u8, 1 bis 3), pro Runde Transformation (u8) und ursprüngliche Rundengröße (u32, Big Endian), danach der letzte komprimierte Datenstrom. Transformation 0 speichert die Bytes direkt, 1 speichert Byte-Differenzen, 2 und 3 trennen jeweils 2 oder 4 niedrige Bits. Die groben Bytes stehen vorne, die niedrigen Bits folgen dicht gepackt vom jeweils niedrigsten Bit aus; nicht belegte Restbits sind null. Der aktuelle Offline-Entpacker dreht die Schritte in umgekehrter Reihenfolge um. Jeder Schritt hat ein festes Größenlimit, verschachtelter Modus 12 ist ausgeschlossen; abschließend werden Originalgröße und CRC geprüft. Erst danach kann gespeichert werden.

### Binäre STL: Eckpunkttabelle und Byte-Spuren

Für Dateien mit Endung `.stl` und exakt passender binärer Dreieckszahl prüft PhasePack zwei verlustfreie Kandidaten: eine Tabelle exakter Eckpunkt-Bytefolgen sowie dieselbe Tabelle mit getrennten Bytepositionen für Normalen/Attribute, Eckpunkte und ihre Indizes. Jede Dreiecksreihenfolge, der ursprüngliche Kopf, die zwei Attributbytes je Dreieck und alle Float-Bitmuster bleiben erhalten. ASCII-STL, zusätzliche Bytes nach dem letzten Dreieck und Dateien außerhalb der Eingabegrenze erhalten kein STL-Modell. PhasePack entscheidet weiterhin erst nach Vergleich der vollständigen Archivgrößen.

Linux/CI mit 7-Zip: `python -m tools.benchmark_simpleoffice_stl --require-7z [DATEI.stl ...]`. Ohne Dateinamen laufen zwei synthetische Modelle (klein und rund 1 MiB); der Vergleich mit öffentlichen Cura-, PrusaSlicer- und Trimesh-Modellen ist im zugehörigen PR dokumentiert. Die automatische Browserprüfung lädt ein STL-Archiv über die Dokumentroute und entpackt es als Datei ohne Netzwerkzugriff.

Modus 10, Layout `STL1`: Kennung (4 B), unveränderte 84 Header-Bytes, Eckpunktzahl (u32 LE), Variantenbyte (0 = direkt, 1 = getrennte Byte-Spuren). Es folgen 14 B je Dreieck (12 B Normale und 2 B Attribut), 12 B je eindeutiger Eckpunkt und drei LE-Eckpunktindizes je Dreieck (1, 2 oder 3 B, aus der Tabellengröße abgeleitet). Bei Variante 1 wird jede der drei Sektionen für sich nach Byteposition gruppiert. Länge, Referenzgrenzen und ursprüngliche CRC werden vor dem Speichern geprüft. Ein neuer Offline-Helfer ist für STL1 nötig; er liest weiterhin ältere Archive.

### Binäre PLY-Punktwolken: vorhandene GRID-Phasen

Das erste `vertex`-Element in binärem PLY 1.0 kann als Raster gleich langer Punktdatensätze analysiert werden. PhasePack prüft unveränderte Byte-Spuren und Nachbardifferenzen mit derselben Größenentscheidung wie bei Bildern. Die Byte-Reihenfolge der Originalwerte bleibt unverändert; Tiny-Dateien, Listeneigenschaften, nicht unterstützte Varianten und ASCII-PLY laufen wie bisher. Die Kopferkennung ist auf 4 KiB und Punktdatensätze bis 32 Bytes beschränkt. Der Dateikopf und alle späteren Elemente (etwa Flächen) werden unverändert mitgepackt. Es gibt keinen neuen Archivmodus: Alle vorhandenen Offline-Helfer mit GRID-Unterstützung können diese Archive lesen.

`SIMPLEOFFICE_REQUIRE_7Z=1 python -m unittest -v tests.test_simpleoffice_file_ply` prüft beide Byte-Reihenfolgen und misst einen 1-MiB-Datensatz mit tatsächlicher 7-Zip-Rückprüfung. Für eigene Dateien zeigt `python -m tools.benchmark_simpleoffice_file_structures DATEI.ply` beide ausprobierten Modelle.

### Feld-Spuren plus adaptive Blockphasen bei CSV/TSV

Bei erkannten CSV/TSV ab 64 KiB prüft der Encoder zusätzlich, ob auf die exakten Feld-Spuren (`COLS`) eine 64-KiB-Phase oder eine adaptive Phase aus 4-/64-KiB-Blöcken passt. Kosten der zweiten Stufe zählen zur fertigen Archivgröße. Kleine Dateien, nicht passende Tabellen und größere Kandidaten bleiben bei der bisher kleinsten Variante. Ein Generator wird für die Spaltenstufe nicht aus Originaldaten übernommen. Der Decoder setzt zuerst das Zwischenlayout und daraus die Originalfelder samt Quotierung, eingebettetem Zeilenumbruch und Dateiname wieder zusammen.

Modus 11: 4 B unkomprimierte COLS-Zwischenlänge (u32 BE), 1 B Blockmodus (1 oder 4), dann zlib über dem exakten Phasenstrom. Das Zwischenlayout ist auf zweimal Originalgröße plus 24 Bytes begrenzt; der Decoder akzeptiert dafür ausschließlich COLS und prüft am Ende Originalgröße und CRC. Für ein Archiv im neuen Modus muss der Offline-Helfer dieser Version mitgegeben werden. Der neue Helfer liest auch alle bisherigen Modi. Der Dateiname und die PhasePack-Endung ändern sich nicht.

Reproduzieren: `SIMPLEOFFICE_REQUIRE_7Z=1 python -m unittest -v tests.test_simpleoffice_file_hybrid`. Die neue Option wird nur verwendet, wenn das komplette Archiv kleiner ausfällt; ein echter 7-Zip- und ein weiterer ZIP/TAR-Vergleich bleiben im Prüfprotokoll sichtbar.

### Optionaler Zstd-Packer für vorhandene Dateiphasen

Im Dokumentvergleich kann Zstd ausdrücklich als Alternative getestet werden. Ausgewählt werden höchstens zwei bestehende Strukturphasen nach Deflate-Größe; nur ein insgesamt kleineres Archiv gewinnt. Standarddownload, Vergleich ohne Zstd und bestehende Archivmodi bleiben unverändert. Fehlt auf dem Server das `zstd`-Programm, wird es nicht nachinstalliert und der reguläre Packer bleibt nutzbar. Es startet höchstens ein Vergleich gleichzeitig; Eingabemenge, Encoderläufe und Zeit sind begrenzt.

Offizielle Linux-Container für amd64 und arm64 enthalten die `zstd`-CLI ausdrücklich. Die Container-CI prüft den PhasePack-Rundlauf im gebauten Image als unprivilegierter App-Benutzer, ohne Netzwerk. Der kombinierte Image-SBOM muss außerdem das versionierte Debian-Paket `zstd` enthalten; eine Python-Bibliothek oder `libzstd1` allein genügt nicht. Auf anderen Installationen bleibt Zstd optional.

SPP1-Modus 13 enthält eine einzige Zstd-Frame ohne Wörterbuch, mit bekannter und begrenzter Ausgabegröße. Nach dem Entpacken folgt dieselbe exakte Strukturrekonstruktion wie bei Modus 10; Originalgröße und CRC bleiben verbindlich. Der aktuelle Offline-Entpacker enthält **fzstd 0.1.1** unter MIT-Lizenz ([Upstream](https://github.com/101arrowz/fzstd/tree/0.1.1), [gepackte Quelle](https://registry.npmjs.org/fzstd/-/fzstd-0.1.1.tgz), SHA-256 `5ed2ee2d3439067be211d0093292c708a831045372342c897437e5a4997c45c5`). Die Bibliothek wird beim Öffnen nicht nachgeladen. Bzip2, reservierte Modi und experimentelle gemeinsame Wörterbücher sind davon getrennt.
