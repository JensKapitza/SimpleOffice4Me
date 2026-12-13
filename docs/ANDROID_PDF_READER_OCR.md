# PDF-Seiten im Android-Reader offline vorlesen

**Vorlesen** liest die vorhandene Textschicht der ausgewählten PDF-Seite,
sofern ein separater Text-Extraktor oder Android 15 (API 35) oder neuer
verfügbar ist. Bei einem Scan stattdessen **OCR und vorlesen** verwenden.
Diese Aktion erkennt nur die aktuelle Seite. Auf Android 15+ liest der
isolierte Renderer die Textschicht über PdfRenderer.Page.getTextContents,
wenn kein separater Extraktor verfügbar ist. Der private Deskriptor-Kanal
liefert maximal 256 KiB striktes UTF-8; leere Textschichten sind gültig,
Überlauf, fehlerhafte Seiten und unvollständige Antworten werden abgewiesen.
Doppelt erkannte Zeilen werden bei expliziter OCR zusammengeführt.
Auf älteren Android-Versionen ohne separaten Extraktor bleibt reines
Textschicht-Vorlesen nicht verfügbar; explizite OCR funktioniert weiterhin.
Der Reader startet keine automatische OCR. Für das Vorlesen muss weiterhin
eine lokal verfügbare Stimme eingerichtet sein. Die Funktion **Bis zu fünf Seiten
vorlesen** bleibt im Textmodus und stoppt an der ersten Seite ohne Textschicht.
Bei weiteren Scanseiten muss **OCR und vorlesen** erneut gewählt werden.
**Erkannten Text anzeigen** zeigt die erkannte Seite auch ohne installierte
Stimme. Der Text lässt sich markieren und über die normale Auswahl kopieren.
Die Vorschau wird nicht gespeichert und verschwindet beim Seitenwechsel,
Drehen der OCR-Auswahl oder Verlassen der Ansicht.

Die Erkennung verwendet die bereits eingebauten deutschen und englischen
Tesseract-Modelle. Es wird kein PDF an einen Server gesendet. Die App
verwendet den bestehenden, berechtigungs- und versionsgeprüften Reader-Pfad.
Die PDF-Seite wird in einem nicht exportierten Android-Prozess ohne
App-Berechtigungen gerendert. Nur der bereits geöffnete Dateideskriptor
und ein begrenzter Rückkanal werden weitergereicht. Die App legt keinen
zusätzlichen PDF- oder Bildexport an.

Das Verfahren verändert weder das PDF noch dessen Suchindex. Es ergänzt
keine eingebettete Textschicht. Der Desktop-Reader verwendet weiterhin
seine vorhandenen lokalen Werkzeuge, wenn installiert. Unlesbare oder
verschlüsselte PDFs und Seiten außerhalb der unterstützten Grenzen werden
abgelehnt. Die vorhandene Reader-Grenze von 64 MiB gilt weiter.

## Prüfung (synthetische Daten)

```bash
python -m unittest -v tests.test_android_pdf_ocr tests.test_reader_read_aloud tests.test_reader_embedded_android
cd android/apk
gradle --no-daemon testDebugUnitTest assembleDebug
gradle --no-daemon -PsimpleofficeAndroidPdfOcrAcceptance=true assembleDebugAndroidTest
cd ../..
SIMPLEOFFICE_ANDROID_PDF_OCR_TEST_APK=android/apk/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk \
  bash tools/run_android_nfc_fallback_acceptance.sh \
  android/apk/app/build/outputs/apk/debug/app-debug.apk emulator-5564
```

Der Emulator muss für diesen Test frisch und entbehrlich sein. Die Routine
schaltet ihn im PDF-Test in den Flugmodus, schaltet WLAN und mobile Daten aus und
prüft ausgewählte Bild- und Mischseiten mit der echten Android-Engine.
Das ist kein Test an einem physischen Gerät. Die HTTP-Tests prüfen die
vorhandene Reader-Route und die Auswahl der Android-Engine separat.

## Hörprobe auf einem Android-Gerät

Mit einem Test-PDF aus einer Textseite, einer reinen Scanseite und einer
Mischseite testen. Eine installierte Offline-Stimme auswählen, Flugmodus
aktivieren, WLAN ausschalten und zunächst den Gerätelautsprecher verwenden.

