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

## Isolierter Gedit-Launcher

Der Linux-Worker kann für das fest vorgegebene Profil **Gedit** ein neues,
leeres Fenster auf einem privaten Xvfb-Display mit eigener X11-Authentifizierung
und eigenem D-Bus starten. Die interne Funktion `fixed_gedit_frames()` akzeptiert
keine Argumente, Dateipfade oder Adressen und liefert nur Bilddaten und deren
Format zurück. Sie öffnet keine vorhandene Desktop-Sitzung und bietet keine
Tastatur- oder Mauseingaben. Die Anwendung darf nur in einem separaten,
nicht privilegierten Worker ohne Mounts der Host-Sitzung, privater Dateien
oder Container-Sockets laufen. Ein privates X11-Display allein ist keine
Prozess- oder Dateisystem-Isolation.

Der eigenständige Diagnose-Container zeigt mit einem kurzlebigen Gedit-Fenster,
dass Start und Bildquelle funktionieren. Er schreibt keine dauerhaften Dateien und gibt bei
Erfolg nur `screen_headless_fixed_gedit=pass` aus. Die Bilddaten selbst verlassen
den Container dabei nicht.

```sh
docker build -f packaging/Dockerfile.linux-gedit-worker -t simpleoffice-gedit-worker .
docker run --rm --init --network none --ipc private --read-only --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 128 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 simpleoffice-gedit-worker
```

Für rootless Podman sind dieselben Befehle mit `podman` statt `docker` möglich.
Kein Gerät, Host-Verzeichnis oder Port wird freigegeben. Der Container kann
nicht aus dem SimpleOffice-Katalog gestartet werden. Dazu fehlt weiterhin
eine autorisierte Verbindung vom Web-Katalog zum Worker für Start, Bindung
an genau einen Betrachter und Schließen der Sitzung. Die übrigen Linux-Profile
sind in diesem Launcher nicht implementiert.

Beim Schließen oder bei einem unvollständigen Start werden die bereits gestarteten
Prozessgruppen in umgekehrter Reihenfolge zum Stoppen aufgefordert, auch wenn ein
vorheriger Stop oder das Schließen einer Lesepipe fehlschlägt. Der Fehler wird
weitergegeben; ein solcher Fehler ist kein Nachweis einer vollständigen Bereinigung.

Ein Bild, dessen Lesevorgang noch lief, während das veröffentlichte Programm
beendet wurde, wird bei erkanntem Prozessende verworfen. Die bereits
vorhandene Ende-Signalisierung bleibt erhalten. Dies ist keine Garantie gegen
bereits zuvor übertragene oder im Empfänger gepufferte Bilder.
