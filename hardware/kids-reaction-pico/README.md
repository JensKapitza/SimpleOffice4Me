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
Zeilen enden mit LF oder CRLF. Eingebettete oder doppelte CR-Zeichen machen
den gesamten Frame ungültig. Nach einem Verbindungsabbruch wird ein bereits
begonnener Frame bis zum nächsten LF verworfen; erst danach kann ein neuer
Handshake angenommen werden.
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

`station_display.py` und `display_refresh.py` verbinden die Firmware mit
einem **optional selbst bereitgestellten Anzeigeadapter**. Standardmäßig bleiben
`DISPLAY_FACTORY` und `DISPLAY_KEY` auf `None`. Für ein bekanntes SSD1306-I²C-OLED
gibt es das optionale Profil unten. E-Paper- und SPI-Modelle sind dadurch nicht
abgedeckt.

Für einen eigenen lokalen Adapter: Beide Module auf das Board kopieren und
in `array_profile.py` eine `DISPLAY_FACTORY` hinterlegen, die ein Objekt mit
`columns`, `rows`, `busy()` und `start(lines)` liefert. `busy()` ist eine
einzelne Abfrage; `start(lines)` startet höchstens einen kurzen, begrenzten
Transfer und darf niemals auf das Ende des Refreshs warten. Nach `start` darf
`busy()` erst dann wieder falsch melden, wenn die Aktualisierung abgeschlossen ist. Keine synchron
wartenden Treiber eintragen. Bus-GPIOs in `RESERVED` angeben. `DISPLAY_NAME`
ist optional, lokal und nicht mit dem Browser synchronisiert. Die Anzeige zeigt
die Stations-ID und den letzten bestätigten Stand von Modus und USB-Sitzung;
ein USB-Mastername ist in diesem Protokoll nicht verfügbar. Jede Seite ist mit
„Snapshot“ markiert, weil E-Paper bei Stromausfall alte Daten behalten kann.

Der Treiber fragt während einer aktiven Runde das Display nicht ab und schreibt
nichts. Außerhalb der Runde verarbeitet er nur den neuesten gewünschten Stand.
Nach einem begrenzten BUSY-Timeout bleibt das Display bis zum Neustart inaktiv.
Eine optionale Blättertaste ist ein eigener Momenttaster, nicht der DIP.
`DISPLAY_KEY` ist dessen Array-Position (2 bis zur Tastenanzahl), nicht die
GPIO-Nummer. Ohne Adapter wird eine gesetzte Blättertaste als Fehlkonfiguration
abgelehnt. Ist ein konfigurierter Adapter während des Betriebs ausgefallen,
bleibt die Blättertaste reserviert und löst keine andere Aktion aus.
`HOLD_MS` muss zwischen 1000 und 5000 liegen. Die Abnahme verwendet Testdoubles;
elektrische Anschlüsse, BUSY-Polarität und Transferdauer für ein bestimmtes
Panel sind nicht verifiziert.

#### Optional: SSD1306-I²C-OLED (128 × 32 oder 128 × 64)

Nur verwenden, wenn das Datenblatt des Moduls SSD1306, die Auflösung, die
I²C-Adresse und 3,3-V-Kompatibilität bestätigt. Auf dem Pico: SDA = GP6,
SCL = GP7, zusätzlich GND; Versorgung und Pull-ups nach dem Modul-Datenblatt
für 3,3 V anschließen. GPIOs sind keine physischen Pin-Nummern. Kein Anschluss an
5-V-Pull-ups. Verwechslungen mit SH1106, SPI und E-Paper nicht durch Ausprobieren
der Profile lösen.

