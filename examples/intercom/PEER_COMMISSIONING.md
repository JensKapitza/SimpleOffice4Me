# SimpleOffice Klingel: Kopplung ohne Bildschirm oder Tastatur

Kopplung und Weiterleitung sind unabhängig. Der Master autorisiert neue Geräte,
aber vermittelt keine Laufzeit-Rufe. Die bereits gekoppelten Geräte brauchen
einen verbleibenden Netzpfad, wenn er ausgeschaltet wird.

1. Beim Vorbereiten der jeweiligen SD-Karte legt SimpleOffice die Identität des
   Masters und einen nur für diese Station bestimmten Geräteausweis ab. Auf dem
   Master wird genau dieser Ausweis mit Rolle und Etage vorgemerkt. Ein privater
   Geräteschlüssel darf nicht Teil eines generischen, kopierten Abbilds sein.
2. Vor Ort Connect am Master halten und am neuen Gerät die Kopplungstaste drücken.
   Die Taster stehen für Absicht, Funksignalstärke niemals für Identität. Direkter
   Funkweg bevorzugt; weiter entfernte Endstation kann eine vorhandene Station
   als reinen Transport nutzen. Kein genereller Zugang ins Hausnetz.
3. Der Master prüft den Nachweis der vorgemerkten Geräteidentität. 30 Sekunden
   Höchstdauer, Loslassen schließt sofort, höchstens eine Neuanmeldung pro Druck.
   Die neue Station sollte erst nach einer gültigen Bestätigung „gekoppelt“
   anzeigen; erneuter Abruf derselben Kopplung darf keine zweite anlegen.
4. Normale Verbindung zum vorhandenen LAN/WLAN zuerst. Nur wenn das nicht reicht,
   einen reinen WLAN-Relaispfad gesondert testen. Bei Pi Zero W/Zero 2 W ist
   gleichzeitiger AP- und Clientbetrieb auf dem echten Debian-Gerät samt Firmware
   zu prüfen, kein 802.11s-Mesh mit eingebautem Modul voraussetzen. Bei ESP32
   Mesh-Lite als ESP-IDF-Funkoption prüfen, nicht als MicroPython-Funktion.
5. Kopplungsnetz kann separat/offen sein: nur beschränkter verschlüsselter
   Einrichtungstransport, keine Webverwaltung oder allgemeine Weiterleitung.
   Verschlüsselung ersetzt weder Identitätsprüfung noch Funkverfügbarkeit.
   Kein Vertrauen in SSIDs, öffentliches Enrollment oder BLE Just Works.
   Ohne vorinstallierten Vertrauensanker wäre ein gesonderter physischer
   Vertrauenskanal erforderlich; das ist nicht dieser erste Ablauf.

Der lokale Prototyp prüft die Aufnahme mit echten synthetischen TLS-Zertifikaten
und zwei echten TCP-Verbindungen über einen lokalen Zwischenknoten ohne
Schlüssel. Auch der Ruf zwischen vorbereiteten Geräten ohne Master läuft über
diesen lokalen Testpfad. Keine physische Funkverbindung, automatische
Geräte-Erkennung oder SD-Einrichtung. Nächster Hardwaretest: Master und zwei vorhandene
Etagenstationen, die obere kommt nur über die untere zum Master; ohne
Connect kein Beitritt; nach Ausfall des Masters bleibt der Ruf zwischen den
beiden Stationen möglich, solange deren Netzweg weiter besteht.

## Ersatzkarte und Gerätewechsel

Eine neue Karte bekommt einen eigenen Schlüssel, auch wenn sie denselben Namen
und dieselbe Etage übernehmen soll. Der normale Koppeltaster überschreibt
keinen belegten Platz. Ein Austausch ist eine getrennte, bestätigte Änderung:
alte und neue Gerätekennung zeigen, alte Identität aus der aktuellen Freigabe
entfernen, Etagenzuordnung und alte Klingelereignisse beibehalten.

Der lokale Test trennt identische Einrichtungsdateien von getrennten
TLS-Zertifikaten und prüft das Verhalten nach einem modellierten Wechsel des
Vertrauensstands. Offline-Geräte können eine neue Sperre erst kennen, wenn ein
authentisiertes Update sie erreicht. Beim Wiederverbinden vor Freigabe
aktualisieren und nicht auf einen früheren Stand zurückfallen. Anzeige:
„Stand bestätigt“ bzw. „Aktualisierung ausstehend“. Dauer und Umfang einer
Offline-Freigabe bleiben eine eigene Entscheidung; insbesondere kein
automatischer Offline-Zugriff auf Verwaltung oder Archive.

Eine Kopie der schon gekoppelten Karte mit ihrem privaten Schlüssel ist dieselbe
digitale Identität, nicht ein zweites Gerät. Generische Abbilder und persönliche
Sicherungen getrennt behandeln. Der Test erzeugt und prüft keine echten
SD-Karten oder ein verteiltes Freigabeprotokoll.
