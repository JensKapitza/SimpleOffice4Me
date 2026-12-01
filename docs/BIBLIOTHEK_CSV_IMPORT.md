# Eigene Buchbestände aus CSV übernehmen

Unter **Bibliothek → CSV importieren** können Administratoren Bücher aus einer
UTF-8-CSV in den vorhandenen Objektbestand übernehmen. Die Datei kann
Komma, Semikolon oder Tabulator als Trennzeichen verwenden; die erste Zeile
enthält die Überschriften. Eine Datei darf bis zu 8 MiB und 10.000 Datenzeilen
groß sein. Auch leere Datensätze zählen zum Zeilenlimit. Für mehrere Dateien
desselben Bestands denselben Bestandsnamen und nach Möglichkeit stabile
Kopie-IDs verwenden.

1. Datei auswählen und **Spalten lesen**. Die Datei bleibt für die weiteren
   Schritte ausgewählt.
2. Spalten zuordnen. Nur der Titel ist Pflicht. Optional sind beispielsweise
   Kopie-ID, handschriftlicher Titel, ISBN, Standort und Regalcode. Der
   Bestandsname trennt unabhängige Quellen im selben Konto.
3. **Vorschau anzeigen** prüft alle Zeilen und zeigt die ersten Einträge sowie
   eine Auswahl problematischer Zeilen. Sie verändert den Bestand nicht.
4. **Import bestätigen** legt erst dann neue physische Exemplare an. Bei
   problematischen Zeilen muss ausdrücklich **Nur neue und gültige Zeilen
   importieren** gewählt werden. Abgelaufene oder zur Datei nicht passende
   Vorschauen müssen neu erstellt werden.

Mehrere physische Exemplare dürfen dieselbe ISBN haben. Dieselbe Kopie-ID
im selben Importbestand wird bei Wiederholung erkannt. Weicht eine Zeile
mit bekannter Kopie-ID ab, überschreibt sie das vorhandene Buch nicht.
Fehlt die Kopie-ID, werden Wiederholungen anhand gleicher zugeordneter
Inhalte erkannt; getrennte identische Zeilen gelten als verschiedene
Exemplare. Eine nachträglich veränderte Zeile ohne feste ID kann daher als
neues Exemplar erscheinen. Bei einer unterbrochenen Speicherung erkennt
ein erneuter Import bereits angelegte Exemplare.

Standort und Regalcode werden übernommen, aber nicht automatisch einem
vorhandenen oder neu angelegten Regal zugewiesen. Bücher werden nicht für
die Föderation freigegeben. Die Bibliothekssuche findet auch einen
eingetragenen handschriftlichen Titel.

Der normale Bibliotheks-CSV-Export lässt sich für seine vorhandenen
Katalogspalten wieder einlesen, etwa in einer leeren Bibliothek. Das ist
kein Abgleich mit dem vorhandenen Bestand: Beim Import eines Exports in
dieselbe Bibliothek können zusätzliche Exemplare entstehen, insbesondere
bei einem anderen Bestandsnamen. Prüfe die Anzahl „neu“ in der Vorschau
und bestätige nur, wenn du diese Exemplare anlegen willst.
Dieser Import ändert das bestehende
Exportformat und die RIS-, BibTeX- oder Archivimporte nicht. Private
Lesedaten, Ausleihen, Anhänge und die strukturierte Regalzuordnung sind
nicht Bestandteil dieses CSV-Verfahrens; vollständige JSON-Portabilität
bleibt ein eigenes Arbeitspaket.
