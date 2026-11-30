# Eine Pico-Tasterstation im lokalen Reaktionsraum

Diese optionale Referenz nutzt einen Pico (RP2040 mit MicroPython) und einen
3,3-V-USB-UART-Adapter pro physischer Station. Der Desktop-Browser verbindet
den Taster mit dem vorhandenen angemeldeten HTTPS-Spielraum. Andere Teilnehmer
können weiterhin Handy, PC oder Tastatur benutzen. Der Pico hat in dieser
Variante keinen eigenen WLAN-Dienst und empfängt keine allgemeinen Befehle.
Er bleibt beim Status immer physische Station 1; SimpleOffice weist dem
Browser die Nummer im Spielraum zu.

## Nur Kleinspannung, Aufbau durch Erwachsene

Für den ersten Test eine geeignete Kleinspannungs-Testanzeige und einen
potentialfreien Schließer nutzen. Kein Netzanschluss und kein direkt
angeschlossenes 5-V-/12-V-Signal an einem GPIO. Ein vorhandener 12-V-T5-Einsatz
braucht seinen eigenen, passend ausgelegten Treiber und seine eigene
Versorgung. Das Referenzprogramm steuert nur einen 3,3-V-Logikausgang; es
versorgt keine Lampe. Der externe Treiber muss beim Reset und bei ausgeschaltetem
Pico selbstständig aus bleiben. Vor einem tatsächlichen Aufbau Pinbelegung,
Pegel und Trennung anhand der konkret verwendeten Teile prüfen.

| Signal | Firmware-Vorgabe |
| --- | --- |
| UART1 TX/RX | GP4/GP5, 115200, 8N1, 3,3-V-Logik; Adapter darf diese Pins nicht speisen |
| Signal an den Anzeigetreiber | GP14, aktiv high, beim Start low |
| Potentialfreier Taster | GP15, interner Pull-up, aktiv low |

