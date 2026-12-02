# Optionaler ONVIF-Einrichtungsweg

SimpleOffice4Me ist nur eine zusätzliche Einrichtungsoberfläche. Eine bereits
eingerichtete Türstation muss unabhängig davon klingeln und gegensprechen können.

Der erste lokale Entwurf bietet der Administration unter **Lokale Extras** ein
Formular für Kameraname, private IPv4-Adresse, HTTPS-Port und Stationskennung.
Der Download ist ein unverbindlicher, versionierter Plan. Er enthält keine
Passwörter und startet keine Netzwerkanfrage. Er richtet die Kamera noch nicht
ein und wird von keiner Station automatisch angewendet.

Nächster Schritt: Die Station prüft und übernimmt den Plan nach Bestätigung.
Zugangsdaten bleiben in der geschützten Gerätekonfiguration. Die App soll bei
ausdrücklichem Auftrag die freigegebene Kamera prüfen und das ONVIF-Medienprofil
auswählen lassen. Kameraausfall und Zugriffsbeschränkung dürfen den Klingelruf
oder den separaten Audiokanal nicht beeinflussen. Bei mehreren Kameras wird die
Zuordnung zur jeweiligen Station bzw. Etage explizit bestätigt.
