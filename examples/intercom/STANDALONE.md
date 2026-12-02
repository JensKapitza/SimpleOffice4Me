# Eigenständige Türsprechanlage

- Die Türstation nimmt den Taster an. Die gekoppelte Etagenstation erzeugt den
  Klingelton selbst aus einer lokalen Audiodatei. Router, falls vorhanden, ist
  nur Netzweg. SimpleOffice4Me, Cloud oder eine Kamera sind keine Voraussetzung
  für den Betrieb. Der Einrichtungs-Master sitzt auf einer der Stationen und
  nimmt neue Geräte auf; später ist er für Rufe nicht erforderlich, soweit
  zwischen den Stationen weiterhin ein Netzweg besteht.
- Für Gegensprechen am Pi zuerst USB-Audio und eine Sprechtaste vorsehen.
  Sprechkanal nur für die berechtigten Stationen des aktuellen Rufs und nur
  nach ausdrücklicher Bedienung öffnen. Kein Kameramikrofon voraussetzen.
  Die aktuelle Vorschau hat noch keinen Gegensprechkanal und keinen echten
  Lautsprechertest.
- Eine manuell ausgewählte ONVIF-Kamera ist ein optionaler, separater Eingang.
  Profile T bevorzugen; unterstütztes Medienprofil prüfen, Erstbild über
  GetSnapshotUri, Livebild über GetStreamUri. Ein autorisiertes Kameraziel,
  kein offener Verwaltungsdienst, kein unverschlüsseltes Herabstufen als
  Reaktion auf einen Fehler. Kameraton standardmäßig nicht mitverwenden.
  Foto und Livebild folgen den Etagenfreigaben. Die Kamera bekommt ein
  eigenes Zeitlimit; nicht auf einen Bildabruf warten, bevor es klingelt.
  Ohne Kamera zeigt das Display Bild nicht verfügbar; Klingeln und
  Gegensprechen bleiben getrennt. ONVIF-Zugriff ist noch nicht implementiert.
- Lokaler Prüfstand: ohne Kamera mit synthetischer WAV-Datei; mit blockiertem
  Bildanbieter; Audioadapterfehler getrennt vom akzeptierten Ruf. Keine
  Verbindung zu einer echten Kamera und keine Änderungen am Netz.

Die Empfangsquittung wartet nicht auf den Ton. Die lokale Ausgabe meldet
separat ausstehend, abgespielt, nicht verfügbar oder belegt. Bei einem
hängenden Adapter wird kein späterer Ton in eine Warteschlange gelegt.
Für echte USB-Audio-Hardware stehen ein zeitbegrenzter Adapter und ein
Kaltstarttest ohne Desktop-Sitzung noch aus.
