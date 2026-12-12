# PhaseGrid (SPG1): eigenständiges, verlustfreies Experiment

PhaseGrid ist ein selbstständiger Encoder/Decoder, kein Zstd-, Deflate- oder LZMA-Wrapper. Die Versuche mit anderen Packern laufen ausschließlich im Benchmark-Programm. Bestehende PhasePack-Dateien und App-Downloads bleiben unverändert.

## Was „nachmalen“ konkret heißt

Der Encoder faltet eine begrenzte Stichprobe über mögliche Perioden und bewertet, ob sich eine kurze Phase lohnt. Pro Datei können bis zu zwei additive Phasen gewählt werden. Eine Phase ist entweder eine exakte kurze Tabelle oder eine regelbasierte Kurve: wenige Stützpunkte, auf einer Kreislinie mit festem ganzzahligem Interpolationsverfahren verbunden. Wenn die Kurve die periodische Tabelle nur näherungsweise trifft, beschreibt ein eigener kleiner, exakter Korrekturstrom den Unterschied **einmal pro Periode**. Danach beschreibt ein zweiter Strom die verbleibenden Unterschiede für die vollständige Datei. Beide sind verlustfrei. Ein interessantes Muster darf verloren gehen, fehlende Originalinformation nicht.

Der Symbolstrom wählt Rohbytes, einen Wiederholwert oder ein kompaktes Raster: Bei K möglichen Symbolen werden mehrere Symbole als Ziffern einer einzigen Ganzzahl zur Basis K geschrieben. Anders als bei fester Breite pro Einzelbyte werden Zwischenwerte genutzt. Ein fünfwertiger Rest braucht ungefähr 2,33 statt drei Bit pro Symbol. Hier wird weder ein Fremdcodec noch dessen Dateiformat benutzt. Die klassische Periodensuche und Stellenwertrechnung sind bekannte Konzepte; neu in diesem Projekt ist die konkrete Verbindung aus Kurvenvorschrift, zwei exakten Resten und dem Symbolraster.

Der vollständige Rahmen entscheidet. Keine Phase wird erzwungen. Zufallsbytes oder schlecht zum Modell passende Eingaben können roh bleiben; der Archivkopf macht den Rohfall größer als das Original. Der Prototyp verspricht keinen Gewinn für jede Datei.

## Format und Grenzen

* Fester Kopf: `SPG1` (4 B), Originalgröße (u32 BE), SHA-256 des Originals (32 B), Phasenzahl (u8, 0–2). Maximal 16 MiB Original. Kein Dateiname, keine URL und kein Wörterbuchzwang.
* Phase: Periodenlänge (u16 BE, 4–512). Ohne oberstes Bit folgen die periodischen Bytes. Mit oberstem Bit folgen Stützpunktzahl (4/8/16/32/64 und kleiner als die Periode), Punktbytes und Länge (u16 BE) des exakten Korrekturstroms. Länge null heißt: Regel zeichnet die ganze Periode exakt. Punktinterpolation benutzt kürzeste vorzeichenbehaftete Byte-Differenzen und ganze Division; Addition ist modulo 256.
* Symbolstrom: 0 = Originalbytes dieser Stufe; 1 = ein Wiederholbyte; 2 = aufsteigende Palette (2–64 Einträge) und gruppierte Stellenwertzahlen, jeweils Big Endian. Gruppengröße ist der kleinste Wert 1–96, der die geringste Anzahl ganzer Bytes pro Symbol erreicht. Restgruppen haben eine eigene exakt errechnete Länge. Unmögliche Integer, zusätzliche Bytes, übergroße oder abgeschnittene Eingaben werden verworfen. Ein Betriebssystempfad wird nur vom lokalen CLI explizit gewählt.
* Rekonstruktion: Kurve zeichnen, Phasen-Korrektur ergänzen, Phasen auf den globalen Rest addieren, Original-SHA prüfen. Python und JS dekodieren dieselben Bytes. SHA stellt Integrität fest, nicht Urheberschaft.

```sh
python -m tools.phasegrid_codec pack input.bin output.phasegrid
python -m tools.phasegrid_codec unpack output.phasegrid restored.bin
python -m unittest -v tests.test_phasegrid_codec
python -m tools.benchmark_phasegrid --repeat 3 [DATEI …]
```