1. Auf der Textseite **Vorlesen** wählen. Auf Android 15+ muss die Textschicht ohne OCR lesbar sein. Auf älteren Android-Versionen ohne separaten Extraktor wird die fehlende Unterstützung gemeldet; dann ausdrücklich **OCR und vorlesen** wählen.
2. Auf der Scanseite **OCR und vorlesen** wählen. Der Text der gewählten
   Seite muss hörbar sein, nicht der einer Nachbarseite.
3. Auf der Mischseite **OCR und vorlesen** wählen. Mit separatem Extraktor
   müssen Scan und Textschicht zusammengeführt werden. Ohne Extraktor gilt
   die OCR-Ausgabe der gesamten gewählten Seite ohne Textschicht-Garantie.
4. Falls der WebView **Fortsetzen** anzeigt, damit die vorbereitete Ausgabe
   starten. **Bis zu fünf Seiten vorlesen** muss an der ersten reinen Scanseite
   anhalten, statt eine spätere Seite zu überspringen oder still abzubrechen.


## 2026-12-01 · PR #1390 PDF-Fallback / PDF fallback

| Bereich / Scope | Änderung / Change | Prüfung / Validation |
| --- | --- | --- |
| Reader-PDF-Text | **DE:** Der pypdf-Fallback parst fremde PDF-Bytes jetzt in einem eigenen Python-Prozess. Der Elternprozess erzwingt sechs Sekunden Laufzeit und 256 KiB Ausgabe; POSIX-Kinder begrenzen zusätzlich CPU und Adressraum, sofern die Runtime diese Limits bereitstellt. **EN:** The pypdf fallback now parses untrusted PDF bytes in a separate Python process. The parent enforces a six-second wall timeout and 256 KiB output cap; POSIX children also cap CPU and address space where the runtime exposes those limits. | **DE:** Zwei echte Unterprozess-Tests bestanden: Text aus einer synthetischen PDF extrahiert und einen absichtlich hängenden Prozess beendet. Kein Android-Gerätetest; Windows-/Android-spezifische Speicherlimits bleiben unbestätigt. **EN:** Two real subprocess tests passed: extracted text from a synthetic PDF and terminated an intentionally stalled process. No Android device run; Windows/Android-specific memory limits remain unverified. |


## Foto und gespeicherten OCR-Text direkt im Dokument ansehen und vorlesen

Bei einer kleinen geprüften JPG-/PNG-Datei zeigt die Detailseite das Bild auch
dann, wenn noch kein Vorschaubild vorliegt. Darunter kann man den bereits
erkannten Text direkt mit der bestehenden privaten Vorlesefunktion abspielen.
Bei langen Vorschauen lassen sich die Abschnitte einzeln vorlesen. Die APK
verwendet die lokal gewählte Android-Stimme (falls so eingerichtet); Desktop
oder Server können die bereits konfigurierte Piper-Engine nutzen. Dieser
Schritt installiert weder Piper noch eine Stimme. Für PDFs führt die
Dokumentvorschau direkt zum PDF-Reader; Scan-OCR bleibt dort seitenweise.

Der Text stammt aus der Freigabe und der exakten aktuellen Datei. Der Browser
sendet nur Abschnitt und Versionsnachweis, keinen frei eingegebenen Text.
Die Datei und der gespeicherte OCR-Text werden beim Vorlesen erneut geprüft.
Es werden weder Originaldokument noch gespeicherter OCR-Text verändert.

## Antwortgrenze der OCR-Textanzeige

Die Textanzeige liest höchstens 20.000 UTF-8-Bytes (passend zu maximal 5.000
Unicode-Zeichen der Serverantwort). Auch ohne verlässlichen Content-Length-Header
wird eine größere Antwort beim Lesen abgebrochen, ungültiges UTF-8 wird abgelehnt.
Nach dem Dekodieren gilt zusätzlich dieselbe Grenze von 5.000 Unicode-Codepoints
wie auf dem Server, auch für ASCII, BMP-Zeichen und gemischten Text. Ein Unicode-
Codepoint außerhalb der BMP wird nicht doppelt gezählt. Es erscheint kein Teiltext. Bei Fehlern kann die Seite erneut erkannt werden.
Die gleiche begrenzte Stream-Lesefunktion schützt jetzt auch WAV-Antworten
(maximal 8 MiB) und Fehlerantworten (maximal 4 KiB). Bei Überschreitung wird
der Stream abgebrochen, es wird kein Audio-Objekt für Teilbytes erzeugt und
keine Fehlermeldung aus dem Teilinhalt ausgewählt. Gültige WAV-Signatur,
MIME-Typ und serverseitige Zugriffsprüfungen bleiben unverändert. Nach einem
Fehler ist ein ausdrücklicher erneuter Versuch möglich.

