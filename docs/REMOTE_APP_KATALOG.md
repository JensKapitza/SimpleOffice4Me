# Freigegebene Remote-Anwendungen ansehen

Unter **Werkzeuge & Dienste → Remote-Anwendungen** sehen angemeldete Benutzer
die aktiven Freigaben für ihr eigenes Konto. Die Seite zeigt Namen,
Beschreibungen und gekennzeichnete Favoriten. Wenn die Liste leer ist, kann
ein Administrator eine Anwendung dem Konto zuweisen.

Administratoren verwalten den Katalog weiterhin unter **System → Fernzugriff**.
Dort wählen sie beim Veröffentlichen einer lokal installierten Anwendung die
berechtigten Benutzer aus. Anwendungen ohne Benutzerzuordnung bleiben in der
Verwaltung sichtbar. Änderungen an Freigaben werden beim nächsten Laden der
Benutzeransicht berücksichtigt.

Der Status oberhalb der Liste gibt an, ob der Windows-Host unterstützt wird
und der Begleitagent eingerichtet, aktiv, inaktiv oder im Beenden begriffen
ist. Wenn die Statusabfrage fehlschlägt, bleiben die zugewiesenen Anwendungen
sichtbar. Für den Status zählt die letzte gültige Meldung des Begleitagenten
innerhalb der vergangenen 15 Sekunden. Start und Fensterübertragung sind
weitere Ausbaustufen.

## Linux: feste Profile im Adminbereich

Unter **Administration → SimpleOffice Remote → Linux-App-Profile** können
Admins die mitgelieferten Profile aktivieren oder deaktivieren. Die Einstellung
gilt für diese SimpleOffice-Instanz, unabhängig davon, ob der Admin sie im
Browser, in der Desktop-App oder in der Android-APK am Linux-Server bedient.
Alle Profile sind standardmäßig aus. Aus der Oberfläche werden nur Profil-ID
und gewünschter Zustand angenommen, keine Pfade, Argumente oder Befehle.

| Profil | Vorgesehene virtuelle Auflösung | Vorgabe für einen späteren Startdienst |
| --- | --- | --- |
| LibreOffice | 1280 × 800 | Eigenes Anwendungsprofil je Sitzung, keine Wiederverwendung einer Host-Instanz. |
| Nautilus | 1024 × 720 | Privater D-Bus pro Sitzung; zugewiesener Arbeitsordner, kein Host-Dateisystem. |
| GIMP | 1280 × 900 | Eigene Instanz mit privatem Konfigurationsverzeichnis. |
| Gedit | 1024 × 720 | Privater D-Bus pro Sitzung. |
| Evince | 1024 × 800 | Privater D-Bus pro Sitzung. |
| Inkscape | 1280 × 900 | Privates Konfigurationsverzeichnis. |

Das Aktivieren installiert nichts, startet nichts und gibt anderen Konten
keinen Zugriff. Der Bildschirm zeigt deshalb ausdrücklich, dass der
Startdienst fehlt. Die spätere Verfügbarkeitsprüfung muss im App-Dienst
statt im SimpleOffice-Webcontainer erfolgen. Ein eigener Xvfb-Bildschirm
ist keine Dateisystem-Sandbox. Die Windows-EXE-Freigaben werden separat
verwaltet und bleiben unverändert.

Hintergrund:
[LibreOffice-Startparameter](https://help.libreoffice.org/latest/de/text/shared/guide/start_parameters.html),
[GIMP-Instanzoptionen](https://www.gimp.org/man/gimp.html) und
[Gio-Anwendungsinstanzen](https://docs.gtk.org/gio/class.Application.html).
