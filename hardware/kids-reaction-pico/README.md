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
