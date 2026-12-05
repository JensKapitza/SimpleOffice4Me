# Geschütztes Live-Audio auf Android

Der geschützte Modus ist ab Android 10 in der lokalen APK unter
**Mini-Dienste → Live Audio → Geschütztes Live-Audio einrichten** vorgesehen.
Er ist vom bisherigen manuellen RTP-Empfang getrennt. Es wird nicht
automatisch auf unverschlüsseltes RTP, einen Server oder eine andere Adresse
ausgewichen. Vor dem Wechsel den alten Modus stoppen.

- **Anlage und Geräte koppeln:** Die Zertifikate stammen aus einer eigenen,
  vorher eingerichteten Anlage. Das öffentliche Anlagen-Zertifikat und die
  öffentlichen Geräte-Zertifikate jeweils im nativen Android-Dateidialog
  auswählen. Den vollständigen SHA-256-Fingerabdruck getrennt am bekannten
  Gegenüber prüfen, bevor eine Datei übernommen wird. Das private Zertifikat
  bleibt im Android-Anmeldedatenspeicher und wird im Systemdialog ausgewählt.
  Es wird nicht über SimpleOffice exportiert. Android muss die zum Empfang
  bzw. Senden passende Rolle des Zertifikats anbieten.
- **Empfangen:** Das Gerät wählt seine eigene private IPv4-Adresse (TCP 5443)
  und die Personen aus, die hörbar sein sollen. Erst dann den Empfang starten.
  Die WebView zeigt die Freigabe getrennt vom RTP-Status an. Sie bestätigt
  nicht, dass bereits Audio ankommt. Über die sichtbare Android-Meldung
  kannst du den Empfang jederzeit stoppen. Danach kann die
  Empfängerliste neu bestätigt werden. Standard ist aus; es gibt keinen
  Autostart oder Rückstand für verpasste Ansagen.
- **Senden:** Bis zu acht Geräte mit eigener SHA-256-Bestätigung und privater
  IPv4-Adresse koppeln, gewünschte Ziele anhaken und im Android-Dialog
  **Jetzt sprechen** drücken. Das Mikrofon endet beim Stoppen, beim Verlassen
  der Bedienung oder nach spätestens 60 Sekunden. Nur Empfänger mit eigener
  Freigabe spielen die Audiodaten ab. Ein neues Gerät an alter Adresse ersetzt
  die alte Identität nicht automatisch. Bei DHCP-Änderung kann die bekannte
  CA/Empfängeridentität neu für die neue Adresse bestätigt werden.

Nur im erreichbaren lokalen Netz. Zertifikatsname und Fingerabdruck werden
zusätzlich beim Verbindungsaufbau geprüft. Audio bleibt kurz im Arbeitsspeicher
und wird nicht aufgezeichnet. Automatische Geräteerkennung, automatische
Zertifikatsbereitstellung und direkter Betrieb über verschiedene WLANs sind
nicht Teil dieses Modus.