Die Dokumentansicht bietet **Downloadformat → PhaseGrid vergleichen (Experiment)**. Der Vergleich zeigt Regel/Phase, Gewinnerrunde, Originalgröße, Archivgröße, Packzeit und die gemessenen Konkurrenten. Der getrennte Download ist ausdrücklich zu wählen. Die regulären Original- und PhasePack-Downloads ändern sich nicht. Für die App gilt weiterhin die Dokumentgrenze von 4 MiB und die bestehende Rechte- und Parallelitätsprüfung. Der unabhängig gespeicherte HTML-Entpacker arbeitet offline und gibt nur nach der SHA-Prüfung einen Save-Link frei; der Name wird aus dem vom Nutzer gewählten Archivnamen abgeleitet, nicht aus archivierten Pfaden.

Ein Rohbyte-Wellenansatz komprimiert strukturierte CSV-, PDF- oder STL-Dateien nicht automatisch gut.


## Phase für unveränderte SimpleOffice-Datenlogger-Exporte

Der dritte Wert des SPG1-Phasenfelds bezeichnet eine eigene Logger-Phase, nicht drei Kurven. Sie speichert einen UTC-Start, einen geschätzten Zeitabstand und exakte Abweichungen. Die Messwerte behalten ihre geschriebene Dezimalpräzision; pro Spur konkurrieren absolute Werte, erste und zweite Differenzen. Übrige Felder verwenden lokale Literal-Tabellen. Periodische Folgen und 64er-Blöcke mit passender Bitbreite werden selbst kodiert, weiterhin ohne Fremdkompression.

Nur CSV mit dem exakten Exporter-Schema und einer bytegenau reproduzierbaren Darstellung darf diese Phase wählen. Eingaben mit ungewöhnlicher Schreibweise, mehr als 10.000 Zeilen oder anderen Tabellen fallen auf die vorhandenen PhaseGrid-Kandidaten zurück. UTF-8, Kommas, Quotes, CRLF und leere Messwerte werden vollständig erhalten. Die innere PGC0-Kennung begrenzt Zeilen, Ausgabe, Literal-Tabellen und numerische Spuren und hat einen eigenen SHA-256; der äußere SPG1-Kopf prüft ebenfalls die Originaldatei. Die Unterstützung gehört zum aktuellen PhaseGrid-Offline-Helfer. Alte Kurvenarchive funktionieren unverändert; ältere Helfer müssen vor dem Öffnen von Logger-Archiven ersetzt werden.

Bei Messlücken prüft der Encoder zusätzlich den häufigsten positiven Abstand zwischen benachbarten Messungen. Beide Kandidaten werden anhand der tatsächlich gespeicherten Zeitspur verglichen; bei Gleichstand bleibt das bisherige Raster. Der Decoder und das PGC0-Format ändern sich nicht. Werte mit mehr als vier Nachkommastellen, etwa manche Linux-RAM-Prozentwerte, werden nicht gerundet: Dafür bleibt das allgemeine PhaseGrid-Verfahren zuständig.

### Messprobe mit echten Daten und Messlücken

