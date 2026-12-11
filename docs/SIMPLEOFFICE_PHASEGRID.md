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
