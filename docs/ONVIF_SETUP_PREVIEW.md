# Optionaler ONVIF-Test in SimpleOffice4Me

Der passwortfreie Kameraplan lässt sich in **Lokale Extras** exportieren.
Dieser Export kontaktiert kein Gerät. Die eigenständige Klingel funktioniert
auch ohne diese App oder eine Kamera.

Der zusätzliche Button **Kamera prüfen und Profile anzeigen** erscheint
nur für Admins, wenn der Betreiber ein konkretes Gerät in der
Serverumgebung freigegeben hat:

- `SIMPLEOFFICE_ONVIF_PROBE_IP`: private IPv4-Adresse der eigenen Kamera.
- `SIMPLEOFFICE_ONVIF_PROBE_PORT`: tatsächlicher HTTPS-Port, Standard 443.
- `SIMPLEOFFICE_ONVIF_PROBE_TLS_NAME`: optionaler DNS-Name aus dem
  Gerätezertifikat. Der Name dient zur TLS-Identitätsprüfung und wird
  nicht neu aufgelöst. Ohne Namen muss die IP im Zertifikat stehen.
- `SIMPLEOFFICE_ONVIF_PROBE_CA_FILE`: optionaler absoluter Pfad zu einer vom
  Betreiber bereitgestellten lokalen PEM-Datei (nur öffentliche Zertifikate,
  höchstens 64 KiB, kein privater Schlüssel, kein Symlink). Die Datei muss für
  den App-Dienst lesbar und vor fremden Änderungen geschützt sein. Nur dieser
  Kameratest verwendet die darin benannte private CA; die System-CA-Liste
  wird dabei nicht zusätzlich verwendet. Keine Datei per Browser hochladen.

Die Kamera muss ein vom System oder der ausdrücklich konfigurierten CA
bestätigtes Zertifikat mit passendem Namen und den Media-1-Dienst unter
`/onvif/media_service` anbieten. Die App fragt nur nach Medienprofilen,
nicht nach Bildern oder Aufnahmen. Browserangaben können das Ziel nicht
ändern. Der Schalter ist standardmäßig aus, scannt keine Netze und sendet
keine Zugangsdaten. Geräte, die für diesen Test Login verlangen, werden
entsprechend angezeigt. Ein echter Medienabruf ist nicht Teil dieses
Prüfstands. Eine angekündigte Antwortgröße über 128 KiB oder eine vor
Erreichen des angekündigten HTTP-Inhaltsumfangs beendete Antwort gilt als
ungültige Medienantwort, auch wenn der erhaltene XML-Teil syntaktisch korrekt ist.
Der SOAP-Body muss eindeutig sein und genau eine GetProfilesResponse enthalten.
Mehrere Bodies, zusätzliche Operationen oder ein gleichzeitig gemeldeter SOAP-Fault
werden als ungültige Medienantwort abgewiesen. Ein regulärer SOAP-Header und eine
leere Profilliste bleiben zulässig.

Der Export enthält Kameraname, private IPv4-Adresse, HTTPS-Port und
Stationskennung. Wenn eine Testkamera eingerichtet ist, sind ihre Adresse
und ihr HTTPS-Port im Exportformular vorbelegt. Du kannst beide Werte für den
Plan ändern; das ändert nicht das fest freigegebene Ziel des Kameratests.
Zertifikatsname und CA-Datei bleiben außerhalb des Exports. Auf der Station den Plan
nur nach Vorschau und Bestätigung anwenden.
Die Profilansicht zeigt die vom Gerät gemeldete Auflösung und maximale Bildrate,
wenn verfügbar. Damit lassen sich Haupt- und Vorschauprofile vergleichen, ohne
einen Stream zu öffnen; die tatsächliche Bildrate wird nicht gemessen. Die Werte
stammen aus der [ONVIF-Media-1-Encoderkonfiguration](https://www.onvif.org/specs/srv/media/ONVIF-Media-Service-Spec-v211.pdf#page=63).
Die Profilansicht wählt noch kein Profil aus. Zugangsdaten und die explizite
Zuordnung mehrerer Kameras zu einer Etage sind separate Schritte. Kameraausfall
oder fehlende Freigabe dürfen Klingeln und den separaten Audiokanal nicht
beeinflussen.