[Öffentliches OpenAQ-Beispiel aus pandas](https://github.com/pandas-dev/pandas/blob/main/doc/data/air_quality_no2_long.csv), Git-Blob `5d959370b7d48973ed5908c4a8e8b5d4c6c0e1ac`. Je Station nach UTC sortiert und in Logger-CSV mit CRLF umhüllt; die Messwerte sind unverändert. Gewinnerphase je Zeile: **Datenlogger-Zeitraster**, **Runde 1**. Vollständige Archive in Byte, Packzeit als einmalige lokale Stichprobe; Python und Node entpackten jeweils bytegleich.

| Station | Original | SPG1 vorher | SPG1 neu / Packzeit | Kleinster gemessener Konkurrent | Größter gemessener Konkurrent |
| --- | ---: | ---: | ---: | --- | --- |
| Paris | 80.351 | 4.482 | 2.889 / 138 ms | ZIP Bzip2 -1, 3.399 B / 6,1 ms | ZIP Deflate -1, 7.016 B / 0,4 ms |
| London Westminster | 98.818 | 4.256 | 2.739 / 140 ms | Zstd -19, 2.354 B / 108 ms | ZIP Deflate -1, 5.551 B / 0,3 ms |
| Antwerpen | 7.673 | 660 | 558 / 114 ms | Zstd -19, 528 B / 155 ms | ZIP Deflate -1, 869 B / 0,8 ms |

Verglichen wurden ZIP Deflate und ZIP Bzip2 jeweils mit Stufe 1/9 sowie Zstd 1.5.7 mit Stufe 1/19. Das ist eine kleine Messlückenprobe, kein allgemeines Ranking. Die kontinuierlichen synthetischen Daten und die verschachtelt quotierten Exporte bleiben in den automatischen Tests.

### Exakte Dezimalspuren (PGC1)

Dateien mit numerischen Spellings außerhalb des bisherigen Logger-Formats können
das gleiche Zeitraster mit einem `PGC1`-Teil nutzen. Minuszeichen bei Null,
Nachkommastellen, Exponent-Schreibweise und leere Zellen bleiben erhalten.
Pro Wertspur konkurrieren eine Tabelle kompletter Schreibweisen und
Ganzzahl-Prädiktoren mit exaktem Rest. Es wird nicht gerundet. Je Zelle sind
höchstens 63 ASCII-Zeichen zulässig, je Tabelle höchstens so viele Einträge wie
Zeilen. Nicht numerische Zellen und nicht reproduzierbare CSV-Formate fallen
unverändert auf die allgemeinen PhaseGrid-Modi zurück. Alte `PGC0`-Dateien und
konventionelle Logger-Exporte bleiben unverändert; `PGC1` benötigt den aktuellen Offline-Helfer.

Vollständige Archive, einmalige lokale Laufzeitmessung. Für die [öffentliche UCI-Messdatei](https://github.com/LuisM78/Appliances-energy-prediction-data/blob/master/energydata_complete.csv)
(Blob `7535108143b2f78a0fbaa38b99ff20be5f475f96`) wurden die ersten 10.000 Zeilen je Spalte als Logger-CSV mit CRLF umhüllt,
die numerischen Schreibweisen unverändert übernommen und die Zeitachse mit nominellem UTC-Offset versehen.
Die Packzeit umfasst die reguläre Kandidatenauswahl; alle Dateien wurden Python- und Node-seitig bytegenau geprüft.

| Datei | Phase / Runde | Original B | Vorher B | Neu B / ms | Kleinster getesteter Konkurrent / B / ms | Größter getesteter Konkurrent / B / ms |
| --- | --- | ---: | ---: | ---: | --- | --- |
| Küche T1 | Dezimalspur mit Rest / 1 | 870.077 | 586.654 | 11.536 / 541 | 7-Zip PPMd / 18.067 / 21,7 | ZIP Deflate 1 / 59.628 / 1,8 |
| Küche RH_1 | Dezimalspur mit Rest / 1 | 890.077 | 604.067 | 19.079 / 539 | 7-Zip PPMd / 21.774 / 13,2 | ZIP Deflate 1 / 73.252 / 3,0 |
| Wohnraum T2 | Dezimalspur mit Rest / 1 | 870.077 | 586.654 | 14.461 / 538 | 7-Zip PPMd / 18.957 / 16,9 | ZIP Deflate 1 / 62.704 / 2,0 |
| Außen T_out | Dezimalspur mit Werttabelle / 1 | 971.210 | 654.834 | 35.975 / 410 | 7-Zip PPMd / 23.175 / 13,8 | ZIP Deflate 1 / 76.911 / 2,0 |
| Logger mit sechs Sonderwerten | Dezimalspur mit Rest / 1 | 1.033.403 | 713.630 | 22.433 / 448 | 7-Zip PPMd / 33.253 / 20,1 | ZIP Deflate 1 / 83.074 / 2,4 |
| Logger unverändert | PGC0 / 1 | 1.033.406 | 14.775 | 14.775 / 400 | 7-Zip PPMd / 33.246 / 27,7 | ZIP Deflate 1 / 83.064 / 2,5 |

Konkurrenten: ZIP Deflate und Bzip2 jeweils Stufe 1/9, Zstd 1.5.7 Stufe 1/19/22 (22 mit `--ultra`),
7-Zip 26.06 BZip2 `-m0=BZip2 -mx=9 -mmt=1` sowie PPMd
`-m0=PPMd:mem=64m:o=16 -mx=9 -mmt=1`. Größe und Geschwindigkeit können unterschiedliche Gewinner haben.
