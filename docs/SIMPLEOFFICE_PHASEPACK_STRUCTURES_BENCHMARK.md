# PhasePack-Strukturmodelle: lokale Messung

> Historischer JSON-Korpus v1 (die Messwerte unten bleiben unverändert). Die aktuelle CI erzeugt den synthetischen Erstquellen-Korpus v2; v1- und v2-Kompressionsraten sind keine direkten Verbesserungsvergleiche. Den damaligen Eingabebytestrom aus einer Git-Kopie mit Historie außerhalb der Anwendung rekonstruieren:
>
> ```bash
> fixture_dir="$(mktemp -d)"
> git show 7cd033280e4d450084e7b610de3f8034fc68e397:static/fontawesome-free-5.15.3-web/metadata/icons.json > "$fixture_dir/icons.json"
> echo "e2dc05f40b2fc6da6dec4b357a0b6f7adae4475c923c5d9c82fbcbd9f62d48e4  $fixture_dir/icons.json" | sha256sum -c -
> ```
>
> Die Vendor-Dateien und ihre Lizenz sind nur in der ursprünglichen Revision archiviert und gehören nicht zum aktuellen Paket.

Archivgrößen einschließlich Kopf und Name, Laufzeit als Median aus drei Packläufen auf Linux/x86-64, Python 3.12.16, AMD EPYC 9V74. „Ohne Analyse“ ist der bisherige PhasePack-Encoder, kein anderes Archivformat. Bei erkannten Strukturmodellen ist stärkeres normales Deflate die zusätzliche Kontrolle. XML/JSON und das Beispiel-BMP zeigen einen Gewinn durch diese Kontrolle, **nicht** durch die neuen Spuren. Bei PNG bleibt das Modell aus. Mindestens 1 MiB für die beiden Audio- und vier realen Hauptbeispiele; kleine PPM/PGM und FreeCAD-Text dienen als Zusatzproben. Keine tatsächlichen Kundendateien.

WAV/AIFF wurden aus zwei glatten, unterschiedlich zusammengesetzten synthetischen Signalen erzeugt. Die anderen Proben sind reale Daten von OpenCASCADE (BMP), GIMP (PPM/PGM/PNG), FreeCAD (heterogene Texttabelle mit Kommentarzeilen), GDCM (XML) und Font Awesome (JSON aus dem Repository).

| Datei | Erkannt | Original (B) | Ohne Analyse (B / ms) | Mit Analyse (B / ms) | Gewinner |
| --- | --- | ---: | ---: | ---: | --- |
| konstruiert.wav | WAV | 1048634 | 1039879 / 526.47 | 260867 / 952.68 | WAV · Nachbar-Differenz + Deflate |
| konstruiert.wav: Kandidat | — | — | — | 590022 | WAV · Byte-Spuren + Deflate |
| konstruiert.wav: Kandidat | — | — | — | 260867 | WAV · Nachbar-Differenz + Deflate |
| konstruiert.aiff | AIFF | 1048633 | 1039950 / 523.82 | 261646 / 906.35 | AIFF · Nachbar-Differenz + Deflate |
| konstruiert.aiff: Kandidat | — | — | — | 592541 | AIFF · Byte-Spuren + Deflate |
| konstruiert.aiff: Kandidat | — | — | — | 261646 | AIFF · Nachbar-Differenz + Deflate |
| impexp.bmp | BMP | 1370214 | 113692 / 2864.00 | 110538 / 3566.74 | Deflate ohne Strukturmodell · stark |
| impexp.bmp: Kandidat | — | — | — | 129642 | BMP · Byte-Spuren + Deflate |
| impexp.bmp: Kandidat | — | — | — | 130572 | BMP · Nachbar-Differenz + Deflate |
| impexp.bmp: Kandidat | — | — | — | 123317 | BMP · Zeilen-Differenz + Deflate |
| ball.ppm | PPM | 4858 | 1097 / 6.09 | 1059 / 9.21 | PPM · Byte-Spuren + Deflate |
| ball.ppm: Kandidat | — | — | — | 1059 | PPM · Byte-Spuren + Deflate |
| ball.ppm: Kandidat | — | — | — | 1257 | PPM · Nachbar-Differenz + Deflate |
| ball.ppm: Kandidat | — | — | — | 1397 | PPM · Zeilen-Differenz + Deflate |
| chalk01.pgm | PGM | 11245 | 7231 / 22.25 | 7146 / 28.00 | PGM · Nachbar-Differenz + Deflate |
| chalk01.pgm: Kandidat | — | — | — | 7218 | PGM · Byte-Spuren + Deflate |
| chalk01.pgm: Kandidat | — | — | — | 7146 | PGM · Nachbar-Differenz + Deflate |
| chalk01.pgm: Kandidat | — | — | — | 7366 | PGM · Zeilen-Differenz + Deflate |
| profiles.csv | UTF-8-Text | 45618 | 11872 / 88.18 | 10000 / 111.72 | UTF-8-Text · Zeichen-Spuren + Deflate |
| profiles.csv: Kandidat | — | — | — | 10000 | UTF-8-Text · Zeichen-Spuren + Deflate |
| Part3.xml | XML/HTML/SVG | 2336011 | 355119 / 1524.35 | 352429 / 2470.32 | Deflate ohne Strukturmodell · stark |
| Part3.xml: Kandidat | — | — | — | 450851 | XML/HTML/SVG · Zeichen-Spuren + Deflate |
| gimp-splash.png | PNG | 1385954 | 1385985 / 590.93 | 1385985 / 585.32 | Originalbytes |
| icons.json | JSON/JSONL | 3279270 | 538399 / 2132.05 | 533577 / 4774.74 | Deflate ohne Strukturmodell · stark |
| icons.json: Kandidat | — | — | — | 592898 | JSON/JSONL · Zeichen-Spuren + Deflate |

## Prüfsummen der Eingaben

- SHA-256 konstruiert.wav: b803d60a2d6756b717c4c72fbd45b9fcdca9ebd9f4503d229086571f058f3433
- SHA-256 konstruiert.aiff: 7c941bcdd5f3c8effba6ff50f8beeb2de68c0bf12e7986dfcf1ef02c8c42fdca
- SHA-256 impexp.bmp: d8256c9131b99df954fc1272bfe2e78f775c4520f5fca7365f2ff018b1160f3c
- SHA-256 ball.ppm: 3eccd490cb464a9fd2cadb4225a991bbce7fc7cfe60a2c2fa75902366c97d44b
- SHA-256 chalk01.pgm: 269e7f8975a5cae5b712c1dde9ec6da6a1865d6037c9f9e42de6e69159e1d425
- SHA-256 profiles.csv: 0d4788f62d1cb6a76f6a5bbad4f22370eeeba59d4dc0ae9ba5a616fd4a8c6fee
- SHA-256 Part3.xml: 9346c5f53ce1495d0128ee0ba716abf35dbc85b08e755cd22c728b1c2c237c12
- SHA-256 gimp-splash.png: 827cf91ca3d63f023bbf3e9b47611b607ee46a0c0ae71d708b44d57394f74e65
- SHA-256 icons.json: e2dc05f40b2fc6da6dec4b357a0b6f7adae4475c923c5d9c82fbcbd9f62d48e4
