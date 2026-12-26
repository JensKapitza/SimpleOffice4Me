# PhasePack mit Generatoren: Messung an echten und synthetischen Daten

> Historischer JSON-Korpus v1 (die Messwerte unten bleiben unverändert). Die aktuelle CI erzeugt den synthetischen Erstquellen-Korpus v2; v1- und v2-Kompressionsraten sind keine direkten Verbesserungsvergleiche. Den damaligen Eingabebytestrom aus einer Git-Kopie mit Historie außerhalb der Anwendung rekonstruieren:
>
> ```bash
> fixture_dir="$(mktemp -d)"
> git show 7cd033280e4d450084e7b610de3f8034fc68e397:static/fontawesome-free-5.15.3-web/metadata/icons.json > "$fixture_dir/icons.json"
> echo "e2dc05f40b2fc6da6dec4b357a0b6f7adae4475c923c5d9c82fbcbd9f62d48e4  $fixture_dir/icons.json" | sha256sum -c -
> ```
>
> Die Vendor-Dateien und ihre Lizenz sind nur in der ursprünglichen Revision archiviert und gehören nicht zum aktuellen Paket.

Drei Packläufe pro Profil, Median, CPython 3.12.16 unter Linux/x86-64 auf AMD EPYC 9V74. Es zählen alle Archivbytes einschließlich Kopf und Dateiname. ZIP und TAR.XZ sind normale Referenzen; 7-Zip war auf diesem Rechner nicht verfügbar. CI misst beide 7-Zip-Profile automatisch, einschließlich PDF und JSON aus dem Repository. Die Profilparameter stehen in der [PhasePack-Dokumentation](SIMPLEOFFICE_PHASEPACK.md#referenzmessung).

**Ergebnis:** Die synthetische Generatorfolge und der überlagerte Wellenpuls profitieren stark. Bei keiner der fünf realen Dateien hat der Generator einen kleineren Kandidaten geliefert. XML, PDF, JSON und KiCad-Übersetzung waren mit den besten lokal gemessenen ZIP-/TAR.XZ-Profilen kleiner. Das PNG schrumpfte nicht; das unveränderte PNG ist kleiner als jedes gemessene Archiv. Die Suche verlängert die Packzeit bei mehreren realen Dateien, auch wenn sie nichts einspart. Die Laufzeiten sind keine CI-Grenzwerte.

## Prüfdateien

Die ersten zwei Fälle sind bewusst konstruiert (kein allgemeines Resultat für Zufallsdaten). Reale Dateien: GDCM-DICOM-XML, GIMP-Startbild, KiCad-Übersetzung Deutsch, vorhandene JBIG2-Beispiel-PDF und die Font-Awesome-Icon-Metadaten. Keine Nutzerdateien.

- Part3.xml; 2336011 B; SHA-256 9346c5f53ce1495d0128ee0ba716abf35dbc85b08e755cd22c728b1c2c237c12
- gimp-splash.png; 1385954 B; SHA-256 827cf91ca3d63f023bbf3e9b47611b607ee46a0c0ae71d708b44d57394f74e65
- kicad.mo; 1197585 B; SHA-256 6cd508772237932730f01135bf49ee1de45033cf090f24fbe722be9fd74d8556
- fcd14492.pdf; 1178352 B; SHA-256 4bdb5052e72239f7157f0f02a5c725b3c11047f413962801aae687fff66b63ff
- icons.json; 3279270 B; SHA-256 e2dc05f40b2fc6da6dec4b357a0b6f7adae4475c923c5d9c82fbcbd9f62d48e4

## Vollständige lokale Messung

| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |
|---|---|---:|---:|---:|
| 1 MiB Xorshift32 (1048576) | SimpleOffice PhasePack | 136 | 1048440 | 518.03 |
| 1 MiB Xorshift32 (1048576) | ZIP Store | 1048698 | -122 | 0.40 |
| 1 MiB Xorshift32 (1048576) | ZIP Deflate · 1 | 1049018 | -442 | 20.37 |
| 1 MiB Xorshift32 (1048576) | ZIP Deflate · 9 | 1049018 | -442 | 21.31 |
| 1 MiB Xorshift32 (1048576) | TAR.GZ · 9 | 1049079 | -503 | 21.59 |
| 1 MiB Xorshift32 (1048576) | TAR.GZ · 1 | 1049117 | -541 | 22.19 |
| 1 MiB Xorshift32 (1048576) | TAR.XZ · 9e/4MiB | 1049472 | -896 | 213.72 |
| 1 MiB Xorshift32 (1048576) | TAR.XZ · 0 | 1049616 | -1040 | 121.39 |
| 1 MiB Xorshift32 (1048576) | ZIP Bzip2 · 9 | 1053832 | -5256 | 88.09 |
| 1 MiB Xorshift32 (1048576) | TAR | 1054720 | -6144 | 0.39 |
| 1 MiB Xorshift32 (1048576) | ZIP LZMA | 1063016 | -14440 | 244.75 |
| 1 MiB Xorshift32 (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Xorshift32 (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Xorshift32 (1048576) | PhasePack ohne Generator-Suche | 1048604 | -28 | 440.32 |
| 1 MiB Xorshift32: PhasePack-Modus | Generator + exakter Rest + Deflate | – | kein Phasenmodell; Generatorvorteil 1048468 B; 16 gewählte Blöcke | – |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | SimpleOffice PhasePack | 255 | 1048321 | 850.88 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | ZIP Store | 1048698 | -122 | 0.51 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | ZIP Deflate · 1 | 1049018 | -442 | 21.18 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | ZIP Deflate · 9 | 1049018 | -442 | 22.81 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | TAR.GZ · 9 | 1049078 | -502 | 22.04 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | TAR.GZ · 1 | 1049121 | -545 | 21.56 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | TAR.XZ · 9e/4MiB | 1049472 | -896 | 213.71 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | TAR.XZ · 0 | 1049612 | -1036 | 123.98 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | ZIP Bzip2 · 9 | 1053747 | -5171 | 96.34 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | TAR | 1054720 | -6144 | 0.39 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | ZIP LZMA | 1062996 | -14420 | 246.71 |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | 7z LZMA2 · klein | nicht gemessen | – | – |
| 1 MiB Startwert + Wellenpuls + Korrekturen (1048576) | PhasePack ohne Generator-Suche | 1048604 | -28 | 406.41 |
| 1 MiB Startwert + Wellenpuls + Korrekturen: PhasePack-Modus | Generator + exakter Rest + Deflate | – | kein Phasenmodell; Generatorvorteil 1048349 B; 16 gewählte Blöcke | – |
| Part3.xml (2336011) | TAR.XZ · 9e/4MiB | 197496 | 2138515 | 581.79 |
| Part3.xml (2336011) | ZIP LZMA | 201837 | 2134174 | 414.84 |
| Part3.xml (2336011) | ZIP Bzip2 · 9 | 244881 | 2091130 | 183.42 |
| Part3.xml (2336011) | TAR.XZ · 0 | 306604 | 2029407 | 45.48 |
| Part3.xml (2336011) | ZIP Deflate · 9 | 352773 | 1983238 | 68.31 |
| Part3.xml (2336011) | TAR.GZ · 9 | 352797 | 1983214 | 69.33 |
| Part3.xml (2336011) | SimpleOffice PhasePack | 355119 | 1980892 | 1535.99 |
| Part3.xml (2336011) | ZIP Deflate · 1 | 459727 | 1876284 | 11.25 |
| Part3.xml (2336011) | TAR.GZ · 1 | 459766 | 1876245 | 12.76 |
| Part3.xml (2336011) | ZIP Store | 2336127 | -116 | 0.90 |
| Part3.xml (2336011) | TAR | 2344960 | -8949 | 0.64 |
| Part3.xml (2336011) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| Part3.xml (2336011) | 7z LZMA2 · klein | nicht gemessen | – | – |
| Part3.xml (2336011) | PhasePack ohne Generator-Suche | 355119 | 1980892 | 1464.17 |
| Part3.xml: PhasePack-Modus | Deflate ohne Phase | – | kein Phasenmodell; kein Generatormodell | – |
| gimp-splash.png (1385954) | SimpleOffice PhasePack | 1385985 | -31 | 612.56 |
| gimp-splash.png (1385954) | ZIP Store | 1386082 | -128 | 0.63 |
| gimp-splash.png (1385954) | ZIP Deflate · 1 | 1386295 | -341 | 29.62 |
| gimp-splash.png (1385954) | ZIP Deflate · 9 | 1386297 | -343 | 31.24 |
| gimp-splash.png (1385954) | TAR.GZ · 9 | 1386333 | -379 | 30.37 |
| gimp-splash.png (1385954) | TAR.GZ · 1 | 1386372 | -418 | 28.38 |
| gimp-splash.png (1385954) | TAR.XZ · 9e/4MiB | 1386988 | -1034 | 273.59 |
| gimp-splash.png (1385954) | TAR.XZ · 0 | 1387188 | -1234 | 163.87 |
| gimp-splash.png (1385954) | ZIP Bzip2 · 9 | 1391779 | -5825 | 121.85 |
| gimp-splash.png (1385954) | TAR | 1392640 | -6686 | 0.40 |
| gimp-splash.png (1385954) | ZIP LZMA | 1398167 | -12213 | 326.38 |
| gimp-splash.png (1385954) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| gimp-splash.png (1385954) | 7z LZMA2 · klein | nicht gemessen | – | – |
| gimp-splash.png (1385954) | PhasePack ohne Generator-Suche | 1385985 | -31 | 597.12 |
| gimp-splash.png: PhasePack-Modus | Originalbytes | – | kein Phasenmodell; kein Generatormodell | – |
| kicad.mo (1197585) | ZIP LZMA | 282371 | 915214 | 281.22 |
| kicad.mo (1197585) | TAR.XZ · 9e/4MiB | 282440 | 915145 | 283.03 |
| kicad.mo (1197585) | ZIP Bzip2 · 9 | 343668 | 853917 | 73.27 |
| kicad.mo (1197585) | TAR.XZ · 0 | 346352 | 851233 | 46.59 |
| kicad.mo (1197585) | ZIP Deflate · 9 | 386853 | 810732 | 109.78 |
| kicad.mo (1197585) | TAR.GZ · 9 | 386917 | 810668 | 112.98 |
| kicad.mo (1197585) | SimpleOffice PhasePack | 387483 | 810102 | 1401.15 |
| kicad.mo (1197585) | ZIP Deflate · 1 | 436101 | 761484 | 10.98 |
| kicad.mo (1197585) | TAR.GZ · 1 | 436172 | 761413 | 11.55 |
| kicad.mo (1197585) | ZIP Store | 1197699 | -114 | 0.48 |
| kicad.mo (1197585) | TAR | 1208320 | -10735 | 0.37 |
| kicad.mo (1197585) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| kicad.mo (1197585) | 7z LZMA2 · klein | nicht gemessen | – | – |
| kicad.mo (1197585) | PhasePack ohne Generator-Suche | 387483 | 810102 | 1408.05 |
| kicad.mo: PhasePack-Modus | Deflate ohne Phase | – | Phasenvorteil -823 B; kein Generatormodell | – |
| fcd14492.pdf (1178352) | TAR.XZ · 9e/4MiB | 1055396 | 122956 | 238.35 |
| fcd14492.pdf (1178352) | ZIP LZMA | 1055693 | 122659 | 304.61 |
| fcd14492.pdf (1178352) | TAR.XZ · 0 | 1063016 | 115336 | 128.94 |
| fcd14492.pdf (1178352) | ZIP Deflate · 9 | 1067105 | 111247 | 32.46 |
| fcd14492.pdf (1178352) | TAR.GZ · 9 | 1067131 | 111221 | 34.27 |
| fcd14492.pdf (1178352) | SimpleOffice PhasePack | 1067876 | 110476 | 636.75 |
| fcd14492.pdf (1178352) | ZIP Bzip2 · 9 | 1068163 | 110189 | 109.24 |
| fcd14492.pdf (1178352) | ZIP Deflate · 1 | 1075344 | 103008 | 27.61 |
| fcd14492.pdf (1178352) | TAR.GZ · 1 | 1075404 | 102948 | 27.01 |
| fcd14492.pdf (1178352) | ZIP Store | 1178474 | -122 | 0.46 |
| fcd14492.pdf (1178352) | TAR | 1187840 | -9488 | 0.44 |
| fcd14492.pdf (1178352) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| fcd14492.pdf (1178352) | 7z LZMA2 · klein | nicht gemessen | – | – |
| fcd14492.pdf (1178352) | PhasePack ohne Generator-Suche | 1067876 | 110476 | 548.94 |
| fcd14492.pdf: PhasePack-Modus | Deflate ohne Phase | – | Phasenvorteil -104 B; kein Generatormodell | – |
| icons.json (3279270) | TAR.XZ · 9e/4MiB | 421256 | 2858014 | 1126.60 |
| icons.json (3279270) | ZIP LZMA | 432125 | 2847145 | 642.47 |
| icons.json (3279270) | TAR.XZ · 0 | 525992 | 2753278 | 78.07 |
| icons.json (3279270) | ZIP Deflate · 9 | 533952 | 2745318 | 104.78 |
| icons.json (3279270) | TAR.GZ · 9 | 533963 | 2745307 | 107.59 |
| icons.json (3279270) | SimpleOffice PhasePack | 538399 | 2740871 | 2316.58 |
| icons.json (3279270) | ZIP Bzip2 · 9 | 557076 | 2722194 | 250.84 |
| icons.json (3279270) | ZIP Deflate · 1 | 644599 | 2634671 | 16.21 |
| icons.json (3279270) | TAR.GZ · 1 | 644629 | 2634641 | 19.15 |
| icons.json (3279270) | ZIP Store | 3279388 | -118 | 1.25 |
| icons.json (3279270) | TAR | 3287040 | -7770 | 1.11 |
| icons.json (3279270) | 7z LZMA2 · schnell | nicht gemessen | – | – |
| icons.json (3279270) | 7z LZMA2 · klein | nicht gemessen | – | – |
| icons.json (3279270) | PhasePack ohne Generator-Suche | 538399 | 2740871 | 2191.29 |
| icons.json: PhasePack-Modus | Deflate ohne Phase | – | kein Phasenmodell; kein Generatormodell | – |

## Zusatzmessung: durchgehende Welle statt Wellenpuls

Die 79 Byte lange quantisierte Sinusphase überlagert einen Xorshift32-Strom an nahezu jeder Position. Die automatische Suche hat keinen verwendbaren Anfangszustand gefunden. Ein korrekt deklarierter Startwert macht die kombinierte Struktur sichtbar; ein falscher Startwert sparte nichts. Diese synthetische Probe bewertete die Wirkung des Hinweises, nicht zusätzliche Fremdformate. Das vom CLI gepackte Archiv wurde mit dem unveränderten Offline-JavaScript-Decoder bytegenau entpackt.

Reproduzieren: `python -m tools.benchmark_simpleoffice_file --hints-only`.

| Datensatz | Format | Archiv (Byte) | Ersparnis (Byte) | Zeit (ms) |
|---|---|---:|---:|---:|
| 1 MiB durchgehende Welle + Generator | PhasePack ohne Generator-Suche | 1048606 | -30 | 420.28 |
| 1 MiB durchgehende Welle + Generator | Automatische Generator-Suche | 1048606 | -30 | 442.03 |
| 1 MiB durchgehende Welle + Generator | Falscher Startwert | 1048606 | -30 | 1367.62 |
| 1 MiB durchgehende Welle + Generator | Passender Startwert | 328 | 1048248 | 1016.51 |
