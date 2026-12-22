# Font Awesome schrittweise entfernen

Sichtbare, lokalisierte Bezeichnungen tragen die Bedienung und den Status. Grafiken können entfallen, sobald ihre Funktion nicht mehr von der Schriftdatei abhängt.

## Historische Abschaltprobe (vor dem Entfernen des Imports)

Nur mit einer frischen lokalen Browser-Testinstanz und synthetischen Konten/Daten ausführen. Das Skript registriert einen Test-Admin, sammelt HTML/Screenshots und führt bestehende Testaktionen aus. Nicht gegen eine produktive Installation ausführen.

```bash
BROWSER_FONT_AWESOME_OFF=1 \
BROWSER_SCREENSHOT_DIR=test-results/browser-no-font-awesome \
python tests/browser/manual_screenshot_smoke.py
```

Verwenden, wenn die zu prüfende Instanz Font Awesome noch lädt. Nur der primäre Testbrowser ersetzt lokale Font-Awesome-CSS-Antworten durch leeres CSS. Bootstrap, Anwendungs-CSS und Server bleiben unverändert. `summary.json` nennt den Modus und die Zahl der ersetzten Stylesheet-Antworten; null Treffer lassen den Probe-Lauf fehlschlagen. Separate Peer-Browser und native Clients sind durch diese Option nicht abgedeckt.

## Standard ohne Vendor-Anfragen

Das gemeinsame Layout lädt Font Awesome nicht mehr. Die alten Vendor-Dateien sind nicht mehr Teil der Anwendung. Die vorherige Abschaltprobe dokumentiert den wiederherstellbaren historischen Stand; der heutige Browserbetrieb lädt keine Icon-Schrift. Der normale Crawl arbeitet ohne Netzinterception und erwartet null lokale Font-Awesome-Anfragen (CSS, Skripte und Fonts) im primären Browser-Kontext. `summary.json` protokolliert `font_awesome_network_expectation=zero-requests`, den Zähler `font_awesome_vendor_request_count` und etwaige Pfade. Das ist ein anderes Kriterium als die historische positive Interception.

PR #1840 aus demselben Repository erhält zusätzlich einen separaten Job „Browser all-pages without Font Awesome requests“ auf dem exakten PR-Kopf. Er protokolliert die geprüfte Revision in `tested-commit.txt`; der gewöhnliche Test läuft unverändert auf dem normalen Checkout. Andere PRs behalten nur den normalen Job. Manuelle Starts können den separaten Job über `font_awesome_verify_no_requests` zuschalten.

Nachweis vor dem Entfernen des Imports: PR-Kopf `7cd033280e4d450084e7b610de3f8034fc68e397` lieferte 278 geprüfte Seiten, 327 erfolgreich ersetzte Stylesheet-Antworten, keine HTTP-5xx-, JavaScript- oder Browser-Konsolenfehler. Echte Oberflächen für synthetische Wiki-/Issue-Aktivität und Router-/Server-/sonstige Grundriss-Pins wurden mit realen Browser-Aktionen durchlaufen; 78 dynamische Routen blieben unbesucht und werden nicht als bestanden gewertet.

## Reihenfolge vor dem Entfernen

1. Semantische Markierungen, dynamische Aktionen und kompakte/mobile Darstellungen zuerst prüfen. In normaler Darstellung und mit erzwungenen Farben muss der Zustand eindeutig und das Bedienelement sichtbar/benannt sein.
2. Dekorative `i`-Elemente nur dann gruppenweise entfernen, wenn benachbarter sichtbarer Text dieselbe Funktion trägt und keine CSS-/JS-Hooks darauf angewiesen sind. Nach dynamischen Jinja-Klassen und per JS erzeugtem DOM separat suchen; ein reiner Textgrep ist nur die Ausgangsliste.
3. Standard-Crawl und Abschaltprobe gegeneinander prüfen. Repräsentative schmale und breite Seiten, Tastaturpfade und Screenshots sichten; Browser-Routen allein decken keine fachlichen Zustände ab. Erst dann das gemeinsam geladene Stylesheet deaktivieren.
4. Die beiden nicht mehr benötigten Vendor-Verzeichnisse entfernen. Lizenzgeschichte und den früheren Benchmark nicht umschreiben. Der aktuelle JSON-Benchmark erzeugt eigene Testdaten, die nicht mit der Anwendung ausgeliefert werden.

Ausgangsmessung in diesem PR: 380 wörtliche Stil-/Icon-Paare in 78 Templates und drei JS-Dateien nach diesem Teilpaket. Dynamisch zusammengesetzte Klassen sind nicht in dieser Zahl enthalten. Diese Zahl ist eine historische Bestandsaufnahme, kein aktueller Funktionsnachweis.

Vor dem Löschen bestätigte Lauf [51085351897](https://github.com/JensKapitza/SimpleOffice4Me/actions/runs/51085351897) auf PR-Kopf `cad4a0213aca2ca78f35ae6ab8d870d7c45eeaf0` null Vendor-Anfragen bei 14.607 Protokolleinträgen, 278 Seiten, keiner erfassten Störung und 78 unbesuchten dynamischen Routen. Das ist keine Aussage über native Clients oder unbesuchte Zustände.