Für die serielle Verbindung nur TX, RX und gemeinsame Signalmasse des
3,3-V-Adapters verwenden, nicht dessen Versorgungspin. Die [RP2-Referenz für
MicroPython](https://docs.micropython.org/en/latest/rp2/quickref.html) beschreibt
die Zuordnung von UART1; die [GPIO-Referenz](https://docs.micropython.org/en/latest/library/machine.Pin.html)
beschreibt Eingang, Pull-up und Startpegel. Die USB-REPL des Boards dient
allenfalls zum Übertragen der Dateien; nicht denselben Port als Spielstation
auswählen und keine REPL auf UART1 legen. Die vom Browser angebotenen
USB-UART-Identitäten sind dieselben wie bei der bestehenden ESP32-Anbindung.

## In SimpleOffice verbinden

1. `main.py`, `reaction_station.py` und `reaction_serial.py` auf den Pico
   kopieren. Vor einer Last erst mit Kleinspannungs-Testanzeige prüfen.
2. **Kinder → Reaktionsparcours → Mit Handys oder PCs zusammenspielen** im
   Desktop-Browser mit Web Serial unter der privaten, vertrauenswürdigen
   HTTPS-Adresse öffnen. **Pico verbinden (mit Erwachsenen)**
   wählen und den passenden Adapter ausdrücklich auswählen. Solange die Antwort
   des Pico aussteht, sind Raum öffnen und Beitreten deaktiviert. Bei Bedarf
   **Pico-Einrichtung abbrechen** wählen und direkt am Bildschirm spielen;
   ein eingegebener Raumcode bleibt erhalten.
3. Sobald **Pico verbunden** angezeigt wird, Raum öffnen oder beitreten. Sobald der Raum die Station
   aktiviert, schaltet der Pico die Anzeige und wartet auf den Taster.
   Der Browser übermittelt die erfassten Millisekunden an denselben
   Spielraum; beide Teilnehmer sehen denselben Spielstand.

Die Messung beginnt unmittelbar nach dem Setzen des Ausgangs und endet beim
entprellten Tastendruck (25 ms), nicht bei Ankunft im Browser. Sie schließt
Anzeige- und Tasterlatenz der Hardware ein, aber keine USB- oder
Netzübertragungszeit. Sie ist keine Kalibrierung und kein Raster für
Gerätevergleiche. Bei fehlender Verbindung werden keine neuen Zeiten
erfunden; die Firmware deaktiviert ihre Anzeige, wenn zwei Sekunden lang
kein gültiger Heartbeat eintrifft. Ein bereits gedrückter Taster erfordert
erst eine stabile Freigabe. Das Gerät startet dunkel.

## Prüfung

```bash
python -m unittest discover -v -s tests -p 'test_pico_reaction*.py'
node --test tests/kids_reaction_rooms.test.cjs
python -m unittest -v tests.test_kids_reaction_room_tls
```

GPIO, UART und Browser-Eingaben sind im Test synthetisch. Der lokale TLS-Test
verwendet die echte Raumlogik mit zwei getrennten Testidentitäten, prüft
einen identischen Spielstand auf beiden Clients und lehnt einen doppelt
übermittelten Treffer ab. Die Flask-Prüfung verwendet zusätzlich Anmeldung,
CSRF und den bestehenden LAN-Proxy. Die Firmware ist
nicht am echten Pico oder einer echten 12-V-Anzeige verifiziert. Ein
ausstehender physischer Abnahmetest umfasst den Ausgangspegel beim
Ein-/Ausschalten, ein vollständiges Spiel sowie Abziehen des USB-Adapters
während einer Runde.

## Firmware-Entwurf: mehrere Taster pro Pico (v2)

Die vorhandene Einzeltaster-Firmware und ihr Browser bleiben unverändert. Für
den separaten v2-Aufbau `array_boot.py` als `main.py`, sowie
`array_driver.py`, `array_session.py` und `button_modes.py` auf das Board
kopieren. `array_profile.example.py` als `array_profile.py` an den Aufbau
anpassen. Das Beispiel nutzt fünf Taster und einen getrennten DIP; weitere
Taster bekommen jeweils einen eigenen GPIO. Der DIP ist optional; bei
konfiguriertem DIP ist offen/abgezogen gleich „Spiel gesperrt“. Einschalten
erlaubt das Spiel, startet es aber nicht. Ausschalten während der Runde
bricht ab und sperrt. Langer Druck auf Taste 1 wechselt den lokalen Modus
genau einmal; innerhalb einer Runde wird der Wechsel bis zum bestätigten
Ende vorgemerkt. Ein Timeout verwirft die Vormerkung. Gedrückt gehaltene
Tasten werden bei einem Wechsel für die neue Funktion nicht übernommen.

Die v2-Strecke auf dem ausdrücklich ausgewählten lokalen UART meldet die
stabile Gerätekennung und getypte Ereignisse. Sie akzeptiert weder URLs noch
Netzbefehle oder Firmwarebefehle. Gerätekennung ist kein Berechtigungsnachweis.
`HELLO2 <16 Hexzeichen>` liefert `READY2` mit ID, Tastenanzahl und Modus.
Weitere Befehle tragen zuerst dieselbe Sitzung und eine positive,
steigende Befehlsnummer: `KEEP2`, `MODE2 game|shortcut`, `ROUND2`,
`ARM2 <Ticket> <Dauer-ms>`, `CANCEL2 <Ticket>`, `END2`, `LOCATE2 <Geräte-ID>`.
`ARM2` nutzt Dauer 0 für den Übungsmodus. Bestätigungen der Spielfreigabe
und Tastenmessungen enthalten die Kennung des bestätigten Raumintervalls.
`LOCATE2` wirkt nur auf die passende eigene Kennung, maximal 1,2 Sekunden
und nicht während eines Spiels. Der LED-Ausgang ist optional. Bei
Verbindungsausfall werden Signale ausgeschaltet und Eingaben gesperrt.
Die Felder nach der Befehlsnummer fehlen, wenn kein Argument angegeben ist.
Für v2 kannst du auf der Spielraumseite gezielt **Taster-Array** wählen
und den eigenen Adapter
bestätigen. Die Seite zeigt bestätigte ID, Tastenanzahl, Modus und DIP-Freigabe.
**Diesen Pico finden** funktioniert, wenn die Station ein LED-Profil hat.
Im Shortcut-Modus zeigt die Prüfung die Nummer der gedrückten Taste an,
führt aber keine Aktion aus. Wähle den Spielmodus bei freigegebenem DIP.
Vor Raumstart oder Beitritt wartet der Browser auf die Bestätigung des Pico.
Im Raum gelten nur die entprellten Flanken der freigegebenen Spielaufforderung.
Bei Verbindungsausfall oder DIP-Entzug endet der Raum lokal ohne Umstieg auf
virtuelle Eingabe. Beim bestätigten lokalen Raumende bleibt der Pico verbunden;
ein per Langdruck vorgemerkter Wechsel wird erst dann angewendet.

`station_display.py` berechnet eine Übersicht oder mehrere Seiten für
verschiedene Textgrößen. Das Display bleibt optional. Es gibt hier noch
keinen I²C-/SPI-Treiber, keine Web-Zuordnung und keine HTTP-Aktion.
Alle Tests verwenden synthetische GPIOs, UART und Anzeigeprofile; keine
Aussage über konkrete E-Paper-Controller, reale Hardware oder WLAN.

### Station benennen und einfache Shortcuts testen

Im verbundenen Array **Name und Shortcuts** öffnen. Namen und die gewünschten
Seiten für einzelne Tasten wählen und speichern. Profile gehören zum
angemeldeten Konto und der bestätigten Pico-Kennung. Bis zu 20 Profile pro
Konto. Ein leerer Name ohne Belegung entfernt das gespeicherte Profil.
Nur drei eingebaute Seiten sind als Ziele verfügbar; URLs können nicht
eingegeben werden. Der Browser muss sich im Shortcut-Modus befinden und
**Shortcuts in diesem Tab aktivieren** muss ausdrücklich gewählt werden.
Ein passender Tastendruck öffnet die Seite im selben Tab und deaktiviert
Shortcuts. Verbinden, Speichern, Spielbetrieb, Hintergrund und Trennen
aktivieren sie nicht automatisch. Daraus entstehen keine Workflow- oder
HTTP-Aktionen auf dem Pico.


### Persönliche Aufgaben per Taste

Einfacher Weg: Unter **Automation 3.0 → Persönliche Aufgabe für eine Pico-Taste** nur den Titel eingeben und speichern. Im Stationsprofil ist dort auch ein Link. Speichern legt nur die Regel an. Die Aufgabe wird erst beim freigegebenen Tastendruck erstellt. Ist die Standardliste geteilt oder archiviert, wird keine Aufgabe angelegt.

Mit **Automation 3.0** in den gespeicherten Einstellungen kann ein Admin eine aktivierte eigene Regel mit Auslöser `{"type":"event","name":"pico.button"}` und genau einer Aktion `{"type":"task.create","payload":{"title":"Lager prüfen","values":{}}}` einer Taste zuordnen. Zusätzlicher Geltungsbereich, Bedingungen, geteilte Listen, beliebige Befehle oder Netzwerkziele sind hier nicht zugelassen. In **Name und Shortcuts** die passende Aufgabe wählen und das Profil speichern. Shortcut-Modus bestätigen und einmalig freigeben. Nur eine konfigurierte Aktion innerhalb von höchstens 30 Sekunden. Tabwechsel, Verbindungsverlust, Wechsel zum Spiel oder Profiländerungen setzen die browserseitige Freigabe zurück. Bei unklarem Ergebnis nicht automatisch wiederholen. Die serverseitige Freigabe ist sitzungsgebunden und kurzlebig; das ersetzt keinen Hardware-Nachweis und kein direktes WLAN-HTTP des Pico.
