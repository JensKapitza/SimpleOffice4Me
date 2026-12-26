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

## Optional: Status regelmäßig mit systemd aktualisieren

Dieses Beispiel gilt für einen vorhandenen systemd-Benutzerdienstmanager des dedizierten, nicht privilegierten Worker-Kontos. Es startet keine Remote-App. Zuerst den Einmalaufruf aus Schritt 2 mit derselben Python-Umgebung prüfen. Den Platzhalter zum Worker-Python und bei Bedarf den Ausgabepfad ersetzen; der Webserver muss weiterhin genau diese Datei lesen.

### Laufzeitverzeichnis und Zugriffsgrenzen

Der Betreiber stellt das Laufzeitverzeichnis vorab bereit; unter `/run` muss es nach einem Neustart gegebenenfalls neu angelegt werden. Verwende getrennte, nicht privilegierte Benutzer für Worker und Webserver sowie eine dedizierte gemeinsame Lesergruppe. Der Worker ist Eigentümer des Verzeichnisses, die Lesergruppe ist dessen Gruppe. Das Verzeichnis hat den Modus `2750` (setgid, nur der Worker darf schreiben); der atomar veröffentlichte Bericht hat `0640`. Der Webserver erhält ausschließlich Gruppen-Lese- und Verzeichnis-Durchgangsrechte, keine Schreibrechte oder schreibenden ACL-Einträge. Auch die übergeordneten Verzeichnisse müssen für die vorgesehenen Benutzer durchquerbar sein; unbeteiligte Konten dürfen den Bericht nicht lesen. Bei Docker/rootless Podman müssen die abgebildeten UID/GID tatsächlich zu dieser Eigentümer- und Gruppenregel passen. Das gesamte Statusverzeichnis dem Webserver nur lesbar einbinden, nicht die einzelne Datei: Der Worker ersetzt sie bei jeder Veröffentlichung atomar. Keine Geräte, Dokumentspeicher, Host-Sitzung oder Container-Sockets zusätzlich freigeben.

`~/.config/systemd/user/simpleoffice-worker-status.service`:

```ini
[Unit]
Description=SimpleOffice Linux worker readiness report

[Service]
Type=oneshot
ExecStart=/path/to/worker-venv/bin/python -m simpleoffice_linux_worker_readiness --output /run/simpleoffice-worker/status.json
TimeoutStartSec=5s
NoNewPrivileges=yes
UMask=0027
```

`~/.config/systemd/user/simpleoffice-worker-status.timer`:

```ini
[Unit]
Description=Refresh the SimpleOffice Linux worker readiness report

[Timer]
OnActiveSec=1s
OnUnitInactiveSec=10s
AccuracySec=1s
RandomizedDelaySec=0

[Install]
WantedBy=timers.target
```

Der nächste Lauf wird zehn Sekunden nach Ende des letzten geplant. Das kleine Genauigkeitsfenster ist Absicht: [systemd verwendet sonst standardmäßig ein Minutenfenster](https://manpages.debian.org/trixie/systemd/systemd.timer.5.en.html#AccuracySec=), während der Status nur knapp 20 Sekunden gilt. Das ist keine Garantie bei Überlastung, Suspend oder wiederholten Fehlern. Der Timer gilt nur solange der vorhandene Benutzerdienstmanager läuft. In Containern ohne diesen Manager den vorhandenen Worker-Scheduler verwenden, nicht systemd zusätzlich starten.

### Getrennte Container-Abnahme (CI)

Der vorhandene isolierte Gedit-Container-Test kann mit einer temporären Kopie des
bereits gebauten Worker-Images und einem ausschließlich für den Test angelegten
Statusvolume das ACL-Verhalten prüfen:

```sh
bash tools/smoke_linux_worker_status_acl.sh simpleoffice-gedit-worker
```

Der Test verlangt sechs manuelle Statuspublikationen durch UID 10001/GID 20001,
Lesen durch UID 10002/GID 20001 über einen schreibgeschützten Mount und
abgewiesenen Zugriff durch UID 10003/GID 20003, jeweils ohne Netzwerk, Host-Mounts
oder zusätzliche Laufzeitprivilegien. Anschließend prüft er Ablauf und erneute
Publikation. Das ist separat von der unten beschriebenen Timer-Abnahme; weder
die Systemd-Ausführung noch eine kombinierte Timer-/UID-Abnahme folgt daraus.
Der Testkandidat ist erst nach erfolgreichem gehosteten Lauf belegt.

### Isolierte Abnahme vor dem Dauerbetrieb

Nur in einer isolierten Testinstallation und **als Worker-Konto**:

```sh
systemd-analyze --user verify ~/.config/systemd/user/simpleoffice-worker-status.{service,timer}
systemctl --user daemon-reload
systemctl --user start simpleoffice-worker-status.timer
systemctl --user list-timers simpleoffice-worker-status.timer
```

Mindestens sechs aufeinanderfolgende, vom Timer ausgelöste Veröffentlichungen prüfen: Der Zeitstempel `checked_at` muss fortschreiten, die Datei vollständig und lesbar bleiben und bei jeder atomaren Ersetzung weiterhin die vorgesehenen Eigentümer-, Gruppen- und Moduswerte besitzen. Als getrenntes Webserver-Konto muss das Lesen gelingen; Schreiben und Neuanlegen müssen fehlschlagen. Ein unbeteiligtes Konto darf den Bericht nicht lesen. Bei Containern diese Prüfungen im tatsächlich verwendeten schreibgeschützten Verzeichnis-Mount und mit der vorgesehenen UID/GID-Abbildung durchführen.

Danach den Timer mit `systemctl --user stop simpleoffice-worker-status.timer` anhalten, einen eventuell gerade laufenden Einmalaufruf auslaufen lassen und den Zeitstempel der letzten vollständigen Veröffentlichung feststellen. Ab `checked_at + 20` Sekunden muss beim erneuten Aufruf der Administratorseite die Meldung „Der Dienstbericht ist abgelaufen.“ erscheinen. Erneut starten und prüfen, dass ein frischer Bericht sichtbar wird. Erst nach dieser isolierten Abnahme kann der Betreiber den Timer bei Bedarf dauerhaft aktivieren. Keine Root-Rechte, keine zusätzlichen Freigaben oder Mounts und keine Freigabe einer App aus diesem Beispiel.

### Stand der bisherigen Prüfung

In einer früheren isolierten Prüfung bestanden zehn Worker-/HTTP-Regressionsmethoden. `systemd-analyze --user verify` bestätigte die Syntax der Beispiel-Units mit angepassten Platzhalterpfaden. Sechs manuelle CLI-Veröffentlichungen zeigten atomare Dateierneuerung mit Modus `2750`/`0640` und geerbter Gruppe. Ein isolierter schreibgeschützter Verzeichnis-Mount erlaubte das Lesen aller sechs Ersetzungen und verweigerte Schreiben und Neuanlegen. Ablauf nach 20 Sekunden und ein frischer Bericht nach manueller erneuter Veröffentlichung wurden beobachtet. Nicht nachgewiesen sind damit die sechs timergetriebenen Veröffentlichungen im echten Benutzerdienstmanager sowie die getrennten Leser-/Outsider-UIDs. Diese Prüfungen bleiben vor dem Dauerbetrieb offen; es wurde kein produktiver Dienst gestartet.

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
