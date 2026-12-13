# Remote-Anwendungen vorbereiten

Administratoren finden unter **System → Fernzugriff** (`/admin/remote`) den
Begleitagenten und den Katalog veröffentlichter Anwendungen. Der Agent kann
dort vorbereitet, gestartet und gestoppt werden. Die Seite zeigt die Plattform
und den Zustand des Agenten an.

Vorbereitung, Start und Stopp werden je Dokumentwurzel über die bestehende
prozessübergreifende Dateisperre serialisiert. Eine gleichzeitig eingehende
Verwaltungsaktion erhält HTTP 409 und kann nach Abschluss erneut versucht
werden; sie startet keinen weiteren Worker und ändert keinen Zustand.
Die lesende Statusabfrage bleibt davon unabhängig. Die Sperre koordiniert
Verwaltungsaktionen dieser Anwendung, nicht eigenständig gestartete Worker.

Die Windows-Prozessprüfung vergleicht die PID als eigenes CSV-Feld, nicht
als Teil von Prozessname oder Speicherverbrauch. Unter POSIX bedeutet ein
verweigerter Signal-0-Test nicht, dass der Prozess fehlt. Kann die
Prozessprüfung nicht durchgeführt werden, liefert die Verwaltungsoberfläche
HTTP 503 statt einen laufenden Prozess fälschlich als beendet zu behandeln.
Start und Stopp brechen bei einer fehlgeschlagenen anfänglichen Prüfung ab;
die Vorbereitung kann bereits gespeichert worden sein. Der lesende
Benutzerkatalog bleibt auf Heartbeat-Basis verfügbar. Die Prüfung bestätigt
nur die Existenz einer PID, nicht die Identität eines wiederverwendeten PID-Werts.

Ein fehlender, veralteter oder unpassender Heartbeat allein ist kein Nachweis,
dass ein zuvor registrierter Prozess beendet wurde. Vor einem neuen Start
oder einem Stopp ohne bestätigten Heartbeat prüft die Verwaltung zusätzlich
die gespeicherte gültige PID. Existiert sie noch oder schlägt die Prüfung fehl,
bricht die Aktion mit HTTP 503 ab, ohne einen neuen Worker zu starten oder
die Metadaten zu löschen. Die lesende Statusanzeige bleibt inaktiv.
Eine wiederverwendete PID kann die Aktion vorsorglich blockieren; die
Prozessidentität muss dann administrativ geklärt werden. Es werden keine
Signale an den unbestätigten Prozess gesendet. Diese Prüfung betrifft den
Beginn der Verwaltungsaktion, nicht alle möglichen Fehler während eines
bereits laufenden Stopps.

Um eine Anwendung in den Katalog aufzunehmen, braucht der SimpleOffice-Host
Windows und eine bereits lokal installierte `.exe`-Datei. Unter **Anwendung
freigeben** einen Anzeigenamen, den vollständigen Pfad auf dem Host und die
berechtigten Benutzer auswählen. Ohne Benutzerzuordnung gilt die Freigabe für
Administratoren. Die Freigabe speichert den Fingerabdruck der ausführbaren Datei.
Ein Administrator kann den Katalogeintrag auf derselben Seite entfernen.

Benutzer finden ihre Freigaben unter **Werkzeuge & Dienste → Remote-Anwendungen**.
Der Start einer veröffentlichten Anwendung und die Fensterübertragung sind offen.
[Benutzerkatalog](REMOTE_APP_KATALOG.md) Die separate Bildschirmfreigabe hat ihre eigene
Anleitung. [Bildschirm-Support](screen-support.md)
