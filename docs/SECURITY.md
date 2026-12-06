# Sicherheits- und Schwachstellenprozess

Für Entwicklung und Scans gelten das [projektweite Bedrohungsmodell](../SECURITY.md) und der [Leitfaden zur Zeilenprüfung](SICHERHEITSPRUEFUNG.md).

## Vertrauliche Meldung

Schwachstellen bitte über [GitHub Private Vulnerability Reporting](https://github.com/JensKapitza/SimpleOffice4Me/security/advisories/new) melden. Reproduzierbare Angriffsdaten, Zugangsdaten und personenbezogene Daten gehören nicht in öffentliche Issues. Der Betreiber dokumentiert Eingang, betroffene Versionen, Risiko, Abhilfe und Veröffentlichung in einem vertraulichen Vorgang. Vor einem Release ist zusätzlich eine dauerhaft überwachte Hersteller-Kontaktadresse festzulegen.

## Bearbeitung

1. Eingang zeitlich erfassen und betroffene Versionen ermitteln.
2. Risiko, Ausnutzbarkeit und Daten-/Zugriffsauswirkung bewerten.
3. Schutzmaßnahme oder Update entwickeln, testen und als Sicherheitsupdate versionieren.
4. Betroffene Nutzer mit Anleitung und Versionsbezug informieren.
5. Ereignis, Entscheidung und Korrektur im Revisions-/Release-Nachweis festhalten.

## CRA-Fristen bei Herstellerpflicht

Bei aktiv ausgenutzten Schwachstellen und schweren Sicherheitsvorfällen gelten ab 11.09.2026 die CRA-Meldepflichten: Frühwarnung innerhalb von 24 Stunden, Meldung innerhalb von 72 Stunden; Abschlussberichte richten sich nach Art. 14. Die offizielle Einordnung und Meldung erfolgt über die CRA Single Reporting Platform bzw. die zuständige CSIRT/ENISA-Struktur.

## Unterstützte Versionen

Der konkrete Supportzeitraum wird pro Release festgelegt. Sicherheitsupdates müssen mindestens für die erklärte Supportdauer bereitgestellt werden. Ein Release ohne dokumentierten Supportzeitraum darf nicht als CRA-fertig freigegeben werden.

## Sichere Standardkonfiguration

- Nach dem ersten Konto erzeugt die öffentliche Registrierung keine aktiven Konten.
  Kontoanträge benötigen eine ausdrückliche Adminfreigabe. Die Administration
  kann Anträge unter **Kontoanträge** deaktivieren und deren Quote konfigurieren.
  `SIMPLEOFFICE_ALLOW_PUBLIC_REGISTRATION` ist ein Legacy-Schalter und umgeht
  diese Freigabe nicht. Siehe [Konten und Einladungen](KONTOANTRAEGE_UND_EINLADUNGEN.md).
- Erstregistrierung und Google-Kontoanlage prüfen Zulassung und Vergabe der
  ersten Administratorrolle innerhalb einer SQLite-Schreibtransaktion.
  Gleichzeitig eintreffende Anfragen können dadurch weder zusätzliche
  Bootstrap-Administratoren erzeugen noch die geschlossene Registrierung
  durch eine veraltete Prüfung umgehen.
- Neue Google-Konten werden nicht automatisch angelegt. Eine bewusste Ausnahme ist nur mit `SIMPLEOFFICE_GOOGLE_AUTO_PROVISION=1` möglich.
- Produktiver Zugriff erfolgt über HTTPS; `SIMPLEOFFICE_TRUSTED_PROXY_HOPS` wird nur auf die tatsächliche Zahl eigener Reverse-Proxies gesetzt.
- Browseränderungen benötigen ein sitzungsgebundenes CSRF-Token. DAV und MCP verwenden stattdessen getrennte, widerrufbare Protokoll-Zugangsdaten.
- OAuth-Zugriffs- und Refresh-Tokens werden authentifiziert verschlüsselt gespeichert. Vorhandene Klartextwerte werden beim nächsten erfolgreichen Google-Login ersetzt.
- Rohe Dokument-, Chat- und S3-Dateivorschauen sowie WebDAV-Dateiantworten
  erhalten `Content-Security-Policy: sandbox`. Dadurch dürfen eingebettete
  Skripte nicht laufen und die Dateien erhalten keinen Zugriff auf den
  Browser-Ursprung der Anwendung. Das gilt auch für HTML-/SVG-Dateien und
  Originaldateien, die als Ersatz für eine fehlende Miniaturansicht dienen.
  Interaktive HTML-Dokumente müssen heruntergeladen und außerhalb der
  Anwendung geöffnet werden; die normalen Anwendungsseiten behalten ihre
  eigene Sicherheitsrichtlinie.
- Öffentliche CSS-/JavaScript-Caches werden nur für statische
  Anwendungsdateien aktiviert. Hochgeladene Dateien behalten ihre private
  Cache-Richtlinie auch dann, wenn ihr MIME-Typ CSS oder JavaScript ist.
- Federation-Verzeichnisregistrierungen sind nur Rendezvous-Hinweise. Sie
  dürfen bestehende Peer-Adressen, Schlüssel, Zugangsdaten, Richtlinien und
  Aktivierungszustände nicht ändern; neue Vorschläge bleiben deaktiviert.
- Verknüpfte Dokumente und transitive Aufbewahrungsnachweise werden bei jeder
  Anzeige erneut gegen die aktuelle Dokumentensichtbarkeit geprüft. Gesperrte
  Ziele erscheinen als nicht verfügbar und geben keine Zielpfade, IDs, Labels
  oder zielbezogenen Fristdetails aus.
- Resource Commander ist im Browser bis zur durchgängigen actor-aware
  Dokumentautorisierung Administratoren vorbehalten. Der separate Remote-Token
  ist ein hostweiter, administrativer Zugriffsschlüssel und darf ausschließlich
  an vertrauenswürdige Commander-Peers ausgegeben werden; bei Verdacht ist er
  zu rotieren.
- FRITZ!Box-Konfiguration und Verbindungstests sind Administratoraktionen und
  benötigen das Kontakte-Merkmal. Router-Verbindungen folgen keinen
  Weiterleitungen, validieren alle aufgelösten Adressen und verbinden sich mit
  der geprüften IP; TLS-Zertifikatsprüfung bleibt für HTTPS aktiv. Für
  HTTPS-Portübersetzungen sind benutzerdefinierte Ports erlaubt, aber jede
  Zertifikatsprüfung bleibt aktiv. Die Anwendung durchdringt NAT nicht selbst;
  gerouteter VPN-Zugriff ist direkten öffentlichen TR-064-Portfreigaben
  vorzuziehen.
- Dokumentindexierung hat Grenzen für Quelldateien, Office-ZIP-Einträge und
  Entpackgröße, Textmenge, PDF-Seiten sowie externe PDF-Prozesse. Die OCR-
  Gesamtlaufzeitgrenze ist kooperativ: In-Process-OCR kann nicht gewaltsam
  beendet werden, wenn eine Bibliothek in einem einzelnen Aufruf hängt.
- Absolute Serverpfade für die Desktop-Dateiablage werden nur mit einem
  zufälligen, pro Desktop-Start erzeugten Geheimnis ausgeliefert. Electron hält
  dieses Geheimnis und den aufgelösten Pfad im Hauptprozess; der Renderer
  übermittelt nur die Dokument-ID. Der normale Sitzungs- und Dokumentzugriff
  bleibt zusätzlich erforderlich.
