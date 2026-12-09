# Einen lokalen FRITZ!-Aktor nach einer Kopie schalten

Voraussetzungen: SimpleOffice-Administratorkonto, aktivierte V3-Aktivitäten, -Automation und -Jobs, laufender Jobworker; eine FRITZ!Box bzw. ein Gateway mit der [Smart-Home-REST-API](https://fritz.support/resources/SmarthomeRestApiFRITZOS85.html) und ein separates Routerkonto mit Smart-Home-Schreibrecht. SimpleOffice erreicht die private IPv4-Adresse des Gateways über HTTPS.

Das Ziel ist eine bereits gekoppelte, einzelne und erreichbare Einheit, z. B. eine Lampe, Zigbee-Steckdose oder ein Relais. Entscheidend ist, ob der gewählte FRITZ!-Endpunkt für diese Einheit eine gültige, nicht gesperrte Ein-/Aus-Schnittstelle meldet. Bei Zigbee brauchst du je nach Modell [eine FRITZ!Box mit Zigbee](https://fritz.com/apps/knowledge-base/FRITZ-Box-7690/3435_smart-home-gerat-eines-anderen-herstellers-einsetzen) oder ein [FRITZ!Smart Gateway](https://fritz.com/apps/knowledge-base/FRITZ-Smart-Gateway/3435_Smart-Home-Gerat-eines-anderen-Herstellers-einsetzen/). SimpleOffice koppelt keine Zigbee-Geräte selbst. Gruppen, Szenarien und reine Sensoren sind ausgeschlossen. Vor der Freigabe prüfen, was am Aktor angeschlossen ist; keine sicherheitskritischen Lasten automatisieren.

1. Öffne **Kommunikation → Automation 3.0 → Lokaler FRITZ!-Aktor nach einer Kopie**.
2. Hinterlege lokale IPv4-Adresse, den Namen im TLS-Zertifikat und das separate Routerkonto. Bei eigener Zertifizierungsstelle trage ihr PEM-Zertifikat ein; die Zertifikatsprüfung bleibt aktiv.
3. Wähle Browser-Kopie oder vollständig erfolgreichen geplanten Kopierjob, **Ein** oder **Aus** und eine Frist von 10 bis 600 Sekunden. Bei geplanten Jobs muss der Betreiber dieses SimpleOffice-Konto als Empfänger der Jobmeldung auswählen.
4. Speichere zunächst ohne Aktivierung. **Aktoren suchen, ohne zu schalten** listet erreichbare kompatible Ein-/Aus-Aktoren aus dem gespeicherten Gateway. Wähle den Aktor nach seinem Namen; die daneben angezeigte Einheitenkennung unterscheidet gleichnamige Aktoren. Speichere die Auswahl, während die Regel pausiert bleibt. Falls die Kennung schon bekannt ist, kann sie auch direkt eingetragen werden. **Verbindung prüfen, ohne zu schalten** prüft den aktuell ausgewählten Aktor.
5. Aktiviere ausdrücklich für künftige Kopien. **Pausieren** verwirft die Freigabe für ausstehende Aktionen, lässt aber den aktuellen Schaltzustand unverändert.

Beim Bearbeiten bleibt ein gespeichertes eigenes CA-Zertifikat erhalten, wenn
das Feld leer bleibt. Zum Entfernen muss die entsprechende Option ausdrücklich
angekreuzt werden. Das Speichern geänderter Einstellungen pausiert eine aktive
Regel; die Seite weist darauf hin und die Regel kann nach der Prüfung wieder
aktiviert werden.

Die Verbindungsprüfung unterscheidet fehlende oder nicht erreichbare Aktoren,
Zertifikatsprüfung, abgelehnten Kontozugriff und vorübergehend gesperrte Anmeldung.
Mehrdeutige Login-XML-Antworten (mehrfacher Challenge-, Sperrzeit- oder SID-Wert, widersprüchliche oder unvollständige Rechtepaare) werden abgelehnt. Nur ein eindeutiges Smart-Home-Schreibrecht erlaubt eine Sitzung.
Sie ändert weder die Regel noch den Schaltzustand. Bei einem
Zertifikatsfehler prüfe den hinterlegten Namen und die Vertrauenskette;
die Prüfung lässt sich nicht durch diese Aktion abschalten.

Die Frist begrenzt den Start der Aktion, nicht die Schaltdauer. Ein automatisches Ausschalten nach Dauer, eine föderierte Aktorsteuerung und eine Bestätigung durch physische Zustandsmessung sind nicht Teil des Piloten. „Vom Gateway angenommen“ ist keine Bestätigung, dass der Aktor tatsächlich geschaltet hat. Bleibt die Antwort eines versendeten Schaltbefehls unklar, wird dieser nicht nochmals geschickt. Bricht die HTTPS-Antwort vor der angegebenen Inhaltslänge ab, gilt auch eine scheinbar leere Schaltantwort als unbestätigt; eine unvollständige Leseantwort wird verworfen. Mehrfache oder ungültige Content-Length-Angaben, widersprüchliche Längen- und Transfer-Encoding-Header sowie nicht unterstützte Transfer-Codierungen werden ebenfalls abgelehnt. Eindeutige Antworten mit einer Länge, Chunked-Framing oder Verbindungsende bleiben möglich. Bei Chunked-Framing muss auch der Trailerbereich mit einer vollständigen CRLF-Leerzeile enden; fehlende oder abgeschnittene Trailerabschlüsse und mehr als 64 KiB Trailer werden nicht bestätigt. JSON-Antworten mit mehrfach vorhandenen Objektschlüsseln oder den ungültigen Zahlenkonstanten NaN und Infinity werden vor der Geräteprüfung verworfen; sie können keine Schaltfreigabe erteilen. Abgelaufene Ereignisse schalten nicht nachträglich. Die Kontaktintegration und ihre Anmeldedaten werden nicht verwendet.

[FRITZ! Smart Home REST API](https://fritz.support/resources/SmarthomeRestApiFRITZOS85.html) · [FRITZ! Session-ID-Referenz](https://fritz.support/resources/HTTP_Session-ID_EN.pdf)

## Zigbee-Aktor fehlt in der Liste

Bei einer FRITZ!Box 7530 AX wird der Zigbee-Aktor am [FRITZ!Smart Gateway](https://fritz.com/service/wissensdatenbank/dok/FRITZ-Box-7530-AX/3728_Smart-Home-Gerat-am-FRITZ-Smart-Gateway-anmelden/) angemeldet. Prüfe in der Mesh-Übersicht zuerst das Mesh-Symbol des Gateways und dann im Smart-Home-Menü, ob der gewählte FRITZ!-Endpunkt den Aktor anzeigt. Unterscheide dabei FRITZ!-Bedienoberfläche und REST-Verfügbarkeit: Erst die lesende Aktorsuche in SimpleOffice bestätigt, dass dieser Endpunkt eine verwendbare Ein-/Aus-Einheit meldet. Bei Gateway- und Box-Einträgen mit ähnlichem Namen hilft die Einheitenkennung in der Auswahlliste.

Erst für die eigentliche Hardwareabnahme eine ungefährliche Testlast, etwa eine Tischlampe, verwenden. Getrennt prüfen: (1) Suche und Verbindungstest schalten nichts, (2) eine neue bestätigte Kopie schaltet nur den bewusst ausgewählten Aktor, (3) bei erwartetem Countdown schaltet das Gateway auch dann ab, wenn SimpleOffice danach nicht mehr verbunden ist. Die Quittung der App ersetzt die Beobachtung am Gerät nicht.

## Vorhandenen FRITZ!-Abschalt-Countdown anzeigen

Bei ausgewähltem Aktor liest **Abschalt-Countdown am Gateway lesen** optional
die aktuelle Konfiguration genau dieses Aktors. Angezeigt wird nur ein eindeutig
als Abschalt-Countdown gemeldeter Wert in Minuten, wenn Gateway und Gerät die
Angabe liefern. „Nicht lesbar“ bedeutet nicht, dass der Aktor die Funktion
grundsätzlich nicht unterstützt. SimpleOffice schaltet nicht, startet keinen
Countdown und ändert weder FRITZ!-Einstellungen noch die Kopierregel. Der
angezeigte Wert ist kein Nachweis für das tatsächliche Ausschalten.

Für einen Test an einer dafür vorgesehenen Lampe: In der [FRITZ!-Bedienoberfläche zur Geräteautomatik](https://fritz.com/apps/knowledge-base/FRITZ-DECT-500/3541_FRITZ-DECT-500-einsetzen)
unter **Automatisch Schalten** nach einem **Countdown** suchen. Falls vorhanden,
als Abschalt-Countdown auf z. B. 10 Minuten einstellen. Separat prüfen, ob
ein bestätigtes Einschalten aus SimpleOffice den Countdown am Gateway auslöst,
auch wenn danach SimpleOffice getrennt wird und Gateway und Aktor verbunden
bleiben. Diese Kombination ist noch nicht auf Hardware bestätigt.

## Nur mit erwartetem Abschalt-Countdown einschalten

Für **Einschalten** kannst du optional **Abschalt-Countdown am Gateway
voraussetzen (Min.)** eintragen, etwa 10 Minuten. Stelle zuerst denselben
Abschalt-Countdown am Gateway ein. SimpleOffice schaltet nur, wenn der
Countdown für genau diesen Aktor unmittelbar vorher lesbar ist und der
gewünschten Dauer entspricht. Fehlt der Wert oder weicht er ab, bleibt der
Aktor unverändert. Ist sie bereits an, wird sie nicht erneut eingeschaltet,
damit der laufende Countdown nicht über diesen Workflow neu gestartet wird.
Bei **Ausschalten** muss das Feld leer bleiben. Alte Regeln ohne diese
Option behalten ihr Verhalten.

Die Frist „Ausführen innerhalb“ bleibt davon unabhängig. Die Option
ändert keine Gateway-Einstellungen und legt keinen Abschaltjob an.
Der gelesene Wert und der Schaltbefehl sind getrennte Gateway-Anfragen;
andere Steuerungen können den Zustand zwischenzeitlich ändern. Das
tatsächliche Abschalten und der Betrieb ohne laufendes SimpleOffice
müssen bei deinem Gateway und deinem Aktor separat geprüft werden.

## Hardware-Abnahme festhalten

Synthetische Tests können diese Beobachtung nicht ersetzen. Für einen
abgegrenzten Test eine ungefährliche Lampe an genau einem gewählten Aktor
verwenden, keine Heiz- oder sonstige kritische Last. Gateway und Aktor bleiben
durchgehend verbunden; für die Abschaltprüfung nur SimpleOffice stoppen.

- Gateway-Modell, FRITZ!OS-Version und Aktor-Modell notieren (keine Zugangsdaten,
  keine Sitzungs-ID und keine Seriennummer).
- Soll-Countdown, Uhrzeit des beobachteten Einschaltens, Zeitpunkt der
  SimpleOffice-Trennung und tatsächliches Ausschalten festhalten.
- Getrennt vermerken: lesende Suche ohne Schalten, nur der gewählte Aktor
  schaltet nach bestätigter Testkopie, der Aktor schaltet ohne SimpleOffice ab.
  Nicht beobachtete Schritte als offen markieren, nicht aus der Quittung ableiten.

### Geplante Kopie getrennt abnehmen

Für den geplanten Auslöser muss der Kopierjob mit `--notify-account`
das exakte freigegebene lokale SimpleOffice-Konto angeben. `--actor`
ist nur für das Kopierprotokoll und ersetzt den Empfänger nicht. Ohne
Empfänger kann die Kopie also erfolgreich sein, ohne dass ein Schaltjob
entsteht. `--run-id` weglassen, damit jeder Aufruf eine neue Kennung
bekommt, oder pro geplantem Lauf eine neue Kennung vergeben. Dieselbe
Kennung nur für echte Wiederholungsversuche desselben Laufs verwenden.

Vor der Hardwareabnahme eine getrennte Test-Spiegelung einrichten und
den Aktor zunächst ausgeschaltet lassen. Über den tatsächlichen
Zeitplan eine Änderung an einer Testdatei kopieren lassen und prüfen,
ob genau der freigegebene Aktor einschaltet. Einen späteren Lauf mit
anderer Änderung und neuer Kennung getrennt prüfen. Einen unveränderten
Lauf und einen Wiederholungsversuch mit derselben Kennung nicht als
neues Signal werten. Einen Teillauf mit einem nicht verfügbaren zweiten
Ziel ebenfalls ohne Schaltsignal prüfen. Erst ein vollständig erfolgreicher
Wiederholungsversuch mit tatsächlich kopierten Dateien darf signalisieren.
Falls ein Abschalt-Countdown vorausgesetzt wird,
an der Testlampe auch das Abschalten bei getrenntem SimpleOffice
beobachten. Die automatische Ausführung und der beobachtete Schaltzustand
sind zwei getrennte Abnahmepunkte.

## Verlauf nach Änderung einer Regel

Jeder neue Versuch speichert, ob die freigegebene Regel ein- oder ausschalten wollte. Der Verlauf zeigt die ursprüngliche Auslösezeit und Frist mit gespeicherter Absenderzeitzone. Hat der Hintergrunddienst den Job beendet, erscheint auch dessen Abschlusszeit in derselben Zeitzone. Eine wartende Aktion ohne Abschluss erhält keinen erfundenen Zeitstempel. Ältere Aufträge ohne Aufzeichnung werden nicht als Ein- oder Ausschalten geraten. Aufträge einer inzwischen geänderten Regel werden als blockiert gezeigt. „Vom Gateway angenommen“ bedeutet keine Bestätigung des physischen Zustands.

Ist für einen neuen Versuch ein Abschalt-Countdown vorgeschrieben, zeigt der Verlauf auch nach einer Regeländerung die damals vorausgesetzte Minutenzahl. Das ist die Vorgabe und keine Messung oder Bestätigung des Ausschaltens. Älteren Aufträgen wird keine Schaltdauer nachträglich zugeordnet.


### Zeiten oder Aktion nachträglich ändern

Wenn die gespeicherte Verbindung unverändert bleibt, können beide Zugangsfelder leer bleiben. Änderungen an Gateway-Adresse, Zertifikatsname, Vertrauenszertifikat oder der direkt eingegebenen Aktorkennung verlangen beide Zugangsdaten erneut. Wie bei der Ersteinrichtung wird beim Speichern nichts geschaltet und die Regel bleibt pausiert, bis sie ausdrücklich aktiviert wird.
