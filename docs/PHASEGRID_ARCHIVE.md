# PhaseGrid: ein Downloadformat

Neue Einzeldateien und Stapel verwenden `.phasegrid` mit der Kennung `SPG2`. Ein gemeinsamer Offline-Entpacker öffnet sie sowie vorhandene Einzeldateien (`SPG1`, `SPP1`) und Mehrdateiarchive (`CVB1`). Alte Dateien werden weder geändert noch umbenannt.

## Auswahl

- Einzeldatei: PhaseGrid und PhasePack erzeugen je einen vollständigen SPG2-Kandidaten. Die kleinste tatsächliche Dateigröße gewinnt, mit deterministischer Reihenfolge bei Gleichstand. Der Vergleich zeigt beide Größen und die gewählte Runde.
- Mehrdateiarchiv: gemeinsame Leinwand oder für jede Datei das beste Einzelverfahren. Größen werden inklusive Manifesten, Dateinamen und Prüfsummen verglichen. Metadaten bleiben beim Leinwandmodus erhalten.
- Einzeldateien bis 16 MiB werden wie bisher gepackt. Über 4 MiB kommt nur der PhaseGrid-Kern infrage. Einzeldateien über 16 MiB bis einschließlich 150 MiB unterstützt der Server zusätzlich als unveränderte RAW-Nutzdaten im gleichen SPG2-Container (keine Kompression). Stapel bleiben auf zwei bis acht Dateien und insgesamt 4 MiB begrenzt. Alte PhasePack-Vergleichslinks für größere Einzeldateien öffnen den gemeinsamen Vergleich. Oberhalb der Archivgrenze bleibt der Original-Download verfügbar. Der optionale lokal verfügbare Zstd-Encoder ist ein internes Profil, kein erforderliches Zusatzformat. ZIP, Zstd und 7-Zip im externen Vergleich sind keine Garantie, dass PhaseGrid immer gewinnt.

## Große Einzeldateien (über 16 bis einschließlich 150 MiB)

- Vergleich und Download: Der Server verifiziert Originalgröße und Original-SHA-256 über begrenzte Dateiblöcke. Der SPG2-Rahmen enthält die bereits definierte Methode 0, den kanonischen SPG1-Kopf ohne Tabellen und den RAW-Block. Es entsteht kein neues Format. Die Abschlussgröße ist exakt Originalgröße + 76 Bytes + UTF-8-Dateinamenslänge.
- Der Vergleich zeigt tatsächlich erzeugte Größe, Prüfsummen und Bereitstellungszeit. Konkurrenzprofile werden nicht vorgetäuscht. Der Original-Download bleibt kleiner und ist separat verfügbar.
- Der gemessene Download baut den Rahmen erneut aus dem aktuellen berechtigten Original und liefert nur die zuvor angezeigte Archiv-SHA-256. Rechte, Originalversion und Prüfsumme werden vor Ausgabe erneut kontrolliert; abweichende Revisionen benötigen einen neuen Vergleich. Die temporären Dateihandles bleiben privat und sind unabhängig vom kleinen Kompressionspfad begrenzt; ein abgebrochener Download gibt seine Kapazität zurück.
- Der aktualisierte Offline-Entpacker verifiziert beide SHA-256-Werte stückweise aus dem lokal ausgewählten Archiv. Fortschritt und Abbruch sind sichtbar; erst vollständig verifizierte Daten werden über eine explizite Download-Aktion angeboten. Es gibt keinen Netzwerkzugriff, kein automatisches Speichern und kein stilles Umschreiben des Dateinamens. Ältere Offline-Entpacker unterstützen diesen großen Pfad nicht; den neuen Entpacker mit dem Archiv bereitstellen.
- Über 150 MiB bleibt nur der vorhandene Original-Download. Die Grenzen für ältere, komprimierte und Stapelformate sind unverändert.

### Visueller Entwurf / Interaction sketch (#1881, kein Screenshot)

```text
Vergleich / Comparison                   Offline-Entpacker / Offline decoder
┌─────────────────────────────────────┐   ┌─────────────────────────────────────┐
│ Beispiel.bin                        │   │ [Datei auswählen / Choose file]     │
│ Original:   64.178.446 Byte         │   │ Archiv wird geprüft / Checking …   │
│ Archiv:     64.178.534 Byte         │ → │ 30,0 / 61,2 MiB · 49 %             │
│ RAW – keine Kompression             │   │ [Prüfung abbrechen / Cancel]       │
│ Original- und Archiv-SHA-256       │   │                                     │
│ [Original] [Gemessenes Archiv]     │   │ erst nach beiden Prüfsummen:        │
│ [Offline-Entpacker]                │   │ 100 % · [Beispiel.bin herunterladen]│
└─────────────────────────────────────┘   └─────────────────────────────────────┘
```

Der dargestellte Name und Zwischenfortschritt sind fiktiv; beim Abbruch bleibt die Ausgabe leer und der Dateiauswahlschalter wieder fokussiert. Lokale HTTP-/Node-Prüfung mit synthetischen Dateien ersetzt keine tatsächliche Browser-, Android- oder Release-Abnahme.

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