Die optionale Datei `station_oled.py` und den [SSD1306-Treiber aus MicroPython-lib](https://github.com/micropython/micropython-lib/blob/a08087249fda8a7994f7c54ccaad29fb9fcc448a/micropython/drivers/display/ssd1306/ssd1306.py)
ausdrücklich auf dem Gerät bereitstellen. Die Standardinstallation bleibt
unverändert und lädt keinen Treiber nach. Beispiel für das lokale `array_profile.py`:

```python
from station_oled import I2C_PINS, open_oled

RESERVED = I2C_PINS  # oder zu den bereits reservierten GPIOs hinzufügen
DISPLAY_FACTORY = lambda: open_oled(64, 0x3C)  # Höhe 32 oder 64, Adresse laut Modul
DISPLAY_NAME = "Werkstatt"
# DISPLAY_KEY optional auf die Position eines separaten Momenttasters setzen
```

Der Adapter zeichnet pro neuer Seite einmal; während einer aktiven Runde wird
das Display nicht angesprochen. Fehlender Treiber, ungeeignete Firmware oder unvollständige I²C-Übertragung
sperren nur das optionale Display. Der schmale 32-Pixel-Bildschirm benötigt mehrere Seiten,
daher ist eine separate Blättertaste dort sinnvoll. Der größere Bildschirm
zeigt den Überblick im Regelfall auf einer Seite. Keine Live-Zeitmessung
oder Hardware-Kompatibilität aus den Tests ableiten. MicroPython v1.29.0 (Unix)
und der oben verlinkte Treiber haben beide Auflösungen mit virtueller I²C-
Schnittstelle durchlaufen; ein echtes Panel wurde nicht angeschlossen.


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


### Separate WLAN-Variante ohne Browser oder PC im Betrieb (Teststand)

Nur für einen WLAN-fähigen Pico mit MicroPython und verifizierender TLS-Unterstützung. Die vorhandene UART-Spiel-/Shortcut-Firmware bleibt unverändert. Diese Option ist ein separater Startmodus ohne Spielraum oder gleichzeitige Spielzeitmessung. Für die Inbetriebnahme `network_boot.py` bewusst als `main.py` installieren; zusätzlich `button_modes.py`, `network_shortcuts.py` und `pico_fixed_https.py` kopieren. Die lokale, nicht einzucheckende `network_profile.py` anhand von `network_profile.example.py` mit den eigenen GPIOs, einem erlaubten WPA-WLAN, UTC-Mindestdatum, DER-Vertrauenszertifikat sowie explizit freigegebener fester IPv4-Adresse, Zertifikatsname, Methode und Pfad pro Taste pflegen. Das Beispiel ist absichtlich nicht lauffähig und enthält keine Zugangsdaten. Kein HTTP-Fallback, kein Scan, keine Weiterleitungen oder automatische Wiederholung. [MicroPython 1.28: TLS und RTC](https://docs.micropython.org/en/v1.28.0/library/ssl.html).

Der Direktmodus bleibt bei unbekannter Firmware geschlossen. Für den nativen
RP2-Pfad sind die offiziellen Builds **Pico W** und **Pico 2 W** mit
MicroPython **1.29.0** und **Mbed TLS 3.6.6** vorgesehen; andere RP2-Versionen
oder angepasste Builds werden nicht automatisch freigeschaltet. Verwende nur
ein Originalabbild von [MicroPython für Pico W](https://micropython.org/download/RPI_PICO_W/)
bzw. [Pico 2 W](https://micropython.org/download/RPI_PICO2_W/). Die Firmware-
Kennung ist eine Kompatibilitätsprüfung, kein Nachweis der Herkunft des
installierten Abbilds. Das native TLS bindet die Verbindung an die hinterlegte
DER-CA und den erwarteten Hostnamen und verhandelt ausschließlich TLS 1.2 mit
ECDHE/AES-GCM. Die Prüfung einschließlich Zertifikatsgültigkeit endet vor
dem HTTP-Senden. Der Prüflauf mit der gleichen Mbed-TLS-Bindung im Unix-Port
war erfolgreich; RP2-Firmware, Funk und GPIO wurden noch nicht physisch
geprüft. Andernfalls USB/UART verwenden; den TLS-Schutz nicht abschalten.

Für den Offline-Vorabcheck zuerst nur `pico_fixed_https.py` auf das bewusst
gewählte Testgerät kopieren, noch kein WLAN-Profil und keinen neuen Bootcode.
Dann `mpremote connect <USB-Port> run tls_preflight.py` ausführen. Die Ausgabe
`direct_https_context: True` bestätigt nur, dass die lokale Firmwarekennung
und der TLS-Kontext passen. Es werden weder WLAN- noch Zielprofildaten gelesen,
keine Verbindung geöffnet und keine GPIOs geschaltet.

Stichprobe der offiziellen Downloads vom 6. Dezember 2026 (SHA-256 selbst
berechnet, nicht als Herausgebersignatur zu verstehen):

| Abbild | Beobachtete Kennung | SHA-256 |
| --- | --- | --- |
| [Pico W, v1.29.0](https://micropython.org/resources/firmware/RPI_PICO_W-20260824-v1.29.0.uf2) | `RPI_PICO_W`, RP2040 | `f918c0a082c6daf53e27998b7f990ba5f065db2e298b21a34024532a20786794` |
| [Pico 2 W Arm, v1.29.0](https://micropython.org/resources/firmware/RPI_PICO2_W-20260824-v1.29.0.uf2) | `RPI_PICO2_W`, RP2350 Arm | `c49c7ed93eb7eeaaa78436b17bd4329e5d4ccbaebc1e79503ad75e0a29c4530e` |

Das separate Pico-2-W-RISC-V-Abbild meldet `RPI_PICO2_W-RISCV` und wird in
diesem Schritt bewusst nicht zugelassen.

Nach Start ist die Sendefunktion gesperrt. RTC vor Verwendung richtig einstellen; nach Stromverlust erneut prüfen. Taste 1 lang halten schaltet die Freigabe für eine konfigurierte Aktion höchstens 30 Sekunden aktiv. Verbindungsverlust, Ablauf, eine bestätigte Taste oder zwei gleichzeitige belegte Tasten beenden die Freigabe. LED: ein kurzes Signal für Freigabe/Sperren, zwei für vom Server bestätigte Annahme, drei für Abbruch oder unklaren Ausgang. Keine Aktion wird automatisch wiederholt. Die Tests verwenden CPython und den MicroPython-Unix-Port mit lokalen TLS-Servern; GPIO, WLAN, RTC, Zertifikat-/Socket-Verhalten und LED am physischen Pico sind noch nicht abgenommen.
