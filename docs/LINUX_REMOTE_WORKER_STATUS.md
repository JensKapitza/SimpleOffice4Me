# Status der festen Linux-App-Profile

Die Anzeige trennt das auf dem Webserver aktivierte Profil von den im Linux-Ausführungsdienst erkannten Voraussetzungen. Sie startet oder installiert nichts, erteilt keine Peer- oder Benutzerrechte und verbindet sich nicht mit vorhandenen Desktop-Sitzungen.

1. Richte beim Betreiber ein eigenes Laufzeitverzeichnis ein, das nur Statusdateien für diesen Dienst enthält. Verwende den nichtprivilegierten Benutzer des Linux-App-Dienstes für die Ausgabe und gib dem Webserver nur Leserechte (Bericht: Modus `0640`).
2. Prüfe den Bericht einmalig aus der Laufzeitumgebung des Linux-App-Dienstes:

   ```sh
   python -m simpleoffice_linux_worker_readiness --output /run/simpleoffice-worker/status.json
   ```

3. Setze beim Webserver `SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE=/run/simpleoffice-worker/status.json` und öffne als Administrator **SimpleOffice Remote → Linux-App-Profile**. Nur eingeschaltete Profile zeigen einen Status. Ein Bericht gilt weniger als 20 Sekunden. Wenn ein laufender Status gewünscht ist, muss der Betreiber den Befehl regelmäßig in der Worker-Umgebung ausführen, beispielsweise alle zehn Sekunden über den eigenen Dienstmanager. SimpleOffice startet diesen Job nicht selbst.

Bei Docker oder rootless Podman muss das **Verzeichnis**, nicht nur die einzelne Datei, eingebunden werden. Der Worker ersetzt die Datei atomar. Dem Worker wird dieses Verzeichnis schreibbar, der Web-App wird es nur lesbar eingebunden; das Dokumentenverzeichnis und der Docker-/Podman-Socket werden dafür nicht geteilt. Der tatsächliche Pfad und die Gruppe müssen zur lokalen Bereitstellung passen. Kein Mount des Host-Desktops, von Xauthority oder der Benutzersitzung ist erforderlich.

„Voraussetzungen erkannt“ bedeutet, dass die fest bekannten Programme und Helfer im Worker auffindbar sind. Das ist kein erfolgreicher App-Start, kein Zugriffsrecht und keine Freigabe zur Fernsteuerung. Alte, fehlerhafte und fehlende Berichte werden als nicht verfügbar angezeigt.
