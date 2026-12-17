# Persistenter Datenlogger für Dateien, Linux und HTTP-Sensoren

## Zweck und Nutzen

Der Datenlogger bildet konfigurierbare Messkanäle mit Zeitstempel, Einheit,
Beschreibung, Farbe und Zugriffsrechten. Ein Kanal kann manuell oder regelmäßig
aus Dateibeständen, Linux-Systemwerten, `lm-sensors -j` oder einer numerischen
Eigenschaft einer HTTP/JSON-Antwort gespeist werden. Die Weboberfläche zeigt
Verläufe, normalisiert mehrere unterschiedlich skalierte Reihen zum Vergleich
und bietet einen authentifizierten JSON-Export. Die Messdaten bleiben in
`<Dokumentwurzel>/.simpleoffice-meta/datalogger.sqlite3` persistent.

Jeder angezeigte und exportierte Messwert nennt seine Quelle, den Quellentyp und
die konfigurierte Messgröße beziehungsweise den JSON-Pfad. Manuelle Eingaben
werden ausdrücklich als solche gekennzeichnet; dadurch bleiben gleichartige
Werte aus mehreren Sensoren unterscheidbar.

## Standards und daraus abgeleitete Entscheidungen

- [RFC 8259 Abschnitt 9](https://www.rfc-editor.org/rfc/rfc8259.html#section-9)
  verlangt, dass Parser gültiges JSON akzeptieren, und erlaubt Größen-, Tiefen-
  und Zahlenlimits. Der Sammler akzeptiert JSON über den Standardparser, liest
  höchstens 1 MiB und übernimmt nur endliche numerische Werte. Ein einfacher
  Objekt-/Array-Pfad ersetzt gefährliches `eval`; dies folgt auch den
  Sicherheitshinweisen aus [Abschnitt 12](https://www.rfc-editor.org/rfc/rfc8259.html#section-12).
- [RFC 9110 Abschnitt 9.3.1](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.3.1)
  definiert GET als sichere Abfrage einer Repräsentation. Automatische Quellen
  verwenden ausschließlich GET, folgen keinen Umleitungen und senden keinen
  Request-Body.
- Zugangsdaten in HTTP-URIs sind nach [RFC 9110 Abschnitt 4.2.4](https://www.rfc-editor.org/rfc/rfc9110.html#section-4.2.4)
  abzulehnen. Das optionale HTTP-Header-Token wird daher direkt in der
  Quellenkonfiguration gespeichert (nie in Umgebungsvariablen) und beim Anlegen
  nie wieder angezeigt. Ältere `header_env`-Verweise werden ignoriert; das Token
  muss erneut eingetragen werden.
- HTTP-Anmeldedaten benötigen einen geschützten Transport; siehe
  [RFC 9110 Abschnitt 11](https://www.rfc-editor.org/rfc/rfc9110.html#section-11).
  Für entfernte Sensoren ist HTTPS erforderlich; bewusstes HTTP ist nur für
  ausdrücklich freigegebene lokale Geräte vorgesehen.

Nicht implementiert sind OpenMetrics/Prometheus-Exposition, MQTT, automatische
Erkennung im Netz und automatische Löschung/Aggregation alter Messwerte. Diese
Grenzen vermeiden unbemerkte Freigaben, Netzwerkscans und Datenverlust.

## Bedienung und Quellen

### Serverdiagnose und Auswertung

Auf einem Linux-Server unter **Datenlogger → Server-Messungen mit Vorlagen
einrichten** eine Vorlage auswählen. Sie legt je Administratorkonto einen
privaten Kanal mit Quellenintervall 60 Sekunden an. Erneutes Öffnen dupliziert
nichts. Freier/Gesamtspeicher beziehen sich auf die Dokumentwurzel, Uptime auf
`/proc/uptime`. Bei Containern können Linux-Systemwerte den Host beschreiben;
`load1` ist keine CPU-Auslastung in Prozent. Diese Vorlagen messen weder andere
Datenträger noch SMART, sofern nicht separat eingerichtet.

**Kanal auswerten** öffnet standardmäßig die letzten sieben UTC-Kalendertage.
Die Datumsfelder grenzen Tabelle, Grafik und Export gemeinsam ein: Das
Enddatum ist einschließlich. Der zuletzt gespeicherte Wert ist separat von
Erfassungsfehlern sichtbar. Nur echte gültige Werte erscheinen als Punkte,
fehlende Werte werden nicht als Null ergänzt. Die Fehlerliste zeichnet neue
fehlgeschlagene Quellenabfragen auf; ein nicht laufender Worker erzeugt dort
kein künstliches Ereignis. Die Sekundäransicht zum Vergleich skaliert jede
Reihe separat und ist kein Vergleich absoluter Messwerte.

CSV listet Messwerte und protokollierte Erfassungsfehler mit UTC-Zeitstempel,
Kanal, Quelle, Einheit, Status und Fehlercode. Ein Fehler hat keinen Messwert.
JSON liefert dieselbe Zeitspanne und listet Erfassungsfehler separat. Text und
PDF liefern eine lesbare Zusammenfassung mit Anzahl, Bereich, Mittelwert und
den letzten Fehlermeldungen. Alle Formate verwenden die Kanalrechte und sind
bei übergroßen Zeiträumen begrenzt. Beim bisherigen direkten `data.json` ohne
Datumsparameter bleiben die alten API-Parameter gültig. Berichtplanung, Versand
und Schwellwertregeln sind in dieser Ausbaustufe nicht aktiv.

Der optionale lokale Hilfsaufruf `python -m tools.datalogger_smart_snapshot`
liest eine vorhandene JSON-Ausgabe von `smartctl` über Standardeingabe. Er gibt
nur gültige Zustands-, Temperatur- und Laufzeitwerte aus; keine Seriennummern
oder Rohmeldungen. Er ruft weder SMART-Befehle noch `sudo` selbst auf. Die
Einbindung einer administrativ bereitgestellten Quelle und die Prüfung mit
echter Hardware bleiben separat erforderlich.

Unter **Datenlogger** wird zuerst ein Kanal angelegt. Eigentümer und Administratoren
können Lesende und Bearbeitende als vorhandene Benutzernamen eintragen.
Bearbeitende dürfen Werte und Quellen ändern; Lesende sehen Verlauf und Export.

- Linux: `load1`, `load5`, `load15`, `memory_used_percent`,
  `disk_used_percent` (Pfad) oder `temperature_c`.
- Dateien: relativer Pfad innerhalb der Dokumentwurzel, `count`, `total_bytes`
  oder `mtime`; Symlinks werden nicht verfolgt und der Lauf endet nach dem
  konfigurierten Eintragslimit.
- HTTP/JSON: URL und Pfad wie `room.temperature` oder `sensors[0].value`.
  Zulässige Ziele stehen in den Worker-Einstellungen des Datenloggers
  (Datenlogger → Worker-Einstellungen → erlaubte Sensor-Hosts, einer pro Zeile
  oder Komma-getrennt); sicherer Standard ist `localhost,127.0.0.1,::1`.
  Beispiel: `sensor-keller.lan` eintragen und im Quellenformular das
  HTTP-Header-Token hinterlegen. Antworten sind auf 1 MiB und Abfragen auf fünf
  Sekunden begrenzt.
- `lm-sensors`: auf Debian/Ubuntu etwa `sudo apt install lm-sensors`, danach
  administrativ `sudo sensors-detect`; `sensors -j` zeigt die verwendbaren
  JSON-Pfade. SimpleOffice führt ausschließlich `sensors -j` ohne Shell aus.

### Android: Einzelwert oder Dauermessung

In der APK öffnest du **Datenlogger → Android-Sensoren messen**. Die Auswahl
zeigt nur unterstützte Sensoren, die auf dem Gerät vorhanden sind. Beispiele
sind Beschleunigung, Drehgeschwindigkeit, Licht, Luftdruck, Näherung,
Magnetfeld, Schwerkraft, lineare Beschleunigung, Temperatur und Luftfeuchte.
Die Umgebungstemperatur ist keine Akku- oder CPU-Temperatur. Bei
Beschleunigung und Drehgeschwindigkeit zeigt die App den Betrag, keine Achsen.

1. Sensor auswählen und Messwert ansehen. Mit **Messkanal anlegen** legst du
   bei Bedarf einen privaten Kanal mit passender Einheit an. Dadurch wird der
   angezeigte Wert noch nicht gespeichert.
2. **Messwert speichern** übernimmt den Einzelwert. Für eine Serie wählst du
   den ungefähren Abstand zwischen zwei Messwerten: 5 Sekunden, 15 Sekunden
   oder eine Minute. Tippe dann **Dauermessung starten**. Die Auswahl ist
   keine Gesamtdauer. Sensoren, die nur bei Änderungen Werte melden,
   können längere Pausen haben. Die Reihe läuft nur auf der sichtbaren Seite. Stopp, Navigation, ungültige Sitzung
   oder eine unbestätigte Speicherung beenden sie; sie startet nicht von
   selbst neu. Eine vor dem Stopp bereits gesendete Messung kann noch
   gespeichert werden.
3. **Bildschirm während der Dauermessung anlassen** ist optional und zunächst
   aus. Es hält die sichtbare App während einer unterstützten Messreihe wach,
   ist aber kein Hintergrundbetrieb und keine Messung bei gesperrtem Display.
4. **Messverlauf öffnen** zeigt den gewählten Kanal, ohne die Vorschau zu
   speichern. Wo vorhanden, stehen Gerätezeit und Speicherzeit getrennt.
   Eine Gerätezeit ist kein Hardware-Attest.

Die [ARM64-WebView-Prüfung](https://github.com/JensKapitza/SimpleOffice4Me/actions/runs/47480819294/job/145552426759)
hat die Vordergrundserie und das Wachhalten im Emulator abgenommen. Das ist
keine Einzelabnahme sämtlicher Sensoren auf einem physischen Handy. Details
und Grenzen siehe [Android-Sensoren #1412](https://github.com/JensKapitza/SimpleOffice4Me/issues/1412).

## Prozess-, Fehler- und Ausfallverhalten

`tools.datalogger_worker` läuft getrennt und niedrig priorisiert. Langsame
Dateisysteme oder Sensoren belegen daher keinen WSGI-Thread und verzögern weder
Anmeldung noch Weboberfläche. Pro Durchlauf sind höchstens 100 fällige Quellen
aktiv. Statuscodes wie `host_denied`, `http_failed`, `entry_limit` oder
`lm_sensors_missing` sind in der Kanalansicht sichtbar; Antworttexte,
Zugangswerte und Stacktraces werden dort und im Audit nicht gespeichert.
Ein Fehler verwirft nur diesen Messpunkt; der nächste Intervalllauf bleibt aktiv.
Eine exklusive Prozesssperre verhindert doppelte Messungen, falls die Anwendung
versehentlich mehrfach mit derselben Dokumentwurzel gestartet wird.

## Sicherheit, Datenschutz und Rechte

Standardmäßig sieht nur der Eigentümer einen Kanal. Administratoren dürfen im
Rahmen ihrer Systemverantwortung alle Kanäle verwalten. HTTP-Ziele brauchen eine
Host-Whitelist (SSRF-Schutz), Umleitungen sind gesperrt, Dateipfade bleiben in
der Dokumentwurzel, Symlinks werden übersprungen, Zahlen müssen endlich sein.
Die SQLite-Datenbank und ihr WAL gehören in die normale verschlüsselte Sicherung
der Dokumentwurzel. Messwerte können Personen- oder Betriebsdaten sein; deshalb
sollten Kanäle sparsam freigegeben und Sensorbezeichnungen ohne Geheimnisse
gewählt werden.

## Migration, Sicherung und Deaktivierung

Die Änderung ist additiv und benötigt keine Datenmigration. Der Dienst lässt
sich vor dem Start mit `SIMPLEOFFICE_DATALOGGER=0` deaktivieren; vorhandene Daten
und die manuelle Oberfläche bleiben erhalten. Einzelne Quellen können in der UI
pausiert werden, ohne Messpunkte zu löschen. Zur Rückkehr genügt es, den Dienst
zu deaktivieren und den Navigationsbereich nicht zu verwenden. Ein konsistentes
Backup entsteht per SQLite-Backup oder bei gestopptem Dienst durch Kopieren der
DB samt `-wal`/`-shm`.

Administratoren können das globale Pollintervall unter **Datenlogger →
Worker-Einstellungen** ändern. Der Standard beträgt 5 Sekunden; zulässig sind
1–60 Sekunden. Das Intervall bestimmt, wie oft der getrennte Worker nach fälligen
Quellen sucht; das jeweilige Messintervall der einzelnen Quellen bleibt davon
unabhängig. Eine Änderung wirkt beim nächsten Worker-Zyklus; ein bereits
laufender Wartezyklus kann noch bis zu 60 Sekunden dauern. Der Wert wird in der
Datenlogger-SQLite-Datei gespeichert. `SIMPLEOFFICE_DATALOGGER_TICK_SECONDS`
bleibt als Übergangswert für vorhandene Installationen und direkte Workerstarts
wirksam, bis ein Administrator den Wert erstmals speichert.

Wird eine Quelle während einer laufenden Abfrage deaktiviert oder neu
aktiviert, verwirft der Worker das Ergebnis der alten Abfrage, auch wenn beide
Änderungen in derselben Sekunde liegen. Bereits gespeicherte Messwerte bleiben
erhalten. Ein wiederholter automatischer Messwert derselben Quelle und
desselben Zeitstempels erzeugt keinen zusätzlichen Protokolleintrag.

## Tests und bekannte Grenzen

Automatisierte Tests decken Persistenz, Audit, manuelle und automatische Werte,
Leser-/Bearbeiterrechte, Feature-Sperren, Pfad-Traversal, Eintragslimits,
HTTP-Whitelist, JSON-Pfade, Fehlercodes, Prozessdeaktivierung und JSON-Export ab.
Der Vergleich normalisiert Reihen und ist daher nicht für absolute Einheiten
gedacht. Hochfrequente Telemetrie, verteilte Worker, Downsampling, Alarme und
eine Prometheus-Schnittstelle bleiben spätere Ausbaustufen.
