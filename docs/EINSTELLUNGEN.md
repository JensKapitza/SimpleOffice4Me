# Einstellungen

Die Einstellungen sind unter **Einstellungen** verfügbar und werden im Hauptarchiv als `.simpleoffice-meta/settings.json` gespeichert. Jede Änderung erhält zusätzlich eine Revision im lokalen Revisionsarchiv.

Enthalten sind derzeit:

- Standardsprache für neue Sitzungen: Deutsch oder Englisch.
- Zeitzone als IANA-Name, z. B. `Europe/Berlin`.
- Standardzustand, Standard-Tags und Archiv-Vorauswahl für Web-Uploads.
- Termin-Sichtbarkeit, externer Hinweistext und Standarddauer.
- Ablaufzeit neuer passwortgeschützter HTTPS-Freigaben.
- Admin-only: ausgehende automatische Fehlerberichte im Reiter **Integrationen & Dienste** aktivieren oder deaktivieren. Es werden nur freigegebene technische Diagnosedaten übertragen; lokale Fehlerprotokolle und manuelle Fehlerberichte bleiben unabhängig davon verfügbar.
- Admin-only: eingehenden Error-Relay auf **Automatisch**, **Aktiviert** oder **Deaktiviert** stellen. Das Aktivieren eines öffentlichen unauthentifizierten Report-Endpunkts benötigt eine ausdrückliche Bestätigung.
- Admin-only: öffentliche Abfrage explizit veröffentlichter Federation-Peer-Profile im Reiter **Integrationen & Dienste** aktivieren oder deaktivieren. Registrierung, Trust, Auflösung und Rendezvous bleiben authentifiziert.
- Admin-only: Land des lokalen öffentlichen Federation-Profils unter **Integrationen & Dienste** setzen (ISO-3166 Alpha-2; leer = nicht angegeben). Das Land ist reine Profil-Metadaten und ändert keine Freigabe oder Berechtigung.
- Admin-only: optionale öffentliche Federation-Profil-Basis-URL im Reiter **Integrationen & Dienste** konfigurieren. Sie wird an andere Peers veröffentlicht; Zugangsdaten, Query und Fragment werden abgewiesen.
- Admin-only: maximale Uploadgröße im Reiter **Dokumente & Medien** (Standard 512 MiB, zulässig 0–4096 MiB). Positive Werte begrenzen die gesamte HTTP-Anfrage sowie die Gesamtdatei beim fortsetzbaren Amazon-ZIP-Import. Android übernimmt sie ohne eigene 256-MiB-Grenze. 0 aktiviert für Amazon-ZIP eine ressourcenbasierte Gesamtdateigrenze auf unterstützten Server-/Desktop-/Android-Laufzeiten: bis zu 8 MiB je Anfrage, bekannte Gesamtgröße und SHA-256, serverbestätigter Offset, private temporäre Ablage, mindestens 256 MiB Speicherreserve, begrenzte parallele Übertragungen und Ablauf nach 24 Stunden ohne bestätigte Übertragungsaktivität. Anmeldung, CSRF, Konto- und Quellenbindung sowie Archiv-/Formulargrenzen gelten weiter. Andere Uploadpfade behalten im 0-Modus 512 MiB oder ihre engeren Dienst-/Ressourcengrenzen. Ohne aktive private Zwischenablage gilt der direkte Upload als Fallback (auf lokalem Android ressourcenbasiert, sonst 512 MiB bzw. enger). Neustart erforderlich.
- Admin-only: Vorschau-, Archiv-OCR- und ressourcenabhängige Archiv-Inhaltssuche im Reiter **Dokumente & Medien**. Konfigurierbar sind Lastschwelle je CPU (0,1–8,0), Mindestmenge freien Arbeitsspeichers (64–65.536 MiB), Datenträgerreserve (128–1.048.576 MiB), Pause je Archiveintrag (0–100 ms; Standard 2 ms), maximale Kataloggröße (100–200.000 Einträge; Standard 20.000), Volltextbudget pro Archiv (1–64 MiB; Standard 8 MiB), Eintragsgröße für Inhaltsverarbeitung (1–8.192 MiB; Standard 512 MiB), Höchstzahl inhaltlich verarbeiteter Einträge (1–10.000; Standard 500), Textbudget je Archiveintrag (1–32 MiB; Standard 2 MiB) und maximales Kompressionsverhältnis (10–10.000; Standard 200).

Die Sprachwahl in der Navigationsleiste gilt sofort für die aktuelle Sitzung. Die Standardsprache gilt für neue Sitzungen. Die Navigation und die neue Einstellungsseite sind auf Deutsch und Englisch verfügbar; weitere Fachseiten verwenden die bestehende deutsche Fachterminologie und können schrittweise in Sprachschlüssel überführt werden.

Die Seite ändert absichtlich weder Berechtigungen, Aufbewahrungsfristen noch bestehende Dokumente. Neue Uploads übernehmen dagegen die konfigurierten Standard-Tags und den Standardzustand.

Der Archiv-Inhaltstiefenindex bleibt standardmäßig automatisch und ressourcenabhängig. Administratoren können ihn deaktivieren und CPU-Lastschwelle, Mindestmenge freien Arbeitsspeichers sowie Datenträgerreserve einstellen. Alle drei Grenzen werden unabhängig geprüft; „Nur Katalog indexieren“ kann sie nicht umgehen. Die Pause je Archiveintrag steuert den Kompromiss zwischen Indexdurchsatz und anderer Arbeit und gilt für neu gestartete Archivindexläufe. Die Kataloggröße begrenzt Zahl und Suchbarkeit der Einträge; Archive oberhalb der Grenze erhalten einen Teilindex. Eintragsgröße, Inhaltsanzahl und Kompressionsverhältnis begrenzen die Textextraktion; das Textbudget je Eintrag und je Archiv begrenzt den abgeleiteten Suchtext. Dateinamen bleiben katalogisiert. Alle Archivwerte werden ausschließlich persistent verwaltet; Umgebungsvariablen werden nicht gelesen. Ressourcenänderungen gleichen beim nächsten Lauf vorhandene abgeleitete Archivindizes an; Originalarchive werden nicht verändert.

Das Uploadlimit wird in den Anwendungseinstellungen revisionsgesichert gespeichert und beim Start des Webprozesses geladen. Eine Änderung oder Rücksetzung wird nach einem Neustart wirksam. Die Umgebungsvariable `SIMPLEOFFICE_MAX_UPLOAD_MIB` ist entfernt und wird nicht mehr gelesen.