### Vorlesesprache unabhängig von der Oberfläche

Über **Vorlesesprache** im Vorlesefeld kannst du **App-Standard**, **Deutsch**
oder **English** wählen. Das gilt auch für die Vorlesefunktion in Mail- und
EML-Vorschauen. Die Auswahl gilt für das aktuelle Vorlesen, bei mehreren
PDF-Seiten für den gesamten Durchlauf. Sie stellt weder die Oberfläche noch
die Texterkennung um.

Wird Englisch ausdrücklich gewählt, verwendet Piper das konfigurierte
englische Modell, nicht stillschweigend das Standardmodell. Ist es nicht
vorhanden, kann die App nur dann mit einer englischen Android-Offlinestimme
vorlesen, wenn diese Betriebsart bzw. der Android-Ersatz bereits freigegeben
ist. Sonst erscheint ein Hinweis. Erkannten Text kannst du unabhängig von
einer Stimme anzeigen.

## Android-PDF-Anzeige (Teilumfang #1594)

Vor der nativen Bitmap-Allokation wird die PDF-Seite proportional in die
angeforderte Breite (320 bis 2048 Pixel), maximal 4096 Pixel Höhe und insgesamt
8 Millionen Pixel eingepasst. Bei extremen Seitenverhältnissen kann die
Bildbreite deshalb unter 320 Pixel fallen. Die reine ARGB-Bitmap benötigt
höchstens 32 MB; PDF-Parsing, JPEG und Base64 benötigen zusätzlichen Speicher.
Ungültige Seitengrößen werden abgewiesen. Die bereits verwendete OCR-Rasterlogik
nutzt dieselbe Geometrieberechnung, behält aber ihre eigenen 2200-Kanten- und
4-Millionen-Pixel-Grenzen. Kein neuer Download- oder URL-Pfad.

Der PDF-Reader lädt beim HTML-Aufbau kein rohes PDF-iframe mehr. In der APK wartet er bis zu fünf Sekunden auf die vorhandene native PDF-Bridge; frühe Ready-Ereignisse ohne PDF-API lösen keinen Download aus. Die native Engine erhält eine absolute lokale Vorschau-URL. Fehlt die Bridge oder schlägt das Rendern fehl, bleibt das iframe inaktiv und der Reader zeigt einen Fehler; nicht angezeigte Seiten werden nicht als neuer Lesestand gespeichert. Desktop-Web lädt das iframe weiterhin aus JavaScript.

Die Android-Dokumentdetailseite bietet für PDFs zunächst einen direkten Einstieg in den bestehenden Reader und separat den Download. Das ist noch keine automatische eingebettete erste Seite. Andere Öffnungspfade, mobiles Web/PWA, echte APK-/Emulator-Abnahme und expliziter Download bleiben im Issue #1594 zu prüfen. Native URL-/ACL-Prüfungen, Renderengine und DownloadListener bleiben unverändert.

## Lesestand und Anmerkungen während des nativen Seitenwechsels

Solange eine angeforderte PDF-Seite noch nicht erfolgreich gerendert wurde,
bleiben neue Anmerkungen und die Bestätigung eines neuen Lesestands gesperrt.
Eine verspätete Antwort auf das Speichern der zuvor angezeigten Seite darf
keinen Lesestand für eine noch nicht angezeigte Seite auslösen. Nach erfolgreicher
Darstellung wird der vorhandene Speichervorgang fortgesetzt; bei Renderfehlern
bleibt die Sperre bestehen. Der Desktop-iframe-Pfad bleibt unverändert.

