# PhaseGrid: ein Downloadformat

Neue Einzeldateien und Stapel verwenden `.phasegrid` mit der Kennung `SPG2`. Ein gemeinsamer Offline-Entpacker öffnet sie sowie vorhandene Einzeldateien (`SPG1`, `SPP1`) und Mehrdateiarchive (`CVB1`). Alte Dateien werden weder geändert noch umbenannt.

## Auswahl

- Einzeldatei: PhaseGrid und PhasePack erzeugen je einen vollständigen SPG2-Kandidaten. Die kleinste tatsächliche Dateigröße gewinnt, mit deterministischer Reihenfolge bei Gleichstand. Der Vergleich zeigt beide Größen und die gewählte Runde.
- Mehrdateiarchiv: gemeinsame Leinwand oder für jede Datei das beste Einzelverfahren. Größen werden inklusive Manifesten, Dateinamen und Prüfsummen verglichen. Metadaten bleiben beim Leinwandmodus erhalten.
- Einzeldateien werden auf dem Server bis 16 MiB gepackt. Über 4 MiB kommt nur der PhaseGrid-Kern infrage; die Ausgabe bleibt `.phasegrid`. Stapel bleiben auf zwei bis acht Dateien und insgesamt 4 MiB begrenzt. Alte PhasePack-Vergleichslinks für größere Einzeldateien öffnen den gemeinsamen Vergleich. Oberhalb der Archivgrenze bleibt der Original-Download verfügbar. Der optionale lokal verfügbare Zstd-Encoder ist ein internes Profil, kein erforderliches Zusatzformat. ZIP, Zstd und 7-Zip im externen Vergleich sind keine Garantie, dass PhaseGrid immer gewinnt.

## Benchmark

`python -m tools.benchmark_phasegrid --require-7z --require-zstd` misst pro Einzeldatei die vollständigen Archivgrößen und die mediane Packzeit, einschließlich des besten und schlechtesten gemessenen Konkurrenzprofils. Abweichende Container-Metadaten werden ausgewiesen. Die automatische CI-Probe umfasst unter anderem ein reproduzierbares 5-MiB-Wiederholmotiv; oberhalb von 4 MiB wird PhasePack ausdrücklich nicht gemessen. Weitere Einzeldateien bis 16 MiB können als Argumente angegeben werden. Die Stapelgrenze bleibt unverändert. Alle gemessenen PhaseGrid-Archive werden mit dem Offline-Entpacker bytegenau geprüft.

## Drahtformat

`SPG2` (vier Bytes), SHA-256 (32 Bytes) über den Rest, danach ein Methodenbyte und der Körper.
0 = ein Byte Länge, UTF-8-Dateiname, dann SPG1-Körper ohne alte magische Kennung.
1 = SPP1 ohne alte Kennung; der Name ist bereits im eingebetteten Kopf.
2 = CVB1 ohne alte Kennung; enthält Namen, Größen und Metadaten.
3 = ein Byte Dateizahl; dann je ein 32-Bit-Big-Endian-Längenfeld und ein vollständiger SPG2-Einzeldateirahmen (nur Methode 0 oder 1).
Bei der Prüfung wird nie ein Pfad aus einem Archiv auf dem Server ausgeführt oder gespeichert.

Test: `python -m unittest -v tests.test_phase_archive tests.test_phasegrid_documents`.
