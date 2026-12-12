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