Die native JPEG-Antwort muss zusätzlich vom WebView-Bilddecoder erfolgreich
verarbeitet werden. Bis dahin bleibt die Seite ausgeblendet und die Schreibsperre
aktiv. Fehlerhafte Bilddaten werden wie ein Renderfehler behandelt; verspätete
Decoderantworten älterer Seiten werden ignoriert. Das einzelne Seitenbild
deklariert `loading="eager"` explizit: Die Vorlagenaufbereitung darf es nicht
auf Lazy Loading zurücksetzen, sonst wartet die Dekodierung auf Sichtbarkeit.
Das Bild hat initial keine Quelle. Keine zusätzliche PDF-Anfrage, kein
iframe-Fallback in der APK.

## Verzögerte Android-PDF-Bridge / Delayed Android PDF bridge

Ist die native PDF-Bridge nach fünf Sekunden noch nicht verfügbar, zeigt der Reader einmal einen Hinweis. Ein späteres `simpleoffice:native-ready` mit verfügbarer Renderfunktion lädt die zuletzt gewählte Seite automatisch; doppelte Ereignisse starten keinen weiteren Renderauftrag. Bis zur erfolgreichen Bilddekodierung bleiben Lesestand und Anmerkungen gesperrt. Es gibt keinen Rückfall auf einen rohen PDF-iframe. / After five seconds the reader reports the delay once, but a subsequent ready event with a usable render function automatically opens the latest selected page. Duplicate events do not start extra renders; progress and notes remain gated on successful decoding. No raw PDF iframe fallback.

## PDF-Seitenwahl / PDF page selection

Leere, nicht ganzzahlige oder nicht sicher darstellbare Seiteneingaben werden
verworfen; das Eingabefeld zeigt wieder die zuletzt gewählte Seite. Ein bereits
laufender nativer Renderauftrag bleibt gültig. Ein ungültiger gespeicherter
Seitenwert beginnt bei Seite 1; gültige ganzzahlige Eingaben werden wie bisher
auf die Dokumentgrenzen begrenzt. So stimmen Anzeige, nativer Seitenindex und
Lesestand überein. / Empty, fractional or unsafe page inputs are rejected
without interrupting a pending native render. Invalid saved page numbers start
on page 1; valid integers remain clamped to document bounds.

## PDF-Suche: Position beim Weitersuchen / Keep the current position when searching more pages

Die Suche öffnet höchstens den ersten gültigen Treffer pro Suchauftrag automatisch, auch wenn er erst in einem späteren Suchbereich gefunden wird. Wer inzwischen eine Seite oder einen Treffer öffnet, behält diese Position. Weitere Ergebnisse und Textausschnitte erscheinen trotzdem; ein Treffer lässt sich immer bewusst anklicken. / Search opens at most the first valid hit automatically, even if it is found in a later range. An explicit page or result selection takes precedence; later hits and excerpts remain available. This does not add native Android PDF text extraction.

## Native PDF-Seitenbreite / Native PDF display zoom

A− und A+ ändern im nativen Reader die dargestellte Breite in Zehn-Prozent-Schritten zwischen 70 und 180 Prozent. Der PDF-Bereich lässt sich bei Vergrößerung horizontal verschieben; die gewählte Breite bleibt beim Seitenwechsel erhalten. Die Rastergrenze bleibt unverändert (2048 Pixel Breite sowie die bestehenden Höhen- und Pixellimits). Bei maximaler Rasterauflösung kann weitere Vergrößerung daher unschärfer werden. / A− and A+ change native display width from 70 to 180 percent in ten-percentage-point steps. Enlarged pages scroll horizontally within the PDF region, and the selected width survives page changes. Existing raster limits remain; zoom beyond the raster resolution may appear less sharp. Desktop iframe and EPUB behavior are unchanged.

## Wiederöffnen und Zoom / Reopening and zoom

Ein bereits gespeicherter PDF-Lesestand wird beim Wiederöffnen oder bloßen Zoomen nicht erneut gespeichert. Notizen bleiben nach der Anzeige verfügbar; der erste Besuch und echte Seitenwechsel werden weiter erfasst. Die Regal-Reihenfolge „Zuletzt“ folgt weiterhin der letzten gespeicherten Position, nicht einem erneuten Öffnen derselben Seite. / Resuming a saved PDF page or changing its zoom does not write progress again. Notes remain available after rendering; first visits and actual page changes are still saved. The recent shelf order still follows the last saved position, rather than a reopen of that same page.
