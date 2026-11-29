# PDF-Seiten im Android-Reader offline vorlesen

In der Android-APK liest **Vorlesen** die vorhandene Textschicht der
ausgewählten PDF-Seite. Bei einem Scan stattdessen **OCR und vorlesen**
verwenden. Diese Aktion erkennt nur die aktuelle Seite. Eine bereits
auswählbare Überschrift oder Fußzeile bleibt erhalten, wenn dieselbe Zeile
auch in der OCR-Ausgabe gefunden wird. Für das Vorlesen muss weiterhin
eine lokal verfügbare Stimme eingerichtet sein.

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
python -m unittest -v tests.test_android_pdf_ocr tests.test_reader_read_aloud
cd android/apk
gradle --no-daemon testDebugUnitTest assembleDebug assembleDebugAndroidTest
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
